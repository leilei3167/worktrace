"""Multi-AI agent conversation parsers (AGY, DSH, Codex, Claude, Custom) and incremental collector."""

from __future__ import annotations

import io
import json
import logging
import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

import zstandard as zstd

from worktrace.collectors.base import BaseCollector
from worktrace.config import AppConfig
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB

_LOGGER = logging.getLogger("worktrace.collectors.ai_agents")

MAX_TURN_TEXT_CHARS = 4000
MAX_TITLE_CHARS = 80
_SKIP_BLOCK_TYPES = {
    "tool_use",
    "tool_result",
    "toolcall",
    "toolresult",
    "thinking",
    "reasoning",
    "image",
    "file",
}


@dataclass
class ParsedTurn:
    """A single user-prompt + final assistant-reply turn."""

    turn_index: int
    timestamp: str
    user_prompt: str
    assistant_reply: str = ""
    model: str = ""


@dataclass
class ParsedSession:
    """Normalized AI agent session extracted from a local log file."""

    tool: str
    external_id: str
    title: str
    workspace_path: str
    started_at: str
    updated_at: str
    source_file: str
    file_mtime: float
    turns: list[ParsedTurn] = field(default_factory=list)


def _to_local_iso(value: Any, fallback_mtime: Optional[float] = None) -> str:
    """Convert an ISO string or epoch seconds/milliseconds to a local tz-aware ISO string."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        ts = float(value)
        if ts >= 1_000_000_000_000:
            ts /= 1000.0
        if ts > 0:
            return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone().isoformat()
    elif isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.isdigit():
            return _to_local_iso(int(raw), fallback_mtime=fallback_mtime)
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone().isoformat()
        except ValueError:
            pass

    if fallback_mtime is not None and fallback_mtime > 0:
        return datetime.fromtimestamp(fallback_mtime, tz=timezone.utc).astimezone().isoformat()
    return datetime.now(timezone.utc).astimezone().isoformat()


def _extract_text(content: Any) -> str:
    """Extract plain text from a string, content-block list, or dict."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                s = item.strip()
                if s:
                    parts.append(s)
            elif isinstance(item, dict):
                btype = str(item.get("type", "")).lower()
                if btype in _SKIP_BLOCK_TYPES:
                    continue
                text_val = item.get("text")
                if isinstance(text_val, str) and text_val.strip():
                    parts.append(text_val.strip())
                    continue
                nested = item.get("content")
                if nested is not None:
                    extracted = _extract_text(nested)
                    if extracted:
                        parts.append(extracted)
        return "\n".join(parts).strip()
    if isinstance(content, dict):
        btype = str(content.get("type", "")).lower()
        if btype in _SKIP_BLOCK_TYPES:
            return ""
        if isinstance(content.get("text"), str):
            return content["text"].strip()
        if "content" in content:
            return _extract_text(content["content"])
    return ""


def _trim_title(text: str, max_chars: int = MAX_TITLE_CHARS) -> str:
    collapsed = " ".join((text or "").split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max(1, max_chars - 3)].rstrip() + "..."


def _truncate_text(text: str, max_chars: int = MAX_TURN_TEXT_CHARS) -> str:
    if not text or len(text) <= max_chars:
        return text
    suffix = "\n...[truncated]"
    keep = max(1, max_chars - len(suffix))
    return text[:keep].rstrip() + suffix


def _iter_jsonl_lines(path: Path) -> Iterator[dict[str, Any]]:
    """Yield parsed JSON objects from a `.jsonl` or `.zst`/`.zstd` JSONL file."""
    suffix = path.suffix.lower()
    if suffix in {".zst", ".zstd"}:
        dctx = zstd.ZstdDecompressor()
        with path.open("rb") as fh:
            with dctx.stream_reader(fh) as reader:
                text_stream = io.TextIOWrapper(reader, encoding="utf-8", errors="replace")
                for line in text_stream:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(obj, dict):
                        yield obj
    else:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj, dict):
                    yield obj


class BaseAgentParser(ABC):
    """Abstract base class for AI agent conversation log parsers."""

    tool: str = "base"

    @abstractmethod
    def discover_files(self) -> list[Path]:
        """Return candidate log file paths for this agent."""

    @abstractmethod
    def parse_file(self, path: Path) -> list[ParsedSession]:
        """Parse ``path`` into zero or more normalized ``ParsedSession`` objects."""


