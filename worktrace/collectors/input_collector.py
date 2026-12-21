"""Password-safe committed IME text and optional raw keyboard input buffer collector."""

from __future__ import annotations

import hashlib
import threading
import time
from typing import Any, Optional

from worktrace.collectors import win32_utils
from worktrace.collectors.base import BaseCollector
from worktrace.config import AppConfig

_ZERO_WIDTH_CHARS = ("\u200b", "\ufeff")
_IM_PLACEHOLDER_PATTERNS = (
    "按住 右 alt 说话",
    "按住右 alt 说话",
    "发送给 ",
    "按 enter 发送",
    "输入消息",
    "type a message",
    "message input",
)
_STANDALONE_PLACEHOLDER_LINES = frozenset(
    {
        "按住",
        "右 alt",
        "说话",
        "message input",
        "按住 右 alt 说话",
        "按住右 alt 说话",
        "输入消息",
        "type a message",
        "按 enter 发送",
    }
)
_NON_TYPING_SPECIAL_KEYS = frozenset(
    {
        "alt",
        "alt_l",
        "alt_r",
        "alt_gr",
        "ctrl",
        "ctrl_l",
        "ctrl_r",
        "shift",
        "shift_l",
        "shift_r",
        "cmd",
        "cmd_l",
        "cmd_r",
        "esc",
        "escape",
        "up",
        "down",
        "left",
        "right",
        "page_up",
        "page_down",
        "home",
        "end",
        "caps_lock",
        "num_lock",
        "scroll_lock",
        "print_screen",
        "f1",
        "f2",
        "f3",
        "f4",
        "f5",
        "f6",
        "f7",
        "f8",
        "f9",
        "f10",
        "f11",
        "f12",
    }
)


def _is_internal_url(text: str) -> bool:
    s = (text or "").strip()
    if not s or "\n" in s or "\r" in s:
        return False
    low = s.lower()
    if low.startswith(("file:///", "chrome://", "edge://", "devtools://", "about:")):
        return True
    if (
        "app/webcontent/" in low
        or "\\app\\webcontent\\" in low
        or "merge-message-viewer" in low
    ):
        return True
    return False


def sanitize_input_text(text: str) -> str:
    """Strip zero-width chars and filter out IM/Feishu input box placeholder strings."""
    cleaned = text or ""
    for ch in _ZERO_WIDTH_CHARS:
        cleaned = cleaned.replace(ch, "")
    cleaned = cleaned.strip()
    if not cleaned:
        return ""
    if _is_internal_url(cleaned):
        return ""
    collapsed = " ".join(cleaned.split()).lower()
    if collapsed in _STANDALONE_PLACEHOLDER_LINES or (
        collapsed.startswith("发送给 ") and len(collapsed) < 40
    ):
        return ""
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    kept: list[str] = []
    for ln in lines:
        low = ln.lower()
        if low in _STANDALONE_PLACEHOLDER_LINES:
            continue
        if any(pat in low for pat in _IM_PLACEHOLDER_PATTERNS):
            continue
        if _is_internal_url(ln):
            continue
        kept.append(ln)
    return "\n".join(kept).strip()


