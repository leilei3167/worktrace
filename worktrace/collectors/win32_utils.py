"""Win32 ctypes helpers, Windows startup registry helpers, and bounded UIA helpers."""

from __future__ import annotations

import collections
import ctypes
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

_IS_WINDOWS = sys.platform == "win32"

_RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"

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

_APP_NAME_MAP: dict[str, str] = {
    "code.exe": "VS Code",
    "code - insiders.exe": "VS Code Insiders",
    "cursor.exe": "Cursor",
    "windsurf.exe": "Windsurf",
    "zed.exe": "Zed",
    "antigravity.exe": "Antigravity",
    "openidea.exe": "OpenIdea",
    "winc.exe": "Winc",
    "pycharm64.exe": "PyCharm",
    "idea64.exe": "IntelliJ IDEA",
    "webstorm64.exe": "WebStorm",
    "goland64.exe": "GoLand",
    "clion64.exe": "CLion",
    "devenv.exe": "Visual Studio",
    "chrome.exe": "Google Chrome",
    "msedge.exe": "Microsoft Edge",
    "brave.exe": "Brave",
    "firefox.exe": "Firefox",
    "arc.exe": "Arc",
    "opera.exe": "Opera",
    "vivaldi.exe": "Vivaldi",
    "windowsterminal.exe": "Windows Terminal",
    "wt.exe": "Windows Terminal",
    "powershell.exe": "PowerShell",
    "pwsh.exe": "PowerShell",
    "cmd.exe": "Command Prompt",
    "feishu.exe": "Feishu",
    "lark.exe": "Lark",
    "wechat.exe": "WeChat",
    "weixin.exe": "WeChat",
    "wxwork.exe": "WeCom",
    "dingtalk.exe": "DingTalk",
    "slack.exe": "Slack",
    "teams.exe": "Microsoft Teams",
    "ms-teams.exe": "Microsoft Teams",
    "discord.exe": "Discord",
    "notion.exe": "Notion",
    "obsidian.exe": "Obsidian",
    "winword.exe": "Microsoft Word",
    "excel.exe": "Microsoft Excel",
    "powerpnt.exe": "Microsoft PowerPoint",
    "explorer.exe": "File Explorer",
}


def now_iso() -> str:
    """Return the current local timezone-aware ISO-8601 timestamp."""
    return datetime.now().astimezone().isoformat()


@dataclass
class WindowInfo:
    """Snapshot of the foreground Win32 window and its owning process."""

    hwnd: int = 0
    pid: int = 0
    process_name: str = ""
    app_name: str = ""
    window_title: str = ""
    exe_path: str = ""


if _IS_WINDOWS:
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32

    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _CF_UNICODETEXT = 13

    class _LASTINPUTINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT),
            ("dwTime", wintypes.DWORD),
        ]

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    _user32.GetForegroundWindow.argtypes = []
    _user32.GetForegroundWindow.restype = wintypes.HWND

    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL

    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int

    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int

    _user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD

    _user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LASTINPUTINFO)]
    _user32.GetLastInputInfo.restype = wintypes.BOOL

    _user32.GetClipboardSequenceNumber.argtypes = []
    _user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

    _user32.OpenClipboard.argtypes = [wintypes.HWND]
    _user32.OpenClipboard.restype = wintypes.BOOL

    _user32.CloseClipboard.argtypes = []
    _user32.CloseClipboard.restype = wintypes.BOOL

    _user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
    _user32.IsClipboardFormatAvailable.restype = wintypes.BOOL

    _user32.GetClipboardData.argtypes = [wintypes.UINT]
    _user32.GetClipboardData.restype = wintypes.HANDLE

    _user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _user32.OpenInputDesktop.restype = wintypes.HANDLE

    _user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    _user32.CloseDesktop.restype = wintypes.BOOL

    _user32.GetUserObjectInformationW.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetUserObjectInformationW.restype = wintypes.BOOL

    _DESKTOP_SWITCHDESKTOP = 0x0100
    _UOI_NAME = 2

    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE

    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

    _kernel32.GetTickCount.argtypes = []
    _kernel32.GetTickCount.restype = wintypes.DWORD

    _kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalLock.restype = ctypes.c_void_p

    _kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _kernel32.GlobalUnlock.restype = wintypes.BOOL