class AntigravityParser(BaseAgentParser):
    """Parser for Antigravity (`agy`) transcript.jsonl files."""

    tool = "agy"

    _TAG_BLOCK_RE = re.compile(
        r"<(?:ADDITIONAL_METADATA|SYSTEM_MESSAGE|USER_SETTINGS_CHANGE)>.*?</(?:ADDITIONAL_METADATA|SYSTEM_MESSAGE|USER_SETTINGS_CHANGE)>",
        re.DOTALL | re.IGNORECASE,
    )
    _USER_REQUEST_TAG_RE = re.compile(r"</?USER_REQUEST>", re.IGNORECASE)

    @classmethod
    def _clean_agy_text(cls, text: str) -> str:
        """Strip AGY wrapper/system XML tags while preserving the user's actual request."""
        if not text:
            return ""
        cleaned = cls._TAG_BLOCK_RE.sub("", text)
        cleaned = cls._USER_REQUEST_TAG_RE.sub("", cleaned)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
        return cleaned.strip()

    def __init__(self, root_dir: Optional[Path] = None) -> None:
        self._root_dir = (
            Path(root_dir)
            if root_dir is not None
            else Path.home() / ".gemini" / "antigravity" / "brain"
        )

    def discover_files(self) -> list[Path]:
        if not self._root_dir.is_dir():
            return []
        return sorted(self._root_dir.glob("*/.system_generated/logs/transcript.jsonl"))

    def parse_file(self, path: Path) -> list[ParsedSession]:
        if not path.is_file():
            return []
        mtime = path.stat().st_mtime
        conv_id = path.parents[2].name if len(path.parents) >= 3 else path.stem

        turns: list[ParsedTurn] = []
        current_prompt: Optional[str] = None
        current_ts: str = ""
        last_reply: str = ""
        last_model: str = ""
        workspace_path: str = ""
        timestamps: list[str] = []

        def _flush_turn() -> None:
            nonlocal current_prompt, current_ts, last_reply, last_model
            if current_prompt is not None:
                turns.append(
                    ParsedTurn(
                        turn_index=len(turns),
                        timestamp=current_ts,
                        user_prompt=current_prompt,
                        assistant_reply=last_reply,
                        model=last_model,
                    )
                )
            current_prompt = None
            current_ts = ""
            last_reply = ""
            last_model = ""

        for obj in _iter_jsonl_lines(path):
            if not workspace_path:
                ws = obj.get("cwd") or obj.get("workspace_path")
                if isinstance(ws, str) and ws.strip():
                    workspace_path = ws.strip()

            ev_type = obj.get("type")
            if ev_type == "USER_INPUT":
                _flush_turn()
                prompt_text = self._clean_agy_text(_extract_text(obj.get("content")))
                if not prompt_text:
                    continue
                ts = _to_local_iso(obj.get("created_at"), fallback_mtime=mtime)
                timestamps.append(ts)
                current_prompt = prompt_text
                current_ts = ts
            elif ev_type == "PLANNER_RESPONSE":
                if current_prompt is None:
                    continue
                reply_text = _extract_text(obj.get("content"))
                if reply_text:
                    last_reply = reply_text
                    if isinstance(obj.get("model"), str):
                        last_model = obj["model"]
                    ts = _to_local_iso(obj.get("created_at"), fallback_mtime=mtime)
                    timestamps.append(ts)
            else:
                # Skip GENERIC and intermediate tool output frames
                continue

        _flush_turn()
        if not turns:
            return []

        title = _trim_title(self._clean_agy_text(turns[0].user_prompt))
        started_at = timestamps[0] if timestamps else _to_local_iso(None, fallback_mtime=mtime)
        updated_at = timestamps[-1] if timestamps else started_at

        return [
            ParsedSession(
                tool=self.tool,
                external_id=conv_id,
                title=title,
                workspace_path=workspace_path,
                started_at=started_at,
                updated_at=updated_at,
                source_file=str(path),
                file_mtime=mtime,
                turns=turns,
            )
        ]


