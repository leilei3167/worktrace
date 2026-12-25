"""Tests for split daily/weekly report actions, separate prompts, and weekly reference metadata."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from worktrace.config import AppConfig, LLMConfig, load_config, save_config
from worktrace.mcp_server import create_mcp_server
from worktrace.services.aggregator import WorkAggregator
from worktrace.services.llm_summarizer import LLMSummarizer
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


def _make_llm_cfg(**overrides) -> AppConfig:
    params = dict(
        enabled=True,
        base_url="https://api.example.com/v1",
        api_key="test-key-placeholder",
        model="mock-model",
    )
    params.update(overrides)
    return AppConfig(llm=LLMConfig(**params))


def test_weekly_report_prompt_config_roundtrip(tmp_path: Path) -> None:
    cfg = AppConfig()
    assert cfg.llm.weekly_report_prompt == ""

    cfg.llm.report_prompt = "日报格式"
    cfg.llm.weekly_report_prompt = "周报格式"
    save_config(cfg, tmp_path)

    loaded = load_config(tmp_path)
    assert loaded.llm.report_prompt == "日报格式"
    assert loaded.llm.weekly_report_prompt == "周报格式"


def test_llm_summarizer_split_prompts_and_weekly_reference_metadata(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    agg = WorkAggregator(db, data_dir=tmp_path)

    # Seed two saved daily reports in week 2026-12-21 ~ 2026-12-27
    db.insert_saved_report(
        report_type="daily",
        report_date="2026-12-22",
        start_date="2026-12-22",
        end_date="2026-12-22",
        markdown="# 周二日报\n完成接口联调",
        source="auto_scheduled",
    )
    db.insert_saved_report(
        report_type="daily",
        report_date="2026-12-24",
        start_date="2026-12-24",
        end_date="2026-12-24",
        markdown="# 周四日报\n完成前端重构",
        source="manual",
    )
    # Duplicate lower-priority auto report on 2026-12-24
    db.insert_saved_report(
        report_type="daily",
        report_date="2026-12-24",
        start_date="2026-12-24",
        end_date="2026-12-24",
        markdown="# 周四自动日报\n低优先级",
        source="auto_scheduled",
    )

    # Both prompts configured: daily uses report_prompt, weekly uses weekly_report_prompt
    cfg_both = _make_llm_cfg(report_prompt="日报格式", weekly_report_prompt="周报格式")
    s_both = LLMSummarizer(cfg_both, db, agg)

    daily_req = s_both._prepare_report_request(report_type="daily", date="2026-12-25")
    assert daily_req["effective_prompt"] == "日报格式"
    assert daily_req["referenced_daily_dates"] == []
    assert daily_req["referenced_daily_count"] == 0

    weekly_req = s_both._prepare_report_request(report_type="weekly", date="2026-12-25")
    assert weekly_req["effective_prompt"] == "周报格式"
    assert weekly_req["referenced_daily_dates"] == ["2026-12-22", "2026-12-24"]
    assert weekly_req["referenced_daily_count"] == 2
    assert "saved_daily_reports" in weekly_req["user_content"]
    assert "saved_daily_reports" in weekly_req["system_prompt"]

    # Fallback: weekly_report_prompt empty -> falls back to report_prompt
    cfg_fallback = _make_llm_cfg(report_prompt="通用格式", weekly_report_prompt="")
    s_fallback = LLMSummarizer(cfg_fallback, db, agg)
    weekly_fb = s_fallback._prepare_report_request(report_type="weekly", date="2026-12-25")
    assert weekly_fb["effective_prompt"] == "通用格式"

    # Per-request custom_prompt overrides both
    weekly_override = s_both._prepare_report_request(
        report_type="weekly", date="2026-12-25", custom_prompt="临时周报要求"
    )
    assert weekly_override["effective_prompt"] == "临时周报要求"

    # generate_report returns referenced_daily_dates & referenced_daily_count
    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"choices": [{"message": {"content": "# 本周周报\n汇总完成"}}]}

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            return _FakeResp()

    with patch("worktrace.services.llm_summarizer.httpx.Client", _FakeClient):
        gen_res = s_both.generate_report(report_type="weekly", date="2026-12-25")
    assert gen_res["ok"] is True
    assert gen_res["referenced_daily_dates"] == ["2026-12-22", "2026-12-24"]
    assert gen_res["referenced_daily_count"] == 2

    # stream_report keeps exactly 2 stage events before delta and includes reference metadata
    class _FakeStreamResp:
        headers = {"content-type": "text/event-stream"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"# 流式周报"}}]}'
            yield "data: [DONE]"

    class _FakeStreamClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            return _FakeStreamResp()

    with patch("worktrace.services.llm_summarizer.httpx.Client", _FakeStreamClient):
        events = list(s_both.stream_report(report_type="weekly", date="2026-12-25"))

    assert [e["type"] for e in events] == ["stage", "stage", "delta", "done"]
    stage2 = events[1]
    assert stage2["referenced_daily_count"] == 2
    assert stage2["referenced_daily_dates"] == ["2026-12-22", "2026-12-24"]
    assert "2 份日报" in stage2["message"]
    assert "12-22" in stage2["message"] and "12-24" in stage2["message"]

    done_ev = events[-1]
    assert done_ev["referenced_daily_count"] == 2
    assert done_ev["referenced_daily_dates"] == ["2026-12-22", "2026-12-24"]

    db.close()


def test_rest_api_and_mcp_split_report_prompts(tmp_path: Path) -> None:
    cfg = _make_llm_cfg(report_prompt="日报模板A", weekly_report_prompt="周报模板B")
    save_config(cfg, tmp_path)
    app = create_app(data_dir=tmp_path, start_collectors=False)

    with TestClient(app) as client:
        status = client.get("/api/status").json()
        assert status["report_prompt"] == "日报模板A"
        assert status["weekly_report_prompt"] == "周报模板B"

        rep_daily = client.get("/api/report?report_type=daily&date=2026-12-25").json()
        assert rep_daily["report_prompt"] == "日报模板A"
        assert rep_daily["weekly_report_prompt"] == "周报模板B"
        assert rep_daily["user_report_prompt"] == "日报模板A"

        rep_weekly = client.get("/api/report?report_type=weekly&date=2026-12-25").json()
        assert rep_weekly["report_prompt"] == "日报模板A"
        assert rep_weekly["weekly_report_prompt"] == "周报模板B"
        assert rep_weekly["user_report_prompt"] == "周报模板B"

        # save_prompt with weekly updates only weekly_report_prompt
        class _FakeResp:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {"choices": [{"message": {"content": "# 周报"}}]}

        class _FakeClient:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def post(self, url, headers=None, json=None):
                return _FakeResp()

        with patch("worktrace.services.llm_summarizer.httpx.Client", _FakeClient):
            client.post(
                "/api/report/generate-llm",
                json={
                    "report_type": "weekly",
                    "date": "2026-12-25",
                    "custom_prompt": "新周报模板C",
                    "save_prompt": True,
                },
            )
        assert app.state.manager.config.llm.report_prompt == "日报模板A"
        assert app.state.manager.config.llm.weekly_report_prompt == "新周报模板C"

        # save_prompt with daily updates only report_prompt (stream endpoint)
        class _FakeStreamResp:
            headers = {"content-type": "text/event-stream"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self) -> None:
                return None

            def iter_lines(self):
                yield 'data: {"choices":[{"delta":{"content":"# 日报"}}]}'
                yield "data: [DONE]"

        class _FakeStreamClient:
            def __init__(self, *args, **kwargs) -> None:
                pass

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def stream(self, method, url, headers=None, json=None):
                return _FakeStreamResp()

        with patch("worktrace.services.llm_summarizer.httpx.Client", _FakeStreamClient):
            resp = client.post(
                "/api/report/generate-llm-stream",
                json={
                    "report_type": "daily",
                    "date": "2026-12-25",
                    "custom_prompt": "新日报模板D",
                    "save_prompt": True,
                },
            )
        assert resp.status_code == 200
        assert app.state.manager.config.llm.report_prompt == "新日报模板D"
        assert app.state.manager.config.llm.weekly_report_prompt == "新周报模板C"

    # MCP generate_report_context uses weekly_report_prompt and falls back to report_prompt
    db = WorkTraceDB(tmp_path / "mcp.db")
    cfg_state = {"cfg": _make_llm_cfg(report_prompt="MCP日报", weekly_report_prompt="MCP周报")}
    mcp_srv = create_mcp_server(db=db, config=cfg_state["cfg"], config_provider=lambda: cfg_state["cfg"])

    async def _run() -> None:
        r_d = await mcp_srv.call_tool("generate_report_context", {"report_type": "daily", "date": "2026-12-25"})
        assert json.loads(r_d.content[0].text)["user_report_prompt"] == "MCP日报"

        r_w = await mcp_srv.call_tool("generate_report_context", {"report_type": "weekly", "date": "2026-12-25"})
        assert json.loads(r_w.content[0].text)["user_report_prompt"] == "MCP周报"

        cfg_state["cfg"] = _make_llm_cfg(report_prompt="MCP通用", weekly_report_prompt="")
        r_w_fb = await mcp_srv.call_tool("generate_report_context", {"report_type": "weekly", "date": "2026-12-25"})
        assert json.loads(r_w_fb.content[0].text)["user_report_prompt"] == "MCP通用"

    asyncio.run(_run())
    db.close()


def test_report_ui_separates_daily_weekly_actions_and_prompts() -> None:
    root = Path(__file__).resolve().parent.parent
    html = (root / "worktrace" / "web" / "static" / "index.html").read_text(encoding="utf-8")

    assert 'id="btn-rep-generate-daily"' in html
    assert 'id="btn-rep-generate-weekly"' in html
    assert "使用 LLM 生成日报 / 周报" not in html
    assert 'id="rep-scope-bar"' in html
    assert 'id="rep-prompt-tabs"' in html
    assert 'data-prompt-type="daily"' in html
    assert 'data-prompt-type="weekly"' in html
    assert 'id="cfg-llm-weekly-report-prompt"' in html
