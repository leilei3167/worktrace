"""Tests for WorkTrace v0.2.0 GitHub Releases auto-updater."""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

import worktrace
from worktrace.config import AppConfig
from worktrace.services.updater import (
    ActiveWorkTracker,
    UpdateService,
    build_updater_script,
    is_newer_version,
    parse_semver,
    parse_sha256sums,
    safe_extract_zip,
)
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_version_is_020(tmp_path: Path) -> None:
    assert worktrace.__version__ == "0.2.5"
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    assert 'version = "0.2.5"' in pyproject.read_text(encoding="utf-8")
    app = create_app(data_dir=tmp_path, start_collectors=False)
    assert app.version == "0.2.5"


def test_semver_parsing_and_comparison() -> None:
    assert parse_semver("v0.2.0") == (0, 2, 0)
    assert parse_semver("V1.10.3") == (1, 10, 3)
    assert parse_semver("2.0.1-beta.1") == (2, 0, 1)
    assert parse_semver("0.2.0+build.5") == (0, 2, 0)
    assert parse_semver("invalid") is None
    assert parse_semver("") is None

    assert is_newer_version("v0.2.1", "0.2.0") is True
    assert is_newer_version("v1.0.0", "0.9.9") is True
    assert is_newer_version("v0.2.0", "0.2.0") is False
    assert is_newer_version("v0.1.9", "0.2.0") is False
    assert is_newer_version("not-a-ver", "0.2.0") is False


def test_parse_sha256sums() -> None:
    digest = "A" * 64
    text = (
        f"{digest}  WorkTrace-v0.2.1-windows-x64.zip\n"
        f"{'b' * 64} *dist/other-file.zip\n"
    )
    assert parse_sha256sums(text, "WorkTrace-v0.2.1-windows-x64.zip") == "a" * 64
    assert parse_sha256sums(text, "worktrace-v0.2.1-windows-x64.zip") == "a" * 64
    assert parse_sha256sums(text, "other-file.zip") == "b" * 64
    assert parse_sha256sums(text, "missing.zip") is None


def test_safe_extract_zip_flat_and_nested_and_zipslip(tmp_path: Path) -> None:
    flat_zip = tmp_path / "flat.zip"
    flat_zip.write_bytes(_make_zip_bytes({"WorkTrace.exe": b"MZ-flat"}))
    out_flat = safe_extract_zip(flat_zip, tmp_path / "out_flat")
    assert (out_flat / "WorkTrace.exe").read_bytes() == b"MZ-flat"

    nested_zip = tmp_path / "nested.zip"
    nested_zip.write_bytes(
        _make_zip_bytes({"WorkTrace/WorkTrace.exe": b"MZ-nested", "WorkTrace/data.txt": b"ok"})
    )
    out_nested = safe_extract_zip(nested_zip, tmp_path / "out_nested")
    assert out_nested.name == "WorkTrace"
    assert (out_nested / "WorkTrace.exe").read_bytes() == b"MZ-nested"

    slip_zip = tmp_path / "slip.zip"
    slip_zip.write_bytes(_make_zip_bytes({"../evil.txt": b"nope"}))
    with pytest.raises(ValueError, match="Zip-Slip"):
        safe_extract_zip(slip_zip, tmp_path / "out_slip")

    no_exe_zip = tmp_path / "no_exe.zip"
    no_exe_zip.write_bytes(_make_zip_bytes({"readme.txt": b"hello"}))
    with pytest.raises(ValueError, match="WorkTrace.exe"):
        safe_extract_zip(no_exe_zip, tmp_path / "out_no_exe")