class DSHParser(BaseAgentParser):
    """Parser for DeepSeek Harness (`dsh`) zstd-compressed or plain JSONL session logs."""

    tool = "dsh"

    def __init__(self, root_dir: Optional[Path] = None) -> None:
        self._root_dir = (
            Path(root_dir)
            if root_dir is not None
            else Path.home() / ".dsh" / "sessions"
        )

    def discover_files(self) -> list[Path]:
        if not self._root_dir.is_dir():
            return []
        found: dict[Path, None] = {}
        for pattern in ("*/*/session.v4.jsonl.zstd", "*/*/session.v4.jsonl.zst", "*/*/session.v4.jsonl"):
            for p in sorted(self._root_dir.glob(pattern)):
                if p.is_file():
                    found[p] = None
        return list(found.keys())

    def parse_file(self, path: Path) -> list[ParsedSession]:
        if not path.is_file():
            return []
        mtime = path.stat().st_mtime
        external_id = path.parent.name
        workspace_path = ""
        title = ""
        started_at = ""
        timestamps: list[str] = []

        turns: list[ParsedTurn] = []
        current_prompt: Optional[str] = None
        current_ts: str = ""
        current_turn_key: Any = None
        last_reply: str = ""
        last_model: str = ""

        def _flush_turn() -> None:
            nonlocal current_prompt, current_ts, current_turn_key, last_reply, last_model
            if current_prompt is not None:
                turns.append(
                    ParsedTurn(
                        turn_index=len(turns),
                        timestamp=current_ts,
                        user_prompt=current_prompt,
                        assistant_reply=last_reply,
                        model=last_model,
                    )
                )
            current_prompt = None
            current_ts = ""
            current_turn_key = None
            last_reply = ""
            last_model = ""

        for obj in _iter_jsonl_lines(path):
            ev_type = obj.get("type") or obj.get("event") or ""
            data = obj.get("data") if isinstance(obj.get("data"), dict) else {}

            if ev_type == "session":
                sid = obj.get("id") or data.get("id")
                if isinstance(sid, str) and sid.strip():
                    external_id = sid.strip()
                cwd = obj.get("cwd") or data.get("cwd")
                if isinstance(cwd, str) and cwd.strip():
                    workspace_path = cwd.strip()
                created = obj.get("createdAt") or data.get("createdAt") or obj.get("time")
                if created is not None:
                    started_at = _to_local_iso(created, fallback_mtime=mtime)
                    timestamps.append(started_at)
            elif ev_type == "session/title":
                t = data.get("title") or obj.get("title")
                if isinstance(t, str) and t.strip():
                    title = t.strip()
            elif ev_type == "user/message":
                _flush_turn()
                prompt_text = _extract_text(data.get("content") if "content" in data else obj.get("content"))
                if not prompt_text:
                    continue
                ts = _to_local_iso(obj.get("time") or obj.get("timestamp"), fallback_mtime=mtime)
                timestamps.append(ts)
                current_prompt = prompt_text
                current_ts = ts
                current_turn_key = data.get("turn")
            elif ev_type == "assistant/message":
                if current_prompt is None:
                    continue
                turn_key = data.get("turn")
                if current_turn_key is not None and turn_key is not None and turn_key != current_turn_key:
                    continue
                msg = data.get("message") if isinstance(data.get("message"), dict) else {}
                content = msg.get("content") if "content" in msg else data.get("content")
                reply_text = _extract_text(content)
                if reply_text:
                    last_reply = reply_text
                    model_val = msg.get("model") or data.get("model")
                    if isinstance(model_val, str):
                        last_model = model_val
                    ts = _to_local_iso(obj.get("time") or obj.get("timestamp"), fallback_mtime=mtime)
                    timestamps.append(ts)

        _flush_turn()
        if not turns:
            return []

        if not title:
            title = _trim_title(self._clean_agy_text(turns[0].user_prompt))
        if not started_at:
            started_at = timestamps[0] if timestamps else _to_local_iso(None, fallback_mtime=mtime)
        updated_at = timestamps[-1] if timestamps else started_at

        return [
            ParsedSession(
                tool=self.tool,
                external_id=external_id,
                title=title,
                workspace_path=workspace_path,
                started_at=started_at,
                updated_at=updated_at,
                source_file=str(path),
                file_mtime=mtime,
                turns=turns,
            )
        ]


