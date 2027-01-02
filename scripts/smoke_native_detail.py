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
from scripts.r01_fixture import seed_fixture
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


async def check_mcp_detail(session: ClientSession, expected: dict) -> None:
    await session.initialize()
    tools = await session.list_tools()
    if "get_record_detail" not in {tool.name for tool in tools.tools}:
        raise RuntimeError("Native MCP get_record_detail is not registered")
    for (source, row_id), item in {**expected, ("card", 1234567): None}.items():
        response = await session.call_tool("get_record_detail", {"source": source, "id": row_id})
        result = (
            {"found": True, "record": item}
            if item is not None
            else {"found": False, "source": source, "id": row_id, "error": "Record not found"}
        )
        if response.model_dump(by_alias=True).get("isError") or len(response.content) != 1 or response.content[0].type != "text":
            raise RuntimeError(f"MCP item detail failed for {source} ID {row_id}")
        if json.loads(response.content[0].text) != result:
            raise RuntimeError(f"MCP item detail differs for {source} ID {row_id}")


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_detail_") as directory:
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        file = data_dir / "worktrace.db"
        expected = {}
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as sql, closing(WorkTraceDB(file)) as legacy:
            for table, aliases in SOURCES.items():
                ids = [row[0] for row in sql.execute(f"SELECT id FROM {table} ORDER BY id")]
                if not ids:
                    raise RuntimeError(f"The detail fixture did not populate {table}")
                for source in aliases:
                    for row_id in ids:
                        expected[source, row_id] = legacy.get_item_detail(source, row_id)
        original = file.read_bytes()
        async with native_client(exe, data_dir) as client:
            with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                async with streamable_http_client(str(client.base_url.join("/mcp/"))) as (read, write, *_):
                    async with ClientSession(read, write) as session:
                        await check_mcp_detail(session, expected)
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
                await check_mcp_detail(session, expected)
        if file.read_bytes() != original:
            raise RuntimeError("Native item detail modified the legacy database")
    print(f"Native REST and both MCP detail transports match {len(expected)} source and ID combinations.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe))


if __name__ == "__main__":
    main()
