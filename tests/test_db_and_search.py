"""Tests for SQLite WAL + FTS5 storage, heartbeat merging, and CJK search."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from worktrace.storage.db import WorkTraceDB


def test_wal_mode_and_schema_tables(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    try:
        conn = db._get_conn()
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
        ).fetchall()
        names = {r["name"] for r in rows}
        expected = {
            "window_events",
            "screen_ocr_records",
            "input_buffers",
            "clipboard_events",
            "ai_sessions",
            "ai_turns",
            "im_activities",
            "git_and_file_events",
            "work_cards",
            "search_index",
        }
        assert expected.issubset(names)
    finally:
        db.close()


def test_window_heartbeat_merging(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    try:
        id1 = db.upsert_window_heartbeat(
            timestamp="2026-12-18T10:00:00+00:00",
            process_name="code.exe",
            app_name="VS Code",
            window_title="db.py - worktrace",
            category="coding",
            heartbeat_gap_sec=30.0,
        )
        # Same window within gap -> should merge
        id2 = db.upsert_window_heartbeat(
            timestamp="2026-12-18T10:00:15+00:00",
            process_name="code.exe",
            app_name="VS Code",
            window_title="db.py - worktrace",
            category="coding",
            heartbeat_gap_sec=30.0,
        )
        assert id1 == id2

        # Gap exceeded -> new row
        id3 = db.upsert_window_heartbeat(
            timestamp="2026-12-18T10:02:00+00:00",
            process_name="code.exe",
            app_name="VS Code",
            window_title="db.py - worktrace",
            category="coding",
            heartbeat_gap_sec=30.0,
        )
        assert id3 != id1

        # Different title -> new row
        id4 = db.upsert_window_heartbeat(
            timestamp="2026-12-18T10:02:10+00:00",
            process_name="chrome.exe",
            app_name="Chrome",
            window_title="FastAPI Docs",
            url="https://fastapi.tiangolo.com",
            category="browser",
            heartbeat_gap_sec=30.0,
        )
        assert id4 != id3

        events = db.query_window_events()
        assert len(events) == 3
        merged = [e for e in events if e["id"] == id1][0]
        assert merged["duration_sec"] == 15.0
        assert merged["ended_at"] == "2026-12-18T10:00:15+00:00"
    finally:
        db.close()


def test_clipboard_im_and_git_dedup(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    try:
        c1 = db.insert_clipboard_event(
            "2026-12-18T10:00:00+00:00", "code.exe", "editor", "hello world"
        )
        c2 = db.insert_clipboard_event(
            "2026-12-18T10:01:00+00:00", "code.exe", "editor", "hello world"
        )
        c3 = db.insert_clipboard_event(
            "2026-12-18T10:02:00+00:00", "code.exe", "editor", "different text"
        )
        assert c1 is not None
        assert c2 is None
        assert c3 is not None

        im1 = db.insert_im_activity(
            timestamp="2026-12-18T10:05:00+00:00",
            platform="feishu",
            category="group_chat",
            peer_or_channel="后端架构群",
            summary_text="讨论 WorkTrace 存储层设计",
            external_id="msg-001",
        )
        im2 = db.insert_im_activity(
            timestamp="2026-12-18T10:05:00+00:00",
            platform="feishu",
            category="group_chat",
            peer_or_channel="后端架构群",
            summary_text="讨论 WorkTrace 存储层设计",
            external_id="msg-001",
        )
        assert im1 is not None
        assert im2 is None

        g1 = db.insert_git_or_file_event(
            timestamp="2026-12-18T10:10:00+00:00",
            event_type="git_commit",
            repo_or_root="worktrace",
            branch="master",
            commit_hash="abc1234",
            author="dev",
            title_or_path="feat: init storage",
        )
        g2 = db.insert_git_or_file_event(
            timestamp="2026-12-18T10:10:00+00:00",
            event_type="git_commit",
            repo_or_root="worktrace",
            branch="master",
            commit_hash="abc1234",
            author="dev",
            title_or_path="feat: init storage",
        )
        assert g1 is not None
        assert g2 is None
    finally:
        db.close()


def test_ai_sessions_turns_and_cjk_search(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    try:
        sid = db.upsert_ai_session(
            tool="agy",
            external_id="conv-1",
            title="WorkTrace 数据库设计",
            workspace_path=r"c:\repo\worktrace",
            started_at="2026-12-18T09:00:00+00:00",
            updated_at="2026-12-18T09:30:00+00:00",
            source_file="transcript.jsonl",
            file_mtime=1700000000.5,
        )
        assert db.get_ai_session_mtime("transcript.jsonl") == 1700000000.5
        assert db.get_ai_session_mtime("missing.jsonl") is None

        db.replace_ai_turns(
            sid,
            [
                {
                    "turn_index": 0,
                    "timestamp": "2026-12-18T09:05:00+00:00",
                    "user_prompt": "请帮我生成本周工作周报汇总",
                    "assistant_reply": "已完成 SQLite WAL 与 FTS5 中文检索引擎实现。",
                    "model": "gemini-2.5-pro",
                }
            ],
        )

        db.insert_ocr_record(
            captured_at="2026-12-18T11:00:00+00:00",
            process_name="Feishu.exe",
            window_title="飞书 - 项目同步",
            ocr_text="本周五前完成 MCP Server 联调",
            capture_method="uia_semantic",
        )
        db.insert_input_buffer(
            started_at="2026-12-18T11:05:00+00:00",
            ended_at="2026-12-18T11:05:20+00:00",
            process_name="code.exe",
            window_title="README.md",
            text_content="Added FastAPI endpoint for timeline",
        )
        db.insert_work_card(
            date="2026-12-18",
            start_time="09:00",
            end_time="11:30",
            title="核心存储层开发",
            category="coding",
            project="worktrace",
            summary="完成配置、隐私网关与全文检索",
            key_outputs=["config.py", "db.py"],
        )

        # Chinese substring search
        zh_hits = db.search("周报")
        assert len(zh_hits) == 1
        assert zh_hits[0]["source_type"] == "ai_session"

        zh_hits2 = db.search("联调")
        assert len(zh_hits2) == 1
        assert zh_hits2[0]["source_type"] == "screen_ocr"

        # English FTS5 search + source filtering
        en_hits = db.search("FastAPI", sources=["input_buffer"])
        assert len(en_hits) == 1
        assert en_hits[0]["source_type"] == "input_buffer"

        sessions = db.query_ai_sessions(tool="agy", query="中文检索")
        assert len(sessions) == 1
        assert len(sessions[0]["turns"]) == 1
    finally:
        db.close()


def test_stats_delete_range_and_retention_cleanup(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    try:
        old_ts = (datetime.now(timezone.utc) - timedelta(days=45)).isoformat()
        recent_ts = datetime.now(timezone.utc).isoformat()

        db.insert_ocr_record(old_ts, "notepad.exe", "old", "old secret note")
        db.insert_ocr_record(recent_ts, "notepad.exe", "new", "recent work note")
        db.insert_work_card(
            date="2026-12-18",
            title="保留的工作卡片",
            summary="should remain after raw cleanup",
        )

        stats = db.get_stats()
        assert stats["tables"]["screen_ocr_records"] == 2
        assert stats["tables"]["work_cards"] == 1
        assert stats["db_size_bytes"] > 0

        # Cleanup raw data older than 30 days
        cleaned = db.cleanup_old_raw_data(30)
        assert cleaned["screen_ocr_records"] == 1
        assert db.search("old secret note") == []
        assert len(db.search("recent work note")) == 1
        # Work cards are preserved by raw cleanup
        assert len(db.query_work_cards()) == 1

        # Explicit delete_range removes targeted records and search index entries
        deleted = db.delete_range("2026-01-01T00:00:00", "2099-12-31T23:59:59")
        assert deleted["screen_ocr_records"] == 1
        assert deleted["work_cards"] == 1
        assert db.search("recent work note") == []
    finally:
        db.close()