class CodexParser(BaseAgentParser):
    """Parser for OpenAI Codex CLI/Desktop JSONL & `.jsonl.zst` session logs."""

    tool = "codex"

    def __init__(
        self,
        codex_home: Optional[Path] = None,
        extra_dirs: Optional[list[Path]] = None,
    ) -> None:
        self._codex_home = (
            Path(codex_home) if codex_home is not None else Path.home() / ".codex"
        )
        if extra_dirs is not None:
            self._extra_dirs = [Path(d) for d in extra_dirs]
        else:
            candidates: list[Path] = []
            for env_var in ("APPDATA", "LOCALAPPDATA"):
                val = os.environ.get(env_var, "").strip()
                if val:
                    candidates.append(Path(val) / "Codex")
            self._extra_dirs = candidates

    def discover_files(self) -> list[Path]:
        found: dict[Path, None] = {}
        for sub in ("sessions", "archived_sessions"):
            base = self._codex_home / sub
            if base.is_dir():
                for pattern in ("**/*.jsonl", "**/*.jsonl.zst", "**/*.jsonl.zstd"):
                    for p in sorted(base.glob(pattern)):
                        if p.is_file():
                            found[p] = None

        hist = self._codex_home / "history.jsonl"
        if hist.is_file():
            found[hist] = None

        for extra in self._extra_dirs:
            if extra.is_dir():
                for pattern in ("**/*.jsonl", "**/*.jsonl.zst", "**/*.jsonl.zstd"):
                    for p in sorted(extra.glob(pattern)):
                        if p.is_file():
                            found[p] = None

        return list(found.keys())

    def parse_file(self, path: Path) -> list[ParsedSession]:
        if not path.is_file():
            return []
        if path.name == "history.jsonl":
            return self._parse_history_file(path)
        return self._parse_rollout_file(path)

    def _parse_history_file(self, path: Path) -> list[ParsedSession]:
        mtime = path.stat().st_mtime
        grouped: dict[str, list[tuple[str, str]]] = {}

        for obj in _iter_jsonl_lines(path):
            sid = str(obj.get("session_id") or "").strip()
            text = _extract_text(obj.get("text"))
            if not sid or not text:
                continue
            ts = _to_local_iso(obj.get("ts") or obj.get("timestamp"), fallback_mtime=mtime)
            grouped.setdefault(sid, []).append((ts, text))

        sessions: list[ParsedSession] = []
        for sid, items in grouped.items():
            turns = [
                ParsedTurn(
                    turn_index=idx,
                    timestamp=ts,
                    user_prompt=text,
                    assistant_reply="",
                )
                for idx, (ts, text) in enumerate(items)
            ]
            sessions.append(
                ParsedSession(
                    tool=self.tool,
                    external_id=sid,
                    title=_trim_title(turns[0].user_prompt),
                    workspace_path="",
                    started_at=items[0][0],
                    updated_at=items[-1][0],
                    source_file=str(path),
                    file_mtime=mtime,
                    turns=turns,
                )
            )
        return sessions

    def _parse_rollout_file(self, path: Path) -> list[ParsedSession]:
        mtime = path.stat().st_mtime
        external_id = path.stem
        if external_id.endswith(".jsonl"):
            external_id = external_id[:-6]
        workspace_path = ""
        started_at = ""
        timestamps: list[str] = []

        turns: list[ParsedTurn] = []
        current_prompt: Optional[str] = None
        current_ts: str = ""
        last_reply: str = ""
        last_model: str = ""

        def _flush_turn() -> None:
            nonlocal current_prompt, current_ts, last_reply, last_model
            if current_prompt is not None:
                turns.append(
                    ParsedTurn(
                        turn_index=len(turns),
                        timestamp=current_ts,
                        user_prompt=current_prompt,
                        assistant_reply=last_reply,
                        model=last_model,
                    )
                )
            current_prompt = None
            current_ts = ""
            last_reply = ""
            last_model = ""

        for obj in _iter_jsonl_lines(path):
            ev_type = str(obj.get("type") or "")
            payload = obj.get("payload") if isinstance(obj.get("payload"), dict) else {}
            ts_raw = obj.get("timestamp") or payload.get("timestamp")

            if ev_type == "session_meta":
                meta = payload or obj
                sid = meta.get("id") or meta.get("session_id")
                if isinstance(sid, str) and sid.strip():
                    external_id = sid.strip()
                cwd = meta.get("cwd")
                if isinstance(cwd, str) and cwd.strip():
                    workspace_path = cwd.strip()
                if ts_raw is not None:
                    started_at = _to_local_iso(ts_raw, fallback_mtime=mtime)
                    timestamps.append(started_at)
                continue

            role = ""
            content: Any = None
            model_val = ""

            if ev_type == "response_item":
                p_type = str(payload.get("type") or "")
                if p_type == "message" or payload.get("role") in {"user", "assistant"}:
                    role = str(payload.get("role") or "")
                    content = payload.get("content")
                    model_val = str(payload.get("model") or "")
            elif ev_type == "event_msg":
                p_type = str(payload.get("type") or "")
                if p_type == "user_message":
                    role = "user"
                    content = payload.get("message") or payload.get("text") or payload.get("content")
                elif p_type in {"agent_message", "assistant_message"}:
                    role = "assistant"
                    content = payload.get("message") or payload.get("text") or payload.get("content")
            elif ev_type == "message" or obj.get("role") in {"user", "assistant"}:
                role = str(obj.get("role") or "")
                content = obj.get("content")
                model_val = str(obj.get("model") or "")

            if role == "user":
                text = _extract_text(content)
                if not text:
                    continue
                _flush_turn()
                ts = _to_local_iso(ts_raw, fallback_mtime=mtime)
                timestamps.append(ts)
                current_prompt = text
                current_ts = ts
            elif role == "assistant":
                if current_prompt is None:
                    continue
                text = _extract_text(content)
                if text:
                    last_reply = text
                    if model_val:
                        last_model = model_val
                    ts = _to_local_iso(ts_raw, fallback_mtime=mtime)
                    timestamps.append(ts)

        _flush_turn()
        if not turns:
            return []

        if not started_at:
            started_at = timestamps[0] if timestamps else _to_local_iso(None, fallback_mtime=mtime)
        updated_at = timestamps[-1] if timestamps else started_at

        return [
            ParsedSession(
                tool=self.tool,
                external_id=external_id,
                title=_trim_title(turns[0].user_prompt),
                workspace_path=workspace_path,
                started_at=started_at,
                updated_at=updated_at,
                source_file=str(path),
                file_mtime=mtime,
                turns=turns,
            )
        ]


