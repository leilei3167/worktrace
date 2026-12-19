"""Comprehensive unit tests for WorkTrace v0.1.8 adaptive auto-updating AI work cards."""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import worktrace
from worktrace.collectors.manager import CollectorManager
from worktrace.config import AppConfig, LLMConfig
from worktrace.privacy import PrivacyGuard
from worktrace.services.aggregator import WorkAggregator
from worktrace.services.llm_summarizer import LLMSummarizer
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


def _local_now() -> datetime:
    return datetime.now().astimezone()


def _make_llm_cfg() -> AppConfig:
    return AppConfig(
        llm=LLMConfig(
            enabled=True,
            base_url="http://localhost:11434/v1",
            api_key="",
            model="test-model",
            assist_extraction=True,
            use_multimodal=True,
            min_events_to_trigger=20,
            min_trigger_interval_min=10,
            max_stale_interval_min=45,
        )
    )


def _mock_httpx_response(content: str) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "choices": [{"message": {"content": content}}]
    }
    return resp


def test_v018_version_and_default_assist_extraction(tmp_path: Path) -> None:
    assert worktrace.__version__ == "0.1.9"
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert 'version = "0.1.9"' in pyproject.read_text(encoding="utf-8")
    app = create_app(data_dir=tmp_path, start_collectors=False)
    assert app.version == "0.1.9"
    assert LLMConfig().assist_extraction is True
    assert LLMConfig().max_stale_interval_min == 45


