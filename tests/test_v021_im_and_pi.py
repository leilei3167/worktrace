"""Tests for WorkTrace v0.2.1: IM participation defense, casual browser denoise, and Pi Agent support."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import httpx
import pytest

import worktrace
from worktrace.collectors import win32_utils
from worktrace.collectors.ai_agent_collector import AIAgentCollector, PiAgentParser
from worktrace.collectors.feishu_collector import FeishuLocalCollector, _FeishuSession
from worktrace.collectors.input_collector import KeyboardBufferCollector, sanitize_input_text
from worktrace.config import AppConfig, UserProfileConfig
from worktrace.mcp_server import create_mcp_server
from worktrace.privacy import PrivacyGuard
from worktrace.services.aggregator import WorkAggregator
from worktrace.services.llm_summarizer import LLMSummarizer, _is_casual_short_browser
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


def _make_fake_httpx_client(captured: list[dict[str, Any]], reply_json: str = "[]"):
    class _FakeResponse:
        status_code = 200
        headers = {"content-type": "application/json"}

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "choices": [{"message": {"content": reply_json}}],
            }

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "_FakeClient":
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def post(self, url: str, headers: dict[str, str] | None = None, json: dict[str, Any] | None = None):
            captured.append({"url": url, "headers": headers or {}, "json": json or {}})
            return _FakeResponse()

    return _FakeClient


# 1. Version & Config defaults
def test_v021_version_and_config_defaults(tmp_path: Path) -> None:
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    assert worktrace.__version__ == "0.2.2"
    assert 'version = "0.2.2"' in pyproject.read_text(encoding="utf-8")

    cfg = AppConfig()
    assert cfg.user_profile == UserProfileConfig()
    assert cfg.user_profile.display_name == ""
    assert cfg.user_profile.aliases == []
    assert cfg.collectors.ai_agents.pi is True
    assert cfg.llm.im_card_policy == "participated_only"

    app = create_app(data_dir=tmp_path)
    assert app.version == "0.2.2"


# 2. win32_utils.get_focused_control_text guards
def test_v021_get_focused_control_text_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    class _PatternId:
        ValuePattern = 1
        TextPattern = 2

    class _FakePattern:
        def __init__(self, value: str = "", is_read_only: bool = False) -> None:
            self.Value = value
            self.IsReadOnly = is_read_only

    class _FakeCtrl:
        def __init__(
            self,
            control_type: str = "",
            value: str = "",
            is_read_only: bool = False,
            is_password: bool = False,
        ) -> None:
            self.ControlTypeName = control_type
            self.IsPassword = is_password
            self._pat = _FakePattern(value=value, is_read_only=is_read_only)

        def GetPattern(self, pid: int) -> Any:
            if pid == _PatternId.ValuePattern:
                return self._pat
            return None

    state: dict[str, Any] = {"ctrl": None}

    fake_auto = types.SimpleNamespace(
        PatternId=_PatternId,
        GetFocusedControl=lambda: state["ctrl"],
    )
    monkeypatch.setattr(win32_utils, "_get_uia", lambda: fake_auto)

    # Non-editable control type rejected
    state["ctrl"] = _FakeCtrl(control_type="ListItemControl", value="某条群聊消息")
    assert win32_utils.get_focused_control_text() == ("", False)

    # Read-only ValuePattern skipped
    state["ctrl"] = _FakeCtrl(control_type="EditControl", value="只读内容", is_read_only=True)
    assert win32_utils.get_focused_control_text() == ("", False)

    # Internal non-input URLs rejected
    state["ctrl"] = _FakeCtrl(
        control_type="EditControl",
        value="file:///C:/Users/demo/App/WebContent/merge-message-viewer/index.html",
    )
    assert win32_utils.get_focused_control_text() == ("", False)
    state["ctrl"] = _FakeCtrl(control_type="EditControl", value="chrome://settings/privacy")
    assert win32_utils.get_focused_control_text() == ("", False)

    # Normal editable control & mock with empty ControlTypeName still work
    state["ctrl"] = _FakeCtrl(control_type="EditControl", value="请帮忙看下接口")
    assert win32_utils.get_focused_control_text() == ("请帮忙看下接口", False)
    state["ctrl"] = _FakeCtrl(control_type="", value="兼容旧模拟控件")
    assert win32_utils.get_focused_control_text() == ("兼容旧模拟控件", False)


# 3. sanitize_input_text & Real Typing Gate
def test_v021_sanitize_and_typing_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert sanitize_input_text("\u200b按住\n右 Alt\n说话\ufeff") == ""
    assert sanitize_input_text("Message Input") == ""
    assert sanitize_input_text("file:///C:/foo/app/webcontent/index.html") == ""
    assert sanitize_input_text("devtools://devtools/bundled/inspector.html") == ""
    assert sanitize_input_text("发送给 项目研发群") == ""
    assert sanitize_input_text("按住\n右 Alt\n请帮忙确认下排期\n说话") == "请帮忙确认下排期"

    cfg = AppConfig()
    cfg.collectors.keyboard_buffer.capture_raw_keys = False
    cfg.collectors.keyboard_buffer.idle_flush_sec = 0.0
    db = WorkTraceDB(tmp_path / "gate.db")
    privacy = PrivacyGuard(cfg)
    collector = KeyboardBufferCollector(cfg, db, privacy)

    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: win32_utils.WindowInfo(
            hwnd=101, pid=1, process_name="feishu.exe", app_name="Feishu", window_title="研发群"
        ),
    )
    monkeypatch.setattr(
        win32_utils,
        "get_focused_control_text",
        lambda timeout_sec=0.12: ("看起来像输入框的文本", False),
    )

    # Without any real typing, non-typing key (alt) must NOT arm the typing gate
    collector.handle_special_key("alt")
    collector._collect_once()
    collector._collect_once()
    assert db.query_input_buffers(limit=10) == []

    # Pressing a real char arms the gate even when capture_raw_keys=False
    collector.handle_key_char("a")
    monkeypatch.setattr(
        win32_utils,
        "get_focused_control_text",
        lambda timeout_sec=0.12: ("确认下今天的上线计划", False),
    )
    collector._collect_once()
    collector._collect_once()
    rows = db.query_input_buffers(limit=10)
    assert len(rows) == 1
    assert rows[0]["text_content"] == "确认下今天的上线计划"


# 4. FeishuLocalCollector read-only viewer & sanitized correlation
def test_v021_feishu_readonly_viewer_and_correlation(tmp_path: Path) -> None:
    cfg = AppConfig()
    db = WorkTraceDB(tmp_path / "feishu.db")
    privacy = PrivacyGuard(cfg)
    collector = FeishuLocalCollector(cfg, db, privacy)

    ts = "2026-12-21T10:00:00+08:00"
    db.insert_input_buffer(
        started_at=ts,
        ended_at=ts,
        process_name="feishu.exe",
        window_title="合并转发",
        text_content="这段误采文本不应把只读窗口标成 mixed",
        flush_reason="ime_commit",
    )
    db.insert_input_buffer(
        started_at=ts,
        ended_at=ts,
        process_name="feishu.exe",
        window_title="项目群",
        text_content="\u200b按住 右 Alt 说话\ufeff",
        flush_reason="ime_commit",
    )

    # Read-only viewer session must ignore correlated input_buffers and stay direction='viewed'
    ro_sess = _FeishuSession(
        started_at=ts,
        last_seen_at="2026-12-21T10:02:00+08:00",
        category="chat",
        peer_or_channel="张三和李四的会话记录",
        window_title="张三和李四的会话记录 - 飞书",
        uia_snippets=["讨论了上线时间安排"],
    )
    ro_id = collector._persist_session(ro_sess)
    assert ro_id is not None

    # Normal chat with only placeholder input_buffer should also be 'viewed'
    ph_sess = _FeishuSession(
        started_at=ts,
        last_seen_at="2026-12-21T10:01:00+08:00",
        category="group_chat",
        peer_or_channel="产品反馈群",
        window_title="产品反馈群 - 飞书",
        uia_snippets=["有人提了一个导出问题"],
    )
    # Remove the real误采 row first so only placeholder remains for this check
    db._get_conn().execute("DELETE FROM input_buffers WHERE text_content LIKE '%误采%'")
    db._get_conn().commit()
    ph_id = collector._persist_session(ph_sess)
    assert ph_id is not None

    rows = db.query_im_activities(start_date="2026-12-21", end_date="2026-12-21", limit=10)
    by_id = {r["id"]: r for r in rows}
    assert by_id[ro_id]["direction"] == "viewed"
    assert "[Typed]" not in by_id[ro_id]["summary_text"]
    assert by_id[ph_id]["direction"] == "viewed"
    assert "[Typed]" not in by_id[ph_id]["summary_text"]


# 5. Signal snapshot counts only participated IM activities
def test_v021_signal_snapshot_excludes_passive_im(tmp_path: Path) -> None:
    db = WorkTraceDB(tmp_path / "sig.db")
    base_iso = "2026-12-21T09:00:00+08:00"

    # Passive viewed chat -> 0
    db.insert_im_activity(
        timestamp="2026-12-21T09:10:00+08:00",
        ended_at="2026-12-21T09:12:00+08:00",
        duration_sec=120.0,
        platform="feishu",
        source_mode="local_uia",
        category="group_chat",
        peer_or_channel="闲聊大群",
        summary_text="[Screen] 同事们在聊午饭吃什么",
        direction="viewed",
    )
    snap1 = db.get_activity_signal_snapshot(base_iso)
    assert snap1["im_activities"] == 0
    assert snap1["signal_score"] == 0

    # Participated chat (sent) -> +1
    db.insert_im_activity(
        timestamp="2026-12-21T09:20:00+08:00",
        ended_at="2026-12-21T09:21:00+08:00",
        duration_sec=60.0,
        platform="feishu",
        source_mode="local_uia",
        category="chat",
        peer_or_channel="后端负责人",
        summary_text="[Typed] 接口字段已经对齐完成",
        direction="sent",
    )
    # Doc reading >= 60s -> +1
    db.insert_im_activity(
        timestamp="2026-12-21T09:30:00+08:00",
        ended_at="2026-12-21T09:32:00+08:00",
        duration_sec=120.0,
        platform="feishu",
        source_mode="local_uia",
        category="doc",
        peer_or_channel="架构设计文档",
        summary_text="阅读并核对了缓存失效方案",
        direction="viewed",
    )
    snap2 = db.get_activity_signal_snapshot(base_iso)
    assert snap2["im_activities"] == 2
    assert snap2["signal_score"] > 0


# 6. LLMSummarizer IM policies, typed/screen split, OCR sync filter & casual browser denoise
def test_v021_llm_im_policies_and_browser_denoise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = AppConfig()
    cfg.llm.enabled = True
    cfg.llm.base_url = "https://example.invalid/v1"
    cfg.llm.api_key = "test-key-placeholder"
    cfg.llm.model = "mock-model"
    cfg.user_profile = UserProfileConfig(display_name="小明", aliases=["xiaoming"])

    db = WorkTraceDB(tmp_path / "llm.db")
    agg = WorkAggregator(db, data_dir=tmp_path)
    date_str = "2026-12-21"

    # Passive viewed IM (not mentioning user)
    db.insert_im_activity(
        timestamp=f"{date_str}T10:00:00+08:00",
        ended_at=f"{date_str}T10:01:00+08:00",
        duration_sec=60.0,
        platform="feishu",
        source_mode="local_uia",
        category="group_chat",
        peer_or_channel="无关群聊",
        summary_text="[Screen] 同事A：今天下午讨论部署",
        direction="viewed",
    )
    # Passive viewed IM mentioning user
    db.insert_im_activity(
        timestamp=f"{date_str}T10:05:00+08:00",
        ended_at=f"{date_str}T10:06:00+08:00",
        duration_sec=60.0,
        platform="feishu",
        source_mode="local_uia",
        category="group_chat",
        peer_or_channel="发布群",
        summary_text="[Screen] @小明 请确认回滚脚本",
        direction="viewed",
    )
    # Participated IM with typed + screen
    db.insert_im_activity(
        timestamp=f"{date_str}T10:10:00+08:00",
        ended_at=f"{date_str}T10:12:00+08:00",
        duration_sec=120.0,
        platform="feishu",
        source_mode="local_uia",
        category="group_chat",
        peer_or_channel="研发群",
        summary_text="[Typed] 我已经修复了空指针\n[Screen] 同事B：收到，我来回归",
        direction="mixed",
    )
    # Uncorroborated IM screen OCR (no nearby input_buffer)
    db.insert_ocr_record(
        captured_at=f"{date_str}T10:15:00+08:00",
        process_name="feishu.exe",
        window_title="某个群",
        ocr_text="这里是一段没有任何用户输入的群聊截图文字",
        frame_hash="deadbeef",
    )
    # Short casual browser reading (< 5 min, non-dev)
    w1 = db.upsert_window_heartbeat(
        timestamp=f"{date_str}T10:20:00+08:00",
        process_name="chrome.exe",
        app_name="Google Chrome",
        window_title="今日热点新闻精选",
        url="https://news.example.com/hot/123",
        category="browser",
    )
    db._get_conn().execute(
        "UPDATE window_events SET ended_at = ?, duration_sec = ? WHERE id = ?",
        (f"{date_str}T10:22:00+08:00", 120.0, w1),
    )
    # Short dev browser reading (< 5 min, docs keyword) -> must be KEPT
    w2 = db.upsert_window_heartbeat(
        timestamp=f"{date_str}T10:25:00+08:00",
        process_name="chrome.exe",
        app_name="Google Chrome",
        window_title="FastAPI Docs",
        url="https://fastapi.tiangolo.com/tutorial/",
        category="browser",
    )
    db._get_conn().execute(
        "UPDATE window_events SET ended_at = ?, duration_sec = ? WHERE id = ?",
        (f"{date_str}T10:28:00+08:00", 180.0, w2),
    )
    db._get_conn().commit()

    # Check browser denoise helper directly
    assert (
        _is_casual_short_browser(
            {"process_name": "chrome.exe", "duration_sec": 120.0, "window_title": "今日热点新闻", "url": "https://news.example.com"},
            set(),
        )
        is True
    )
    assert (
        _is_casual_short_browser(
            {"process_name": "chrome.exe", "duration_sec": 180.0, "window_title": "FastAPI Docs", "url": "https://fastapi.tiangolo.com"},
            set(),
        )
        is False
    )

    captured: list[dict[str, Any]] = []
    monkeypatch.setattr(httpx, "Client", _make_fake_httpx_client(captured, "[]"))

    # 1) Default policy: participated_only
    summarizer = LLMSummarizer(cfg, db, agg)
    res = summarizer.extract_activity_summary(date=date_str, since_iso=f"{date_str}T09:00:00+08:00")
    assert res["ok"] is True
    user_payload_str = captured[-1]["json"]["messages"][1]["content"]
    assert "无关群聊" not in user_payload_str
    assert "发布群" not in user_payload_str
    assert "研发群" in user_payload_str
    assert '"my_messages": "我已经修复了空指针"' in user_payload_str
    assert '"screen_context_others": "同事B：收到，我来回归"' in user_payload_str
    assert '"display_name": "小明"' in user_payload_str
    assert "没有任何用户输入的群聊截图文字" not in user_payload_str
    assert "今日热点新闻精选" not in user_payload_str
    assert "FastAPI Docs" in user_payload_str

    # 2) Policy: include_mentioned
    cfg.llm.im_card_policy = "include_mentioned"
    summarizer.update_config(cfg)
    summarizer.extract_activity_summary(date=date_str, since_iso=f"{date_str}T09:00:00+08:00")
    user_payload_str2 = captured[-1]["json"]["messages"][1]["content"]
    assert "无关群聊" not in user_payload_str2
    assert "发布群" in user_payload_str2
    assert '"participation": "mentioned_only"' in user_payload_str2

    # 3) Policy: all
    cfg.llm.im_card_policy = "all"
    summarizer.update_config(cfg)
    summarizer.extract_activity_summary(date=date_str, since_iso=f"{date_str}T09:00:00+08:00")
    user_payload_str3 = captured[-1]["json"]["messages"][1]["content"]
    assert "无关群聊" in user_payload_str3
    assert '"participation": "viewed_only"' in user_payload_str3


# 7. PiAgentParser & AIAgentCollector & MCP docstring
def test_v021_pi_agent_parser_and_collector(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent_dir = tmp_path / "pi_home"
    sess_dir = agent_dir / "sessions" / "proj-a"
    sess_dir.mkdir(parents=True)
    log_file = sess_dir / "session-1.jsonl"
    lines = [
        {
            "type": "session",
            "id": "pi-sess-001",
            "cwd": "C:/repo/demo",
            "timestamp": "2026-12-21T08:00:00Z",
        },
        {
            "type": "model_change",
            "modelId": "claude-sonnet-4",
            "timestamp": "2026-12-21T08:00:01Z",
        },
        {
            "type": "message",
            "timestamp": "2026-12-21T08:00:02Z",
            "message": {"role": "system", "content": "system prompt"},
        },
        {
            "type": "message",
            "timestamp": "2026-12-21T08:01:00Z",
            "message": {
                "role": "user",
                "content": '<skill name="tdd" path="/x">huge body</skill>\n请帮我写单元测试',
            },
        },
        {
            "type": "message",
            "timestamp": "2026-12-21T08:01:10Z",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "secret thought"},
                    {"type": "toolCall", "id": "tc1", "name": "read"},
                    {"type": "text", "text": "好的，我来添加测试。"},
                ],
            },
        },
        {
            "type": "message",
            "timestamp": "2026-12-21T08:01:12Z",
            "message": {"role": "toolResult", "content": "tool output"},
        },
        {
            "type": "message",
            "timestamp": "2026-12-21T08:02:00Z",
            "message": {
                "role": "user",
                "content": '<skill name="review">only skill block</skill>',
            },
        },
        {
            "type": "message",
            "timestamp": "2026-12-21T08:02:05Z",
            "message": {
                "role": "assistant",
                "model": "gpt-5",
                "content": [{"type": "text", "text": "代码审查完成。"}],
            },
        },
    ]
    log_file.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines), encoding="utf-8")

    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent_dir))
    parser = PiAgentParser()
    discovered = parser.discover_files()
    assert discovered == [log_file]

    parsed = parser.parse_file(log_file)
    assert len(parsed) == 1
    sess = parsed[0]
    assert sess.tool == "pi"
    assert sess.external_id == "pi-sess-001"
    assert sess.workspace_path == "C:/repo/demo"
    assert len(sess.turns) == 2
    assert sess.turns[0].user_prompt == "请帮我写单元测试"
    assert sess.turns[0].assistant_reply == "好的，我来添加测试。"
    assert sess.turns[0].model == "claude-sonnet-4"
    assert sess.turns[1].user_prompt == "[skill:review]"
    assert sess.turns[1].assistant_reply == "代码审查完成。"
    assert sess.turns[1].model == "gpt-5"

    # Collector integration
    cfg = AppConfig()
    cfg.collectors.ai_agents.agy = False
    cfg.collectors.ai_agents.dsh = False
    cfg.collectors.ai_agents.codex = False
    cfg.collectors.ai_agents.claude = False
    cfg.collectors.ai_agents.pi = True
    db = WorkTraceDB(tmp_path / "pi.db")
    collector = AIAgentCollector(cfg, db, PrivacyGuard(cfg))
    result = collector._collect_once()
    assert result["sessions_updated"] == 1
    assert result["turns_saved"] == 2

    # MCP docstring mentions Pi Agent
    mcp = create_mcp_server(db=db)
    tool_fn = mcp._tool_manager._tools["get_ai_sessions"].fn
    assert "Pi" in (tool_fn.__doc__ or "")
