"""Unified lifecycle, hot-reload, and background maintenance manager for all collectors."""

from __future__ import annotations

import logging
import threading
import time
from contextlib import nullcontext
from datetime import datetime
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
_STATE_KEY_WATERMARK = "auto_card_watermark_iso"
_STATE_KEY_LAST_TRIGGERED = "auto_card_last_triggered_at"
_STATE_KEY_LAST_REASON = "auto_card_last_reason"
_STATE_KEY_EMPTY_STREAK = "auto_card_empty_streak"


def _parse_iso_dt(ts: str | None) -> Optional[datetime]:
    raw = (ts or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return dt
    except ValueError:
        return None


def _get_idle_seconds_safe() -> float:
    fn = getattr(win32_utils, "get_idle_seconds", None)
    if callable(fn):
        try:
            return float(fn() or 0.0)
        except Exception:
            return 0.0
    return 0.0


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
        work_tracker: Any = None,
        updater: Any = None,
    ) -> None:
        self._lock = threading.RLock()
        self.config = config
        self.db = db
        self.privacy = privacy
        self.data_dir = Path(data_dir) if data_dir is not None else get_data_dir()
        self.work_tracker = work_tracker
        self.updater = updater
        self._draining: bool = False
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
        self._last_auto_llm_reason: Optional[str] = None
        self._auto_card_empty_streak: int = 0
        self._last_maintenance_error: Optional[str] = None
        self._started_monotonic: float = time.monotonic()
        self._last_update_check_ts: float = 0.0
        self._update_check_thread: Optional[threading.Thread] = None
        self._init_auto_card_state()

    def attach_updater(self, updater: Any) -> None:
        with self._lock:
            self.updater = updater

    def begin_draining(self) -> None:
        with self._lock:
            self._draining = True

    def is_draining(self) -> bool:
        with self._lock:
            return self._draining

    def _init_auto_card_state(self) -> None:
        """Recover persisted watermark, elapsed time, and backoff state across restarts."""
        now_dt = datetime.now().astimezone()
        today = now_dt.date().isoformat()
        min_interval_sec = max(10, int(self.config.llm.min_trigger_interval_min or 10)) * 60

        persisted_wm = (self.db.get_state(_STATE_KEY_WATERMARK) or "").strip()
        latest_card_at = (self.db.get_latest_ai_card_created_at(today) or "").strip()
        last_triggered = (self.db.get_state(_STATE_KEY_LAST_TRIGGERED) or "").strip() or None
        last_reason = (self.db.get_state(_STATE_KEY_LAST_REASON) or "").strip() or None
        try:
            empty_streak = max(0, min(3, int(self.db.get_state(_STATE_KEY_EMPTY_STREAK, "0") or 0)))
        except ValueError:
            empty_streak = 0

        candidates: list[tuple[datetime, str]] = []
        for ts in (persisted_wm, latest_card_at):
            if not ts or not ts.startswith(today):
                continue
            dt = _parse_iso_dt(ts)
            if dt is not None:
                candidates.append((dt, ts))

        if candidates:
            best_dt, best_ts = max(candidates, key=lambda pair: pair[0])
            elapsed_sec = max(0.0, (now_dt - best_dt).total_seconds())
            self._last_auto_llm_iso = best_ts
            self._last_auto_llm_ts = time.monotonic() - elapsed_sec
        elif self.db.count_activities_since(f"{today}T00:00:00") > 0:
            self._last_auto_llm_iso = f"{today}T00:00:00"
            self._last_auto_llm_ts = time.monotonic() - float(min_interval_sec)
        else:
            self._last_auto_llm_iso = win32_utils.now_iso()
            self._last_auto_llm_ts = time.monotonic()

        self._last_auto_llm_triggered_at = last_triggered
        self._last_auto_llm_reason = last_reason
        self._auto_card_empty_streak = empty_streak

    def mark_auto_card_synced(self, reason: str = "manual", reset_streak: bool = True) -> None:
        """Advance and persist the auto-card watermark after a successful manual or API generation."""
        now_mono = time.monotonic()
        now_iso = win32_utils.now_iso()
        with self._lock:
            self._last_auto_llm_ts = now_mono
            self._last_auto_llm_iso = now_iso
            self._last_auto_llm_triggered_at = now_iso
            self._last_auto_llm_reason = reason
            if reset_streak:
                self._auto_card_empty_streak = 0
            streak = self._auto_card_empty_streak
        self.db.set_state(_STATE_KEY_WATERMARK, now_iso)
        self.db.set_state(_STATE_KEY_LAST_TRIGGERED, now_iso)
        self.db.set_state(_STATE_KEY_LAST_REASON, reason)
        self.db.set_state(_STATE_KEY_EMPTY_STREAK, str(streak))

    @staticmethod
    def _evaluate_auto_card_trigger(
        *,
        elapsed_sec: float,
        snapshot: dict[str, Any],
        idle_sec: float,
        min_events: int,
        min_interval_min: int,
        max_stale_min: int,
        empty_streak: int,
    ) -> dict[str, Any]:
        """Adaptive boundary-aware decision for auto-updating AI work cards."""
        base_interval_sec = max(10, int(min_interval_min)) * 60
        git_commits = int(snapshot.get("git_commits") or 0)
        ai_turns = int(snapshot.get("ai_turns") or 0)
        context_switched = bool(snapshot.get("context_switched"))
        focused_minutes = float(snapshot.get("focused_minutes") or 0.0)
        score = int(snapshot.get("signal_score") or 0)
        events = int(snapshot.get("meaningful_events") or 0)

        high_signal_break = (git_commits > 0 or ai_turns > 0 or context_switched)
        if empty_streak > 0 and not high_signal_break:
            effective_interval_sec = base_interval_sec * min(3, 1 + empty_streak)
        else:
            effective_interval_sec = base_interval_sec

        cooldown_remaining_sec = max(0, int(round(effective_interval_sec - elapsed_sec)))
        elapsed_min = elapsed_sec / 60.0

        should_trigger = False
        reason = "low_signal_waiting"
        if cooldown_remaining_sec > 0:
            reason = "cooldown"
        elif (git_commits >= 1 or ai_turns >= 2) and score >= 35:
            should_trigger = True
            reason = "milestone_boundary"
        elif context_switched and score >= 45:
            should_trigger = True
            reason = "context_switch"
        elif idle_sec >= 120.0 and score >= 40:
            should_trigger = True
            reason = "idle_boundary"
        elif score >= 80 or (events >= min_events and (score >= 40 or min_events < 15)):
            should_trigger = True
            reason = "threshold_reached"
        elif elapsed_min >= max(min_interval_min, max_stale_min) and score >= 25:
            should_trigger = True
            reason = "max_stale_catchup"

        return {
            "should_trigger": should_trigger,
            "reason": reason,
            "signal_score": score,
            "score_threshold": 80,
            "new_events_since_last": events,
            "effective_interval_sec": effective_interval_sec,
            "min_interval_sec": base_interval_sec,
            "cooldown_remaining_sec": cooldown_remaining_sec,
            "empty_streak": empty_streak,
            "context_switched": context_switched,
            "focused_minutes": focused_minutes,
            "git_commits": git_commits,
            "ai_turns": ai_turns,
        }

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
            if self.updater is not None and hasattr(self.updater, "update_config"):
                self.updater.update_config(new_cfg)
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

        ctx = (
            self.work_tracker.track("sync_now")
            if self.work_tracker is not None
            else nullcontext()
        )
        results: dict[str, Any] = {}
        with ctx:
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
            min_interval_min = max(10, int(self.config.llm.min_trigger_interval_min or 10))
            max_stale_min = max(min_interval_min, int(self.config.llm.max_stale_interval_min or 45))
            elapsed_sec = max(0.0, time.monotonic() - self._last_auto_llm_ts)
            last_iso = self._last_auto_llm_iso
            last_triggered_at = self._last_auto_llm_triggered_at
            last_trigger_reason = self._last_auto_llm_reason
            empty_streak = self._auto_card_empty_streak
            maint_alive = (
                self._maint_thread is not None and self._maint_thread.is_alive()
            )
            maint_error = self._last_maintenance_error

        snapshot = self.db.get_activity_signal_snapshot(last_iso)
        idle_sec = _get_idle_seconds_safe()
        decision = self._evaluate_auto_card_trigger(
            elapsed_sec=elapsed_sec,
            snapshot=snapshot,
            idle_sec=idle_sec,
            min_events=min_events,
            min_interval_min=min_interval_min,
            max_stale_min=max_stale_min,
            empty_streak=empty_streak,
        )

        return {
            "collectors": collector_status,
            "privacy_paused": paused,
            "paused_until": until.isoformat() if until is not None else None,
            "db_stats": self.db.get_stats(),
            "auto_start": auto_start,
            "llm_enabled": llm_enabled,
            "llm_auto_trigger": {
                "enabled": assist_enabled,
                "new_events_since_last": decision["new_events_since_last"],
                "min_events_to_trigger": min_events,
                "seconds_since_last": int(round(elapsed_sec)),
                "min_interval_sec": decision["min_interval_sec"],
                "cooldown_remaining_sec": decision["cooldown_remaining_sec"],
                "last_triggered_at": last_triggered_at,
                "signal_score": decision["signal_score"],
                "score_threshold": decision["score_threshold"],
                "trigger_reason": decision["reason"],
                "last_trigger_reason": last_trigger_reason,
                "effective_interval_sec": decision["effective_interval_sec"],
                "empty_streak": decision["empty_streak"],
                "context_switched": decision["context_switched"],
                "focused_minutes": decision["focused_minutes"],
                "watermark_iso": last_iso,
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
            max_stale_min = max(min_interval_min, int(self.config.llm.max_stale_interval_min or 45))
            last_auto_ts = self._last_auto_llm_ts
            last_auto_iso = self._last_auto_llm_iso
            empty_streak = self._auto_card_empty_streak

        # 1. Refresh today's daily Markdown memory every 5 minutes
        if now - self._last_memory_write_ts >= 300.0:
            self.aggregator.write_daily_memory()
            self._last_memory_write_ts = now

        # 2. Retention cleanup every 60 minutes
        if retention_days > 0 and (now - self._last_cleanup_ts >= 3600.0):
            self.db.cleanup_old_raw_data(retention_days)
            self._last_cleanup_ts = now

        # 3. Adaptive Boundary-Aware Auto-Trigger for AI Work Cards
        if (
            llm_enabled
            and assist_extraction
            and not self.privacy.is_paused()
            and not self.is_draining()
        ):
            elapsed_sec = max(0.0, now - last_auto_ts)
            snapshot = self.db.get_activity_signal_snapshot(last_auto_iso)
            idle_sec = _get_idle_seconds_safe()
            decision = self._evaluate_auto_card_trigger(
                elapsed_sec=elapsed_sec,
                snapshot=snapshot,
                idle_sec=idle_sec,
                min_events=min_events,
                min_interval_min=min_interval_min,
                max_stale_min=max_stale_min,
                empty_streak=empty_streak,
            )
            if decision["should_trigger"]:
                info = win32_utils.get_foreground_window_info()
                is_pwd = win32_utils.is_focused_control_password()
                url = win32_utils.extract_browser_url(info.hwnd, info.process_name)
                blocked, _ = self.privacy.is_blocked(
                    process_name=info.process_name,
                    window_title=info.window_title,
                    url=url or None,
                    is_password=is_pwd,
                )
                # Privacy guard only suppresses screenshot capture; DB text events are still extracted.
                screenshot_b64 = (
                    capture_redacted_screenshot_jpeg_b64()
                    if (use_multimodal and not blocked)
                    else None
                )
                window_min = max(min_interval_min, int(round(elapsed_sec / 60.0)))
                extract_ctx = (
                    self.work_tracker.track("auto_extract")
                    if self.work_tracker is not None
                    else nullcontext()
                )
                with extract_ctx:
                    res = self.llm_summarizer.extract_activity_summary(
                        window_minutes=window_min,
                        screenshot_b64=screenshot_b64,
                        since_iso=last_auto_iso,
                    )
                if isinstance(res, dict) and res.get("ok") is False:
                    # Failed LLM call: do NOT advance watermark, only bump retry timer.
                    with self._lock:
                        self._last_auto_llm_ts = now
                else:
                    triggered_iso = win32_utils.now_iso()
                    new_streak = empty_streak
                    if isinstance(res, dict):
                        changed = int(res.get("cards_created") or 0) + int(res.get("cards_updated") or 0)
                        new_streak = 0 if changed > 0 else min(3, empty_streak + 1)
                    with self._lock:
                        self._last_auto_llm_ts = now
                        self._last_auto_llm_iso = triggered_iso
                        self._last_auto_llm_triggered_at = triggered_iso
                        self._last_auto_llm_reason = decision["reason"]
                        self._auto_card_empty_streak = new_streak
                    self.db.set_state(_STATE_KEY_WATERMARK, triggered_iso)
                    self.db.set_state(_STATE_KEY_LAST_TRIGGERED, triggered_iso)
                    self.db.set_state(_STATE_KEY_LAST_REASON, decision["reason"])
                    self.db.set_state(_STATE_KEY_EMPTY_STREAK, str(new_streak))

        # 4. Periodic background update check (first after 45s, then every N hours)
        self._maybe_schedule_update_check(now)

        self._last_maintenance_error = None

    def _maybe_schedule_update_check(self, now: float) -> None:
        if self.is_draining():
            return
        with self._lock:
            updater = self.updater
            update_cfg = self.config.update
            if updater is None or not bool(update_cfg.enabled):
                return
            interval_sec = max(1, int(update_cfg.check_interval_hours or 6)) * 3600.0
            if self._update_check_thread is not None and self._update_check_thread.is_alive():
                return
            if self._last_update_check_ts == 0.0:
                if now - self._started_monotonic < 45.0:
                    return
            elif now - self._last_update_check_ts < interval_sec:
                return
            self._last_update_check_ts = now

            def _worker() -> None:
                try:
                    updater.check_for_updates(force=False)
                except Exception as exc:
                    logger.debug("Periodic update check failed: %s", exc)

            t = threading.Thread(
                target=_worker,
                name="WorkTraceUpdateCheck",
                daemon=True,
            )
            self._update_check_thread = t
            t.start()

    def _maintenance_loop(self) -> None:
        while not self._maint_stop.is_set():
            try:
                self._run_maintenance_step()
            except Exception as exc:
                self._last_maintenance_error = f"{type(exc).__name__}: {exc}"
                logger.warning("Maintenance step error: %s", self._last_maintenance_error)
            if self._maint_stop.wait(timeout=30.0):
                break
