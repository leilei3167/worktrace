"""Comprehensive unit tests for WorkTrace v0.1.5 backend features."""

from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import worktrace
from worktrace.collectors.feishu_collector import FeishuLocalCollector, _FeishuSession
from worktrace.collectors.git_file_collector import (
    GitCommitsCollector,
    detect_local_git_identity,
    discover_common_workspace_dirs,
    discover_git_repos,
)
from worktrace.collectors.input_collector import KeyboardBufferCollector, sanitize_input_text
from worktrace.collectors.manager import CollectorManager
from worktrace.collectors.ocr_collector import (
    _NOISE_OCR_PROCESSES,
    _VISUAL_PRIORITY_PROCESSES,
    _crop_feishu_right_pane,
    _is_visual_priority_process,
)
from worktrace.collectors.window_collector import WindowCollector
from worktrace.collectors import win32_utils
from worktrace.config import AppConfig
from worktrace.privacy import PrivacyGuard
from worktrace.services.aggregator import WorkAggregator
from worktrace.services.llm_summarizer import (
    LLMSummarizer,
    _backfill_card_times,
    _is_hollow_comm_card,
)
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


@pytest.fixture()
def env(tmp_path: Path):
    cfg = AppConfig()
    db = WorkTraceDB(tmp_path / "worktrace.db")
    privacy = PrivacyGuard(cfg)
    agg = WorkAggregator(db, data_dir=tmp_path)
    yield cfg, db, privacy, agg, tmp_path
    db.close()


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat()


def _today() -> str:
    return datetime.now().astimezone().date().isoformat()


def test_version_bumped_to_015(tmp_path: Path) -> None:
    assert worktrace.__version__ == "0.2.1"
    app = create_app(data_dir=tmp_path, start_collectors=False)
    assert app.version == "0.2.1"


def test_ocr_visual_priority_excludes_personal_wechat_and_crops_feishu() -> None:
    assert "feishu.exe" in _VISUAL_PRIORITY_PROCESSES
    assert "lark.exe" in _VISUAL_PRIORITY_PROCESSES
    assert "dingtalk.exe" in _VISUAL_PRIORITY_PROCESSES
    assert "wxwork.exe" in _VISUAL_PRIORITY_PROCESSES
    assert "weixin.exe" not in _VISUAL_PRIORITY_PROCESSES
    assert "wechat.exe" not in _VISUAL_PRIORITY_PROCESSES

    assert _is_visual_priority_process("Feishu.exe") is True
    assert _is_visual_priority_process("Lark.exe") is True
    assert _is_visual_priority_process("DingTalk.exe") is True
    assert _is_visual_priority_process("WXWork.exe") is True
    assert _is_visual_priority_process("Weixin.exe") is False
    assert _is_visual_priority_process("WeChat.exe") is False

    assert "snipaste.exe" in _NOISE_OCR_PROCESSES
    assert "searchhost.exe" in _NOISE_OCR_PROCESSES

    # Feishu wide window crops left 28%
    img = Image.new("RGB", (1000, 600), color=(255, 255, 255))
    cropped = _crop_feishu_right_pane(img, "Feishu.exe")
    assert cropped.width == 720
    assert cropped.height == 600
    cropped.close()

    # Non-Feishu window is not cropped
    same = _crop_feishu_right_pane(img, "Code.exe")
    assert same is img

    # Narrow Feishu window (< 700px) is not cropped
    narrow = Image.new("RGB", (600, 500), color=(255, 255, 255))
    same_narrow = _crop_feishu_right_pane(narrow, "lark.exe")
    assert same_narrow is narrow
    narrow.close()
    img.close()


def test_input_sanitizer_filters_zero_width_and_placeholders(env, monkeypatch) -> None:
    cfg, db, privacy, _, _ = env
    assert sanitize_input_text("\u200b\ufeff按住 右 Alt 说话") == ""
    assert sanitize_input_text("发送给 张三") == ""
    assert sanitize_input_text("按 Enter 发送") == ""
    assert sanitize_input_text("输入消息") == ""
    assert sanitize_input_text("Type a message") == ""
    assert sanitize_input_text("\u200b请帮忙看下 PR #42\ufeff") == "请帮忙看下 PR #42"

    col = KeyboardBufferCollector(cfg, db, privacy)
    monkeypatch.setattr(win32_utils, "now_iso", _now_iso)
    # Placeholder-only text must not be persisted
    res = col._persist_committed_text(
        hwnd=101,
        process_name="Feishu.exe",
        window_title="飞书",
        text="\u200b按住 右 Alt 说话\ufeff",
        reason="ime_commit",
    )
    assert res is None
    assert db.query_input_buffers() == []

    # Real text persists without zero-width chars
    res2 = col._persist_committed_text(
        hwnd=101,
        process_name="Feishu.exe",
        window_title="飞书",
        text="\u200b今天 16:00 评审 v0.1.5",
        reason="ime_commit",
    )
    assert res2 is not None
    rows = db.query_input_buffers()
    assert len(rows) == 1
    assert rows[0]["text_content"] == "今天 16:00 评审 v0.1.5"


