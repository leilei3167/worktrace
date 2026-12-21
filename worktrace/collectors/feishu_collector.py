"""Feishu dual-mode collector (local passive UIA + OpenAPI) and generic IMAP mail sync."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import email
import email.header
import email.message
import email.utils
import hashlib
import imaplib
import json
import logging
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import httpx

from worktrace.collectors.base import BaseCollector
from worktrace.collectors.input_collector import sanitize_input_text
from worktrace.collectors.win32_utils import is_uia_noise_text
from worktrace.config import AppConfig, FeishuOpenAPIConfig, ImapConfig
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB

logger = logging.getLogger(__name__)

FEISHU_PROCESS_NAMES = frozenset({"feishu.exe", "lark.exe"})

_TITLE_SUFFIX_RE = re.compile(
    r"\s*[-–—|]\s*(?:飞书|Feishu|Lark)\s*$", re.IGNORECASE
)
_GROUP_COUNT_RE = re.compile(r"(?:\(\s*\d+\s*\)|\b\d+\s*(?:人|members?)\b)", re.IGNORECASE)

_MAIL_KEYWORDS = (
    "飞书邮箱",
    "写邮件",
    "收件箱",
    "已发送",
    "草稿箱",
    "邮件",
    "feishu mail",
    "lark mail",
)
_MAIL_WORD_RE = re.compile(r"\b(?:mail|inbox|email|compose)\b", re.IGNORECASE)

_DOC_KEYWORDS = (
    "多维表格",
    "云文档",
    "飞书文档",
    "知识库",
    "电子表格",
    "文档",
)
_DOC_WORD_RE = re.compile(r"\b(?:docs?|wiki|bitable|sheets?|document)\b", re.IGNORECASE)

_MEETING_KEYWORDS = (
    "视频会议",
    "飞书会议",
    "日历",
    "日程",
    "会议",
)
_MEETING_WORD_RE = re.compile(r"\b(?:meetings?|calendar|video\s+call)\b", re.IGNORECASE)

_TASK_KEYWORDS = (
    "任务",
    "审批",
)
_TASK_WORD_RE = re.compile(r"\b(?:tasks?|approvals?|okr)\b", re.IGNORECASE)

_GROUP_KEYWORDS = (
    "项目群",
    "研发群",
    "讨论群",
    "讨论组",
    "群聊",
    "群",
)
_GROUP_WORD_RE = re.compile(r"\b(?:group|channel|team\s+chat)\b", re.IGNORECASE)

_GENERIC_FEISHU_PEERS: frozenset[str] = frozenset({"feishu", "飞书", "lark", ""})
_READONLY_FEISHU_TITLE_MARKERS = ("的会话记录", "合并转发", "图片和视频")
_READONLY_FEISHU_EXACT_TITLES = {"图片", "视频", "口×", "口x", "×"}
_FEISHU_UI_NOISE_WORDS: frozenset[str] = frozenset(
    {
        "搜索",
        "消息",
        "云文档",
        "工作台",
        "日历",
        "邮箱",
        "任务",
        "视频会议",
        "会议",
        "联系人",
        "通讯录",
        "更多",
        "收藏",
        "置顶",
        "加急",
        "回复",
        "转发",
        "复制",
        "撤回",
        "编辑",
        "删除",
        "发送",
        "飞书",
        "feishu",
        "lark",
        "search",
        "messages",
        "docs",
        "workbench",
        "calendar",
        "mail",
        "tasks",
        "meetings",
        "contacts",
    }
)
_TIME_ONLY_RE = re.compile(
    r"^(?:\d{1,2}:\d{2}(?::\d{2})?(?:\s*[APap][Mm])?|\d{4}[-/]\d{1,2}[-/]\d{1,2}|今天|昨天|前天|星期[一二三四五六日天]|周[一二三四五六日天])$"
)
_PUNCT_OR_DIGIT_ONLY_RE = re.compile(r"^[\d\s\W_]+$")


def _extract_clean_ocr_lines(ocr_texts: list[str], max_lines: int = 20) -> list[str]:
    """Extract meaningful conversation lines from OCR blocks, stripping UI chrome noise."""
    cleaned_lines: list[str] = []
    seen: set[str] = set()
    for block in ocr_texts:
        for raw_line in (block or "").splitlines():
            line = raw_line.strip()
            if len(line) < 2:
                continue
            if is_uia_noise_text(line):
                continue
            low = line.lower()
            if low in _FEISHU_UI_NOISE_WORDS:
                continue
            if _TIME_ONLY_RE.match(line):
                continue
            if _PUNCT_OR_DIGIT_ONLY_RE.match(line):
                continue
            if line in seen:
                continue
            seen.add(line)
            cleaned_lines.append(line[:200])
            if len(cleaned_lines) >= max_lines:
                return cleaned_lines
    return cleaned_lines


def _infer_peer_from_ocr_lines(lines: list[str]) -> str:
    """Infer active chat/group/doc title from the first clean header-like OCR line."""
    for line in lines:
        s = line.strip()
        if 2 <= len(s) <= 60 and not _TIME_ONLY_RE.match(s):
            return s
    return ""


def _now_local_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _parse_iso_dt(ts: str) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.now().astimezone().tzinfo)
        return dt
    except ValueError:
        return None


def _ms_to_local_iso(ms_val: Any) -> str:
    try:
        ms_int = int(str(ms_val).strip())
        sec = ms_int / 1000.0 if ms_int > 10_000_000_000 else float(ms_int)
        return datetime.fromtimestamp(sec, tz=timezone.utc).astimezone().isoformat()
    except (ValueError, TypeError, OSError):
        return _now_local_iso()


# ---------------------------------------------------------------------------
# Extensible IM Connector Abstraction & Registry
# ---------------------------------------------------------------------------


class BaseIMConnector(ABC):
    """Abstract connector interface for external IM and mail platforms.

    Future adapters such as DingTalk (``dingtalk``) and WeCom (``wecom``)
    implement this interface so they can plug into WorkTrace without changing
    storage or MCP layers.
    """

    platform: str = "unknown"
    is_stub: bool = False

    @abstractmethod
    def fetch_activities(self, since_iso: Optional[str] = None) -> list[dict[str, Any]]:
        """Fetch normalized IM/mail activity dicts since ``since_iso``.

        Each returned dict should contain keys compatible with
        ``WorkTraceDB.insert_im_activity``:
        ``timestamp``, ``ended_at``, ``duration_sec``, ``platform``,
        ``source_mode``, ``category``, ``peer_or_channel``, ``summary_text``,
        ``direction``, ``external_id``.
        """


class DingTalkConnector(BaseIMConnector):
    """Placeholder adapter for future DingTalk OpenAPI / local integration."""

    platform: str = "dingtalk"
    is_stub: bool = True

    def fetch_activities(self, since_iso: Optional[str] = None) -> list[dict[str, Any]]:
        raise NotImplementedError("DingTalk connector is a placeholder for future implementation.")


class WeComConnector(BaseIMConnector):
    """Placeholder adapter for future WeCom (Enterprise WeChat) integration."""

    platform: str = "wecom"
    is_stub: bool = True

    def fetch_activities(self, since_iso: Optional[str] = None) -> list[dict[str, Any]]:
        raise NotImplementedError("WeCom connector is a placeholder for future implementation.")


IM_CONNECTOR_REGISTRY: dict[str, type[BaseIMConnector]] = {
    "dingtalk": DingTalkConnector,
    "wecom": WeComConnector,
}

IM_PLATFORM_METADATA: dict[str, dict[str, Any]] = {
    "feishu": {
        "display_name": "Feishu / Lark",
        "supports_local_uia": True,
        "supports_openapi": True,
        "categories": ["chat", "group_chat", "doc", "mail", "meeting", "task"],
    },
    "imap": {
        "display_name": "IMAP Mail",
        "supports_local_uia": False,
        "supports_openapi": False,
        "categories": ["mail"],
    },
    "dingtalk": {
        "display_name": "DingTalk",
        "supports_local_uia": False,
        "supports_openapi": True,
        "status": "planned",
        "categories": ["chat", "group_chat", "doc", "mail", "meeting", "task"],
    },
    "wecom": {
        "display_name": "WeCom",
        "supports_local_uia": False,
        "supports_openapi": True,
        "status": "planned",
        "categories": ["chat", "group_chat", "doc", "mail", "meeting"],
    },
}


def register_im_connector(
    name: str, connector_cls: type[BaseIMConnector]
) -> None:
    """Register an IM connector class under ``name``."""
    IM_CONNECTOR_REGISTRY[name.strip().lower()] = connector_cls


# ---------------------------------------------------------------------------
# Feishu / Lark Context Classification
# ---------------------------------------------------------------------------


def _clean_feishu_title(window_title: str) -> str:
    title = (window_title or "").strip()
    cleaned = _TITLE_SUFFIX_RE.sub("", title).strip()
    return cleaned


def classify_feishu_context(
    window_title: str,
    uia_texts: Optional[list[str]] = None,
) -> tuple[str, str]:
    """Classify Feishu/Lark activity into ``(category, peer_or_channel)``.

    Categories: ``chat``, ``group_chat``, ``doc``, ``mail``, ``meeting``, ``task``.
    """
    clean_title = _clean_feishu_title(window_title)
    uia_list = [t.strip() for t in (uia_texts or []) if t and t.strip()]
    combined = " ".join([clean_title, *uia_list]).strip()
    combined_lower = combined.lower()

    if any(kw in combined_lower for kw in _MAIL_KEYWORDS) or _MAIL_WORD_RE.search(combined):
        category = "mail"
    elif any(kw in combined_lower for kw in _DOC_KEYWORDS) or _DOC_WORD_RE.search(combined):
        category = "doc"
    elif any(kw in combined_lower for kw in _MEETING_KEYWORDS) or _MEETING_WORD_RE.search(combined):
        category = "meeting"
    elif any(kw in combined_lower for kw in _TASK_KEYWORDS) or _TASK_WORD_RE.search(combined):
        category = "task"
    elif (
        any(kw in combined_lower for kw in _GROUP_KEYWORDS)
        or _GROUP_WORD_RE.search(combined)
        or _GROUP_COUNT_RE.search(combined)
    ):
        category = "group_chat"
    else:
        category = "chat"

    peer_or_channel = clean_title
    if not peer_or_channel or peer_or_channel.lower() in {"飞书", "feishu", "lark"}:
        peer_or_channel = uia_list[0] if uia_list else "Feishu"

    return category, peer_or_channel


# ---------------------------------------------------------------------------
# Lazy Windows Foreground & Bounded UIA Helpers
# ---------------------------------------------------------------------------


def _get_foreground_window_fallback() -> tuple[int, str, str]:
    """Return ``(hwnd, process_name, window_title)`` using ctypes Win32 APIs."""
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    except AttributeError:
        return 0, "", ""

    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return 0, "", ""

    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(length + 1, 1))
    user32.GetWindowTextW(hwnd, buf, len(buf))
    title = buf.value

    pid = ctypes.wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    proc_name = ""
    if pid.value:
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            try:
                path_buf = ctypes.create_unicode_buffer(1024)
                size = ctypes.wintypes.DWORD(len(path_buf))
                if kernel32.QueryFullProcessImageNameW(handle, 0, path_buf, ctypes.byref(size)):
                    proc_name = Path(path_buf.value).name
            finally:
                kernel32.CloseHandle(handle)

    return int(hwnd), proc_name, title


def _get_foreground_window_info() -> tuple[int, str, str]:
    """Get foreground window info, preferring ``win32_utils`` if available."""
    try:
        from worktrace.collectors import win32_utils  # type: ignore[import-not-found]

        if hasattr(win32_utils, "get_foreground_window_info"):
            info = win32_utils.get_foreground_window_info()
            if hasattr(info, "hwnd") and hasattr(info, "process_name"):
                return (
                    int(getattr(info, "hwnd", 0) or 0),
                    str(getattr(info, "process_name", "") or ""),
                    str(getattr(info, "window_title", "") or ""),
                )
            if isinstance(info, dict):
                return (
                    int(info.get("hwnd", 0)),
                    str(info.get("process_name", "")),
                    str(info.get("window_title", "")),
                )
            if isinstance(info, tuple) and len(info) >= 3:
                return int(info[0]), str(info[1]), str(info[2])
    except Exception:
        pass
    return _get_foreground_window_fallback()


def _extract_bounded_uia_texts(
    hwnd: int,
    max_depth: int = 4,
    max_nodes: int = 60,
    timeout_sec: float = 0.12,
) -> list[str]:
    """Extract visible text snippets from ``hwnd`` within strict UIA bounds."""
    if not hwnd:
        return []
    try:
        import uiautomation as auto  # type: ignore[import-untyped]
    except Exception:
        return []

    deadline = time.monotonic() + max(0.02, timeout_sec)
    snippets: list[str] = []
    seen: set[str] = set()
    visited = 0

    try:
        with auto.UIAutomationInitializerInThread():
            root = auto.ControlFromHandle(hwnd)
            if root is None:
                return []

            stack: list[tuple[Any, int]] = [(root, 0)]
            while stack and visited < max_nodes and time.monotonic() < deadline:
                ctrl, depth = stack.pop(0)
                visited += 1
                try:
                    name = (ctrl.Name or "").strip()
                except Exception:
                    name = ""
                if (
                    name
                    and len(name) >= 2
                    and not is_uia_noise_text(name)
                    and name not in seen
                ):
                    seen.add(name)
                    snippets.append(name[:200])

                if depth < max_depth:
                    try:
                        children = ctrl.GetChildren() or []
                        for child in children[:20]:
                            stack.append((child, depth + 1))
                    except Exception:
                        pass
    except Exception as exc:
        logger.debug("Bounded UIA extraction failed: %s", exc)

    return snippets


# ---------------------------------------------------------------------------
# Feishu Local Passive Collector
# ---------------------------------------------------------------------------


@dataclass
class _FeishuSession:
    started_at: str
    last_seen_at: str
    category: str
    peer_or_channel: str
    window_title: str
    uia_snippets: list[str] = field(default_factory=list)
    _seen_snippets: set[str] = field(default_factory=set)

    def add_snippets(self, snippets: list[str], limit: int = 12) -> None:
        for s in snippets:
            cleaned = s.strip()
            if not cleaned or is_uia_noise_text(cleaned) or cleaned in self._seen_snippets:
                continue
            self._seen_snippets.add(cleaned)
            self.uia_snippets.append(cleaned)
            if len(self.uia_snippets) >= limit:
                break


class FeishuLocalCollector(BaseCollector):
    """Passive local collector for Feishu/Lark desktop app via UIA & DB correlation."""

    name: str = "feishu_local"

    def __init__(
        self,
        config: AppConfig,
        db: WorkTraceDB,
        privacy: PrivacyGuard,
        foreground_provider: Optional[Callable[[], tuple[int, str, str]]] = None,
        uia_provider: Optional[Callable[[int], list[str]]] = None,
        session_idle_sec: float = 30.0,
    ) -> None:
        super().__init__(config, db, privacy)
        self._foreground_provider = foreground_provider or _get_foreground_window_info
        self._uia_provider = uia_provider or (
            lambda hwnd: _extract_bounded_uia_texts(
                hwnd, max_depth=4, max_nodes=60, timeout_sec=0.12
            )
        )
        self._session_idle_sec = session_idle_sec
        self._active_session: Optional[_FeishuSession] = None

    def is_enabled(self, config: AppConfig) -> bool:
        return config.collectors.feishu_local.enabled

    def _poll_interval_sec(self) -> float:
        return self._config.collectors.feishu_local.poll_interval_sec

    def stop(self, timeout: float = 5.0) -> None:
        super().stop(timeout=timeout)
        self.flush()

    def flush(self) -> Optional[int]:
        """Flush any active Feishu session to the database."""
        with self._lock:
            sess = self._active_session
            self._active_session = None
        if sess is None:
            return None
        return self._persist_session(sess)

    def _persist_session(self, sess: _FeishuSession) -> Optional[int]:
        start_dt = _parse_iso_dt(sess.started_at)
        end_dt = _parse_iso_dt(sess.last_seen_at)
        duration_sec = 0.0
        if start_dt and end_dt:
            duration_sec = max(0.0, (end_dt - start_dt).total_seconds())

        # Correlate input_buffers and screen_ocr_records within the session window
        input_texts = self._correlate_input_buffers(sess.started_at, sess.last_seen_at)
        ocr_texts = self._correlate_ocr_records(sess.started_at, sess.last_seen_at)
        clean_ocr_lines = _extract_clean_ocr_lines(ocr_texts)
        clean_snippets = [s for s in sess.uia_snippets if not is_uia_noise_text(s)]

        peer = sess.peer_or_channel
        inferred_peer = ""
        if (peer or "").strip().lower() in _GENERIC_FEISHU_PEERS and clean_ocr_lines:
            inferred_peer = _infer_peer_from_ocr_lines(clean_ocr_lines)
            if inferred_peer:
                peer = inferred_peer

        is_readonly_viewer = any(
            m in (peer or "") or m in (sess.window_title or "")
            for m in _READONLY_FEISHU_TITLE_MARKERS
        ) or (peer or "").strip() in _READONLY_FEISHU_EXACT_TITLES
        if is_readonly_viewer:
            input_texts = []

        parts: list[str] = []
        if inferred_peer:
            parts.append(f"[Chat] {inferred_peer}")
        if input_texts:
            parts.append("[Typed] " + " ; ".join(input_texts[:5]))
        if clean_ocr_lines:
            discussion_lines = [
                ln for ln in clean_ocr_lines if ln != inferred_peer
            ]
            if discussion_lines:
                parts.append("[Screen] " + " ; ".join(discussion_lines[:8]))
            elif not inferred_peer:
                parts.append("[Screen] " + " ; ".join(clean_ocr_lines[:8]))
        if clean_snippets:
            parts.append(" | ".join(clean_snippets[:8]))

        raw_summary = "\n".join(parts).strip()
        if not raw_summary:
            return None
        is_generic_peer = (peer or "").strip().lower() in _GENERIC_FEISHU_PEERS
        has_meaningful_body = any(
            len(x.strip()) >= 6
            for x in (*input_texts, *clean_ocr_lines, *clean_snippets)
        )
        if is_generic_peer and not has_meaningful_body:
            return None

        if is_readonly_viewer:
            direction = "viewed"
        else:
            has_input = bool(input_texts)
            has_view = bool(clean_snippets or clean_ocr_lines)
            if has_input and has_view:
                direction = "mixed"
            elif has_input:
                direction = "sent"
            else:
                direction = "viewed"

        redacted_peer = self._privacy.redact(peer)
        redacted_summary = self._privacy.redact(raw_summary)

        return self._db.insert_im_activity(
            timestamp=sess.started_at,
            ended_at=sess.last_seen_at,
            duration_sec=duration_sec,
            platform="feishu",
            source_mode="local_uia",
            category=sess.category,
            peer_or_channel=redacted_peer,
            summary_text=redacted_summary,
            direction=direction,
        )

    def _correlation_bounds(self, start_iso: str, end_iso: str) -> tuple[str, str]:
        start_dt = _parse_iso_dt(start_iso)
        end_dt = _parse_iso_dt(end_iso)
        q_start = (
            (start_dt - timedelta(seconds=2)).isoformat() if start_dt else start_iso
        )
        q_end = (end_dt + timedelta(seconds=2)).isoformat() if end_dt else end_iso
        return q_start, q_end

    def _correlate_input_buffers(self, start_iso: str, end_iso: str) -> list[str]:
        q_start, q_end = self._correlation_bounds(start_iso, end_iso)
        rows = self._db.query_input_buffers(
            start_date=q_start, end_date=q_end, limit=50
        )
        texts: list[str] = []
        for row in rows:
            proc = (row.get("process_name") or "").strip().lower()
            if proc in FEISHU_PROCESS_NAMES:
                cleaned = sanitize_input_text(row.get("text_content") or "")
                if len(cleaned) >= 2:
                    texts.append(cleaned[:300])
        return texts

    def _correlate_ocr_records(self, start_iso: str, end_iso: str) -> list[str]:
        q_start, q_end = self._correlation_bounds(start_iso, end_iso)
        rows = self._db.query_ocr_records(
            start_date=q_start, end_date=q_end, limit=30
        )
        texts: list[str] = []
        for row in rows:
            proc = (row.get("process_name") or "").strip().lower()
            if proc in FEISHU_PROCESS_NAMES:
                ocr = (row.get("ocr_text") or "").strip()
                if ocr:
                    texts.append(ocr[:300])
        return texts

    def _collect_once(self) -> dict[str, Any]:
        hwnd, proc_name, window_title = self._foreground_provider()
        now_iso = _now_local_iso()

        if proc_name.strip().lower() not in FEISHU_PROCESS_NAMES:
            flushed_id = self.flush()
            return {"active": False, "flushed_id": flushed_id}

        blocked, reason = self._privacy.is_blocked(
            process_name=proc_name, window_title=window_title
        )
        if blocked:
            flushed_id = self.flush()
            return {"active": False, "blocked": True, "reason": reason, "flushed_id": flushed_id}

        uia_texts = self._uia_provider(hwnd)
        category, peer = classify_feishu_context(window_title, uia_texts)

        flushed_id: Optional[int] = None
        with self._lock:
            curr = self._active_session
            if curr is not None:
                same_ctx = (
                    curr.category == category and curr.peer_or_channel == peer
                )
                prev_dt = _parse_iso_dt(curr.last_seen_at)
                now_dt = _parse_iso_dt(now_iso)
                gap = (
                    (now_dt - prev_dt).total_seconds()
                    if (prev_dt and now_dt)
                    else 0.0
                )
                if same_ctx and gap <= self._session_idle_sec:
                    curr.last_seen_at = now_iso
                    curr.add_snippets(uia_texts)
                    return {
                        "active": True,
                        "merged": True,
                        "category": category,
                        "peer": peer,
                    }
                self._active_session = None

        if curr is not None:
            flushed_id = self._persist_session(curr)

        new_sess = _FeishuSession(
            started_at=now_iso,
            last_seen_at=now_iso,
            category=category,
            peer_or_channel=peer,
            window_title=window_title,
        )
        new_sess.add_snippets(uia_texts)
        with self._lock:
            self._active_session = new_sess

        return {
            "active": True,
            "merged": False,
            "category": category,
            "peer": peer,
            "flushed_id": flushed_id,
        }


# ---------------------------------------------------------------------------
# Feishu OpenAPI Connector & Collector
# ---------------------------------------------------------------------------


class FeishuOpenAPIConnector(BaseIMConnector):
    """Optional Feishu OpenAPI connector for chats/messages and Feishu Mail."""

    platform: str = "feishu"
    BASE_URL = "https://open.feishu.cn"

    def __init__(
        self,
        config: FeishuOpenAPIConfig,
        privacy: Optional[PrivacyGuard] = None,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self._config = config
        self._privacy = privacy
        self._http_client = http_client

    def _redact(self, text: str) -> str:
        return self._privacy.redact(text) if self._privacy else text

    def _resolve_token(self, client: httpx.Client) -> str:
        if self._config.user_access_token.strip():
            return self._config.user_access_token.strip()
        app_id = self._config.app_id.strip()
        app_secret = self._config.app_secret.strip()
        if not app_id or not app_secret:
            raise ValueError("Feishu OpenAPI credentials are not configured.")

        resp = client.post(
            f"{self.BASE_URL}/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("code", 0) != 0 or not data.get("tenant_access_token"):
            raise RuntimeError(
                f"Feishu token exchange failed: {data.get('msg', 'unknown error')}"
            )
        return str(data["tenant_access_token"])

    @staticmethod
    def _extract_message_text(msg: dict[str, Any]) -> str:
        body = msg.get("body") or {}
        content = body.get("content", "")
        if isinstance(content, dict):
            return str(content.get("text") or json.dumps(content, ensure_ascii=False))
        if isinstance(content, str):
            try:
                parsed = json.loads(content)
                if isinstance(parsed, dict) and "text" in parsed:
                    return str(parsed["text"])
            except json.JSONDecodeError:
                pass
            return content
        return str(content)

    def _fetch_chat_activities(
        self, client: httpx.Client, headers: dict[str, str]
    ) -> list[dict[str, Any]]:
        activities: list[dict[str, Any]] = []
        resp = client.get(
            f"{self.BASE_URL}/open-apis/im/v1/chats",
            headers=headers,
            params={"page_size": 20},
        )
        resp.raise_for_status()
        chats = ((resp.json().get("data") or {}).get("items")) or []

        for chat in chats:
            chat_id = str(chat.get("chat_id") or "")
            if not chat_id:
                continue
            chat_name = str(chat.get("name") or chat_id)
            chat_mode = str(chat.get("chat_mode") or "").lower()
            category = "group_chat" if chat_mode == "group" else "chat"

            msg_resp = client.get(
                f"{self.BASE_URL}/open-apis/im/v1/messages",
                headers=headers,
                params={
                    "container_id_type": "chat",
                    "container_id": chat_id,
                    "page_size": 20,
                },
            )
            msg_resp.raise_for_status()
            messages = ((msg_resp.json().get("data") or {}).get("items")) or []
            for msg in messages:
                msg_id = str(msg.get("message_id") or "")
                if not msg_id:
                    continue
                text = self._extract_message_text(msg).strip()
                ts_iso = _ms_to_local_iso(msg.get("create_time"))
                sender = msg.get("sender") or {}
                sender_type = str(sender.get("sender_type") or "").lower()
                direction = "sent" if sender_type == "user" else "mixed"

                activities.append(
                    {
                        "timestamp": ts_iso,
                        "ended_at": ts_iso,
                        "duration_sec": 0.0,
                        "platform": "feishu",
                        "source_mode": "openapi",
                        "category": category,
                        "peer_or_channel": self._redact(chat_name),
                        "summary_text": self._redact(text),
                        "direction": direction,
                        "external_id": f"feishu_msg:{msg_id}",
                    }
                )
        return activities

    def _fetch_mail_activities(
        self, client: httpx.Client, headers: dict[str, str]
    ) -> list[dict[str, Any]]:
        activities: list[dict[str, Any]] = []
        resp = client.get(
            f"{self.BASE_URL}/open-apis/mail/v1/user_mailboxes/me/messages",
            headers=headers,
            params={"page_size": 20},
        )
        resp.raise_for_status()
        items = ((resp.json().get("data") or {}).get("items")) or []
        for item in items:
            if isinstance(item, str):
                mail_id = item
                subject = mail_id
                snippet = ""
                peer = "Feishu Mail"
                ts_iso = _now_local_iso()
            else:
                mail_id = str(item.get("message_id") or item.get("id") or "")
                if not mail_id:
                    continue
                subject = str(item.get("subject") or "(No Subject)")
                snippet = str(
                    item.get("body_plain_text") or item.get("snippet") or ""
                ).strip()
                head_from = item.get("head_from") or item.get("from") or {}
                if isinstance(head_from, dict):
                    peer = str(
                        head_from.get("name") or head_from.get("mail_address") or "Feishu Mail"
                    )
                else:
                    peer = str(head_from or "Feishu Mail")
                ts_iso = _ms_to_local_iso(
                    item.get("internal_date") or item.get("timestamp")
                )

            summary = f"{subject}\n{snippet}".strip() if snippet else subject
            activities.append(
                {
                    "timestamp": ts_iso,
                    "ended_at": ts_iso,
                    "duration_sec": 0.0,
                    "platform": "feishu",
                    "source_mode": "openapi",
                    "category": "mail",
                    "peer_or_channel": self._redact(peer),
                    "summary_text": self._redact(summary),
                    "direction": "mixed",
                    "external_id": f"feishu_mail:{mail_id}",
                }
            )
        return activities

    def fetch_activities(self, since_iso: Optional[str] = None) -> list[dict[str, Any]]:
        own_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=15.0)
        try:
            token = self._resolve_token(client)
            headers = {"Authorization": f"Bearer {token}"}
            results: list[dict[str, Any]] = []
            if self._config.sync_chats:
                results.extend(self._fetch_chat_activities(client, headers))
            if self._config.sync_mail:
                results.extend(self._fetch_mail_activities(client, headers))
            if since_iso:
                since_dt = _parse_iso_dt(since_iso)
                if since_dt is not None:
                    filtered: list[dict[str, Any]] = []
                    for item in results:
                        item_dt = _parse_iso_dt(item.get("timestamp", ""))
                        if item_dt is None or item_dt >= since_dt:
                            filtered.append(item)
                    return filtered
            return results
        finally:
            if own_client:
                client.close()


IM_CONNECTOR_REGISTRY["feishu"] = FeishuOpenAPIConnector


class FeishuOpenAPICollector(BaseCollector):
    """Background collector that syncs Feishu OpenAPI activities into WorkTraceDB."""

    name: str = "feishu_openapi"

    def __init__(
        self,
        config: AppConfig,
        db: WorkTraceDB,
        privacy: PrivacyGuard,
        connector: Optional[FeishuOpenAPIConnector] = None,
    ) -> None:
        super().__init__(config, db, privacy)
        self._connector = connector

    def is_enabled(self, config: AppConfig) -> bool:
        return config.collectors.feishu_openapi.enabled

    def _poll_interval_sec(self) -> float:
        return max(60.0, float(self._config.collectors.feishu_openapi.poll_interval_min) * 60.0)

    def _collect_once(self) -> dict[str, Any]:
        connector = self._connector or FeishuOpenAPIConnector(
            self._config.feishu_openapi, privacy=self._privacy
        )
        items = connector.fetch_activities()
        inserted = 0
        for item in items:
            row_id = self._db.insert_im_activity(
                timestamp=item["timestamp"],
                ended_at=item.get("ended_at", item["timestamp"]),
                duration_sec=float(item.get("duration_sec", 0.0)),
                platform="feishu",
                source_mode="openapi",
                category=item.get("category", "chat"),
                peer_or_channel=self._privacy.redact(item.get("peer_or_channel", "")),
                summary_text=self._privacy.redact(item.get("summary_text", "")),
                direction=item.get("direction", "mixed"),
                external_id=item.get("external_id", ""),
            )
            if row_id is not None:
                inserted += 1
        return {"fetched": len(items), "inserted": inserted}


# ---------------------------------------------------------------------------
# Generic IMAP Mail Connector & Collector
# ---------------------------------------------------------------------------


def _decode_mime_header(raw_val: Optional[str]) -> str:
    if not raw_val:
        return ""
    parts: list[str] = []
    for chunk, charset in email.header.decode_header(raw_val):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _extract_email_body(msg: email.message.Message, max_chars: int = 500) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            ctype = (part.get_content_type() or "").lower()
            disp = str(part.get("Content-Disposition") or "").lower()
            if ctype == "text/plain" and "attachment" not in disp:
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    charset = part.get_content_charset() or "utf-8"
                    try:
                        return payload.decode(charset, errors="replace").strip()[:max_chars]
                    except LookupError:
                        return payload.decode("utf-8", errors="replace").strip()[:max_chars]
        return ""

    payload = msg.get_payload(decode=True)
    if isinstance(payload, bytes):
        charset = msg.get_content_charset() or "utf-8"
        try:
            return payload.decode(charset, errors="replace").strip()[:max_chars]
        except LookupError:
            return payload.decode("utf-8", errors="replace").strip()[:max_chars]
    if isinstance(payload, str):
        return payload.strip()[:max_chars]
    return ""


def _parse_email_date(date_val: Optional[str]) -> str:
    if not date_val:
        return _now_local_iso()
    try:
        dt = email.utils.parsedate_to_datetime(date_val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone().isoformat()
    except (TypeError, ValueError):
        return _now_local_iso()


class ImapMailConnector(BaseIMConnector):
    """Generic IMAP mail connector supporting SSL/non-SSL and RFC2047 headers."""

    platform: str = "imap"

    def __init__(
        self,
        config: ImapConfig,
        privacy: Optional[PrivacyGuard] = None,
        max_messages_per_folder: int = 50,
    ) -> None:
        self._config = config
        self._privacy = privacy
        self._max_messages = max_messages_per_folder

    def _redact(self, text: str) -> str:
        return self._privacy.redact(text) if self._privacy else text

    def _open_connection(self) -> imaplib.IMAP4:
        if self._config.use_ssl:
            return imaplib.IMAP4_SSL(self._config.host, self._config.port)
        return imaplib.IMAP4(self._config.host, self._config.port)

    def fetch_activities(self, since_iso: Optional[str] = None) -> list[dict[str, Any]]:
        if (
            not self._config.host.strip()
            or not self._config.username.strip()
            or not self._config.password.strip()
        ):
            raise ValueError("IMAP credentials are not configured.")

        conn = self._open_connection()
        activities: list[dict[str, Any]] = []
        try:
            conn.login(self._config.username, self._config.password)
            primary_box = self._config.mailbox.strip() or "INBOX"
            folders: list[tuple[str, str]] = [(primary_box, "received")]
            if primary_box.lower() != "sent":
                folders.append(("Sent", "sent"))

            since_dt = _parse_iso_dt(since_iso) if since_iso else None
            search_crit = "ALL"
            if since_dt is not None:
                search_crit = f'(SINCE "{since_dt.strftime("%d-%b-%Y")}")'

            for folder_name, direction in folders:
                status, _ = conn.select(folder_name, readonly=True)
                if status != "OK":
                    continue
                typ, data = conn.search(None, search_crit)
                if typ != "OK" or not data or not data[0]:
                    continue

                msg_nums = data[0].split()[-self._max_messages :]
                for num in msg_nums:
                    ftyp, fdata = conn.fetch(num, "(RFC822)")
                    if ftyp != "OK" or not fdata:
                        continue
                    raw_bytes: Optional[bytes] = None
                    for part in fdata:
                        if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
                            raw_bytes = part[1]
                            break
                    if not raw_bytes:
                        continue

                    msg = email.message_from_bytes(raw_bytes)
                    subject = _decode_mime_header(msg.get("Subject")) or "(No Subject)"
                    from_hdr = _decode_mime_header(msg.get("From"))
                    to_hdr = _decode_mime_header(msg.get("To"))
                    date_hdr = msg.get("Date")
                    ts_iso = _parse_email_date(date_hdr)
                    body_snippet = _extract_email_body(msg)

                    msg_id = (msg.get("Message-ID") or "").strip()
                    if not msg_id:
                        digest = hashlib.sha256(
                            f"{folder_name}|{date_hdr}|{from_hdr}|{subject}".encode("utf-8")
                        ).hexdigest()[:24]
                        msg_id = f"imap_hash:{digest}"

                    peer = to_hdr if direction == "sent" and to_hdr else (from_hdr or folder_name)
                    summary = f"{subject}\n{body_snippet}".strip() if body_snippet else subject

                    activities.append(
                        {
                            "timestamp": ts_iso,
                            "ended_at": ts_iso,
                            "duration_sec": 0.0,
                            "platform": "imap",
                            "source_mode": "imap",
                            "category": "mail",
                            "peer_or_channel": self._redact(peer),
                            "summary_text": self._redact(summary),
                            "direction": direction,
                            "external_id": msg_id,
                        }
                    )
        finally:
            try:
                conn.logout()
            except Exception:
                pass

        return activities


IM_CONNECTOR_REGISTRY["imap"] = ImapMailConnector


class ImapMailCollector(BaseCollector):
    """Background collector that syncs IMAP mail into WorkTraceDB."""

    name: str = "imap_mail"

    def __init__(
        self,
        config: AppConfig,
        db: WorkTraceDB,
        privacy: PrivacyGuard,
        connector: Optional[ImapMailConnector] = None,
    ) -> None:
        super().__init__(config, db, privacy)
        self._connector = connector

    def is_enabled(self, config: AppConfig) -> bool:
        return config.collectors.imap_mail.enabled

    def _poll_interval_sec(self) -> float:
        return max(60.0, float(self._config.collectors.imap_mail.poll_interval_min) * 60.0)

    def _collect_once(self) -> dict[str, Any]:
        connector = self._connector or ImapMailConnector(
            self._config.imap, privacy=self._privacy
        )
        items = connector.fetch_activities()
        inserted = 0
        for item in items:
            row_id = self._db.insert_im_activity(
                timestamp=item["timestamp"],
                ended_at=item.get("ended_at", item["timestamp"]),
                duration_sec=float(item.get("duration_sec", 0.0)),
                platform="imap",
                source_mode="imap",
                category="mail",
                peer_or_channel=self._privacy.redact(item.get("peer_or_channel", "")),
                summary_text=self._privacy.redact(item.get("summary_text", "")),
                direction=item.get("direction", "received"),
                external_id=item.get("external_id", ""),
            )
            if row_id is not None:
                inserted += 1
        return {"fetched": len(items), "inserted": inserted}
