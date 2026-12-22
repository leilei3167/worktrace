"""Comprehensive unit tests for WorkTrace v0.1.7 backend features."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

import worktrace
from worktrace.collectors.manager import CollectorManager
from worktrace.config import AppConfig, LLMConfig
from worktrace.privacy import PrivacyGuard
from worktrace.services.aggregator import WorkAggregator
from worktrace.services.llm_summarizer import LLMSummarizer
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


def _make_config(enabled: bool = True) -> AppConfig:
    return AppConfig(
        llm=LLMConfig(
            enabled=enabled,
            base_url="http://127.0.0.1:11434/v1",
            api_key="",
            model="test-model",
            use_multimodal=False,
        )
    )


def _mock_httpx_response(content: str) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "choices": [{"message": {"content": content}}]
    }
    return resp


def _local_today() -> str:
    return datetime.now().astimezone().date().isoformat()


def test_version_is_017(tmp_path: Path) -> None:
    assert worktrace.__version__ == "0.2.2"
    app = create_app(data_dir=tmp_path, start_collectors=False)
    assert app.version == "0.2.2"
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    assert 'version = "0.2.2"' in pyproject.read_text(encoding="utf-8")


def test_ai_turn_distinct_titles_and_item_detail(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    db: WorkTraceDB = app.state.db
    agg: WorkAggregator = app.state.aggregator
    day = "2026-12-19"

    sess_id = db.upsert_ai_session(
        tool="codex",
        external_id="sess-017-1",
        title="Refactor Auth Module",
        workspace_path=r"C:\repos\worktrace",
        started_at=f"{day}T09:00:00+08:00",
        updated_at=f"{day}T09:30:00+08:00",
        turn_count=3,
    )
    db.replace_ai_turns(
        sess_id,
        [
            {
                "turn_index": 0,
                "timestamp": f"{day}T09:05:00+08:00",
                "user_prompt": "Fix the JWT expiry check in auth middleware",
                "assistant_reply": "Updated verify_token to compare exp against UTC now.",
                "model": "gpt-4.1",
            },
            {
                "turn_index": 1,
                "timestamp": f"{day}T09:15:00+08:00",
                "user_prompt": "Add unit tests for expired and malformed tokens",
                "assistant_reply": "",
                "model": "gpt-4.1",
            },
            {
                "turn_index": 2,
                "timestamp": f"{day}T09:25:00+08:00",
                "user_prompt": "",
                "assistant_reply": "Summary completed.",
                "model": "gpt-4.1",
            },
        ],
    )

    items = agg.get_timeline(day, granularity="raw", sources=["ai_turn"])
    assert len(items) == 3
    by_idx = {it["meta"]["turn_index"]: it for it in items}

    t0, t1, t2 = by_idx[0], by_idx[1], by_idx[2]
    assert t0["title"] == "[codex] #1 Fix the JWT expiry check in auth middleware"
    assert t0["detail"].startswith("回复：Updated verify_token")
    assert "所属会话：Refactor Auth Module" in t0["full_detail"]
    assert "【用户提问】\nFix the JWT expiry check in auth middleware" in t0["full_detail"]
    assert "【助手答复】\nUpdated verify_token to compare exp against UTC now." in t0["full_detail"]
    assert t0["meta"]["session_id"] == sess_id
    assert t0["meta"]["session_title"] == "Refactor Auth Module"
    assert t0["meta"]["model"] == "gpt-4.1"
    assert t0["meta"]["workspace_path"] == r"C:\repos\worktrace"

    assert t1["title"] == "[codex] #2 Add unit tests for expired and malformed tokens"
    assert t1["detail"] == "所属会话：Refactor Auth Module"

    # Empty user_prompt falls back to session title
    assert t2["title"] == "[codex] #3 Refactor Auth Module"
    assert t2["detail"] == "回复：Summary completed."

    # All turn IDs are distinct and match ai_turns.id (not session_id)
    assert len({t0["id"], t1["id"], t2["id"]}) == 3

    client = TestClient(app)
    resp = client.get(f"/api/item-detail?source=ai_turn&id={t0['id']}")
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["ok"] is True
    detail = payload["item"]
    assert detail["source_type"] == "ai_turn"
    assert detail["id"] == t0["id"]
    assert detail["session_id"] == sess_id
    assert detail["turn_index"] == 0
    assert detail["tool"] == "codex"
    assert detail["session_title"] == "Refactor Auth Module"
    assert detail["workspace_path"] == r"C:\repos\worktrace"
    assert detail["user_prompt"] == "Fix the JWT expiry check in auth middleware"
    assert detail["assistant_reply"] == "Updated verify_token to compare exp against UTC now."


def test_incremental_extract_appends_filters_and_dedups(tmp_path: Path) -> None:
    day = "2026-12-19"
    db = WorkTraceDB(tmp_path / "wt.db")
    agg = WorkAggregator(db, data_dir=tmp_path)
    summ = LLMSummarizer(_make_config(), db, agg)

    # Seed existing AI & manual cards
    manual_id = db.insert_work_card(
        date=day,
        start_time="08:30",
        end_time="08:30",
        title="Morning Standup",
        category="meeting",
        summary="Manual standup note",
        generated_by="manual",
        created_at=f"{day}T08:30:00+08:00",
    )
    old_ai_id = db.insert_work_card(
        date=day,
        start_time="09:00",
        end_time="10:00",
        title="Implement DB Schema",
        category="coding",
        summary="Initial schema work",
        generated_by="llm:test-model",
        created_at=f"{day}T10:00:00+08:00",
    )

    # Insert one OLD event (before created_at=10:00) and one NEW event (after 10:00)
    db.insert_git_or_file_event(
        timestamp=f"{day}T09:40:00+08:00",
        event_type="git_commit",
        repo_or_root="repo",
        title_or_path="old commit before watermark",
    )
    db.insert_git_or_file_event(
        timestamp=f"{day}T10:30:00+08:00",
        event_type="git_commit",
        repo_or_root="repo",
        title_or_path="new commit after watermark",
    )

    captured_payloads: list[dict[str, Any]] = []

    def fake_post(url: str, headers: dict[str, str], json: dict[str, Any]) -> MagicMock:
        captured_payloads.append(json)
        llm_cards = [
            {
                "title": "  implement db schema  ",  # duplicate (case-insensitive)
                "start_time": "09:15",
                "end_time": "10:15",
                "category": "coding",
                "project": "worktrace",
                "summary": "Should be deduped by normalized title",
                "key_outputs": [],
            },
            {
                "title": "Build Timeline API",
                "start_time": "10:15",
                "end_time": "10:45",
                "category": "coding",
                "project": "worktrace",
                "summary": "Added per-turn ai_turn timeline support",
                "key_outputs": ["aggregator.py", "db.py"],
            },
        ]
        import json as _json

        return _mock_httpx_response(_json.dumps(llm_cards, ensure_ascii=False))

    mock_client = MagicMock()
    mock_client.__enter__.return_value.post.side_effect = fake_post

    with patch("worktrace.services.llm_summarizer.httpx.Client", return_value=mock_client):
        res = summ.extract_activity_summary(date=day)

    assert res["ok"] is True
    assert res["mode"] == "incremental"
    assert res["cards_created"] == 1
    assert res["cards"][0]["title"] == "Build Timeline API"

    # Prompt must only contain NEW event and must list existing cards
    assert len(captured_payloads) == 1
    user_msg = captured_payloads[0]["messages"][1]["content"]
    assert "已有卡片，请勿重复生成相同主题" in user_msg
    assert "Morning Standup" in user_msg
    assert "Implement DB Schema" in user_msg
    assert "new commit after watermark" in user_msg
    assert "old commit before watermark" not in user_msg

    # Verify DB keeps manual + old AI + newly appended llm_assist card
    all_cards = db.query_work_cards(start_date=day, end_date=day, limit=50)
    ids = {c["id"] for c in all_cards}
    assert manual_id in ids
    assert old_ai_id in ids
    assert len(all_cards) == 3
    new_card = next(c for c in all_cards if c["title"] == "Build Timeline API")
    assert new_card["generated_by"] == "llm_assist:test-model"


def test_generate_work_cards_incremental_vs_regenerate_and_api(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    app.state.config = _make_config()
    app.state.manager.update_config(_make_config())
    db: WorkTraceDB = app.state.db
    day = "2026-12-19"

    manual_id = db.insert_work_card(
        date=day,
        start_time="09:00",
        end_time="09:00",
        title="Manual Design Review",
        category="meeting",
        summary="Keep this forever",
        generated_by="manual",
        created_at=f"{day}T09:00:00+08:00",
    )
    ai_legacy_id = db.insert_work_card(
        date=day,
        start_time="09:30",
        end_time="10:00",
        title="Old Full Card",
        category="coding",
        summary="generated with llm:",
        generated_by="llm:test-model",
        created_at=f"{day}T10:00:00+08:00",
    )
    ai_assist_id = db.insert_work_card(
        date=day,
        start_time="10:00",
        end_time="10:30",
        title="Old Assist Card",
        category="coding",
        summary="generated with llm_assist:",
        generated_by="llm_assist:test-model",
        created_at=f"{day}T10:30:00+08:00",
    )

    db.insert_git_or_file_event(
        timestamp=f"{day}T11:00:00+08:00",
        event_type="git_commit",
        repo_or_root="repo",
        title_or_path="v0.1.7 backend changes",
    )

    client = TestClient(app)

    # 1. Default POST /api/llm/generate-cards is incremental (keeps all 3 existing cards)
    inc_cards = json.dumps(
        [
            {
                "title": "New Incremental Card",
                "start_time": "10:45",
                "end_time": "11:15",
                "category": "coding",
                "project": "worktrace",
                "summary": "Appended card",
                "key_outputs": [],
            }
        ],
        ensure_ascii=False,
    )
    mock_client_inc = MagicMock()
    mock_client_inc.__enter__.return_value.post.return_value = _mock_httpx_response(inc_cards)
    with patch("worktrace.services.llm_summarizer.httpx.Client", return_value=mock_client_inc):
        r_inc = client.post("/api/llm/generate-cards", json={"date": day})
    assert r_inc.status_code == 200
    body_inc = r_inc.json()
    assert body_inc["ok"] is True
    assert body_inc["mode"] == "incremental"
    assert body_inc["cards_created"] == 1

    cards_after_inc = db.query_work_cards(start_date=day, end_date=day, limit=50)
    ids_after_inc = {c["id"] for c in cards_after_inc}
    assert {manual_id, ai_legacy_id, ai_assist_id}.issubset(ids_after_inc)
    assert len(cards_after_inc) == 4

    # 2. Explicit force_regenerate=True replaces ALL llm* cards, preserves manual
    regen_cards = json.dumps(
        [
            {
                "title": "Fresh Regenerated Card",
                "start_time": "09:30",
                "end_time": "11:30",
                "category": "coding",
                "project": "worktrace",
                "summary": "Freshly rebuilt day summary",
                "key_outputs": ["v0.1.7"],
            }
        ],
        ensure_ascii=False,
    )
    mock_client_regen = MagicMock()
    mock_client_regen.__enter__.return_value.post.return_value = _mock_httpx_response(regen_cards)
    with patch("worktrace.services.llm_summarizer.httpx.Client", return_value=mock_client_regen):
        r_regen = client.post(
            "/api/llm/generate-cards",
            json={"date": day, "force_regenerate": True},
        )
    assert r_regen.status_code == 200
    body_regen = r_regen.json()
    assert body_regen["ok"] is True
    assert body_regen["mode"] == "regenerate"
    assert body_regen["cards_created"] == 1

    cards_after_regen = db.query_work_cards(start_date=day, end_date=day, limit=50)
    assert len(cards_after_regen) == 2
    by_gen = {c["generated_by"]: c for c in cards_after_regen}
    assert by_gen["manual"]["id"] == manual_id
    assert by_gen["manual"]["title"] == "Manual Design Review"
    assert by_gen["llm:test-model"]["title"] == "Fresh Regenerated Card"


def test_manager_auto_trigger_passes_since_iso(tmp_path: Path) -> None:
    cfg = AppConfig(
        llm=LLMConfig(
            enabled=True,
            assist_extraction=True,
            use_multimodal=False,
            min_events_to_trigger=1,
            min_trigger_interval_min=10,
            base_url="http://127.0.0.1:11434/v1",
            model="test-model",
        )
    )
    db = WorkTraceDB(tmp_path / "wt.db")
    privacy = PrivacyGuard(cfg)
    mock_summ = MagicMock()
    mgr = CollectorManager(
        config=cfg,
        db=db,
        privacy=privacy,
        data_dir=tmp_path,
        llm_summarizer=mock_summ,
    )
    # Pretend last auto trigger was 20 minutes ago at a known watermark ISO
    watermark = "2026-12-19T10:00:00+08:00"
    mgr._last_auto_llm_ts = time.monotonic() - 1200.0
    mgr._last_auto_llm_iso = watermark
    mgr._last_memory_write_ts = time.monotonic()
    mgr._last_cleanup_ts = time.monotonic()

    db.insert_git_or_file_event(
        timestamp="2026-12-19T10:15:00+08:00",
        event_type="git_commit",
        repo_or_root="repo",
        title_or_path="commit after watermark",
    )

    with (
        patch("worktrace.collectors.manager.win32_utils.get_foreground_window_info") as mock_win,
        patch("worktrace.collectors.manager.win32_utils.is_focused_control_password", return_value=False),
        patch("worktrace.collectors.manager.win32_utils.extract_browser_url", return_value=""),
    ):
        mock_win.return_value = MagicMock(hwnd=1, process_name="Code.exe", window_title="app.py")
        mgr._run_maintenance_step()

    mock_summ.extract_activity_summary.assert_called_once()
    call_kwargs = mock_summ.extract_activity_summary.call_args.kwargs
    assert call_kwargs["since_iso"] == watermark
