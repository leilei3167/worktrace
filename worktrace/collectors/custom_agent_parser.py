"""Generic AI agent conversation discovery, format detection, and configurable parsing."""

from __future__ import annotations

import collections
import fnmatch
import json
import logging
import os
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

from worktrace.config import CustomAgentFieldMap, CustomAgentSourceConfig
from worktrace.privacy import PrivacyGuard

_LOGGER = logging.getLogger("worktrace.collectors.custom_agent_parser")

SUPPORTED_PARSERS = (
    "auto",
    "codex",
    "claude",
    "pi",
    "agy",
    "dsh",
    "generic_jsonl",
    "generic_json",
)

_SESSION_DIR_NAMES = frozenset(
    {"sessions", "archived_sessions", "conversations", "transcripts", "chats"}
)
_SKIP_TOP_DIRS = frozenset(
    {
        "microsoft",
        "google",
        "temp",
        "tmp",
        "packages",
        "programs",
        "pip",
        "uv",
        "npm",
        "npm-cache",
        "yarn",
        "pnpm",
        "cache",
        "caches",
        "crashdumps",
        "d3dscache",
        "squirreltemp",
        "worktrace",
        "codex",
        "claude",
        "anthropic",
        "cursor",
        "antigravity",
        "pyinstaller",
        "mozilla",
        "electron",
        "discord",
        "slack",
        "feishu",
        "lark",
        "wechat",
        "tencent",
        "nvidia",
        "intel",
        "amd",
        "adobe",
        "jetbrains",
        "vscode",
        "code",
        "github",
        "git",
        "go-build",
        "cargo",
        "rustup",
        "local",
        "roaming",
        "locallow",
        "windows",
        "drivers",
    }
)
_SKIP_DOT_DIRS = frozenset(
    {
        ".gemini",
        ".dsh",
        ".codex",
        ".claude",
        ".pi",
        ".git",
        ".ssh",
        ".vscode",
        ".cursor",
        ".cache",
        ".config",
        ".local",
        ".npm",
        ".cargo",
        ".rustup",
        ".docker",
        ".kube",
        ".gradle",
        ".m2",
        ".nuget",
        ".venv",
        ".ipython",
        ".jupyter",
        ".matplotlib",
    }
)
_SKIP_INNER_DIRS = frozenset(
    {
        "cache",
        "caches",
        "gpucache",
        "code cache",
        "node_modules",
        "logs",
        "crashes",
        "diagnostics",
        "blob_storage",
        "shadercache",
        "network",
        "partitions",
        "skills",
        ".git",
        "tmp",
        "temp",
    }
)

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9_-]+")
_SLUG_DASH_RE = re.compile(r"-{2,}")


def expand_user_path(raw: str) -> Path:
    """Expand both environment variables (%VAR% / $VAR) and leading ~."""
    expanded = os.path.expandvars((raw or "").strip())
    return Path(expanded).expanduser()


def normalize_tool_id(raw: str, fallback: str = "custom") -> str:
    """Normalize a tool identifier or display name into a safe lowercase slug."""
    text = (raw or "").strip().lower()
    text = _SLUG_CLEAN_RE.sub("-", text)
    text = _SLUG_DASH_RE.sub("-", text).strip("-_")
    if not text:
        return fallback
    return text[:40].rstrip("-_") or fallback


def resolve_dot_path(obj: Any, path: str) -> Any:
    """Resolve a dotted key path (e.g. ``payload.message.content``) against nested dicts/lists."""
    dotted = (path or "").strip()
    if not dotted:
        return None
    cur = obj
    for part in dotted.split("."):
        if isinstance(cur, dict):
            if part not in cur:
                return None
            cur = cur[part]
        elif isinstance(cur, list) and part.isdigit():
            idx = int(part)
            if idx < 0 or idx >= len(cur):
                return None
            cur = cur[idx]
        else:
            return None
    return cur


def _glob_matches_rel(rel_posix: str, pattern: str) -> bool:
    pat = (pattern or "").replace("\\", "/").strip()
    if not pat:
        return False
    low_rel = rel_posix.lower()
    low_pat = pat.lower()
    if fnmatch.fnmatch(low_rel, low_pat):
        return True
    if low_pat.startswith("**/") and fnmatch.fnmatch(low_rel, low_pat[3:]):
        return True
    return False