def test_check_for_updates_redirect_fast_path_and_api_fallback(tmp_path: Path) -> None:
    cfg = AppConfig()
    tracker = ActiveWorkTracker()
    calls: list[str] = []

    # 1. Up-to-date redirect skips api.github.com completely.
    def _up_to_date_handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.host == "github.com":
            return httpx.Response(
                302,
                headers={"Location": "https://github.com/leilei3167/worktrace/releases/tag/v0.2.0"},
            )
        raise AssertionError(f"Should not call API when up-to-date: {request.url}")

    svc = UpdateService(cfg, "0.2.0", tmp_path, tracker)
    real_client = httpx.Client

    with patch(
        "worktrace.services.updater.httpx.Client",
        side_effect=lambda **kw: real_client(
            transport=httpx.MockTransport(_up_to_date_handler), **kw
        ),
    ):
        st = svc.check_for_updates(force=True)
    assert st["state"] == "up_to_date"
    assert st["latest_version"] == "v0.2.0"
    assert all("api.github.com" not in u for u in calls)

    # 2. Newer redirect calls API and notifies once per tag.
    api_calls: list[str] = []
    notified: list[str] = []

    def _newer_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.url.host == "github.com":
            return httpx.Response(
                302,
                headers={"Location": "https://github.com/leilei3167/worktrace/releases/tag/v0.2.5"},
            )
        api_calls.append(url)
        return httpx.Response(
            200,
            json={
                "tag_name": "v0.2.5",
                "body": "Bug fixes",
                "published_at": "2026-12-21T00:00:00Z",
                "html_url": "https://github.com/leilei3167/worktrace/releases/tag/v0.2.5",
                "assets": [
                    {
                        "name": "WorkTrace-v0.2.5-windows-x64.zip",
                        "browser_download_url": "https://github.com/leilei3167/worktrace/releases/download/v0.2.5/WorkTrace-v0.2.5-windows-x64.zip",
                    },
                    {
                        "name": "SHA256SUMS.txt",
                        "browser_download_url": "https://github.com/leilei3167/worktrace/releases/download/v0.2.5/SHA256SUMS.txt",
                    },
                ],
            },
        )

    svc2 = UpdateService(
        cfg,
        "0.2.0",
        tmp_path / "s2",
        tracker,
        on_update_found=lambda info: notified.append(info["latest_version"]),
    )
    with patch(
        "worktrace.services.updater.httpx.Client",
        side_effect=lambda **kw: real_client(
            transport=httpx.MockTransport(_newer_handler), **kw
        ),
    ):
        st2 = svc2.check_for_updates(force=True)
        svc2.check_for_updates(force=True)
    assert st2["state"] == "update_available"
    assert st2["latest_version"] == "v0.2.5"
    assert len(api_calls) == 2
    assert notified == ["v0.2.5"]

    # 3. API 403 rate-limit falls back to deterministic asset URLs.
    def _ratelimit_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "github.com":
            return httpx.Response(
                302,
                headers={"Location": "https://github.com/leilei3167/worktrace/releases/tag/v0.3.0"},
            )
        return httpx.Response(403, json={"message": "API rate limit exceeded"})

    svc3 = UpdateService(cfg, "0.2.0", tmp_path / "s3", tracker)
    with patch(
        "worktrace.services.updater.httpx.Client",
        side_effect=lambda **kw: real_client(
            transport=httpx.MockTransport(_ratelimit_handler), **kw
        ),
    ):
        st3 = svc3.check_for_updates(force=True)
    assert st3["state"] == "update_available"
    assert st3["asset_name"] == "WorkTrace-v0.3.0-windows-x64.zip"
    assert st3["checksum_url"].endswith("/v0.3.0/SHA256SUMS.txt")


