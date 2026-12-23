"""Domain tests for generic AI agent auto-discovery and configurable custom_sources."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from worktrace.collectors.ai_agent_collector import AIAgentCollector
from worktrace.collectors.custom_agent_parser import (
    AutoDiscoveredAgentScanner,
    ConfigurableAgentParser,
    detect_log_format,
    expand_user_path,
    normalize_tool_id,
)
from worktrace.config import (
    AppConfig,
    CustomAgentFieldMap,
    CustomAgentSourceConfig,
)
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
    path.write_text(content, encoding="utf-8")
    return path


def _sample_codex_rollout(session_id: str = "sess-1", cwd: str = "/tmp/demo-proj") -> list[dict]:
    return [
        {
            "type": "session_meta",
            "timestamp": "2026-12-23T09:00:00Z",
            "payload": {"id": session_id, "cwd": cwd},
        },
        {
            "type": "response_item",
            "timestamp": "2026-12-23T09:00:05Z",
            "payload": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": "Implement caching layer"}],
            },
        },
        {
            "type": "response_item",
            "timestamp": "2026-12-23T09:00:15Z",
            "payload": {
                "type": "message",
                "role": "assistant",
                "model": "gpt-5",
                "content": [{"type": "output_text", "text": "Added LRU cache module."}],
            },
        },
    ]


@pytest.mark.unit
def test_expand_user_path_and_normalize_tool_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))

    assert expand_user_path("%LOCALAPPDATA%/acme-agent/sessions") == (
        tmp_path / "local" / "acme-agent" / "sessions"
    )
    assert expand_user_path("%APPDATA%\\custom-cli") == tmp_path / "roaming" / "custom-cli"
    assert normalize_tool_id("Acme Agent v2!") == "acme-agent-v2"
    assert normalize_tool_id("   ") == "custom"
    assert len(normalize_tool_id("a" * 80)) == 40


@pytest.mark.unit
def test_detect_log_format_all_supported_schemas(tmp_path: Path) -> None:
    codex_file = _write_jsonl(tmp_path / "codex.jsonl", _sample_codex_rollout())
    claude_file = _write_jsonl(
        tmp_path / "claude.jsonl",
        [
            {"sessionId": "c1", "type": "user", "message": {"content": "hello"}},
            {"sessionId": "c1", "type": "assistant", "message": {"content": "hi"}},
        ],
    )
    pi_file = _write_jsonl(
        tmp_path / "pi.jsonl",
        [
            {"type": "session", "id": "p1", "cwd": "/tmp/pi-proj"},
            {"type": "model_change", "modelId": "test-model"},
            {"type": "message", "message": {"role": "user", "content": "hi"}},
            {"type": "message", "message": {"role": "assistant", "content": "hello"}},
        ],
    )
    agy_file = _write_jsonl(
        tmp_path / "agy.jsonl",
        [
            {"type": "USER_INPUT", "content": "check tests"},
            {"type": "PLANNER_RESPONSE", "content": "all green"},
        ],
    )
    dsh_file = _write_jsonl(
        tmp_path / "dsh.jsonl",
        [
            {"type": "session", "id": "d1"},
            {"type": "user/message", "data": {"turn": 1, "content": "run lint"}},
            {"type": "assistant/message", "data": {"turn": 1, "content": "ok"}},
        ],
    )
    generic_jsonl = _write_jsonl(
        tmp_path / "generic.jsonl",
        [{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}],
    )
    generic_json = tmp_path / "generic.json"
    generic_json.write_text(json.dumps({"messages": []}), encoding="utf-8")

    assert detect_log_format(codex_file) == "codex"
    assert detect_log_format(claude_file) == "claude"
    assert detect_log_format(pi_file) == "pi"
    assert detect_log_format(agy_file) == "agy"
    assert detect_log_format(dsh_file) == "dsh"
    assert detect_log_format(generic_jsonl) == "generic_jsonl"
    assert detect_log_format(generic_json) == "generic_json"


@pytest.mark.unit
def test_configurable_parser_globs_size_limit_and_tool_stamping(tmp_path: Path) -> None:
    root = tmp_path / "my-agent"
    good = _write_jsonl(
        root / "sessions" / "profile" / "native" / "sessions" / "2026" / "rollout-1.jsonl",
        _sample_codex_rollout(session_id="my-sess-1", cwd="/tmp/my-proj"),
    )
    _write_jsonl(root / "cache" / "ignored.jsonl", _sample_codex_rollout(session_id="ignored"))
    big = _write_jsonl(root / "sessions" / "huge.jsonl", _sample_codex_rollout(session_id="huge"))
    # Force big file > 1 MB
    with big.open("a", encoding="utf-8") as fh:
        fh.write(" " * (1024 * 1024 + 64))

    src = CustomAgentSourceConfig(
        id="My Agent",
        name="My Agent",
        enabled=True,
        parser="auto",
        paths=[str(root)],
        include_globs=["**/*.jsonl"],
        exclude_globs=["**/cache/**"],
        max_file_size_mb=1,
    )
    parser = ConfigurableAgentParser(src)
    discovered = parser.discover_files()
    assert discovered == [good]

    sessions = parser.parse_file(good)
    assert len(sessions) == 1
    assert sessions[0].tool == "my-agent"
    assert sessions[0].workspace_path == "/tmp/my-proj"
    assert len(sessions[0].turns) == 1
    assert sessions[0].turns[0].user_prompt == "Implement caching layer"
    assert sessions[0].turns[0].assistant_reply == "Added LRU cache module."


@pytest.mark.unit
def test_configurable_parser_generic_json_and_jsonl_with_field_map(tmp_path: Path) -> None:
    custom_jsonl = _write_jsonl(
        tmp_path / "corp.jsonl",
        [
            {
                "meta": {"ts": "2026-12-23T10:00:00Z", "cwd": "/tmp/corp-repo"},
                "sender": "human",
                "body": {"text": "Explain retry policy"},
            },
            {
                "meta": {"ts": "2026-12-23T10:00:05Z", "model": "internal-llm"},
                "sender": "agent",
                "body": {"text": "Uses exponential backoff."},
            },
        ],
    )
    jsonl_src = CustomAgentSourceConfig(
        id="corp-jsonl",
        name="Corp JSONL",
        parser="generic_jsonl",
        paths=[str(custom_jsonl)],
        field_map=CustomAgentFieldMap(
            role_path="sender",
            content_path="body.text",
            timestamp_path="meta.ts",
            workspace_path="meta.cwd",
            model_path="meta.model",
        ),
    )
    j_sessions = ConfigurableAgentParser(jsonl_src).parse_file(custom_jsonl)
    assert len(j_sessions) == 1
    assert j_sessions[0].tool == "corp-jsonl"
    assert j_sessions[0].workspace_path == "/tmp/corp-repo"
    assert j_sessions[0].turns[0].model == "internal-llm"

    custom_json = tmp_path / "chat.json"
    custom_json.write_text(
        json.dumps(
            {
                "conversation": {
                    "id": "conv-42",
                    "title": "API Refactor",
                    "items": [
                        {
                            "sender": "human",
                            "body": {"text": "Split router module"},
                            "meta": {"ts": "2026-12-23T11:00:00Z"},
                        },
                        {
                            "sender": "agent",
                            "body": {"text": "Extracted users router."},
                            "meta": {"ts": "2026-12-23T11:00:10Z"},
                        },
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    json_src = CustomAgentSourceConfig(
        id="corp-json",
        name="Corp JSON",
        parser="generic_json",
        paths=[str(custom_json)],
        include_globs=["**/*.json"],
        field_map=CustomAgentFieldMap(
            messages_path="conversation.items",
            session_id_path="conversation.id",
            title_path="conversation.title",
            role_path="sender",
            content_path="body.text",
            timestamp_path="meta.ts",
        ),
    )
    obj_sessions = ConfigurableAgentParser(json_src).parse_file(custom_json)
    assert len(obj_sessions) == 1
    assert obj_sessions[0].tool == "corp-json"
    assert obj_sessions[0].external_id == "conv-42"
    assert obj_sessions[0].title == "API Refactor"
    assert len(obj_sessions[0].turns) == 1


@pytest.mark.unit
def test_auto_discovered_agent_scanner_finds_nested_rollout_and_skips_noise(tmp_path: Path) -> None:
    fake_local = tmp_path / "local"
    fake_roaming = tmp_path / "roaming"
    fake_home = tmp_path / "home"
    fake_local.mkdir()
    fake_roaming.mkdir()
    fake_home.mkdir()

    # Deeply nested Codex-format session inside a synthetic in-house app dir (depth 7 under sessions)
    nested_rollout = _write_jsonl(
        fake_local
        / "acme-agent"
        / "sessions"
        / "abc123hash"
        / "codex"
        / "native"
        / "sessions"
        / "2026"
        / "12"
        / "23"
        / "rollout-1.jsonl",
        _sample_codex_rollout(session_id="acme-1", cwd="/tmp/acme-repo"),
    )
    # Random telemetry noise jsonl under sessions dir (must produce zero sessions)
    noise_file = _write_jsonl(
        fake_local / "acme-agent" / "sessions" / "telemetry.jsonl",
        [{"event": "heartbeat", "ok": True}],
    )
    # Built-in dotdir should be skipped by auto-discovery
    _write_jsonl(
        fake_home / ".codex" / "sessions" / "builtin.jsonl",
        _sample_codex_rollout(session_id="builtin"),
    )
    # Built-in app dir should be skipped by auto-discovery
    _write_jsonl(
        fake_local / "WorkTrace" / "sessions" / "wt.jsonl",
        _sample_codex_rollout(session_id="wt"),
    )

    scanner = AutoDiscoveredAgentScanner(
        search_roots=[
            (fake_local, False),
            (fake_roaming, False),
            (fake_home, True),
        ]
    )
    entries = scanner.discover_entries()
    tools_found = {tool for tool, _ in entries}
    paths_found = {path for _, path in entries}
    assert "acme-agent" in tools_found
    assert nested_rollout in paths_found
    assert "codex" not in tools_found
    assert "worktrace" not in tools_found

    parsed = scanner.parse_file("acme-agent", nested_rollout)
    assert len(parsed) == 1
    assert parsed[0].tool == "acme-agent"
    assert len(parsed[0].turns) == 1

    # Noise telemetry produces zero sessions (require_both_roles=True guard)
    assert scanner.parse_file("acme-agent", noise_file) == []

    # Exclude list filters out the tool
    assert scanner.discover_entries(exclude_tools=["acme-agent"]) == []

    summary = scanner.list_discovered_summary(exclude_tools=["acme-agent"])
    assert any(item["id"] == "acme-agent" and item["excluded"] is True for item in summary)


@pytest.mark.integration
def test_collector_ingests_custom_and_autodiscovered_with_dedup_and_tool_mtime(
    tmp_path: Path,
) -> None:
    fake_local = tmp_path / "local"
    rollout = _write_jsonl(
        fake_local / "acme-agent" / "sessions" / "s1" / "rollout.jsonl",
        [
            {
                "type": "session_meta",
                "timestamp": "2026-12-23T12:00:00Z",
                "payload": {"id": "s1", "cwd": "/tmp/proj"},
            },
            {
                "type": "response_item",
                "timestamp": "2026-12-23T12:00:05Z",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": "Debug token sk-abcdefghijklmnopqrstuvwxyz1234",
                },
            },
            {
                "type": "response_item",
                "timestamp": "2026-12-23T12:00:10Z",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": "Redacted safely.",
                },
            },
        ],
    )

    cfg = AppConfig()
    cfg.collectors.ai_agents.agy = False
    cfg.collectors.ai_agents.dsh = False
    cfg.collectors.ai_agents.codex = False
    cfg.collectors.ai_agents.claude = False
    cfg.collectors.ai_agents.pi = False
    cfg.collectors.ai_agents.auto_discover = True

    db = WorkTraceDB(tmp_path / "test.db")
    scanner = AutoDiscoveredAgentScanner(search_roots=[(fake_local, False)])
    collector = AIAgentCollector(cfg, db, PrivacyGuard(cfg), auto_scanner=scanner)

    res = collector._collect_once()
    assert res["sessions_updated"] == 1
    assert res["turns_saved"] == 1
    assert "acme-agent" in db.list_ai_session_tools()

    sessions = db.query_ai_sessions(tool="acme-agent")
    assert len(sessions) == 1
    assert "sk-abcdefghijklmnopqrstuvwxyz1234" not in sessions[0]["turns"][0]["user_prompt"]

    # Re-assign same file to an explicit custom_source with new tool ID -> must re-parse (not skip by old mtime)
    cfg.collectors.ai_agents.custom_sources = [
        CustomAgentSourceConfig(
            id="renamed-agent",
            name="Renamed Agent",
            parser="auto",
            paths=[str(rollout)],
        )
    ]
    res2 = collector._collect_once()
    assert res2["sessions_updated"] == 1
    tools = db.list_ai_session_tools()
    assert "renamed-agent" in tools
    assert db.get_ai_session_mtime(str(rollout), tool="renamed-agent") is not None


@pytest.mark.integration
def test_web_api_ai_sources_tools_preview_and_config_roundtrip(tmp_path: Path) -> None:
    sample_dir = tmp_path / "custom-logs"
    _write_jsonl(
        sample_dir / "rollout-1.jsonl",
        _sample_codex_rollout(session_id="prev-1", cwd="/tmp/preview"),
    )

    app = create_app(data_dir=tmp_path / "data", start_collectors=False)
    with TestClient(app) as client:
        # Preview endpoint does not persist anything
        resp = client.post(
            "/api/ai-sources/test",
            json={
                "id": "preview-agent",
                "name": "Preview Agent",
                "parser": "auto",
                "paths": [str(sample_dir)],
            },
        )
        assert resp.status_code == 200
        preview = resp.json()
        assert preview["ok"] is True
        assert preview["tool_id"] == "preview-agent"
        assert preview["files_matched"] == 1
        assert preview["sessions_found"] == 1
        assert preview["turns_found"] == 1
        assert "codex" in preview["detected_formats"]

        # Persist custom_sources via PUT /api/config
        cfg = client.get("/api/config").json()
        cfg["collectors"]["ai_agents"]["custom_sources"] = [
            {
                "id": "preview-agent",
                "name": "Preview Agent",
                "enabled": True,
                "parser": "auto",
                "paths": [str(sample_dir)],
            }
        ]
        put_resp = client.put("/api/config", json=cfg)
        assert put_resp.status_code == 200

        tools_resp = client.get("/api/ai-sources/tools")
        assert tools_resp.status_code == 200
        data = tools_resp.json()
        tool_ids = {t["id"] for t in data["tools"]}
        assert {"agy", "dsh", "codex", "claude", "pi", "preview-agent"}.issubset(tool_ids)
        assert "auto_discover" in data


@pytest.mark.contract
def test_web_ui_custom_ai_sources_and_legacy_ids_preserved() -> None:
    root = Path(__file__).resolve().parent.parent
    html = (root / "worktrace" / "web" / "static" / "index.html").read_text(encoding="utf-8")
    js = (root / "worktrace" / "web" / "static" / "app.js").read_text(encoding="utf-8")

    for dom_id in (
        "cfg-ai-custom-paths",
        "cfg-ai-auto-discover",
        "cfg-custom-ai-sources-list",
        "btn-add-ai-source",
        "ai-source-editor",
        "btn-ai-src-test",
        "btn-ai-src-save",
        "ai-tool-filter",
    ):
        assert f'id="{dom_id}"' in html, f"Missing DOM id={dom_id}"

    assert "/api/ai-sources/tools" in js
    assert "/api/ai-sources/test" in js
    assert "custom_sources" in js
