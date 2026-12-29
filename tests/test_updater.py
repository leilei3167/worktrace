"""Domain tests for WorkTrace auto-updater Windows helper spawning and resilience."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from worktrace.config import AppConfig
from worktrace.services.updater import (
    ActiveWorkTracker,
    UpdateService,
    build_updater_script,
    resolve_helper_cwd,
    resolve_powershell_exe,
    updater_creationflags,
)

_CREATE_NEW_PROCESS_GROUP = 0x00000200
_DETACHED_PROCESS = 0x00000008
_CREATE_NO_WINDOW = 0x08000000


def _find_pythonw() -> Path | None:
    candidates = [
        Path(sys.executable).with_name("pythonw.exe"),
        Path(__file__).resolve().parent.parent / ".venv" / "Scripts" / "pythonw.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def test_updater_creationflags_excludes_detached_process() -> None:
    win_flags = updater_creationflags("win32")
    assert win_flags & _CREATE_NEW_PROCESS_GROUP
    assert win_flags & _CREATE_NO_WINDOW
    assert (win_flags & _DETACHED_PROCESS) == 0
    assert updater_creationflags("linux") == 0


def test_resolve_powershell_exe_and_helper_cwd(tmp_path: Path) -> None:
    ps_exe = resolve_powershell_exe()
    assert ps_exe.lower().endswith("powershell.exe")

    data_dir = tmp_path / "data"
    updates_dir = data_dir / "updates"
    staging_root = updates_dir / "v0.2.6"
    staging_root.mkdir(parents=True)

    # When staging_root.parent exists, prefer it (outside both install_dir and staging_root).
    assert resolve_helper_cwd(staging_root, data_dir) == updates_dir

    # When staging_root.parent does not exist, fall back to data_dir.
    missing_parent = tmp_path / "nonexistent" / "v0.2.6"
    data_dir.mkdir(parents=True, exist_ok=True)
    assert resolve_helper_cwd(missing_parent, data_dir) == data_dir


@pytest.mark.skipif(sys.platform != "win32", reason="Windows pythonw.exe consoleless spawn test")
def test_pythonw_spawns_powershell_helper_and_survives_parent_exit(tmp_path: Path) -> None:
    pythonw = _find_pythonw()
    if pythonw is None:
        pytest.skip("pythonw.exe not available in this environment")

    marker = tmp_path / "marker.txt"
    ps_script = tmp_path / "helper.ps1"
    parent_py = tmp_path / "parent.pyw"

    ps_script.write_text(
        "\n".join(
            [
                "param([int]$OldPid, [string]$MarkerPath)",
                'Add-Content -LiteralPath $MarkerPath -Value "PS_STARTED pid=$PID old=$OldPid"',
                "$deadline = (Get-Date).AddSeconds(10)",
                "while ((Get-Date) -lt $deadline) {",
                "    if (-not (Get-Process -Id $OldPid -ErrorAction SilentlyContinue)) { break }",
                "    Start-Sleep -Milliseconds 100",
                "}",
                'Add-Content -LiteralPath $MarkerPath -Value "PS_SAW_PARENT_EXIT"',
            ]
        ),
        encoding="utf-8-sig",
    )

    repo_root = str(Path(__file__).resolve().parent.parent)
    parent_py.write_text(
        "\n".join(
            [
                "import os, subprocess, sys",
                f"sys.path.insert(0, {repo_root!r})",
                "from worktrace.services.updater import resolve_powershell_exe, updater_creationflags",
                "subprocess.Popen(",
                "    [",
                "        resolve_powershell_exe(),",
                "        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-WindowStyle', 'Hidden',",
                f"        '-File', {str(ps_script)!r}, str(os.getpid()), {str(marker)!r},",
                "    ],",
                "    stdin=subprocess.DEVNULL,",
                "    stdout=subprocess.DEVNULL,",
                "    stderr=subprocess.DEVNULL,",
                f"    cwd={str(tmp_path)!r},",
                "    close_fds=True,",
                "    creationflags=updater_creationflags(),",
                ")",
                f"with open({str(marker)!r}, 'a', encoding='utf-8') as f:",
                "    f.write(f'PARENT_EXITING pid={os.getpid()}\\n')",
                "os._exit(0)",
            ]
        ),
        encoding="utf-8",
    )

    proc = subprocess.run([str(pythonw), str(parent_py)], timeout=10, check=False)
    assert proc.returncode == 0

    deadline = time.monotonic() + 10.0
    content = ""
    while time.monotonic() < deadline:
        if marker.exists():
            content = marker.read_text(encoding="utf-8", errors="replace")
            if "PS_SAW_PARENT_EXIT" in content:
                break
        time.sleep(0.1)

    assert "PARENT_EXITING" in content, f"Parent did not run; marker={content!r}"
    assert "PS_STARTED" in content, f"PowerShell helper never started; marker={content!r}"
    assert "PS_SAW_PARENT_EXIT" in content, f"PowerShell did not survive parent exit; marker={content!r}"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell swap test")
def test_build_updater_script_swaps_install_dir_even_when_launched_from_install_dir(
    tmp_path: Path,
) -> None:
    # Obtain a PID that has already exited so the script does not wait 30s.
    exited = subprocess.Popen([sys.executable, "-c", "pass"])
    dead_pid = exited.pid
    exited.wait(timeout=10)

    install_dir = tmp_path / "WorkTrace"
    install_dir.mkdir()
    (install_dir / "WorkTrace.exe").write_bytes(b"old-exe")
    (install_dir / "version.txt").write_text("0.2.4", encoding="utf-8")

    staging_root = tmp_path / "updates" / "v0.2.5"
    staging_dir = staging_root / "extracted"
    staging_dir.mkdir(parents=True)
    (staging_dir / "WorkTrace.exe").write_bytes(b"new-exe")
    (staging_dir / "version.txt").write_text("0.2.5", encoding="utf-8")

    log_path = tmp_path / "logs" / "updater.log"
    script_text = build_updater_script(
        old_pid=dead_pid,
        install_dir=str(install_dir) + "\\",
        staging_dir=staging_dir,
        staging_root=staging_root,
        exe_name="WorkTrace.exe",
        restart_args=["--tray"],
        health_url="",
        log_path=log_path,
    )
    script_file = staging_root / "apply_update.ps1"
    script_file.write_text(script_text, encoding="utf-8-sig")

    # Launch PowerShell with cwd=install_dir to simulate inherited CWD lock.
    proc = subprocess.run(
        [
            resolve_powershell_exe(),
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script_file),
        ],
        cwd=str(install_dir),
        capture_output=True,
        text=True,
        timeout=30,
    )

    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    assert proc.returncode == 0, f"stderr={proc.stderr}\nlog={log_text}"
    assert "UPDATE_SUCCESS" in log_text, f"log={log_text}"
    assert (install_dir / "version.txt").read_text(encoding="utf-8") == "0.2.5"
    assert not (tmp_path / "WorkTrace.bak").exists()
    assert not staging_root.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell AST validation")
def test_build_updater_script_quotes_restart_args_with_spaces_and_uses_30s_health_check(
    tmp_path: Path,
) -> None:
    script = build_updater_script(
        old_pid=12345,
        install_dir=r"C:\Program Files\WorkTrace's Dir\\",
        staging_dir=r"C:\Users\me\AppData\Local\WorkTrace\updates\v0.2.6\extracted",
        staging_root=r"C:\Users\me\AppData\Local\WorkTrace\updates\v0.2.6",
        exe_name="WorkTrace.exe",
        restart_args=["--tray", "--data-dir", r"C:\My Data\Work's Trace"],
        health_url="http://127.0.0.1:18765/api/status",
        log_path=r"C:\Users\me\AppData\Local\WorkTrace\logs\updater.log",
    )
    assert ".TrimEnd('\\')" in script
    assert "AddSeconds(30)" in script
    assert "Set-Location -LiteralPath $SafeWorkDir" in script
    assert "Format-ProcessArgument" in script or "ArgumentList $quotedArgs" in script

    script_file = tmp_path / "apply_update.ps1"
    script_file.write_text(script, encoding="utf-8-sig")

    ps_cmd = (
        "$tokens = $null; $errors = $null; "
        f"$text = Get-Content -LiteralPath '{script_file}' -Raw; "
        "[System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$tokens, [ref]$errors) | Out-Null; "
        "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 } else { Write-Output 'OK' }"
    )
    proc = subprocess.run(
        [resolve_powershell_exe(), "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"PS syntax error: {proc.stderr}\n{proc.stdout}"
    assert "OK" in proc.stdout


def _make_ready_update_service(tmp_path: Path, shutdown_cb) -> UpdateService:
    staging_root = tmp_path / "updates" / "v0.2.6"
    staged_dir = staging_root / "extracted"
    staged_dir.mkdir(parents=True)
    (staged_dir / "WorkTrace.exe").write_bytes(b"MZ")

    svc = UpdateService(
        AppConfig(),
        "0.2.5",
        tmp_path,
        ActiveWorkTracker(),
        manager=MagicMock(),
        db=MagicMock(),
        shutdown_callback=shutdown_cb,
    )
    svc._state = "ready_to_install"
    svc._target_version = "v0.2.6"
    svc._latest_version = "v0.2.6"
    svc._staging_root = str(staging_root)
    svc._staged_app_dir = str(staged_dir)
    return svc


def _run_inline_apply_threads(*, target=None, args=(), name=None, daemon=None):
    mock_thread = MagicMock()
    if name == "WorkTraceExitWatchdog":
        return mock_thread
    mock_thread.start.side_effect = lambda: target(*args)
    return mock_thread


def test_graceful_apply_worker_handles_popen_failure(tmp_path: Path) -> None:
    shutdown_called = False

    def _shutdown() -> None:
        nonlocal shutdown_called
        shutdown_called = True

    svc = _make_ready_update_service(tmp_path, _shutdown)

    with (
        patch.object(UpdateService, "can_self_update", property(lambda self: True)),
        patch("worktrace.services.updater.subprocess.Popen", side_effect=OSError("spawn failed")),
        patch("worktrace.services.updater.threading.Thread", side_effect=_run_inline_apply_threads),
        patch("worktrace.services.updater.logging.shutdown"),
    ):
        res = svc.apply_update(wait_timeout_sec=1.0)

    assert res["ok"] is True
    assert shutdown_called is False
    st = svc.status()
    assert st["state"] == "error"
    assert "spawn failed" in st["last_error"]
    assert svc._apply_started is False

    log_path = tmp_path / "logs" / "updater.log"
    assert log_path.exists()
    assert "SPAWN_FAILED" in log_path.read_text(encoding="utf-8", errors="replace")


def test_graceful_apply_worker_passes_safe_cwd_and_creationflags(tmp_path: Path) -> None:
    captured: dict = {}

    def _fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return MagicMock()

    svc = _make_ready_update_service(tmp_path, lambda: None)

    with (
        patch.object(UpdateService, "can_self_update", property(lambda self: True)),
        patch("worktrace.services.updater.subprocess.Popen", side_effect=_fake_popen),
        patch("worktrace.services.updater.threading.Thread", side_effect=_run_inline_apply_threads),
        patch("worktrace.services.updater.logging.shutdown"),
    ):
        res = svc.apply_update(wait_timeout_sec=1.0)

    assert res["ok"] is True
    assert captured["kwargs"]["creationflags"] == updater_creationflags()
    helper_cwd = Path(captured["kwargs"]["cwd"]).resolve()
    staging_root = (tmp_path / "updates" / "v0.2.6").resolve()
    assert helper_cwd != staging_root
    assert helper_cwd == staging_root.parent
    assert captured["cmd"][0].lower().endswith("powershell.exe")


def test_app_js_wait_for_server_restart_hardened() -> None:
    app_js = Path(__file__).resolve().parent.parent / "worktrace" / "web" / "static" / "app.js"
    text = app_js.read_text(encoding="utf-8")

    start = text.index("async function waitForServerRestart(")
    end = text.index("async function startSafeUpdate(", start)
    snippet = text[start:end]
    assert "maxWaitMs = 90000" in snippet
    assert "AbortController" in snippet
    assert 'updState === "error"' in snippet
    assert "已回滚至" in snippet
    assert "finally {" in snippet

    # Validate JS syntax if node is available.
    try:
        proc = subprocess.run(
            ["node", "--check", str(app_js)],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except FileNotFoundError:
        return
    assert proc.returncode == 0, f"app.js syntax error: {proc.stderr}"