def _derive_app_name(process_name: str) -> str:
    if not process_name:
        return ""
    lower = process_name.lower()
    if lower in _APP_NAME_MAP:
        return _APP_NAME_MAP[lower]
    return Path(process_name).stem


def get_foreground_window_info() -> WindowInfo:
    """Return metadata for the current foreground Win32 window."""
    if not _IS_WINDOWS:
        return WindowInfo()
    try:
        hwnd = int(_user32.GetForegroundWindow() or 0)
        if not hwnd:
            return WindowInfo()

        length = _user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            _user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value

        pid_val = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value)

        exe_path = ""
        process_name = ""
        if pid:
            handle = _kernel32.OpenProcess(
                _PROCESS_QUERY_LIMITED_INFORMATION, False, pid
            )
            if handle:
                try:
                    size = wintypes.DWORD(1024)
                    path_buf = ctypes.create_unicode_buffer(size.value)
                    if _kernel32.QueryFullProcessImageNameW(
                        handle, 0, path_buf, ctypes.byref(size)
                    ):
                        exe_path = path_buf.value
                        process_name = Path(exe_path).name
                finally:
                    _kernel32.CloseHandle(handle)

        return WindowInfo(
            hwnd=hwnd,
            pid=pid,
            process_name=process_name,
            app_name=_derive_app_name(process_name),
            window_title=title,
            exe_path=exe_path,
        )
    except Exception:
        return WindowInfo()


def get_window_rect(hwnd: int) -> Optional[tuple[int, int, int, int]]:
    """Return ``(left, top, width, height)`` for ``hwnd`` when size is at least 80x80."""
    if not _IS_WINDOWS or not hwnd:
        return None
    try:
        rect = _RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
        width = int(rect.right - rect.left)
        height = int(rect.bottom - rect.top)
        if width < 80 or height < 80:
            return None
        return (int(rect.left), int(rect.top), width, height)
    except Exception:
        return None


def get_idle_seconds() -> float:
    """Return seconds elapsed since the last keyboard or mouse input."""
    if not _IS_WINDOWS:
        return 0.0
    try:
        lii = _LASTINPUTINFO()
        lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
        if not _user32.GetLastInputInfo(ctypes.byref(lii)):
            return 0.0
        now_ticks = _kernel32.GetTickCount()
        elapsed_ms = (now_ticks - lii.dwTime) & 0xFFFFFFFF
        return elapsed_ms / 1000.0
    except Exception:
        return 0.0


_LOCK_PROCESSES = frozenset({"lockapp.exe", "logonui.exe"})


def is_workstation_locked(info: Optional[WindowInfo] = None) -> bool:
    """Return True if the Windows workstation appears locked (LockApp/LogonUI or non-Default desktop)."""
    if info is not None and (info.process_name or "").strip().lower() in _LOCK_PROCESSES:
        return True
    if not _IS_WINDOWS:
        return False
    try:
        hdesk = _user32.OpenInputDesktop(0, False, _DESKTOP_SWITCHDESKTOP)
        if not hdesk:
            return True
        try:
            needed = wintypes.DWORD(0)
            buf = ctypes.create_unicode_buffer(128)
            ok = _user32.GetUserObjectInformationW(
                hdesk,
                _UOI_NAME,
                buf,
                ctypes.sizeof(buf),
                ctypes.byref(needed),
            )
            if ok and buf.value:
                return buf.value.strip().lower() != "default"
            return False
        finally:
            _user32.CloseDesktop(hdesk)
    except Exception:
        return False


def get_clipboard_sequence_number() -> int:
    """Return the current Win32 clipboard sequence number."""
    if not _IS_WINDOWS:
        return 0
    try:
        return int(_user32.GetClipboardSequenceNumber())
    except Exception:
        return 0


def get_clipboard_text() -> Optional[str]:
    """Read CF_UNICODETEXT from the Windows clipboard, or return None."""
    if not _IS_WINDOWS:
        return None
    opened = False
    try:
        for _ in range(3):
            if _user32.OpenClipboard(None):
                opened = True
                break
            time.sleep(0.01)
        if not opened:
            return None
        if not _user32.IsClipboardFormatAvailable(_CF_UNICODETEXT):
            return None
        handle = _user32.GetClipboardData(_CF_UNICODETEXT)
        if not handle:
            return None
        ptr = _kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.wstring_at(ptr)
        finally:
            _kernel32.GlobalUnlock(handle)
    except Exception:
        return None
    finally:
        if opened:
            try:
                _user32.CloseClipboard()
            except Exception:
                pass


