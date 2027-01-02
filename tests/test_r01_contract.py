import asyncio
import sys
from pathlib import Path

import pytest

from scripts.r01_contract import compare_snapshots, probe_stdio
from worktrace.storage.db import WorkTraceDB


def test_snapshot_rejects_reordered_report_events():
    expected = {"report_stream": [{"type": "stage"}, {"type": "done"}]}
    observed = {"report_stream": list(reversed(expected["report_stream"]))}

    compare_snapshots(expected, expected)
    with pytest.raises(ValueError, match="report_stream"):
        compare_snapshots(expected, observed)


def test_snapshot_does_not_accept_a_boolean_instead_of_search_count():
    with pytest.raises(ValueError, match="search"):
        compare_snapshots({"search": {"count": 1}}, {"search": {"count": True}})


def test_mcp_stdio_reads_the_seeded_history(tmp_path: Path):
    day = "2025-03-05"
    db = WorkTraceDB(tmp_path / "worktrace.db")
    try:
        report_id = db.insert_saved_report(
            report_type="daily",
            report_date=day,
            start_date=day,
            end_date=day,
            markdown="# Synthetic history",
            source="manual",
        )
    finally:
        db.close()

    result = asyncio.run(probe_stdio([sys.executable, "-m", "worktrace.main"], tmp_path, day=day))

    assert "get_saved_reports" in result["tools"]
    assert result["reports"]["count"] == 1
    report, = result["reports"]["reports"]
    assert (report["id"], report["markdown"]) == (report_id, "# Synthetic history")


def test_mcp_stdio_rejects_unexpected_extra_content(tmp_path: Path):
    server = """
import json
import sys

results = {
    "initialize": {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}},
    "tools/list": {"tools": [{"name": "get_saved_reports"}]},
    "tools/call": {"content": [{"type": "text", "text": "{}"}] * 2},
}
for line in sys.stdin:
    message = json.loads(line)
    if "id" in message:
        print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": results[message["method"]]}), flush=True)
"""
    with pytest.raises(ValueError, match="single text result"):
        asyncio.run(probe_stdio([sys.executable, "-c", server], tmp_path, day="2025-03-05"))
