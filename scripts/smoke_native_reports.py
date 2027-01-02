"""Exercise manual report edits and read them back with the legacy Python store."""

import argparse
import asyncio
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.storage.db import WorkTraceDB

BROWSER = Path(__file__).resolve().parents[1] / "frontend" / "scripts" / "smoke_native_reports.mjs"


async def smoke(exe: Path, *, browser: bool = False) -> None:
    create = {"report_type": "daily", "date": FIXTURE_DATE, "markdown": "# Synthetic draft"}
    updated_text = "# Synthetic edit\n\nworktracenativeedited"
    with TemporaryDirectory(prefix="worktrace_native_reports_") as directory:
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        if browser:
            with closing(WorkTraceDB(data_dir / "worktrace.db")) as legacy:
                legacy.set_state("onboarding_completed", "1")
                legacy.set_state("onboarding_dismissed_banner", "1")
        (data_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        async with native_client(exe, data_dir) as client:
            response = await client.post("/api/reports", json=create)
            if response.status_code != 409:
                raise RuntimeError("The report write route did not require explicit write access")
        async with native_client(exe, data_dir, "--write-copy") as client:
            created = (await client.post("/api/reports", json=create)).raise_for_status().json()
            report_id = created["id"]
            if created["report"]["markdown"] != create["markdown"]:
                raise RuntimeError("Native report create did not return the saved draft")
            edited = (await client.put(f"/api/reports/{report_id}", json={
                "markdown": updated_text,
            })).raise_for_status().json()
            if (edited["report"]["id"], edited["report"]["report_date"]) != (report_id, FIXTURE_DATE):
                raise RuntimeError("Native report editing changed the record ID or date")
            calendar = (await client.get("/api/reports/calendar", params={
                "month": FIXTURE_DATE[:7],
            })).raise_for_status().json()
            if not any(row["id"] == report_id for row in calendar["days"][FIXTURE_DATE]):
                raise RuntimeError("Native report calendar did not contain the edited report")
            if browser:
                process = await asyncio.create_subprocess_exec(
                    "node", str(BROWSER), str(client.base_url), FIXTURE_DATE, "# Synthetic browser report",
                )
                try:
                    if await asyncio.wait_for(process.wait(), 40) != 0:
                        raise RuntimeError("React failed to save a report through the native server")
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()

        with closing(WorkTraceDB(data_dir / "worktrace.db")) as legacy:
            report = legacy.get_saved_report(report_id)
            if report is None or report["markdown"] != updated_text:
                raise RuntimeError("The legacy reader did not see the native report edit")
            matches = legacy.search("worktracenativeedited", sources=["saved_report"])
            if [row["source_id"] for row in matches] != [report_id]:
                raise RuntimeError("The legacy reader did not see the native report index update")

        async with native_client(exe, data_dir, "--write-copy") as client:
            response = (await client.delete(f"/api/reports/{report_id}")).raise_for_status().json()
            if response != {"ok": True, "deleted_id": report_id}:
                raise RuntimeError("Native report deletion returned the wrong result")
        with closing(WorkTraceDB(data_dir / "worktrace.db")) as legacy:
            if legacy.get_saved_report(report_id) is not None or legacy.search("worktracenativeedited"):
                raise RuntimeError("The legacy reader still sees the deleted native report")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--browser", action="store_true", help="Also save a report from the Chromium console")
    args = parser.parse_args()
    asyncio.run(smoke(args.exe, browser=args.browser))
    print("Native manual report smoke passed.")


if __name__ == "__main__":
    main()