def test_feishu_collector_skips_empty_or_generic_hollow_session(env) -> None:
    cfg, db, privacy, _, _ = env
    col = FeishuLocalCollector(cfg, db, privacy)
    ts = _now_iso()

    # Empty generic Feishu session -> skipped
    empty_sess = _FeishuSession(
        started_at=ts,
        last_seen_at=ts,
        category="chat",
        peer_or_channel="Feishu",
        window_title="Feishu",
    )
    assert col._persist_session(empty_sess) is None
    assert db.query_im_activities() == []

    # Generic peer with only short UI boilerplate (< 6 chars) -> skipped
    short_sess = _FeishuSession(
        started_at=ts,
        last_seen_at=ts,
        category="chat",
        peer_or_channel="飞书",
        window_title="飞书",
        uia_snippets=["未读", "置顶"],
    )
    assert col._persist_session(short_sess) is None
    assert db.query_im_activities() == []

    # Meaningful content -> persisted
    real_sess = _FeishuSession(
        started_at=ts,
        last_seen_at=ts,
        category="group_chat",
        peer_or_channel="研发同步群",
        window_title="研发同步群 - 飞书",
        uia_snippets=["讨论 WorkTrace v0.1.5 过滤策略与自动触发规则"],
    )
    row_id = col._persist_session(real_sess)
    assert row_id is not None
    assert len(db.query_im_activities()) == 1


def test_window_collector_skips_os_noise_titles(env, monkeypatch) -> None:
    cfg, db, privacy, _, _ = env
    col = WindowCollector(cfg, db, privacy)

    for noise_title in ("系统托盘溢出窗口", "搜索", "Search", "Program Manager"):
        info = win32_utils.WindowInfo(
            hwnd=1,
            pid=1,
            process_name="explorer.exe",
            app_name="Explorer",
            window_title=noise_title,
        )
        monkeypatch.setattr(win32_utils, "get_foreground_window_info", lambda i=info: i)
        monkeypatch.setattr(win32_utils, "get_idle_seconds", lambda: 0.0)
        monkeypatch.setattr(win32_utils, "extract_browser_url", lambda h, p: "")
        out = col._collect_once()
        assert out.get("skipped") == "noise_window"

    assert db.query_window_events() == []


def test_delete_work_card_db_and_rest_api(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    db: WorkTraceDB = app.state.db
    day = _today()
    card_id = db.insert_work_card(
        date=day,
        start_time="10:00",
        end_time="10:30",
        title="待删除卡片",
        category="coding",
        project="worktrace",
        summary="测试单张工作卡片删除与搜索索引清理",
        generated_by="llm:test",
    )
    assert db.search("待删除卡片", sources=["work_card"])

    with TestClient(app) as client:
        resp = client.delete(f"/api/work-cards/{card_id}")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "deleted_id": card_id}

        resp_404 = client.delete(f"/api/work-cards/{card_id}")
        assert resp_404.status_code == 404

        assert db.query_work_cards(start_date=day, end_date=day) == []
        assert db.search("待删除卡片", sources=["work_card"]) == []