def get_auto_start_enabled(app_name: str = "WorkTrace") -> bool:
    """Return True if ``app_name`` has an active Run entry in HKCU."""
    from worktrace.services.autostart import (
        get_auto_start_enabled as _get_auto_start_enabled,
    )

    return _get_auto_start_enabled(app_name=app_name)


def set_auto_start_enabled(
    enabled: bool,
    command: str = "",
    app_name: str = "WorkTrace",
) -> bool:
    """Enable or disable HKCU Run auto-start entry for ``app_name``."""
    from worktrace.services.autostart import (
        set_auto_start_enabled as _set_auto_start_enabled,
    )

    return _set_auto_start_enabled(
        enabled=enabled,
        command=command,
        app_name=app_name,
    )


# ----------------------------------------------------------------------
# Bounded Windows UI Automation helpers
# ----------------------------------------------------------------------
_uia_thread_local = threading.local()
_uia_call_lock = threading.Lock()
_MAX_UIA_TIMEOUT_SEC = 0.15


def _get_uia() -> Optional[Any]:
    """Lazily import uiautomation and initialize COM for the current thread."""
    if not _IS_WINDOWS:
        return None
    try:
        import uiautomation as auto

        if getattr(_uia_thread_local, "initializer", None) is None:
            _uia_thread_local.initializer = auto.UIAutomationInitializerInThread()
        return auto
    except Exception:
        return None


_NON_EDITABLE_CONTROL_TYPES = frozenset(
    {
        "ButtonControl",
        "ListControl",
        "ListItemControl",
        "TreeControl",
        "TreeItemControl",
        "MenuItemControl",
        "MenuBarControl",
        "TabControl",
        "TabItemControl",
        "HyperlinkControl",
        "ImageControl",
        "WindowControl",
        "TitleBarControl",
        "ScrollBarControl",
        "HeaderControl",
        "HeaderItemControl",
        "ToolBarControl",
        "StatusBarControl",
        "ThumbControl",
        "SeparatorControl",
    }
)


def _is_internal_non_input_url(text: str) -> bool:
    s = (text or "").strip()
    if not s or "\n" in s or "\r" in s:
        return False
    low = s.lower()
    if low.startswith(("file:///", "chrome://", "edge://", "devtools://", "about:")):
        return True
    if (
        "/app/webcontent/" in low
        or "\\app\\webcontent\\" in low
        or "merge-message-viewer" in low
    ):
        return True
    return False


def _get_control_value(ctrl: Any, auto: Any) -> str:
    try:
        pattern = ctrl.GetPattern(auto.PatternId.ValuePattern)
        if pattern is not None:
            if bool(getattr(pattern, "IsReadOnly", False)):
                return ""
            val = getattr(pattern, "Value", None)
            if isinstance(val, str):
                return val.strip()
    except Exception:
        pass
    return ""


def _get_control_text_pattern(ctrl: Any, auto: Any, max_chars: int = 1000) -> str:
    try:
        pattern = ctrl.GetPattern(auto.PatternId.TextPattern)
        if pattern is not None:
            doc_range = getattr(pattern, "DocumentRange", None)
            if doc_range is not None:
                val = doc_range.GetText(max_chars)
                if isinstance(val, str):
                    return val.strip()
    except Exception:
        pass
    return ""


_MAX_BROWSER_URL_TIMEOUT_SEC = 0.25
_BROWSER_URL_SKIP_TYPES: frozenset[str] = frozenset(
    {
        "DocumentControl",
        "TabControl",
        "TabItemControl",
        "MenuBarControl",
        "StatusBarControl",
        "ScrollBarControl",
    }
)
_BROWSER_URL_SKIP_CLASSES: frozenset[str] = frozenset(
    {
        "Intermediate D3D Window",
        "Chrome_RenderWidgetHostHWND",
        "TabStrip",
        "BookmarkBarView",
    }
)
_LOCAL_FILE_EXTENSIONS: frozenset[str] = frozenset(
    {
        "jpg",
        "jpeg",
        "png",
        "gif",
        "webp",
        "bmp",
        "svg",
        "ico",
        "mp4",
        "mov",
        "mkv",
        "avi",
        "mp3",
        "wav",
        "pdf",
        "doc",
        "docx",
        "xls",
        "xlsx",
        "ppt",
        "pptx",
        "zip",
        "rar",
        "7z",
        "tar",
        "gz",
        "exe",
        "msi",
        "txt",
        "csv",
        "json",
        "yaml",
        "yml",
        "xml",
        "log",
        "md",
        "py",
        "js",
        "ts",
        "rs",
        "go",
        "java",
        "cpp",
        "h",
        "html",
        "css",
    }
)


