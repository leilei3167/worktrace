"""Comprehensive unit tests for WorkTrace v0.1.4 backend features."""

from __future__ import annotations

import json
import sys
import time
import types
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

import worktrace
from worktrace.collectors import ocr_collector, win32_utils
from worktrace.collectors.feishu_collector import (
    FeishuLocalCollector,
    _FeishuSession,
    _extract_clean_ocr_lines,
    _infer_peer_from_ocr_lines,
)
from worktrace.collectors.input_collector import KeyboardBufferCollector
from worktrace.collectors.ocr_collector import ScreenContentCollector
from worktrace.collectors.win32_utils import WindowInfo
from worktrace.config import AppConfig
from worktrace.privacy import PrivacyGuard
from worktrace.services.aggregator import WorkAggregator, _card_sort_key
from worktrace.services.llm_summarizer import LLMSummarizer
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


@pytest.fixture()
def env(tmp_path: Path):
    cfg = AppConfig()
    db = WorkTraceDB(tmp_path / "worktrace.db")
    privacy = PrivacyGuard(cfg)
    yield cfg, db, privacy, tmp_path
    db.close()


def _make_img(size: tuple[int, int] = (200, 120), variant: int = 1) -> Image.Image:
    img = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(img)
    if variant == 1:
        draw.rectangle([10, 10, size[0] // 2, size[1] - 10], fill=(10, 10, 10))
    else:
        draw.ellipse([size[0] // 3, 10, size[0] - 10, size[1] - 10], fill=(20, 40, 180))
    return img


# ----------------------------------------------------------------------
# 0. Version bump
# ----------------------------------------------------------------------
def test_version_bumped_to_014(tmp_path: Path) -> None:
    assert worktrace.__version__ == "0.1.6"
    app = create_app(data_dir=tmp_path, start_collectors=False)
    assert app.version == "0.1.6"


# ----------------------------------------------------------------------
# 1. win32_utils + ScreenContentCollector
# ----------------------------------------------------------------------
def test_get_focused_control_text_patterns_and_password_guard(monkeypatch) -> None:
    class FakeDocRange:
        def __init__(self, text: str) -> None:
            self._text = text

        def GetText(self, max_chars: int) -> str:
            return self._text[:max_chars]

    class FakePattern:
        def __init__(self, value=None, doc_text=None) -> None:
            self.Value = value
            self.DocumentRange = FakeDocRange(doc_text) if doc_text is not None else None

    class FakeCtrl:
        def __init__(self, is_pwd=False, value=None, doc_text=None) -> None:
            self.IsPassword = is_pwd
            self._value = value
            self._doc_text = doc_text

        def GetPattern(self, pid):
            if pid == "value" and self._value is not None:
                return FakePattern(value=self._value)
            if pid == "text" and self._doc_text is not None:
                return FakePattern(doc_text=self._doc_text)
            return None

    class FakeAuto:
        class PatternId:
            ValuePattern = "value"
            TextPattern = "text"

        def __init__(self, ctrl) -> None:
            self._ctrl = ctrl

        def GetFocusedControl(self):
            return self._ctrl

    # Password field must short-circuit and return ("", True)
    monkeypatch.setattr(
        win32_utils,
        "_get_uia",
        lambda: FakeAuto(FakeCtrl(is_pwd=True, value="super-secret")),
    )
    assert win32_utils.get_focused_control_text() == ("", True)

    # ValuePattern returns committed text
    monkeypatch.setattr(
        win32_utils,
        "_get_uia",
        lambda: FakeAuto(FakeCtrl(is_pwd=False, value="  你好，今天开会讨论方案  ")),
    )
    assert win32_utils.get_focused_control_text() == ("你好，今天开会讨论方案", False)

    # TextPattern fallback when ValuePattern is absent
    monkeypatch.setattr(
        win32_utils,
        "_get_uia",
        lambda: FakeAuto(FakeCtrl(is_pwd=False, doc_text="文档段落内容")),
    )
    assert win32_utils.get_focused_control_text() == ("文档段落内容", False)

    # Exceptions safely return ("", False)
    def boom_auto():
        raise RuntimeError("COM deadlock avoided")

    monkeypatch.setattr(win32_utils, "_get_uia", boom_auto)
    assert win32_utils.get_focused_control_text() == ("", False)


def test_clamp_window_region_and_downscale(env, monkeypatch) -> None:
    cfg, db, privacy, _ = env
    collector = ScreenContentCollector(cfg, db, privacy)

    class FakeShot:
        def __init__(self, w: int, h: int) -> None:
            self.size = (w, h)
            self.bgra = b"\x00\x80\xff\xff" * (w * h)

    captured_regions: list[dict[str, int]] = []

    class FakeMSS:
        def __init__(self) -> None:
            self.monitors = [
                {"left": 0, "top": 0, "width": 3840, "height": 1080},
                {"left": 0, "top": 0, "width": 1920, "height": 1080},
            ]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def grab(self, region: dict[str, int]):
            captured_regions.append(dict(region))
            return FakeShot(region["width"], region["height"])

    fake_mss_mod = types.SimpleNamespace(MSS=FakeMSS)
    monkeypatch.setitem(sys.modules, "mss", fake_mss_mod)
    monkeypatch.setattr(
        win32_utils,
        "get_window_rect",
        lambda hwnd: (100, 50, 1600, 900) if hwnd == 1 else (0, 0, 40, 40),
    )

    img = collector._capture_screen_pil(hwnd=1)
    assert img is not None
    assert captured_regions[-1] == {"left": 100, "top": 50, "width": 1600, "height": 900}
    assert img.width == 1280
    assert img.height == 720
    img.close()

    # Too-small rect falls back to primary monitor and downscales to 1280x720
    img2 = collector._capture_screen_pil(hwnd=2)
    assert img2 is not None
    assert captured_regions[-1] == {"left": 0, "top": 0, "width": 1920, "height": 1080}
    assert img2.width == 1280
    assert img2.height == 720
    img2.close()


def test_screen_content_visual_priority_triggers_error_handling_and_status(env, monkeypatch) -> None:
    cfg, db, privacy, _ = env
    collector = ScreenContentCollector(cfg, db, privacy)
    collector._hwnd_stable_wait_sec = 0.05

    state = {"hwnd": 100, "proc": "Feishu.exe", "title": "飞书"}
    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: WindowInfo(
            hwnd=state["hwnd"],
            pid=1,
            process_name=state["proc"],
            window_title=state["title"],
        ),
    )
    monkeypatch.setattr(win32_utils, "is_focused_control_password", lambda: False)
    monkeypatch.setattr(win32_utils, "extract_browser_url", lambda hwnd, proc: "")

    uia_spy = MagicMock(side_effect=AssertionError("UIA must be skipped for Feishu/WeChat"))
    monkeypatch.setattr(win32_utils, "extract_uia_semantic_text", uia_spy)

    img1 = _make_img(variant=1)
    monkeypatch.setattr(collector, "_capture_screen_pil", lambda hwnd=0: img1.copy())
    monkeypatch.setattr(
        collector,
        "_run_ram_ocr",
        lambda img: "核心研发群 (12)\n张三: 今天联调完成",
    )

    res1 = collector.sync_now()
    assert res1["ok"] is True
    assert res1["capture_method"] == "ram_ocr"
    assert res1["trigger_reason"] == "visual_change"
    uia_spy.assert_not_called()

    st = collector.status()
    assert st["captures_count"] == 1
    assert st["last_capture_method"] == "ram_ocr"
    assert st["last_trigger_reason"] == "visual_change"
    assert st["last_skip_reason"] is None
    assert st["last_capture_ms"] is not None

    # Same hwnd, same image -> dhash_unchanged
    res2 = collector.sync_now()
    assert res2["skipped"] == "dhash_unchanged"
    assert collector.status()["last_skip_reason"] == "dhash_unchanged"

    # Switch away and back to same hwnd with identical image: settles then window_switch
    collector._last_hwnd = 999  # simulate coming from another window
    collector._hwnd_stable_wait_sec = 1.5
    res_settle = collector.sync_now()
    assert res_settle["skipped"] == "window_settling"

    collector._hwnd_stable_since = time.monotonic() - 2.0
    res_switch = collector.sync_now()
    assert res_switch["trigger_reason"] == "window_switch"
    assert collector.status()["captures_count"] == 2

    # OCR engine exception does not hang last_run_at
    def boom_ocr(img):
        raise RuntimeError("ONNX failure")

    collector._run_ram_ocr = boom_ocr  # type: ignore[method-assign]
    monkeypatch.setattr(collector, "_capture_screen_pil", lambda hwnd=0: _make_img(variant=2))
    res_err = collector.sync_now()
    assert res_err["ok"] is True
    assert res_err["skipped"] == "ocr_error:RuntimeError"
    assert collector.status()["last_run_at"] is not None
    assert collector.status()["last_skip_reason"] == "ocr_error:RuntimeError"


# ----------------------------------------------------------------------
# 2. Feishu real chat & discussion extraction
# ----------------------------------------------------------------------
def test_feishu_ocr_noise_filtering_and_peer_inference(env) -> None:
    cfg, db, privacy, _ = env
    collector = FeishuLocalCollector(cfg, db, privacy)

    raw_ocr = [
        "\n".join(
            [
                "搜索",
                "消息",
                "云文档",
                "工作台",
                "日历",
                "邮箱",
                "任务",
                "视频会议",
                "12:34",
                "昨天",
                "核心研发群 (12)",
                "张三: 请问 v0.1.4 什么时候发版？",
                "token=sk-abcdefghijklmnopqrstuvwxyz1234",
            ]
        )
    ]
    clean = _extract_clean_ocr_lines(raw_ocr)
    assert "搜索" not in clean
    assert "云文档" not in clean
    assert "12:34" not in clean
    assert "昨天" not in clean
    assert clean[0] == "核心研发群 (12)"
    assert _infer_peer_from_ocr_lines(clean) == "核心研发群 (12)"

    started = "2026-12-19T10:00:00+08:00"
    ended = "2026-12-19T10:02:00+08:00"
    db.insert_ocr_record(
        captured_at="2026-12-19T10:00:30+08:00",
        process_name="Feishu.exe",
        window_title="飞书",
        ocr_text=raw_ocr[0],
        capture_method="ram_ocr",
    )
    db.insert_input_buffer(
        started_at="2026-12-19T10:01:00+08:00",
        ended_at="2026-12-19T10:01:05+08:00",
        process_name="Feishu.exe",
        window_title="飞书",
        text_content="今天下午完成测试后发布",
        flush_reason="enter",
    )

    sess = _FeishuSession(
        started_at=started,
        last_seen_at=ended,
        category="chat",
        peer_or_channel="Feishu",
        window_title="飞书",
    )
    row_id = collector._persist_session(sess)
    assert row_id is not None

    rows = db.query_im_activities(start_date="2026-12-19", end_date="2026-12-19")
    assert len(rows) == 1
    assert rows[0]["peer_or_channel"] == "核心研发群 (12)"
    assert rows[0]["direction"] == "mixed"
    assert "[Typed] 今天下午完成测试后发布" in rows[0]["summary_text"]
    assert "请问 v0.1.4 什么时候发版" in rows[0]["summary_text"]
    assert "[REDACTED_API_KEY]" in rows[0]["summary_text"]
    assert "sk-abcdefghijklmnopqrstuvwxyz1234" not in rows[0]["summary_text"]


# ----------------------------------------------------------------------
# 3. Committed IME text capture (default capture_raw_keys=False)
# ----------------------------------------------------------------------
def test_keyboard_collector_default_ime_mode_and_dedup(env, monkeypatch) -> None:
    cfg, db, privacy, _ = env
    assert cfg.collectors.keyboard_buffer.capture_raw_keys is False
    cfg.collectors.keyboard_buffer.idle_flush_sec = 0.05
    collector = KeyboardBufferCollector(cfg, db, privacy)

    state = {"hwnd": 11, "proc": "Feishu.exe", "title": "核心研发群", "text": "", "pwd": False}
    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: WindowInfo(
            hwnd=state["hwnd"],
            pid=1,
            process_name=state["proc"],
            window_title=state["title"],
        ),
    )
    monkeypatch.setattr(win32_utils, "is_focused_control_password", lambda: state["pwd"])
    monkeypatch.setattr(
        win32_utils,
        "get_focused_control_text",
        lambda timeout_sec=0.12: ("", True) if state["pwd"] else (state["text"], False),
    )

    # Raw pinyin keystrokes are ignored when capture_raw_keys=False
    for ch in "pkmu":
        collector.handle_key_char(ch)
    assert collector._chars == []

    # Pressing Enter captures committed Chinese sentence
    state["text"] = "明天上午十点同步进度 sk-1234567890abcdef1234"
    collector.handle_special_key("enter")
    # Duplicate Enter with same text is deduplicated
    collector.handle_special_key("enter")

    # Password field is never saved
    state["pwd"] = True
    state["text"] = "my_password_value"
    collector.handle_special_key("enter")
    state["pwd"] = False

    # Idle stabilization capture
    state["text"] = "请帮我确认一下文档权限"
    collector.sync_now()
    time.sleep(0.08)
    collector.sync_now()

    rows = db._get_conn().execute("SELECT * FROM input_buffers ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["text_content"] == "明天上午十点同步进度 [REDACTED_API_KEY]"
    assert rows[0]["flush_reason"] == "enter"
    assert rows[1]["text_content"] == "请帮我确认一下文档权限"
    assert rows[1]["flush_reason"] == "ime_commit"


# ----------------------------------------------------------------------
# 4. Cross-midnight work-card sorting & GET /api/work-cards
# ----------------------------------------------------------------------
def test_cross_midnight_work_card_sorting_and_api(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    db: WorkTraceDB = app.state.db
    agg: WorkAggregator = app.state.aggregator

    db.insert_work_card(
        date="2026-12-19",
        start_time="21:19",
        end_time="10:13",
        title="Cross-midnight debugging",
        category="coding",
        project="worktrace",
        summary="Fixed OCR hang across midnight",
        key_outputs=["Patched win32_utils"],
        generated_by="llm:gpt-4o-mini",
    )
    db.insert_work_card(
        date="2026-12-19",
        start_time="11:00",
        end_time="12:30",
        title="Feishu design review",
        category="communication",
        project="alpha",
        summary="Reviewed v0.1.4 scope",
        key_outputs=["Agreed on SSE streaming"],
        generated_by="llm:gpt-4o-mini",
    )

    assert _card_sort_key({"start_time": "21:19", "end_time": "10:13"}) == "10:13"
    assert _card_sort_key({"start_time": "11:00", "end_time": ""}) == "11:00"

    cards = agg.get_work_cards_timeline("2026-12-19")
    assert len(cards) == 2
    assert cards[0]["title"] == "Feishu design review"
    assert cards[0]["is_cross_day"] is False
    assert cards[0]["source"] == "work_card"
    assert cards[1]["title"] == "Cross-midnight debugging"
    assert cards[1]["is_cross_day"] is True
    assert cards[1]["time_range"] == "21:19 - 10:13"

    # Timeline API uses end_time for cross-midnight cards
    timeline = agg.get_timeline("2026-12-19", sources=["work_card"])
    assert timeline[0]["title"] == "Feishu design review"
    assert timeline[1]["timestamp"] == "2026-12-19T10:13"
    assert timeline[1]["meta"]["is_cross_day"] is True

    client = TestClient(app)
    resp = client.get("/api/work-cards", params={"date": "2026-12-19", "project": "worktrace"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 1
    assert body["cards"][0]["title"] == "Cross-midnight debugging"
    assert body["cards"][0]["key_outputs"] == ["Patched win32_utils"]


# ----------------------------------------------------------------------
# 5. SSE Streaming LLM report generation
# ----------------------------------------------------------------------
def test_llm_stream_report_and_fastapi_sse_endpoint(tmp_path: Path, monkeypatch) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    summarizer: LLMSummarizer = app.state.llm_summarizer

    # Unconfigured error event
    events_unconf = list(summarizer.stream_report(date="2026-12-19"))
    assert events_unconf == [
        {
            "type": "error",
            "reason": "llm_not_configured",
            "message": "请先在配置中心配置并启用 LLM",
        }
    ]

    # Configure LLM
    cfg = app.state.config.model_copy(deep=True)
    cfg.llm.enabled = True
    cfg.llm.base_url = "https://example.invalid/v1"
    cfg.llm.api_key = "sk-test-key"
    cfg.llm.model = "test-model"
    app.state.manager.update_config(cfg)

    class FakeStreamResp:
        def __init__(self, lines, content_type="text/event-stream", body_bytes=b"") -> None:
            self._lines = lines
            self.headers = {"content-type": content_type}
            self._body_bytes = body_bytes

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self) -> None:
            return None

        def iter_lines(self):
            for ln in self._lines:
                yield ln

        def read(self) -> bytes:
            return self._body_bytes

    sse_lines = [
        ": keep-alive",
        'data: {"choices":[{"delta":{"content":"# 日报\\n"}}]}',
        'data: {"choices":[{"delta":{"content":"- 完成 v0.1.4"}}]}',
        "data: [DONE]",
    ]

    class FakeClient:
        def __init__(self, timeout=90.0) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            assert json["stream"] is True
            return FakeStreamResp(sse_lines)

    monkeypatch.setattr(httpx, "Client", FakeClient)

    client = TestClient(app)
    resp = client.post(
        "/api/report/generate-llm-stream",
        json={
            "report_type": "daily",
            "date": "2026-12-19",
            "custom_prompt": "简洁中文输出",
            "save_prompt": True,
        },
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    assert resp.headers.get("cache-control") == "no-cache"
    assert resp.headers.get("x-accel-buffering") == "no"
    assert app.state.manager.config.llm.report_prompt == "简洁中文输出"

    parsed_events = []
    for line in resp.text.splitlines():
        if line.startswith("data: "):
            parsed_events.append(json.loads(line[6:]))

    assert [e["type"] for e in parsed_events] == ["stage", "stage", "delta", "delta", "done"]
    assert parsed_events[-1]["markdown"] == "# 日报\n- 完成 v0.1.4"
    assert parsed_events[-1]["char_count"] == len("# 日报\n- 完成 v0.1.4")

    # Non-streaming JSON fallback
    class FakeJsonFallbackClient(FakeClient):
        def stream(self, method, url, headers=None, json=None):
            payload = {"choices": [{"message": {"content": "非流式回退结果"}}]}
            return FakeStreamResp(
                [],
                content_type="application/json",
                body_bytes=json_mod.dumps(payload, ensure_ascii=False).encode("utf-8"),
            )

    json_mod = json
    monkeypatch.setattr(httpx, "Client", FakeJsonFallbackClient)
    fb_events = list(summarizer.stream_report(date="2026-12-19"))
    assert fb_events[-1]["type"] == "done"
    assert fb_events[-1]["markdown"] == "非流式回退结果"
