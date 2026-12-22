"""Domain tests for Windows auto-start service, tray truthiness, and Web API."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import pytest
from fastapi.testclient import TestClient


class FakeRegistry:
    """In-memory fake HKCU registry adapter for isolated tests."""

    def __init__(
        self,
        run_values: Optional[dict[str, str]] = None,
        approved_values: Optional[dict[str, bytes]] = None,
    ) -> None:
        self.run_values: dict[str, str] = dict(run_values or {})
        self.approved_values: dict[str, bytes] = dict(approved_values or {})
        self.writes: list[tuple[str, str]] = []
        self.deletes: list[str] = []

    def read_run_value(self, app_name: str) -> Optional[str]:
        return self.run_values.get(app_name)

    def write_run_value(self, app_name: str, command: str) -> None:
        self.run_values[app_name] = command
        self.writes.append((app_name, command))

    def delete_run_value(self, app_name: str) -> None:
        self.run_values.pop(app_name, None)
        self.deletes.append(app_name)

    def read_startup_approved(self, app_name: str) -> Optional[bytes]:
        return self.approved_values.get(app_name)


@pytest.mark.unit
def test_get_autostart_status_all_states() -> None:
    from worktrace.services.autostart import get_autostart_status

    current_exe = r"C:\Apps\WorkTrace\WorkTrace.exe"
    expected_cmd = f'"{current_exe}" --tray'
    old_exe = r"C:\Old\WorkTrace\WorkTrace.exe"

    # 1. Non-Windows -> unsupported
    st_linux = get_autostart_status(
        registry=FakeRegistry(),
        platform="linux",
        executable=current_exe,
        is_frozen=True,
        path_exists=lambda p: True,
    )
    assert st_linux["status"] == "unsupported"
    assert st_linux["enabled"] is False
    assert st_linux["can_auto_repair"] is False

    # 2. Missing Run entry -> disabled
    st_disabled = get_autostart_status(
        registry=FakeRegistry(),
        platform="win32",
        executable=current_exe,
        is_frozen=True,
        path_exists=lambda p: True,
    )
    assert st_disabled["status"] == "disabled"
    assert st_disabled["enabled"] is False
    assert st_disabled["expected_command"] == expected_cmd
    assert st_disabled["can_auto_repair"] is False

    # 3. Matching Run entry & existing target & approved=0x02 -> enabled
    st_enabled = get_autostart_status(
        registry=FakeRegistry(
            run_values={"WorkTrace": expected_cmd},
            approved_values={"WorkTrace": b"\x02\x00\x00\x00" + b"\x00" * 8},
        ),
        platform="win32",
        executable=current_exe,
        is_frozen=True,
        path_exists=lambda p: p.lower() == current_exe.lower(),
    )
    assert st_enabled["status"] == "enabled"
    assert st_enabled["enabled"] is True
    assert st_enabled["target_exists"] is True
    assert st_enabled["disabled_by_windows"] is False
    assert st_enabled["can_auto_repair"] is False

    # 4. Different path whose exe exists -> path_mismatch
    st_mismatch = get_autostart_status(
        registry=FakeRegistry(
            run_values={"WorkTrace": f'"{old_exe}" --tray'},
        ),
        platform="win32",
        executable=current_exe,
        is_frozen=True,
        path_exists=lambda p: p.lower() in {current_exe.lower(), old_exe.lower()},
    )
    assert st_mismatch["status"] == "path_mismatch"
    assert st_mismatch["enabled"] is False
    assert st_mismatch["target_exists"] is True
    assert st_mismatch["can_auto_repair"] is True

    # 5. Registered exe does not exist -> missing_target
    st_missing = get_autostart_status(
        registry=FakeRegistry(
            run_values={"WorkTrace": f'"{old_exe}" --tray'},
        ),
        platform="win32",
        executable=current_exe,
        is_frozen=True,
        path_exists=lambda p: p.lower() == current_exe.lower(),
    )
    assert st_missing["status"] == "missing_target"
    assert st_missing["enabled"] is False
    assert st_missing["target_exists"] is False
    assert st_missing["can_auto_repair"] is True

    # 6. StartupApproved leading byte odd (0x03) -> disabled_by_windows
    st_win_disabled = get_autostart_status(
        registry=FakeRegistry(
            run_values={"WorkTrace": expected_cmd},
            approved_values={"WorkTrace": b"\x03\x00\x00\x00" + b"\x00" * 8},
        ),
        platform="win32",
        executable=current_exe,
        is_frozen=True,
        path_exists=lambda p: p.lower() == current_exe.lower(),
    )
    assert st_win_disabled["status"] == "disabled_by_windows"
    assert st_win_disabled["enabled"] is False
    assert st_win_disabled["disabled_by_windows"] is True
    assert st_win_disabled["can_auto_repair"] is False


@pytest.mark.unit
def test_parse_command_executable_and_startup_approved() -> None:
    from worktrace.services.autostart import (
        is_startup_approved_disabled,
        parse_command_executable,
    )

    assert (
        parse_command_executable(r'"C:\Program Files\WorkTrace\WorkTrace.exe" --tray')
        == r"C:\Program Files\WorkTrace\WorkTrace.exe"
    )
    assert (
        parse_command_executable(r"C:\Program Files\WorkTrace\WorkTrace.exe --tray")
        == r"C:\Program Files\WorkTrace\WorkTrace.exe"
    )
    assert parse_command_executable(r"C:\WorkTrace\WorkTrace.exe") == r"C:\WorkTrace\WorkTrace.exe"
    assert parse_command_executable("") == ""

    assert is_startup_approved_disabled(None) is False
    assert is_startup_approved_disabled(b"") is False
    assert is_startup_approved_disabled(b"\x02\x00\x00\x00") is False
    assert is_startup_approved_disabled(b"\x06\x00\x00\x00") is False
    assert is_startup_approved_disabled(b"\x03\x00\x00\x00") is True
    assert is_startup_approved_disabled(b"\x01\x00\x00\x00") is True
    assert is_startup_approved_disabled(b"\x07\x00\x00\x00") is True


@pytest.mark.unit
def test_reconcile_autostart_frozen_repairs_and_dev_never_overwrites() -> None:
    from worktrace.services.autostart import reconcile_autostart_on_startup

    current_exe = r"C:\New\WorkTrace\WorkTrace.exe"
    old_exe = r"C:\Old\WorkTrace\WorkTrace.exe"

    # Frozen + path_mismatch -> silently repaired
    reg_mismatch = FakeRegistry(run_values={"WorkTrace": f'"{old_exe}" --tray'})
    res = reconcile_autostart_on_startup(
        config_auto_start=True,
        registry=reg_mismatch,
        platform="win32",
        executable=current_exe,
        is_frozen=True,
        path_exists=lambda p: True,
    )
    assert res["repaired"] is True
    assert res["action"] == "repaired"
    assert reg_mismatch.run_values["WorkTrace"] == f'"{current_exe}" --tray'
    assert res["status"]["status"] == "enabled"

    # Frozen + missing_target + registry present (even if config False) -> repaired
    reg_missing = FakeRegistry(run_values={"WorkTrace": f'"{old_exe}" --tray'})
    res_missing = reconcile_autostart_on_startup(
        config_auto_start=False,
        registry=reg_missing,
        platform="win32",
        executable=current_exe,
        is_frozen=True,
        path_exists=lambda p: p.lower() == current_exe.lower(),
    )
    assert res_missing["repaired"] is True
    assert reg_missing.run_values["WorkTrace"] == f'"{current_exe}" --tray'

    # Frozen + disabled_by_windows -> NOT repaired
    reg_win_dis = FakeRegistry(
        run_values={"WorkTrace": f'"{old_exe}" --tray'},
        approved_values={"WorkTrace": b"\x03\x00\x00\x00"},
    )
    res_win_dis = reconcile_autostart_on_startup(
        config_auto_start=True,
        registry=reg_win_dis,
        platform="win32",
        executable=current_exe,
        is_frozen=True,
        path_exists=lambda p: True,
    )
    assert res_win_dis["repaired"] is False
    assert reg_win_dis.writes == []

    # Non-frozen (dev .venv) -> NEVER overwrite existing frozen WorkTrace.exe
    dev_python = r"C:\Repo\.venv\Scripts\python.exe"
    frozen_cmd = r'"C:\Apps\WorkTrace\WorkTrace.exe" --tray'
    reg_dev = FakeRegistry(run_values={"WorkTrace": frozen_cmd})
    res_dev = reconcile_autostart_on_startup(
        config_auto_start=True,
        registry=reg_dev,
        platform="win32",
        executable=dev_python,
        is_frozen=False,
        path_exists=lambda p: True,
    )
    assert res_dev["repaired"] is False
    assert res_dev["action"] == "skipped_not_frozen"
    assert reg_dev.run_values["WorkTrace"] == frozen_cmd
    assert reg_dev.writes == []


@pytest.mark.unit
def test_repair_autostart_guards() -> None:
    from worktrace.services.autostart import repair_autostart

    frozen_cmd = r'"C:\Apps\WorkTrace\WorkTrace.exe" --tray'
    dev_python = r"C:\Repo\.venv\Scripts\python.exe"

    # Dev mode refuses to overwrite existing frozen WorkTrace.exe entry
    reg_dev = FakeRegistry(run_values={"WorkTrace": frozen_cmd})
    res_dev = repair_autostart(
        registry=reg_dev,
        platform="win32",
        executable=dev_python,
        is_frozen=False,
        path_exists=lambda p: True,
    )
    assert res_dev["ok"] is False
    assert res_dev["repaired"] is False
    assert res_dev["error"] == "refused_overwrite_frozen"
    assert reg_dev.run_values["WorkTrace"] == frozen_cmd

    # Disabled by Windows refuses repair
    reg_dis = FakeRegistry(
        run_values={"WorkTrace": frozen_cmd},
        approved_values={"WorkTrace": b"\x03\x00\x00\x00"},
    )
    res_dis = repair_autostart(
        registry=reg_dis,
        platform="win32",
        executable=r"C:\New\WorkTrace\WorkTrace.exe",
        is_frozen=True,
        path_exists=lambda p: True,
    )
    assert res_dis["ok"] is False
    assert res_dis["error"] == "disabled_by_windows"


@pytest.mark.integration
def test_tray_auto_start_checked_reflects_real_registry_not_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from worktrace.tray import WorkTraceTrayApp

    tray = WorkTraceTrayApp(data_dir=tmp_path, port=0)
    try:
        cfg = tray.manager.config.model_copy(deep=True)
        cfg.server.auto_start = True
        tray.manager.update_config(cfg)

        # Simulate deleted registry entry: config says True, registry says False.
        monkeypatch.setattr("worktrace.tray.get_auto_start_enabled", lambda _name="WorkTrace": False)
        assert tray._is_auto_start_checked() is False

        monkeypatch.setattr("worktrace.tray.get_auto_start_enabled", lambda _name="WorkTrace": True)
        assert tray._is_auto_start_checked() is True
    finally:
        tray.manager.stop_all()
        tray.app.state.db.close()


@pytest.mark.integration
def test_web_api_autostart_status_and_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from worktrace.services import autostart as autostart_svc
    from worktrace.web.app import create_app

    current_exe = r"C:\Apps\WorkTrace\WorkTrace.exe"
    old_exe = r"C:\Old\WorkTrace\WorkTrace.exe"
    fake_reg = FakeRegistry(run_values={"WorkTrace": f'"{old_exe}" --tray'})

    def fake_get_status(*args, **kwargs):
        return autostart_svc.get_autostart_status(
            registry=fake_reg,
            platform="win32",
            executable=current_exe,
            is_frozen=True,
            path_exists=lambda p: True,
        )

    def fake_repair(*args, **kwargs):
        return autostart_svc.repair_autostart(
            registry=fake_reg,
            platform="win32",
            executable=current_exe,
            is_frozen=True,
            path_exists=lambda p: True,
        )

    monkeypatch.setattr("worktrace.web.app.get_autostart_status", fake_get_status)
    monkeypatch.setattr("worktrace.web.app.repair_autostart", fake_repair)

    app = create_app(data_dir=tmp_path, start_collectors=False)
    with TestClient(app) as client:
        # /api/status keeps auto_start: bool AND adds auto_start_status dict
        r_status = client.get("/api/status")
        assert r_status.status_code == 200
        data = r_status.json()
        assert isinstance(data["auto_start"], bool)
        assert data["auto_start_status"]["status"] == "path_mismatch"
        assert data["auto_start_status"]["can_auto_repair"] is True

        # GET /api/autostart/status
        r_auto = client.get("/api/autostart/status")
        assert r_auto.status_code == 200
        assert r_auto.json()["status"] == "path_mismatch"

        # POST /api/autostart/repair
        r_rep = client.post("/api/autostart/repair")
        assert r_rep.status_code == 200
        rep = r_rep.json()
        assert rep["ok"] is True
        assert rep["repaired"] is True
        assert rep["status"]["status"] == "enabled"
        assert fake_reg.run_values["WorkTrace"] == f'"{current_exe}" --tray'
