"""End-to-end tests for WorkTrace pipeline, Web API, real MCP stdio subprocess, tray, and CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image

from worktrace.config import AppConfig, RedactionRule, save_config
from worktrace.main import build_arg_parser
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB
from worktrace.tray import WorkTraceTrayApp, create_tray_icon_image
from worktrace.web.app import create_app


def _today_and_tz() -> tuple[str, str]:
    now = datetime.now().astimezone()
    today = now.date().isoformat()
    offset = now.strftime("%z")
    tz_suffix = f"{offset[:3]}:{offset[3:]}" if len(offset) == 5 else "+08:00"
    return today, tz_suffix


def _seed_e2e_db(db: WorkTraceDB, privacy: PrivacyGuard) -> str:
    today, tz_suffix = _today_and_tz()
    ts = f"{today}T09:30:00{tz_suffix}"

    # 1. Window heartbeat
    db.upsert_window_heartbeat(
        timestamp=ts,
        process_name="Code.exe",
        app_name="VS Code",
        window_title="tray.py - worktrace",
        category="coding",
        is_afk=False,
        project_hint="worktrace",
    )

    # 2. UIA / OCR record (redacted)
    raw_ocr = "正在调试 WorkTrace 托盘菜单与日报汇总接口"
    db.insert_ocr_record(
        captured_at=f"{today}T09:35:00{tz_suffix}",
        process_name="Code.exe",
        window_title="tray.py - worktrace",
        ocr_text=privacy.redact(raw_ocr),
        capture_method="uia_semantic",
    )

    # 3. Redacted keyboard input
    raw_input = "配置测试密钥 sk-secret1234567890abcdef 并完成本地工作流联调"
    db.insert_input_buffer(
        started_at=f"{today}T09:40:00{tz_suffix}",
        ended_at=f"{today}T09:40:12{tz_suffix}",
        process_name="Code.exe",
        window_title="tray.py - worktrace",
        text_content=privacy.redact(raw_input),
    )

    # 4. Feishu chat & mail
    db.insert_im_activity(
        timestamp=f"{today}T10:00:00{tz_suffix}",
        platform="feishu",
        source_mode="local_uia",
        category="group_chat",
        peer_or_channel="WorkTrace 核心研发群",
        summary_text="确认了系统托盘与 MCP stdio 联调验收标准",
        direction="mixed",
    )
    db.insert_im_activity(
        timestamp=f"{today}T10:20:00{tz_suffix}",
        platform="feishu_mail",
        source_mode="openapi",
        category="mail",
        peer_or_channel="pm@example.com",
        summary_text="周报模板与隐私脱敏说明邮件",
        direction="incoming",
    )

    # 5. AI session + turn
    sess_id = db.upsert_ai_session(
        tool="agy",
        external_id="e2e-sess-001",
        title="实现 WorkTrace 托盘与 E2E 测试",
        workspace_path="C:/projects/worktrace",
        started_at=f"{today}T10:30:00{tz_suffix}",
        updated_at=f"{today}T10:35:00{tz_suffix}",
    )
    db.replace_ai_turns(
        session_id=sess_id,
        turns=[
            {
                "turn_index": 0,
                "timestamp": f"{today}T10:31:00{tz_suffix}",
                "user_prompt": "请完善 Windows 托盘与端到端测试",
                "assistant_reply": "已完成托盘菜单、启动脚本与端到端验证。",
                "model": "gpt-4o",
            }
        ],
    )

    # 6. Git commit
    db.insert_git_or_file_event(
        timestamp=f"{today}T11:00:00{tz_suffix}",
        event_type="git_commit",
        repo_or_root="C:/projects/worktrace",
        branch="main",
        commit_hash="deadbeef1234",
        author="dev",
        title_or_path="feat: 完成托盘应用与 E2E 测试",
    )

    return today


def test_e2e_pipeline_memory_and_web_api(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("WORKTRACE_DATA_DIR", str(tmp_path))

    cfg = AppConfig()
    cfg.privacy.redaction_rules.append(
        RedactionRule(
            name="sk_token",
            pattern=r"sk-[A-Za-z0-9]+",
            replacement="[REDACTED]",
            enabled=True,
        )
    )
    save_config(cfg, data_dir=tmp_path)

    app = create_app(data_dir=tmp_path, start_collectors=False)
    with TestClient(app) as client:
        today = _seed_e2e_db(app.state.db, app.state.privacy)

        # Verify PrivacyGuard redaction on input_buffer
        search_secret = client.get("/api/search", params={"q": "sk-secret1234567890abcdef"})
        assert search_secret.status_code == 200
        assert search_secret.json()["results"] == []

        search_redacted = client.get("/api/search", params={"q": "本地工作流联调"})
        assert search_redacted.status_code == 200
        hits = search_redacted.json()["results"]
        assert len(hits) >= 1
        hit_blob = json.dumps(hits[0], ensure_ascii=False)
        assert "[REDACTED" in hit_blob
        assert "sk-secret1234567890abcdef" not in hit_blob

        # Generate daily Markdown memory via aggregator
        memory_path = app.state.aggregator.write_daily_memory(today)
        assert memory_path.exists()
        memory_text = memory_path.read_text(encoding="utf-8")
        assert today in memory_text
        assert "WorkTrace 核心研发群" in memory_text
        assert "完成托盘应用与 E2E 测试" in memory_text

        # Dashboard API
        dash_resp = client.get(f"/api/dashboard?date={today}")
        assert dash_resp.status_code == 200
        dash = dash_resp.json()
        assert dash["date"] == today
        assert len(dash["summary"]["ai_sessions"]) == 1
        assert len(dash["summary"]["git_commits"]) == 1
        assert len(dash["summary"]["im_activities"]) == 2

        # Daily & Weekly report API
        daily_resp = client.get(f"/api/report?report_type=daily&date={today}")
        assert daily_resp.status_code == 200
        daily_data = daily_resp.json()
        assert daily_data["report_type"] == "daily"
        assert "实现 WorkTrace 托盘与 E2E 测试" in daily_data["markdown_draft"]

        weekly_resp = client.get(f"/api/report?report_type=weekly&date={today}")
        assert weekly_resp.status_code == 200
        weekly_data = weekly_resp.json()
        assert weekly_data["report_type"] == "weekly"
        assert "WorkTrace 核心研发群" in weekly_data["markdown_draft"]

        # Chinese search API
        zh_search = client.get("/api/search", params={"q": "托盘菜单"})
        assert zh_search.status_code == 200
        assert len(zh_search.json()["results"]) >= 1


def test_e2e_mcp_stdio_real_subprocess(tmp_path: Path) -> None:
    cfg = AppConfig()
    save_config(cfg, data_dir=tmp_path)
    db = WorkTraceDB(tmp_path / "worktrace.db")
    privacy = PrivacyGuard(cfg)
    today = _seed_e2e_db(db, privacy)
    db.close()

    env = os.environ.copy()
    env["WORKTRACE_DATA_DIR"] = str(tmp_path)
    env["PYTHONUTF8"] = "1"

    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "worktrace-e2e", "version": "0.1.0"},
            },
        },
        {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {},
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "get_work_summary",
                "arguments": {"start_date": today, "end_date": today},
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "generate_report_context",
                "arguments": {"report_type": "daily", "date": today},
            },
        },
    ]
    proc = subprocess.Popen(
        [sys.executable, "-m", "worktrace.mcp_server"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None

    stdout_lines: list[str] = []
    try:
        # Send initialize + initialized + tools/list + two tools/call, reading each response
        def _send(msg: dict[str, Any]) -> None:
            assert proc.stdin is not None
            proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
            proc.stdin.flush()

        def _recv() -> str:
            assert proc.stdout is not None
            line = proc.stdout.readline()
            assert line, "MCP server closed stdout unexpectedly"
            stdout_lines.append(line.strip())
            return line.strip()

        _send(requests[0])
        _recv()
        _send(requests[1])
        _send(requests[2])
        _recv()
        _send(requests[3])
        _recv()
        _send(requests[4])
        _recv()

        proc.stdin.close()
        stderr_output = proc.stderr.read() if proc.stderr is not None else ""
        returncode = proc.wait(timeout=10)
        assert returncode == 0, f"stderr: {stderr_output}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    assert len(stdout_lines) == 4, f"Unexpected stdout lines: {stdout_lines}"

    responses: dict[int, dict[str, Any]] = {}
    for line in stdout_lines:
        msg = json.loads(line)
        assert msg.get("jsonrpc") == "2.0"
        assert "id" in msg
        responses[int(msg["id"])] = msg

    # 1. initialize response
    assert "result" in responses[1]
    assert "serverInfo" in responses[1]["result"]

    # 2. tools/list response -> all 7 tools
    tools = responses[2]["result"]["tools"]
    tool_names = {t["name"] for t in tools}
    expected_tools = {
        "get_work_summary",
        "generate_report_context",
        "search_activities",
        "get_timeline",
        "get_ai_sessions",
        "get_im_and_mail_records",
        "get_collector_status",
    }
    assert expected_tools.issubset(tool_names)

    # 3. get_work_summary tool call
    summary_text = responses[3]["result"]["content"][0]["text"]
    summary_data = json.loads(summary_text)
    assert summary_data["ai_sessions"][0]["title"] == "实现 WorkTrace 托盘与 E2E 测试"
    assert "WorkTrace 核心研发群" in summary_text

    # 4. generate_report_context tool call
    report_text = responses[4]["result"]["content"][0]["text"]
    report_data = json.loads(report_text)
    assert report_data["report_type"] == "daily"
    assert "完成托盘应用与 E2E 测试" in report_data["markdown_draft"]


def test_tray_icon_menu_and_cli_parser(tmp_path: Path) -> None:
    active_img = create_tray_icon_image(paused=False)
    paused_img = create_tray_icon_image(paused=True)

    assert isinstance(active_img, Image.Image)
    assert isinstance(paused_img, Image.Image)
    assert active_img.size == (64, 64)
    assert paused_img.size == (64, 64)
    assert active_img.mode == "RGBA"
    assert paused_img.mode == "RGBA"
    assert active_img.tobytes() != paused_img.tobytes()

    tray_app = WorkTraceTrayApp(data_dir=tmp_path)
    try:
        menu = tray_app.build_menu()
        labels = [item.text for item in menu.items if item.text != "-"]
        assert "打开配置与查询控制台" in labels
        assert "暂停采集" in labels
        assert "隐私模式（暂停 30 分钟）" in labels
        assert "立即同步（AI / Git / 每日记忆）" in labels
        assert "生成今日工作卡片（LLM）" in labels
        assert "开机自动启动" in labels
        assert "退出 WorkTrace" in labels

        # Verify dynamic pause/resume label
        tray_app.manager.pause_for(10.0)
        paused_labels = [item.text for item in menu.items if item.text != "-"]
        assert "恢复采集" in paused_labels
    finally:
        tray_app.app.state.db.close()

    parser = build_arg_parser()
    args_default = parser.parse_args([])
    assert not args_default.headless
    assert not args_default.mcp_stdio

    args_headless = parser.parse_args(
        ["--headless", "--host", "127.0.0.1", "--port", "19000", "--open-browser"]
    )
    assert args_headless.headless is True
    assert args_headless.host == "127.0.0.1"
    assert args_headless.port == 19000
    assert args_headless.open_browser is True

    args_mcp = parser.parse_args(["--mcp-stdio", "--data-dir", str(tmp_path)])
    assert args_mcp.mcp_stdio is True
    assert args_mcp.data_dir == str(tmp_path)


def test_frozen_mode_mcp_snippets_and_static_dir(tmp_path: Path, monkeypatch) -> None:
    import sys

    from worktrace.config import AppConfig
    from worktrace.web.app import _build_mcp_snippets, _resolve_static_dir

    # Dev mode fallback
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    dev_static = _resolve_static_dir()
    assert dev_static.name == "static"
    assert dev_static.exists()

    # PyInstaller frozen _MEIPASS resolution
    fake_meipass = tmp_path / "meipass_bundle"
    fake_static = fake_meipass / "worktrace" / "web" / "static"
    fake_static.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_meipass), raising=False)
    assert _resolve_static_dir() == fake_static

    # Frozen mode _build_mcp_snippets points to single WorkTrace.exe with args=["--mcp-stdio"]
    fake_exe = tmp_path / "WorkTrace.exe"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(fake_exe))

    snippets = _build_mcp_snippets(AppConfig(), tmp_path)
    expected_exe = str(fake_exe)
    assert snippets["stdio_command"] == f'"{expected_exe}" --mcp-stdio'
    for client_key in ("agy", "codex", "dsh", "claude_desktop"):
        stdio_cfg = snippets["clients"][client_key]["stdio"]["mcpServers"]["worktrace"]
        assert stdio_cfg["command"] == expected_exe
        assert stdio_cfg["args"] == ["--mcp-stdio"]
        assert stdio_cfg["env"]["WORKTRACE_DATA_DIR"] == str(tmp_path)


def test_noconsole_none_stdio_does_not_crash_uvicorn_or_tray(
    tmp_path: Path, monkeypatch
) -> None:
    import uvicorn

    from worktrace.main import ensure_stdio_streams

    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    ensure_stdio_streams(tmp_path)
    assert sys.stdout is not None
    assert sys.stderr is not None
    assert callable(getattr(sys.stdout, "isatty", None))
    assert callable(getattr(sys.stderr, "isatty", None))
    assert sys.stdout.isatty() is False
    assert sys.stderr.isatty() is False

    tray_app = WorkTraceTrayApp(data_dir=tmp_path)
    try:
        uv_config = uvicorn.Config(
            tray_app.app,
            host="127.0.0.1",
            port=0,
            log_level="warning",
            log_config=None,
            access_log=False,
        )
        uv_config.configure_logging()
        assert (tmp_path / "logs" / "worktrace.log").exists()
    finally:
        tray_app.app.state.db.close()
        for stream in {sys.stdout, sys.stderr}:
            if stream is not None and hasattr(stream, "close"):
                try:
                    stream.close()
                except Exception:
                    pass
