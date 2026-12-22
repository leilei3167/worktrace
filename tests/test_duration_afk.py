"""Domain tests for active/AFK duration, sleep gap exclusion, screen lock, backfill, cross-midnight clipping, and live counter."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from worktrace.services.duration import (
    build_live_duration_snapshot,
    clip_interval_to_range,
    compute_duration_totals,
    format_duration_hms,
)
from worktrace.storage.db import WorkTraceDB

UTC = timezone.utc


@pytest.mark.unit
def test_duration_clipping_cross_midnight_and_sleep_gaps() -> None:
    day_start = datetime(2026, 12, 18, 0, 0, 0, tzinfo=UTC)
    day_end = datetime(2026, 12, 19, 0, 0, 0, tzinfo=UTC)

    # Event spanning midnight: 23:50 -> 00:15 (only 15m = 900s falls in Dec 18)
    clipped = clip_interval_to_range(
        datetime(2026, 12, 17, 23, 50, 0, tzinfo=UTC),
        datetime(2026, 12, 18, 0, 15, 0, tzinfo=UTC),
        day_start,
        day_end,
    )
    assert clipped == 900.0

    # Three events on Dec 18 with a 2-hour sleep gap between 02:00 and 04:00
    # and a trailing cross-midnight event from 23:55 to 00:10 Dec 19.
    events = [
        {
            "started_at": "2026-12-17T23:50:00+00:00",
            "ended_at": "2026-12-18T00:15:00+00:00",
            "duration_sec": 1500.0,
            "is_afk": 0,
        },
        {
            "started_at": "2026-12-18T01:00:00+00:00",
            "ended_at": "2026-12-18T02:00:00+00:00",
            "duration_sec": 3600.0,
            "is_afk": 0,
        },
        # 2-hour offline sleep gap: 02:00 -> 04:00 (must be excluded from both active & AFK)
        {
            "started_at": "2026-12-18T04:00:00+00:00",
            "ended_at": "2026-12-18T04:10:00+00:00",
            "duration_sec": 600.0,
            "is_afk": 1,
        },
        {
            "started_at": "2026-12-18T23:55:00+00:00",
            "ended_at": "2026-12-19T00:10:00+00:00",
            "duration_sec": 900.0,
            "is_afk": 0,
        },
    ]

    totals = compute_duration_totals(events, "2026-12-18", "2026-12-18", tz=UTC)
    assert totals["total_active_sec"] == 900.0 + 3600.0 + 300.0
    assert totals["total_afk_sec"] == 600.0
    assert format_duration_hms(totals["total_active_sec"]) == "1h 20m 0s"
    assert format_duration_hms(0) == "0h 0m 0s"

    # Multi-day query includes full spans inside [Dec 17, Dec 19]
    snap_active = build_live_duration_snapshot(
        total_active_sec=totals["total_active_sec"],
        total_afk_sec=totals["total_afk_sec"],
        server_ts=1797552000.0,
        current_idle_sec=12.4,
        is_paused=False,
        is_locked=False,
        afk_threshold_sec=180.0,
        is_today=True,
        has_active_collectors=True,
    )
    assert snap_active == {
        "state": "active",
        "server_ts": 1797552000.0,
        "total_active_sec": 4800.0,
        "total_afk_sec": 600.0,
        "current_idle_sec": 12.4,
        "is_locked": False,
        "afk_threshold_sec": 180.0,
        "is_today": True,
    }

    assert build_live_duration_snapshot(
        total_active_sec=100,
        total_afk_sec=50,
        current_idle_sec=180.0,
        afk_threshold_sec=180.0,
        is_today=True,
    )["state"] == "afk"

    assert build_live_duration_snapshot(
        total_active_sec=100,
        total_afk_sec=50,
        current_idle_sec=0.0,
        is_locked=True,
        afk_threshold_sec=180.0,
        is_today=True,
    )["state"] == "afk"

    assert build_live_duration_snapshot(
        total_active_sec=100,
        total_afk_sec=50,
        is_paused=True,
        is_today=True,
    )["state"] == "paused"

    assert build_live_duration_snapshot(
        total_active_sec=100,
        total_afk_sec=50,
        is_today=False,
    )["state"] == "idle"

    assert build_live_duration_snapshot(
        total_active_sec=100,
        total_afk_sec=50,
        is_today=True,
        has_active_collectors=False,
    )["state"] == "idle"


@pytest.mark.integration
def test_short_window_switch_closes_previous_and_excludes_sleep_gap(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "wt.db")
    try:
        id1 = db.upsert_window_heartbeat(
            timestamp="2026-12-18T10:00:00+00:00",
            process_name="code.exe",
            app_name="VS Code",
            window_title="a.py",
            category="coding",
            heartbeat_gap_sec=30.0,
        )
        # Switch to Chrome 12s later (within heartbeat_gap_sec=30) -> closes id1 to 10:00:12
        id2 = db.upsert_window_heartbeat(
            timestamp="2026-12-18T10:00:12+00:00",
            process_name="chrome.exe",
            app_name="Chrome",
            window_title="Docs",
            category="browser",
            heartbeat_gap_sec=30.0,
        )
        assert id1 != id2

        # Switch back to VS Code 2 hours later (sleep gap > 30s) -> must NOT extend id2
        id3 = db.upsert_window_heartbeat(
            timestamp="2026-12-18T12:00:12+00:00",
            process_name="code.exe",
            app_name="VS Code",
            window_title="b.py",
            category="coding",
            heartbeat_gap_sec=30.0,
        )
        assert id3 != id2

        # Cross-midnight event starting Dec 17 23:55 and ending Dec 18 00:05
        db.upsert_window_heartbeat(
            timestamp="2026-12-17T23:55:00+00:00",
            process_name="code.exe",
            app_name="VS Code",
            window_title="night.py",
            category="coding",
            heartbeat_gap_sec=30.0,
        )
        db.upsert_window_heartbeat(
            timestamp="2026-12-17T23:55:20+00:00",
            process_name="code.exe",
            app_name="VS Code",
            window_title="night.py",
            category="coding",
            heartbeat_gap_sec=30.0,
        )
        # Force a valid cross-midnight row directly for overlapping query check
        conn = db._get_conn()
        conn.execute(
            """
            INSERT INTO window_events (
                started_at, ended_at, duration_sec, process_name, app_name,
                window_title, url, category, is_afk, project_hint
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, '')
            """,
            (
                "2026-12-17T23:50:00+00:00",
                "2026-12-18T00:10:00+00:00",
                1200.0,
                "code.exe",
                "VS Code",
                "midnight.py",
                "",
                "coding",
            ),
        )
        conn.commit()

        events = {e["id"]: e for e in db.query_window_events(include_afk=True, limit=50)}
        assert events[id1]["ended_at"] == "2026-12-18T10:00:12+00:00"
        assert events[id1]["duration_sec"] == 12.0
        # id2 was NOT bridged across the 2-hour sleep gap
        assert events[id2]["ended_at"] == "2026-12-18T10:00:12+00:00"
        assert events[id2]["duration_sec"] == 0.0

        overlapping = db.query_window_events_overlapping(
            start_date="2026-12-18", end_date="2026-12-18", include_afk=True, limit=50
        )
        titles = {e["window_title"] for e in overlapping}
        assert "midnight.py" in titles
        assert "a.py" in titles
        assert "night.py" not in titles
    finally:
        db.close()


@pytest.mark.integration
def test_screen_lock_records_afk_instead_of_skipping(tmp_path: Path, monkeypatch) -> None:
    from worktrace.collectors import win32_utils
    from worktrace.collectors.win32_utils import WindowInfo
    from worktrace.collectors.window_collector import WindowCollector
    from worktrace.config import AppConfig
    from worktrace.privacy import PrivacyGuard

    cfg = AppConfig()
    db = WorkTraceDB(tmp_path / "wt.db")
    privacy = PrivacyGuard(cfg)
    collector = WindowCollector(cfg, db, privacy)
    try:
        # Case 1: OpenInputDesktop/is_workstation_locked reports locked with empty foreground window
        monkeypatch.setattr(win32_utils, "is_workstation_locked", lambda info=None: True)
        monkeypatch.setattr(win32_utils, "get_foreground_window_info", lambda: WindowInfo())
        monkeypatch.setattr(win32_utils, "get_idle_seconds", lambda: 5.0)
        monkeypatch.setattr(win32_utils, "now_iso", lambda: "2026-12-18T10:00:00+00:00")

        res1 = collector.sync_now()
        assert res1["ok"]
        assert "skipped" not in res1
        assert res1["is_afk"] is True
        assert res1["category"] == "afk"
        assert res1["is_locked"] is True

        # Case 2: LogonUI.exe foreground even when is_workstation_locked helper returns False
        monkeypatch.setattr(win32_utils, "is_workstation_locked", lambda info=None: False)
        monkeypatch.setattr(
            win32_utils,
            "get_foreground_window_info",
            lambda: WindowInfo(
                hwnd=999,
                pid=10,
                process_name="LogonUI.exe",
                app_name="LogonUI",
                window_title="Windows Default Lock Screen",
            ),
        )
        monkeypatch.setattr(win32_utils, "now_iso", lambda: "2026-12-18T10:00:10+00:00")

        res2 = collector.sync_now()
        assert res2["ok"]
        assert "skipped" not in res2
        assert res2["is_afk"] is True
        assert res2["category"] == "afk"
        assert res2["is_locked"] is True

        events = db.query_window_events(include_afk=True, limit=10)
        assert len(events) >= 1
        assert all(bool(e["is_afk"]) and e["category"] == "afk" for e in events)
    finally:
        db.close()


@pytest.mark.integration
def test_afk_wait_window_backfill_bounds(tmp_path: Path, monkeypatch) -> None:
    from worktrace.collectors import win32_utils
    from worktrace.collectors.win32_utils import WindowInfo
    from worktrace.collectors.window_collector import WindowCollector
    from worktrace.config import AppConfig
    from worktrace.privacy import PrivacyGuard
    from worktrace.services.duration import compute_duration_totals

    cfg = AppConfig()
    cfg.collectors.window.afk_threshold_sec = 180
    cfg.collectors.window.heartbeat_gap_sec = 30.0
    db = WorkTraceDB(tmp_path / "wt.db")
    privacy = PrivacyGuard(cfg)
    collector = WindowCollector(cfg, db, privacy)
    try:
        vs_info = WindowInfo(
            hwnd=1, pid=1, process_name="Code.exe", app_name="VS Code", window_title="work.py"
        )
        monkeypatch.setattr(win32_utils, "get_foreground_window_info", lambda: vs_info)
        monkeypatch.setattr(win32_utils, "is_workstation_locked", lambda info=None: False)
        monkeypatch.setattr(win32_utils, "extract_browser_url", lambda hwnd, proc: "")

        # 1. Normal active -> AFK transition splits trailing 180s wait window
        base = datetime(2026, 12, 18, 10, 0, 0, tzinfo=UTC)
        monkeypatch.setattr(win32_utils, "get_idle_seconds", lambda: 5.0)
        for offset in (0, 30, 60, 90, 120, 150, 180, 210, 240, 270):
            ts = (base + timedelta(seconds=offset)).isoformat()
            monkeypatch.setattr(win32_utils, "now_iso", lambda t=ts: t)
            collector.sync_now()

        # At 10:05:00, idle reaches 180s -> backfill [10:02:00, 10:05:00]
        monkeypatch.setattr(win32_utils, "get_idle_seconds", lambda: 180.0)
        monkeypatch.setattr(
            win32_utils, "now_iso", lambda: (base + timedelta(seconds=300)).isoformat()
        )
        res = collector.sync_now()
        assert res["ok"] and res["is_afk"] is True

        totals = compute_duration_totals(
            db.query_window_events(include_afk=True, limit=50),
            "2026-12-18",
            "2026-12-18",
            tz=UTC,
        )
        assert totals["total_active_sec"] == 120.0
        assert totals["total_afk_sec"] == 180.0

        # 2. Sleep-gap stops backfill even with huge afk_threshold_sec
        db2 = WorkTraceDB(tmp_path / "wt_gap.db")
        try:
            # Event A: 09:50 -> 09:50:20 (active, before sleep gap)
            db2.upsert_window_heartbeat(
                "2026-12-18T09:50:00+00:00", "Code.exe", "VS Code", "before.py", category="coding", heartbeat_gap_sec=30.0
            )
            db2.upsert_window_heartbeat(
                "2026-12-18T09:50:20+00:00", "Code.exe", "VS Code", "before.py", category="coding", heartbeat_gap_sec=30.0
            )
            # 10-minute sleep gap
            db2.upsert_window_heartbeat(
                "2026-12-18T10:00:20+00:00", "Code.exe", "VS Code", "after.py", category="coding", heartbeat_gap_sec=30.0
            )
            db2.upsert_window_heartbeat(
                "2026-12-18T10:00:40+00:00", "Code.exe", "VS Code", "after.py", category="coding", heartbeat_gap_sec=30.0
            )
            afk_id = db2.upsert_window_heartbeat(
                "2026-12-18T10:00:50+00:00", "Code.exe", "VS Code", "after.py", category="afk", is_afk=True, heartbeat_gap_sec=30.0
            )
            updated = db2.backfill_afk_window(
                before_id=afk_id,
                now_iso="2026-12-18T10:00:50+00:00",
                idle_sec=900.0,
                afk_threshold_sec=900.0,
                heartbeat_gap_sec=30.0,
            )
            assert updated >= 1
            rows = {r["window_title"]: r for r in db2.query_window_events(include_afk=True, limit=50) if r["id"] != afk_id}
            assert rows["before.py"]["is_afk"] == 0
            assert rows["after.py"]["is_afk"] == 1
        finally:
            db2.close()

        # 3. Day-boundary cap: backfill does not cross midnight into prior day
        db3 = WorkTraceDB(tmp_path / "wt_midnight.db")
        try:
            conn = db3._get_conn()
            conn.execute(
                """
                INSERT INTO window_events (
                    started_at, ended_at, duration_sec, process_name, app_name,
                    window_title, url, category, is_afk, project_hint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, '')
                """,
                (
                    "2026-12-17T23:59:00+00:00",
                    "2026-12-18T00:01:00+00:00",
                    120.0,
                    "Code.exe",
                    "VS Code",
                    "late.py",
                    "",
                    "coding",
                ),
            )
            conn.commit()
            afk_id3 = db3.upsert_window_heartbeat(
                "2026-12-18T00:01:00+00:00",
                "Code.exe",
                "VS Code",
                "late.py",
                category="afk",
                is_afk=True,
                heartbeat_gap_sec=30.0,
            )
            db3.backfill_afk_window(
                before_id=afk_id3,
                now_iso="2026-12-18T00:01:00+00:00",
                idle_sec=180.0,
                afk_threshold_sec=180.0,
                heartbeat_gap_sec=30.0,
            )
            rows3 = db3.query_window_events(include_afk=True, limit=50)
            active_rows = [r for r in rows3 if not r["is_afk"]]
            afk_rows = [r for r in rows3 if r["is_afk"]]
            assert sum(r["duration_sec"] for r in active_rows) == 60.0
            assert sum(r["duration_sec"] for r in afk_rows) == 60.0
        finally:
            db3.close()
    finally:
        db.close()


@pytest.mark.integration
def test_aggregator_and_api_expose_clipped_totals_and_live_duration(
    tmp_path: Path, monkeypatch
) -> None:
    from fastapi.testclient import TestClient

    from worktrace.collectors import win32_utils
    from worktrace.services.aggregator import WorkAggregator
    from worktrace.web.app import create_app

    monkeypatch.setenv("WORKTRACE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(win32_utils, "get_idle_seconds", lambda: 15.0)
    monkeypatch.setattr(win32_utils, "is_workstation_locked", lambda info=None: False)

    today = datetime.now().astimezone().date().isoformat()
    tz = datetime.now().astimezone().tzinfo
    today_start = datetime.fromisoformat(f"{today}T00:00:00").replace(tzinfo=tz)
    cross_start = (today_start - timedelta(minutes=10)).isoformat()
    cross_end = (today_start + timedelta(minutes=20)).isoformat()

    app = create_app(data_dir=tmp_path, start_collectors=False)
    with TestClient(app) as client:
        db = app.state.db
        conn = db._get_conn()
        conn.execute(
            """
            INSERT INTO window_events (
                started_at, ended_at, duration_sec, process_name, app_name,
                window_title, url, category, is_afk, project_hint
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'demo')
            """,
            (cross_start, cross_end, 1800.0, "Code.exe", "VS Code", "cross.py", "", "coding"),
        )
        conn.commit()

        agg = WorkAggregator(db, data_dir=tmp_path)
        summary = agg.build_summary(today, today)
        assert summary["total_active_sec"] == 1200.0
        assert summary["total_afk_sec"] == 0.0
        assert summary["live_duration"]["is_today"] is True
        assert summary["live_duration"]["total_active_sec"] == 1200.0
        assert set(summary["live_duration"].keys()) == {
            "state",
            "server_ts",
            "total_active_sec",
            "total_afk_sec",
            "current_idle_sec",
            "is_locked",
            "afk_threshold_sec",
            "is_today",
        }

        # /api/summary
        r_sum = client.get(f"/api/summary?date={today}")
        assert r_sum.status_code == 200
        body_sum = r_sum.json()
        assert body_sum["total_active_sec"] == 1200.0
        assert body_sum["live_duration"]["is_today"] is True

        # /api/status
        r_status = client.get("/api/status")
        assert r_status.status_code == 200
        body_status = r_status.json()
        assert "live_duration" in body_status
        assert body_status["live_duration"]["total_active_sec"] == 1200.0
        assert body_status["live_duration"]["current_idle_sec"] == 15.0
        assert body_status["live_duration"]["is_locked"] is False

        # Historical date -> is_today is False and state is idle
        past_date = (today_start - timedelta(days=5)).date().isoformat()
        r_past = client.get(f"/api/summary?date={past_date}")
        assert r_past.status_code == 200
        past_live = r_past.json()["live_duration"]
        assert past_live["is_today"] is False
        assert past_live["state"] == "idle"


@pytest.mark.contract
def test_dashboard_live_counter_assets_and_behavior_markers() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    static_dir = repo_root / "worktrace" / "web" / "static"
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    css = (static_dir / "styles.css").read_text(encoding="utf-8")
    js = (static_dir / "app.js").read_text(encoding="utf-8")

    # Compact status badge next to active metric
    assert 'id="m-active-badge"' in html
    assert "live-status-badge" in css

    # Ticking counter formatter, status labels, sleep-jump cap, 30s re-sync, visibilitychange
    assert "formatDurationHms" in js
    assert "活跃中" in js
    assert "AFK中" in js
    assert "已暂停" in js
    assert "visibilitychange" in js
    assert "/api/summary" in js
