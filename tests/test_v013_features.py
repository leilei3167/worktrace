"""Comprehensive tests for WorkTrace v0.1.3 backend features."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from worktrace import __version__
from worktrace.collectors import win32_utils
from worktrace.collectors.ai_agent_collector import AntigravityParser
from worktrace.collectors.feishu_collector import (
    FeishuLocalCollector,
    _FeishuSession,
)
from worktrace.collectors.manager import CollectorManager
from worktrace.collectors.ocr_collector import (
    ScreenContentCollector,
    capture_redacted_screenshot_jpeg_b64,
)
from worktrace.config import AppConfig, LLMConfig, load_config
from worktrace.privacy import PrivacyGuard
from worktrace.services.aggregator import WorkAggregator
from worktrace.services.llm_summarizer import LLMSummarizer
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


def test_version_and_llm_config_backwards_compat(tmp_path: Path) -> None:
    assert __version__ == "0.1.7"

    # Simulate an old v0.1.2 config.json missing v0.1.3 LLMConfig fields
    old_cfg = {
        "llm": {
            "enabled": True,
            "base_url": "http://localhost:11434/v1",
            "api_key": "",
            "model": "qwen2.5:7b",
            "schedule_interval_min": 60,
            "custom_prompt": "keep concise",
        }
    }
    (tmp_path / "config.json").write_text(
        json.dumps(old_cfg), encoding="utf-8"
    )
    loaded = load_config(tmp_path)
    assert loaded.llm.enabled is True
    assert loaded.llm.assist_extraction is False
    assert loaded.llm.use_multimodal is True
    assert loaded.llm.extraction_interval_min == 15
    assert loaded.llm.report_prompt == ""


def test_db_window_search_delete_cards_and_item_detail(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    day = "2026-12-19"

    # 1. Window heartbeat search indexing on insert & update
    win_id = db.upsert_window_heartbeat(
        timestamp=f"{day}T10:00:00+08:00",
        process_name="PowerToys.Settings.exe",
        app_name="PowerToys",
        window_title="PowerToys Settings - Keyboard Manager",
        category="utility",
    )
    db.upsert_window_heartbeat(
        timestamp=f"{day}T10:00:10+08:00",
        process_name="PowerToys.Settings.exe",
        app_name="PowerToys",
        window_title="PowerToys Settings - Keyboard Manager",
        category="utility",
    )
    hits = db.search("PowerToys", sources=["window"])
    assert len(hits) == 1
    assert hits[0]["source_type"] == "window"
    assert hits[0]["source_id"] == win_id

    # 2. delete_work_cards_for_date
    c1 = db.insert_work_card(
        date=day,
        start_time="09:00",
        end_time="10:00",
        title="LLM Card Old",
        summary="old card summary",
        generated_by="llm:gpt-4o-mini",
    )
    c2 = db.insert_work_card(
        date=day,
        start_time="10:00",
        end_time="11:00",
        title="Manual Card Keep",
        summary="manual card summary",
        generated_by="rule",
    )
    assert db.search("old card summary")
    deleted_cnt = db.delete_work_cards_for_date(day, generated_by_prefix="llm:")
    assert deleted_cnt == 1
    assert not db.search("old card summary")
    remaining = db.query_work_cards(start_date=day, end_date=day)
    assert [r["id"] for r in remaining] == [c2]

    # 3. get_item_detail across sources
    assert db.get_item_detail("window", win_id)["app_name"] == "PowerToys"
    assert db.get_item_detail("card", c2)["title"] == "Manual Card Keep"

    ocr_id = db.insert_ocr_record(
        captured_at=f"{day}T10:05:00+08:00",
        process_name="Feishu.exe",
        window_title="研发群 - 飞书",
        ocr_text="讨论 v0.1.3 发布",
    )
    assert db.get_item_detail("ocr", ocr_id)["ocr_text"] == "讨论 v0.1.3 发布"

    inp_id = db.insert_input_buffer(
        started_at=f"{day}T10:06:00+08:00",
        ended_at=f"{day}T10:06:05+08:00",
        process_name="Code.exe",
        window_title="app.py",
        text_content="def get_item_detail():",
    )
    assert db.get_item_detail("input", inp_id)["text_content"] == "def get_item_detail():"

    clip_id = db.insert_clipboard_event(
        captured_at=f"{day}T10:07:00+08:00",
        process_name="Code.exe",
        window_title="app.py",
        content="copied snippet",
    )
    assert db.get_item_detail("clipboard", clip_id)["content"] == "copied snippet"

    ai_id = db.upsert_ai_session(
        tool="agy",
        external_id="ext-1",
        title="AGY Session",
        started_at=f"{day}T10:00:00+08:00",
        updated_at=f"{day}T10:10:00+08:00",
        turn_count=1,
    )
    db.replace_ai_turns(
        ai_id,
        [{"turn_index": 0, "timestamp": f"{day}T10:00:00+08:00", "user_prompt": "hi", "assistant_reply": "hello"}],
    )
    ai_detail = db.get_item_detail("ai", ai_id)
    assert ai_detail is not None
    assert len(ai_detail["turns"]) == 1
    assert ai_detail["turns"][0]["assistant_reply"] == "hello"

    im_id = db.insert_im_activity(
        timestamp=f"{day}T10:08:00+08:00",
        platform="feishu",
        category="chat",
        peer_or_channel="张三",
        summary_text="确认接口字段",
    )
    assert db.get_item_detail("im", im_id)["peer_or_channel"] == "张三"

    git_id = db.insert_git_or_file_event(
        timestamp=f"{day}T10:09:00+08:00",
        event_type="git_commit",
        repo_or_root="C:/repo/worktrace",
        title_or_path="feat: v0.1.3",
        commit_hash="abc1234",
    )
    assert db.get_item_detail("git_commit", git_id)["commit_hash"] == "abc1234"
    assert db.get_item_detail("unknown", 1) is None
    assert db.get_item_detail("window", 999999) is None

    db.close()


def test_uia_noise_filter_feishu_ram_ocr_and_jpeg_b64(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for token in (
        "ContentsView",
        "WatermarkWidget",
        "NonClientFrameView",
        "ClientView",
        "BrowserRootView",
        "BrowserView",
        "RootView",
        "Chrome_WidgetWin_1",
        "Chrome_RenderWidgetHostHWND",
        "Intermediate D3D Window",
        "DesktopWindowXamlSource",
        "飞书",
        "Feishu",
        "Lark",
    ):
        assert win32_utils.is_uia_noise_text(token) is True
    assert win32_utils.is_uia_noise_text("项目发布讨论") is False

    # Feishu session ignores shell boilerplate and prefers correlated OCR/input
    db = WorkTraceDB(tmp_path / "worktrace.db")
    cfg = AppConfig()
    privacy = PrivacyGuard(cfg)

    sess = _FeishuSession(
        started_at="2026-12-19T10:00:00+08:00",
        last_seen_at="2026-12-19T10:02:00+08:00",
        category="chat",
        peer_or_channel="张三",
        window_title="张三 - 飞书",
    )
    sess.add_snippets(["ContentsView", "WatermarkWidget", "Feishu", "实际消息内容"])
    assert sess.uia_snippets == ["实际消息内容"]

    db.insert_ocr_record(
        captured_at="2026-12-19T10:01:00+08:00",
        process_name="Feishu.exe",
        window_title="张三 - 飞书",
        ocr_text="飞书截图识别出来的真实聊天主题",
        capture_method="ram_ocr",
    )
    collector = FeishuLocalCollector(cfg, db, privacy)
    pure_noise_sess = _FeishuSession(
        started_at="2026-12-19T10:00:00+08:00",
        last_seen_at="2026-12-19T10:02:00+08:00",
        category="chat",
        peer_or_channel="张三",
        window_title="张三 - 飞书",
        uia_snippets=["ContentsView", "WatermarkWidget"],
    )
    row_id = collector._persist_session(pure_noise_sess)
    assert row_id is not None
    stored_im = db.get_item_detail("im", row_id)
    assert "ContentsView" not in stored_im["summary_text"]
    assert "WatermarkWidget" not in stored_im["summary_text"]
    assert "飞书截图识别出来的真实聊天主题" in stored_im["summary_text"]

    # ScreenContentCollector falls through to RAM OCR for Feishu.exe even if UIA >= 20 chars
    sc = ScreenContentCollector(cfg, db, privacy)
    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: win32_utils.WindowInfo(
            hwnd=12345,
            process_name="Feishu.exe",
            app_name="Feishu",
            window_title="研发群 - 飞书",
        ),
    )
    monkeypatch.setattr(win32_utils, "is_focused_control_password", lambda: False)
    monkeypatch.setattr(win32_utils, "extract_browser_url", lambda h, p: "")
    monkeypatch.setattr(
        win32_utils,
        "extract_uia_semantic_text",
        lambda *a, **kw: "这是一段超过二十个字符的UI自动化文本内容用于测试飞书强制走OCR",
    )
    from PIL import Image

    monkeypatch.setattr(sc, "_capture_screen_pil", lambda hwnd=0: Image.new("RGB", (64, 64), "white"))
    monkeypatch.setattr(sc, "_run_ram_ocr", lambda img: "飞书RAM OCR真实聊天记录")

    res = sc._collect_once()
    assert res["capture_method"] == "ram_ocr"
    assert db.search("飞书RAM OCR真实聊天记录", sources=["ocr"])

    # In-memory JPEG screenshot helper (zero disk files)
    class _FakeShot:
        size = (1600, 900)
        bgra = b"\xff\x00\x00\xff" * (1600 * 900)

    class _FakeMSS:
        monitors = [{"left": 0, "top": 0, "width": 1600, "height": 900}]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def grab(self, monitor):
            return _FakeShot()

    import mss

    monkeypatch.setattr(mss, "mss", lambda: _FakeMSS())
    b64 = capture_redacted_screenshot_jpeg_b64(max_width=800, quality=60)
    assert b64 is not None
    raw_bytes = base64.b64decode(b64)
    assert raw_bytes[:2] == b"\xff\xd8"  # JPEG SOI marker

    db.close()


def test_antigravity_parser_cleans_agy_xml_tags(tmp_path: Path) -> None:
    brain = tmp_path / "brain"
    conv_id = "conv-xml-clean"
    transcript = brain / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    raw_prompt = (
        "<ADDITIONAL_METADATA>\nsome metadata\n</ADDITIONAL_METADATA>\n"
        "<SYSTEM_MESSAGE>\nsystem info\n</SYSTEM_MESSAGE>\n"
        "<USER_SETTINGS_CHANGE>\nsettings\n</USER_SETTINGS_CHANGE>\n"
        "<USER_REQUEST>\n实现 WorkTrace v0.1.3 后端功能\n</USER_REQUEST>"
    )
    rows = [
        {"type": "USER_INPUT", "content": raw_prompt, "created_at": "2026-12-19T10:00:00Z"},
        {"type": "PLANNER_RESPONSE", "content": "好的，开始实现。", "created_at": "2026-12-19T10:00:05Z"},
    ]
    transcript.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")

    parser = AntigravityParser(root_dir=brain)
    sessions = parser.parse_file(transcript)
    assert len(sessions) == 1
    sess = sessions[0]
    assert sess.title == "实现 WorkTrace v0.1.3 后端功能"
    assert sess.turns[0].user_prompt == "实现 WorkTrace v0.1.3 后端功能"
    assert "<ADDITIONAL_METADATA>" not in sess.turns[0].user_prompt
    assert "<USER_REQUEST>" not in sess.turns[0].user_prompt


def test_aggregator_card_dedup_and_llm_report_and_multimodal_extract(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = WorkTraceDB(tmp_path / "worktrace.db")
    day = "2026-12-19"
    # Insert duplicate work cards with same (date, start_time, end_time, title)
    c_old = db.insert_work_card(
        date=day, start_time="09:00", end_time="10:00", title="同一任务", summary="old", generated_by="rule"
    )
    c_new = db.insert_work_card(
        date=day, start_time="09:00", end_time="10:00", title="同一任务", summary="new", generated_by="rule"
    )
    agg = WorkAggregator(db, data_dir=tmp_path)
    summary = agg.get_work_summary(day, day)
    assert len(summary["work_cards"]) == 1
    assert summary["work_cards"][0]["id"] == c_new
    assert summary["work_cards"][0]["summary"] == "new"

    # LLM unconfigured check
    cfg_disabled = AppConfig(llm=LLMConfig(enabled=False))
    summarizer = LLMSummarizer(cfg_disabled, db, agg)
    assert summarizer.is_configured() is False
    unconf_rep = summarizer.generate_report(date=day)
    assert unconf_rep["ok"] is False
    assert unconf_rep["llm_configured"] is False
    assert unconf_rep["reason"] == "llm_not_configured"

    # Mocked LLM calls: card dedup on re-run, report generation, and multimodal -> text-only retry
    calls: list[dict[str, Any]] = []

    class _FakeResp:
        def __init__(self, status_code: int, payload: dict[str, Any]) -> None:
            self.status_code = status_code
            self._payload = payload

        def raise_for_status(self) -> None:
            if self.status_code >= 400:
                raise httpx.HTTPStatusError(
                    f"HTTP {self.status_code}",
                    request=httpx.Request("POST", "https://api.example.com/v1/chat/completions"),
                    response=httpx.Response(self.status_code),
                )

        def json(self) -> dict[str, Any]:
            return self._payload

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> _FakeClient:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def post(self, url: str, headers: dict[str, str], json: dict[str, Any]) -> _FakeResp:
            calls.append(json)
            user_msg = json["messages"][1]["content"]
            if isinstance(user_msg, list):
                # Simulate provider rejecting multimodal with 400
                return _FakeResp(400, {"error": "vision not supported"})
            if "生成 Markdown" in str(user_msg):
                return _FakeResp(200, {"choices": [{"message": {"content": "# 2026-12-19 工作日报\n- 完成 v0.1.3"}}]})
            if "最近" in str(user_msg):
                assist_payload = [
                    {
                        "title": "实时辅助提取任务",
                        "start_time": "10:30",
                        "end_time": "10:45",
                        "category": "coding",
                        "project": "worktrace",
                        "summary": "多模态辅助提取完成",
                        "key_outputs": ["llm_summarizer.py"],
                    }
                ]
                return _FakeResp(
                    200,
                    {"choices": [{"message": {"content": __import__("json").dumps(assist_payload, ensure_ascii=False)}}]},
                )
            cards_payload = [
                {
                    "title": "v0.1.3 后端开发",
                    "start_time": "10:00",
                    "end_time": "11:00",
                    "category": "coding",
                    "project": "worktrace",
                    "summary": "完成后端接口与测试",
                    "key_outputs": ["app.py"],
                }
            ]
            return _FakeResp(
                200,
                {"choices": [{"message": {"content": __import__("json").dumps(cards_payload, ensure_ascii=False)}}]},
            )

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    summarizer.update_config(
        AppConfig(
            llm=LLMConfig(
                enabled=True,
                base_url="https://api.example.com/v1",
                api_key="sk-test",
                model="gpt-4o-mini",
                use_multimodal=True,
            )
        )
    )
    assert summarizer.is_configured() is True

    # Re-running generate_work_cards with force_regenerate=True should not duplicate llm: cards
    r1 = summarizer.generate_work_cards(day, force_regenerate=True)
    r2 = summarizer.generate_work_cards(day, force_regenerate=True)
    assert r1["cards_created"] == 1
    assert r2["cards_created"] == 1
    llm_cards = [c for c in db.query_work_cards(start_date=day, end_date=day) if c["generated_by"].startswith("llm:")]
    assert len(llm_cards) == 1

    # generate_report
    rep = summarizer.generate_report(report_type="daily", date=day, custom_prompt="突出关键产出")
    assert rep["ok"] is True
    assert rep["llm_configured"] is True
    assert "工作日报" in rep["markdown"]

    # extract_activity_summary with no recent activity skips cleanly
    empty_ext = summarizer.extract_activity_summary(date="2025-01-01")
    assert empty_ext["ok"] is True
    assert empty_ext["skipped"] == "no_recent_activity"

    # extract_activity_summary with activity + screenshot_b64 retries text-only on 400
    db.upsert_window_heartbeat(
        timestamp=f"{day}T10:30:00+08:00",
        process_name="Code.exe",
        app_name="VS Code",
        window_title="llm_summarizer.py",
    )
    ext = summarizer.extract_activity_summary(date=day, window_minutes=15, screenshot_b64="ZmFrZQ==")
    assert ext["ok"] is True
    assert ext["used_multimodal"] is False
    assert ext["cards_created"] == 1

    # Second call with same extracted card deduplicates
    ext2 = summarizer.extract_activity_summary(date=day, window_minutes=15)
    assert ext2["ok"] is True
    assert ext2["cards_created"] == 0

    db.close()


def test_web_api_v013_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    app = create_app(data_dir=tmp_path)
    assert app.version == "0.1.7"

    with TestClient(app) as client:
        db: WorkTraceDB = app.state.db
        today = db.query_work_cards(limit=1)  # empty
        from datetime import datetime

        day = datetime.now().astimezone().date().isoformat()
        win_id = db.upsert_window_heartbeat(
            timestamp=f"{day}T09:00:00+08:00",
            process_name="chrome.exe",
            app_name="Chrome",
            window_title="WorkTrace Docs",
            url="https://docs.example.com",
        )
        im_id = db.insert_im_activity(
            timestamp=f"{day}T09:30:00+08:00",
            platform="feishu",
            category="chat",
            peer_or_channel="研发群",
            summary_text="同步进度",
        )

        # /api/status & /api/report include llm_configured & report_prompt
        status = client.get("/api/status").json()
        assert "llm_configured" in status
        assert status["llm_configured"] is False
        assert "report_prompt" in status

        report = client.get(f"/api/report?date={day}").json()
        assert "llm_configured" in report
        assert "report_prompt" in report

        # /api/timeline?sources=im
        tl_im = client.get(f"/api/timeline?date={day}&sources=im").json()
        assert tl_im["count"] == 1
        assert tl_im["items"][0]["source"] == "im_activity"

        # /api/search?q=Chrome&sources=window
        sr = client.get("/api/search?q=Chrome&sources=window").json()
        assert sr["count"] == 1
        assert sr["results"][0]["source_type"] == "window"

        # /api/item-detail
        det = client.get(f"/api/item-detail?source=im_activity&id={im_id}").json()
        assert det["ok"] is True
        assert det["item"]["peer_or_channel"] == "研发群"
        assert client.get("/api/item-detail?source=window&id=999999").status_code == 404

        # /api/report/generate-llm (unconfigured + save_prompt)
        gen_rep = client.post(
            "/api/report/generate-llm",
            json={
                "report_type": "daily",
                "date": day,
                "custom_prompt": "按项目分组输出",
                "save_prompt": True,
            },
        ).json()
        assert gen_rep["ok"] is False
        assert gen_rep["reason"] == "llm_not_configured"
        assert client.get("/api/status").json()["report_prompt"] == "按项目分组输出"

        # /api/llm/extract-now when privacy blocked
        monkeypatch.setattr(
            win32_utils,
            "get_foreground_window_info",
            lambda: win32_utils.WindowInfo(hwnd=1, process_name="1password.exe", window_title="1Password"),
        )
        ext_blocked = client.post("/api/llm/extract-now", json={}).json()
        assert ext_blocked["ok"] is False
        assert ext_blocked["skipped"] == "privacy_blocked"
