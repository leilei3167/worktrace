"""Compare WorkTrace behavior on a fixed synthetic workday."""

import argparse
import asyncio
import json
import os
import shutil
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any


def compare_snapshots(expected: dict[str, Any], observed: dict[str, Any]) -> None:
    if not isinstance(expected, dict) or expected.keys() != observed.keys():
        raise ValueError("Snapshot sections differ")
    changed = [
        section for section in expected
        if json.dumps(expected[section], sort_keys=True) != json.dumps(observed[section], sort_keys=True)
    ]
    if changed:
        raise ValueError(f"Snapshot sections changed: {', '.join(changed)}")


async def probe_stdio(
    command: list[str], data_dir: Path, *, day: str, timeout: float = 30
) -> dict[str, Any]:
    tools, reports = await probe_stdio_tool(command, data_dir, "get_saved_reports", {
        "start_date": day, "end_date": day, "report_type": "daily", "source": "manual",
    }, timeout=timeout)
    return {"tools": tools, "reports": reports}


async def probe_stdio_tool(
    command: list[str], data_dir: Path, tool: str, arguments: dict, *, timeout: float = 30,
) -> tuple[list[str], dict[str, Any]]:
    env = {
        **os.environ,
        "WORKTRACE_DATA_DIR": str(data_dir.resolve()),
        "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1",
    }
    proc = await asyncio.create_subprocess_exec(
        *command,
        "--mcp-stdio",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None

    async def send(method: str, *, request_id: int | None = None, params: dict | None = None) -> None:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if request_id is not None:
            message["id"] = request_id
        if params is not None:
            message["params"] = params
        proc.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        await proc.stdin.drain()

    async def response(request_id: int) -> dict[str, Any]:
        while line := await proc.stdout.readline():
            try:
                message = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise ValueError("Non-JSON output from MCP stdio") from None
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise ValueError("Invalid JSON-RPC frame from MCP stdio")
            if "id" not in message and isinstance(message.get("method"), str):
                continue
            if message.get("id") != request_id or not isinstance(message.get("result"), dict):
                raise ValueError(f"MCP stdio request {request_id} failed")
            return message["result"]
        raise ValueError(f"MCP stdio closed before response {request_id}")

    try:
        async with asyncio.timeout(timeout):
            await send("initialize", request_id=1, params={
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "worktrace-r01", "version": "1"},
            })
            initialized = await response(1)
            if not initialized.get("protocolVersion") or "tools" not in initialized.get("capabilities", {}):
                raise ValueError("MCP stdio did not advertise tools")
            await send("notifications/initialized")
            await send("tools/list", request_id=2)
            tools = await response(2)
            await send("tools/call", request_id=3, params={
                "name": tool,
                "arguments": arguments,
            })
            result = await response(3)
            proc.stdin.close()
            if await proc.stdout.read() or await proc.wait() != 0:
                raise ValueError("MCP stdio did not shut down cleanly")
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()

    content = result.get("content")
    if (
        result.get("isError") or not isinstance(content, list) or len(content) != 1
        or not isinstance(content[0], dict) or content[0].get("type") != "text"
        or not isinstance(content[0].get("text"), str)
    ):
        raise ValueError(f"MCP {tool} did not return a single text result")
    return sorted(item["name"] for item in tools["tools"]), json.loads(content[0]["text"])


def _mcp_snapshot(result: dict[str, Any], day: str) -> dict[str, Any]:
    payload = result["reports"]
    reports = payload["reports"]
    if payload["count"] != 1 or len(reports) != 1:
        raise ValueError("MCP did not return the one seeded daily report")
    report = reports[0]
    if (report["report_date"], report["source"]) != (day, "manual") or not report["markdown"]:
        raise ValueError("MCP returned the wrong seeded daily report")
    return {
        "tools": result["tools"],
        "reports": {**payload, "reports": [
            {key: value for key, value in report.items() if key not in {"created_at", "updated_at"}},
        ]},
    }


def _check_saved_report(data_dir: Path, expected: dict[str, Any]) -> None:
    uri = (data_dir / "worktrace.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        if db.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError("Seeded database failed SQLite quick_check after shutdown")
        row = db.execute(
            "SELECT report_date, source, markdown FROM saved_reports WHERE id = ?", (expected["id"],)
        ).fetchone()
        if row != (expected["report_date"], expected["source"], expected["markdown"]):
            raise ValueError("Seeded daily report changed or vanished after shutdown")


async def capture(exe: Path | None) -> dict[str, Any]:
    from scripts.r01_fixture import FIXTURE_DATE, SEARCH_TERM, seed_fixture
    from scripts.r01_http import probe_source_http

    command = [str(exe)] if exe else [sys.executable, "-m", "worktrace.main"]
    with TemporaryDirectory(prefix="worktrace_r01_") as directory:
        root = Path(directory).resolve()
        http_dir, stdio_dir = root / "http", root / "stdio"
        seed_fixture(http_dir)
        shutil.copytree(http_dir, stdio_dir)
        rest, http_result = await probe_source_http(http_dir, day=FIXTURE_DATE, search_term=SEARCH_TERM)
        stdio_result = await probe_stdio(command, stdio_dir, day=FIXTURE_DATE)
        mcp_http = _mcp_snapshot(http_result, FIXTURE_DATE)
        mcp_stdio = _mcp_snapshot(stdio_result, FIXTURE_DATE)
        compare_snapshots(mcp_http, mcp_stdio)
        report = mcp_http["reports"]["reports"][0]
        for data_dir in (http_dir, stdio_dir):
            _check_saved_report(data_dir, report)
        return {"rest": rest, "mcp_http": mcp_http, "mcp_stdio": mcp_stdio, "sqlite_reopened": True}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, help="Use a packaged EXE for MCP stdio only")
    parser.add_argument("--expect", type=Path, help="Fail if the observed snapshot differs from this JSON file")
    parser.add_argument("--output", type=Path, required=True, help="Write the snapshot to a new JSON file")
    args = parser.parse_args(argv)
    try:
        exe = args.exe.resolve(strict=True) if args.exe else None
        if args.output.exists():
            raise FileExistsError("Snapshot output already exists")
        expected = json.loads(args.expect.read_text(encoding="utf-8")) if args.expect else None
        observed = asyncio.run(capture(exe))
        if args.expect is not None:
            compare_snapshots(expected, observed)
        with args.output.open("x", encoding="utf-8") as output:
            output.write(json.dumps(observed, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    except (OSError, ValueError) as exc:
        print(f"R01 contract failed: {exc}", file=sys.stderr)
        return 1
    print(f"R01 contract verified (HTTP: source; MCP stdio: {'executable' if exe else 'source'}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
