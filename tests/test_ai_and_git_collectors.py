"""Tests for AI agent conversation parsers and Git/workspace file collectors."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest
import zstandard as zstd

from worktrace.collectors.ai_agent_collector import (
    AIAgentCollector,
    AntigravityParser,
    ClaudeCodeParser,
    CodexParser,
    CustomJSONLParser,
    DSHParser,
)
from worktrace.collectors.git_file_collector import (
    GitCommitsCollector,
    WorkspaceFilesCollector,
    discover_git_repos,
)
from worktrace.config import AppConfig
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"
    path.write_text(content, encoding="utf-8")


def _write_jsonl_zst(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = ("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n").encode("utf-8")
    cctx = zstd.ZstdCompressor()
    # Use stream_writer so frame has no embedded content size (tests stream_reader path)
    with path.open("wb") as fh:
        with cctx.stream_writer(fh) as writer:
            writer.write(raw)


@pytest.fixture()
def env_setup(tmp_path: Path):
    cfg = AppConfig()
    db = WorkTraceDB(tmp_path / "worktrace.db")
    privacy = PrivacyGuard(cfg)
    yield cfg, db, privacy, tmp_path
    db.close()


def test_antigravity_parser_skips_tools_and_keeps_final_reply(tmp_path: Path):
    brain = tmp_path / "brain"
    conv_id = "conv-1234-abcd"
    transcript = brain / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
    long_first_prompt = (
        "Please investigate why the Windows collector fails when parsing very long "
        "conversation titles and summarize the root cause clearly."
    )
    _write_jsonl(
        transcript,
        [
            {
                "type": "USER_INPUT",
                "content": long_first_prompt,
                "created_at": "2026-12-18T10:00:00Z",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "",
                "tool_calls": [{"name": "read_file"}],
                "model": "gemini-2.5-pro",
                "created_at": "2026-12-18T10:00:02Z",
            },
            {
                "type": "GENERIC",
                "content": "huge tool output that must be skipped",
                "created_at": "2026-12-18T10:00:03Z",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "Interim thought before final answer.",
                "model": "gemini-2.5-pro",
                "created_at": "2026-12-18T10:00:04Z",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "Final root cause: missing stream_reader for zstd.",
                "model": "gemini-2.5-pro",
                "created_at": "2026-12-18T10:00:06Z",
            },
            {
                "type": "USER_INPUT",
                "content": "Thanks, add a unit test.",
                "created_at": "2026-12-18T10:01:00Z",
            },
            {
                "type": "PLANNER_RESPONSE",
                "content": "Added unit test in tests/test_ai_and_git_collectors.py.",
                "model": "gemini-2.5-pro",
                "created_at": "2026-12-18T10:01:10Z",
            },
        ],
    )

    parser = AntigravityParser(root_dir=brain)
    files = parser.discover_files()
    assert files == [transcript]

    sessions = parser.parse_file(transcript)
    assert len(sessions) == 1
    sess = sessions[0]
    assert sess.tool == "agy"
    assert sess.external_id == conv_id
    assert len(sess.title) <= 80
    assert sess.title.endswith("...")
    assert len(sess.turns) == 2
    assert sess.turns[0].user_prompt == long_first_prompt
    assert sess.turns[0].assistant_reply == "Final root cause: missing stream_reader for zstd."
    assert sess.turns[0].model == "gemini-2.5-pro"
    assert sess.turns[1].assistant_reply == "Added unit test in tests/test_ai_and_git_collectors.py."
    assert "huge tool output" not in sess.turns[0].assistant_reply


def test_dsh_parser_zstd_and_plain_jsonl(tmp_path: Path):
    dsh_root = tmp_path / "dsh_sessions"
    zst_file = dsh_root / "my-proj" / "session-abc" / "session.v4.jsonl.zstd"
    _write_jsonl_zst(
        zst_file,
        [
            {"type": "session", "id": "abc-uuid", "createdAt": 1766052000000, "cwd": "C:\\work\\my-proj"},
            {"type": "session/title", "data": {"title": "Fix DSH zstd parser"}},
            {
                "type": "user/message",
                "time": 1766052005000,
                "data": {"turn": 1, "content": [{"type": "text", "text": "Why does zstd fail?"}]},
            },
            {
                "type": "assistant/message",
                "time": 1766052008000,
                "data": {
                    "turn": 1,
                    "message": {"model": "deepseek-chat", "content": [{"type": "tool_use", "id": "1"}]},
                },
            },
            {
                "type": "assistant/message",
                "time": 1766052012000,
                "data": {
                    "turn": 1,
                    "message": {
                        "model": "deepseek-chat",
                        "content": [{"type": "text", "text": "Because frame size is unknown; use stream_reader."}],
                    },
                },
            },
        ],
    )

    parser = DSHParser(root_dir=dsh_root)
    files = parser.discover_files()
    assert zst_file in files

    sessions = parser.parse_file(zst_file)
    assert len(sessions) == 1
    sess = sessions[0]
    assert sess.tool == "dsh"
    assert sess.external_id == "abc-uuid"
    assert sess.title == "Fix DSH zstd parser"
    assert sess.workspace_path == "C:\\work\\my-proj"
    assert len(sess.turns) == 1
    assert sess.turns[0].user_prompt == "Why does zstd fail?"
    assert sess.turns[0].assistant_reply == "Because frame size is unknown; use stream_reader."
    assert sess.turns[0].model == "deepseek-chat"


def test_codex_parser_jsonl_zst_and_history(tmp_path: Path):
    codex_home = tmp_path / ".codex"
    rollout_jsonl = codex_home / "sessions" / "2026" / "rollout-1.jsonl"
    rollout_zst = codex_home / "archived_sessions" / "rollout-2.jsonl.zst"
    history_file = codex_home / "history.jsonl"

    _write_jsonl(
        rollout_jsonl,
        [
            {
                "type": "session_meta",
                "timestamp": "2026-12-18T09:00:00Z",
                "payload": {"id": "codex-sess-1", "cwd": "C:\\repos\\alpha"},
            },
            {
                "type": "response_item",
                "timestamp": "2026-12-18T09:00:05Z",
                "payload": {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "Refactor config loader"}],
                },
            },
            {
                "type": "response_item",
                "timestamp": "2026-12-18T09:00:15Z",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Refactored config loader cleanly."}],
                },
            },
        ],
    )

    _write_jsonl_zst(
        rollout_zst,
        [
            {
                "type": "session_meta",
                "timestamp": "2026-12-18T08:00:00Z",
                "payload": {"id": "codex-sess-2", "cwd": "C:\\repos\\beta"},
            },
            {
                "type": "event_msg",
                "timestamp": "2026-12-18T08:00:03Z",
                "payload": {"type": "user_message", "message": "Check tests"},
            },
            {
                "type": "event_msg",
                "timestamp": "2026-12-18T08:00:10Z",
                "payload": {"type": "agent_message", "message": "All 12 tests pass."},
            },
        ],
    )

    _write_jsonl(
        history_file,
        [
            {"session_id": "hist-1", "ts": 1766050000, "text": "First history prompt"},
            {"session_id": "hist-1", "ts": 1766050060, "text": "Second history prompt"},
        ],
    )

    parser = CodexParser(codex_home=codex_home, extra_dirs=[])
    discovered = parser.discover_files()
    assert rollout_jsonl in discovered
    assert rollout_zst in discovered
    assert history_file in discovered

    s1 = parser.parse_file(rollout_jsonl)
    assert len(s1) == 1
    assert s1[0].external_id == "codex-sess-1"
    assert s1[0].workspace_path == "C:\\repos\\alpha"
    assert s1[0].turns[0].assistant_reply == "Refactored config loader cleanly."

    s2 = parser.parse_file(rollout_zst)
    assert len(s2) == 1
    assert s2[0].external_id == "codex-sess-2"
    assert s2[0].turns[0].user_prompt == "Check tests"
    assert s2[0].turns[0].assistant_reply == "All 12 tests pass."

    s3 = parser.parse_file(history_file)
    assert len(s3) == 1
    assert s3[0].external_id == "hist-1"
    assert len(s3[0].turns) == 2


def test_claude_incremental_mtime_redaction_and_truncation(env_setup):
    cfg, db, privacy, tmp_path = env_setup
    claude_root = tmp_path / ".claude" / "projects"
    log_file = claude_root / "proj-a" / "sess-claude-1.jsonl"
    huge_reply = "A" * 5000
    _write_jsonl(
        log_file,
        [
            {
                "type": "user",
                "sessionId": "claude-1",
                "cwd": "C:\\work\\proj-a",
                "timestamp": "2026-12-18T11:00:00Z",
                "message": {"content": "Use token ghp_1234567890abcdefghij1234 to test"},
            },
            {
                "type": "assistant",
                "sessionId": "claude-1",
                "timestamp": "2026-12-18T11:00:05Z",
                "message": {
                    "model": "claude-3-7-sonnet",
                    "content": [
                        {"type": "thinking", "thinking": "internal"},
                        {"type": "text", "text": f"Key sk-proj-abcdefghijklmnop1234 {huge_reply}"},
                    ],
                },
            },
        ],
    )

    custom_file = tmp_path / "custom" / "notes.jsonl"
    _write_jsonl(
        custom_file,
        [
            {"role": "user", "content": "Custom prompt", "timestamp": "2026-12-18T11:05:00Z"},
            {"role": "assistant", "content": "Custom reply", "timestamp": "2026-12-18T11:05:02Z"},
        ],
    )

    collector = AIAgentCollector(
        cfg,
        db,
        privacy,
        parsers=[
            ClaudeCodeParser(root_dir=claude_root),
            CustomJSONLParser([custom_file]),
        ],
    )

    first = collector.sync_now()
    assert first["ok"] is True
    assert first["sessions_updated"] == 2
    assert first["turns_saved"] == 2

    # Second run with unchanged mtime must skip both files
    second = collector.sync_now()
    assert second["ok"] is True
    assert second["files_skipped"] == 2
    assert second["sessions_updated"] == 0

    sessions = db.query_ai_sessions(tool="claude", include_turns=True)
    assert len(sessions) == 1
    turn = sessions[0]["turns"][0]
    assert "ghp_" not in turn["user_prompt"]
    assert "[REDACTED_TOKEN]" in turn["user_prompt"]
    assert "sk-proj-" not in turn["assistant_reply"]
    assert "[REDACTED_API_KEY]" in turn["assistant_reply"]
    assert len(turn["assistant_reply"]) <= 4000
    assert turn["assistant_reply"].endswith("...[truncated]")

    # Update mtime & add a turn -> re-scans and replaces turns cleanly without duplication
    _write_jsonl(
        log_file,
        [
            {
                "type": "user",
                "sessionId": "claude-1",
                "cwd": "C:\\work\\proj-a",
                "timestamp": "2026-12-18T11:00:00Z",
                "message": {"content": "First prompt"},
            },
            {
                "type": "assistant",
                "sessionId": "claude-1",
                "timestamp": "2026-12-18T11:00:05Z",
                "message": {"content": "First reply"},
            },
            {
                "type": "user",
                "sessionId": "claude-1",
                "timestamp": "2026-12-18T11:02:00Z",
                "message": {"content": "Second prompt"},
            },
            {
                "type": "assistant",
                "sessionId": "claude-1",
                "timestamp": "2026-12-18T11:02:05Z",
                "message": {"content": "Second reply"},
            },
        ],
    )
    future_mtime = log_file.stat().st_mtime + 5.0
    os.utime(log_file, (future_mtime, future_mtime))

    third = collector.sync_now()
    assert third["sessions_updated"] == 1
    updated_sessions = db.query_ai_sessions(tool="claude", include_turns=True)
    assert len(updated_sessions) == 1
    assert updated_sessions[0]["turn_count"] == 2
    assert len(updated_sessions[0]["turns"]) == 2


def test_git_commits_collector_real_repo_and_dedup(env_setup):
    cfg, db, privacy, tmp_path = env_setup
    parent_ws = tmp_path / "workspace"
    repo_dir = parent_ws / "sample-repo"
    repo_dir.mkdir(parents=True)

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo_dir), *args],
            check=True,
            capture_output=True,
            text=True,
        )

    _git("init")
    _git("config", "user.name", "Test User")
    _git("config", "user.email", "test@example.com")
    (repo_dir / "README.md").write_text("# Sample\n", encoding="utf-8")
    _git("add", "README.md")
    _git("commit", "-m", "Initial commit with token ghp_1234567890abcdefghij1234")

    cfg.watched_dirs = [str(parent_ws)]
    cfg.collectors.git_commits.author_filter = "*"
    assert discover_git_repos(cfg.watched_dirs) == [repo_dir.resolve()]

    collector = GitCommitsCollector(cfg, db, privacy)
    res1 = collector.sync_now()
    assert res1["ok"] is True
    assert res1["repos_scanned"] == 1
    assert res1["commits_inserted"] == 1

    # Re-sync must dedup by commit_hash
    res2 = collector.sync_now()
    assert res2["ok"] is True
    assert res2["commits_inserted"] == 0

    events = db.query_git_and_file_events(event_type="git_commit")
    assert len(events) == 1
    assert "ghp_" not in events[0]["title_or_path"]
    assert "[REDACTED_TOKEN]" in events[0]["title_or_path"]
    assert events[0]["author"] == "Test User"


def test_workspace_files_collector_debounce_ignore_and_pause(env_setup):
    cfg, db, privacy, tmp_path = env_setup
    ws = tmp_path / "watched"
    ws.mkdir()
    cfg.watched_dirs = [str(ws)]
    cfg.collectors.workspace_files.debounce_sec = 0.05

    collector = WorkspaceFilesCollector(cfg, db, privacy)

    # Ignored paths must not be queued
    assert collector.record_fs_event("file_modified", ws / ".git" / "index", ws) is False
    assert collector.record_fs_event("file_modified", ws / "node_modules" / "pkg.js", ws) is False
    assert collector.record_fs_event("file_modified", ws / ".venv" / "pyvenv.cfg", ws) is False
    assert collector.record_fs_event("file_modified", ws / "__pycache__" / "a.pyc", ws) is False

    # Rapid saves to same file coalesce via debounce
    target = ws / "src" / "main.py"
    assert collector.record_fs_event("file_created", target, ws) is True
    assert collector.record_fs_event("file_modified", target, ws) is True

    time.sleep(0.08)
    res = collector.sync_now()
    assert res["ok"] is True
    assert res["events_written"] == 1

    events = db.query_git_and_file_events(event_type="file_modified")
    assert len(events) == 1
    assert events[0]["title_or_path"].endswith("main.py")

    # Privacy pause drops/blocks file events
    privacy.pause_for(5)
    assert collector.record_fs_event("file_deleted", target, ws) is False
    privacy.resume()


def test_parsers_smoke_read_only_on_empty_roots(tmp_path: Path):
    """Read-only smoke check ensuring all parsers handle missing directories cleanly."""
    missing = tmp_path / "does_not_exist"
    for parser in (
        AntigravityParser(root_dir=missing),
        DSHParser(root_dir=missing),
        CodexParser(codex_home=missing, extra_dirs=[missing]),
        ClaudeCodeParser(root_dir=missing),
        CustomJSONLParser([str(missing)]),
    ):
        assert parser.discover_files() == []
