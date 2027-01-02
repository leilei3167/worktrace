"""Compare native related-work queries with the stable SQLite and MCP contracts."""

import argparse
import asyncio
import json
import shutil
import sys
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.storage.db import WorkTraceDB

QUERY = "quasarcanary helioscanary"
TEXT = QUERY + " " + "\u6d4b\U00020000" * 170
WORKSPACE = "C:/Synthetic/Analysis"
REPO = "C:/Synthetic/Release"
WINDOW_URL = "https://console.example.invalid/project"
OCR_URL = "HTTPS://history.example.invalid/raw"


def seed_related(data_dir: Path) -> None:
    seed_fixture(data_dir)
    with closing(WorkTraceDB(data_dir / "worktrace.db")) as db:
        def at(minute: int) -> str:
            return f"{FIXTURE_DATE}T17:{minute:02}:00+08:00"

        session = db.upsert_ai_session(
            tool="fixture", external_id="synthetic-related", title="quasarcanary", workspace_path=WORKSPACE,
            updated_at=at(6), source_file="C:/Synthetic/log.jsonl",
        )
        db.replace_ai_turns(session, [{"user_prompt": TEXT, "assistant_reply": TEXT}])
        db.insert_work_card(
            date=FIXTURE_DATE, start_time="17:02", end_time="17:08", title="helioscanary %_ literal",
            project="Roadmap", summary=TEXT, generated_by="manual", key_outputs=list("1234567"),
        )
        db.insert_work_card(date=FIXTURE_DATE, title="any-match decoy", summary="quasarcanary %x not literal")
        db.insert_git_or_file_event(
            timestamp=at(4), event_type="git_commit", repo_or_root=REPO,
            title_or_path="quasarcanary", branch="helioscanary", detail=TEXT,
        )
        for minute in (1, 2):
            db.upsert_window_heartbeat(
                timestamp=at(minute), process_name="fixture.exe", window_title=QUERY,
                url=WINDOW_URL, project_hint="Release", heartbeat_gap_sec=10,
            )
        db.insert_im_activity(at(7), peer_or_channel=QUERY, summary_text=TEXT)
        db.insert_clipboard_event(at(8), "fixture.exe", "fixture", f"{QUERY} {WINDOW_URL},")
        db.insert_ocr_record(at(9), "fixture.exe", "fixture", f"{QUERY} \u8de8\u6e90\u6d4b\u8bd5\u6837\u672c ({OCR_URL}.\u3011")
        db.insert_input_buffer(at(10), at(11), "fixture.exe", "fixture", QUERY)
        db.insert_im_activity("2025-03-06T00:01:00+08:00", summary_text=f"{QUERY} next-day decoy")


def cases(db_file: Path) -> list[tuple[dict, dict]]:
    today = datetime.now().astimezone().date()
    day = {"start_date": FIXTURE_DATE, "end_date": FIXTURE_DATE}
    inputs = [
        ({"query": f"  {QUERY}  ", "start_date": f"{FIXTURE_DATE}T14:00:00"}, day),
        ({"query": "quasarcanary missing-term", **day}, day),
        ({"query": "%_", **day}, day),
        ({"query": "\u6d4b\u8bd5\u6837\u672c", **day}, day),
        ({"query": QUERY, "limit": 1, **day}, {"limit": 1, **day}),
        ({"query": QUERY, "limit": 0, **day}, {"limit": 0, **day}),
        ({"query": QUERY, "limit": -5, **day}, {"limit": -5, **day}),
        ({"query": QUERY, "days": 0}, {}),
        ({"query": QUERY}, {"start_date": str(today - timedelta(days=14)), "end_date": str(today)}),
        ({"query": "  ", "start_date": "-2d"}, {"start_date": str(today - timedelta(days=2)), "end_date": str(today)}),
    ]
    with closing(WorkTraceDB(db_file)) as db:
        expected = [db.find_related_records(args["query"], **filters) for args, filters in inputs]
    main = expected[0]
    assert main["discovered_locations"] == {
        "workspace_paths": [REPO, WORKSPACE], "urls": [OCR_URL, WINDOW_URL], "projects": ["Release", "Roadmap"],
    }
    for section in ("ai_matches", "work_cards", "git_and_files", "windows", "im_records"):
        assert len(main[section]) == 1
    assert main["windows"][0]["hit_count"] == 2
    assert len(main["ai_matches"][0]["assistant_reply"]) == 300
    assert main["work_cards"][0]["key_outputs"] == list("123456")
    assert {row["source_type"] for row in main["other_hits"]} == {"clipboard", "screen_ocr", "input_buffer"}
    assert len(expected[1]["work_cards"]) == 2 and len(expected[2]["work_cards"]) == 1
    assert len(expected[3]["other_hits"]) == 1 and not expected[9]["other_hits"]
    return [(args, result) for (args, _), result in zip(inputs, expected, strict=True)]


async def probe(session: ClientSession, expected: list[tuple[dict, dict]], label: str) -> None:
    await session.initialize()
    if not any(tool.name == "find_related_work" for tool in (await session.list_tools()).tools):
        raise RuntimeError(f"{label} tools/list did not advertise find_related_work")
    for index, (args, reference) in enumerate(expected):
        result = await session.call_tool("find_related_work", args)
        if result.model_dump(by_alias=True)["isError"] or len(result.content) != 1 or not isinstance(result.content[0], types.TextContent):
            raise RuntimeError(f"{label} find_related_work failed at case {index}")
        actual = json.loads(result.content[0].text)
        if actual != reference:
            sections = [key for key in reference.keys() | actual.keys() if actual.get(key) != reference.get(key)]
            raise RuntimeError(f"{label} find_related_work differs at case {index}: {', '.join(sorted(sections))}")


async def probe_stdio(command: list[str], data_dir: Path, expected: list[tuple[dict, dict]], label: str) -> None:
    server = StdioServerParameters(
        command=command[0], args=[*command[1:], "--mcp-stdio", "--data-dir", str(data_dir)], cwd=data_dir,
        env={
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "WORKTRACE_DATA_DIR": str(data_dir),
            "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1",
        },
    )
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        await probe(session, expected, label)


async def smoke(exe: Path, legacy_exe: Path | None) -> None:
    exe = exe.resolve(strict=True)
    legacy_cmd = [str(legacy_exe.resolve(strict=True))] if legacy_exe else [sys.executable, "-m", "worktrace.main"]
    with TemporaryDirectory(prefix="worktrace_native_related_") as directory:
        legacy, stdio, http = (Path(directory) / name for name in ("legacy", "stdio", "http"))
        seed_related(legacy)
        expected = cases(legacy / "worktrace.db")
        shutil.copytree(legacy, stdio)
        shutil.copytree(legacy, http)
        before = (legacy / "worktrace.db").read_bytes()
        async with asyncio.timeout(60):
            await probe_stdio(legacy_cmd, legacy, expected, "Legacy stdio")
            async with native_client(exe, http) as client:
                url = str(client.base_url.join("mcp/"))
                async with streamable_http_client(url) as (read, write, *_), ClientSession(read, write) as session:
                    await probe(session, expected, "Native HTTP")
            await probe_stdio([str(exe)], stdio, expected, "Native stdio")
        assert (stdio / "worktrace.db").read_bytes() == (http / "worktrace.db").read_bytes() == before


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--legacy-exe", type=Path)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe, args.legacy_exe))
    print("Native related-work parity smoke passed.")


if __name__ == "__main__":
    main()