def _is_excluded_path(path: Path, base: Path, exclude_globs: list[str]) -> bool:
    try:
        rel_posix = path.relative_to(base).as_posix()
    except ValueError:
        rel_posix = path.as_posix()
    full_posix = path.as_posix()
    for pat in exclude_globs:
        if _glob_matches_rel(rel_posix, pat) or _glob_matches_rel(full_posix, pat):
            return True
    return False


def detect_log_format(path: Path, max_records: int = 30) -> str:
    """Inspect a log file and return the best matching parser format name."""
    suffix = path.suffix.lower()
    if suffix == ".json":
        return "generic_json"

    from worktrace.collectors.ai_agent_collector import _iter_jsonl_lines

    saw_pi_session = False
    saw_pi_msg = False
    try:
        for idx, obj in enumerate(_iter_jsonl_lines(path)):
            if idx >= max_records:
                break
            ev_type = str(obj.get("type") or "")
            ev_name = str(obj.get("event") or "")
            if ev_type in {"session_meta", "response_item", "event_msg"}:
                return "codex"
            if "session_id" in obj and "text" in obj and "role" not in obj:
                return "codex"
            if ev_type in {"USER_INPUT", "PLANNER_RESPONSE"}:
                return "agy"
            if ev_type in {"user/message", "assistant/message"} or ev_name in {
                "user/message",
                "assistant/message",
            }:
                return "dsh"
            if ev_type == "session":
                saw_pi_session = True
            if ev_type == "model_change" or (
                ev_type == "message"
                and isinstance(obj.get("message"), dict)
                and obj["message"].get("role") in {"user", "assistant", "system", "toolResult"}
            ):
                saw_pi_msg = True
            if saw_pi_session and saw_pi_msg:
                return "pi"
            if ("sessionId" in obj or "session_id" in obj) and ev_type in {"user", "assistant"}:
                return "claude"
    except Exception as exc:
        _LOGGER.debug("Format detection failed for %s: %s", path, exc)
    return "generic_jsonl"


def _extract_field(obj: dict[str, Any], mapped_path: str, fallbacks: tuple[str, ...]) -> Any:
    if mapped_path:
        val = resolve_dot_path(obj, mapped_path)
        if val is not None:
            return val
    for key in fallbacks:
        if key in obj and obj[key] is not None:
            return obj[key]
    return None


