"""Verify the MCP timeline on a disposable legacy database with the official SDK."""

import argparse
import asyncio
import json
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.storage.db import WorkTraceDB

LONG_TEXT = "\u4e2d\U00020000" * 150
DETAIL_HINT = "Use get_record_detail(source, id) for full content"


def seed_timeline(data_dir: Path, today: date) -> None:
    seed_fixture(data_dir)
    db_file = data_dir / "worktrace.db"
    with closing(sqlite3.connect(db_file)) as db, db:
        db.executemany(
            """INSERT INTO window_events (started_at, ended_at, process_name, window_title, duration_sec)
               VALUES (?, ?, 'fixture.exe', ?, 6)""",
            [(f"{today}T08:00:00", f"{today}T08:00:06", f"Synthetic window {i}") for i in range(85)],
        )
    with closing(WorkTraceDB(db_file)) as db:
        for minute, text in (("01", LONG_TEXT), ("02", LONG_TEXT + "tail")):
            db.insert_ocr_record(
                captured_at=f"{FIXTURE_DATE}T23:{minute}:00", process_name="fixture.exe",
                window_title=f"Length boundary {minute}", ocr_text=text,
            )


async def probe(session: ClientSession, today: date) -> dict:
    await session.initialize()
    tools = (await session.list_tools()).tools
    tool = next((tool for tool in tools if tool.name == "get_timeline"), None)
    if tool is None:
        raise RuntimeError("MCP tools/list did not advertise get_timeline")
    schema = tool.model_dump(by_alias=True)["inputSchema"]
    assert not schema.get("required")
    assert set(schema["properties"]) == {"date", "granularity", "sources", "limit"}

    async def call(**params):
        result = await session.call_tool("get_timeline", params)
        if result.model_dump(by_alias=True)["isError"] or len(result.content) != 1 or not isinstance(result.content[0], types.TextContent):
            raise RuntimeError(f"MCP get_timeline did not return a text result for {params}")
        return json.loads(result.content[0].text)

    default = await call()
    assert (default["date"], default["granularity"], default["count"]) == (str(today), "session", 80)
    assert default["items"] == (await call(date="today", sources=[]))["items"]
    assert default["items"] == (await call(date="\u4eca\u5929", sources=None))["items"]
    assert len((await call(limit=100))["items"]) >= 85
    assert len((await call(limit=-1))["items"]) == (await call(limit=1000))["count"] - 1
    assert (await call(limit=0))["items"] == []
    assert (await call(sources=["unknown-source"]))["items"] == []
    assert (await call(date="yesterday"))["date"] == str(today - timedelta(days=1))
    monday = today - timedelta(days=today.weekday())
    assert (await call(date="last_week"))["date"] == str(monday - timedelta(days=7))
    assert (await call(date="-2D"))["date"] == str(today - timedelta(days=2))

    raw = await call(date=f" {FIXTURE_DATE}T11:22:00 ", granularity="raw", sources=[" OCR "], limit=100)
    assert raw["date"] == FIXTURE_DATE and raw["granularity"] == "raw"
    assert {item["source"] for item in raw["items"]} == {"screen_ocr"}
    by_title = {item["meta"]["window_title"]: item for item in raw["items"]}
    assert by_title["Length boundary 01"]["full_detail"] == LONG_TEXT
    assert "detail_hint" not in by_title["Length boundary 01"]
    assert by_title["Length boundary 02"]["full_detail"] == LONG_TEXT
    assert by_title["Length boundary 02"]["detail_hint"] == DETAIL_HINT
    return {"default": default, "raw": raw}


async def probe_stdio(command: list[str], data_dir: Path, today: date) -> dict:
    server = StdioServerParameters(
        command=command[0],
        args=[*command[1:], "--mcp-stdio", "--data-dir", str(data_dir)],
        cwd=data_dir,
        env={
            "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
            "WORKTRACE_DATA_DIR": str(data_dir),
            "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1",
        },
    )
    async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
        return await probe(session, today)


async def smoke(exe: Path, legacy_exe: Path | None) -> None:
    exe = exe.resolve(strict=True)
    legacy_cmd = [str(legacy_exe.resolve(strict=True))] if legacy_exe else [sys.executable, "-m", "worktrace.main"]
    today = datetime.now().astimezone().date()
    with TemporaryDirectory(prefix="worktrace_native_mcp_timeline_") as directory:
        legacy, stdio, http = (Path(directory) / name for name in ("legacy", "stdio", "http"))
        seed_timeline(legacy, today)
        shutil.copytree(legacy, stdio)
        shutil.copytree(legacy, http)
        before = (legacy / "worktrace.db").read_bytes()
        async with asyncio.timeout(60):
            reference = await probe_stdio(legacy_cmd, legacy, today)
            async with native_client(exe, http) as client:
                url = str(client.base_url.join("mcp/"))
                async with streamable_http_client(url) as (read, write, *_), ClientSession(read, write) as session:
                    actual_http = await probe(session, today)
            actual_stdio = await probe_stdio([str(exe)], stdio, today)
        assert actual_http == actual_stdio == reference
        assert (stdio / "worktrace.db").read_bytes() == (http / "worktrace.db").read_bytes() == before


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--legacy-exe", type=Path, help="Compare with this portable stable executable instead of source")
    args = parser.parse_args()
    asyncio.run(smoke(args.exe, args.legacy_exe))
    print("Native MCP timeline parity smoke passed.")


if __name__ == "__main__":
    main()