class ClaudeCodeParser(BaseAgentParser):
    """Parser for Claude Code (`~/.claude/projects/*/*.jsonl`) logs."""

    tool = "claude"

    def __init__(self, root_dir: Optional[Path] = None) -> None:
        self._root_dir = (
            Path(root_dir)
            if root_dir is not None
            else Path.home() / ".claude" / "projects"
        )

    def discover_files(self) -> list[Path]:
        if not self._root_dir.is_dir():
            return []
        return sorted(p for p in self._root_dir.glob("*/*.jsonl") if p.is_file())

    def parse_file(self, path: Path) -> list[ParsedSession]:
        if not path.is_file():
            return []
        mtime = path.stat().st_mtime
        external_id = path.stem
        workspace_path = ""
        timestamps: list[str] = []

        turns: list[ParsedTurn] = []
        current_prompt: Optional[str] = None
        current_ts: str = ""
        last_reply: str = ""
        last_model: str = ""

        def _flush_turn() -> None:
            nonlocal current_prompt, current_ts, last_reply, last_model
            if current_prompt is not None:
                turns.append(
                    ParsedTurn(
                        turn_index=len(turns),
                        timestamp=current_ts,
                        user_prompt=current_prompt,
                        assistant_reply=last_reply,
                        model=last_model,
                    )
                )
            current_prompt = None
            current_ts = ""
            last_reply = ""
            last_model = ""

        for obj in _iter_jsonl_lines(path):
            sid = obj.get("sessionId") or obj.get("session_id")
            if isinstance(sid, str) and sid.strip():
                external_id = sid.strip()
            if not workspace_path:
                cwd = obj.get("cwd")
                if isinstance(cwd, str) and cwd.strip():
                    workspace_path = cwd.strip()

            ev_type = str(obj.get("type") or "")
            if ev_type not in {"user", "assistant"}:
                continue

            msg = obj.get("message") if isinstance(obj.get("message"), dict) else {}
            content = msg.get("content") if "content" in msg else obj.get("content")
            text = _extract_text(content)
            if not text:
                continue

            ts = _to_local_iso(obj.get("timestamp"), fallback_mtime=mtime)
            timestamps.append(ts)

            if ev_type == "user":
                _flush_turn()
                current_prompt = text
                current_ts = ts
            elif ev_type == "assistant":
                if current_prompt is None:
                    continue
                last_reply = text
                model_val = msg.get("model") or obj.get("model")
                if isinstance(model_val, str):
                    last_model = model_val

        _flush_turn()
        if not turns:
            return []

        started_at = timestamps[0] if timestamps else _to_local_iso(None, fallback_mtime=mtime)
        updated_at = timestamps[-1] if timestamps else started_at

        return [
            ParsedSession(
                tool=self.tool,
                external_id=external_id,
                title=_trim_title(turns[0].user_prompt),
                workspace_path=workspace_path,
                started_at=started_at,
                updated_at=updated_at,
                source_file=str(path),
                file_mtime=mtime,
                turns=turns,
            )
        ]


