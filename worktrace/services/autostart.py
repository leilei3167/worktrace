"""Single source of truth for Windows HKCU auto-start inspection, repair, and toggling."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, Callable, Optional, Protocol

logger = logging.getLogger("worktrace.autostart")

DEFAULT_APP_NAME = "WorkTrace"
RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
STARTUP_APPROVED_RUN_PATH = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
)


class RegistryAdapter(Protocol):
    """Minimal registry seam for HKCU Run and StartupApproved\\Run entries."""

    def read_run_value(self, app_name: str) -> Optional[str]:
        ...

    def write_run_value(self, app_name: str, command: str) -> None:
        ...

    def delete_run_value(self, app_name: str) -> None:
        ...

    def read_startup_approved(self, app_name: str) -> Optional[bytes]:
        ...


class WinRegAdapter:
    """Default Windows Registry adapter backed by stdlib ``winreg`` (HKCU only)."""

    def read_run_value(self, app_name: str) -> Optional[str]:
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ
            ) as key:
                value, _ = winreg.QueryValueEx(key, app_name)
                return str(value) if value is not None else None
        except FileNotFoundError:
            return None

    def write_run_value(self, app_name: str, command: str) -> None:
        import winreg

        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            winreg.SetValueEx(key, app_name, 0, winreg.REG_SZ, command)

    def delete_run_value(self, app_name: str) -> None:
        import winreg

        try:
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE
            ) as key:
                try:
                    winreg.DeleteValue(key, app_name)
                except FileNotFoundError:
                    pass
        except FileNotFoundError:
            pass

    def read_startup_approved(self, app_name: str) -> Optional[bytes]:
        import winreg

        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, STARTUP_APPROVED_RUN_PATH, 0, winreg.KEY_READ
            ) as key:
                value, _ = winreg.QueryValueEx(key, app_name)
                if isinstance(value, (bytes, bytearray)):
                    return bytes(value)
                return None
        except FileNotFoundError:
            return None


def _default_registry() -> RegistryAdapter:
    return WinRegAdapter()


def _default_path_exists(path_str: str) -> bool:
    try:
        return Path(path_str).exists()
    except OSError:
        return False


def build_autostart_command(
    executable: Optional[str] = None,
    is_frozen: Optional[bool] = None,
) -> str:
    """Build the expected HKCU Run command string for WorkTrace."""
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
    exe_str = executable if executable is not None else sys.executable
    if frozen:
        return f'"{exe_str}" --tray'
    python_exe = Path(exe_str)
    pythonw = python_exe.with_name("pythonw.exe")
    resolved_exe = str(pythonw if pythonw.exists() else python_exe)
    return f'"{resolved_exe}" -m worktrace.main --tray'


def parse_command_executable(command: str) -> str:
    """Extract the executable path from a Windows Run command string."""
    s = (command or "").strip()
    if not s:
        return ""
    if s.startswith('"'):
        end = s.find('"', 1)
        if end > 1:
            return s[1:end].strip()
        return s[1:].strip()
    # Unquoted: check for ".exe" boundary to tolerate spaces in directory names.
    lower = s.lower()
    exe_idx = lower.find(".exe")
    if exe_idx != -1:
        end = exe_idx + 4
        if end == len(s) or s[end].isspace():
            return s[:end].strip()
    parts = s.split(None, 1)
    return parts[0].strip() if parts else ""


def _parse_command_args(command: str) -> str:
    s = (command or "").strip()
    if not s:
        return ""
    if s.startswith('"'):
        end = s.find('"', 1)
        if end > 1:
            return s[end + 1 :].strip()
        return ""
    exe = parse_command_executable(s)
    if exe and s.startswith(exe):
        return s[len(exe) :].strip()
    parts = s.split(None, 1)
    return parts[1].strip() if len(parts) > 1 else ""


def _normalize_exe_path(path_str: str) -> str:
    if not path_str:
        return ""
    return os.path.normcase(os.path.normpath(path_str.strip()))


def _is_frozen_worktrace_command(command: str) -> bool:
    exe = parse_command_executable(command)
    if not exe:
        return False
    name = os.path.basename(exe).lower()
    return name == "worktrace.exe"


def is_startup_approved_disabled(data: Optional[bytes | bytearray]) -> bool:
    """Return True when StartupApproved\\Run indicates disabled (odd leading byte, e.g. 0x03)."""
    if not data:
        return False
    return (int(data[0]) & 1) == 1


def _status_message(status: str, target_exists: bool, is_frozen: bool) -> str:
    if status == "enabled":
        return "开机自动启动已启用且路径有效。"
    if status == "disabled":
        return "未启用开机自动启动。"
    if status == "disabled_by_windows":
        return "启动项已被 Windows 任务管理器/系统设置禁用，请在「任务管理器 → 启动应用」中重新启用。"
    if status == "missing_target":
        if is_frozen:
            return "启动项指向的目标文件不存在，点击「一键修复」可更新为当前程序路径。"
        return "启动项指向的目标文件不存在。"
    if status == "path_mismatch":
        if is_frozen:
            return "启动项路径与当前程序不一致，点击「一键修复」可更新为当前程序路径。"
        return "启动项路径与当前运行环境不一致（开发模式不会自动覆盖打包版 WorkTrace.exe）。"
    if status == "unsupported":
        return "当前操作系统不支持 Windows 开机自启。"
    return ""


def get_autostart_status(
    app_name: str = DEFAULT_APP_NAME,
    *,
    registry: Optional[RegistryAdapter] = None,
    platform: Optional[str] = None,
    executable: Optional[str] = None,
    is_frozen: Optional[bool] = None,
    path_exists: Optional[Callable[[str], bool]] = None,
) -> dict[str, Any]:
    """Inspect Windows HKCU Run and StartupApproved status for ``app_name``."""
    plat = sys.platform if platform is None else platform
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
    expected_command = build_autostart_command(executable=executable, is_frozen=frozen)

    if plat != "win32":
        return {
            "status": "unsupported",
            "enabled": False,
            "registered_command": "",
            "expected_command": expected_command,
            "target_exists": False,
            "disabled_by_windows": False,
            "is_frozen": frozen,
            "can_auto_repair": False,
            "message": _status_message("unsupported", False, frozen),
        }

    adapter = registry if registry is not None else _default_registry()
    exists_fn = path_exists if path_exists is not None else _default_path_exists

    try:
        raw_cmd = adapter.read_run_value(app_name)
    except OSError as exc:
        logger.warning("Failed to read HKCU Run entry for %s: %s", app_name, exc)
        raw_cmd = None
    registered_command = (raw_cmd or "").strip()

    try:
        approved_data = adapter.read_startup_approved(app_name)
    except OSError as exc:
        logger.debug("Failed to read StartupApproved for %s: %s", app_name, exc)
        approved_data = None
    disabled_by_windows = is_startup_approved_disabled(approved_data)

    if not registered_command:
        return {
            "status": "disabled",
            "enabled": False,
            "registered_command": "",
            "expected_command": expected_command,
            "target_exists": False,
            "disabled_by_windows": disabled_by_windows,
            "is_frozen": frozen,
            "can_auto_repair": False,
            "message": _status_message("disabled", False, frozen),
        }

    reg_exe = parse_command_executable(registered_command)
    target_exists = bool(reg_exe and exists_fn(reg_exe))

    expected_exe = parse_command_executable(expected_command)
    norm_reg_exe = _normalize_exe_path(reg_exe)
    norm_exp_exe = _normalize_exe_path(expected_exe)
    reg_args = _parse_command_args(registered_command)
    exp_args = _parse_command_args(expected_command)
    command_matches = (norm_reg_exe == norm_exp_exe) and (reg_args == exp_args)

    if disabled_by_windows:
        status = "disabled_by_windows"
        can_auto_repair = False
    elif not target_exists:
        status = "missing_target"
        can_auto_repair = frozen or not _is_frozen_worktrace_command(registered_command)
    elif not command_matches:
        status = "path_mismatch"
        can_auto_repair = frozen or not _is_frozen_worktrace_command(registered_command)
    else:
        status = "enabled"
        can_auto_repair = False

    return {
        "status": status,
        "enabled": status == "enabled",
        "registered_command": registered_command,
        "expected_command": expected_command,
        "target_exists": target_exists,
        "disabled_by_windows": disabled_by_windows,
        "is_frozen": frozen,
        "can_auto_repair": can_auto_repair,
        "message": _status_message(status, target_exists, frozen),
    }


def get_auto_start_enabled(
    app_name: str = DEFAULT_APP_NAME,
    *,
    registry: Optional[RegistryAdapter] = None,
    platform: Optional[str] = None,
) -> bool:
    """Return True if ``app_name`` has a non-empty HKCU Run entry not disabled by Windows."""
    plat = sys.platform if platform is None else platform
    if plat != "win32":
        return False
    adapter = registry if registry is not None else _default_registry()
    try:
        raw_cmd = adapter.read_run_value(app_name)
        if not raw_cmd or not str(raw_cmd).strip():
            return False
        approved = adapter.read_startup_approved(app_name)
        if is_startup_approved_disabled(approved):
            return False
        return True
    except OSError:
        return False


def set_auto_start_enabled(
    enabled: bool,
    command: str = "",
    app_name: str = DEFAULT_APP_NAME,
    *,
    registry: Optional[RegistryAdapter] = None,
    platform: Optional[str] = None,
    executable: Optional[str] = None,
    is_frozen: Optional[bool] = None,
) -> bool:
    """Enable or disable HKCU Run auto-start entry for ``app_name``."""
    plat = sys.platform if platform is None else platform
    if plat != "win32":
        return False
    adapter = registry if registry is not None else _default_registry()
    try:
        if enabled:
            cmd = (command or "").strip() or build_autostart_command(
                executable=executable, is_frozen=is_frozen
            )
            adapter.write_run_value(app_name, cmd)
        else:
            adapter.delete_run_value(app_name)
        return True
    except OSError as exc:
        logger.warning("Failed to update Windows auto-start for %s: %s", app_name, exc)
        return False


def apply_windows_autostart(
    enabled: bool,
    app_name: str = DEFAULT_APP_NAME,
    *,
    registry: Optional[RegistryAdapter] = None,
    platform: Optional[str] = None,
    executable: Optional[str] = None,
    is_frozen: Optional[bool] = None,
) -> dict[str, Any]:
    """Apply auto-start toggle and return structured Web API result."""
    plat = sys.platform if platform is None else platform
    if plat != "win32":
        return {"supported": False, "enabled": enabled}
    ok = set_auto_start_enabled(
        enabled=enabled,
        app_name=app_name,
        registry=registry,
        platform=plat,
        executable=executable,
        is_frozen=is_frozen,
    )
    if ok:
        return {"supported": True, "enabled": enabled, "ok": True}
    return {
        "supported": True,
        "enabled": enabled,
        "ok": False,
        "error": "Failed to update Windows registry Run entry",
    }


def reconcile_autostart_on_startup(
    config_auto_start: bool,
    app_name: str = DEFAULT_APP_NAME,
    *,
    registry: Optional[RegistryAdapter] = None,
    platform: Optional[str] = None,
    executable: Optional[str] = None,
    is_frozen: Optional[bool] = None,
    path_exists: Optional[Callable[[str], bool]] = None,
) -> dict[str, Any]:
    """Silently repair stale auto-start paths when running as frozen ``WorkTrace.exe``.

    Never mutates the registry when running non-frozen (dev ``.venv``).
    """
    plat = sys.platform if platform is None else platform
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
    adapter = registry if registry is not None else _default_registry()

    status = get_autostart_status(
        app_name=app_name,
        registry=adapter,
        platform=plat,
        executable=executable,
        is_frozen=frozen,
        path_exists=path_exists,
    )
    if plat != "win32":
        return {"action": "noop", "repaired": False, "status": status}
    if not frozen:
        return {"action": "skipped_not_frozen", "repaired": False, "status": status}

    intended = bool(config_auto_start or status["registered_command"])
    if intended and status["status"] in {"path_mismatch", "missing_target"}:
        try:
            adapter.write_run_value(app_name, status["expected_command"])
            updated = get_autostart_status(
                app_name=app_name,
                registry=adapter,
                platform=plat,
                executable=executable,
                is_frozen=frozen,
                path_exists=path_exists,
            )
            logger.info(
                "Auto-repaired Windows Run entry from %r to %r",
                status["registered_command"],
                status["expected_command"],
            )
            return {"action": "repaired", "repaired": True, "status": updated}
        except OSError as exc:
            logger.warning("Failed to auto-repair Windows Run entry: %s", exc)
            return {
                "action": "repair_failed",
                "repaired": False,
                "error": f"{type(exc).__name__}: {exc}",
                "status": status,
            }

    return {"action": "noop", "repaired": False, "status": status}


def repair_autostart(
    app_name: str = DEFAULT_APP_NAME,
    *,
    registry: Optional[RegistryAdapter] = None,
    platform: Optional[str] = None,
    executable: Optional[str] = None,
    is_frozen: Optional[bool] = None,
    path_exists: Optional[Callable[[str], bool]] = None,
) -> dict[str, Any]:
    """Explicitly repair the HKCU Run entry to point to the current executable.

    Refuses to overwrite an existing frozen ``WorkTrace.exe`` entry from dev mode,
    and refuses to claim repair when disabled by Windows Task Manager.
    """
    plat = sys.platform if platform is None else platform
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else bool(is_frozen)
    adapter = registry if registry is not None else _default_registry()

    status = get_autostart_status(
        app_name=app_name,
        registry=adapter,
        platform=plat,
        executable=executable,
        is_frozen=frozen,
        path_exists=path_exists,
    )
    if plat != "win32":
        return {"ok": False, "repaired": False, "error": "unsupported", "status": status}
    if status["status"] == "disabled_by_windows":
        return {
            "ok": False,
            "repaired": False,
            "error": "disabled_by_windows",
            "status": status,
        }
    if not frozen and _is_frozen_worktrace_command(status["registered_command"]):
        return {
            "ok": False,
            "repaired": False,
            "error": "refused_overwrite_frozen",
            "status": status,
        }
    try:
        adapter.write_run_value(app_name, status["expected_command"])
    except OSError as exc:
        logger.warning("Failed to repair Windows auto-start: %s", exc)
        return {
            "ok": False,
            "repaired": False,
            "error": f"{type(exc).__name__}: {exc}",
            "status": status,
        }
    updated = get_autostart_status(
        app_name=app_name,
        registry=adapter,
        platform=plat,
        executable=executable,
        is_frozen=frozen,
        path_exists=path_exists,
    )
    return {"ok": True, "repaired": True, "status": updated}
