"""Exercise the native candidate against a disposable legacy history."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from scripts.r01_contract import probe_stdio
from scripts.r01_fixture import seed_fixture
from scripts.r01_http import probe_mcp_http

GOLDEN = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "r01-v0.3.1.json"
BROWSER = Path(__file__).resolve().parents[1] / "frontend" / "scripts" / "smoke_native_console.mjs"


async def smoke(exe: Path, *, browser: bool = False) -> None:
    reference = json.loads(GOLDEN.read_text(encoding="utf-8"))
    baseline = reference["rest"]
    expected = baseline["reports"]
    with TemporaryDirectory(prefix="worktrace_native_smoke_") as directory:
        data_dir = Path(directory) / "history"
        stdio_dir = Path(directory) / "stdio"
        seed_fixture(data_dir)
        shutil.copytree(data_dir, stdio_dir)
        db = data_dir / "worktrace.db"
        before = db.read_bytes()
        proc = await asyncio.create_subprocess_exec(
            str(exe.resolve(strict=True)), "--headless", "--data-dir", str(data_dir), "--port", "0",
            cwd=directory,
            stdout=asyncio.subprocess.PIPE,
        )
        assert proc.stdout is not None
        try:
            async with asyncio.timeout(45 if browser else 20):
                ready = await proc.stdout.readline()
                if not ready:
                    raise RuntimeError("Native candidate exited without a readiness message")
                addr = json.loads(ready)["listening"]
                url = urlsplit(f"http://{addr}")
                if url.hostname != "127.0.0.1" or not url.port:
                    raise RuntimeError("Native candidate did not bind an isolated loopback port")
                async with httpx.AsyncClient(base_url=url.geturl(), trust_env=False) as client:
                    result = (await client.get("/api/status")).raise_for_status().json()
                    if result.get("runtime") != "rust" or not result.get("version"):
                        raise RuntimeError("Native status did not identify the Rust runtime")
                    if (await client.get("/api/status", headers={"Host": "example.com"})).status_code != 403:
                        raise RuntimeError("Native server accepted an external Host")
                    if (await client.get("/api/status", headers={"Origin": "https://example.com"})).status_code != 403:
                        raise RuntimeError("Native server accepted an external Origin")
                    page = (await client.get("/")).raise_for_status()
                    assets = re.findall(r'(?:src|href)="(/static/ui/assets/[\w.-]+)"', page.text)
                    if not {".js", ".css"}.issubset({Path(asset).suffix for asset in assets}):
                        raise RuntimeError("Native console is missing its JavaScript or stylesheet")
                    for asset in assets:
                        response = (await client.get(asset)).raise_for_status()
                        if not response.content or response.text.lstrip().startswith("<"):
                            raise RuntimeError("Native console returned an invalid asset")
                    day = expected["reports"][0]["report_date"]
                    reports = (await client.get("/api/reports", params={
                        "start_date": day, "end_date": day,
                    })).raise_for_status().json()
                    fields = expected["reports"][0].keys()
                    observed = {"count": reports["count"], "reports": [
                        {field: report[field] for field in fields} for report in reports["reports"]
                    ]}
                    if observed != expected:
                        raise RuntimeError("Native report list does not match the stable reference")
                    report, = reports["reports"]
                    detail = (await client.get(f"/api/reports/{report['id']}")).raise_for_status().json()
                    if detail != {"ok": True, "report": report}:
                        raise RuntimeError("Native report detail does not match the legacy record")
                    if (await client.get("/api/reports/0")).status_code != 404:
                        raise RuntimeError("Native report detail accepted a missing ID")
                    search = (await client.get("/api/search", params={
                        "q": baseline["search"]["query"], "start_date": day, "end_date": day,
                        "sources": "screen_ocr",
                    })).raise_for_status().json()
                    if search != baseline["search"]:
                        raise RuntimeError("Native search does not match the stable reference")
                    dashboard = (await client.get("/api/dashboard", params={"date": day})).raise_for_status().json()
                    expected_dashboard = baseline["dashboard"]
                    summary_fields = expected_dashboard["summary"].keys()
                    projection = {
                        "date": dashboard["date"],
                        "summary": {field: dashboard["summary"][field] for field in summary_fields},
                        "work_cards": [
                            {field: card[field] for field in ("id", "title", "generated_by")}
                            for card in dashboard["work_cards"]
                        ],
                    }
                    if projection != expected_dashboard:
                        raise RuntimeError("Native dashboard does not match the stable reference")
                    mcp_http = await probe_mcp_http(client, day)
                    mcp_stdio = await probe_stdio([str(exe.resolve()), "--data-dir", str(stdio_dir)], stdio_dir, day=day)
                    if mcp_http != mcp_stdio:
                        raise RuntimeError("Native MCP transports returned different results")
                    if "get_saved_reports" not in mcp_http["tools"]:
                        raise RuntimeError("Native MCP tool list is missing get_saved_reports")
                    reports = mcp_http["reports"]
                    for report in reports["reports"]:
                        report.pop("created_at")
                        report.pop("updated_at")
                    if reports != reference["mcp_http"]["reports"]:
                        raise RuntimeError("Native MCP history does not match the stable reference")
                    if browser:
                        manual, = (card for card in dashboard["work_cards"] if card["generated_by"] == "manual")
                        chromium = await asyncio.create_subprocess_exec(
                            "node", str(BROWSER), url.geturl(), day, manual["title"], manual["summary"],
                        )
                        try:
                            if await chromium.wait() != 0:
                                raise RuntimeError("React console did not render the legacy work card")
                        finally:
                            if chromium.returncode is None:
                                chromium.kill()
                                await chromium.wait()
        finally:
            if proc.returncode is None:
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
            await proc.wait()
        if db.read_bytes() != before or (stdio_dir / "worktrace.db").read_bytes() != before:
            raise RuntimeError("Read-only native smoke modified the legacy database")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--browser", action="store_true", help="Also verify the rendered overview in Chromium")
    args = parser.parse_args()
    asyncio.run(smoke(args.exe, browser=args.browser))
    print("Native candidate smoke passed.")


if __name__ == "__main__":
    main()