def test_download_sha256_match_and_mismatch(tmp_path: Path) -> None:
    cfg = AppConfig()
    tracker = ActiveWorkTracker()
    zip_bytes = _make_zip_bytes({"WorkTrace/WorkTrace.exe": b"MZ-new-binary"})
    good_sha = hashlib.sha256(zip_bytes).hexdigest()
    bad_sha = "0" * 64
    real_client = httpx.Client

    def _make_handler(checksum: str):
        def _handler(request: httpx.Request) -> httpx.Response:
            url = str(request.url)
            if url.endswith(".zip"):
                return httpx.Response(
                    200,
                    content=zip_bytes,
                    headers={"content-length": str(len(zip_bytes))},
                )
            if url.endswith("SHA256SUMS.txt"):
                return httpx.Response(
                    200,
                    text=f"{checksum}  WorkTrace-v0.2.1-windows-x64.zip\n",
                )
            return httpx.Response(404)

        return _handler

    # Match succeeds and stages extracted dir.
    svc = UpdateService(cfg, "0.2.0", tmp_path / "ok", tracker)
    svc._state = "update_available"
    svc._target_version = "v0.2.1"
    svc._latest_version = "v0.2.1"
    svc._asset_name = "WorkTrace-v0.2.1-windows-x64.zip"
    svc._asset_url = "https://github.com/leilei3167/worktrace/releases/download/v0.2.1/WorkTrace-v0.2.1-windows-x64.zip"
    svc._checksum_url = "https://github.com/leilei3167/worktrace/releases/download/v0.2.1/SHA256SUMS.txt"

    with patch(
        "worktrace.services.updater.httpx.Client",
        side_effect=lambda **kw: real_client(
            transport=httpx.MockTransport(_make_handler(good_sha)), **kw
        ),
    ):
        svc._download_and_stage()
    assert svc.status()["state"] == "ready_to_install"
    assert Path(svc.status()["staged_app_dir"], "WorkTrace.exe").is_file()

    # Mismatch aborts and removes partial/zip files.
    svc_bad = UpdateService(cfg, "0.2.0", tmp_path / "bad", tracker)
    svc_bad._state = "update_available"
    svc_bad._target_version = "v0.2.1"
    svc_bad._latest_version = "v0.2.1"
    svc_bad._asset_name = "WorkTrace-v0.2.1-windows-x64.zip"
    svc_bad._asset_url = "https://github.com/leilei3167/worktrace/releases/download/v0.2.1/WorkTrace-v0.2.1-windows-x64.zip"
    svc_bad._checksum_url = "https://github.com/leilei3167/worktrace/releases/download/v0.2.1/SHA256SUMS.txt"

    with patch(
        "worktrace.services.updater.httpx.Client",
        side_effect=lambda **kw: real_client(
            transport=httpx.MockTransport(_make_handler(bad_sha)), **kw
        ),
    ):
        svc_bad._download_and_stage()
    assert svc_bad.status()["state"] == "error"
    assert "SHA256" in svc_bad.status()["last_error"]
    zip_files = list((tmp_path / "bad").rglob("*.zip"))
    assert zip_files == []


def test_non_frozen_apply_update_refused(tmp_path: Path) -> None:
    cfg = AppConfig()
    tracker = ActiveWorkTracker()
    svc = UpdateService(cfg, "0.2.0", tmp_path, tracker)
    res = svc.apply_update()
    assert res["ok"] is False
    assert "源码" in res["error"] or "git pull" in res["error"]


