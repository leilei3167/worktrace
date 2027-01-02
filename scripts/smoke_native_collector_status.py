"""Compare native MCP storage status and verify it reflects the current process."""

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
from scripts.r01_fixture import seed_fixture
from worktrace.mcp_server import create_mcp_server
from worktrace.storage.db import WorkTraceDB

TOOL = "get_collector_status"


async def status(session: ClientSession) -> dict:
    await session.initialize()
    if TOOL not in {tool.name for tool in (await session.list_tools()).tools}:
        raise RuntimeError(f"Native MCP tool is missing: {TOOL}")
    response = await session.call_tool(TOOL, {})
    if response.model_dump(by_alias=True).get("isError") or len(response.content) != 1 or response.content[0].type != "text":
        raise RuntimeError(f"Native MCP {TOOL} did not return one plain text result")
    return json.loads(response.content[0].text)


def compare(actual: dict, expected: dict) -> None:
    if not Path(actual["db_stats"]["db_path"]).samefile(expected["db_stats"]["db_path"]):
        raise RuntimeError("Native status identified the wrong database file")
    actual["db_stats"]["db_path"] = expected["db_stats"]["db_path"]
    fields = {key for key in actual.keys() | expected.keys() if actual.get(key) != expected.get(key)}
    storage = {key for key in expected["db_stats"] if actual.get("db_stats", {}).get(key) != expected["db_stats"][key]}
    if fields:
        raise RuntimeError(f"Native status differs in fields: {sorted(fields)}; storage fields: {sorted(storage)}")


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_collector_status_") as directory:
        legacy, native = (Path(directory) / name for name in ("legacy", "native"))
        seed_fixture(legacy)
        config_file = legacy / "config.json"
        config = json.loads(config_file.read_text(encoding="utf-8"))
        config["watched_dirs"] = ["synthetic-workspace"]
        config_file.write_text(json.dumps(config), encoding="utf-8")
        with closing(WorkTraceDB(legacy / "worktrace.db")) as db, patch.dict(os.environ, {"WORKTRACE_DATA_DIR": str(legacy)}):
            response = await create_mcp_server(db=db).call_tool(TOOL, {})
            expected = json.loads(response.content[0].text)
        shutil.copytree(legacy, native)
        db_path = native / "worktrace.db"
        before = db_path.read_bytes()
        expected["db_stats"]["db_path"] = str(db_path)
        parameters = StdioServerParameters(
            command=str(exe.resolve(strict=True)), args=["--mcp-stdio", "--data-dir", str(native)], cwd=native,
        )
        async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
            compare(await status(session), expected)
        async with native_client(exe, native) as client:
            runtime = (await client.get("/api/status")).raise_for_status().json()
            expected["collectors"] = {"collectors": runtime["collectors"], "privacy_paused": runtime["privacy_paused"]}
            with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                async with streamable_http_client(str(client.base_url.join("/mcp/"))) as (read, write, *_), ClientSession(read, write) as session:
                    compare(await status(session), expected)
        if db_path.read_bytes() != before:
            raise RuntimeError("Reading the status changed the database")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe))
    print("Native MCP collector status passed on both transports.")
