"""Abstract base class and background loop helper for WorkTrace collectors."""

from __future__ import annotations

import logging
import threading
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Optional

from worktrace.config import AppConfig
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB


class BaseCollector(ABC):
    """Unified lifecycle and error-isolated background loop for collectors."""

    name: str = "base"

    def __init__(
        self,
        config: AppConfig,
        db: WorkTraceDB,
        privacy: PrivacyGuard,
    ) -> None:
        self._config = config
        self._db = db
        self._privacy = privacy
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_error: Optional[str] = None
        self._last_run_at: Optional[str] = None
        self._error_count: int = 0
        self._logger = logging.getLogger(f"worktrace.collectors.{self.name}")

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    @abstractmethod
    def is_enabled(self, config: AppConfig) -> bool:
        """Return True if this collector is enabled in ``config``."""

    @abstractmethod
    def _poll_interval_sec(self) -> float:
        """Return the sleep interval in seconds between background iterations."""

    @abstractmethod
    def _collect_once(self) -> dict[str, Any]:
        """Execute one collection pass. Return a summary dict."""

    def start(self) -> None:
        """Start the collector background thread if enabled and not already running."""
        with self._lock:
            if self.is_running or not self.is_enabled(self._config):
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name=f"worktrace-{self.name}",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Signal the collector to stop and wait up to ``timeout`` seconds."""
        with self._lock:
            self._stop_event.set()
            thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        with self._lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None

    def update_config(self, config: AppConfig) -> None:
        """Hot-reload configuration and start/stop the collector accordingly."""
        with self._lock:
            self._config = config
            enabled = self.is_enabled(config)
            running = self.is_running

        if enabled and not running:
            self.start()
        elif not enabled and running:
            self.stop()

    def sync_now(self) -> dict[str, Any]:
        """Run one collection pass synchronously with error isolation."""
        return self._run_safe_step()

    def status(self) -> dict[str, Any]:
        """Return current health and lifecycle status for this collector."""
        with self._lock:
            return {
                "name": self.name,
                "enabled": self.is_enabled(self._config),
                "running": self.is_running,
                "last_run_at": self._last_run_at,
                "last_error": self._last_error,
                "error_count": self._error_count,
            }

    def _run_safe_step(self) -> dict[str, Any]:
        try:
            result = self._collect_once() or {}
            with self._lock:
                self._last_run_at = datetime.now(timezone.utc).isoformat()
                self._last_error = None
            return {"ok": True, **result}
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            self._logger.warning("Collector %s error: %s", self.name, err)
            with self._lock:
                self._last_run_at = datetime.now(timezone.utc).isoformat()
                self._last_error = err
                self._error_count += 1
            return {"ok": False, "error": err}

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            self._run_safe_step()
            interval = max(0.2, float(self._poll_interval_sec()))
            if self._stop_event.wait(timeout=interval):
                break
