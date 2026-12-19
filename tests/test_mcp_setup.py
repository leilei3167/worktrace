"""Tests for WorkTrace MCP client auto-setup (CLI, JSON/TOML merging, backup, Web API)."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

from fastapi.testclient import TestClient

from worktrace.main import build_arg_parser
from worktrace.mcp_setup import setup_mcp_clients
from worktrace.web.app import create_app


def test_setup_mcp_json_clients_backup_merge_and_idempotency(tmp_path: Path) -> None:
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    data_dir = tmp_path / "data"

    # Pre-create agy & cursor with existing servers; leave claude-desktop/claude-code absent.
    agy_cfg = home / ".gemini" / "antigravity" / "mcp_config.json"
    agy_cfg.parent.mkdir(parents=True)
    agy_cfg.write_text(
        json.dumps({"mcpServers": {"other-tool": {"command": "npx", "args": ["foo"]}}}, indent=2),
        encoding="utf-8",
    )

    cursor_dir = home / ".cursor"
    cursor_dir.mkdir(parents=True)

    # dry_run should not write files or backups
    dry_res = setup_mcp_clients(
        client="all",
        transport="http",
        http_url="http://127.0.0.1:18765/mcp",
        data_dir=data_dir,
        dry_run=True,
        home_dir=home,
        appdata_dir=appdata,
    )
    assert dry_res["ok"] is True
    assert not (agy_cfg.with_name("mcp_config.json.bak")).exists()
    assert not (cursor_dir / "mcp.json").exists()

    # Real run for detected clients
    res = setup_mcp_clients(
        client="all",
        transport="http",
        http_url="http://127.0.0.1:18765/mcp",
        data_dir=data_dir,
        dry_run=False,
        home_dir=home,
        appdata_dir=appdata,
    )
    assert res["ok"] is True
    configured_names = {c["client"]: c for c in res["configured"]}
    skipped_names = {s["client"] for s in res["skipped"]}
    assert set(configured_names) == {"agy", "cursor"}
    assert skipped_names == {"codex", "claude-desktop", "claude-code"}

    # Backup created for existing agy config, other-tool preserved
    agy_bak = agy_cfg.with_name("mcp_config.json.bak")
    assert agy_bak.exists()
    assert "other-tool" in agy_bak.read_text(encoding="utf-8")

    agy_parsed = json.loads(agy_cfg.read_text(encoding="utf-8"))
    assert "other-tool" in agy_parsed["mcpServers"]
    assert agy_parsed["mcpServers"]["worktrace"] == {
        "type": "http",
        "url": "http://127.0.0.1:18765/mcp",
    }

    # Second run is idempotent
    res2 = setup_mcp_clients(
        client="all",
        transport="http",
        http_url="http://127.0.0.1:18765/mcp",
        data_dir=data_dir,
        home_dir=home,
        appdata_dir=appdata,
    )
    assert all(c["changed"] is False and c["status"] == "unchanged" for c in res2["configured"])


def test_setup_mcp_specific_client_creates_missing_dirs_and_stdio(tmp_path: Path) -> None:
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    data_dir = tmp_path / "data"
    fake_exe = tmp_path / "WorkTrace.exe"

    for client_name, expected_path in [
        ("claude-desktop", appdata / "Claude" / "claude_desktop_config.json"),
        ("claude-code", home / ".claude.json"),
    ]:
        res = setup_mcp_clients(
            client=client_name,
            transport="stdio",
            exe_path=fake_exe,
            data_dir=data_dir,
            home_dir=home,
            appdata_dir=appdata,
        )
        assert res["ok"] is True
        assert expected_path.exists()
        parsed = json.loads(expected_path.read_text(encoding="utf-8"))
        assert parsed["mcpServers"]["worktrace"] == {
            "command": str(fake_exe),
            "args": ["--mcp-stdio"],
            "env": {"WORKTRACE_DATA_DIR": str(data_dir)},
        }


def test_setup_mcp_codex_toml_merge_backup_and_replace(tmp_path: Path) -> None:
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    data_dir = tmp_path / "data"
    codex_cfg = home / ".codex" / "config.toml"
    codex_cfg.parent.mkdir(parents=True)

    codex_cfg.write_text(
        'model = "gpt-5"\n\n'
        "[mcp_servers.other]\n"
        'url = "http://127.0.0.1:9999/mcp"\n\n'
        "[mcp_servers.worktrace]\n"
        'command = "old.exe"\n'
        "args = []\n\n"
        "[mcp_servers.worktrace.env]\n"
        'WORKTRACE_DATA_DIR = "C:\\\\old"\n\n'
        "[profiles.default]\n"
        'approval_policy = "on-request"\n',
        encoding="utf-8",
    )

    res = setup_mcp_clients(
        client="codex",
        transport="http",
        http_url="http://127.0.0.1:18765/mcp",
        data_dir=data_dir,
        home_dir=home,
        appdata_dir=appdata,
    )
    assert res["ok"] is True
    assert codex_cfg.with_name("config.toml.bak").exists()

    parsed = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
    assert parsed["model"] == "gpt-5"
    assert parsed["profiles"]["default"]["approval_policy"] == "on-request"
    assert parsed["mcp_servers"]["other"]["url"] == "http://127.0.0.1:9999/mcp"
    assert parsed["mcp_servers"]["worktrace"] == {"url": "http://127.0.0.1:18765/mcp"}

    # Switch codex to stdio and verify valid TOML + idempotency
    fake_exe = tmp_path / "WorkTrace.exe"
    res_stdio = setup_mcp_clients(
        client="codex",
        transport="stdio",
        exe_path=fake_exe,
        data_dir=data_dir,
        home_dir=home,
        appdata_dir=appdata,
    )
    assert res_stdio["ok"] is True
    parsed_stdio = tomllib.loads(codex_cfg.read_text(encoding="utf-8"))
    assert parsed_stdio["mcp_servers"]["worktrace"]["command"] == str(fake_exe)
    assert parsed_stdio["mcp_servers"]["worktrace"]["args"] == ["--mcp-stdio"]
    assert parsed_stdio["mcp_servers"]["worktrace"]["env"]["WORKTRACE_DATA_DIR"] == str(data_dir)


def test_setup_mcp_cli_parser_and_web_api(tmp_path: Path, monkeypatch) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(
        ["--setup-mcp", "--client", "codex", "--transport", "stdio", "--dry-run"]
    )
    assert args.setup_mcp is True
    assert args.client == "codex"
    assert args.transport == "stdio"
    assert args.dry_run is True

    fake_home = tmp_path / "home"
    fake_appdata = tmp_path / "appdata"
    (fake_home / ".cursor").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))
    monkeypatch.setenv("APPDATA", str(fake_appdata))

    app = create_app(data_dir=tmp_path / "data", start_collectors=False)
    with TestClient(app) as client:
        resp = client.post(
            "/api/mcp/auto-setup",
            json={"client": "all", "transport": "http", "dry_run": False},
        )
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["ok"] is True
        assert [c["client"] for c in payload["configured"]] == ["cursor"]
        assert (fake_home / ".cursor" / "mcp.json").exists()
