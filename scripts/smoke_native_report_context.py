"""Use the MCP SDK to compare native report context and prompts with the legacy server."""

import argparse
import asyncio
import json
import os
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx2
from mcp import Client, MCPError, StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.config import load_config, save_config
from worktrace.storage.db import WorkTraceDB

ROOT = Path(__file__).resolve().parents[1]
TOOL = "generate_report_context"


async def contexts(legacy: Client, stdio: Client, http: Client, args: dict) -> dict:
    all_payloads = []
    for client in (legacy, stdio, http):
        result = await client.call_tool(TOOL, args)
        if result.is_error or len(result.content) != 1 or result.content[0].type != "text":
            raise RuntimeError("Report context tool did not return a single JSON text result")
        payload = json.loads(result.content[0].text)
        assert payload["summary"]["live_duration"].pop("server_ts") > 0
        all_payloads.append(payload)
    expected, *native = all_payloads
    for result in native:
        if result != expected:
            keys = sorted(key for key in result.keys() | expected.keys() if result.get(key) != expected.get(key))
            raise RuntimeError(f"Report context differs from the legacy server in fields {keys}")
    return expected


async def prompts(legacy: Client, stdio: Client, http: Client, name: str, args: dict | None = None) -> None:
    results = [await client.get_prompt(name, args) for client in (legacy, stdio, http)]
    expected, *native = [[m.model_dump(exclude_none=True) for m in result.messages] for result in results]
    if any(result != expected for result in native):
        raise RuntimeError(f"Dynamic {name} prompt differs from the legacy server")


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_report_context_") as directory:
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        db_path = data_dir / "worktrace.db"
        manual_date = "2025-03-08"
        with closing(WorkTraceDB(db_path)) as db:
            manual = db.insert_saved_report(
                report_type="daily", report_date=manual_date, start_date=manual_date, end_date=manual_date,
                markdown="manual " + "\u6d4b" * 2100, source="manual", created_at=f"{manual_date}T12:00:00",
            )
            db.insert_saved_report(
                report_type="daily", report_date=manual_date, start_date=manual_date, end_date=manual_date,
                markdown="later automatic report", source="ai", created_at=f"{manual_date}T18:00:00",
            )
        before = db_path.read_bytes()
        legacy_args = StdioServerParameters(command=sys.executable, args=["-m", "worktrace.mcp_server"], cwd=directory,
            env={"PYTHONPATH": str(ROOT), "WORKTRACE_DATA_DIR": str(data_dir), "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1"})
        native_args = StdioServerParameters(command=str(exe), cwd=directory,
            args=["--mcp-stdio", "--data-dir", str(data_dir)])
        async with native_client(exe, data_dir) as listener, httpx2.AsyncClient(trust_env=False) as transport:
            http_transport = streamable_http_client(f"{str(listener.base_url).rstrip('/')}/mcp/", http_client=transport)
            async with (
                Client(legacy_args, mode="legacy", read_timeout_seconds=10) as legacy,
                Client(native_args, mode="legacy", read_timeout_seconds=10) as stdio,
                Client(http_transport, mode="legacy", read_timeout_seconds=10) as http,
            ):
                for client in (stdio, http):
                    if TOOL not in {item.name for item in (await client.list_tools()).tools}:
                        raise RuntimeError("Native MCP does not advertise generate_report_context")
                    assert {"daily_report", "weekly_report"} <= {item.name for item in (await client.list_prompts()).prompts}

                day = {"report_type": "daily", "date": FIXTURE_DATE}
                week = {"report_type": " WEEKLY ", "date": FIXTURE_DATE, "style": "detailed"}
                daily = await contexts(legacy, stdio, http, day)
                assert daily["markdown_draft"] and daily["template_source"] == "none"
                weekly = await contexts(legacy, stdio, http, week)
                assert (weekly["start_date"], weekly["end_date"]) == ("2025-03-03", "2025-03-09")
                reference, = (row for row in weekly["saved_daily_reports"] if row["date"] == manual_date)
                assert reference["id"] == manual
                assert len(reference["markdown"]) == 2000
                assert "raw_details" in weekly["summary"] and "raw_details" not in daily["summary"]
                assert not (await contexts(legacy, stdio, http, week | {"date": "2024-01-02"}))["saved_daily_reports"]
                await prompts(legacy, stdio, http, "daily_report", {"date": "yesterday"})
                await prompts(legacy, stdio, http, "weekly_report", {"end_date": "last_week"})
                await prompts(legacy, stdio, http, "daily_report")
                await prompts(legacy, stdio, http, "weekly_report")
                cfg = load_config(data_dir)
                cfg.llm.report_prompt = "  synthetic daily template  "
                cfg.llm.weekly_report_prompt = "  synthetic weekly template  "
                save_config(cfg, data_dir)
                daily = await contexts(legacy, stdio, http, day)
                weekly = await contexts(legacy, stdio, http, week | {"start_date": "2025-03-04"})
                assert daily["user_report_prompt"] == "synthetic daily template" and not daily["markdown_draft"]
                assert weekly["user_report_prompt"] == "synthetic weekly template" and not weekly["markdown_draft"]
                assert weekly["start_date"] == weekly["end_date"] == "2025-03-04"
                await prompts(legacy, stdio, http, "daily_report", {"date": FIXTURE_DATE})
                await prompts(legacy, stdio, http, "weekly_report", {"end_date": FIXTURE_DATE})
                cfg.llm.weekly_report_prompt = "  "
                save_config(cfg, data_dir)
                assert (await contexts(legacy, stdio, http, week))["user_report_prompt"] == "synthetic daily template"

                config_path = data_dir / "config.json"
                outside = Path(directory) / "linked.json"
                config_path.replace(outside)
                assert (await contexts(legacy, stdio, http, day))["template_source"] == "none"
                assert not config_path.exists()
                original = outside.read_bytes()
                os.link(outside, config_path)
                for client in (stdio, http):
                    try:
                        result = await client.call_tool(TOOL, day)
                    except MCPError as error:
                        assert "Could not read report templates" in str(error)
                    else:
                        assert result.is_error and "Could not read report templates" in result.content[0].text
                assert outside.read_bytes() == original
        assert db_path.read_bytes() == before


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    asyncio.run(smoke(parser.parse_args().exe.resolve(strict=True)))
    print("Native report context and dynamic prompts match the legacy server over both MCP transports.")


if __name__ == "__main__":
    main()
