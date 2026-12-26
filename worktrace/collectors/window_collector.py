"""Foreground window, browser URL, AFK, and heartbeat collector."""

from __future__ import annotations

import re
from pathlib import PureWindowsPath
from typing import Any

from worktrace.collectors import win32_utils
from worktrace.collectors.base import BaseCollector
from worktrace.config import AppConfig

_CODING_PROCESSES = frozenset(
    {
        "code.exe",
        "code - insiders.exe",
        "cursor.exe",
        "windsurf.exe",
        "zed.exe",
        "antigravity.exe",
        "openidea.exe",
        "winc.exe",
        "pycharm64.exe",
        "idea64.exe",
        "webstorm64.exe",
        "goland64.exe",
        "clion64.exe",
        "rider64.exe",
        "devenv.exe",
        "sublime_text.exe",
        "notepad++.exe",
    }
)

_BROWSER_PROCESSES = frozenset(
    {
        "chrome.exe",
        "msedge.exe",
        "brave.exe",
        "firefox.exe",
        "arc.exe",
        "opera.exe",
        "vivaldi.exe",
    }
)

_IM_PROCESSES = frozenset(
    {
        "feishu.exe",
        "lark.exe",
        "wechat.exe",
        "weixin.exe",
        "wxwork.exe",
        "dingtalk.exe",
        "slack.exe",
        "teams.exe",
        "ms-teams.exe",
        "discord.exe",
        "telegram.exe",
        "qq.exe",
    }
)

_DOCS_PROCESSES = frozenset(
    {
        "winword.exe",
        "excel.exe",
        "powerpnt.exe",
        "onenote.exe",
        "notion.exe",
        "obsidian.exe",
        "typora.exe",
        "wps.exe",
        "et.exe",
        "wpp.exe",
        "acrobat.exe",
        "foxitpdfreader.exe",
    }
)

_TERMINAL_PROCESSES = frozenset(
    {
        "windowsterminal.exe",
        "wt.exe",
        "powershell.exe",
        "pwsh.exe",
        "cmd.exe",
        "alacritty.exe",
        "wezterm-gui.exe",
        "mintty.exe",
        "conemu64.exe",
    }
)

_DESIGN_PROCESSES = frozenset(
    {
        "figma.exe",
        "sketch.exe",
        "photoshop.exe",
        "illustrator.exe",
        "blender.exe",
        "xd.exe",
    }
)

_WIN_PATH_RE = re.compile(r"([A-Za-z]:\\[^\r\n\"*?<>|]+)")
_NOISE_WINDOW_TITLES = frozenset(
    {"系统托盘溢出窗口", "搜索", "search", "program manager"}
)


def classify_window(process_name: str, window_title: str = "", url: str = "") -> str:
    """Classify a foreground window into a high-level work category."""
    proc = (process_name or "").strip().lower()
    if proc in _CODING_PROCESSES:
        return "coding"
    if proc in _TERMINAL_PROCESSES:
        return "terminal"
    if proc in _IM_PROCESSES:
        return "im"
    if proc in _DOCS_PROCESSES:
        return "docs"
    if proc in _DESIGN_PROCESSES:
        return "design"
    if proc in _BROWSER_PROCESSES:
        return "browser"
    return "other"


