"""Production-grade GitHub Releases auto-updater with graceful shutdown and rollback."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

import httpx

from worktrace.config import AppConfig

logger = logging.getLogger("worktrace.services.updater")

_SEMVER_RE = re.compile(r"^[vV]?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$")
_TAG_LOCATION_RE = re.compile(r"/releases/tag/([^/?#]+)")
_SHA256_LINE_RE = re.compile(r"^\s*([0-9a-fA-F]{64})\s+[*]?(.+?)\s*$")
_SAFE_TAG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_CONTENT_RANGE_RE = re.compile(r"^\s*bytes\s+(\d+)-(\d+)/(\d+)\s*$", re.IGNORECASE)
_RESUME_META_VERSION = 1


class _ResumableDownloadError(RuntimeError):
    """Transient download failure where validated partial data may be kept."""


class _DiscardPartError(RuntimeError):
    """Integrity, protocol, or non-resumable failure requiring partial cleanup."""


@dataclass(frozen=True)
class _ResumeMetadata:
    asset_url: str
    asset_name: str
    expected_sha256: str
    total_bytes: int = 0
    etag: str = ""
    last_modified: str = ""


@dataclass(frozen=True)
class _ContentRange:
    start: int
    end: int
    total: int


def _parse_content_range(header_value: Optional[str]) -> Optional[_ContentRange]:
    if not header_value:
        return None
    m = _CONTENT_RANGE_RE.match(header_value)
    if not m:
        return None
    start = int(m.group(1))
    end = int(m.group(2))
    total = int(m.group(3))
    if total <= 0 or start < 0 or end < start or end >= total:
        return None
    return _ContentRange(start=start, end=end, total=total)


def _select_if_range(meta: _ResumeMetadata) -> Optional[str]:
    etag = meta.etag.strip()
    # RFC 9110 forbids weak entity tags in If-Range.
    if etag and not etag.startswith(("W/", "w/")):
        return etag
    last_modified = meta.last_modified.strip()
    if last_modified:
        return last_modified
    return None


def _validate_partial_response(
    *,
    content_range_header: Optional[str],
    content_length_header: Optional[str],
    content_encoding_header: Optional[str],
    resp_etag: str,
    resp_last_modified: str,
    expected_offset: int,
    meta: _ResumeMetadata,
) -> _ContentRange:
    encoding = (content_encoding_header or "").strip().lower()
    if encoding and encoding != "identity":
        raise _DiscardPartError("断点续传响应包含不支持的内容编码，已清理缓存")
    cr = _parse_content_range(content_range_header)
    if cr is None:
        raise _DiscardPartError("断点续传响应缺少有效的 Content-Range，已清理缓存")
    if cr.start != expected_offset or cr.end != cr.total - 1:
        raise _DiscardPartError("断点续传 Content-Range 范围不匹配，已清理缓存")
    if meta.total_bytes > 0 and cr.total != meta.total_bytes:
        raise _DiscardPartError("断点续传远端文件大小变化，已清理缓存")
    if content_length_header is not None:
        raw_cl = content_length_header.strip()
        if not raw_cl.isdigit() or int(raw_cl) != (cr.end - cr.start + 1):
            raise _DiscardPartError("断点续传 Content-Length 与 Content-Range 不一致，已清理缓存")
    if meta.etag and resp_etag and resp_etag != meta.etag:
        raise _DiscardPartError("远端更新包 ETag 已变化，已清理缓存")
    if (
        not meta.etag
        and meta.last_modified
        and resp_last_modified
        and resp_last_modified != meta.last_modified
    ):
        raise _DiscardPartError("远端更新包 Last-Modified 已变化，已清理缓存")
    return cr


def _load_resume_metadata(meta_path: Path) -> Optional[_ResumeMetadata]:
    if not meta_path.is_file() or meta_path.is_symlink():
        return None
    try:
        raw = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict) or raw.get("version") != _RESUME_META_VERSION:
        return None
    asset_url = raw.get("asset_url")
    asset_name = raw.get("asset_name")
    expected_sha256 = raw.get("expected_sha256")
    total_bytes = raw.get("total_bytes", 0)
    etag = raw.get("etag", "")
    last_modified = raw.get("last_modified", "")
    if (
        not isinstance(asset_url, str)
        or not asset_url
        or not isinstance(asset_name, str)
        or not asset_name
        or not isinstance(expected_sha256, str)
        or len(expected_sha256) != 64
        or isinstance(total_bytes, bool)
        or not isinstance(total_bytes, int)
        or total_bytes < 0
        or not isinstance(etag, str)
        or not isinstance(last_modified, str)
    ):
        return None
    return _ResumeMetadata(
        asset_url=asset_url,
        asset_name=asset_name,
        expected_sha256=expected_sha256.lower(),
        total_bytes=total_bytes,
        etag=etag,
        last_modified=last_modified,
    )


def _save_resume_metadata(meta_path: Path, meta: _ResumeMetadata) -> None:
    payload = {
        "version": _RESUME_META_VERSION,
        "asset_url": meta.asset_url,
        "asset_name": meta.asset_name,
        "expected_sha256": meta.expected_sha256.lower(),
        "total_bytes": meta.total_bytes,
        "etag": meta.etag,
        "last_modified": meta.last_modified,
    }
    tmp_path = meta_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(meta_path)


def _sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def _cleanup_files(*paths: Path) -> None:
    for p in paths:
        try:
            if p.exists() or p.is_symlink():
                p.unlink()
        except OSError:
            pass

# Note: Do NOT combine DETACHED_PROCESS (0x00000008) with CREATE_NO_WINDOW or powershell.exe.
# On Windows they are mutually exclusive; from a windowless (console=False) parent process,
# DETACHED_PROCESS leaves Windows PowerShell 5.1 ConsoleHost without a console host and it
# exits immediately with code 0 without running the update script.
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000


def resolve_powershell_exe() -> str:
    """Return the full Windows PowerShell 5.1 path when available, else 'powershell.exe'."""
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if system_root:
        candidate = (
            Path(system_root)
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        )
        if candidate.is_file():
            return str(candidate)
    return "powershell.exe"


def updater_creationflags(platform: str | None = None) -> int:
    """Return Windows creation flags for spawning the detached PowerShell update helper."""
    plat = sys.platform if platform is None else platform
    if plat == "win32":
        return _CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW
    return 0


def resolve_helper_cwd(staging_root: Path, data_dir: Path) -> Path:
    """Pick a safe working directory outside both install_dir and staging_root."""
    parent = staging_root.parent
    if parent != staging_root and parent.is_dir():
        return parent
    return data_dir


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _ps_quote(value: str) -> str:
    """Escape a string as a PowerShell single-quoted literal."""
    return "'" + str(value).replace("'", "''") + "'"


class ActiveWorkTracker:
    """Thread-safe tracker for in-flight long-running tasks (LLM, sync, extraction)."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._counts: dict[str, int] = {}
        self._total: int = 0

    @contextmanager
    def track(self, label: str) -> Iterator[None]:
        key = str(label or "task")
        with self._cond:
            self._counts[key] = self._counts.get(key, 0) + 1
            self._total += 1
        try:
            yield
        finally:
            with self._cond:
                cur = self._counts.get(key, 0) - 1
                if cur <= 0:
                    self._counts.pop(key, None)
                else:
                    self._counts[key] = cur
                self._total = max(0, self._total - 1)
                if self._total == 0:
                    self._cond.notify_all()

    def busy_tasks(self) -> list[str]:
        with self._cond:
            return sorted(label for label, count in self._counts.items() if count > 0)

    def is_busy(self) -> bool:
        with self._cond:
            return self._total > 0

    def wait_idle(self, timeout: float = 20.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while self._total > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=remaining)
            return True


