"""Tests for full-day context assembly during AI work-card regeneration."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from worktrace.config import AppConfig, LLMConfig
from worktrace.services.aggregator import WorkAggregator
from worktrace.services.llm_summarizer import LLMSummarizer
from worktrace.storage.db import WorkTraceDB


def _make_llm_config(im_card_policy: str = "participated_only") -> AppConfig:
    return AppConfig(
        llm=LLMConfig(
            enabled=True,
            base_url="https://example.invalid/v1",
            api_key="sk-test-dummy-key",
            model="test-model",
            im_card_policy=im_card_policy,
        )
    )


def _mock_httpx_response(cards_payload: list[dict[str, Any]]) -> MagicMock:
    resp = MagicMock()
    resp.raise_for_status.return_value = None
    resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(cards_payload, ensure_ascii=False),
                }
            }
        ]
    }
    return resp


def _insert_window_event(
    db: WorkTraceDB,
    started_at: str,
    ended_at: str,
    duration_sec: float,
    process_name: str,
    app_name: str,
    window_title: str,
    url: str = "",
    category: str = "coding",
    is_afk: int = 0,
    project_hint: str = "",
) -> None:
    conn = db._get_conn()
    with db._write_lock:
        conn.execute(
            """
            INSERT INTO window_events (
                started_at, ended_at, duration_sec, process_name, app_name,
                window_title, url, category, is_afk, project_hint
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                started_at,
                ended_at,
                duration_sec,
                process_name,
                app_name,
                window_title,
                url,
                category,
                is_afk,
                project_hint,
            ),
        )
        conn.commit()


def _extract_sent_context(mock_client: MagicMock) -> dict[str, Any]:
    post_call = mock_client.__enter__.return_value.post.call_args
    assert post_call is not None, "Expected LLM POST call"
    payload = post_call.kwargs["json"]
    user_content = payload["messages"][1]["content"]
    json_start = user_content.index("{")
    return json.loads(user_content[json_start:])


def test_full_day_regenerate_includes_morning_afternoon_and_late_events(
    tmp_path: Path,
) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    cfg = _make_llm_config()
    aggregator = WorkAggregator(db, data_dir=tmp_path)
    summarizer = LLMSummarizer(cfg, db, aggregator)
    day = "2026-12-26"

    try:
        # Morning (09:30 - 11:30): 35 events
        t0 = datetime.fromisoformat(f"{day}T09:30:00+08:00")
        for i in range(35):
            st = t0 + timedelta(minutes=i * 3)
            en = st + timedelta(seconds=90)
            _insert_window_event(
                db,
                st.isoformat(),
                en.isoformat(),
                90.0,
                "Code.exe",
                "VS Code",
                f"morning_module_{i}.py - alpha - Visual Studio Code",
                project_hint="alpha",
            )

        # Afternoon (14:00 - 16:00): 45 events
        t1 = datetime.fromisoformat(f"{day}T14:00:00+08:00")
        for i in range(45):
            st = t1 + timedelta(minutes=i * 2)
            en = st + timedelta(seconds=80)
            _insert_window_event(
                db,
                st.isoformat(),
                en.isoformat(),
                80.0,
                "openidea.exe",
                "OpenIdea",
                f"afternoon_task_{i}.yaml - beta",
                project_hint="beta",
            )

        # Late afternoon (16:45 - 17:10): 50 events (>80 newest rows come only from here!)
        t2 = datetime.fromisoformat(f"{day}T16:45:00+08:00")
        for i in range(50):
            st = t2 + timedelta(seconds=i * 30)
            en = st + timedelta(seconds=25)
            _insert_window_event(
                db,
                st.isoformat(),
                en.isoformat(),
                25.0,
                "chrome.exe",
                "Google Chrome",
                f"late_doc_page_{i} - 飞书云文档 - Google Chrome",
                url=f"https://docs.example.com/page/{i}",
                category="browser",
            )

        # Return a card with empty start_time/end_time to verify full-day backfill bounds.
        returned_cards = [
            {
                "title": "Untitled Span Card",
                "start_time": "",
                "end_time": "",
                "category": "coding",
                "project": "alpha",
                "summary": "Worked across the day",
                "key_outputs": ["alpha", "beta"],
            }
        ]
        mock_client = MagicMock()
        mock_client.__enter__.return_value.post.return_value = _mock_httpx_response(
            returned_cards
        )
        with patch(
            "worktrace.services.llm_summarizer.httpx.Client", return_value=mock_client
        ):
            res = summarizer.generate_work_cards(day, force_regenerate=True)

        assert res["ok"] is True
        assert res["cards_created"] == 1
        ctx = _extract_sent_context(mock_client)

        blocks = ctx.get("activity_blocks") or []
        assert blocks, "Expected compact_context['activity_blocks'] for full-day regen"
        titles = " ".join(str(b.get("title") or "") for b in blocks)
        assert "morning_module_" in titles, "Morning activity was truncated!"
        assert "afternoon_task_" in titles, "Afternoon activity was truncated!"
        assert "late_doc_page_" in titles, "Late afternoon activity missing!"

        # Chronological ordering
        start_times = [str(b.get("start_time") or "") for b in blocks]
        assert start_times == sorted(start_times), "activity_blocks must be sorted ASC"

        # Backfilled times should cover full day (09:30 -> ~17:09)
        card = res["cards"][0]
        assert card["start_time"] == "09:30"
        assert card["end_time"] >= "17:05"
    finally:
        db.close()


