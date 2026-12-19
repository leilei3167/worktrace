"""Local Git commit syncing and watched workspace file change collector."""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from watchdog.events import FileSystemEvent, FileSystemEventHandler
from watchdog.observers import Observer

from worktrace.collectors.base import BaseCollector
from worktrace.config import AppConfig
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB

_LOGGER = logging.getLogger("worktrace.collectors.git_file")

IGNORED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".scratch",
        "dist",
        "build",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)
_GIT_SCAN_IGNORED_DIRS: frozenset[str] = IGNORED_DIR_NAMES | frozenset({"AppData"})

COMMON_WORKSPACE_DIR_NAMES: tuple[str, ...] = (
    "Desktop",
    "work",
    "workspace",
    "projects",
    "code",
    "dev",
    "src",
    "Documents",
)

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_GIT_LOG_FORMAT = "%H%x1f%an%x1f%ad%x1f%D%x1f%s"


def detect_local_git_identity() -> dict[str, str]:
    """Detect local global Git user.name and user.email without opening a console window."""
    result = {"name": "", "email": ""}
    for key, field_name in (("user.name", "name"), ("user.email", "email")):
        try:
            proc = subprocess.run(
                ["git", "config", "--global", key],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3,
                creationflags=_CREATE_NO_WINDOW,
            )
            if proc.returncode == 0 and proc.stdout:
                result[field_name] = proc.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            continue
    return result


def discover_git_repos(watched_dirs: list[str], max_depth: int = 2) -> list[Path]:
    """Discover git repositories at ``watched_dirs`` roots or up to ``max_depth`` levels deep."""
    repos: list[Path] = []
    seen: set[Path] = set()
    depth_limit = max(0, int(max_depth))

    def _scan(directory: Path, depth: int) -> None:
        if depth > depth_limit:
            return
        try:
            resolved = directory.resolve()
        except OSError:
            return
        if (resolved / ".git").exists():
            if resolved not in seen:
                seen.add(resolved)
                repos.append(resolved)
            return
        if depth == depth_limit:
            return
        try:
            children = sorted(resolved.iterdir())
        except OSError:
            return
        for child in children:
            if not child.is_dir():
                continue
            if child.name in _GIT_SCAN_IGNORED_DIRS or child.name.startswith("."):
                continue
            _scan(child, depth + 1)

    for raw_dir in watched_dirs:
        if not raw_dir or not str(raw_dir).strip():
            continue
        root = Path(raw_dir).expanduser()
        if not root.is_dir():
            continue
        _scan(root, 0)

    return repos


def discover_common_workspace_dirs(home_dir: Optional[Path] = None) -> list[str]:
    """Return existing common workspace folders under ``home_dir`` that contain at least one Git repo."""
    base = (home_dir or Path.home()).expanduser()
    found: list[str] = []
    for name in COMMON_WORKSPACE_DIR_NAMES:
        candidate = base / name
        if not candidate.is_dir():
            continue
        if discover_git_repos([str(candidate)], max_depth=2):
            found.append(str(candidate.resolve()))
    return found


def _to_local_iso(iso_str: str) -> str:
    raw = (iso_str or "").strip()
    if raw:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone().isoformat()
        except ValueError:
            pass
    return datetime.now(timezone.utc).astimezone().isoformat()


def _is_ignored_path(path: Path) -> bool:
    """Return True if any path segment is in ``IGNORED_DIR_NAMES``."""
    return any(part in IGNORED_DIR_NAMES for part in path.parts)