def parse_semver(version_str: str) -> tuple[int, int, int] | None:
    """Parse ``vX.Y.Z`` / ``X.Y.Z`` (ignoring pre-release/build suffix) into a 3-tuple."""
    raw = (version_str or "").strip()
    if not raw:
        return None
    m = _SEMVER_RE.match(raw)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def is_newer_version(candidate: str, current: str) -> bool:
    """Return True if ``candidate`` has a strictly higher base SemVer than ``current``."""
    cand_tuple = parse_semver(candidate)
    curr_tuple = parse_semver(current)
    if cand_tuple is None or curr_tuple is None:
        return False
    return cand_tuple > curr_tuple


def parse_sha256sums(text: str, filename: str) -> Optional[str]:
    """Extract the expected lowercase SHA-256 hex digest for ``filename`` from SHA256SUMS.txt."""
    target_name = (filename or "").strip()
    if not text or not target_name:
        return None
    target_lower = target_name.lower()
    target_base = Path(target_name).name.lower()

    for line in text.splitlines():
        m = _SHA256_LINE_RE.match(line)
        if not m:
            continue
        digest = m.group(1).lower()
        entry = m.group(2).strip().replace("\\", "/")
        entry_lower = entry.lower()
        entry_base = Path(entry).name.lower()
        if entry_lower == target_lower or entry_base == target_base:
            return digest
    return None


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> Path:
    """Safely extract ``zip_path`` into ``dest_dir`` with strict Zip-Slip protection.

    Returns the directory containing ``WorkTrace.exe`` (supports flat archive or a
    single top-level folder such as ``WorkTrace/``).
    """
    src = Path(zip_path)
    if not src.exists():
        raise FileNotFoundError(f"Zip file not found: {src}")

    dest_root = Path(dest_dir).resolve()
    if dest_root.exists():
        shutil.rmtree(dest_root, ignore_errors=True)
    dest_root.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(src, "r") as zf:
        for info in zf.infolist():
            member_name = info.filename.replace("\\", "/")
            if not member_name or member_name.startswith("/"):
                raise ValueError(f"Unsafe zip member path (absolute): {info.filename!r}")
            # Reject Windows drive letters like C:...
            if len(member_name) >= 2 and member_name[1] == ":":
                raise ValueError(f"Unsafe zip member path (drive): {info.filename!r}")

            resolved = (dest_root / member_name).resolve()
            if not resolved.is_relative_to(dest_root):
                raise ValueError(f"Zip-Slip path traversal detected: {info.filename!r}")

            if info.is_dir():
                resolved.mkdir(parents=True, exist_ok=True)
            else:
                resolved.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src_fh, open(resolved, "wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh)

    direct_exe = dest_root / "WorkTrace.exe"
    if direct_exe.is_file():
        return dest_root

    # Single top-level folder (e.g. WorkTrace/WorkTrace.exe)
    top_entries = [p for p in dest_root.iterdir()]
    if len(top_entries) == 1 and top_entries[0].is_dir():
        nested_exe = top_entries[0] / "WorkTrace.exe"
        if nested_exe.is_file():
            return top_entries[0]

    # Fallback: reject if exe not found at root or single top-level directory
    raise ValueError("Extracted archive does not contain WorkTrace.exe")


def build_updater_script(
    old_pid: int,
    install_dir: str | Path,
    staging_dir: str | Path,
    staging_root: str | Path,
    exe_name: str,
    restart_args: list[str] | None,
    health_url: str,
    log_path: str | Path,
) -> str:
    """Generate a self-contained PowerShell 5.1 atomic swap + rollback script."""
    install_dir_str = str(install_dir)
    staging_dir_str = str(staging_dir)
    staging_root_str = str(staging_root)
    log_path_str = str(log_path)
    args_items = ", ".join(_ps_quote(a) for a in (restart_args or []))
    restart_args_literal = f"@({args_items})"

    return f"""$ErrorActionPreference = 'Stop'

$OldPid = {int(old_pid)}
$InstallDir = {_ps_quote(install_dir_str)}.TrimEnd('\\')
$StagingDir = {_ps_quote(staging_dir_str)}.TrimEnd('\\')
$StagingRoot = {_ps_quote(staging_root_str)}.TrimEnd('\\')
$ExeName = {_ps_quote(exe_name)}
$RestartArgs = {restart_args_literal}
$HealthUrl = {_ps_quote(health_url)}
$LogPath = {_ps_quote(log_path_str)}

$SafeWorkDir = Split-Path -Parent $StagingRoot
if (-not $SafeWorkDir -or -not (Test-Path -LiteralPath $SafeWorkDir)) {{
    $SafeWorkDir = $env:TEMP
}}
if ($SafeWorkDir -and (Test-Path -LiteralPath $SafeWorkDir)) {{
    try {{ Set-Location -LiteralPath $SafeWorkDir }} catch {{}}
    try {{ [System.IO.Directory]::SetCurrentDirectory($SafeWorkDir) }} catch {{}}
}}

$BackupDir = "$InstallDir.bak"
$FailedDir = "$InstallDir.failed"
$TargetExe = Join-Path $InstallDir $ExeName
$ProcessBaseName = [System.IO.Path]::GetFileNameWithoutExtension($ExeName)

function Write-Log {{
    param([string]$Message)
    $ts = [DateTime]::UtcNow.ToString('o')
    $line = "[$ts] $Message"
    try {{
        $logParent = Split-Path -Parent $LogPath
        if ($logParent -and -not (Test-Path -LiteralPath $logParent)) {{
            New-Item -ItemType Directory -Path $logParent -Force | Out-Null
        }}
        Add-Content -LiteralPath $LogPath -Value $line -Encoding UTF8
    }} catch {{
    }}
}}

function Get-InstallProcesses {{
    $normInstall = $InstallDir.TrimEnd('\\').ToLowerInvariant()
    $matches = @()
    try {{
        $procs = Get-Process -Name $ProcessBaseName -ErrorAction SilentlyContinue
        foreach ($p in $procs) {{
            if ($p.Id -eq $PID) {{ continue }}
            try {{
                $pPath = $p.Path
                if ($pPath -and $pPath.ToLowerInvariant().StartsWith($normInstall)) {{
                    $matches += $p
                }}
            }} catch {{
            }}
        }}
    }} catch {{
    }}
    return $matches
}}

function Stop-InstallProcesses {{
    $procs = Get-InstallProcesses
    foreach ($p in $procs) {{
        try {{
            Write-Log "Force stopping lingering process PID=$($p.Id)"
            Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        }} catch {{
        }}
    }}
}}

function Format-ProcessArgument {{
    param([string]$Arg)
    if ($Arg -eq '') {{ return '""' }}
    if ($Arg -match '[\\s"]') {{
        return '"' + ($Arg -replace '(\\\\*)"', '$1$1\\"' -replace '(\\\\+)$', '$1$1') + '"'
    }}
    return $Arg
}}

function Start-AppExe {{
    if (-not (Test-Path -LiteralPath $TargetExe)) {{
        Write-Log "ERROR: Target executable missing at $TargetExe"
        return $null
    }}
    if ($RestartArgs.Count -gt 0) {{
        $quotedArgs = @($RestartArgs | ForEach-Object {{ Format-ProcessArgument $_ }})
        return Start-Process -FilePath $TargetExe -ArgumentList $quotedArgs -WorkingDirectory $InstallDir -WindowStyle Hidden -PassThru
    }} else {{
        return Start-Process -FilePath $TargetExe -WorkingDirectory $InstallDir -WindowStyle Hidden -PassThru
    }}
}}

Write-Log "UPDATE_START old_pid=$OldPid install_dir=$InstallDir staging_dir=$StagingDir"

# 1. Wait up to 30s for old PID and lingering processes from InstallDir to exit.
$waitDeadline = (Get-Date).AddSeconds(30)
$forceDeadline = (Get-Date).AddSeconds(25)
while ((Get-Date) -lt $waitDeadline) {{
    $oldAlive = $false
    try {{
        $oldProc = Get-Process -Id $OldPid -ErrorAction SilentlyContinue
        if ($oldProc) {{ $oldAlive = $true }}
    }} catch {{
    }}
    $lingering = Get-InstallProcesses
    if (-not $oldAlive -and $lingering.Count -eq 0) {{
        break
    }}
    if ((Get-Date) -ge $forceDeadline) {{
        if ($oldAlive) {{
            try {{
                Write-Log "Force stopping old PID=$OldPid"
                Stop-Process -Id $OldPid -Force -ErrorAction SilentlyContinue
            }} catch {{
            }}
        }}
        Stop-InstallProcesses
    }}
    Start-Sleep -Milliseconds 300
}}
Start-Sleep -Milliseconds 800

# 2. Atomic swap with retry loop for transient AV / Explorer locks.
$swapped = $false
try {{
    if (Test-Path -LiteralPath $BackupDir) {{
        Write-Log "Removing stale backup dir $BackupDir"
        Remove-Item -LiteralPath $BackupDir -Recurse -Force
    }}

    $renameOk = $false
    for ($attempt = 1; $attempt -le 10; $attempt++) {{
        try {{
            Rename-Item -LiteralPath $InstallDir -NewName (Split-Path -Leaf $BackupDir) -ErrorAction Stop
            $renameOk = $true
            break
        }} catch {{
            Write-Log "Rename attempt $attempt failed: $($_.Exception.Message)"
            Start-Sleep -Milliseconds 500
        }}
    }}
    if (-not $renameOk) {{
        throw "Failed to rename InstallDir to BackupDir after 10 attempts."
    }}
    $swapped = $true

    try {{
        Move-Item -LiteralPath $StagingDir -Destination $InstallDir -ErrorAction Stop
    }} catch {{
        Write-Log "Move-Item failed ($($_.Exception.Message)); falling back to Copy-Item"
        Copy-Item -LiteralPath $StagingDir -Destination $InstallDir -Recurse -Force -ErrorAction Stop
    }}
}} catch {{
    Write-Log "UPDATE_SWAP_FAILED: $($_.Exception.Message)"
    if ($swapped) {{
        try {{
            if (Test-Path -LiteralPath $InstallDir) {{
                Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
            }}
            if (Test-Path -LiteralPath $BackupDir) {{
                Rename-Item -LiteralPath $BackupDir -NewName (Split-Path -Leaf $InstallDir) -ErrorAction Stop
            }}
        }} catch {{
            Write-Log "ERROR restoring backup after swap failure: $($_.Exception.Message)"
        }}
    }}
    try {{ Start-AppExe | Out-Null }} catch {{ Write-Log "Failed to restart exe after rollback: $($_.Exception.Message)" }}
    Write-Log "UPDATE_ROLLED_BACK"
    exit 1
}}

# 3. Launch new executable with preserved restart arguments.
Write-Log "Launching updated executable $TargetExe"
try {{
    Start-AppExe | Out-Null
}} catch {{
    Write-Log "Failed to launch updated exe: $($_.Exception.Message)"
}}

# 4. Health check loop (up to 30s).
$healthy = $false
if ($HealthUrl) {{
    $healthDeadline = (Get-Date).AddSeconds(30)
    while ((Get-Date) -lt $healthDeadline) {{
        try {{
            $resp = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -eq 200) {{
                $healthy = $true
                break
            }}
        }} catch {{
        }}
        Start-Sleep -Milliseconds 500
    }}
}} else {{
    Start-Sleep -Seconds 2
    $healthy = $true
}}

if ($healthy) {{
    Write-Log "Health check passed."
    try {{
        if (Test-Path -LiteralPath $BackupDir) {{
            Remove-Item -LiteralPath $BackupDir -Recurse -Force -ErrorAction SilentlyContinue
        }}
    }} catch {{
    }}
    try {{
        if (Test-Path -LiteralPath $StagingRoot) {{
            Remove-Item -LiteralPath $StagingRoot -Recurse -Force -ErrorAction SilentlyContinue
        }}
    }} catch {{
    }}
    Write-Log "UPDATE_SUCCESS"
    exit 0
}} else {{
    Write-Log "Health check FAILED after 30s; initiating rollback."
    Stop-InstallProcesses
    Start-Sleep -Milliseconds 500
    try {{
        if (Test-Path -LiteralPath $FailedDir) {{
            Remove-Item -LiteralPath $FailedDir -Recurse -Force -ErrorAction SilentlyContinue
        }}
        if (Test-Path -LiteralPath $InstallDir) {{
            Rename-Item -LiteralPath $InstallDir -NewName (Split-Path -Leaf $FailedDir) -ErrorAction Stop
        }}
        if (Test-Path -LiteralPath $BackupDir) {{
            Rename-Item -LiteralPath $BackupDir -NewName (Split-Path -Leaf $InstallDir) -ErrorAction Stop
        }}
    }} catch {{
        Write-Log "ERROR during rollback: $($_.Exception.Message)"
    }}
    try {{ Start-AppExe | Out-Null }} catch {{ Write-Log "Failed to restart exe after rollback: $($_.Exception.Message)" }}
    Write-Log "UPDATE_ROLLED_BACK"
    exit 2
}}
"""


class UpdateService:
    """Manages checking, downloading, verifying, staging, and applying GitHub Releases updates."""

    def __init__(
        self,
        config: AppConfig,
        current_version: str,
        data_dir: Path | str,
        work_tracker: ActiveWorkTracker,
        manager: Any = None,
        db: Any = None,
        shutdown_callback: Optional[Callable[[], None]] = None,
        restart_args: Optional[list[str]] = None,
        health_url: str = "",
        on_update_found: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._apply_lock = threading.Lock()
        self.config = config
        self.current_version = current_version
        self.data_dir = Path(data_dir)
        self.work_tracker = work_tracker
        self.manager = manager
        self.db = db
        self._shutdown_callback = shutdown_callback
        self._restart_args: list[str] = list(restart_args) if restart_args else []
        self._health_url: str = health_url
        self._on_update_found = on_update_found

        self._state: str = "idle"
        self._latest_version: str = ""
        self._target_version: str = ""
        self._release_url: str = ""
        self._release_notes: str = ""
        self._published_at: str = ""
        self._asset_name: str = ""
        self._asset_url: str = ""
        self._checksum_url: str = ""
        self._downloaded_bytes: int = 0
        self._total_bytes: int = 0
        self._progress_pct: float = 0.0
        self._staged_app_dir: str = ""
        self._staging_root: str = ""
        self._last_checked_at: str = ""
        self._last_error: str = ""
        self._download_thread: Optional[threading.Thread] = None
        self._notified_tags: set[str] = set()
        self._apply_started: bool = False

    @property
    def can_self_update(self) -> bool:
        return bool(getattr(sys, "frozen", False) and sys.platform == "win32")

    @property
    def install_dir(self) -> Optional[Path]:
        if not getattr(sys, "frozen", False):
            return None
        return Path(sys.executable).resolve().parent

    def update_config(self, cfg: AppConfig) -> None:
        with self._lock:
            self.config = cfg

    def set_shutdown_callback(self, cb: Callable[[], None]) -> None:
        with self._lock:
            self._shutdown_callback = cb

    def set_runtime_context(
        self,
        *,
        restart_args: Optional[list[str]] = None,
        health_url: Optional[str] = None,
        on_update_found: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        with self._lock:
            if restart_args is not None:
                self._restart_args = list(restart_args)
            if health_url is not None:
                self._health_url = health_url
            if on_update_found is not None:
                self._on_update_found = on_update_found

    def brief_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "current_version": self.current_version,
                "latest_version": self._latest_version,
                "has_update": self._state
                in ("update_available", "downloading", "verifying", "ready_to_install", "quiescing", "applying"),
                "can_self_update": self.can_self_update,
                "progress_pct": round(self._progress_pct, 1),
            }

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "state": self._state,
                "enabled": bool(self.config.update.enabled),
                "repo": self.config.update.repo,
                "current_version": self.current_version,
                "latest_version": self._latest_version,
                "target_version": self._target_version,
                "has_update": self._state
                in ("update_available", "downloading", "verifying", "ready_to_install", "quiescing", "applying"),
                "can_self_update": self.can_self_update,
                "install_dir": str(self.install_dir) if self.install_dir else None,
                "release_url": self._release_url,
                "release_notes": self._release_notes,
                "published_at": self._published_at,
                "asset_name": self._asset_name,
                "asset_url": self._asset_url,
                "checksum_url": self._checksum_url,
                "downloaded_bytes": self._downloaded_bytes,
                "total_bytes": self._total_bytes,
                "progress_pct": round(self._progress_pct, 1),
                "staged_app_dir": self._staged_app_dir,
                "last_checked_at": self._last_checked_at,
                "last_error": self._last_error,
                "busy_tasks": self.work_tracker.busy_tasks(),
            }

    def _apply_proxy_prefix(self, url: str) -> str:
        prefix = (self.config.update.download_proxy_prefix or "").strip()
        if not prefix or not url:
            return url
        normalized_prefix = prefix.rstrip("/")
        if url.startswith(normalized_prefix + "/") or url == normalized_prefix:
            return url
        return f"{normalized_prefix}/{url}"

    def _extract_tag_from_location(self, location: str) -> Optional[str]:
        if not location:
            return None
        m = _TAG_LOCATION_RE.search(location)
        if not m:
            return None
        return urllib.parse.unquote(m.group(1)).strip() or None

    def _deterministic_assets(self, repo: str, tag: str) -> tuple[str, str, str, str]:
        asset_name = f"WorkTrace-{tag}-windows-x64.zip"
        asset_url = f"https://github.com/{repo}/releases/download/{tag}/{asset_name}"
        checksum_url = f"https://github.com/{repo}/releases/download/{tag}/SHA256SUMS.txt"
        release_url = f"https://github.com/{repo}/releases/tag/{tag}"
        return asset_name, asset_url, checksum_url, release_url

    def check_for_updates(self, force: bool = False) -> dict[str, Any]:
        """Check GitHub Releases using a zero-rate-limit 302 redirect probe first."""
        with self._lock:
            enabled = bool(self.config.update.enabled)
            repo = (self.config.update.repo or "leilei3167/worktrace").strip().strip("/")
            cur_state = self._state
            if not enabled and not force:
                return self.status()
            if cur_state in ("downloading", "verifying", "quiescing", "applying"):
                return self.status()
            self._state = "checking"
            self._last_error = ""

        latest_redirect_url = f"https://github.com/{repo}/releases/latest"
        headers = {
            "User-Agent": f"WorkTrace/{self.current_version}",
            "Accept": "application/vnd.github+json",
        }
        redirect_tag: Optional[str] = None
        notify_payload: Optional[dict[str, Any]] = None

        try:
            with httpx.Client(
                timeout=15.0, follow_redirects=False, trust_env=True, headers=headers
            ) as client:
                try:
                    resp = client.head(latest_redirect_url)
                    if resp.status_code in (403, 405, 501) or (
                        resp.status_code in (301, 302, 303, 307, 308)
                        and not resp.headers.get("location")
                    ):
                        resp = client.get(latest_redirect_url)
                    if resp.status_code in (301, 302, 303, 307, 308):
                        redirect_tag = self._extract_tag_from_location(
                            resp.headers.get("location", "")
                        )
                except httpx.HTTPError as exc:
                    logger.debug("Redirect probe failed: %s", exc)

                checked_at = _now_iso()

                # Zero-rate-limit fast path: up-to-date skips api.github.com completely.
                if redirect_tag and not is_newer_version(redirect_tag, self.current_version):
                    with self._lock:
                        self._state = "up_to_date"
                        self._latest_version = redirect_tag
                        self._release_url = f"https://github.com/{repo}/releases/tag/{redirect_tag}"
                        self._last_checked_at = checked_at
                        self._last_error = ""
                    return self.status()

                api_url = (
                    f"https://api.github.com/repos/{repo}/releases/tags/{urllib.parse.quote(redirect_tag)}"
                    if redirect_tag
                    else f"https://api.github.com/repos/{repo}/releases/latest"
                )

                tag = redirect_tag or ""
                body = ""
                published_at = ""
                release_url = ""
                asset_name = ""
                asset_url = ""
                checksum_url = ""

                api_ok = False
                try:
                    api_resp = client.get(api_url, follow_redirects=True)
                    if api_resp.status_code == 200:
                        data = api_resp.json()
                        tag = str(data.get("tag_name") or tag).strip()
                        body = str(data.get("body") or "")
                        published_at = str(data.get("published_at") or "")
                        release_url = str(data.get("html_url") or "")
                        assets = data.get("assets") or []
                        zip_assets: list[dict[str, Any]] = []
                        for asset in assets:
                            a_name = str(asset.get("name") or "")
                            a_url = str(asset.get("browser_download_url") or "")
                            a_low = a_name.lower()
                            if a_low == "sha256sums.txt" or a_low.endswith("sha256sums.txt"):
                                checksum_url = a_url
                            elif a_low.endswith(".zip"):
                                zip_assets.append({"name": a_name, "url": a_url})
                        chosen_zip = next(
                            (
                                z
                                for z in zip_assets
                                if "windows" in z["name"].lower() or "win" in z["name"].lower()
                            ),
                            zip_assets[0] if zip_assets else None,
                        )
                        if chosen_zip:
                            asset_name = chosen_zip["name"]
                            asset_url = chosen_zip["url"]
                        api_ok = True
                    else:
                        logger.warning(
                            "GitHub API release query returned %s for %s",
                            api_resp.status_code,
                            api_url,
                        )
                except (httpx.HTTPError, ValueError) as exc:
                    logger.warning("GitHub API release query failed: %s", exc)

                if not api_ok:
                    if redirect_tag:
                        asset_name, asset_url, checksum_url, release_url = (
                            self._deterministic_assets(repo, redirect_tag)
                        )
                        tag = redirect_tag
                    else:
                        with self._lock:
                            self._state = "error"
                            self._last_checked_at = checked_at
                            self._last_error = "无法连接 GitHub Releases 检查更新"
                        return self.status()

                if not tag or not is_newer_version(tag, self.current_version):
                    with self._lock:
                        self._state = "up_to_date"
                        self._latest_version = tag or self.current_version
                        self._release_url = release_url or (
                            f"https://github.com/{repo}/releases/tag/{tag}" if tag else ""
                        )
                        self._last_checked_at = checked_at
                        self._last_error = ""
                    return self.status()

                if not asset_url:
                    det_name, det_url, det_sum, det_rel = self._deterministic_assets(repo, tag)
                    asset_name = det_name
                    asset_url = det_url
                    if not checksum_url:
                        checksum_url = det_sum
                    if not release_url:
                        release_url = det_rel

                with self._lock:
                    keep_ready = (
                        self._state == "ready_to_install"
                        and self._target_version == tag
                        and bool(self._staged_app_dir)
                        and Path(self._staged_app_dir).exists()
                    )
                    self._latest_version = tag
                    self._target_version = tag
                    self._release_url = release_url
                    self._release_notes = body
                    self._published_at = published_at
                    self._asset_name = asset_name
                    self._asset_url = asset_url
                    self._checksum_url = checksum_url
                    self._last_checked_at = checked_at
                    self._last_error = ""
                    if not keep_ready:
                        self._state = "update_available"

                    should_notify = (
                        self._on_update_found is not None and tag not in self._notified_tags
                    )
                    if should_notify:
                        self._notified_tags.add(tag)
                        notify_payload = self.status()
                        cb = self._on_update_found
                    else:
                        cb = None

            if cb is not None and notify_payload is not None:
                try:
                    cb(notify_payload)
                except Exception as exc:
                    logger.debug("on_update_found callback failed: %s", exc)

            return self.status()
        except Exception as exc:
            logger.warning("Unexpected error in check_for_updates: %s", exc)
            with self._lock:
                self._state = "error"
                self._last_checked_at = _now_iso()
                self._last_error = str(exc)
            return self.status()

    def start_download(self) -> dict[str, Any]:
        """Start background download, SHA-256 verification, and safe extraction."""
        with self._lock:
            if self._state in ("downloading", "verifying"):
                return {"ok": True, "state": self._state, "message": "已在下载中"}
            if self._state == "ready_to_install":
                return {"ok": True, "state": self._state, "message": "更新包已就绪"}
            if self._state not in ("update_available", "error") or not self._asset_url:
                return {"ok": False, "error": "当前没有可下载的新版本"}

            self._state = "downloading"
            self._downloaded_bytes = 0
            self._total_bytes = 0
            self._progress_pct = 0.0
            self._last_error = ""
            self._staged_app_dir = ""

            thread = threading.Thread(
                target=self._download_and_stage,
                name="WorkTraceUpdateDownload",
                daemon=True,
            )
            self._download_thread = thread
            thread.start()
            return {"ok": True, "state": "downloading", "target_version": self._target_version}

    def _download_and_stage(self) -> None:
        with self._lock:
            tag = self._target_version or self._latest_version or "latest"
            asset_name = self._asset_name or f"WorkTrace-{tag}-windows-x64.zip"
            asset_url = self._apply_proxy_prefix(self._asset_url)
            checksum_url = self._apply_proxy_prefix(self._checksum_url) if self._checksum_url else ""

        safe_tag = _SAFE_TAG_RE.sub("_", tag).strip("_") or "latest"
        staging_root = self.data_dir / "updates" / safe_tag
        staging_root.mkdir(parents=True, exist_ok=True)
        zip_path = staging_root / asset_name
        part_path = staging_root / (asset_name + ".part")
        meta_path = staging_root / (asset_name + ".part.meta.json")
        meta_tmp_path = meta_path.with_suffix(".tmp")

        headers = {"User-Agent": f"WorkTrace/{self.current_version}"}
        can_preserve_part = bool(checksum_url)

        try:
            with httpx.Client(
                timeout=httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0),
                follow_redirects=True,
                trust_env=True,
                headers=headers,
            ) as client:
                expected_sha256: Optional[str] = None
                if checksum_url:
                    cs_resp = client.get(checksum_url)
                    if cs_resp.status_code in (429, 500, 502, 503, 504):
                        raise _ResumableDownloadError(
                            f"获取 SHA256 校验文件失败: HTTP {cs_resp.status_code}"
                        )
                    if cs_resp.status_code != 200:
                        raise _DiscardPartError("SHA256 校验失败，已中止更新")
                    expected_sha256 = parse_sha256sums(cs_resp.text, asset_name)
                    if not expected_sha256:
                        raise _DiscardPartError("SHA256 校验失败，已中止更新")

                resume_meta: Optional[_ResumeMetadata] = None
                resume_offset = 0
                already_complete = False

                if expected_sha256:
                    loaded = _load_resume_metadata(meta_path)
                    if (
                        loaded is not None
                        and loaded.asset_url == asset_url
                        and loaded.asset_name == asset_name
                        and loaded.expected_sha256 == expected_sha256
                        and part_path.is_file()
                        and not part_path.is_symlink()
                    ):
                        existing_size = part_path.stat().st_size
                        if existing_size == 0 or (
                            loaded.total_bytes > 0 and existing_size > loaded.total_bytes
                        ):
                            _cleanup_files(part_path, meta_path, meta_tmp_path)
                        elif loaded.total_bytes > 0 and existing_size == loaded.total_bytes:
                            resume_meta = loaded
                            resume_offset = existing_size
                            already_complete = True
                        else:
                            resume_meta = loaded
                            resume_offset = existing_size
                    else:
                        _cleanup_files(part_path, meta_path, meta_tmp_path)
                else:
                    can_preserve_part = False
                    _cleanup_files(part_path, meta_path, meta_tmp_path)

                if already_complete and resume_meta is not None:
                    with self._lock:
                        self._downloaded_bytes = resume_offset
                        self._total_bytes = resume_meta.total_bytes
                        self._progress_pct = 99.0
                else:
                    for _attempt in range(2):
                        req_headers: dict[str, str] = {"Accept-Encoding": "identity"}
                        if resume_offset > 0 and resume_meta is not None:
                            req_headers["Range"] = f"bytes={resume_offset}-"
                            if_range = _select_if_range(resume_meta)
                            if if_range:
                                req_headers["If-Range"] = if_range
                            with self._lock:
                                self._downloaded_bytes = resume_offset
                                self._total_bytes = resume_meta.total_bytes
                                self._progress_pct = (
                                    min(99.0, resume_offset / resume_meta.total_bytes * 100.0)
                                    if resume_meta.total_bytes > 0
                                    else 0.0
                                )

                        with client.stream("GET", asset_url, headers=req_headers) as resp:
                            status = resp.status_code

                            if status == 416 and resume_offset > 0:
                                _cleanup_files(part_path, meta_path, meta_tmp_path, zip_path)
                                resume_offset = 0
                                resume_meta = None
                                with self._lock:
                                    self._downloaded_bytes = 0
                                    self._total_bytes = 0
                                    self._progress_pct = 0.0
                                continue

                            if status == 206:
                                if resume_offset <= 0 or resume_meta is None:
                                    raise _DiscardPartError("收到非预期的 HTTP 206 响应，已清理缓存")
                                resp_etag = (resp.headers.get("etag") or "").strip()
                                resp_last_mod = (resp.headers.get("last-modified") or "").strip()
                                cr = _validate_partial_response(
                                    content_range_header=resp.headers.get("content-range"),
                                    content_length_header=resp.headers.get("content-length"),
                                    content_encoding_header=resp.headers.get("content-encoding"),
                                    resp_etag=resp_etag,
                                    resp_last_modified=resp_last_mod,
                                    expected_offset=resume_offset,
                                    meta=resume_meta,
                                )
                                total_bytes = cr.total
                                expected_response_bytes = cr.end - cr.start + 1
                                updated_meta = _ResumeMetadata(
                                    asset_url=asset_url,
                                    asset_name=asset_name,
                                    expected_sha256=expected_sha256 or "",
                                    total_bytes=total_bytes,
                                    etag=resp_etag or resume_meta.etag,
                                    last_modified=resp_last_mod or resume_meta.last_modified,
                                )
                                _save_resume_metadata(meta_path, updated_meta)
                                with self._lock:
                                    self._total_bytes = total_bytes
                                    self._downloaded_bytes = resume_offset
                                    self._progress_pct = min(
                                        99.0, resume_offset / total_bytes * 100.0
                                    )

                                received_this_response = 0
                                downloaded = resume_offset
                                with open(part_path, "r+b") as fh:
                                    fh.seek(resume_offset)
                                    fh.truncate(resume_offset)
                                    for chunk in resp.iter_bytes():
                                        if not chunk:
                                            continue
                                        received_this_response += len(chunk)
                                        if received_this_response > expected_response_bytes:
                                            raise _DiscardPartError(
                                                "断点续传响应字节超出预期范围，已清理缓存"
                                            )
                                        fh.write(chunk)
                                        downloaded = resume_offset + received_this_response
                                        with self._lock:
                                            self._downloaded_bytes = downloaded
                                            self._progress_pct = min(
                                                99.0, downloaded / total_bytes * 100.0
                                            )

                                if (
                                    received_this_response < expected_response_bytes
                                    or downloaded < total_bytes
                                ):
                                    raise _ResumableDownloadError(
                                        "下载中断，已保留已完成部分，可重试续传"
                                    )
                                break

                            if status == 200:
                                raw_cl = resp.headers.get("content-length")
                                if raw_cl is not None:
                                    stripped_cl = raw_cl.strip()
                                    if not stripped_cl.isdigit():
                                        raise _DiscardPartError("服务器返回无效的 Content-Length")
                                    total_bytes = int(stripped_cl)
                                else:
                                    total_bytes = 0

                                resp_etag = (resp.headers.get("etag") or "").strip()
                                resp_last_mod = (resp.headers.get("last-modified") or "").strip()
                                if expected_sha256:
                                    _save_resume_metadata(
                                        meta_path,
                                        _ResumeMetadata(
                                            asset_url=asset_url,
                                            asset_name=asset_name,
                                            expected_sha256=expected_sha256,
                                            total_bytes=total_bytes,
                                            etag=resp_etag,
                                            last_modified=resp_last_mod,
                                        ),
                                    )
                                else:
                                    _cleanup_files(meta_path, meta_tmp_path)

                                with self._lock:
                                    self._total_bytes = total_bytes
                                    self._downloaded_bytes = 0
                                    self._progress_pct = 0.0

                                downloaded = 0
                                with open(part_path, "wb") as fh:
                                    for chunk in resp.iter_bytes():
                                        if not chunk:
                                            continue
                                        if total_bytes > 0 and downloaded + len(chunk) > total_bytes:
                                            raise _DiscardPartError(
                                                "下载数据超出声明大小，已清理缓存"
                                            )
                                        fh.write(chunk)
                                        downloaded += len(chunk)
                                        pct = (
                                            (downloaded / total_bytes * 100.0)
                                            if total_bytes > 0
                                            else 0.0
                                        )
                                        with self._lock:
                                            self._downloaded_bytes = downloaded
                                            self._progress_pct = (
                                                min(99.0, pct) if total_bytes > 0 else 0.0
                                            )

                                if total_bytes > 0 and downloaded < total_bytes:
                                    raise _ResumableDownloadError(
                                        "下载中断，已保留已完成部分，可重试续传"
                                    )
                                break

                            if status in (429, 500, 502, 503, 504):
                                raise _ResumableDownloadError(f"下载失败: HTTP {status}")
                            raise _DiscardPartError(f"下载失败: HTTP {status}")

                with self._lock:
                    self._state = "verifying"
                    self._progress_pct = 99.0

                if expected_sha256:
                    actual_sha256 = _sha256_file(part_path)
                    if actual_sha256 != expected_sha256:
                        raise _DiscardPartError("SHA256 校验失败，已中止更新")

                if part_path.exists():
                    part_path.replace(zip_path)
                _cleanup_files(meta_path, meta_tmp_path)

            extracted_app_dir = safe_extract_zip(zip_path, staging_root / "extracted")
            with self._lock:
                self._state = "ready_to_install"
                self._staging_root = str(staging_root)
                self._staged_app_dir = str(extracted_app_dir)
                self._progress_pct = 100.0
                self._last_error = ""
        except (_ResumableDownloadError, httpx.TransportError, httpx.StreamError) as exc:
            logger.warning("Update download interrupted: %s", exc)
            keep_partial = (
                can_preserve_part
                and part_path.is_file()
                and not part_path.is_symlink()
                and part_path.stat().st_size > 0
                and meta_path.is_file()
            )
            if keep_partial:
                _cleanup_files(meta_tmp_path, zip_path)
            else:
                _cleanup_files(part_path, meta_path, meta_tmp_path, zip_path)
            with self._lock:
                self._state = "error"
                self._last_error = str(exc)
        except Exception as exc:
            logger.warning("Update download/stage failed: %s", exc)
            _cleanup_files(part_path, meta_path, meta_tmp_path, zip_path)
            with self._lock:
                self._state = "error"
                self._last_error = str(exc)

    def apply_update(self, wait_timeout_sec: float = 20.0) -> dict[str, Any]:
        """Begin graceful drain, close DB with WAL checkpoint, and spawn the swap helper."""
        if not self.can_self_update:
            return {
                "ok": False,
                "error": "当前为源码开发模式，仅打包版 WorkTrace.exe 支持一键自动替换；请使用 git pull 更新。",
            }

        with self._apply_lock:
            with self._lock:
                if self._apply_started or self._state in ("quiescing", "applying"):
                    return {"ok": False, "error": "正在执行更新，请勿重复操作"}
                staged_dir = Path(self._staged_app_dir) if self._staged_app_dir else None
                if (
                    self._state != "ready_to_install"
                    or staged_dir is None
                    or not staged_dir.exists()
                ):
                    return {"ok": False, "error": "更新包尚未准备就绪，请先下载校验完成"}

                self._apply_started = True
                self._state = "quiescing"
                target_version = self._target_version
                busy_tasks = self.work_tracker.busy_tasks()

        if self.manager is not None and hasattr(self.manager, "begin_draining"):
            try:
                self.manager.begin_draining()
            except Exception as exc:
                logger.warning("manager.begin_draining() failed: %s", exc)

        worker = threading.Thread(
            target=self._graceful_apply_worker,
            args=(float(wait_timeout_sec),),
            name="WorkTraceGracefulApply",
            daemon=True,
        )
        worker.start()

        return {
            "ok": True,
            "state": "quiescing",
            "target_version": target_version,
            "busy_tasks": busy_tasks,
        }

    def _graceful_apply_worker(self, wait_timeout_sec: float) -> None:
        # 1. Give HTTP 200 response time to flush to the browser.
        time.sleep(0.4)

        # 2. Wait for in-flight tasks (LLM calls, syncs, etc.).
        idle = self.work_tracker.wait_idle(timeout=wait_timeout_sec)
        if not idle:
            logger.warning(
                "Proceeding with update after wait_idle timeout; remaining tasks: %s",
                self.work_tracker.busy_tasks(),
            )

        # 3. Stop collectors & maintenance loop, write daily memory, close DB (WAL checkpoint).
        if self.manager is not None:
            try:
                self.manager.stop_all()
            except Exception as exc:
                logger.warning("manager.stop_all() failed during update: %s", exc)
            try:
                if hasattr(self.manager, "aggregator"):
                    self.manager.aggregator.write_daily_memory()
            except Exception as exc:
                logger.warning("write_daily_memory() failed during update: %s", exc)

        if self.db is not None:
            try:
                self.db.close()
            except Exception as exc:
                logger.warning("db.close() failed during update: %s", exc)

        # 4. Write UTF-8-BOM apply_update.ps1 to staging root.
        with self._lock:
            staged_app_dir = Path(self._staged_app_dir)
            staging_root = (
                Path(self._staging_root)
                if self._staging_root
                else staged_app_dir.parent
            )
            restart_args = list(self._restart_args)
            health_url = self._health_url
            shutdown_cb = self._shutdown_callback

        install_dir = self.install_dir or Path(sys.executable).resolve().parent
        exe_name = Path(sys.executable).name or "WorkTrace.exe"
        log_path = self.data_dir / "logs" / "updater.log"
        script_path = staging_root / "apply_update.ps1"
        staging_root.mkdir(parents=True, exist_ok=True)

        script_text = build_updater_script(
            old_pid=os.getpid(),
            install_dir=install_dir,
            staging_dir=staged_app_dir,
            staging_root=staging_root,
            exe_name=exe_name,
            restart_args=restart_args,
            health_url=health_url,
            log_path=log_path,
        )
        script_path.write_text(script_text, encoding="utf-8-sig")

        # 5. Update state to applying and log helper spawn details.
        helper_cwd = resolve_helper_cwd(staging_root, self.data_dir)
        creationflags = updater_creationflags()
        ps_exe = resolve_powershell_exe()
        logger.info(
            "Spawning update helper script=%s ps=%s cwd=%s flags=0x%x",
            script_path,
            ps_exe,
            helper_cwd,
            creationflags,
        )
        with self._lock:
            self._state = "applying"

        # 6. Flush logging & stdio streams.
        try:
            logging.shutdown()
        except Exception:
            pass
        for stream in (sys.stdout, sys.stderr):
            try:
                if stream is not None:
                    stream.flush()
            except Exception:
                pass

        # 7. Spawn hidden PowerShell helper outside install_dir and staging_root.
        try:
            subprocess.Popen(
                [
                    ps_exe,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-WindowStyle",
                    "Hidden",
                    "-File",
                    str(script_path),
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                cwd=str(helper_cwd),
                close_fds=True,
                creationflags=creationflags,
            )
        except Exception as exc:
            try:
                log_path.parent.mkdir(parents=True, exist_ok=True)
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write(f"[{_now_iso()}] SPAWN_FAILED: {exc}\n")
            except Exception:
                pass
            with self._lock:
                self._state = "error"
                self._last_error = f"启动更新脚本失败: {exc}"
                self._apply_started = False
            return

        # 8. Failsafe watchdog if graceful shutdown hangs after DB is closed.
        def _watchdog() -> None:
            time.sleep(12.0)
            os._exit(0)

        threading.Thread(
            target=_watchdog,
            name="WorkTraceExitWatchdog",
            daemon=True,
        ).start()

        # 9. Request graceful process shutdown.
        if shutdown_cb is not None:
            try:
                shutdown_cb()
            except Exception:
                os._exit(0)
