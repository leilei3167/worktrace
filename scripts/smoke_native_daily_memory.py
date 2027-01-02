"""Compare the native daily-memory export with legacy Markdown on an isolated copy."""

import argparse
import asyncio
import re
import shutil
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.services.aggregator import WorkAggregator
from worktrace.storage.db import WorkTraceDB


def markdown(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    return re.sub(r"(?m)^- Generated: `[^`]+`$", "- Generated: `<clock>`", text)


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_daily_memory_") as temporary:
        root = Path(temporary)
        legacy, native = root / "legacy", root / "native"
        seed_fixture(legacy)
        shutil.copytree(legacy, native)
        path = native / "memories" / f"{FIXTURE_DATE}.md"
        before = (native / "worktrace.db").read_bytes()
        with closing(WorkTraceDB(legacy / "worktrace.db")) as db:
            expected = markdown(WorkAggregator(db, legacy).write_daily_memory(FIXTURE_DATE))
        async with native_client(exe, native) as client:
            response = await client.post("/api/memory/write", json={"date": FIXTURE_DATE})
            if response.status_code != 409 or path.exists():
                raise RuntimeError("Daily memory is missing or did not require isolated write permission")
        (native / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        async with native_client(exe, native, "--write-copy") as client:
            response = (await client.post("/api/memory/write", json={"date": FIXTURE_DATE})).raise_for_status().json()
            if not response["ok"] or not path.samefile(response["memory_path"]) or markdown(path) != expected:
                raise RuntimeError("Daily memory Markdown differs from the legacy export")
            denied = await client.post("/api/memory/write", json={"date": "../outside"})
            if denied.status_code != 422:
                raise RuntimeError("Daily memory accepted a path in place of a calendar date")
            sentinel = root / "external.md"
            sentinel.write_text("unchanged", encoding="utf-8")
            path.unlink()
            path.hardlink_to(sentinel)
            denied = await client.post("/api/memory/write", json={"date": FIXTURE_DATE})
            if denied.status_code != 409 or sentinel.read_text(encoding="utf-8") != "unchanged":
                raise RuntimeError("Daily memory allowed a linked file to be replaced")
            path.unlink()
            path.write_text("previous draft", encoding="utf-8")
            (await client.post("/api/memory/write", json={"date": FIXTURE_DATE})).raise_for_status()
            if markdown(path) != expected:
                raise RuntimeError("Daily memory did not refresh the existing safe copy")
        if (native / "worktrace.db").read_bytes() != before:
            raise RuntimeError("Daily memory changed the read-only history")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    arguments = parser.parse_args()
    asyncio.run(smoke(arguments.exe))
    print("Native daily-memory export matches legacy Markdown and respects the isolated write gate.")