def extract_project_hint(process_name: str, window_title: str) -> str:
    """Infer a project or workspace name from IDE or terminal window titles."""
    proc = (process_name or "").strip().lower()
    title = (window_title or "").strip()
    if not title:
        return ""

    if proc in {
        "code.exe",
        "code - insiders.exe",
        "cursor.exe",
        "windsurf.exe",
        "antigravity.exe",
    }:
        parts = [p.strip() for p in title.split(" - ") if p.strip()]
        if len(parts) >= 3:
            return parts[-2]
        if len(parts) == 2 and any(
            ide in parts[-1].lower()
            for ide in ("visual studio code", "cursor", "windsurf", "antigravity")
        ):
            return parts[0]

    if proc in {
        "openidea.exe",
        "pycharm64.exe",
        "idea64.exe",
        "webstorm64.exe",
        "goland64.exe",
        "clion64.exe",
        "rider64.exe",
    }:
        for sep in (" – ", " - "):
            if sep in title:
                candidate = title.split(sep, 1)[0].strip()
                if candidate:
                    return candidate

    if proc == "winc.exe":
        generic = {"", "winc", "设置", "settings", "preferences"}
        for sep in (" – ", " - "):
            if sep in title:
                candidate = title.split(sep, 1)[0].strip()
                return "" if candidate.lower() in generic else candidate
        return "" if title.lower() in generic else title

    if proc in _TERMINAL_PROCESSES:
        match = _WIN_PATH_RE.search(title)
        if match:
            path_str = match.group(1).rstrip("\\/ ")
            name = PureWindowsPath(path_str).name
            if name:
                return name

    return ""


class WindowCollector(BaseCollector):
    """Collects foreground window activity, browser URL, and AFK state."""

    name = "window"

    def is_enabled(self, config: AppConfig) -> bool:
        return bool(config.collectors.window.enabled)

    def _poll_interval_sec(self) -> float:
        return float(self._config.collectors.window.poll_interval_sec)

    def _collect_once(self) -> dict[str, Any]:
        info = win32_utils.get_foreground_window_info()
        win_cfg = self._config.collectors.window
        ts_iso = win32_utils.now_iso()
        proc_lower = (info.process_name or "").strip().lower()
        locked_fn = getattr(win32_utils, "is_workstation_locked", None)
        is_locked = proc_lower in {"lockapp.exe", "logonui.exe"} or (
            bool(locked_fn(info)) if callable(locked_fn) else False
        )
        if is_locked:
            row_id = self._db.upsert_window_heartbeat(
                timestamp=ts_iso,
                process_name="LockScreen",
                app_name="Screen Lock",
                window_title="Locked",
                url="",
                category="afk",
                is_afk=True,
                project_hint="",
                heartbeat_gap_sec=float(win_cfg.heartbeat_gap_sec),
            )
            return {
                "row_id": row_id,
                "process_name": "LockScreen",
                "category": "afk",
                "is_afk": True,
                "is_locked": True,
            }

        if not info.process_name and not info.window_title:
            return {"skipped": "no_window"}
        if (info.window_title or "").strip().lower() in _NOISE_WINDOW_TITLES:
            return {"skipped": "noise_window"}

        idle_sec = win32_utils.get_idle_seconds()
        is_afk = idle_sec >= float(win_cfg.afk_threshold_sec)

        url = win32_utils.extract_browser_url(info.hwnd, info.process_name)
        blocked, reason = self._privacy.is_blocked(
            process_name=info.process_name,
            window_title=info.window_title,
            url=url or None,
        )
        if blocked:
            return {"skipped": reason}

        safe_title = self._privacy.redact(info.window_title)
        safe_url = self._privacy.redact(url)
        category = classify_window(info.process_name, safe_title, safe_url)
        project_hint = extract_project_hint(info.process_name, safe_title)

        row_id = self._db.upsert_window_heartbeat(
            timestamp=ts_iso,
            process_name=info.process_name,
            app_name=info.app_name,
            window_title=safe_title,
            url=safe_url,
            category=category,
            is_afk=is_afk,
            project_hint=project_hint,
            heartbeat_gap_sec=float(win_cfg.heartbeat_gap_sec),
        )
        if is_afk:
            self._db.backfill_afk_window(
                before_id=row_id,
                now_iso=ts_iso,
                idle_sec=idle_sec,
                afk_threshold_sec=float(win_cfg.afk_threshold_sec),
                heartbeat_gap_sec=float(win_cfg.heartbeat_gap_sec),
            )
        return {
            "row_id": row_id,
            "process_name": info.process_name,
            "category": category,
            "is_afk": is_afk,
            "is_locked": False,
        }
