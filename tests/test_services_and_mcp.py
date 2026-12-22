"""Tests for WorkAggregator, daily Markdown memories, LLMSummarizer, and MCPServer."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from worktrace.config import AppConfig, LLMConfig
from worktrace.mcp_server import create_mcp_server
from worktrace.services.aggregator import WorkAggregator
from worktrace.services.llm_summarizer import LLMSummarizer
from worktrace.storage.db import WorkTraceDB


def _seed_sample_data(db: WorkTraceDB, day: str = "2026-12-18") -> None:
    tz = datetime.now().astimezone().tzinfo
    offset = datetime.now().astimezone().strftime("%z")
    tz_suffix = f"{offset[:3]}:{offset[3:]}" if len(offset) == 5 else "+08:00"

    # 1. Window events (active + AFK)
    db.upsert_window_heartbeat(
        timestamp=f"{day}T09:00:00{tz_suffix}",
        process_name="Code.exe",
        app_name="VS Code",
        window_title="aggregator.py - worktrace",
        category="coding",
        is_afk=False,
        project_hint="worktrace",
    )
    db.upsert_window_heartbeat(
        timestamp=f"{day}T09:00:25{tz_suffix}",
        process_name="Code.exe",
        app_name="VS Code",
        window_title="aggregator.py - worktrace",
        category="coding",
        is_afk=False,
        project_hint="worktrace",
    )
    db.upsert_window_heartbeat(
        timestamp=f"{day}T10:00:00{tz_suffix}",
        process_name="msedge.exe",
        app_name="Microsoft Edge",
        window_title="MCP Docs - docs.example.com",
        url="https://docs.example.com/mcp/spec",
        category="browser",
        is_afk=False,
        project_hint="worktrace",
    )
    db.upsert_window_heartbeat(
        timestamp=f"{day}T10:00:15{tz_suffix}",
        process_name="msedge.exe",
        app_name="Microsoft Edge",
        window_title="MCP Docs - docs.example.com",
        url="https://docs.example.com/mcp/spec",
        category="browser",
        is_afk=False,
        project_hint="worktrace",
    )
    db.upsert_window_heartbeat(
        timestamp=f"{day}T12:00:00{tz_suffix}",
        process_name="LockApp.exe",
        app_name="LockScreen",
        window_title="AFK",
        category="afk",
        is_afk=True,
    )
    db.upsert_window_heartbeat(
        timestamp=f"{day}T12:00:20{tz_suffix}",
        process_name="LockApp.exe",
        app_name="LockScreen",
        window_title="AFK",
        category="afk",
        is_afk=True,
    )

    # 2. OCR, input buffer, clipboard (including duplicate OCR for dedup check)
    db.insert_ocr_record(
        captured_at=f"{day}T09:10:00{tz_suffix}",
        process_name="Code.exe",
        window_title="aggregator.py",
        ocr_text="class WorkAggregator: def get_work_summary",
        capture_method="uia_semantic",
    )
    db.insert_ocr_record(
        captured_at=f"{day}T09:11:00{tz_suffix}",
        process_name="Code.exe",
        window_title="aggregator.py",
        ocr_text="class WorkAggregator: def get_work_summary",
        capture_method="uia_semantic",
    )
    db.insert_input_buffer(
        started_at=f"{day}T09:15:00{tz_suffix}",
        ended_at=f"{day}T09:15:08{tz_suffix}",
        process_name="Code.exe",
        window_title="aggregator.py",
        text_content="Implementing daily report markdown renderer",
    )
    db.insert_clipboard_event(
        captured_at=f"{day}T09:20:00{tz_suffix}",
        process_name="Code.exe",
        window_title="aggregator.py",
        content="https://docs.example.com/mcp/spec",
    )

    # 3. AI session + turns
    sess_id = db.upsert_ai_session(
        tool="codex",
        external_id="sess-001",
        title="Build WorkTrace Aggregator",
        workspace_path="D:/repos/worktrace",
        started_at=f"{day}T09:30:00{tz_suffix}",
        updated_at=f"{day}T09:45:00{tz_suffix}",
    )
    db.replace_ai_turns(
        sess_id,
        [
            {
                "turn_index": 0,
                "timestamp": f"{day}T09:30:00{tz_suffix}",
                "user_prompt": "Implement WorkAggregator and daily memory writer",
                "assistant_reply": "Created WorkAggregator with summary, timeline, and memory writer.",
                "model": "gpt-5",
            }
        ],
    )

    # 4. IM & Mail activities
    db.insert_im_activity(
        timestamp=f"{day}T11:00:00{tz_suffix}",
        platform="feishu",
        source_mode="local_uia",
        category="group_chat",
        peer_or_channel="研发核心群",
        summary_text="同步 MCP Server 接口联调进度",
        direction="mixed",
        external_id="im-1",
    )
    db.insert_im_activity(
        timestamp=f"{day}T11:30:00{tz_suffix}",
        platform="imap",
        source_mode="imap",
        category="mail",
        peer_or_channel="pm@example.com",
        summary_text="周报需求确认与上线排期",
        direction="inbound",
        external_id="mail-1",
    )

    # 5. Git commit & workspace file events
    db.insert_git_or_file_event(
        timestamp=f"{day}T14:00:00{tz_suffix}",
        event_type="git_commit",
        repo_or_root="D:/repos/worktrace",
        branch="main",
        commit_hash="abc1234567890",
        author="dev",
        title_or_path="feat: add WorkAggregator and MCP server",
        detail="3 files changed",
    )
    db.insert_git_or_file_event(
        timestamp=f"{day}T13:50:00{tz_suffix}",
        event_type="file_modify",
        repo_or_root="D:/repos/worktrace",
        title_or_path="worktrace/services/aggregator.py",
    )
    db.insert_git_or_file_event(
        timestamp=f"{day}T13:55:00{tz_suffix}",
        event_type="file_modify",
        repo_or_root="D:/repos/worktrace",
        title_or_path="worktrace/services/aggregator.py",
    )

    # 6. Pre-existing work card
    db.insert_work_card(
        date=day,
        start_time="09:00",
        end_time="10:30",
        title="完成聚合服务核心逻辑",
        category="coding",
        project="worktrace",
        summary="实现了 WorkAggregator 与日报草稿生成。",
        key_outputs=["aggregator.py", "daily memory"],
        generated_by="rule",
    )


def test_aggregator_summary_report_timeline_and_memory(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    day = "2026-12-18"
    _seed_sample_data(db, day=day)

    agg = WorkAggregator(db, data_dir=tmp_path)

    # Summary without raw details
    summary = agg.get_work_summary(day, day, include_raw_details=False)
    assert summary["total_active_sec"] == pytest.approx(40.0)
    assert summary["total_afk_sec"] == pytest.approx(20.0)
    assert summary["top_apps"][0]["app_name"] == "VS Code"
    assert summary["top_domains"][0]["domain"] == "docs.example.com"
    assert summary["top_projects"][0]["project"] == "worktrace"
    assert len(summary["work_cards"]) == 1
    assert len(summary["ai_sessions"]) == 1
    assert summary["ai_sessions"][0]["tool"] == "codex"
    assert summary["im_activities"]["total"] == 2
    assert "feishu" in summary["im_activities"]["by_platform"]
    assert len(summary["git_commits"]) == 1
    assert summary["top_modified_files"][0]["event_count"] == 2
    assert "raw_details" not in summary

    # Summary with raw details (deduplicated OCR)
    raw_summary = agg.get_work_summary(day, day, include_raw_details=True)
    assert len(raw_summary["raw_details"]["ocr_snippets"]) == 1
    assert len(raw_summary["raw_details"]["input_buffers"]) == 1
    assert len(raw_summary["raw_details"]["clipboard_items"]) == 1

    # Daily report context
    daily_ctx = agg.generate_report_context(report_type="daily", date=day, style="concise")
    assert daily_ctx["start_date"] == day
    assert daily_ctx["end_date"] == day
    assert "# 日报 (2026-12-18)" in daily_ctx["markdown_draft"]
    assert "## 核心产出 / 代码与研发" in daily_ctx["markdown_draft"]
    assert "## AI 协作任务" in daily_ctx["markdown_draft"]
    assert "## 飞书沟通与邮件" in daily_ctx["markdown_draft"]
    assert "## 应用与时间分布" in daily_ctx["markdown_draft"]
    assert "## 工作事件卡片" in daily_ctx["markdown_draft"]
    assert "formatting_guidelines" in daily_ctx

    # Weekly report context (2026-12-18 is Friday -> Monday 2026-12-14 .. Sunday 2026-12-20)
    weekly_ctx = agg.generate_report_context(report_type="weekly", date=day, style="detailed")
    assert weekly_ctx["start_date"] == "2026-12-14"
    assert weekly_ctx["end_date"] == "2026-12-20"
    assert "# 周报 (2026-12-14 ~ 2026-12-20)" in weekly_ctx["markdown_draft"]

    # Timeline (session vs raw, newest-first with rich detail fields)
    session_tl = agg.get_timeline(day, granularity="session", limit=100)
    raw_tl = agg.get_timeline(day, granularity="raw", limit=100)
    assert len(raw_tl) > len(session_tl)
    timestamps = [item["timestamp"] for item in raw_tl]
    assert timestamps == sorted(timestamps, reverse=True)
    assert all("full_detail" in item and "meta" in item for item in raw_tl)
    assert "duration_formatted" in summary["top_apps"][0]

    # Daily Markdown memory
    mem_path = agg.write_daily_memory(day)
    assert mem_path == tmp_path / "memories" / f"{day}.md"
    assert mem_path.exists()
    mem_text = mem_path.read_text(encoding="utf-8")
    assert f"# WorkTrace Memory: {day}" in mem_text
    assert "Build WorkTrace Aggregator" in mem_text
    assert "研发核心群" in mem_text

    db.close()


def test_llm_summarizer_disabled_and_mocked_work_cards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    day = "2026-12-18"
    _seed_sample_data(db, day=day)
    agg = WorkAggregator(db, data_dir=tmp_path)

    # 1. Disabled fallback
    cfg = AppConfig(llm=LLMConfig(enabled=False))
    summarizer = LLMSummarizer(cfg, db, agg)
    conn_res = summarizer.test_connection()
    assert conn_res["ok"] is False
    assert conn_res["status"] == "disabled"

    gen_res = summarizer.generate_work_cards(day)
    assert gen_res["ok"] is False
    assert gen_res["skipped"] is True
    assert gen_res["cards_created"] == 0

    # 2. Missing API key on remote URL
    summarizer.update_config(
        AppConfig(llm=LLMConfig(enabled=True, base_url="https://api.openai.com/v1", api_key=""))
    )
    assert summarizer.test_connection()["status"] == "missing_api_key"

    # 3. Mocked OpenAI-compatible HTTP client
    class _FakeResponse:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return self._payload

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def post(self, url: str, headers: dict[str, str], json: dict[str, Any]) -> _FakeResponse:
            if json.get("max_tokens") == 5:
                return _FakeResponse({"choices": [{"message": {"content": "OK"}}]})
            cards_json = [
                {
                    "title": "MCP Server 与聚合器开发",
                    "start_time": "09:00",
                    "end_time": "14:00",
                    "category": "coding",
                    "project": "worktrace",
                    "summary": "完成聚合服务、每日 Markdown 记忆与 MCP 服务开发。",
                    "key_outputs": ["WorkAggregator", "MCPServer"],
                }
            ]
            fenced = f"```json\n{__import__('json').dumps(cards_json, ensure_ascii=False)}\n```"
            return _FakeResponse({"choices": [{"message": {"content": fenced}}]})

    monkeypatch.setattr(httpx, "Client", _FakeClient)

    summarizer.update_config(
        AppConfig(
            llm=LLMConfig(
                enabled=True,
                base_url="https://api.deepseek.com/v1",
                api_key="sk-test-123",
                model="deepseek-chat",
            )
        )
    )
    ok_conn = summarizer.test_connection()
    assert ok_conn["ok"] is True
    assert ok_conn["reply"] == "OK"

    card_res = summarizer.generate_work_cards(day, force_regenerate=True)
    assert card_res["ok"] is True
    assert card_res["cards_created"] == 1
    assert Path(card_res["memory_path"]).exists()

    stored_cards = db.query_work_cards(start_date=day, end_date=day)
    assert any(c["generated_by"] == "llm:deepseek-chat" for c in stored_cards)

    db.close()


def test_mcp_server_tools_and_prompts(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    day = "2026-12-18"
    _seed_sample_data(db, day=day)
    cfg = AppConfig(watched_dirs=["D:/repos/worktrace"])

    server = create_mcp_server(
        db=db,
        config=cfg,
        status_provider=lambda: {"window": {"running": True, "enabled": True}},
    )

    async def _run_checks() -> None:
        tools = await server.list_tools()
        tool_names = {t.name for t in tools}
        assert tool_names == {
            "get_work_cards",
            "find_related_work",
            "get_record_detail",
            "get_work_summary",
            "generate_report_context",
            "get_saved_reports",
            "search_activities",
            "get_ai_sessions",
            "get_im_and_mail_records",
            "get_timeline",
            "get_collector_status",
        }

        prompts = await server.list_prompts()
        prompt_names = {p.name for p in prompts}
        assert prompt_names == {"daily_report", "weekly_report"}

        # 1. get_work_summary
        res1 = await server.call_tool("get_work_summary", {"start_date": day, "end_date": day})
        assert not res1.is_error
        data1 = json.loads(res1.content[0].text)
        assert data1["top_apps"][0]["app_name"] == "VS Code"

        # 2. generate_report_context
        res2 = await server.call_tool(
            "generate_report_context", {"report_type": "daily", "date": day}
        )
        data2 = json.loads(res2.content[0].text)
        assert "# 日报" in data2["markdown_draft"]

        # 3. search_activities (CJK)
        res3 = await server.call_tool("search_activities", {"query": "联调进度"})
        data3 = json.loads(res3.content[0].text)
        assert data3["count"] >= 1

        # 4. get_ai_sessions
        res4 = await server.call_tool(
            "get_ai_sessions", {"start_date": day, "end_date": day, "tool": "codex"}
        )
        data4 = json.loads(res4.content[0].text)
        assert data4["count"] == 1
        assert data4["sessions"][0]["title"] == "Build WorkTrace Aggregator"

        # 5. get_im_and_mail_records
        res5 = await server.call_tool(
            "get_im_and_mail_records", {"start_date": day, "end_date": day, "platform": "feishu"}
        )
        data5 = json.loads(res5.content[0].text)
        assert data5["count"] == 1

        # 6. get_timeline
        res6 = await server.call_tool("get_timeline", {"date": day, "granularity": "session"})
        data6 = json.loads(res6.content[0].text)
        assert data6["count"] >= 3

        # 7. get_collector_status
        res7 = await server.call_tool("get_collector_status", {})
        data7 = json.loads(res7.content[0].text)
        assert data7["collectors"]["window"]["running"] is True
        assert "db_stats" in data7

        # Prompts
        p1 = await server.get_prompt("daily_report", {"date": day})
        assert day in p1.messages[0].content.text
        p2 = await server.get_prompt("weekly_report", {"end_date": day})
        assert day in p2.messages[0].content.text

    asyncio.run(_run_checks())

    # Streamable HTTP ASGI app mount check
    http_app = server.streamable_http_app()
    assert http_app is not None

    db.close()
