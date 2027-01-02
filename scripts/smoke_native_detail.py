"""Compare native detail responses for each source and alias in a synthetic old database."""

import argparse
import asyncio
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, SEARCH_TERM, seed_fixture
from worktrace.storage.db import WorkTraceDB

SOURCES = {
    "window_events": ("window",),
    "screen_ocr_records": ("screen_ocr", "ocr"),
    "input_buffers": ("input_buffer", "input"),
    "clipboard_events": ("clipboard",),
    "ai_sessions": ("ai_session", "ai"),
    "ai_turns": ("ai_turn",),
    "im_activities": ("im_activity", "im", "feishu"),
    "git_and_file_events": ("git_file", "git", "file", "git_commit", "file_modified", "file_created", "file_deleted"),
    "work_cards": ("work_card", "card"),
    "saved_reports": ("saved_report", "report"),
}


async def check_mcp(session: ClientSession, expected: dict, searches: list[tuple[dict, list[dict]]]) -> None:
    await session.initialize()
    tools = await session.list_tools()
    missing = {"get_record_detail", "search_activities"} - {tool.name for tool in tools.tools}
    if missing:
        raise RuntimeError(f"Native MCP tools not registered: {sorted(missing)}")

    async def call(name: str, arguments: dict) -> dict:
        response = await session.call_tool(name, arguments)
        if response.model_dump(by_alias=True).get("isError") or len(response.content) != 1 or response.content[0].type != "text":
            raise RuntimeError(f"Native MCP {name} did not return one plain text result")
        return json.loads(response.content[0].text)

    for (source, row_id), item in {**expected, ("card", 1234567): None}.items():
        result = (
            {"found": True, "record": item}
            if item is not None
            else {"found": False, "source": source, "id": row_id, "error": "Record not found"}
        )
        if await call("get_record_detail", {"source": source, "id": row_id}) != result:
            raise RuntimeError(f"MCP item detail differs for {source} ID {row_id}")
    for index, (arguments, rows) in enumerate(searches, 1):
        result = {"query": arguments["query"], "count": len(rows), "results": rows}
        if await call("search_activities", arguments) != result:
            raise RuntimeError(f"MCP activity search differs in case {index}")


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_detail_") as directory:
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        file = data_dir / "worktrace.db"
        expected = {}
        bounds = {"start_date": FIXTURE_DATE, "end_date": FIXTURE_DATE}
        queries = [
            {"query": SEARCH_TERM, **bounds, "sources": [" OCR ", "screen_ocr"]},
            {"query": "\u8de8\u65e5\u68c0\u7d22", "sources": ["ocr"], "limit": 1},
            {"query": SEARCH_TERM, "sources": ["screen_ocr,window"]},
            {"query": SEARCH_TERM, "limit": -1},
            {"query": "   "},
        ]
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as sql, closing(WorkTraceDB(file)) as legacy:
            for table, aliases in SOURCES.items():
                ids = [row[0] for row in sql.execute(f"SELECT id FROM {table} ORDER BY id")]
                if not ids:
                    raise RuntimeError(f"The detail fixture did not populate {table}")
                for source in aliases:
                    for row_id in ids:
                        expected[source, row_id] = legacy.get_item_detail(source, row_id)
            searches = [(arguments, legacy.search(**arguments)) for arguments in queries]
            if len(searches[0][1]) != 2 or len(searches[1][1]) != 1 or searches[2][1]:
                raise RuntimeError("The synthetic fixture did not exercise date, source and limit filtering")
        original = file.read_bytes()
        async with native_client(exe, data_dir) as client:
            with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                async with streamable_http_client(str(client.base_url.join("/mcp/"))) as (read, write, *_):
                    async with ClientSession(read, write) as session:
                        await check_mcp(session, expected, searches)
            for (source, row_id), item in expected.items():
                response = await client.get("/api/item-detail", params={"id": row_id, "source": source})
                if response.status_code != 200 or response.json() != {"ok": True, "item": item}:
                    raise RuntimeError(f"Native item detail differs for {source} ID {row_id}")
            if (await client.get("/api/item-detail", params={"id": 1234567, "source": "card"})).status_code != 404:
                raise RuntimeError("Native item detail accepted a missing ID")
            if (await client.get("/api/item-detail", params={"id": 0, "source": "card"})).status_code != 422:
                raise RuntimeError("Native item detail accepted an invalid ID")
        parameters = StdioServerParameters(
            command=str(exe.resolve(strict=True)), args=["--mcp-stdio", "--data-dir", str(data_dir)], cwd=directory,
        )
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                await check_mcp(session, expected, searches)
        if file.read_bytes() != original:
            raise RuntimeError("Native item detail modified the legacy database")
    print(f"Native detail and MCP search match {len(expected)} records and {len(searches)} searches.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe))


if __name__ == "__main__":
    main()