def test_full_day_regenerate_filters_participated_im_before_capping(
    tmp_path: Path,
) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    cfg = _make_llm_config(im_card_policy="participated_only")
    aggregator = WorkAggregator(db, data_dir=tmp_path)
    summarizer = LLMSummarizer(cfg, db, aggregator)
    day = "2026-12-26"

    try:
        # 5 early participated IM records (10:00 - 15:00)
        participated_peers = [
            ("10:05:00", "sent", "Alice", "[Typed] Confirmed API schema v2"),
            ("11:20:00", "mixed", "Bob", "[Typed] Synced release checklist"),
            ("14:15:00", "mixed", "QA-Group", "[Typed] Found boss fight blocker"),
            ("14:45:00", "mixed", "Carol", "[Typed] Uploaded repro video"),
            ("15:10:00", "sent", "Dave", "[Typed] Verified workaround works"),
        ]
        for hhmmss, direction, peer, text in participated_peers:
            db.insert_im_activity(
                timestamp=f"{day}T{hhmmss}+08:00",
                platform="feishu",
                category="chat",
                peer_or_channel=peer,
                summary_text=text,
                direction=direction,
                duration_sec=30.0,
            )

        # 25 later viewed-only IM records (16:00 - 17:00) that would push early rows out of a newest-15 cap.
        t_late = datetime.fromisoformat(f"{day}T16:00:00+08:00")
        for i in range(25):
            ts = (t_late + timedelta(minutes=i * 2)).isoformat()
            db.insert_im_activity(
                timestamp=ts,
                platform="feishu",
                category="chat",
                peer_or_channel=f"NoiseChannel{i}",
                summary_text=f"[Screen] Other colleagues chatting {i}",
                direction="viewed",
                duration_sec=10.0,
            )

        mock_client = MagicMock()
        mock_client.__enter__.return_value.post.return_value = _mock_httpx_response([])
        with patch(
            "worktrace.services.llm_summarizer.httpx.Client", return_value=mock_client
        ):
            res = summarizer.generate_work_cards(day, force_regenerate=True)

        assert res["ok"] is True
        ctx = _extract_sent_context(mock_client)
        im_items = ctx.get("im_activities")
        assert isinstance(im_items, list), "Expected full-day filtered im_activities list"
        peers = {str(it.get("peer") or "") for it in im_items}
        for _, _, peer, _ in participated_peers:
            assert peer in peers, f"Participated IM with {peer} was dropped!"
        assert not any(p.startswith("NoiseChannel") for p in peers)
    finally:
        db.close()


def test_full_day_regenerate_includes_ocr_and_input_highlights_and_filters_unparticipated_im_ocr(
    tmp_path: Path,
) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    cfg = _make_llm_config(im_card_policy="participated_only")
    aggregator = WorkAggregator(db, data_dir=tmp_path)
    summarizer = LLMSummarizer(cfg, db, aggregator)
    day = "2026-12-26"

    try:
        # Morning OCR & input
        db.insert_ocr_record(
            captured_at=f"{day}T10:15:00+08:00",
            process_name="Code.exe",
            window_title="architecture.md - worktrace",
            ocr_text="Morning architecture notes about full day context window assembly",
            capture_method="uia_semantic",
        )
        db.insert_input_buffer(
            started_at=f"{day}T10:16:00+08:00",
            ended_at=f"{day}T10:16:30+08:00",
            process_name="Code.exe",
            window_title="architecture.md - worktrace",
            text_content="morning typed spec draft for scheduler",
        )

        # Unparticipated IM OCR (no nearby Feishu input -> must be excluded)
        db.insert_ocr_record(
            captured_at=f"{day}T13:30:00+08:00",
            process_name="Feishu.exe",
            window_title="飞书",
            ocr_text="Random colleagues gossip without any user participation at all",
            capture_method="ram_ocr",
        )

        # Afternoon OCR & input (plus Feishu OCR WITH nearby input -> allowed)
        db.insert_ocr_record(
            captured_at=f"{day}T15:20:00+08:00",
            process_name="chrome.exe",
            window_title="Feedback Form - Google Chrome",
            ocr_text="Afternoon bug reproduction form for boss battle transition blocker",
            capture_method="uia_semantic",
        )
        db.insert_input_buffer(
            started_at=f"{day}T15:21:00+08:00",
            ended_at=f"{day}T15:21:45+08:00",
            process_name="chrome.exe",
            window_title="Feedback Form - Google Chrome",
            text_content="afternoon blocker repro steps submitted",
        )
        db.insert_ocr_record(
            captured_at=f"{day}T16:10:00+08:00",
            process_name="Feishu.exe",
            window_title="飞书",
            ocr_text="Participated Feishu thread discussing repro video upload",
            capture_method="ram_ocr",
        )
        db.insert_input_buffer(
            started_at=f"{day}T16:10:20+08:00",
            ended_at=f"{day}T16:10:35+08:00",
            process_name="Feishu.exe",
            window_title="飞书",
            text_content="uploaded repro video in group",
        )

        mock_client = MagicMock()
        mock_client.__enter__.return_value.post.return_value = _mock_httpx_response([])
        with patch(
            "worktrace.services.llm_summarizer.httpx.Client", return_value=mock_client
        ):
            res = summarizer.generate_work_cards(day, force_regenerate=True)

        assert res["ok"] is True
        ctx = _extract_sent_context(mock_client)

        ocr_items = ctx.get("screen_highlights") or []
        ocr_blob = " ".join(str(x.get("text") or "") for x in ocr_items)
        assert "Morning architecture notes" in ocr_blob
        assert "Afternoon bug reproduction form" in ocr_blob
        assert "Participated Feishu thread" in ocr_blob
        assert "Random colleagues gossip" not in ocr_blob

        input_items = ctx.get("input_highlights") or []
        input_blob = " ".join(str(x.get("text") or "") for x in input_items)
        assert "morning typed spec draft" in input_blob
        assert "afternoon blocker repro steps" in input_blob
    finally:
        db.close()