def test_llm_filters_passthrough_windows_hollow_cards_and_backfills_time(env, monkeypatch) -> None:
    cfg, db, _, agg, _ = env
    cfg.llm.enabled = True
    cfg.llm.base_url = "http://127.0.0.1:11434/v1"
    cfg.llm.model = "qwen-test"

    assert _is_hollow_comm_card(
        {
            "title": "飞书消息",
            "category": "communication",
            "summary": "在飞书查看回复消息",
        }
    ) is True
    assert _is_hollow_comm_card(
        {
            "title": "飞书沟通",
            "category": "communication",
            "summary": "与张三讨论 v0.1.5 需求评审与发布计划",
        }
    ) is False

    cards = _backfill_card_times(
        [{"title": "开发", "start_time": "", "end_time": "", "summary": "ok"}],
        "09:15",
        "10:45",
    )
    assert cards[0]["start_time"] == "09:15"
    assert cards[0]["end_time"] == "10:45"

    day = _today()
    now_dt = datetime.now().astimezone()
    t1 = (now_dt - timedelta(minutes=5)).isoformat()
    t2 = (now_dt - timedelta(minutes=4)).isoformat()

    # Pass-through < 60s window (no corroborating evidence)
    db.upsert_window_heartbeat(
        timestamp=t1,
        process_name="Code.exe",
        app_name="VS Code",
        window_title="brief glance",
        category="coding",
    )
    # Noise OS utility
    db.upsert_window_heartbeat(
        timestamp=t1,
        process_name="Snipaste.exe",
        app_name="Snipaste",
        window_title="Snip",
        category="other",
    )
    # Meaningful > 60s window
    row_id = db.upsert_window_heartbeat(
        timestamp=t1,
        process_name="chrome.exe",
        app_name="Chrome",
        window_title="FastAPI Docs",
        category="browser",
    )
    with db._write_lock:
        db._get_conn().execute(
            "UPDATE window_events SET duration_sec = 180.0, ended_at = ? WHERE id = ?",
            (t2, row_id),
        )
        db._get_conn().commit()

    captured_payload: dict = {}

    class _FakeResp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                [
                                    {
                                        "title": "飞书查看消息",
                                        "category": "communication",
                                        "summary": "在飞书查看回复消息",
                                        "start_time": "",
                                        "end_time": "",
                                    },
                                    {
                                        "title": "查阅 FastAPI 文档",
                                        "category": "research",
                                        "project": "worktrace",
                                        "summary": "研究 FastAPI 路由与依赖注入写法",
                                        "start_time": "",
                                        "end_time": "",
                                        "key_outputs": ["确定 DELETE 路由设计"],
                                    },
                                ],
                                ensure_ascii=False,
                            )
                        }
                    }
                ]
            }

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, headers=None, json=None):
            captured_payload.update(json or {})
            return _FakeResp()

    import httpx

    monkeypatch.setattr(httpx, "Client", _FakeClient)

    summarizer = LLMSummarizer(cfg, db, agg)
    res = summarizer.extract_activity_summary(date=day, window_minutes=30)
    assert res["ok"] is True
    # Only the non-hollow card survives, and missing times are backfilled
    assert res["cards_created"] == 1
    saved = res["cards"][0]
    assert saved["title"] == "查阅 FastAPI 文档"
    assert saved["start_time"] != ""
    assert saved["end_time"] != ""

    # Verify pass-through Code.exe & Snipaste.exe were excluded from prompt context
    user_text = captured_payload["messages"][1]["content"]
    assert "Snipaste" not in user_text
    assert "brief glance" not in user_text
    assert "FastAPI Docs" in user_text


def test_git_author_filter_workspace_discovery_and_defaults_api(tmp_path: Path, monkeypatch) -> None:
    # Build mock home layout with depth-2 repo
    home = tmp_path / "home"
    code_dir = home / "code"
    group_dir = code_dir / "team"
    repo_dir = group_dir / "demo-repo"
    repo_dir.mkdir(parents=True)

    def _git(args: list[str], env_extra: dict[str, str] | None = None) -> None:
        import os

        run_env = os.environ.copy()
        if env_extra:
            run_env.update(env_extra)
        subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            check=True,
            capture_output=True,
            env=run_env,
        )

    _git(["init"])
    (repo_dir / "a.txt").write_text("one", encoding="utf-8")
    _git(["add", "a.txt"])
    _git(
        ["commit", "-m", "Alice commit"],
        {"GIT_AUTHOR_NAME": "Alice Dev", "GIT_AUTHOR_EMAIL": "alice@example.com", "GIT_COMMITTER_NAME": "Alice Dev", "GIT_COMMITTER_EMAIL": "alice@example.com"},
    )
    (repo_dir / "b.txt").write_text("two", encoding="utf-8")
    _git(["add", "b.txt"])
    _git(
        ["commit", "-m", "Bob teammate commit"],
        {"GIT_AUTHOR_NAME": "Bob Peer", "GIT_AUTHOR_EMAIL": "bob@example.com", "GIT_COMMITTER_NAME": "Bob Peer", "GIT_COMMITTER_EMAIL": "bob@example.com"},
    )

    repos = discover_git_repos([str(code_dir)], max_depth=2)
    assert repo_dir.resolve() in repos

    suggested = discover_common_workspace_dirs(home_dir=home)
    assert str(code_dir.resolve()) in suggested

    cfg = AppConfig()
    cfg.watched_dirs = [str(code_dir)]
    cfg.collectors.git_commits.author_filter = ""
    db = WorkTraceDB(tmp_path / "git.db")
    privacy = PrivacyGuard(cfg)

    monkeypatch.setattr(
        "worktrace.collectors.git_file_collector.detect_local_git_identity",
        lambda: {"name": "Alice Dev", "email": "alice@example.com"},
    )
    collector = GitCommitsCollector(cfg, db, privacy)
    result = collector._collect_once()
    assert result["repos_scanned"] == 1
    assert result["commits_inserted"] == 1

    events = db.query_git_and_file_events(event_type="git_commit")
    assert len(events) == 1
    assert events[0]["title_or_path"] == "Alice commit"
    assert "Bob teammate commit" not in events[0]["title_or_path"]
    db.close()

    # Test GET /api/git/defaults
    app = create_app(data_dir=tmp_path / "web", start_collectors=False)
    monkeypatch.setattr(
        "worktrace.collectors.git_file_collector.discover_common_workspace_dirs",
        lambda home_dir=None: [str(code_dir.resolve())],
    )
    with TestClient(app) as client:
        resp = client.get("/api/git/defaults")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["detected_author"] == "Alice Dev"
        assert payload["detected_email"] == "alice@example.com"
        assert str(code_dir.resolve()) in payload["suggested_dirs"]
        assert str(repo_dir.resolve()) in payload["detected_repos"]