def _parse_records_to_sessions(
    records: list[dict[str, Any]],
    *,
    path: Path,
    tool: str,
    field_map: CustomAgentFieldMap,
    external_id: str = "",
    title: str = "",
    workspace_path: str = "",
    require_both_roles: bool = False,
) -> list[Any]:
    from worktrace.collectors.ai_agent_collector import (
        ParsedSession,
        ParsedTurn,
        _extract_text,
        _to_local_iso,
        _trim_title,
    )

    mtime = path.stat().st_mtime
    user_roles = {r.strip().lower() for r in (field_map.user_roles or []) if r.strip()}
    assistant_roles = {r.strip().lower() for r in (field_map.assistant_roles or []) if r.strip()}
    if not user_roles:
        user_roles = {"user", "human", "user_input", "user/message"}
    if not assistant_roles:
        assistant_roles = {
            "assistant",
            "agent",
            "model",
            "planner_response",
            "assistant/message",
        }

    turns: list[ParsedTurn] = []
    timestamps: list[str] = []
    cur_prompt: Optional[str] = None
    cur_ts = ""
    last_reply = ""
    last_model = ""
    resolved_ws = workspace_path
    resolved_sid = external_id or path.stem

    def _flush() -> None:
        nonlocal cur_prompt, cur_ts, last_reply, last_model
        if cur_prompt is not None:
            turns.append(
                ParsedTurn(
                    turn_index=len(turns),
                    timestamp=cur_ts,
                    user_prompt=cur_prompt,
                    assistant_reply=last_reply,
                    model=last_model,
                )
            )
        cur_prompt = None
        cur_ts = ""
        last_reply = ""
        last_model = ""

    for obj in records:
        if not isinstance(obj, dict):
            continue
        if not resolved_ws:
            ws = _extract_field(obj, field_map.workspace_path, ("cwd", "workspace_path", "workspace"))
            if isinstance(ws, str) and ws.strip():
                resolved_ws = ws.strip()
        if not external_id and field_map.session_id_path:
            sid_val = resolve_dot_path(obj, field_map.session_id_path)
            if isinstance(sid_val, str) and sid_val.strip():
                resolved_sid = sid_val.strip()

        ts_raw = _extract_field(obj, field_map.timestamp_path, ("timestamp", "created_at", "time"))
        ts = _to_local_iso(ts_raw, fallback_mtime=mtime)
        model_raw = _extract_field(obj, field_map.model_path, ("model",))
        model_str = model_raw.strip() if isinstance(model_raw, str) else ""

        # Direct paired turn format
        has_mapped_pair = bool(field_map.user_prompt_path)
        if has_mapped_pair or "user_prompt" in obj:
            raw_prompt = (
                resolve_dot_path(obj, field_map.user_prompt_path)
                if has_mapped_pair
                else obj.get("user_prompt")
            )
            prompt = _extract_text(raw_prompt)
            if prompt:
                _flush()
                raw_reply = (
                    resolve_dot_path(obj, field_map.assistant_reply_path)
                    if field_map.assistant_reply_path
                    else obj.get("assistant_reply")
                )
                reply = _extract_text(raw_reply)
                timestamps.append(ts)
                turns.append(
                    ParsedTurn(
                        turn_index=len(turns),
                        timestamp=ts,
                        user_prompt=prompt,
                        assistant_reply=reply,
                        model=model_str,
                    )
                )
                continue

        role_raw = _extract_field(obj, field_map.role_path, ("role", "type", "sender"))
        role = str(role_raw or "").strip().lower()
        content_raw = _extract_field(obj, field_map.content_path, ("content", "text"))
        if content_raw is None and isinstance(obj.get("message"), dict):
            content_raw = obj["message"].get("content")
        text = _extract_text(content_raw)
        if not text:
            continue

        if role in user_roles:
            _flush()
            timestamps.append(ts)
            cur_prompt = text
            cur_ts = ts
        elif role in assistant_roles:
            if cur_prompt is None:
                continue
            last_reply = text
            if model_str:
                last_model = model_str
            timestamps.append(ts)

    _flush()
    if not turns:
        return []
    if require_both_roles and not any(t.assistant_reply for t in turns):
        return []

    started_at = timestamps[0] if timestamps else _to_local_iso(None, fallback_mtime=mtime)
    updated_at = timestamps[-1] if timestamps else started_at
    final_title = title.strip() if title.strip() else _trim_title(turns[0].user_prompt)

    return [
        ParsedSession(
            tool=tool,
            external_id=resolved_sid,
            title=final_title,
            workspace_path=resolved_ws,
            started_at=started_at,
            updated_at=updated_at,
            source_file=str(path),
            file_mtime=mtime,
            turns=turns,
        )
    ]


def parse_generic_jsonl(
    path: Path,
    tool: str,
    field_map: Optional[CustomAgentFieldMap] = None,
    *,
    require_both_roles: bool = False,
) -> list[Any]:
    """Parse a generic JSONL/Zstd file using optional dotted field mappings."""
    from worktrace.collectors.ai_agent_collector import _iter_jsonl_lines

    if not path.is_file():
        return []
    fmap = field_map or CustomAgentFieldMap()
    records = list(_iter_jsonl_lines(path))
    return _parse_records_to_sessions(
        records,
        path=path,
        tool=tool,
        field_map=fmap,
        require_both_roles=require_both_roles,
    )


