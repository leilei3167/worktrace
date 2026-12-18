"""Clipboard sequence-number polling collector with privacy filtering and redaction."""

from __future__ import annotations

from typing import Any, Optional

from worktrace.collectors import win32_utils
from worktrace.collectors.base import BaseCollector
from worktrace.config import AppConfig


class ClipboardCollector(BaseCollector):
    """Polls Win32 clipboard sequence numbers and persists redacted text changes."""

    name = "clipboard"

    def __init__(self, config: AppConfig, db: Any, privacy: Any) -> None:
        super().__init__(config, db, privacy)
        self._last_seq: Optional[int] = None

    def is_enabled(self, config: AppConfig) -> bool:
        return bool(config.collectors.clipboard.enabled)

    def _poll_interval_sec(self) -> float:
        return float(self._config.collectors.clipboard.poll_interval_sec)

    def _collect_once(self) -> dict[str, Any]:
        seq = win32_utils.get_clipboard_sequence_number()
        if self._last_seq is not None and seq == self._last_seq:
            return {"skipped": "unchanged_seq"}
        self._last_seq = seq

        info = win32_utils.get_foreground_window_info()
        is_pwd = win32_utils.is_focused_control_password()
        blocked, reason = self._privacy.is_blocked(
            process_name=info.process_name,
            window_title=info.window_title,
            is_password=is_pwd,
        )
        if blocked:
            return {"skipped": reason}

        raw_text = win32_utils.get_clipboard_text()
        if not raw_text or not raw_text.strip():
            return {"skipped": "empty"}

        max_len = max(1, int(self._config.collectors.clipboard.max_length))
        trimmed = raw_text[:max_len]
        redacted = self._privacy.redact(trimmed)
        safe_title = self._privacy.redact(info.window_title)

        row_id = self._db.insert_clipboard_event(
            captured_at=win32_utils.now_iso(),
            process_name=info.process_name,
            window_title=safe_title,
            content=redacted,
        )
        if row_id is None:
            return {"skipped": "duplicate_hash"}
        return {"row_id": row_id, "chars": len(redacted)}