class PiAgentParser(BaseAgentParser):
    """Parser for Pi Coding Agent (`~/.pi/agent/sessions/*/*.jsonl`) v3 session logs."""

    tool = "pi"

    _SKILL_BLOCK_RE = re.compile(
        r'<skill\s+name="([^"]+)"[^>]*>.*?</skill>',
        re.DOTALL | re.IGNORECASE,
    )

    @classmethod
    def _clean_pi_user_text(cls, text: str) -> str:
        """Strip `<skill ...>...</skill>` XML wrapper blocks while preserving user text."""
        if not text:
            return ""
        skill_names: list[str] = []

        def _repl(match: re.Match[str]) -> str:
            name = (match.group(1) or "").strip()
            if name:
                skill_names.append(name)
            return ""

        cleaned = cls._SKILL_BLOCK_RE.sub(_repl, text)
        cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
        if cleaned:
            return cleaned
        if skill_names:
            return " ".join(f"[skill:{n}]" for n in skill_names)
        return ""

    def __init__(self, root_dir: Optional[Path] = None) -> None:
        if root_dir is not None:
            self._root_dir = Path(root_dir)
        else:
            env_dir = os.environ.get("PI_CODING_AGENT_DIR", "").strip()
            if env_dir:
                self._root_dir = Path(env_dir).expanduser() / "sessions"
            else:
                self._root_dir = Path.home() / ".pi" / "agent" / "sessions"

    def discover_files(self) -> list[Path]:
        if not self._root_dir.is_dir():
            return []
        return sorted(p for p in self._root_dir.glob("*/*.jsonl") if p.is_file())

    def parse_file(self, path: Path) -> list[ParsedSession]:
        if not path.is_file():
            return []
        mtime = path.stat().st_mtime
        external_id = path.stem
        workspace_path = ""
        started_at = ""
        default_model = ""
        timestamps: list[str] = []

        turns: list[ParsedTurn] = []
        current_prompt: Optional[str] = None
        current_ts: str = ""
        last_reply: str = ""
        last_model: str = ""

        def _flush_turn() -> None:
            nonlocal current_prompt, current_ts, last_reply, last_model
            if current_prompt is not None:
                turns.append(
                    ParsedTurn(
                        turn_index=len(turns),
                        timestamp=current_ts,
                        user_prompt=current_prompt,
                        assistant_reply=last_reply,
                        model=last_model,
                    )
                )
            current_prompt = None
            current_ts = ""
            last_reply = ""
            last_model = ""

        for obj in _iter_jsonl_lines(path):
            ev_type = str(obj.get("type") or "")
            if ev_type == "session":
                sid = obj.get("id")
                if isinstance(sid, str) and sid.strip():
                    external_id = sid.strip()
                cwd = obj.get("cwd")
                if isinstance(cwd, str) and cwd.strip():
                    workspace_path = cwd.strip()
                if obj.get("timestamp") is not None:
                    started_at = _to_local_iso(obj.get("timestamp"), fallback_mtime=mtime)
                    timestamps.append(started_at)
                continue

            if ev_type == "model_change":
                mid = obj.get("modelId")
                if isinstance(mid, str) and mid.strip():
                    default_model = mid.strip()
                continue

            if ev_type != "message":
                continue

            msg = obj.get("message")
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "")
            if role in ("system", "toolResult"):
                continue

            if role == "user":
                raw_text = _extract_text(msg.get("content"))
                prompt_text = self._clean_pi_user_text(raw_text)
                if not prompt_text:
                    continue
                _flush_turn()
                ts = _to_local_iso(
                    msg.get("timestamp") or obj.get("timestamp"),
                    fallback_mtime=mtime,
                )
                timestamps.append(ts)
                current_prompt = prompt_text
                current_ts = ts
            elif role == "assistant":
                if current_prompt is None:
                    continue
                reply_text = _extract_text(msg.get("content"))
                if reply_text:
                    last_reply = reply_text
                    model_val = msg.get("model")
                    last_model = (
                        model_val.strip()
                        if isinstance(model_val, str) and model_val.strip()
                        else default_model
                    )
                    ts = _to_local_iso(
                        msg.get("timestamp") or obj.get("timestamp"),
                        fallback_mtime=mtime,
                    )
                    timestamps.append(ts)

        _flush_turn()
        if not turns:
            return []

        if not started_at:
            started_at = timestamps[0] if timestamps else _to_local_iso(None, fallback_mtime=mtime)
        updated_at = timestamps[-1] if timestamps else started_at

        return [
            ParsedSession(
                tool=self.tool,
                external_id=external_id,
                title=_trim_title(turns[0].user_prompt),
                workspace_path=workspace_path,
                started_at=started_at,
                updated_at=updated_at,
                source_file=str(path),
                file_mtime=mtime,
                turns=turns,
            )
        ]


