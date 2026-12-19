"""Unified lifecycle, hot-reload, and background maintenance manager for all collectors."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Optional

from worktrace.collectors import win32_utils
from worktrace.collectors.ai_agent_collector import AIAgentCollector
from worktrace.collectors.base import BaseCollector
from worktrace.collectors.clipboard_collector import ClipboardCollector
from worktrace.collectors.feishu_collector import (
    FeishuLocalCollector,
    FeishuOpenAPICollector,
    ImapMailCollector,
)
from worktrace.collectors.git_file_collector import (
    GitCommitsCollector,
    WorkspaceFilesCollector,
)
from worktrace.collectors.input_collector import KeyboardBufferCollector
from worktrace.collectors.ocr_collector import (
    ScreenContentCollector,
    capture_redacted_screenshot_jpeg_b64,
)
from worktrace.collectors.window_collector import WindowCollector
from worktrace.config import AppConfig, get_data_dir, save_config
from worktrace.privacy import PrivacyGuard
from worktrace.services.aggregator import WorkAggregator
from worktrace.services.llm_summarizer import LLMSummarizer
from worktrace.storage.db import WorkTraceDB

logger = logging.getLogger("worktrace.collectors.manager")

_DEFAULT_SYNC_TARGETS = ("ai_agents", "git_commits", "feishu_openapi", "imap_mail")


class CollectorManager:
    """Manages all 10 WorkTrace collectors, hot-reloading, privacy pauses, and periodic maintenance."""

    def __init__(
        self,
        config: AppConfig,
        db: WorkTraceDB,
        privacy: PrivacyGuard,
        data_dir: str | Path | None = None,
        aggregator: WorkAggregator | None = None,
        llm_summarizer: LLMSummarizer | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.config = config
        self.db = db
        self.privacy = privacy
        self.data_dir = Path(data_dir) if data_dir is not None else get_data_dir()
        self.aggregator = (
            aggregator
            if aggregator is not None
            else WorkAggregator(db, data_dir=self.data_dir)
        )
        self.llm_summarizer = (
            llm_summarizer
            if llm_summarizer is not None
            else LLMSummarizer(config, db, self.aggregator)
        )

        instances: list[BaseCollector] = [
            WindowCollector(config, db, privacy),
            ScreenContentCollector(config, db, privacy),
            KeyboardBufferCollector(config, db, privacy),
            ClipboardCollector(config, db, privacy),
            FeishuLocalCollector(config, db, privacy),
            FeishuOpenAPICollector(config, db, privacy),
            ImapMailCollector(config, db, privacy),
            GitCommitsCollector(config, db, privacy),
            WorkspaceFilesCollector(config, db, privacy),
            AIAgentCollector(config, db, privacy),
        ]
        self.collectors: dict[str, BaseCollector] = {c.name: c for c in instances}

        self._maint_stop = threading.Event()
        self._maint_thread: Optional[threading.Thread] = None
        self._started: bool = False
        self._last_memory_write_ts: float = 0.0
        self._last_cleanup_ts: float = 0.0
        self._last_auto_llm_ts: float = time.monotonic()
        self._last_auto_llm_iso: str = win32_utils.now_iso()
        self._last_auto_llm_triggered_at: Optional[str] = None
        self._last_maintenance_error: Optional[str] = None

    def start_all(self) -> None:
        """Start all enabled collectors and the background maintenance thread."""
        with self._lock:
            self._started = True
            for collector in self.collectors.values():
                if collector.is_enabled(self.config):
                    try:
                        collector.start()
                    except Exception as exc:
                        logger.warning(
                            "Failed to start collector %s: %s", collector.name, exc
                        )
            self._start_maintenance_loop()

    def stop_all(self) -> None:
        """Stop the maintenance thread and all running collectors."""
        self._stop_maintenance_loop()
        with self._lock:
            self._started = False
            collectors = list(self.collectors.values())
        for collector in collectors:
            try:
                collector.stop(timeout=3.0)
            except Exception as exc:
                logger.warning("Failed to stop collector %s: %s", collector.name, exc)

    def update_config(self, new_cfg: AppConfig) -> AppConfig:
        """Persist ``new_cfg`` and hot-reload privacy, LLM summarizer, and all collectors."""
        with self._lock:
            save_config(new_cfg, data_dir=self.data_dir)
            self.config = new_cfg
            self.privacy.update_config(new_cfg)
            self.llm_summarizer.update_config(new_cfg)
            for collector in self.collectors.values():
                try:
                    if self._started:
                        collector.update_config(new_cfg)
                    else:
                        collector._config = new_cfg
                except Exception as exc:
                    logger.warning(
                        "Failed to update_config on collector %s: %s",
                        collector.name,
                        exc,
                    )
        return new_cfg

    def pause_for(self, minutes: float = 30.0) -> dict[str, Any]:
        """Pause all collection for ``minutes`` minutes."""
        until = self.privacy.pause_for(minutes)
        return {
            "privacy_paused": True,
            "paused_until": until.isoformat(),
        }

    def resume(self) -> dict[str, Any]:
        """Immediately resume collection."""
        self.privacy.resume()
        return {
            "privacy_paused": False,
            "paused_until": None,
        }

    def sync_now(self, targets: list[str] | None = None) -> dict[str, Any]:
        """Synchronously run syncable collectors and refresh today's daily Markdown memory."""
        with self._lock:
            if targets is None:
                chosen = [
                    name
                    for name in _DEFAULT_SYNC_TARGETS
                    if name in self.collectors
                    and self.collectors[name].is_enabled(self.config)
                ]
            elif "all" in targets:
                chosen = list(self.collectors.keys())
            else:
                chosen = [name for name in targets if name in self.collectors]

        results: dict[str, Any] = {}
        for name in chosen:
            results[name] = self.collectors[name].sync_now()

        memory_path = self.aggregator.write_daily_memory()
        self._last_memory_write_ts = time.monotonic()

        return {
            "ok": True,
            "targets": chosen,
            "results": results,
            "memory_path": str(memory_path),
        }

    def status(self) -> dict[str, Any]:
        """Return live per-collector status, privacy pause state, DB stats, and auto-start flag."""
        with self._lock:
            collector_status = {
                name: collector.status() for name, collector in self.collectors.items()
            }
            paused = self.privacy.is_paused()
            until = self.privacy.paused_until()
            auto_start = bool(self.config.server.auto_start)
            llm_enabled = bool(self.config.llm.enabled)
            assist_enabled = bool(self.config.llm.enabled and self.config.llm.assist_extraction)
            min_events = max(1, int(self.config.llm.min_events_to_trigger or 20))
            min_interval_sec = max(10, int(self.config.llm.min_trigger_interval_min or 10)) * 60
            elapsed_sec = max(0.0, time.monotonic() - self._last_auto_llm_ts)
            last_iso = self._last_auto_llm_iso
            last_triggered_at = self._last_auto_llm_triggered_at
            maint_alive = (
                self._maint_thread is not None and self._maint_thread.is_alive()
            )
            maint_error = self._last_maintenance_error

        new_events_count = self.db.count_activities_since(last_iso)
        cooldown_remaining = max(0, int(round(min_interval_sec - elapsed_sec)))

        return {
            "collectors": collector_status,
            "privacy_paused": paused,
            "paused_until": until.isoformat() if until is not None else None,
            "db_stats": self.db.get_stats(),
            "auto_start": auto_start,
            "llm_enabled": llm_enabled,
            "llm_auto_trigger": {
                "enabled": assist_enabled,
                "new_events_since_last": new_events_count,
                "min_events_to_trigger": min_events,
                "seconds_since_last": int(round(elapsed_sec)),
                "min_interval_sec": min_interval_sec,
                "cooldown_remaining_sec": cooldown_remaining,
                "last_triggered_at": last_triggered_at,
            },
            "maintenance_running": maint_alive,
            "maintenance_error": maint_error,
        }

    # ------------------------------------------------------------------
    # Background maintenance thread
    # ------------------------------------------------------------------
    def _start_maintenance_loop(self) -> None:
        if self._maint_thread is not None and self._maint_thread.is_alive():
            return
        self._maint_stop.clear()
        self._maint_thread = threading.Thread(
            target=self._maintenance_loop,
            name="worktrace-maintenance",
            daemon=True,
        )
        self._maint_thread.start()

    def _stop_maintenance_loop(self) -> None:
        self._maint_stop.set()
        thread = self._maint_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        self._maint_thread = None

    def _run_maintenance_step(self) -> None:
        now = time.monotonic()
        with self._lock:
            retention_days = int(self.config.privacy.raw_retention_days)
            llm_enabled = bool(self.config.llm.enabled)
            assist_extraction = bool(self.config.llm.assist_extraction)
            use_multimodal = bool(self.config.llm.use_multimodal)
            min_events = max(1, int(self.config.llm.min_events_to_trigger or 20))
            min_interval_min = max(10, int(self.config.llm.min_trigger_interval_min or 10))
            min_interval_sec = float(min_interval_min) * 60.0
            last_auto_ts = self._last_auto_llm_ts
            last_auto_iso = self._last_auto_llm_iso

        # 1. Refresh today's daily Markdown memory every 5 minutes
        if now - self._last_memory_write_ts >= 300.0:
            self.aggregator.write_daily_memory()
            self._last_memory_write_ts = now

        # 2. Retention cleanup every 60 minutes
        if retention_days > 0 and (now - self._last_cleanup_ts >= 3600.0):
            self.db.cleanup_old_raw_data(retention_days)
            self._last_cleanup_ts = now

        # 3. Unified Dual-Condition Smart Auto-Trigger for AI Work Cards
        if llm_enabled and assist_extraction and not self.privacy.is_paused():
            elapsed_sec = now - last_auto_ts
            if elapsed_sec >= min_interval_sec:
                new_events = self.db.count_activities_since(last_auto_iso)
                if new_events >= min_events:
                    info = win32_utils.get_foreground_window_info()
                    is_pwd = win32_utils.is_focused_control_password()
                    url = win32_utils.extract_browser_url(info.hwnd, info.process_name)
                    blocked, _ = self.privacy.is_blocked(
                        process_name=info.process_name,
                        window_title=info.window_title,
                        url=url or None,
                        is_password=is_pwd,
                    )
                    if not blocked:
                        screenshot_b64 = (
                            capture_redacted_screenshot_jpeg_b64() if use_multimodal else None
                        )
                        window_min = max(min_interval_min, int(round(elapsed_sec / 60.0)))
                        self.llm_summarizer.extract_activity_summary(
                            window_minutes=window_min,
                            screenshot_b64=screenshot_b64,
                            since_iso=last_auto_iso,
                        )
                        triggered_iso = win32_utils.now_iso()
                        with self._lock:
                            self._last_auto_llm_ts = now
                            self._last_auto_llm_iso = triggered_iso
                            self._last_auto_llm_triggered_at = triggered_iso

        self._last_maintenance_error = None

    def _maintenance_loop(self) -> None:
        while not self._maint_stop.is_set():
            try:
                self._run_maintenance_step()
            except Exception as exc:
                self._last_maintenance_error = f"{type(exc).__name__}: {exc}"
                logger.warning("Maintenance step error: %s", self._last_maintenance_error)
            if self._maint_stop.wait(timeout=30.0):
                break
