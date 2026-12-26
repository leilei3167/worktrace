"""Tests for WorkTrace v0.1.9: user-first report prompts and agent-optimized MCP suite."""

from __future__ import annotations

import asyncio
import json
from datetime import date as date_cls
from datetime import datetime, timedelta
from pathlib import Path

import worktrace
from worktrace.config import AppConfig, LLMConfig
from worktrace.mcp_server import (
    _resolve_date_input,
    _resolve_date_range,
    create_mcp_server,
)
from worktrace.services.aggregator import WorkAggregator
from worktrace.services.llm_summarizer import LLMSummarizer
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


def _seed_v019_data(db: WorkTraceDB, today: date_cls) -> dict[str, int]:
    day_today = today.isoformat()
    day_yesterday = (today - timedelta(days=1)).isoformat()
    day_before = (today - timedelta(days=2)).isoformat()

    # Work cards: AI + manual
    card_ai_id = db.insert_work_card(
        date=day_yesterday,
        start_time="10:00",
        end_time="11:30",
        title="AuthSDK 登录接口联调",
        category="coding",
        project="AuthSDK",
        summary="完成 OAuth2 回调验证与单测覆盖，这是一个非常长的详细说明。" + ("细节" * 180),
        key_outputs=["新增 login_callback()", "补充 6 条单测"],
        generated_by="llm:gpt-4o-mini",
    )
    card_manual_id = db.insert_work_card(
        date=day_yesterday,
        start_time="14:00",
        end_time="14:30",
        title="架构评审会议",
        category="meeting",
        project="AuthSDK",
        summary="确认网关鉴权方案与上线排期",
        key_outputs=["确定下周二灰度"],
        generated_by="manual",
    )
    db.insert_work_card(
        date=day_today,
        start_time="09:00",
        end_time="10:00",
        title="文档整理",
        category="other",
        project="Docs",
        summary="整理接入说明文档",
        key_outputs=["README 更新"],
        generated_by="llm:gpt-4o-mini",
    )

    # AI session with 16 turns; turn #15 (index 14) matches our topic query
    turns = []
    for idx in range(16):
        if idx == 14:
            prompt = "帮我设计 AuthSDK 登录令牌刷新方案，并附上迁移路径"
            reply = (
                "建议采用双令牌机制（access_token + refresh_token）。"
                + ("完整方案步骤说明。" * 80)
            )
        else:
            prompt = f"常规开发问题 #{idx}"
            reply = f"常规答复 #{idx}"
        turns.append(
            {
                "turn_index": idx,
                "timestamp": f"{day_before}T15:{idx:02d}:00+08:00",
                "user_prompt": prompt,
                "assistant_reply": reply,
                "model": "gpt-4o-mini",
            }
        )
    sess_id = db.upsert_ai_session(
        tool="codex",
        external_id="v019-sess-1",
        title="AuthSDK Architecture Discussion",
        workspace_path="D:/repos/auth-sdk",
        started_at=f"{day_before}T15:00:00+08:00",
        updated_at=f"{day_before}T15:20:00+08:00",
        source_file="D:/logs/codex/sess-1.jsonl",
        file_mtime=12345.0,
    )
    db.replace_ai_turns(sess_id, turns)
    sess_detail = db.get_item_detail("ai_session", sess_id)
    assert sess_detail is not None
    turn_15_id = int(sess_detail["turns"][14]["id"])

    # Git commit & file event
    db.insert_git_or_file_event(
        timestamp=f"{day_before}T16:10:00+08:00",
        event_type="git_commit",
        repo_or_root="D:/repos/auth-sdk",
        branch="feat/login",
        commit_hash="abc1234567",
        author="dev",
        title_or_path="feat: add AuthSDK 登录 token refresh",
        detail="Updated token validator",
    )

    # Window events with URL (two rows to verify grouping by (url or window_title, project_hint))
    with db._write_lock:
        conn = db._get_conn()
        for offset in (0, 5):
            conn.execute(
                """
                INSERT INTO window_events (
                    started_at, ended_at, duration_sec, process_name, app_name,
                    window_title, url, category, is_afk, project_hint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f"{day_before}T14:{offset:02d}:00+08:00",
                    f"{day_before}T14:{offset + 3:02d}:00+08:00",
                    180.0,
                    "chrome.exe",
                    "Chrome",
                    "AuthSDK 登录设计文档",
                    "https://docs.example.com/auth-sdk/login",
                    "browser",
                    0,
                    "AuthSDK",
                ),
            )
        conn.commit()

    # IM activity
    db.insert_im_activity(
        timestamp=f"{day_yesterday}T11:45:00+08:00",
        platform="feishu",
        category="chat",
        peer_or_channel="Backend Team",
        summary_text="同步 AuthSDK 登录联调进度，等待测试回归",
        direction="outgoing",
    )

    # Clipboard hit with URL
    db.insert_clipboard_event(
        captured_at=f"{day_before}T14:30:00+08:00",
        process_name="chrome.exe",
        window_title="Browser",
        content="AuthSDK 参考链接 https://wiki.example.com/auth-refresh",
    )

    return {
        "card_ai_id": card_ai_id,
        "card_manual_id": card_manual_id,
        "sess_id": sess_id,
        "turn_15_id": turn_15_id,
    }


def test_version_is_019(tmp_path: Path) -> None:
    assert worktrace.__version__ == "0.2.5"
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    assert 'version = "0.2.5"' in pyproject.read_text(encoding="utf-8")
    app = create_app(data_dir=tmp_path, start_collectors=False)
    assert app.version == "0.2.5"


def test_llm_summarizer_3tier_report_prompt_priority(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    agg = WorkAggregator(db, data_dir=tmp_path)
    today = datetime.now().astimezone().date()
    day = today.isoformat()
    db.insert_work_card(
        date=day,
        start_time="09:00",
        end_time="10:00",
        title="手动重要事项",
        summary="关键输出",
        generated_by="manual",
    )

    # Tier 3: neither custom_prompt nor saved report_prompt
    cfg = AppConfig(llm=LLMConfig(enabled=True, base_url="http://localhost:11434/v1", report_prompt=""))
    summarizer = LLMSummarizer(cfg, db, agg)
    req_fallback = summarizer._prepare_report_request(report_type="daily", date=day)
    assert "核心产出与进展" not in req_fallback["system_prompt"]
    assert "时间分布概览" not in req_fallback["system_prompt"]
    assert "is_manual: true" in req_fallback["system_prompt"]
    assert "团队同步" in req_fallback["system_prompt"]

    # Tier 2: saved report_prompt
    cfg_saved = AppConfig(
        llm=LLMConfig(
            enabled=True,
            base_url="http://localhost:11434/v1",
            report_prompt="只输出三行：1.今日完成 2.明日计划 3.阻塞项",
        )
    )
    summarizer.update_config(cfg_saved)
    req_saved = summarizer._prepare_report_request(report_type="daily", date=day)
    assert "只输出三行：1.今日完成 2.明日计划 3.阻塞项" in req_saved["system_prompt"]
    assert "用户预设" in req_saved["system_prompt"]
    assert "严禁套用与用户要求冲突的固定模板" in req_saved["system_prompt"]

    # Tier 1: per-request custom_prompt overrides saved report_prompt
    req_custom = summarizer._prepare_report_request(
        report_type="daily",
        date=day,
        custom_prompt="用英文写两句极简总结",
    )
    assert "用英文写两句极简总结" in req_custom["system_prompt"]
    assert "最高优先级" in req_custom["system_prompt"]
    assert "只输出三行" not in req_custom["system_prompt"]
    db.close()


def test_mcp_report_context_hot_reload_and_fallback(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    today = datetime.now().astimezone().date()
    day = today.isoformat()
    state = {"cfg": AppConfig(llm=LLMConfig(report_prompt=""))}
    server = create_mcp_server(db=db, config_provider=lambda: state["cfg"])

    async def _run() -> None:
        # Empty prompt -> fallback mode
        res_empty = await server.call_tool(
            "generate_report_context", {"report_type": "daily", "date": day}
        )
        data_empty = json.loads(res_empty.content[0].text)
        assert data_empty["template_source"] == "none"
        assert data_empty["user_report_prompt"] == ""
        assert "# 日报" in data_empty["markdown_draft"]
        assert "最高优先级" in data_empty["instructions_for_agent"]
        assert "用户当前对话指令" in data_empty["formatting_guidelines"]

        # Hot-reload config_provider with custom template
        state["cfg"] = AppConfig(
            llm=LLMConfig(report_prompt="【我的专属模板】只列 DONE 和 TODO")
        )
        res_custom = await server.call_tool(
            "generate_report_context", {"report_type": "daily", "date": day}
        )
        data_custom = json.loads(res_custom.content[0].text)
        assert data_custom["template_source"] == "user_custom_prompt"
        assert data_custom["user_report_prompt"] == "【我的专属模板】只列 DONE 和 TODO"
        assert data_custom["markdown_draft"] == ""
        assert "最高优先级" in data_custom["instructions_for_agent"]

    asyncio.run(_run())
    db.close()


def test_mcp_dynamic_daily_and_weekly_prompts(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    state = {"cfg": AppConfig(llm=LLMConfig(report_prompt=""))}
    server = create_mcp_server(db=db, config_provider=lambda: state["cfg"])

    async def _run() -> None:
        p_daily_default = await server.get_prompt("daily_report", {"date": "today"})
        t1 = p_daily_default.messages[0].content.text
        assert "最高优先级" in t1
        assert "未预设固定模板" in t1

        state["cfg"] = AppConfig(
            llm=LLMConfig(report_prompt="固定格式：## 本日要点 / ## 风险")
        )
        p_daily_custom = await server.get_prompt("daily_report", {"date": "yesterday"})
        t2 = p_daily_custom.messages[0].content.text
        assert "固定格式：## 本日要点 / ## 风险" in t2
        assert "最高优先级" in t2

        p_weekly_custom = await server.get_prompt("weekly_report", {"end_date": "today"})
        t3 = p_weekly_custom.messages[0].content.text
        assert "固定格式：## 本日要点 / ## 风险" in t3
        assert "最高优先级" in t3

    asyncio.run(_run())
    db.close()


def test_relative_date_resolution() -> None:
    ref = date_cls(2026, 12, 16)  # Wednesday
    assert _resolve_date_input("today", today=ref) == "2026-12-16"
    assert _resolve_date_input("今天", today=ref) == "2026-12-16"
    assert _resolve_date_input("yesterday", today=ref) == "2026-12-15"
    assert _resolve_date_input("昨天", today=ref) == "2026-12-15"
    assert _resolve_date_input("前天", today=ref) == "2026-12-14"
    assert _resolve_date_input("大前天", today=ref) == "2026-12-13"
    assert _resolve_date_input("2d", today=ref) == "2026-12-14"
    assert _resolve_date_input("-7d", today=ref) == "2026-12-09"
    assert _resolve_date_input("this_week", today=ref) == "2026-12-14"
    assert _resolve_date_input("last_week", today=ref) == "2026-12-07"
    assert _resolve_date_input("2026-12-01", today=ref) == "2026-12-01"

    assert _resolve_date_range("7d", "", today=ref) == ("2026-12-09", "2026-12-16")
    assert _resolve_date_range("this_week", "", today=ref) == ("2026-12-14", "2026-12-20")
    assert _resolve_date_range("last_week", "", today=ref) == ("2026-12-07", "2026-12-13")
    assert _resolve_date_range("前天", "", today=ref) == ("2026-12-14", "2026-12-14")


def test_mcp_new_tools_and_upgrades(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    today = datetime.now().astimezone().date()
    ids = _seed_v019_data(db, today=today)
    server = create_mcp_server(db=db, config=AppConfig())

    async def _run() -> None:
        # 6. get_work_cards filtering & manual card preserved
        res_cards = await server.call_tool(
            "get_work_cards",
            {"start_date": "yesterday", "end_date": "yesterday", "project": "AuthSDK"},
        )
        cards_data = json.loads(res_cards.content[0].text)
        assert cards_data["count"] == 2
        assert any(c["is_manual"] is True and c["title"] == "架构评审会议" for c in cards_data["cards"])
        assert all("time_point" in c for c in cards_data["cards"])

        res_cards_q = await server.call_tool(
            "get_work_cards",
            {"start_date": "7d", "category": "meeting", "query": "评审"},
        )
        cards_q = json.loads(res_cards_q.content[0].text)
        assert cards_q["count"] == 1
        assert cards_q["cards"][0]["is_manual"] is True

        # 7. find_related_work cross-source lookup
        res_rel = await server.call_tool(
            "find_related_work", {"query": "AuthSDK 登录", "days": 14}
        )
        rel = json.loads(res_rel.content[0].text)
        assert len(rel["ai_matches"]) >= 1
        assert rel["ai_matches"][0]["turn_index"] == 14
        assert "D:/repos/auth-sdk" in rel["discovered_locations"]["workspace_paths"]
        assert "https://docs.example.com/auth-sdk/login" in rel["discovered_locations"]["urls"]
        assert "AuthSDK" in rel["discovered_locations"]["projects"]
        assert len(rel["work_cards"]) >= 1
        assert len(rel["git_and_files"]) >= 1
        assert len(rel["im_records"]) >= 1
        assert len(rel["windows"]) == 1  # grouped duplicate URL
        assert rel["windows"][0]["total_duration_sec"] == 360.0

        # 8. get_ai_sessions(query=...) prioritizes matching turn #15 instead of turns[:10]
        res_ai = await server.call_tool(
            "get_ai_sessions", {"start_date": "7d", "query": "双令牌"}
        )
        ai_data = json.loads(res_ai.content[0].text)
        assert ai_data["count"] == 1
        sess = ai_data["sessions"][0]
        assert sess["workspace_path"] == "D:/repos/auth-sdk"
        assert sess["source_file"] == "D:/logs/codex/sess-1.jsonl"
        assert sess["turns"][0]["turn_index"] == 14

        # 9. get_record_detail returns full untruncated ai_turn / work_card
        res_turn = await server.call_tool(
            "get_record_detail", {"source": "ai_turn", "id": ids["turn_15_id"]}
        )
        turn_data = json.loads(res_turn.content[0].text)
        assert turn_data["found"] is True
        assert len(turn_data["record"]["assistant_reply"]) > 500

        res_card = await server.call_tool(
            "get_record_detail", {"source": "work_card", "id": ids["card_ai_id"]}
        )
        card_data = json.loads(res_card.content[0].text)
        assert card_data["found"] is True
        assert len(card_data["record"]["summary"]) > 300

        # Missing record
        res_miss = await server.call_tool(
            "get_record_detail", {"source": "work_card", "id": 999999}
        )
        assert json.loads(res_miss.content[0].text)["found"] is False

        # 10. get_timeline filters by sources & caps full_detail with detail_hint
        res_tl = await server.call_tool(
            "get_timeline",
            {"date": "yesterday", "sources": ["work_card"], "granularity": "session"},
        )
        tl = json.loads(res_tl.content[0].text)
        assert tl["count"] == 2
        assert all(item["source"] == "work_card" for item in tl["items"])
        capped_items = [it for it in tl["items"] if it.get("detail_hint")]
        assert len(capped_items) >= 1
        assert len(capped_items[0]["full_detail"]) <= 300
        assert "get_record_detail" in capped_items[0]["detail_hint"]

    asyncio.run(_run())
    db.close()