def parse_generic_json(
    path: Path,
    tool: str,
    field_map: Optional[CustomAgentFieldMap] = None,
) -> list[Any]:
    """Parse a single JSON conversation file (array or object with messages/turns/history)."""
    if not path.is_file():
        return []
    fmap = field_map or CustomAgentFieldMap()
    try:
        raw = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return []

    external_id = path.stem
    title = ""
    workspace_path = ""
    records: list[dict[str, Any]] = []

    if isinstance(raw, list):
        records = [item for item in raw if isinstance(item, dict)]
    elif isinstance(raw, dict):
        if fmap.session_id_path:
            sid = resolve_dot_path(raw, fmap.session_id_path)
            if isinstance(sid, str) and sid.strip():
                external_id = sid.strip()
        if fmap.title_path:
            t = resolve_dot_path(raw, fmap.title_path)
            if isinstance(t, str) and t.strip():
                title = t.strip()
        if fmap.workspace_path:
            ws = resolve_dot_path(raw, fmap.workspace_path)
            if isinstance(ws, str) and ws.strip():
                workspace_path = ws.strip()

        if fmap.messages_path:
            items = resolve_dot_path(raw, fmap.messages_path)
            if isinstance(items, list):
                records = [item for item in items if isinstance(item, dict)]
        else:
            for key in ("messages", "turns", "history", "items", "events"):
                if isinstance(raw.get(key), list):
                    records = [item for item in raw[key] if isinstance(item, dict)]
                    break
            if not records:
                records = [raw]

    return _parse_records_to_sessions(
        records,
        path=path,
        tool=tool,
        field_map=fmap,
        external_id=external_id,
        title=title,
        workspace_path=workspace_path,
        require_both_roles=False,
    )


def _dispatch_parse(
    path: Path,
    fmt: str,
    tool: str,
    field_map: Optional[CustomAgentFieldMap] = None,
    *,
    require_both_roles: bool = False,
) -> list[Any]:
    from worktrace.collectors.ai_agent_collector import (
        AntigravityParser,
        ClaudeCodeParser,
        CodexParser,
        DSHParser,
        PiAgentParser,
    )

    if fmt == "codex":
        sessions = CodexParser(codex_home=path.parent, extra_dirs=[]).parse_file(path)
    elif fmt == "claude":
        sessions = ClaudeCodeParser(root_dir=path.parent).parse_file(path)
    elif fmt == "pi":
        sessions = PiAgentParser(root_dir=path.parent).parse_file(path)
    elif fmt == "agy":
        sessions = AntigravityParser(root_dir=path.parent).parse_file(path)
    elif fmt == "dsh":
        sessions = DSHParser(root_dir=path.parent).parse_file(path)
    elif fmt == "generic_json":
        sessions = parse_generic_json(path, tool=tool, field_map=field_map)
    else:
        sessions = parse_generic_jsonl(
            path,
            tool=tool,
            field_map=field_map,
            require_both_roles=require_both_roles,
        )

    return [replace(sess, tool=tool) for sess in sessions]


class ConfigurableAgentParser:
    """Parser adapter driven by a declarative ``CustomAgentSourceConfig``."""

    def __init__(self, source: CustomAgentSourceConfig) -> None:
        self.source = source
        self.tool = normalize_tool_id(source.id or source.name, fallback="custom")

    def _effective_format(self, path: Path) -> str:
        chosen = (self.source.parser or "auto").strip().lower()
        if chosen == "auto" or chosen not in SUPPORTED_PARSERS:
            return detect_log_format(path)
        return chosen

    def discover_files(self) -> list[Path]:
        max_bytes = max(1, int(self.source.max_file_size_mb or 50)) * 1024 * 1024
        include_globs = [g.strip() for g in (self.source.include_globs or []) if g.strip()]
        if not include_globs:
            include_globs = ["**/*.jsonl", "**/*.jsonl.zst", "**/*.jsonl.zstd"]
        exclude_globs = [g.strip() for g in (self.source.exclude_globs or []) if g.strip()]

        found: dict[Path, None] = {}
        for raw_path in self.source.paths:
            if not str(raw_path or "").strip():
                continue
            target = expand_user_path(raw_path)
            if target.is_file():
                try:
                    if target.stat().st_size <= max_bytes:
                        found[target] = None
                except OSError:
                    continue
            elif target.is_dir():
                for pattern in include_globs:
                    for child in sorted(target.glob(pattern)):
                        if not child.is_file():
                            continue
                        if _is_excluded_path(child, target, exclude_globs):
                            continue
                        try:
                            if child.stat().st_size > max_bytes:
                                continue
                        except OSError:
                            continue
                        found[child] = None
        return list(found.keys())

    def parse_file(self, path: Path) -> list[Any]:
        if not path.is_file():
            return []
        fmt = self._effective_format(path)
        return _dispatch_parse(
            path,
            fmt=fmt,
            tool=self.tool,
            field_map=self.source.field_map,
            require_both_roles=False,
        )


