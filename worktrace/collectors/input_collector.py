"""Password-safe semantic keyboard input buffer collector."""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

from worktrace.collectors import win32_utils
from worktrace.collectors.base import BaseCollector
from worktrace.config import AppConfig


class KeyboardBufferCollector(BaseCollector):
    """Aggregates printable keystrokes into semantic segments with privacy/password guards."""

    name = "keyboard_buffer"

    def __init__(self, config: AppConfig, db: Any, privacy: Any) -> None:
        super().__init__(config, db, privacy)
        self._buf_lock = threading.Lock()
        self._chars: list[str] = []
        self._started_at: Optional[str] = None
        self._last_key_time: Optional[float] = None
        self._hwnd: int = 0
        self._process_name: str = ""
        self._window_title: str = ""
        self._listener: Optional[Any] = None

    def is_enabled(self, config: AppConfig) -> bool:
        return bool(config.collectors.keyboard_buffer.enabled)

    def _poll_interval_sec(self) -> float:
        return 0.5

    def start(self) -> None:
        super().start()
        if not self.is_enabled(self._config):
            return
        with self._lock:
            if self._listener is not None:
                return
            try:
                from pynput import keyboard

                listener = keyboard.Listener(on_press=self._on_press)
                listener.daemon = True
                listener.start()
                self._listener = listener
            except Exception as exc:
                self._logger.warning("Failed to start keyboard listener: %s", exc)

    def stop(self, timeout: float = 5.0) -> None:
        with self._lock:
            listener = self._listener
            self._listener = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
        self.flush_buffer(reason="stop")
        super().stop(timeout=timeout)

    def _clear_buffer_locked(self) -> None:
        self._chars.clear()
        self._started_at = None
        self._last_key_time = None

    def _check_privacy_and_context(self) -> tuple[bool, win32_utils.WindowInfo]:
        info = win32_utils.get_foreground_window_info()
        is_pwd = win32_utils.is_focused_control_password()
        blocked, _ = self._privacy.is_blocked(
            process_name=info.process_name,
            window_title=info.window_title,
            is_password=is_pwd,
        )
        return blocked, info

    def _on_press(self, key: Any) -> None:
        try:
            char = getattr(key, "char", None)
            if isinstance(char, str) and char:
                self.handle_key_char(char)
                return
            name = getattr(key, "name", None)
            if isinstance(name, str) and name:
                self.handle_special_key(name.lower())
        except Exception:
            pass

    def handle_key_char(self, char: str) -> None:
        """Process a single printable character (also used as a test hook)."""
        if not char or (ord(char[0]) < 32 and char not in ("\t", "\n", "\r")):
            return
        if char in ("\n", "\r"):
            self.handle_special_key("enter")
            return

        blocked, info = self._check_privacy_and_context()
        if blocked:
            with self._buf_lock:
                self._clear_buffer_locked()
            return

        should_flush_window = False
        should_flush_max = False
        with self._buf_lock:
            if self._chars and (
                info.hwnd != self._hwnd
                or info.process_name != self._process_name
                or info.window_title != self._window_title
            ):
                should_flush_window = True

        if should_flush_window:
            self.flush_buffer(reason="window_change")

        with self._buf_lock:
            if not self._chars:
                self._started_at = win32_utils.now_iso()
                self._hwnd = info.hwnd
                self._process_name = info.process_name
                self._window_title = info.window_title
            self._chars.append(char)
            self._last_key_time = time.monotonic()
            max_chars = max(1, int(self._config.collectors.keyboard_buffer.max_buffer_chars))
            if len(self._chars) >= max_chars:
                should_flush_max = True

        if should_flush_max:
            self.flush_buffer(reason="max_length")

    def handle_special_key(self, key_name: str) -> None:
        """Process a special key by name (enter, backspace, space, tab)."""
        norm = (key_name or "").strip().lower()
        blocked, info = self._check_privacy_and_context()
        if blocked:
            with self._buf_lock:
                self._clear_buffer_locked()
            return

        if norm in ("enter", "return"):
            self.flush_buffer(reason="enter")
            return
        if norm == "space":
            self.handle_key_char(" ")
            return
        if norm == "tab":
            self.handle_key_char("\t")
            return
        if norm == "backspace":
            with self._buf_lock:
                if self._chars:
                    self._chars.pop()
                    self._last_key_time = time.monotonic()

    def flush_buffer(self, reason: str = "idle") -> Optional[int]:
        """Flush buffered text to the database after redaction."""
        with self._buf_lock:
            if not self._chars:
                return None
            text = "".join(self._chars)
            started_at = self._started_at
            proc = self._process_name
            title = self._window_title
            self._clear_buffer_locked()

        if not text.strip():
            return None
        if self._privacy.is_paused():
            return None

        redacted = self._privacy.redact(text)
        safe_title = self._privacy.redact(title)
        now_ts = win32_utils.now_iso()

        return self._db.insert_input_buffer(
            started_at=started_at or now_ts,
            ended_at=now_ts,
            process_name=proc,
            window_title=safe_title,
            text_content=redacted,
            flush_reason=reason,
        )

    def _collect_once(self) -> dict[str, Any]:
        if self._privacy.is_paused():
            with self._buf_lock:
                self._clear_buffer_locked()
            return {"skipped": "privacy_paused"}

        should_flush = False
        idle_sec = float(self._config.collectors.keyboard_buffer.idle_flush_sec)
        with self._buf_lock:
            if (
                self._chars
                and self._last_key_time is not None
                and (time.monotonic() - self._last_key_time) >= idle_sec
            ):
                should_flush = True

        if should_flush:
            row_id = self.flush_buffer(reason="idle")
            return {"flushed": row_id is not None, "row_id": row_id}
        return {"flushed": False}
