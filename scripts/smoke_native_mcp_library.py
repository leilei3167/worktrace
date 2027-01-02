"""Compare native MCP activity-library results with the old MCP tool implementations."""

import argparse
import asyncio
import json
import os
import shutil
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.mcp_server import create_mcp_server
from worktrace.storage.db import WorkTraceDB


async def check(session: ClientSession, cases: list[tuple[str, dict, dict]]) -> None:
    await session.initialize()
    tools = await session.list_tools()
    missing = {tool for tool, _, _ in cases} - {tool.name for tool in tools.tools}
    if missing:
        raise RuntimeError(f"Native MCP tools not registered: {sorted(missing)}")
    for name, arguments, expected in cases:
        response = await session.call_tool(name, arguments)
        if response.model_dump(by_alias=True).get("isError") or len(response.content) != 1 or response.content[0].type != "text":
            raise RuntimeError(f"Native MCP {name} did not return one plain text result")
        if json.loads(response.content[0].text) != expected:
            raise RuntimeError(f"Native MCP {name} differs from the legacy result")


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_mcp_lib_") as temporary:
        directory = Path(temporary)
        native_dir, legacy_dir = directory / "native", directory / "legacy"
        seed_fixture(legacy_dir)
        legacy_file = legacy_dir / "worktrace.db"
        day = {"start_date": FIXTURE_DATE, "end_date": FIXTURE_DATE}
        with closing(WorkTraceDB(legacy_file)) as db, patch.dict(os.environ, {"WORKTRACE_DATA_DIR": str(legacy_dir)}):
            session_id = db.upsert_ai_session(
                "synthetic-tool", "priority-fixture", title="Synthetic session", updated_at=f"{FIXTURE_DATE}T19:00:00+08:00",
            )
            db.replace_ai_turns(session_id, [
                {"user_prompt": f"scratch turn {index}", "assistant_reply": "ordinary"} for index in range(11)
            ] + [{"user_prompt": "prioritysubject", "assistant_reply": "\u7ec4" * 450}])
            card = dict(date=FIXTURE_DATE, title="Synthetic work", project="Scratch Tools", category="Coding")
            db.insert_work_card(**card, start_time="10:00", end_time="10:30", summary="obsolete")
            generated_id = db.insert_work_card(**card, start_time="10:00", end_time="10:30", key_outputs=["scratchdecision"])
            earlier_manual = db.insert_work_card(**card, start_time="10:00", end_time="10:30", generated_by="manual")
            later_manual = db.insert_work_card(**card, start_time="10:00", end_time="10:30", generated_by="manual")
            fallback_id = db.insert_work_card(**card, created_at=f"{FIXTURE_DATE}T11:45:00+08:00")
            legacy = create_mcp_server(db=db)
            cases = []
            for name, arguments in [
                ("get_ai_sessions", {**day, "tool": "synthetic-tool", "query": "prioritysubject"}),
                ("get_ai_sessions", {**day, "tool": "synthetic-tool"}),
                ("get_ai_sessions", {**day, "tool": "unknown"}),
                ("get_im_and_mail_records", {**day, "platform": "feishu", "query": "\u65e5\u62a5"}),
                ("get_im_and_mail_records", {**day, "category": "unknown"}),
                ("get_work_cards", {**day, "project": "scratch tools", "category": " coding "}),
                ("get_work_cards", {**day, "query": " scratchdecision ", "limit": 0}),
                ("get_work_cards", {**day, "project": "scratch tools", "limit": -1}),
            ]:
                response = await legacy.call_tool(name, arguments)
                cases.append((name, arguments, json.loads(response.content[0].text)))
        prioritized = cases[0][2]["sessions"][0]["turns"]
        default_turns = cases[1][2]["sessions"][0]["turns"]
        if (len(prioritized), prioritized[0]["turn_index"], len(prioritized[0]["assistant_reply"])) != (10, 11, 400):
            raise RuntimeError("The synthetic session did not exercise turn priority and truncation")
        if len(default_turns) != 10 or default_turns[-1]["turn_index"] != 9 or not cases[3][2]["records"]:
            raise RuntimeError("The synthetic history did not exercise default turn order and messages")
        cards = cases[5][2]["cards"]
        if [row["id"] for row in cards] != [later_manual, earlier_manual, generated_id, fallback_id] or cards[-1]["time_point"] != "11:45":
            raise RuntimeError("The fixture did not exercise deduplication, manual preservation and time fallback")
        shutil.copytree(legacy_dir, native_dir)
        file = native_dir / "worktrace.db"
        original = file.read_bytes()
        async with native_client(exe, native_dir) as client:
            with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                async with streamable_http_client(str(client.base_url.join("/mcp/"))) as (read, write, *_):
                    async with ClientSession(read, write) as session:
                        await check(session, cases)
        params = StdioServerParameters(
            command=str(exe.resolve(strict=True)), args=["--mcp-stdio", "--data-dir", str(native_dir)], cwd=directory,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await check(session, cases)
        if file.read_bytes() != original:
            raise RuntimeError("MCP activity library modified the copied database")
    print(f"Native MCP activity library matches {len(cases)} legacy cases on both transports.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe))


if __name__ == "__main__":
    main()