def _is_ipv4_host(host: str) -> bool:
    parts = host.split(".")
    if len(parts) != 4:
        return False
    for p in parts:
        if not p.isdigit():
            return False
        val = int(p)
        if not (0 <= val <= 255):
            return False
    return True


def _looks_like_url(text: str) -> bool:
    s = (text or "").strip()
    if not s or any(ch.isspace() for ch in s) or "\\" in s:
        return False
    low = s.lower()
    if "://" in low:
        return True
    if low == "localhost" or low.startswith(("localhost:", "localhost/")):
        return True
    if "." not in s:
        return False

    has_slash = "/" in s
    host_part = s.split("/", 1)[0]
    has_port = ":" in host_part
    if has_port:
        host, port = host_part.rsplit(":", 1)
        if not port.isdigit():
            return False
    else:
        host = host_part
    host_low = host.strip().lower()
    if not host_low or "." not in host_low:
        return False
    if _is_ipv4_host(host_low):
        return True
    labels = host_low.split(".")
    tld = labels[-1]
    if not has_slash and not has_port and tld in _LOCAL_FILE_EXTENSIONS:
        return False
    if not (2 <= len(tld) <= 24 and tld.isascii() and tld.isalpha()):
        return False
    return all(bool(lbl) and all(c.isalnum() or c == "-" for c in lbl) for lbl in labels)


def extract_browser_url(
    hwnd: int,
    process_name: str = "",
    timeout_sec: float = _MAX_BROWSER_URL_TIMEOUT_SEC,
) -> str:
    """Extract the active address bar URL from supported browsers using bounded UIA."""
    if not hwnd or process_name.strip().lower() not in _BROWSER_PROCESSES:
        return ""
    bounded_timeout = max(0.02, min(float(timeout_sec), _MAX_BROWSER_URL_TIMEOUT_SEC))
    if not _uia_call_lock.acquire(timeout=bounded_timeout):
        return ""
    try:
        auto = _get_uia()
        if auto is None:
            return ""

        deadline = time.monotonic() + bounded_timeout
        root = auto.ControlFromHandle(hwnd)
        if root is None:
            return ""

        queue: collections.deque[tuple[Any, int]] = collections.deque([(root, 0)])
        visited = 0
        max_nodes = 300
        max_depth = 12

        while queue and visited < max_nodes and time.monotonic() < deadline:
            ctrl, depth = queue.popleft()
            visited += 1
            try:
                if getattr(ctrl, "IsPassword", False):
                    continue
                ctype = getattr(ctrl, "ControlTypeName", "") or ""
                cls = (getattr(ctrl, "ClassName", "") or "").strip()
                if ctype in _BROWSER_URL_SKIP_TYPES or cls in _BROWSER_URL_SKIP_CLASSES:
                    continue
                if ctype == "EditControl":
                    auto_id = (getattr(ctrl, "AutomationId", "") or "").lower()
                    name = (getattr(ctrl, "Name", "") or "").lower()
                    is_addr_hint = (
                        cls.lower() == "omniboxviewviews"
                        or auto_id in {"addresseditbox", "urlbar-input"}
                        or "address" in name
                        or "url" in name
                        or "地址" in name
                    )
                    val = _get_control_value(ctrl, auto)
                    if val:
                        val_low = val.lower()
                        if is_addr_hint and _looks_like_url(val):
                            return val
                        if not is_addr_hint and (
                            "://" in val_low or val_low.startswith("localhost")
                        ):
                            return val
                if depth < max_depth and time.monotonic() < deadline:
                    for child in ctrl.GetChildren():
                        queue.append((child, depth + 1))
            except Exception:
                continue
    except Exception:
        return ""
    finally:
        _uia_call_lock.release()
    return ""


