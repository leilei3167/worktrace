"""Tests for WorkTrace CollectorManager, FastAPI REST API, static UI, and /mcp mount."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from fastapi.testclient import TestClient

from worktrace.web.app import create_app


def _seed_sample_data(app) -> str:
    today = datetime.now().astimezone().date().isoformat()
    ts = f"{today}T10:15:00+08:00"
    db = app.state.db

    db.upsert_window_heartbeat(
        timestamp=ts,
        process_name="Code.exe",
        app_name="Visual Studio Code",
        window_title="worktrace - app.py",
        category="coding",
        is_afk=False,
    )
    sess_id = db.upsert_ai_session(
        tool="agy",
        external_id="sess-001",
        title="实现 WorkTrace Web 控制台",
        workspace_path="C:/projects/worktrace",
        started_at=ts,
        updated_at=ts,
    )
    db.replace_ai_turns(
        session_id=sess_id,
        turns=[
            {
                "turn_index": 0,
                "timestamp": ts,
                "user_prompt": "请帮我实现中文工作总览与 MCP 配置面板",
                "assistant_reply": "已完成 FastAPI 后端与现代中文 Web 控制台。",
                "model": "gpt-4o",
            }
        ],
    )
    db.insert_im_activity(
        timestamp=ts,
        platform="feishu",
        source_mode="local_uia",
        category="group_chat",
        peer_or_channel="研发日报群",
        summary_text="讨论了 WorkTrace 日报生成与飞书 MCP 联调进度",
        direction="mixed",
    )
    db.insert_git_or_file_event(
        timestamp=ts,
        event_type="git_commit",
        repo_or_root="C:/projects/worktrace",
        branch="main",
        commit_hash="abc1234",
        author="dev",
        title_or_path="feat: add web console",
    )
    return today


def test_web_ui_and_static_assets(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    with TestClient(app) as client:
        resp_index = client.get("/")
        assert resp_index.status_code == 200
        assert "WorkTrace" in resp_index.text
        assert "工作总览" in resp_index.text

        import re

        assets = re.findall(r'(?:src|href)="(/static/ui/assets/[^"?]+)"', resp_index.text)
        assert {Path(asset).suffix for asset in assets} >= {'.js', '.css'}
        for asset in assets:
            response = client.get(asset)
            assert response.status_code == 200
            assert response.content
            assert 'javascript' in response.headers['content-type'] if asset.endswith('.js') else (
                'text/css' in response.headers['content-type']
            )


def test_rest_queries_and_report_and_memory(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    with TestClient(app) as client:
        today = _seed_sample_data(app)

        status_resp = client.get("/api/status")
        assert status_resp.status_code == 200
        status_data = status_resp.json()
        assert "collectors" in status_data
        assert len(status_data["collectors"]) == 10
        assert status_data["privacy_paused"] is False

        dash_resp = client.get(f"/api/dashboard?date={today}")
        assert dash_resp.status_code == 200
        dash = dash_resp.json()
        assert dash["date"] == today
        assert len(dash["summary"]["ai_sessions"]) == 1
        assert len(dash["summary"]["git_commits"]) == 1

        tl_resp = client.get(f"/api/timeline?date={today}&granularity=session")
        assert tl_resp.status_code == 200
        assert tl_resp.json()["count"] >= 1

        search_resp = client.get("/api/search?q=飞书")
        assert search_resp.status_code == 200
        assert search_resp.json()["count"] >= 1

        ai_resp = client.get("/api/ai-sessions?tool=agy")
        assert ai_resp.status_code == 200
        ai_data = ai_resp.json()
        assert ai_data["count"] == 1
        assert len(ai_data["sessions"][0]["turns"]) == 1

        im_resp = client.get("/api/im-records?category=group_chat")
        assert im_resp.status_code == 200
        assert im_resp.json()["count"] == 1

        git_resp = client.get("/api/git-files?event_type=git_commit")
        assert git_resp.status_code == 200
        assert git_resp.json()["count"] == 1

        rep_resp = client.get(f"/api/report?report_type=daily&date={today}&style=concise")
        assert rep_resp.status_code == 200
        rep = rep_resp.json()
        assert "markdown_draft" in rep
        assert today in rep["markdown_draft"]

        mem_resp = client.post("/api/memory/write", json={"date": today})
        assert mem_resp.status_code == 200
        mem_path = Path(mem_resp.json()["memory_path"])
        assert mem_path.exists()


def test_config_hot_reload_pause_delete_and_mcp_mount(tmp_path: Path) -> None:
    app = create_app(data_dir=tmp_path, start_collectors=False)
    with TestClient(app) as client:
        today = _seed_sample_data(app)

        # GET & PUT /api/config hot-reload
        cfg_resp = client.get("/api/config")
        assert cfg_resp.status_code == 200
        cfg = cfg_resp.json()
        cfg["privacy"]["raw_retention_days"] = 14
        cfg["privacy"]["blacklisted_processes"].append("secret-vault.exe")
        cfg["collectors"]["ai_agents"]["codex"] = False
        cfg["watched_dirs"] = ["C:/repos/demo"]

        put_resp = client.put("/api/config", json=cfg)
        assert put_resp.status_code == 200
        put_data = put_resp.json()
        assert put_data["ok"] is True
        assert put_data["config"]["privacy"]["raw_retention_days"] == 14
        assert app.state.manager.config.collectors.ai_agents.codex is False
        blocked, _ = app.state.privacy.is_blocked(process_name="secret-vault.exe")
        assert blocked is True

        # Pause & Resume
        pause_resp = client.post("/api/control/pause", json={"minutes": 30})
        assert pause_resp.status_code == 200
        assert pause_resp.json()["privacy_paused"] is True
        assert app.state.privacy.is_paused() is True

        resume_resp = client.post("/api/control/resume")
        assert resume_resp.status_code == 200
        assert resume_resp.json()["privacy_paused"] is False
        assert app.state.privacy.is_paused() is False

        # Delete range
        del_resp = client.post(
            "/api/data/delete-range",
            json={
                "start_iso": f"{today}T00:00:00+08:00",
                "end_iso": f"{today}T23:59:59+08:00",
            },
        )
        assert del_resp.status_code == 200
        deleted = del_resp.json()["deleted"]
        assert deleted["im_activities"] == 1
        assert deleted["git_and_file_events"] == 1

        # MCP snippets
        snip_resp = client.get("/api/mcp-snippets")
        assert snip_resp.status_code == 200
        snips = snip_resp.json()
        assert snips["http_url"].endswith("/mcp")
        assert "agy" in snips["clients"]
        assert "codex" in snips["clients"]
        assert "dsh" in snips["clients"]
        assert snips["lark_mcp"]["package"] == "@larksuiteoapi/lark-mcp"

        # /mcp mount responds to JSON-RPC initialize
        mcp_resp = client.post(
            "/mcp",
            headers={
                "Accept": "application/json, text/event-stream",
                "Host": "127.0.0.1:18765",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest", "version": "1.0"},
                },
            },
        )
        assert mcp_resp.status_code == 200
        assert "WorkTrace" in mcp_resp.text
