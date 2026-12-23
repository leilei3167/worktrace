"""Tests for WorkTrace v0.2.2: saved reports persistence, calendar history, auto daily report, and MCP get_saved_reports."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import worktrace
from worktrace.collectors.manager import CollectorManager, _parse_hhmm
from worktrace.config import AppConfig, LLMConfig
from worktrace.mcp_server import create_mcp_server
from worktrace.privacy import PrivacyGuard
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


def test_version_and_config_defaults(tmp_path: Path) -> None:
    assert worktrace.__version__ == "0.2.4"
    pyproject = (Path(__file__).resolve().parent.parent / "pyproject.toml").read_text(
        encoding="utf-8"
    )
    assert 'version = "0.2.4"' in pyproject

    app = create_app(data_dir=tmp_path, start_collectors=False)
    assert app.version == "0.2.4"

    cfg = AppConfig()
    assert cfg.llm.auto_daily_report_enabled is True
    assert cfg.llm.auto_daily_report_time == "20:00"


def test_db_saved_reports_crud_calendar_and_retention(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")

    # Insert auto & manual reports on same date, plus another day & a weekly report
    auto_id = db.insert_saved_report(
        report_type="daily",
        report_date="2026-12-14",
        start_date="2026-12-14",
        end_date="2026-12-14",
        markdown="# 自动日报\n完成了接口联调",
        source="auto_scheduled",
        style="concise",
        model="mock-model",
        prompt_used="p1",
    )
    manual_id = db.insert_saved_report(
        report_type="daily",
        report_date="2026-12-14",
        start_date="2026-12-14",
        end_date="2026-12-14",
        markdown="# 手动日报\n完成了核心模块重构与联调",
        source="manual",
        style="concise",
        model="mock-model",
        prompt_used="p2",
    )
    day2_id = db.insert_saved_report(
        report_type="daily",
        report_date="2026-12-15",
        start_date="2026-12-15",
        end_date="2026-12-15",
        markdown="# 自动日报 15\n编写单元测试",
        source="auto_scheduled",
    )
    weekly_id = db.insert_saved_report(
        report_type="weekly",
        report_date="2026-12-20",
        start_date="2026-12-14",
        end_date="2026-12-20",
        markdown="# 周报\n本周完成持久化与日历视图",
        source="manual",
    )

    assert db.has_saved_report_for_date("daily", "2026-12-14") is True
    assert db.has_saved_report_for_date("daily", "2026-12-16") is False

    # get_saved_report & get_item_detail aliases
    got = db.get_saved_report(manual_id)
    assert got is not None and got["source"] == "manual"
    detail1 = db.get_item_detail("saved_report", manual_id)
    detail2 = db.get_item_detail("report", manual_id)
    assert detail1 is not None and detail1["source_type"] == "saved_report"
    assert detail2 is not None and detail2["id"] == manual_id

    # FTS / CJK search index integration
    hits = db.search("核心模块重构", sources=["saved_report"])
    assert any(h["source_id"] == manual_id for h in hits)

    # query_saved_reports overlap and filtering
    only_manual_daily = db.query_saved_reports(report_type="daily", source="manual")
    assert [r["id"] for r in only_manual_daily] == [manual_id]

    overlap_weekly = db.query_saved_reports(start_date="2026-12-16", end_date="2026-12-18")
    assert [r["id"] for r in overlap_weekly] == [weekly_id]

    # get_best_daily_reports_in_range prefers manual over auto_scheduled, ordered ASC
    best = db.get_best_daily_reports_in_range("2026-12-14", "2026-12-20")
    assert [r["id"] for r in best] == [manual_id, day2_id]

    # Calendar view
    cal = db.get_saved_reports_calendar("2026-12")
    assert cal["month"] == "2026-12"
    assert len(cal["days"]["2026-12-14"]) == 2
    assert len(cal["days"]["2026-12-15"]) == 1
    assert len(cal["days"]["2026-12-20"]) == 1
    assert cal["days"]["2026-12-14"][0]["preview"].startswith("#")

    # Update refreshes markdown & search_index
    assert db.update_saved_report(auto_id, markdown="# 更新后的日报 独有关键词XYZ") is True
    assert db.get_saved_report(auto_id)["markdown"] == "# 更新后的日报 独有关键词XYZ"
    assert any(h["source_id"] == auto_id for h in db.search("独有关键词XYZ", sources=["report"]))

    # Retention cleanup never deletes saved_reports
    db.insert_saved_report(
        report_type="daily",
        report_date="2020-01-01",
        start_date="2020-01-01",
        end_date="2020-01-01",
        markdown="# 很久以前的日报",
        source="manual",
    )
    cleaned = db.cleanup_old_raw_data(retention_days=1)
    assert "saved_reports" not in cleaned
    assert db.has_saved_report_for_date("daily", "2020-01-01") is True

    # Delete removes row and search_index entry
    assert db.delete_saved_report(auto_id) is True
    assert db.get_saved_report(auto_id) is None
    assert not any(h["source_id"] == auto_id for h in db.search("独有关键词XYZ", sources=["saved_report"]))

    db.close()


def test_aggregator_weekly_context_includes_saved_daily_reports(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    agg = WorkAggregator(db, data_dir=tmp_path)

    db.insert_saved_report(
        report_type="daily",
        report_date="2026-12-15",
        start_date="2026-12-15",
        end_date="2026-12-15",
        markdown="周二手动日报：完成后端 API",
        source="manual",
    )
    db.insert_saved_report(
        report_type="daily",
        report_date="2026-12-15",
        start_date="2026-12-15",
        end_date="2026-12-15",
        markdown="周二自动日报：低优先级版本",
        source="auto_scheduled",
    )

    ctx = agg.generate_report_context(report_type="weekly", date="2026-12-16")
    assert "saved_daily_reports" in ctx
    assert len(ctx["saved_daily_reports"]) == 1
    assert ctx["saved_daily_reports"][0]["source"] == "manual"
    assert ctx["saved_daily_reports"][0]["source_label"] == "手动生成"
    assert "saved_daily_reports" in ctx["summary"]
    assert "saved_daily_reports" in ctx["instructions_for_agent"]

    daily_ctx = agg.generate_report_context(report_type="daily", date="2026-12-15")
    assert "saved_daily_reports" not in daily_ctx

    db.close()


def test_llm_summarizer_auto_save_and_weekly_reference(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    agg = WorkAggregator(db, data_dir=tmp_path)
    cfg = _make_llm_cfg(report_prompt="默认周报模板")
    summarizer = LLMSummarizer(cfg, db, agg)

    # Mock generate_report HTTP response
    class _FakeResp:
        def __init__(self, payload: dict) -> None:
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._payload

    class _FakeClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            return _FakeResp({"choices": [{"message": {"content": "# 测试日报\n完成持久化"}}]})

    with patch("worktrace.services.llm_summarizer.httpx.Client", _FakeClient):
        res = summarizer.generate_report(report_type="daily", date="2026-12-14", style="concise")

    assert res["ok"] is True
    assert res["saved_report_id"] >= 1
    assert res["source"] == "manual"
    assert res["report_date"] == "2026-12-14"
    saved = db.get_saved_report(res["saved_report_id"])
    assert saved is not None
    assert saved["prompt_used"] == "默认周报模板"

    # Weekly _prepare_report_request injects saved_daily_reports
    req = summarizer._prepare_report_request(report_type="weekly", date="2026-12-16")
    assert req["effective_prompt"] == "默认周报模板"
    assert "saved_daily_reports" in req["system_prompt"]
    assert "saved_daily_reports" in req["user_content"]
    assert "完成持久化" in req["user_content"]

    # Stream report normal completion persists to DB and includes saved_report_id in done event
    class _FakeStreamResp:
        headers = {"content-type": "text/event-stream"}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"# 流式周报\\n"}}]}'
            yield 'data: {"choices":[{"delta":{"content":"包含本周成果"}}]}'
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
        events = list(summarizer.stream_report(report_type="weekly", date="2026-12-16"))

    done = [e for e in events if e["type"] == "done"][-1]
    assert done["saved_report_id"] >= 1
    assert done["report_type"] == "weekly"
    assert done["source"] == "manual"
    assert done["report_date"] == done["end_date"]

    # Stream error does NOT save to DB
    count_before = len(db.query_saved_reports())

    class _FailingStreamClient:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            raise httpx.ConnectError("boom")

    with patch("worktrace.services.llm_summarizer.httpx.Client", _FailingStreamClient):
        err_events = list(summarizer.stream_report(report_type="daily", date="2026-12-17"))

    assert err_events[-1]["type"] == "error"
    assert len(db.query_saved_reports()) == count_before

    db.close()


def test_scheduler_auto_daily_report(tmp_path: Path) -> None:
    assert _parse_hhmm("20:00") == (20, 0)
    assert _parse_hhmm("09:30") == (9, 30)
    assert _parse_hhmm("bad") == (20, 0)
    assert _parse_hhmm("25:99") == (20, 0)

    db = WorkTraceDB(tmp_path / "worktrace.db")
    cfg = _make_llm_cfg(auto_daily_report_enabled=True, auto_daily_report_time="20:00")
    privacy = PrivacyGuard(cfg)
    manager = CollectorManager(config=cfg, db=db, privacy=privacy, data_dir=tmp_path)

    tz = datetime.now().astimezone().tzinfo
    before_dt = datetime(2026, 12, 18, 19, 59, tzinfo=tz)
    after_dt = datetime(2026, 12, 18, 20, 5, tzinfo=tz)

    # 1. Before 20:00 -> skip
    r1 = manager._maybe_run_scheduled_daily_report(before_dt)
    assert r1["triggered"] is False and r1["reason"] == "before_schedule_time"

    # 2. After 20:00 but no effective work -> skip
    r2 = manager._maybe_run_scheduled_daily_report(after_dt)
    assert r2["triggered"] is False and r2["reason"] == "no_effective_work"

    # 3. Add a work card -> effective work triggers auto_scheduled report
    db.insert_work_card(date="2026-12-18", title="完成 v0.2.2 后端开发", category="coding")
    has_work, info = manager._has_effective_work_for_date("2026-12-18")
    assert has_work is True and info["work_cards_count"] == 1

    def _fake_gen(**kwargs):
        sid = db.insert_saved_report(
            report_type=kwargs["report_type"],
            report_date=kwargs["date"],
            start_date=kwargs["date"],
            end_date=kwargs["date"],
            markdown="# 自动生成日报",
            source=kwargs["source"],
        )
        return {"ok": True, "saved_report_id": sid}

    with patch.object(manager.llm_summarizer, "generate_report", side_effect=_fake_gen) as mock_gen:
        r3 = manager._maybe_run_scheduled_daily_report(after_dt)
        assert r3["triggered"] is True and r3["ok"] is True
        mock_gen.assert_called_once()
        assert mock_gen.call_args.kwargs["source"] == "auto_scheduled"

        # 4. Second call same day -> idempotent skip
        r4 = manager._maybe_run_scheduled_daily_report(after_dt)
        assert r4["triggered"] is False and r4["reason"] == "already_ran_today"

    status = manager.status()
    assert "auto_daily_report" in status
    assert status["auto_daily_report"]["enabled"] is True
    assert status["auto_daily_report"]["schedule_time"] == "20:00"
    assert status["auto_daily_report"]["last_run_date"] == "2026-12-18"

    db.close()


def test_rest_api_saved_reports(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    with TestClient(app) as client:
        # Empty list
        r_list = client.get("/api/reports")
        assert r_list.status_code == 200
        assert r_list.json()["count"] == 0

        # Invalid empty markdown -> 400
        assert client.post("/api/reports", json={"markdown": "   "}).status_code == 400

        # Create
        r_create = client.post(
            "/api/reports",
            json={
                "report_type": "daily",
                "date": "2026-12-18",
                "markdown": "# API 日报\n内容 A",
                "source": "manual",
            },
        )
        assert r_create.status_code == 200
        rid = r_create.json()["id"]

        # Get detail
        r_get = client.get(f"/api/reports/{rid}")
        assert r_get.status_code == 200
        assert r_get.json()["report"]["markdown"] == "# API 日报\n内容 A"

        # Calendar endpoint (must not conflict with /{report_id})
        r_cal = client.get("/api/reports/calendar?month=2026-12")
        assert r_cal.status_code == 200
        assert "2026-12-18" in r_cal.json()["days"]

        # Update
        r_upd = client.put(
            f"/api/reports/{rid}",
            json={"markdown": "# API 日报\n内容 B"},
        )
        assert r_upd.status_code == 200
        assert r_upd.json()["report"]["markdown"] == "# API 日报\n内容 B"

        # Delete
        r_del = client.delete(f"/api/reports/{rid}")
        assert r_del.status_code == 200
        assert client.get(f"/api/reports/{rid}").status_code == 404
        assert client.delete(f"/api/reports/{rid}").status_code == 404


def test_mcp_get_saved_reports_tool(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    today = datetime.now().astimezone().date().isoformat()
    db.insert_saved_report(
        report_type="daily",
        report_date=today,
        start_date=today,
        end_date=today,
        markdown="# 今日手动日报",
        source="manual",
    )
    db.insert_saved_report(
        report_type="daily",
        report_date="2026-12-10",
        start_date="2026-12-10",
        end_date="2026-12-10",
        markdown="# 历史自动日报",
        source="auto_scheduled",
    )
    server = create_mcp_server(db=db, config=AppConfig())

    async def _run() -> None:
        tools = await server.list_tools()
        assert len(tools) == 11
        assert "get_saved_reports" in {t.name for t in tools}

        res_today = await server.call_tool(
            "get_saved_reports", {"start_date": "today", "report_type": "daily"}
        )
        data = json.loads(res_today.content[0].text)
        assert data["count"] == 1
        assert data["reports"][0]["source_label"] == "手动生成"
        assert data["reports"][0]["markdown"] == "# 今日手动日报"

        res_auto = await server.call_tool(
            "get_saved_reports", {"source": "auto_scheduled"}
        )
        data_auto = json.loads(res_auto.content[0].text)
        assert data_auto["count"] == 1
        assert data_auto["reports"][0]["source_label"] == "AI 自动生成"

    asyncio.run(_run())
    db.close()