def _default_search_roots() -> list[tuple[Path, bool]]:
    roots: list[tuple[Path, bool]] = []
    for env_var in ("LOCALAPPDATA", "APPDATA"):
        val = os.environ.get(env_var, "").strip()
        if val:
            roots.append((Path(val), False))
    roots.append((Path.home(), True))
    return roots


class AutoDiscoveredAgentScanner:
    """Bounded, generic scanner that discovers AI agent session logs under standard app roots."""

    def __init__(
        self,
        search_roots: Optional[list[tuple[Path, bool]]] = None,
        *,
        max_file_size_mb: int = 50,
        root_refresh_sec: float = 300.0,
        max_dirs_per_session_root: int = 500,
    ) -> None:
        self._explicit_roots = search_roots is not None
        self._search_roots = search_roots
        self._max_bytes = max(1, int(max_file_size_mb)) * 1024 * 1024
        self._root_refresh_sec = float(root_refresh_sec)
        self._max_dirs_per_session_root = max(50, int(max_dirs_per_session_root))
        self._cache_ts: float = 0.0
        self._cached_entries: list[tuple[str, Path]] = []

    def invalidate_cache(self) -> None:
        self._cache_ts = 0.0
        self._cached_entries = []

    def _scan_session_root(self, label: str, session_root: Path) -> list[tuple[str, Path]]:
        found: list[tuple[str, Path]] = []
        queue: collections.deque[tuple[Path, int]] = collections.deque([(session_root, 0)])
        visited = 0
        while queue and visited < self._max_dirs_per_session_root:
            cur, depth = queue.popleft()
            visited += 1
            try:
                entries = list(os.scandir(cur))
            except OSError:
                continue
            for ent in entries:
                name_low = ent.name.lower()
                try:
                    if ent.is_dir(follow_symlinks=False):
                        if depth < 9 and name_low not in _SKIP_INNER_DIRS and "cache" not in name_low:
                            queue.append((Path(ent.path), depth + 1))
                    elif name_low.endswith((".jsonl", ".jsonl.zst", ".jsonl.zstd")):
                        if ent.stat(follow_symlinks=False).st_size <= self._max_bytes:
                            found.append((label, Path(ent.path)))
                except OSError:
                    continue
        return found

    def _scan_app_root(self, app_dir: Path, label: str) -> list[tuple[str, Path]]:
        found: list[tuple[str, Path]] = []
        queue: collections.deque[tuple[Path, int]] = collections.deque([(app_dir, 0)])
        while queue:
            cur, depth = queue.popleft()
            if depth > 2:
                continue
            try:
                entries = list(os.scandir(cur))
            except OSError:
                continue
            for ent in entries:
                name_low = ent.name.lower()
                try:
                    if not ent.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if name_low in _SKIP_INNER_DIRS or "cache" in name_low:
                    continue
                if name_low in _SESSION_DIR_NAMES:
                    found.extend(self._scan_session_root(label, Path(ent.path)))
                elif depth < 2:
                    queue.append((Path(ent.path), depth + 1))
        return found

    def _scan_all(self) -> list[tuple[str, Path]]:
        if not self._explicit_roots and os.environ.get("WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER") == "1":
            return []

        now = time.monotonic()
        if self._cache_ts > 0 and (now - self._cache_ts) < self._root_refresh_sec:
            return list(self._cached_entries)

        roots = self._search_roots if self._search_roots is not None else _default_search_roots()
        seen: set[str] = set()
        results: list[tuple[str, Path]] = []

        for root_dir, dotfiles_only in roots:
            if not root_dir.is_dir():
                continue
            try:
                children = list(os.scandir(root_dir))
            except OSError:
                continue
            for ent in children:
                name_low = ent.name.lower()
                try:
                    if not ent.is_dir(follow_symlinks=False):
                        continue
                except OSError:
                    continue
                if dotfiles_only:
                    if not ent.name.startswith(".") or name_low in _SKIP_DOT_DIRS:
                        continue
                    label = normalize_tool_id(ent.name.lstrip("."))
                else:
                    if name_low in _SKIP_TOP_DIRS:
                        continue
                    label = normalize_tool_id(ent.name)

                for tool_id, path in self._scan_app_root(Path(ent.path), label):
                    key = os.path.normcase(os.path.normpath(str(path)))
                    if key not in seen:
                        seen.add(key)
                        results.append((tool_id, path))

        results.sort(key=lambda item: (item[0], str(item[1])))
        self._cached_entries = results
        self._cache_ts = now
        return list(results)

    def discover_entries(self, exclude_tools: Optional[list[str]] = None) -> list[tuple[str, Path]]:
        excluded = {normalize_tool_id(t) for t in (exclude_tools or []) if str(t).strip()}
        return [(tool_id, path) for tool_id, path in self._scan_all() if tool_id not in excluded]

    def list_discovered_summary(self, exclude_tools: Optional[list[str]] = None) -> list[dict[str, Any]]:
        excluded = {normalize_tool_id(t) for t in (exclude_tools or []) if str(t).strip()}
        grouped: dict[str, list[Path]] = {}
        for tool_id, path in self._scan_all():
            grouped.setdefault(tool_id, []).append(path)
        summary: list[dict[str, Any]] = []
        for tool_id in sorted(grouped):
            paths = grouped[tool_id]
            try:
                common = os.path.commonpath([str(p.parent) for p in paths])
            except ValueError:
                common = str(paths[0].parent)
            summary.append(
                {
                    "id": tool_id,
                    "root_dir": common,
                    "file_count": len(paths),
                    "excluded": tool_id in excluded,
                }
            )
        return summary

    def parse_file(self, tool_id: str, path: Path) -> list[Any]:
        if not path.is_file():
            return []
        fmt = detect_log_format(path)
        return _dispatch_parse(
            path,
            fmt=fmt,
            tool=tool_id,
            require_both_roles=(fmt == "generic_jsonl"),
        )


