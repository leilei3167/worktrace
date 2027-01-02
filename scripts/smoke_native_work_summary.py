"""Compare native MCP work summaries with legacy summaries on a disposable fixture."""

import argparse
import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from scripts.r01_contract import probe_stdio_tool
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from scripts.r01_http import probe_mcp_http_tool
from worktrace.services.aggregator import WorkAggregator
from worktrace.storage.db import WorkTraceDB


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_summary_") as directory:
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        db_path = data_dir / "worktrace.db"
        with closing(sqlite3.connect(db_path)) as db, db:
            db.executemany(
                "INSERT INTO window_events (started_at, ended_at, duration_sec, process_name, url, "
                "window_title, is_afk, project_hint) VALUES (?, ?, ?, 'synthetic.exe', 'EXAMPLE.test/path', "
                "' Synthetic   page ', ?, 'summary-fixture')",
                [
                    ("2025-03-04T23:59:50", "2025-03-05T00:00:10", 9000, 0),
                    ("2025-03-06T23:59:50", "2025-03-07T00:00:10", 9000, 0),
                    ("2025-03-06T23:59:55", "2025-03-07T00:00:15", 9000, 1),
                ],
            )
        with closing(WorkTraceDB(db_path)) as legacy:
            legacy.insert_input_buffer("2025-03-06T12:00:00", "2025-03-06T12:00:01", "synthetic.exe", "", "test input")
            legacy.insert_clipboard_event("2025-03-06T12:00:00", "synthetic.exe", "", "test clipboard")
            aggregator = WorkAggregator(legacy, data_dir=data_dir)
            expected = {
                raw: aggregator.get_work_summary(FIXTURE_DATE, "2025-03-06", include_raw_details=raw)
                for raw in (False, True)
            }
        before = db_path.read_bytes()
        async with native_client(exe, data_dir) as client:
            for raw, legacy in expected.items():
                tool = "get_work_summary"
                args = {"start_date": FIXTURE_DATE, "end_date": "2025-03-06"}
                if raw:
                    args["include_raw_details"] = True
                tools, actual = await probe_stdio_tool([str(exe), "--data-dir", str(data_dir)], data_dir, tool, args)
                http_tools, over_http = await probe_mcp_http_tool(client, tool, args)
                assert tool in tools and tools == http_tools
                active = next(item for item in actual["top_apps"] if item["process_name"] == "synthetic.exe")
                assert active["duration_sec"] == 20.0
                assert ("raw_details" in actual) is raw
                for payload in (actual, legacy, over_http):
                    assert payload["live_duration"].pop("server_ts") > 0
                if actual != over_http:
                    raise RuntimeError("Native work summary differs between MCP transports")
                mismatch = sorted(key for key in actual.keys() | legacy.keys() if actual.get(key) != legacy.get(key))
                if mismatch:
                    raise RuntimeError(f"Native summary differs from the legacy summary in fields {mismatch}")
        assert db_path.read_bytes() == before


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    asyncio.run(smoke(parser.parse_args().exe.resolve(strict=True)))
    print("Native work summary matches the legacy multi-day summary with and without raw details.")


if __name__ == "__main__":
    main()