class KeyboardBufferCollector(BaseCollector):
    """Captures committed IME text (default) and optionally aggregates raw keystrokes."""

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
        # Committed IME text tracking
        self._last_committed_by_hwnd: dict[int, str] = {}
        self._last_focused_hwnd: int = 0
        self._last_focused_proc: str = ""
        self._last_focused_title: str = ""
        self._last_focused_text: str = ""
        self._last_focused_changed_at: Optional[float] = None
        self._last_focused_started_at: Optional[str] = None
        self._last_typing_mono: Optional[float] = None
        self._typing_gate_sec: float = 15.0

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

    def _persist_committed_text(
        self,
        *,
        hwnd: int,
        process_name: str,
        window_title: str,
        text: str,
        reason: str,
        started_at: Optional[str] = None,
    ) -> Optional[int]:
        cleaned = sanitize_input_text(text)
        if not cleaned:
            return None
        if self._privacy.is_paused():
            return None

        text_hash = hashlib.sha256(cleaned.encode("utf-8")).hexdigest()
        with self._buf_lock:
            if self._last_committed_by_hwnd.get(hwnd) == text_hash:
                return None
            self._last_committed_by_hwnd[hwnd] = text_hash

        redacted = self._privacy.redact(cleaned)
        safe_title = self._privacy.redact(window_title)
        now_ts = win32_utils.now_iso()
        return self._db.insert_input_buffer(
            started_at=started_at or now_ts,
            ended_at=now_ts,
            process_name=process_name,
            window_title=safe_title,
            text_content=redacted,
            flush_reason=reason,
        )

    def capture_committed_text(self, reason: str = "ime_commit") -> Optional[int]:
        """Inspect the focused UIA control and persist committed text with privacy & password guards."""
        if self._privacy.is_paused():
            return None
        info = win32_utils.get_foreground_window_info()
        text, is_pwd = win32_utils.get_focused_control_text()
        if is_pwd:
            with self._buf_lock:
                self._last_focused_text = ""
                self._last_focused_changed_at = None
            return None
        blocked, _ = self._privacy.is_blocked(
            process_name=info.process_name,
            window_title=info.window_title,
            is_password=is_pwd,
        )
        if blocked:
            with self._buf_lock:
                self._last_focused_text = ""
                self._last_focused_changed_at = None
            return None
        if not text or not sanitize_input_text(text):
            return None
        return self._persist_committed_text(
            hwnd=info.hwnd,
            process_name=info.process_name,
            window_title=info.window_title,
            text=text,
            reason=reason,
        )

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

        with self._buf_lock:
            self._last_typing_mono = time.monotonic()

        if not self._config.collectors.keyboard_buffer.capture_raw_keys:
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
        if norm and norm not in _NON_TYPING_SPECIAL_KEYS:
            with self._buf_lock:
                self._last_typing_mono = time.monotonic()
        blocked, _ = self._check_privacy_and_context()
        if blocked:
            with self._buf_lock:
                self._clear_buffer_locked()
            return

        if norm in ("enter", "return"):
            if self._config.collectors.keyboard_buffer.capture_raw_keys:
                self.flush_buffer(reason="enter")
            self.capture_committed_text(reason="enter")
            return
        if not self._config.collectors.keyboard_buffer.capture_raw_keys:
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

        cleaned = sanitize_input_text(text)
        if not cleaned:
            return None
        redacted = self._privacy.redact(cleaned)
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
                self._last_focused_text = ""
                self._last_focused_changed_at = None
            return {"skipped": "privacy_paused"}

        flushed_raw_id: Optional[int] = None
        if self._config.collectors.keyboard_buffer.capture_raw_keys:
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
                flushed_raw_id = self.flush_buffer(reason="idle")

        # Periodic committed IME text check (window switch + idle stabilization)
        info = win32_utils.get_foreground_window_info()
        text, is_pwd = win32_utils.get_focused_control_text()
        blocked, _ = self._privacy.is_blocked(
            process_name=info.process_name,
            window_title=info.window_title,
            is_password=is_pwd,
        )

        ime_row_id: Optional[int] = None
        now = time.monotonic()
        idle_sec = float(self._config.collectors.keyboard_buffer.idle_flush_sec)

        prev_to_flush: Optional[tuple[int, str, str, str, Optional[str]]] = None
        curr_to_flush: Optional[tuple[int, str, str, str, Optional[str]]] = None

        with self._buf_lock:
            if info.hwnd != self._last_focused_hwnd:
                if self._last_focused_text.strip():
                    prev_to_flush = (
                        self._last_focused_hwnd,
                        self._last_focused_proc,
                        self._last_focused_title,
                        self._last_focused_text,
                        self._last_focused_started_at,
                    )
                self._last_focused_hwnd = info.hwnd
                self._last_focused_proc = info.process_name
                self._last_focused_title = info.window_title
                if not blocked and not is_pwd and sanitize_input_text(text):
                    self._last_focused_text = sanitize_input_text(text)
                    self._last_focused_changed_at = now
                    self._last_focused_started_at = win32_utils.now_iso()
                else:
                    self._last_focused_text = ""
                    self._last_focused_changed_at = None
                    self._last_focused_started_at = None
            elif blocked or is_pwd:
                self._last_focused_text = ""
                self._last_focused_changed_at = None
                self._last_focused_started_at = None
            else:
                cleaned = sanitize_input_text(text)
                if cleaned != self._last_focused_text:
                    self._last_focused_text = cleaned
                    self._last_focused_proc = info.process_name
                    self._last_focused_title = info.window_title
                    self._last_focused_changed_at = now if cleaned else None
                    self._last_focused_started_at = win32_utils.now_iso() if cleaned else None
                elif (
                    cleaned
                    and self._last_focused_changed_at is not None
                    and (now - self._last_focused_changed_at) >= idle_sec
                ):
                    curr_to_flush = (
                        self._last_focused_hwnd,
                        self._last_focused_proc,
                        self._last_focused_title,
                        cleaned,
                        self._last_focused_started_at,
                    )
                    self._last_focused_changed_at = None

        with self._buf_lock:
            recently_typed = (
                self._last_typing_mono is not None
                and (time.monotonic() - self._last_typing_mono) <= self._typing_gate_sec
            )

        if recently_typed and prev_to_flush is not None:
            p_hwnd, p_proc, p_title, p_text, p_started = prev_to_flush
            ime_row_id = self._persist_committed_text(
                hwnd=p_hwnd,
                process_name=p_proc,
                window_title=p_title,
                text=p_text,
                reason="window_change",
                started_at=p_started,
            ) or ime_row_id

        if recently_typed and curr_to_flush is not None:
            c_hwnd, c_proc, c_title, c_text, c_started = curr_to_flush
            ime_row_id = self._persist_committed_text(
                hwnd=c_hwnd,
                process_name=c_proc,
                window_title=c_title,
                text=c_text,
                reason="ime_commit",
                started_at=c_started,
            ) or ime_row_id

        row_id = flushed_raw_id if flushed_raw_id is not None else ime_row_id
        return {"flushed": row_id is not None, "row_id": row_id}