def get_focused_control_text(timeout_sec: float = 0.12) -> tuple[str, bool]:
    """Safely inspect the focused UIA control and return ``(committed_text, is_password)``."""
    bounded_timeout = max(0.02, min(float(timeout_sec), _MAX_UIA_TIMEOUT_SEC))
    if not _uia_call_lock.acquire(timeout=bounded_timeout):
        return ("", False)
    try:
        auto = _get_uia()
        if auto is None:
            return ("", False)
        ctrl = auto.GetFocusedControl()
        if ctrl is None:
            return ("", False)
        if bool(getattr(ctrl, "IsPassword", False)):
            return ("", True)
        ctrl_type = getattr(ctrl, "ControlTypeName", "") or ""
        if ctrl_type in _NON_EDITABLE_CONTROL_TYPES:
            return ("", False)
        val = _get_control_value(ctrl, auto)
        if val:
            if _is_internal_non_input_url(val):
                return ("", False)
            return (val, False)
        doc_txt = _get_control_text_pattern(ctrl, auto, max_chars=1000)
        if doc_txt:
            if _is_internal_non_input_url(doc_txt):
                return ("", False)
            return (doc_txt, False)
        return ("", False)
    except Exception:
        return ("", False)
    finally:
        _uia_call_lock.release()


def is_focused_control_password(timeout_sec: float = 0.12) -> bool:
    """Return True if the currently focused UIA control is a password field."""
    bounded_timeout = max(0.02, min(float(timeout_sec), _MAX_UIA_TIMEOUT_SEC))
    if not _uia_call_lock.acquire(timeout=bounded_timeout):
        return False
    try:
        auto = _get_uia()
        if auto is None:
            return False
        ctrl = auto.GetFocusedControl()
        if ctrl is None:
            return False
        return bool(getattr(ctrl, "IsPassword", False))
    except Exception:
        return False
    finally:
        _uia_call_lock.release()


UIA_SHELL_NOISE_TOKENS: frozenset[str] = frozenset(
    {
        "ContentsView",
        "WatermarkWidget",
        "NonClientFrameView",
        "ClientView",
        "BrowserRootView",
        "BrowserView",
        "RootView",
        "Chrome_WidgetWin_1",
        "Chrome_RenderWidgetHostHWND",
        "Intermediate D3D Window",
        "DesktopWindowXamlSource",
        "飞书",
        "Feishu",
        "Lark",
    }
)
_UIA_SHELL_NOISE_LOWER: frozenset[str] = frozenset(t.lower() for t in UIA_SHELL_NOISE_TOKENS)


def is_uia_noise_text(text: str) -> bool:
    """Return True if ``text`` is empty or a known Chromium/Electron/Qt shell widget token."""
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    return cleaned.lower() in _UIA_SHELL_NOISE_LOWER


def extract_uia_semantic_text(
    hwnd: int,
    max_depth: int = 4,
    max_nodes: int = 80,
    timeout_sec: float = 0.15,
) -> str:
    """Extract deduplicated visible text via BFS strictly bounded by depth, nodes, and time."""
    if not hwnd:
        return ""
    bounded_timeout = max(0.02, min(float(timeout_sec), _MAX_UIA_TIMEOUT_SEC))
    if not _uia_call_lock.acquire(timeout=bounded_timeout):
        return ""
    try:
        auto = _get_uia()
        if auto is None:
            return ""

        deadline = time.monotonic() + bounded_timeout
        root = auto.ControlFromHandle(hwnd)
        if root is None:
            return ""

        queue: collections.deque[tuple[Any, int]] = collections.deque([(root, 0)])
        visited = 0
        lines: list[str] = []
        seen: set[str] = set()

        while queue and visited < max_nodes and time.monotonic() < deadline:
            ctrl, depth = queue.popleft()
            visited += 1
            try:
                if getattr(ctrl, "IsPassword", False):
                    continue

                candidates: list[str] = []
                name = (getattr(ctrl, "Name", None) or "").strip()
                if name:
                    candidates.append(name)

                val = _get_control_value(ctrl, auto)
                if val:
                    candidates.append(val)

                for raw in candidates:
                    for line in raw.splitlines():
                        cleaned = line.strip()
                        if cleaned and not is_uia_noise_text(cleaned) and cleaned not in seen:
                            seen.add(cleaned)
                            lines.append(cleaned)

                if depth < max_depth and time.monotonic() < deadline:
                    for child in ctrl.GetChildren():
                        queue.append((child, depth + 1))
            except Exception:
                continue

        return "\n".join(lines)
    except Exception:
        return ""
    finally:
        _uia_call_lock.release()