class CustomJSONLParser(BaseAgentParser):
    """Parser for user-configured custom JSONL/Zstd AI conversation paths."""

    tool = "custom"

    def __init__(self, custom_paths: Optional[list[str | Path]] = None) -> None:
        from worktrace.collectors.custom_agent_parser import expand_user_path

        self._custom_paths = [expand_user_path(str(p)) for p in (custom_paths or []) if str(p).strip()]

    def discover_files(self) -> list[Path]:
        found: dict[Path, None] = {}
        for p in self._custom_paths:
            if p.is_file():
                found[p] = None
            elif p.is_dir():
                for pattern in ("**/*.jsonl", "**/*.jsonl.zst", "**/*.jsonl.zstd"):
                    for child in sorted(p.glob(pattern)):
                        if child.is_file():
                            found[child] = None
        return list(found.keys())

    def parse_file(self, path: Path) -> list[ParsedSession]:
        if not path.is_file():
            return []
        mtime = path.stat().st_mtime
        external_id = path.stem
        workspace_path = ""
        timestamps: list[str] = []

        turns: list[ParsedTurn] = []
        current_prompt: Optional[str] = None
        current_ts: str = ""
        last_reply: str = ""
        last_model: str = ""

        def _flush_turn() -> None:
            nonlocal current_prompt, current_ts, last_reply, last_model
            if current_prompt is not None:
                turns.append(
                    ParsedTurn(
                        turn_index=len(turns),
                        timestamp=current_ts,
                        user_prompt=current_prompt,
                        assistant_reply=last_reply,
                        model=last_model,
                    )
                )
            current_prompt = None
            current_ts = ""
            last_reply = ""
            last_model = ""

        for obj in _iter_jsonl_lines(path):
            if not workspace_path:
                cwd = obj.get("cwd") or obj.get("workspace_path")
                if isinstance(cwd, str) and cwd.strip():
                    workspace_path = cwd.strip()

            ts = _to_local_iso(
                obj.get("timestamp") or obj.get("created_at") or obj.get("time"),
                fallback_mtime=mtime,
            )

            # Direct turn format
            if "user_prompt" in obj:
                _flush_turn()
                prompt = _extract_text(obj.get("user_prompt"))
                if not prompt:
                    continue
                reply = _extract_text(obj.get("assistant_reply"))
                timestamps.append(ts)
                turns.append(
                    ParsedTurn(
                        turn_index=len(turns),
                        timestamp=ts,
                        user_prompt=prompt,
                        assistant_reply=reply,
                        model=str(obj.get("model") or ""),
                    )
                )
                continue

            role = str(obj.get("role") or obj.get("type") or "").lower()
            content = obj.get("content")
            if content is None and isinstance(obj.get("message"), dict):
                content = obj["message"].get("content")

            if role in {"user", "user_input", "user/message"}:
                prompt = _extract_text(content)
                if not prompt:
                    continue
                _flush_turn()
                timestamps.append(ts)
                current_prompt = prompt
                current_ts = ts
            elif role in {"assistant", "planner_response", "assistant/message"}:
                if current_prompt is None:
                    continue
                reply = _extract_text(content)
                if reply:
                    last_reply = reply
                    last_model = str(obj.get("model") or "")
                    timestamps.append(ts)

        _flush_turn()
        if not turns:
            return []

        started_at = timestamps[0] if timestamps else _to_local_iso(None, fallback_mtime=mtime)
        updated_at = timestamps[-1] if timestamps else started_at

        return [
            ParsedSession(
                tool=self.tool,
                external_id=external_id,
                title=_trim_title(turns[0].user_prompt),
                workspace_path=workspace_path,
                started_at=started_at,
                updated_at=updated_at,
                source_file=str(path),
                file_mtime=mtime,
                turns=turns,
            )
        ]


