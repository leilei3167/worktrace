"""Compare native offline Codex rollout import with the legacy parser and store."""

import argparse
import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from worktrace.collectors.ai_agent_collector import AIAgentCollector, CodexParser
from worktrace.config import AppConfig, save_config
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB


def fixture_rows() -> list[dict]:
    return [
        {"type": "session_meta", "timestamp": "2025-03-05T09:20:00Z",
         "payload": {"id": "synthetic-session", "cwd": "C:/demo/workspace"}},
        {"type": "response_item", "timestamp": "2025-03-05T09:21:00Z", "payload": {
            "type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "Synthetic work note secret=fixturevalue"},
                {"type": "tool_result", "text": "fixtureinternalresult"},
            ],
        }},
        {"type": "response_item", "timestamp": "2025-03-05T09:22:00Z", "payload": {
            "type": "reasoning", "summary": [{"type": "summary_text", "text": "fixtureinternalreasoning"}],
        }},
        {"type": "response_item", "timestamp": "2025-03-05T09:23:00Z", "payload": {
            "type": "message", "role": "assistant", "model": "demo-model", "content": [
                {"type": "output_text", "text": "Prepared the synthetic schedule codexcontractmarker"},
            ],
        }},
        {"type": "event_msg", "timestamp": "2025-03-05T09:24:00Z", "payload": {
            "type": "user_message", "message": "Follow-up about a second synthetic topic",
        }},
        {"type": "event_msg", "timestamp": "2025-03-05T09:25:00Z", "payload": {
            "type": "agent_message", "message": "Second synthetic response",
        }},
    ]