def test_dual_condition_smart_auto_trigger(env, monkeypatch) -> None:
    cfg, db, privacy, agg, tmp_path = env
    cfg.llm.enabled = True
    cfg.llm.assist_extraction = True
    cfg.llm.use_multimodal = False
    cfg.llm.min_events_to_trigger = 5
    cfg.llm.min_trigger_interval_min = 5  # backend must clamp to >= 10 minutes!

    mgr = CollectorManager(cfg, db, privacy, data_dir=tmp_path, aggregator=agg)
    extract_spy = MagicMock(return_value={"ok": True, "cards_created": 0, "cards": []})
    mgr.llm_summarizer.extract_activity_summary = extract_spy  # type: ignore[method-assign]
    monkeypatch.setattr(
        win32_utils,
        "get_foreground_window_info",
        lambda: win32_utils.WindowInfo(
            hwnd=1, pid=1, process_name="chrome.exe", app_name="Chrome", window_title="Docs"
        ),
    )
    monkeypatch.setattr(win32_utils, "is_focused_control_password", lambda: False)
    monkeypatch.setattr(win32_utils, "extract_browser_url", lambda h, p: "")

    # 1. Right after startup: neither interval nor event count met
    mgr._run_maintenance_step()
    assert extract_spy.call_count == 0
    st = mgr.status()["llm_auto_trigger"]
    assert st["enabled"] is True
    assert st["min_interval_sec"] == 600  # enforced max(10, 5) * 60
    assert st["min_events_to_trigger"] == 5

    # 2. Insert 6 new meaningful events, but only 1 minute elapsed -> must NOT fire
    past_iso = (datetime.now().astimezone() - timedelta(minutes=2)).isoformat()
    mgr._last_auto_llm_iso = past_iso
    mgr._last_auto_llm_ts = time.monotonic() - 60.0
    for i in range(6):
        db.insert_ocr_record(
            captured_at=(datetime.now().astimezone() - timedelta(seconds=10 - i)).isoformat(),
            process_name="chrome.exe",
            window_title=f"Page {i}",
            ocr_text=f"meaningful text block {i}",
        )
    assert db.count_activities_since(past_iso) == 6
    mgr._run_maintenance_step()
    assert extract_spy.call_count == 0

    # 3. Simulate >= 10 minutes elapsed, but reset events to 2 (< 5) -> must NOT fire
    mgr._last_auto_llm_ts = time.monotonic() - 601.0
    mgr._last_auto_llm_iso = datetime.now().astimezone().isoformat()
    for i in range(2):
        db.insert_ocr_record(
            captured_at=(datetime.now().astimezone() + timedelta(seconds=1 + i)).isoformat(),
            process_name="chrome.exe",
            window_title=f"New Page {i}",
            ocr_text=f"fresh text block {i}",
        )
    mgr._run_maintenance_step()
    assert extract_spy.call_count == 0

    # 4. Now BOTH >= 10 minutes elapsed AND >= 5 new events -> MUST fire once!
    mgr._last_auto_llm_ts = time.monotonic() - 605.0
    mgr._last_auto_llm_iso = past_iso
    mgr._run_maintenance_step()
    assert extract_spy.call_count == 1
    assert mgr.status()["llm_auto_trigger"]["last_triggered_at"] is not None

    # 5. Immediately calling again must NOT re-fire (cooldown reset)
    mgr._run_maintenance_step()
    assert extract_spy.call_count == 1