class AIAgentCollector(BaseCollector):
    """Incremental collector orchestrating all enabled AI agent log parsers."""

    name = "ai_agents"

    def __init__(
        self,
        config: AppConfig,
        db: WorkTraceDB,
        privacy: PrivacyGuard,
        parsers: Optional[list[BaseAgentParser]] = None,
        auto_scanner: Optional[Any] = None,
    ) -> None:
        super().__init__(config=config, db=db, privacy=privacy)
        self._custom_parsers = parsers
        if auto_scanner is not None:
            self._auto_scanner = auto_scanner
        else:
            from worktrace.collectors.custom_agent_parser import AutoDiscoveredAgentScanner

            self._auto_scanner = AutoDiscoveredAgentScanner()

    def invalidate_autodiscover_cache(self) -> None:
        if hasattr(self._auto_scanner, "invalidate_cache"):
            self._auto_scanner.invalidate_cache()

    def get_discovered_sources(self) -> list[dict[str, Any]]:
        cfg = self._config.collectors.ai_agents
        if not cfg.auto_discover or not hasattr(self._auto_scanner, "list_discovered_summary"):
            return []
        return list(self._auto_scanner.list_discovered_summary(exclude_tools=cfg.auto_discover_exclude))

    def is_enabled(self, config: AppConfig) -> bool:
        return config.collectors.ai_agents.enabled

    def _poll_interval_sec(self) -> float:
        return float(self._config.collectors.ai_agents.poll_interval_sec)

    def _build_parsers(self) -> list[BaseAgentParser]:
        if self._custom_parsers is not None:
            return list(self._custom_parsers)

        from worktrace.collectors.custom_agent_parser import ConfigurableAgentParser

        cfg = self._config.collectors.ai_agents
        parsers: list[BaseAgentParser] = []
        if cfg.agy:
            parsers.append(AntigravityParser())
        if cfg.dsh:
            parsers.append(DSHParser())
        if cfg.codex:
            parsers.append(CodexParser())
        if cfg.claude:
            parsers.append(ClaudeCodeParser())
        if cfg.pi:
            parsers.append(PiAgentParser())
        for src in cfg.custom_sources or []:
            if src.enabled and src.paths:
                parsers.append(ConfigurableAgentParser(src))  # type: ignore[arg-type]
        if cfg.custom_paths:
            parsers.append(CustomJSONLParser(cfg.custom_paths))
        return parsers

    def _persist_sessions(self, parsed_sessions: list[ParsedSession]) -> tuple[int, int]:
        sessions_updated = 0
        turns_saved = 0
        for sess in parsed_sessions:
            safe_title = self._privacy.redact(sess.title)
            turns_payload: list[dict[str, Any]] = []
            for turn in sess.turns:
                prompt = _truncate_text(self._privacy.redact(turn.user_prompt))
                reply = _truncate_text(self._privacy.redact(turn.assistant_reply))
                turns_payload.append(
                    {
                        "turn_index": turn.turn_index,
                        "timestamp": turn.timestamp,
                        "user_prompt": prompt,
                        "assistant_reply": reply,
                        "model": turn.model,
                    }
                )

            session_id = self._db.upsert_ai_session(
                tool=sess.tool,
                external_id=sess.external_id,
                title=safe_title,
                workspace_path=sess.workspace_path,
                started_at=sess.started_at,
                updated_at=sess.updated_at,
                source_file=sess.source_file,
                file_mtime=sess.file_mtime,
                turn_count=len(turns_payload),
            )
            self._db.replace_ai_turns(session_id, turns_payload)
            sessions_updated += 1
            turns_saved += len(turns_payload)
        return sessions_updated, turns_saved

    def _collect_once(self) -> dict[str, Any]:
        if self._privacy.is_paused():
            return {
                "paused": True,
                "files_scanned": 0,
                "files_skipped": 0,
                "sessions_updated": 0,
                "turns_saved": 0,
            }

        files_scanned = 0
        files_skipped = 0
        sessions_updated = 0
        turns_saved = 0
        seen_files: set[str] = set()

        def _norm_key(p: Path) -> str:
            return os.path.normcase(os.path.normpath(str(p)))

        for parser in self._build_parsers():
            for path in parser.discover_files():
                key = _norm_key(path)
                if key in seen_files:
                    continue
                seen_files.add(key)

                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue

                prev_mtime = self._db.get_ai_session_mtime(str(path), tool=parser.tool)
                if prev_mtime is not None and abs(mtime - prev_mtime) < 1e-6:
                    files_skipped += 1
                    continue

                files_scanned += 1
                try:
                    parsed_sessions = parser.parse_file(path)
                except Exception as exc:
                    _LOGGER.warning("Failed parsing %s with %s: %s", path, parser.tool, exc)
                    continue

                su, ts = self._persist_sessions(parsed_sessions)
                sessions_updated += su
                turns_saved += ts

        cfg = self._config.collectors.ai_agents
        if self._custom_parsers is None and cfg.auto_discover:
            for tool_id, path in self._auto_scanner.discover_entries(
                exclude_tools=cfg.auto_discover_exclude
            ):
                key = _norm_key(path)
                if key in seen_files:
                    continue
                seen_files.add(key)

                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue

                prev_mtime = self._db.get_ai_session_mtime(str(path), tool=tool_id)
                if prev_mtime is not None and abs(mtime - prev_mtime) < 1e-6:
                    files_skipped += 1
                    continue

                files_scanned += 1
                try:
                    parsed_sessions = self._auto_scanner.parse_file(tool_id, path)
                except Exception as exc:
                    _LOGGER.warning("Failed auto-parsing %s as %s: %s", path, tool_id, exc)
                    continue

                su, ts = self._persist_sessions(parsed_sessions)
                sessions_updated += su
                turns_saved += ts

        return {
            "files_scanned": files_scanned,
            "files_skipped": files_skipped,
            "sessions_updated": sessions_updated,
            "turns_saved": turns_saved,
        }