def write_rollout(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def contents(data_dir: Path) -> tuple[list, list, list]:
    with closing(sqlite3.connect(data_dir / "worktrace.db")) as db:
        sessions = db.execute("SELECT * FROM ai_sessions ORDER BY id").fetchall()
        turns = db.execute("SELECT * FROM ai_turns ORDER BY id").fetchall()
        index = [
            (*row, json.loads(metadata))
            for *row, metadata in db.execute(
                "SELECT source_type, source_id, timestamp, title, body, metadata_json "
                "FROM search_index WHERE source_type = 'ai_session' ORDER BY source_id"
            )
        ]
    return sessions, turns, index


def run_cli(exe: Path, log: Path, data: Path, *extra: str) -> subprocess.CompletedProcess:
    args = [str(exe), "--import-codex-jsonl", str(log), "--data-dir", str(data), *extra]
    return subprocess.run(args, cwd=data.parent, capture_output=True, timeout=15)


def require_success(result: subprocess.CompletedProcess, sessions: int, turns: int) -> None:
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert json.loads(result.stdout) == {"sessions_updated": sessions, "turns_saved": turns}


def require_refusal(result: subprocess.CompletedProcess, message: bytes) -> None:
    assert result.returncode != 0
    assert message in result.stderr, result.stderr.decode(errors="replace")
    assert not result.stdout


async def verify_library(exe: Path, data: Path, session_id: int) -> None:
    async with native_client(exe, data) as client:
        result = await client.get("/api/ai-sessions", params={"q": "codexcontractmarker", "tool": "codex"})
        assert [session["id"] for session in result.raise_for_status().json()["sessions"]] == [session_id]
        detail = await client.get("/api/item-detail", params={"source": "ai_session", "id": session_id})
        turns = detail.raise_for_status().json()["item"]["turns"]
        assert len(turns) == 3
        assert turns[-1]["assistant_reply"] == "Final synthetic acknowledgement"
        result = await client.get("/api/search", params={"q": "codexcontractmarker", "sources": "ai_session"})
        assert [hit["source_id"] for hit in result.raise_for_status().json()["results"]] == [session_id]


def verify_snapshot_updates(exe: Path, log: Path, native: Path, initial: tuple[list, list, list]) -> None:
    args = (exe, log, native, "--write-copy")
    require_success(run_cli(*args), 0, 0)
    assert contents(native) == initial

    rows = [*fixture_rows(), {
        "type": "message", "role": "user", "timestamp": "2025-03-05T09:26:00Z", "content": "Append a synthetic topic",
    }, {
        "type": "response_item", "timestamp": "2025-03-05T09:27:00Z", "payload": {
            "type": "message", "role": "assistant", "phase": "commentary", "content": "fixtureinterimcommentary",
        },
    }, {
        "type": "event_msg", "timestamp": "2025-03-05T09:27:00Z", "payload": {
            "type": "agent_message", "phase": "commentary", "message": "fixtureinterimcommentary",
        },
    }]
    write_rollout(log, rows)
    require_success(run_cli(*args), 1, 1)
    appended = contents(native)
    assert appended[0][0][0] == initial[0][0][0]
    assert appended[1][:2] == initial[1]
    assert appended[1][-1][5] == ""
    assert "fixtureinterimcommentary" not in appended[2][0][4]

    rows.append({"type": "response_item", "timestamp": "2025-03-05T09:28:00Z", "payload": {
        "type": "message", "role": "assistant", "phase": "final_answer", "content": "Final synthetic acknowledgement",
    }})
    write_rollout(log, rows)
    require_success(run_cli(*args), 1, 1)
    complete = contents(native)
    assert complete[1][:2] == initial[1]
    assert complete[1][-1][0] == appended[1][-1][0]
    assert complete[1][-1][5] == "Final synthetic acknowledgement"
    assert len(complete[2]) == 1
    assert "Final synthetic acknowledgement" in complete[2][0][4]
    require_success(run_cli(*args), 0, 0)

    write_rollout(log, fixture_rows())
    require_refusal(run_cli(*args), b"does not safely extend")
    rows[1]["payload"]["content"][0]["text"] = "Conflicting synthetic question"
    write_rollout(log, rows)
    require_refusal(run_cli(*args), b"does not safely extend")
    with log.open("ab") as raw:
        raw.write(b"{incomplete fixture")
    require_refusal(run_cli(*args), b"Invalid Codex JSONL record")
    assert contents(native) == complete
    asyncio.run(verify_library(exe, native, complete[0][0][0]))


def smoke(exe: Path) -> None:
    exe = exe.resolve(strict=True)
    with TemporaryDirectory(prefix="worktrace_native_codex_import_") as directory:
        root = Path(directory).resolve()
        native, legacy, log = root / "native", root / "legacy", root / "synthetic rollout.jsonl"
        write_rollout(log, fixture_rows())
        config = AppConfig()
        with closing(WorkTraceDB(legacy / "worktrace.db")) as db:
            parser = CodexParser(codex_home=root, extra_dirs=[])
            collector = AIAgentCollector(config, db, PrivacyGuard(config), parsers=[parser], auto_scanner=object())
            assert collector._persist_sessions(parser.parse_file(log)) == (1, 2)
        expected = contents(legacy)
        assert expected[1][0][4] == "Synthetic work note secret=[REDACTED]"
        assert "fixtureinternal" not in expected[2][0][4]

        with closing(WorkTraceDB(native / "worktrace.db")):
            pass
        save_config(config, native)
        require_refusal(run_cli(exe, log, native), b"--write-copy")
        require_refusal(run_cli(exe, log, native, "--write-copy"), b"isolated write marker")
        marker = native / ".worktrace-native-copy"
        marker.write_bytes(b"worktrace-native-isolated-copy-v1\n")
        require_refusal(run_cli(exe, log, native, "--write-copy", "--headless", "--port", "0"), b"cannot be used with")
        require_refusal(run_cli(exe, root / "history.jsonl", native, "--write-copy"), b"not history.jsonl")
        require_refusal(run_cli(exe, root / "archive.jsonl.zst", native, "--write-copy"), b"uncompressed")
        if os.name == "nt":
            link = root / "hard-linked.jsonl"
            os.link(log, link)
            require_refusal(run_cli(exe, link, native, "--write-copy"), b"hard links")
            link.unlink()
        assert contents(native) == ([], [], [])

        broken = root / "fault-fixture"
        shutil.copytree(native, broken)
        with closing(sqlite3.connect(broken / "worktrace.db")) as db, db:
            db.execute("DROP TABLE search_index")
        require_refusal(run_cli(exe, log, broken, "--write-copy"), b"Cannot write Codex history")
        with closing(sqlite3.connect(broken / "worktrace.db")) as db:
            assert db.execute("SELECT COUNT(*) FROM ai_sessions").fetchone() == (0,)
            assert db.execute("SELECT COUNT(*) FROM ai_turns").fetchone() == (0,)

        source = log.read_bytes()
        require_success(run_cli(exe, log, native, "--write-copy"), 1, 2)
        assert log.read_bytes() == source
        assert contents(native) == expected
        verify_snapshot_updates(exe, log, native, expected)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    smoke(args.exe)
    print("Native offline Codex import smoke passed.")


if __name__ == "__main__":
    main()