class GitCommitsCollector(BaseCollector):
    """Periodically imports recent commits from local git repositories."""

    name = "git_commits"

    def is_enabled(self, config: AppConfig) -> bool:
        return config.collectors.git_commits.enabled

    def _poll_interval_sec(self) -> float:
        return max(60.0, float(self._config.collectors.git_commits.poll_interval_min) * 60.0)

    def _run_git(self, repo: Path, args: list[str]) -> Optional[str]:
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                creationflags=_CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            _LOGGER.warning("git command failed in %s: %s", repo, exc)
            return None
        if proc.returncode != 0:
            return None
        return proc.stdout

    def _current_branch(self, repo: Path) -> str:
        out = self._run_git(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
        return out.strip() if out else ""

    def _collect_once(self) -> dict[str, Any]:
        if self._privacy.is_paused():
            return {"paused": True, "repos_scanned": 0, "commits_inserted": 0}

        if self._config.watched_dirs:
            effective_dirs = self._config.watched_dirs
        elif self._config.collectors.git_commits.auto_discover_common_dirs:
            effective_dirs = discover_common_workspace_dirs()
        else:
            effective_dirs = []

        raw_author_filter = (self._config.collectors.git_commits.author_filter or "").strip()
        if raw_author_filter == "*":
            author_filters: list[str] = []
        elif raw_author_filter:
            author_filters = [a.strip() for a in raw_author_filter.split(",") if a.strip()]
        else:
            detected_name = detect_local_git_identity().get("name", "").strip()
            author_filters = [detected_name] if detected_name else []

        repos = discover_git_repos(effective_dirs, max_depth=2)
        commits_inserted = 0

        for repo in repos:
            branch = self._current_branch(repo)
            git_args = [
                "log",
                "-n",
                "50",
                "--date=iso-strict",
                f"--pretty=format:{_GIT_LOG_FORMAT}",
            ]
            for af in author_filters:
                git_args.append(f"--author={af}")
            log_out = self._run_git(repo, git_args)
            if not log_out:
                continue

            for line in log_out.splitlines():
                if not line.strip():
                    continue
                parts = line.split("\x1f")
                if len(parts) < 5:
                    continue
                commit_hash, author, date_str, refs, subject = parts[:5]
                commit_hash = commit_hash.strip()
                if not commit_hash:
                    continue

                row_id = self._db.insert_git_or_file_event(
                    timestamp=_to_local_iso(date_str),
                    event_type="git_commit",
                    repo_or_root=str(repo),
                    branch=branch,
                    commit_hash=commit_hash,
                    author=self._privacy.redact(author.strip()),
                    title_or_path=self._privacy.redact(subject.strip()),
                    detail=self._privacy.redact(refs.strip()),
                )
                if row_id is not None:
                    commits_inserted += 1

        return {
            "repos_scanned": len(repos),
            "commits_inserted": commits_inserted,
        }


class _WorkspaceEventHandler(FileSystemEventHandler):
    """Watchdog handler forwarding non-ignored file events to WorkspaceFilesCollector."""

    def __init__(self, collector: WorkspaceFilesCollector, root_dir: Path) -> None:
        super().__init__()
        self._collector = collector
        self._root_dir = root_dir

    def on_created(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._collector.record_fs_event("file_created", Path(event.src_path), self._root_dir)

    def on_modified(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._collector.record_fs_event("file_modified", Path(event.src_path), self._root_dir)

    def on_deleted(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._collector.record_fs_event("file_deleted", Path(event.src_path), self._root_dir)

    def on_moved(self, event: FileSystemEvent) -> None:
        if not event.is_directory:
            self._collector.record_fs_event("file_deleted", Path(event.src_path), self._root_dir)
            dest = getattr(event, "dest_path", None)
            if dest:
                self._collector.record_fs_event("file_created", Path(dest), self._root_dir)


class WorkspaceFilesCollector(BaseCollector):
    """Monitors configured workspace directories via watchdog with debouncing."""

    name = "workspace_files"

    def __init__(
        self,
        config: AppConfig,
        db: WorkTraceDB,
        privacy: PrivacyGuard,
    ) -> None:
        super().__init__(config=config, db=db, privacy=privacy)
        self._pending_lock = threading.Lock()
        # key: path_str -> (event_type, root_str, mono_ts, iso_ts)
        self._pending: dict[str, tuple[str, str, float, str]] = {}
        self._observer: Optional[Any] = None
        self._watched_snapshot: tuple[str, ...] = ()

    def is_enabled(self, config: AppConfig) -> bool:
        return config.collectors.workspace_files.enabled

    def _poll_interval_sec(self) -> float:
        return max(0.5, float(self._config.collectors.workspace_files.debounce_sec))

    def start(self) -> None:
        with self._lock:
            if not self.is_enabled(self._config):
                return
            self._start_observer()
            super().start()

    def stop(self, timeout: float = 5.0) -> None:
        super().stop(timeout=timeout)
        self._stop_observer(timeout=timeout)

    def update_config(self, config: AppConfig) -> None:
        super().update_config(config)
        with self._lock:
            new_dirs = tuple(config.watched_dirs)
            if self.is_running and new_dirs != self._watched_snapshot:
                self._stop_observer()
                self._start_observer()

    def _start_observer(self) -> None:
        if self._observer is not None:
            return
        dirs = [Path(d).expanduser() for d in self._config.watched_dirs if str(d).strip()]
        existing = [d.resolve() for d in dirs if d.is_dir()]
        self._watched_snapshot = tuple(self._config.watched_dirs)
        if not existing:
            return
        observer = Observer()
        for root in existing:
            handler = _WorkspaceEventHandler(self, root)
            observer.schedule(handler, str(root), recursive=True)
        observer.start()
        self._observer = observer

    def _stop_observer(self, timeout: float = 5.0) -> None:
        observer = self._observer
        self._observer = None
        if observer is not None:
            try:
                observer.stop()
                observer.join(timeout=timeout)
            except Exception as exc:
                _LOGGER.debug("Error stopping watchdog observer: %s", exc)

    def record_fs_event(self, event_type: str, path: Path, root_dir: Path) -> bool:
        """Queue a file event if not ignored and not privacy-paused. Returns True if queued."""
        if _is_ignored_path(path):
            return False
        if self._privacy.is_paused():
            return False

        now_mono = time.monotonic()
        now_iso = datetime.now(timezone.utc).astimezone().isoformat()
        key = str(path)
        with self._pending_lock:
            self._pending[key] = (event_type, str(root_dir), now_mono, now_iso)
        return True

    def flush_pending(self, force: bool = False) -> int:
        """Flush debounced file events to SQLite. Returns count of written events."""
        if self._privacy.is_paused():
            with self._pending_lock:
                self._pending.clear()
            return 0

        debounce = max(0.0, float(self._config.collectors.workspace_files.debounce_sec))
        now_mono = time.monotonic()
        ready: list[tuple[str, str, str, str]] = []

        with self._pending_lock:
            to_delete: list[str] = []
            for path_str, (ev_type, root_str, mono_ts, iso_ts) in self._pending.items():
                if force or (now_mono - mono_ts) >= debounce:
                    ready.append((path_str, ev_type, root_str, iso_ts))
                    to_delete.append(path_str)
            for k in to_delete:
                del self._pending[k]

        written = 0
        for path_str, ev_type, root_str, iso_ts in ready:
            try:
                rel_path = str(Path(path_str).relative_to(root_str))
            except ValueError:
                rel_path = path_str

            safe_rel = self._privacy.redact(rel_path)
            safe_full = self._privacy.redact(path_str)
            row_id = self._db.insert_git_or_file_event(
                timestamp=iso_ts,
                event_type=ev_type,
                repo_or_root=root_str,
                title_or_path=safe_rel,
                detail=safe_full,
            )
            if row_id is not None:
                written += 1
        return written

    def _collect_once(self) -> dict[str, Any]:
        if self._privacy.is_paused():
            with self._pending_lock:
                self._pending.clear()
            return {"paused": True, "events_written": 0}
        written = self.flush_pending(force=False)
        return {"events_written": written}