def test_app_state_persistence_and_watermark_recovery(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    assert db.get_state("missing_key", "fallback") == "fallback"
    db.set_state("k1", "v1")
    assert db.get_state("k1") == "v1"
    db.set_state("k1", "v2")
    assert db.get_state("k1") == "v2"

    # Insert an AI work card from 2 hours ago (same local day if possible, else 20 min ago)
    now = _local_now()
    two_h_ago = now - timedelta(hours=2)
    if two_h_ago.date() != now.date():
        two_h_ago = now - timedelta(minutes=20)
    today = now.date().isoformat()
    card_created_iso = two_h_ago.isoformat()

    db.insert_work_card(
        date=today,
        start_time=two_h_ago.strftime("%H:%M"),
        end_time=two_h_ago.strftime("%H:%M"),
        title="Earlier AI Task",
        category="coding",
        project="WorkTrace",
        summary="Did work",
        generated_by="llm_assist:test-model",
        created_at=card_created_iso,
    )

    cfg = _make_llm_cfg()
    privacy = PrivacyGuard(cfg)
    mgr = CollectorManager(config=cfg, db=db, privacy=privacy, data_dir=tmp_path)
    st = mgr.status()["llm_auto_trigger"]
    assert st["watermark_iso"] == card_created_iso
    assert st["cooldown_remaining_sec"] == 0
    assert st["seconds_since_last"] >= 1100
    db.close()


def test_weighted_signal_snapshot_and_adaptive_trigger_boundaries(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    now = _local_now()
    base_iso = (now - timedelta(minutes=30)).isoformat()

    # 1. OCR-only noise: 30 distinct OCR records -> caps at 20 pts, must NOT trigger
    for i in range(30):
        ts = (now - timedelta(minutes=20) + timedelta(seconds=i * 10)).isoformat()
        db.insert_ocr_record(
            captured_at=ts,
            process_name="chrome.exe",
            window_title=f"Page {i}",
            ocr_text=f"Some screen text content number {i} with enough length",
            frame_hash=f"hash_{i}",
        )

    snap_ocr = db.get_activity_signal_snapshot(base_iso)
    assert snap_ocr["distinct_ocr"] == 30
    assert snap_ocr["signal_score"] == 20
    assert snap_ocr["meaningful_events"] == 30

    dec_ocr = CollectorManager._evaluate_auto_card_trigger(
        elapsed_sec=900.0,
        snapshot=snap_ocr,
        idle_sec=0.0,
        min_events=20,
        min_interval_min=10,
        max_stale_min=45,
        empty_streak=0,
    )
    assert dec_ocr["should_trigger"] is False
    assert dec_ocr["reason"] == "low_signal_waiting"

    # 2. Git commit + coding window -> milestone_boundary
    db.insert_git_or_file_event(
        timestamp=(now - timedelta(minutes=20)).isoformat(),
        event_type="git_commit",
        repo_or_root="C:/repo/worktrace",
        branch="master",
        commit_hash="abc1234",
        author="dev",
        title_or_path="feat: adaptive auto cards",
        detail="implemented v0.1.8",
    )
    snap_git = db.get_activity_signal_snapshot(base_iso)
    assert snap_git["git_commits"] == 1
    assert snap_git["signal_score"] >= 55
    dec_git = CollectorManager._evaluate_auto_card_trigger(
        elapsed_sec=900.0,
        snapshot=snap_git,
        idle_sec=0.0,
        min_events=20,
        min_interval_min=10,
        max_stale_min=45,
        empty_streak=0,
    )
    assert dec_git["should_trigger"] is True
    assert dec_git["reason"] == "milestone_boundary"

    # 3. Context switch A (>= 180s) -> B (>= 60s)
    wm2 = (now - timedelta(minutes=15)).isoformat()
    db.upsert_window_heartbeat(
        timestamp=(now - timedelta(minutes=14)).isoformat(),
        process_name="code.exe",
        app_name="VS Code",
        window_title="a.py - ProjA",
        project_hint="ProjA",
    )
    db.upsert_window_heartbeat(
        timestamp=(now - timedelta(minutes=14) + timedelta(seconds=25)).isoformat(),
        process_name="code.exe",
        app_name="VS Code",
        window_title="a.py - ProjA",
        project_hint="ProjA",
    )
    # Manually extend duration to 240s for deterministic test
    with db._write_lock:
        conn = db._get_conn()
        conn.execute(
            "UPDATE window_events SET duration_sec = 240.0, ended_at = ? WHERE project_hint = 'ProjA'",
            ((now - timedelta(minutes=10)).isoformat(),),
        )
        conn.commit()
    db.upsert_window_heartbeat(
        timestamp=(now - timedelta(minutes=9)).isoformat(),
        process_name="chrome.exe",
        app_name="Chrome",
        window_title="Docs - ProjB",
        project_hint="ProjB",
    )
    with db._write_lock:
        conn = db._get_conn()
        conn.execute(
            "UPDATE window_events SET duration_sec = 90.0, ended_at = ? WHERE project_hint = 'ProjB'",
            ((now - timedelta(minutes=7, seconds=30)).isoformat(),),
        )
        conn.commit()
    # Add 2 IM activities so score >= 45 without git commits
    for idx in range(2):
        db.insert_im_activity(
            timestamp=(now - timedelta(minutes=8 - idx)).isoformat(),
            platform="feishu",
            peer_or_channel="Backend Group",
            summary_text=f"Discussed ProjB API schema version {idx}",
        )
    snap_sw = db.get_activity_signal_snapshot(wm2)
    assert snap_sw["context_switched"] is True
    assert snap_sw["prev_context"] == "proja"
    assert snap_sw["curr_context"] == "projb"
    dec_sw = CollectorManager._evaluate_auto_card_trigger(
        elapsed_sec=900.0,
        snapshot=snap_sw,
        idle_sec=0.0,
        min_events=50,
        min_interval_min=10,
        max_stale_min=45,
        empty_streak=0,
    )
    assert dec_sw["should_trigger"] is True
    assert dec_sw["reason"] == "context_switch"

    # 4. Idle boundary (idle_sec >= 120 and score >= 40, no switch / no git)
    snap_idle = {
        "git_commits": 0,
        "ai_turns": 0,
        "context_switched": False,
        "focused_minutes": 8.0,
        "signal_score": 45,
        "meaningful_events": 10,
    }
    dec_idle = CollectorManager._evaluate_auto_card_trigger(
        elapsed_sec=900.0,
        snapshot=snap_idle,
        idle_sec=180.0,
        min_events=20,
        min_interval_min=10,
        max_stale_min=45,
        empty_streak=0,
    )
    assert dec_idle["should_trigger"] is True
    assert dec_idle["reason"] == "idle_boundary"

    # 5. Empty-run backoff scales 1x -> 2x -> 3x
    for streak, mult in ((0, 1), (1, 2), (2, 3), (3, 3)):
        d = CollectorManager._evaluate_auto_card_trigger(
            elapsed_sec=100.0,
            snapshot=snap_idle,
            idle_sec=0.0,
            min_events=20,
            min_interval_min=10,
            max_stale_min=45,
            empty_streak=streak,
        )
        assert d["effective_interval_sec"] == 600 * mult
        assert d["should_trigger"] is False
        assert d["reason"] == "cooldown"

    db.close()


def test_maintenance_privacy_suppresses_screenshot_only_and_failed_llm_keeps_watermark(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    cfg = _make_llm_cfg()
    privacy = PrivacyGuard(cfg)
    mock_llm = MagicMock()
    mgr = CollectorManager(
        config=cfg, db=db, privacy=privacy, data_dir=tmp_path, llm_summarizer=mock_llm
    )

    now = _local_now()
    old_wm = (now - timedelta(minutes=25)).isoformat()
    mgr._last_auto_llm_iso = old_wm
    mgr._last_auto_llm_ts = time.monotonic() - 1500.0

    # Insert high-signal git commit so trigger fires
    db.insert_git_or_file_event(
        timestamp=(now - timedelta(minutes=2)).isoformat(),
        event_type="git_commit",
        repo_or_root="C:/repo/wt",
        branch="master",
        commit_hash="def5678",
        author="dev",
        title_or_path="fix: watermark",
        detail="test",
    )

    blocked_win = SimpleNamespace(hwnd=1, process_name="1password.exe", window_title="Vault")
    with patch("worktrace.collectors.manager.win32_utils.get_foreground_window_info", return_value=blocked_win), \
         patch("worktrace.collectors.manager.win32_utils.is_focused_control_password", return_value=False), \
         patch("worktrace.collectors.manager.win32_utils.extract_browser_url", return_value=""), \
         patch("worktrace.collectors.manager.capture_redacted_screenshot_jpeg_b64", return_value="SHOULD_NOT_CAPTURE") as mock_cap:

        # First call fails -> watermark MUST NOT advance
        mock_llm.extract_activity_summary.return_value = {"ok": False, "error": "timeout"}
        mgr._run_maintenance_step()
        assert mock_llm.extract_activity_summary.call_count == 1
        assert mock_llm.extract_activity_summary.call_args.kwargs["screenshot_b64"] is None
        mock_cap.assert_not_called()
        assert mgr._last_auto_llm_iso == old_wm

        # Make cooldown elapsed again; second call succeeds with 0 cards -> watermark advances, empty_streak increments
        mgr._last_auto_llm_ts = time.monotonic() - 1500.0
        mock_llm.extract_activity_summary.return_value = {"ok": True, "cards_created": 0, "cards_updated": 0}
        mgr._run_maintenance_step()
        assert mock_llm.extract_activity_summary.call_count == 2
        assert mgr._last_auto_llm_iso != old_wm
        assert mgr._auto_card_empty_streak == 1
        assert db.get_state("auto_card_empty_streak") == "1"

    db.close()


def test_update_work_card_and_manual_guard(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    today = _local_now().date().isoformat()
    ai_id = db.insert_work_card(
        date=today,
        start_time="09:00",
        end_time="09:30",
        title="Implement Auth",
        category="coding",
        project="Backend",
        summary="Started JWT setup",
        key_outputs=["jwt.py"],
        generated_by="llm_assist:test",
    )
    manual_id = db.insert_work_card(
        date=today,
        start_time="10:00",
        end_time="10:00",
        title="Manual Design Review",
        category="meeting",
        project="Backend",
        summary="Locked API contract",
        generated_by="manual",
    )

    # AI card updates cleanly & end_time is monotonic (09:15 must NOT downgrade 09:30)
    assert db.update_work_card(
        ai_id,
        end_time="09:15",
        summary="Finished JWT verification and tests",
        key_outputs=["jwt.py", "test_jwt.py"],
    ) is True
    detail = db.get_item_detail("work_card", ai_id)
    assert detail is not None
    assert detail["end_time"] == "09:30"
    assert "verification" in detail["summary"]

    # Advance end_time forward and verify search_index updated
    assert db.update_work_card(
        ai_id,
        end_time="10:45",
        title="Implement Auth & Refresh Tokens",
    ) is True
    detail2 = db.get_item_detail("work_card", ai_id)
    assert detail2["end_time"] == "10:45"
    assert len(db.search("Refresh Tokens", sources=["work_card"])) == 1

    # Manual card MUST NEVER be updated
    assert db.update_work_card(manual_id, title="Hacked Title", summary="Nope") is False
    manual_detail = db.get_item_detail("work_card", manual_id)
    assert manual_detail["title"] == "Manual Design Review"
    assert manual_detail["summary"] == "Locked API contract"
    db.close()


def test_extract_activity_summary_ai_turns_inplace_update_manual_reject_and_fuzzy_merge(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    agg = WorkAggregator(db, data_dir=tmp_path)
    cfg = _make_llm_cfg()
    summarizer = LLMSummarizer(cfg, db, agg)

    now = _local_now()
    today = now.date().isoformat()
    since_iso = (now - timedelta(minutes=30)).isoformat()

    existing_ai_id = db.insert_work_card(
        date=today,
        start_time="14:00",
        end_time="14:30",
        title="WorkTrace 自动卡片算法优化",
        category="coding",
        project="WorkTrace",
        summary="完成加权信号分设计",
        key_outputs=["db.py"],
        generated_by="llm_assist:test-model",
        created_at=since_iso,
    )
    manual_id = db.insert_work_card(
        date=today,
        start_time="14:10",
        end_time="14:10",
        title="手动记录：产品需求对齐",
        category="meeting",
        project="WorkTrace",
        summary="确定发布节奏",
        generated_by="manual",
        created_at=since_iso,
    )

    # Only add a new ai_turn (no ai_sessions updated_at change after since_iso)
    sess_id = db.upsert_ai_session(
        tool="agy",
        external_id="ext-1",
        title="Auto Card Session",
        workspace_path="C:/repo/worktrace",
        started_at=(now - timedelta(hours=2)).isoformat(),
        updated_at=(now - timedelta(hours=1)).isoformat(),
    )
    db.replace_ai_turns(
        sess_id,
        [
            {
                "turn_index": 1,
                "timestamp": (now - timedelta(minutes=5)).isoformat(),
                "user_prompt": "Implement fuzzy merge guard for work cards",
                "assistant_reply": "Added bigram Dice similarity helper",
                "model": "test-model",
            }
        ],
    )

    llm_output = json.dumps(
        [
            # 1. Explicit in-place update on AI card
            {
                "action": "update",
                "target_card_id": existing_ai_id,
                "title": "WorkTrace 自动卡片算法优化",
                "start_time": "14:00",
                "end_time": "15:00",
                "category": "coding",
                "project": "WorkTrace",
                "summary": "补充模糊合并防重复与单元测试",
                "key_outputs": ["db.py", "llm_summarizer.py"],
            },
            # 2. Attempt to update manual card -> MUST be rejected (not updated, not duplicated)
            {
                "action": "update",
                "target_card_id": manual_id,
                "title": "试图覆盖手动卡片",
                "start_time": "14:10",
                "end_time": "15:00",
                "category": "meeting",
                "project": "WorkTrace",
                "summary": "should be skipped",
                "key_outputs": [],
            },
            # 3. Near-duplicate create on same project/category -> fuzzy-merged into existing_ai_id
            {
                "action": "create",
                "title": "WorkTrace 自动卡片算法优化与测试",
                "start_time": "15:05",
                "end_time": "15:20",
                "category": "coding",
                "project": "WorkTrace",
                "summary": "完成最终验证",
                "key_outputs": ["test_v018_auto_cards.py"],
            },
        ],
        ensure_ascii=False,
    )

    captured_payloads: list[dict] = []

    def fake_post(self, url, headers=None, json=None, **kwargs):
        captured_payloads.append(json)
        return _mock_httpx_response(llm_output)

    with patch("httpx.Client.post", new=fake_post):
        res = summarizer.extract_activity_summary(date=today, since_iso=since_iso)

    assert res["ok"] is True
    assert res["cards_created"] == 0
    assert res["cards_updated"] == 2
    assert len(captured_payloads) == 1
    user_msg = captured_payloads[0]["messages"][1]["content"]
    assert "Implement fuzzy merge guard for work cards" in user_msg
    assert "existing_cards" in user_msg
    assert "已有卡片，请勿重复生成相同主题" in user_msg

    # Verify manual card untouched
    manual_after = db.get_item_detail("work_card", manual_id)
    assert manual_after["title"] == "手动记录：产品需求对齐"
    assert manual_after["summary"] == "确定发布节奏"

    # Verify AI card merged both outputs and kept only 2 total cards
    ai_after = db.get_item_detail("work_card", existing_ai_id)
    assert ai_after["end_time"] == "15:20"
    assert "llm_summarizer.py" in ai_after["key_outputs"]
    assert "test_v018_auto_cards.py" in ai_after["key_outputs"]
    assert len(db.query_work_cards(start_date=today, end_date=today)) == 2
    db.close()


def test_manual_api_endpoints_sync_auto_trigger_watermark(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    client = TestClient(app)

    mgr = app.state.manager
    old_wm = (_local_now() - timedelta(hours=1)).isoformat()
    mgr._last_auto_llm_iso = old_wm
    mgr._auto_card_empty_streak = 2
    mgr.db.set_state("auto_card_watermark_iso", old_wm)
    mgr.db.set_state("auto_card_empty_streak", "2")

    with patch.object(
        mgr.llm_summarizer,
        "generate_work_cards",
        return_value={"ok": True, "cards_created": 1, "cards": []},
    ):
        r1 = client.post("/api/llm/generate-cards", json={"force_regenerate": False})
        assert r1.status_code == 200
        assert r1.json()["ok"] is True
        assert mgr._last_auto_llm_iso != old_wm
        assert mgr._auto_card_empty_streak == 0
        assert mgr.db.get_state("auto_card_last_reason") == "manual_generate"

    old_wm2 = (_local_now() - timedelta(minutes=40)).isoformat()
    mgr._last_auto_llm_iso = old_wm2
    mgr._auto_card_empty_streak = 3
    with patch("worktrace.web.app.win32_utils.get_foreground_window_info") as mock_fg, \
         patch("worktrace.web.app.win32_utils.is_focused_control_password", return_value=False), \
         patch("worktrace.web.app.win32_utils.extract_browser_url", return_value=""), \
         patch.object(
             mgr.llm_summarizer,
             "extract_activity_summary",
             return_value={"ok": True, "cards_created": 0, "cards_updated": 1, "cards": []},
         ):
        mock_fg.return_value = SimpleNamespace(hwnd=1, process_name="code.exe", window_title="editor")
        r2 = client.post("/api/llm/extract-now", json={"use_multimodal": False})
        assert r2.status_code == 200
        assert r2.json()["ok"] is True
        assert mgr._last_auto_llm_iso != old_wm2
        assert mgr._auto_card_empty_streak == 0
        assert mgr.db.get_state("auto_card_last_reason") == "manual_extract"