def preview_custom_source(
    source: CustomAgentSourceConfig,
    privacy: Optional[PrivacyGuard] = None,
    max_files: int = 20,
) -> dict[str, Any]:
    """Perform a read-only dry-run discovery and parse preview for a custom source config."""
    parser = ConfigurableAgentParser(source)
    resolved_paths: list[dict[str, Any]] = []
    errors: list[str] = []

    for raw in source.paths:
        if not str(raw or "").strip():
            continue
        p = expand_user_path(raw)
        exists = p.exists()
        resolved_paths.append({"raw": raw, "resolved": str(p), "exists": exists})
        if not exists:
            errors.append(f"路径不存在: {p}")

    matched_files = parser.discover_files()

    def _mtime(p: Path) -> float:
        try:
            return p.stat().st_mtime
        except OSError:
            return 0.0

    matched_files.sort(key=_mtime, reverse=True)
    sampled = matched_files[: max(1, int(max_files))]

    detected_formats: set[str] = set()
    sessions_found = 0
    turns_found = 0
    sample_titles: list[str] = []

    for path in sampled:
        fmt = parser._effective_format(path)
        detected_formats.add(fmt)
        try:
            sessions = _dispatch_parse(
                path,
                fmt=fmt,
                tool=parser.tool,
                field_map=source.field_map,
                require_both_roles=False,
            )
        except Exception as exc:
            errors.append(f"解析失败 ({path.name}): {exc}")
            continue

        for sess in sessions:
            sessions_found += 1
            turns_found += len(sess.turns)
            if len(sample_titles) < 5 and sess.title:
                title = privacy.redact(sess.title) if privacy is not None else sess.title
                sample_titles.append(title)

    return {
        "ok": len(matched_files) > 0 and sessions_found > 0,
        "tool_id": parser.tool,
        "resolved_paths": resolved_paths,
        "files_matched": len(matched_files),
        "files_sampled": len(sampled),
        "detected_formats": sorted(detected_formats),
        "sessions_found": sessions_found,
        "turns_found": turns_found,
        "sample_titles": sample_titles,
        "errors": errors,
    }
