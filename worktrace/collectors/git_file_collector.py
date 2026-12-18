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

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_GIT_LOG_FORMAT = "%H%x1f%an%x1f%ad%x1f%D%x1f%s"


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


def discover_git_repos(watched_dirs: list[str]) -> list[Path]:
    """Discover git repositories at ``watched_dirs`` roots or 1-level children."""
    repos: list[Path] = []
    seen: set[Path] = set()

    for raw_dir in watched_dirs:
        if not raw_dir or not str(raw_dir).strip():
            continue
        root = Path(raw_dir).expanduser()
        if not root.is_dir():
            continue
        resolved_root = root.resolve()
        if (resolved_root / ".git").exists() and resolved_root not in seen:
            seen.add(resolved_root)
            repos.append(resolved_root)

        try:
            for child in sorted(resolved_root.iterdir()):
                if child.is_dir() and child.name not in IGNORED_DIR_NAMES:
                    if (child / ".git").exists() and child not in seen:
                        seen.add(child)
                        repos.append(child)
        except OSError:
            continue

    return repos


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

        repos = discover_git_repos(self._config.watched_dirs)
        commits_inserted = 0

        for repo in repos:
            branch = self._current_branch(repo)
            log_out = self._run_git(
                repo,
                ["log", "-n", "50", "--date=iso-strict", f"--pretty=format:{_GIT_LOG_FORMAT}"],
            )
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