def test_active_work_tracker_and_graceful_shutdown_ordering(tmp_path: Path) -> None:
    order: list[str] = []
    tracker = ActiveWorkTracker()
    cfg = AppConfig()

    db = WorkTraceDB(tmp_path / "worktrace.db")
    db.set_state("k1", "v1")
    orig_close = db.close

    def _tracked_close() -> None:
        order.append("db_close")
        orig_close()

    manager = MagicMock()
    manager.begin_draining.side_effect = lambda: order.append("begin_draining")
    manager.stop_all.side_effect = lambda: order.append("stop_all")
    manager.aggregator.write_daily_memory.side_effect = lambda: order.append("write_daily_memory")

    shutdown_done = threading.Event()

    def _shutdown() -> None:
        order.append("shutdown_callback")
        shutdown_done.set()

    staged_dir = tmp_path / "updates" / "v0.2.1" / "extracted" / "WorkTrace"
    staged_dir.mkdir(parents=True)
    (staged_dir / "WorkTrace.exe").write_bytes(b"MZ")

    svc = UpdateService(
        cfg,
        "0.2.0",
        tmp_path,
        tracker,
        manager=manager,
        db=MagicMock(close=_tracked_close),
        shutdown_callback=_shutdown,
    )
    svc._state = "ready_to_install"
    svc._target_version = "v0.2.1"
    svc._staging_root = str(tmp_path / "updates" / "v0.2.1")
    svc._staged_app_dir = str(staged_dir)

    # Simulate a busy task that finishes after 0.6s.
    def _busy_task() -> None:
        with tracker.track("llm_report"):
            order.append("task_started")
            time.sleep(0.6)
            order.append("task_finished")

    t = threading.Thread(target=_busy_task)
    t.start()
    time.sleep(0.1)
    assert tracker.is_busy() is True
    assert tracker.busy_tasks() == ["llm_report"]

    def _fake_popen(*args, **kwargs):
        order.append("spawn_helper")
        return MagicMock()

    with (
        patch.object(UpdateService, "can_self_update", property(lambda self: True)),
        patch("worktrace.services.updater.subprocess.Popen", side_effect=_fake_popen),
        patch("worktrace.services.updater.threading.Thread") as mock_thread_cls,
        patch("worktrace.services.updater.logging.shutdown"),
    ):
        # Run worker inline for deterministic ordering assertions; skip watchdog thread.
        def _thread_side_effect(*, target=None, args=(), name=None, daemon=None):
            if name == "WorkTraceExitWatchdog":
                m = MagicMock()
                return m
            m = MagicMock()
            m.start.side_effect = lambda: target(*args)
            return m

        mock_thread_cls.side_effect = _thread_side_effect
        res = svc.apply_update(wait_timeout_sec=5.0)

    t.join(timeout=2.0)
    assert res["ok"] is True
    assert shutdown_done.is_set()
    assert order.index("begin_draining") < order.index("task_finished")
    assert order.index("task_finished") < order.index("stop_all")
    assert order.index("stop_all") < order.index("db_close")
    assert order.index("db_close") < order.index("spawn_helper")
    assert order.index("spawn_helper") < order.index("shutdown_callback")

    # Also verify real DB WAL checkpoint close never raises.
    db.close()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell AST validation")
def test_updater_powershell_script_syntax_valid(tmp_path: Path) -> None:
    script = build_updater_script(
        old_pid=12345,
        install_dir=r"C:\Program Files\WorkTrace's Dir",
        staging_dir=r"C:\Users\me\AppData\Local\WorkTrace\updates\v0.2.1\extracted\WorkTrace",
        staging_root=r"C:\Users\me\AppData\Local\WorkTrace\updates\v0.2.1",
        exe_name="WorkTrace.exe",
        restart_args=["--tray", "--port", "18765"],
        health_url="http://127.0.0.1:18765/api/status",
        log_path=r"C:\Users\me\AppData\Local\WorkTrace\logs\updater.log",
    )
    script_file = tmp_path / "apply_update.ps1"
    script_file.write_text(script, encoding="utf-8-sig")

    ps_cmd = (
        "$tokens = $null; $errors = $null; "
        f"$text = Get-Content -LiteralPath '{script_file}' -Raw; "
        "[System.Management.Automation.Language.Parser]::ParseInput($text, [ref]$tokens, [ref]$errors) | Out-Null; "
        "if ($errors.Count -gt 0) { $errors | ForEach-Object { Write-Error $_.Message }; exit 1 } else { Write-Output 'OK' }"
    )
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", ps_cmd],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert proc.returncode == 0, f"PS syntax error: {proc.stderr}\n{proc.stdout}"
    assert "OK" in proc.stdout


def test_update_rest_api_endpoints(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    client = TestClient(app)

    status_resp = client.get("/api/status")
    assert status_resp.status_code == 200
    status_data = status_resp.json()
    assert status_data["version"] == "0.2.5"
    assert "update" in status_data
    assert status_data["update"]["current_version"] == "0.2.5"

    upd_resp = client.get("/api/update/status")
    assert upd_resp.status_code == 200
    assert upd_resp.json()["state"] == "idle"

    with patch.object(
        app.state.updater,
        "check_for_updates",
        return_value={"state": "up_to_date", "latest_version": "v0.2.0"},
    ):
        chk = client.post("/api/update/check")
    assert chk.status_code == 200
    assert chk.json()["state"] == "up_to_date"

    dl = client.post("/api/update/download")
    assert dl.status_code == 200
    assert dl.json()["ok"] is False

    ap = client.post("/api/update/apply")
    assert ap.status_code == 200
    assert ap.json()["ok"] is False
