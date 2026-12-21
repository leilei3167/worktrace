"""Comprehensive unit tests for WorkTrace v0.1.6 backend features."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import worktrace
from worktrace.config import AppConfig
from worktrace.services.aggregator import WorkAggregator, _resolve_time_point
from worktrace.services.llm_summarizer import LLMSummarizer
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


class _FakeResp:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._payload


class _FakeClient:
    def __init__(self, reply_text: str, captured: list[dict] | None = None):
        self._reply_text = reply_text
        self._captured = captured

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url: str, headers: dict, json: dict):  # noqa: A002
        if self._captured is not None:
            self._captured.append({"url": url, "headers": headers, "json": json})
        return _FakeResp(
            200,
            {"choices": [{"message": {"content": self._reply_text}}]},
        )


def test_version_bumped_to_016(tmp_path: Path) -> None:
    assert worktrace.__version__ == "0.2.0"
    app = create_app(data_dir=tmp_path, start_collectors=False)
    assert app.version == "0.2.0"


def test_resolve_time_point_helper() -> None:
    assert _resolve_time_point({"start_time": "09:15", "end_time": "10:45"}) == "10:45"
    assert _resolve_time_point({"start_time": "09:15", "end_time": ""}) == "09:15"
    assert (
        _resolve_time_point(
            {"start_time": "", "end_time": "", "created_at": "2026-12-19T14:22:33+08:00"}
        )
        == "14:22"
    )
    assert _resolve_time_point({"start_time": "", "end_time": "", "created_at": ""}) == "--:--"


def test_create_manual_work_card_api_and_validation(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    with TestClient(app) as client:
        # Empty / whitespace title rejected with 400
        bad = client.post("/api/work-cards", json={"title": "   ", "time": "14:30"})
        assert bad.status_code == 400

        # Invalid time rejected with 400
        bad_time = client.post(
            "/api/work-cards", json={"title": "无效时间", "time": "25:99"}
        )
        assert bad_time.status_code == 400

        # Invalid date rejected with 400
        bad_date = client.post(
            "/api/work-cards", json={"date": "not-a-date", "title": "无效日期"}
        )
        assert bad_date.status_code == 400

        # Create manual card with secret redaction and time normalization (9:5 -> 09:05)
        r1 = client.post(
            "/api/work-cards",
            json={
                "date": "2026-12-19",
                "time": "9:5",
                "title": "晨会同步需求",
                "summary": "确认接口方案，测试 key sk-1234567890abcdef1234567890abcdef",
                "project": "WorkTrace",
                "category": "meeting",
                "key_outputs": ["输出接口契约"],
            },
        )
        assert r1.status_code == 200
        p1 = r1.json()
        assert p1["ok"] is True
        assert p1["card"]["time_point"] == "09:05"
        assert p1["card"]["start_time"] == "09:05"
        assert p1["card"]["end_time"] == "09:05"
        assert p1["card"]["is_manual"] is True
        assert p1["card"]["generated_by"] == "manual"
        assert "sk-1234567890abcdef" not in p1["card"]["summary"]

        # Create a second manual card with later time_point
        r2 = client.post(
            "/api/work-cards",
            json={
                "date": "2026-12-19",
                "time": "16:40",
                "title": "完成后端联调",
                "summary": "验证 API 全部通过",
                "project": "WorkTrace",
                "category": "coding",
                "key_outputs": ["全部单测通过"],
            },
        )
        assert r2.status_code == 200
        p2 = r2.json()
        assert p2["card"]["time_point"] == "16:40"

        # GET /api/work-cards returns sorted newest-first by time_point with is_manual
        lst = client.get("/api/work-cards", params={"date": "2026-12-19"})
        assert lst.status_code == 200
        cards = lst.json()["cards"]
        assert len(cards) == 2
        assert [c["time_point"] for c in cards] == ["16:40", "09:05"]
        assert all(c["is_manual"] is True for c in cards)

        # Daily Markdown memory was written and includes [手动记录] and single time_point
        mem_path = tmp_path / "memories" / "2026-12-19.md"
        assert mem_path.exists()
        mem_text = mem_path.read_text(encoding="utf-8")
        assert "[16:40] [手动记录] **完成后端联调**" in mem_text
        assert "[09:05] [手动记录] **晨会同步需求**" in mem_text

        # Report context (MCP / REST) includes manual cards with time_point & [手动记录]
        rep = client.get(
            "/api/report",
            params={"report_type": "daily", "date": "2026-12-19"},
        )
        assert rep.status_code == 200
        rep_json = rep.json()
        sum_cards = rep_json["summary"]["work_cards"]
        assert len(sum_cards) == 2
        assert all("time_point" in c and c["is_manual"] is True for c in sum_cards)
        assert "[16:40] [手动记录] **完成后端联调**" in rep_json["markdown_draft"]


def test_manual_cards_never_deduped_against_ai_cards(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    agg = WorkAggregator(db, data_dir=tmp_path)
    try:
        # Insert AI card and manual card with identical date, start_time, end_time, title
        ai_id = db.insert_work_card(
            date="2026-12-19",
            start_time="14:00",
            end_time="14:00",
            title="架构评审",
            category="meeting",
            project="Core",
            summary="AI 总结",
            generated_by="llm:gpt-4o-mini",
        )
        manual_id = db.insert_work_card(
            date="2026-12-19",
            start_time="14:00",
            end_time="14:00",
            title="架构评审",
            category="meeting",
            project="Core",
            summary="用户手动记录",
            generated_by="manual",
        )
        # Also insert a second identical manual card to ensure manual cards aren't deduped against each other
        manual_id_2 = db.insert_work_card(
            date="2026-12-19",
            start_time="14:00",
            end_time="14:00",
            title="架构评审",
            category="meeting",
            project="Core",
            summary="用户补充记录",
            generated_by="manual",
        )
        assert ai_id != manual_id != manual_id_2

        timeline_cards = agg.get_work_cards_timeline("2026-12-19")
        assert len(timeline_cards) == 3
        assert {c["id"] for c in timeline_cards} == {ai_id, manual_id, manual_id_2}

        summary = agg.get_work_summary("2026-12-19", "2026-12-19")
        assert len(summary["work_cards"]) == 3
        assert {c["id"] for c in summary["work_cards"]} == {ai_id, manual_id, manual_id_2}
    finally:
        db.close()


def test_manual_cards_protected_from_llm_regen_and_delete_range(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    with TestClient(app) as client:
        db: WorkTraceDB = app.state.db
        agg: WorkAggregator = app.state.aggregator

        # Seed one manual card via API, one old llm: card, one rule card
        r_manual = client.post(
            "/api/work-cards",
            json={
                "date": "2026-12-19",
                "time": "11:20",
                "title": "手动记录关键决策",
                "summary": "禁止自动删除",
                "project": "WorkTrace",
                "category": "meeting",
            },
        )
        assert r_manual.status_code == 200
        manual_id = r_manual.json()["id"]

        old_llm_id = db.insert_work_card(
            date="2026-12-19",
            start_time="09:00",
            end_time="10:00",
            title="旧 AI 卡片",
            category="coding",
            summary="会被覆盖",
            generated_by="llm:old-model",
        )
        rule_id = db.insert_work_card(
            date="2026-12-19",
            start_time="10:00",
            end_time="10:30",
            title="规则卡片",
            category="other",
            summary="非手动",
            generated_by="rule",
        )

        # 1) llm_summarizer.generate_work_cards replaces old llm: cards while keeping manual cards intact
        cfg = AppConfig()
        cfg.llm.enabled = True
        cfg.llm.api_key = "test-key"
        cfg.llm.base_url = "https://example.invalid/v1"
        cfg.llm.model = "new-model"
        summarizer = LLMSummarizer(config=cfg, db=db, aggregator=agg)

        llm_reply = json.dumps(
            [
                {
                    "title": "新 AI 卡片",
                    "start_time": "13:00",
                    "end_time": "14:00",
                    "category": "coding",
                    "project": "WorkTrace",
                    "summary": "新生成",
                    "key_outputs": [],
                }
            ],
            ensure_ascii=False,
        )
        with patch(
            "worktrace.services.llm_summarizer.httpx.Client",
            return_value=_FakeClient(llm_reply),
        ):
            res = summarizer.generate_work_cards("2026-12-19", force_regenerate=True)
        assert res["ok"] is True
        assert res["cards_created"] == 1

        remaining_ids = {c["id"] for c in db.query_work_cards("2026-12-19", "2026-12-19")}
        assert manual_id in remaining_ids
        assert old_llm_id not in remaining_ids
        assert rule_id in remaining_ids

        # 2) delete_work_cards_for_date with generated_by_prefix=None STILL preserves manual card
        deleted_non_manual = db.delete_work_cards_for_date("2026-12-19", generated_by_prefix=None)
        assert deleted_non_manual >= 1
        after_bulk_date = db.query_work_cards("2026-12-19", "2026-12-19")
        assert [c["id"] for c in after_bulk_date] == [manual_id]

        # 3) delete_range (and POST /api/data/delete-range) leaves manual card untouched
        db.insert_work_card(
            date="2026-12-19",
            start_time="15:00",
            end_time="15:30",
            title="将被范围删除的卡片",
            generated_by="llm:temp",
        )
        del_range_resp = client.post(
            "/api/data/delete-range",
            json={
                "start_iso": "2026-12-19T00:00:00",
                "end_iso": "2026-12-19T23:59:59",
                "tables": ["work_cards"],
            },
        )
        assert del_range_resp.status_code == 200
        assert del_range_resp.json()["deleted"]["work_cards"] == 1
        after_range = db.query_work_cards("2026-12-19", "2026-12-19")
        assert [c["id"] for c in after_range] == [manual_id]

        # 4) cleanup_old_raw_data never touches work_cards
        deleted_raw = db.cleanup_old_raw_data(retention_days=1)
        assert "work_cards" not in deleted_raw
        assert [c["id"] for c in db.query_work_cards("2026-12-19", "2026-12-19")] == [manual_id]

        # 5) ONLY explicit DELETE /api/work-cards/{id} removes the manual card
        del_manual = client.delete(f"/api/work-cards/{manual_id}")
        assert del_manual.status_code == 200
        assert del_manual.json() == {"ok": True, "deleted_id": manual_id}
        assert db.query_work_cards("2026-12-19", "2026-12-19") == []


def test_llm_report_prompt_prioritizes_manual_cards(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    agg = WorkAggregator(db, data_dir=tmp_path)
    try:
        db.insert_work_card(
            date="2026-12-19",
            start_time="15:10",
            end_time="15:10",
            title="与产品对齐发版节奏",
            category="meeting",
            project="WorkTrace",
            summary="确定下周二发布",
            generated_by="manual",
        )
        cfg = AppConfig()
        cfg.llm.enabled = True
        cfg.llm.api_key = "test-key"
        cfg.llm.base_url = "https://example.invalid/v1"
        cfg.llm.model = "gpt-4o-mini"
        summarizer = LLMSummarizer(config=cfg, db=db, aggregator=agg)

        captured: list[dict] = []
        with patch(
            "worktrace.services.llm_summarizer.httpx.Client",
            return_value=_FakeClient("# 日报", captured=captured),
        ):
            res = summarizer.generate_report(report_type="daily", date="2026-12-19")
        assert res["ok"] is True
        assert len(captured) == 1
        messages = captured[0]["json"]["messages"]
        assert "[手动记录]" in messages[0]["content"]
        assert "[手动记录] 与产品对齐发版节奏" in messages[1]["content"]
        assert '"time_point": "15:10"' in messages[1]["content"]
    finally:
        db.close()
