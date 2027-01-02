"""Compare the native timeline with the stable server on synthetic history."""

import argparse
import asyncio
import os
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, SEARCH_TERM, seed_fixture
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app

BROWSER = Path(__file__).resolve().parents[1] / "frontend" / "scripts" / "smoke_native_timeline.mjs"


async def verify_timeline(native: httpx.AsyncClient, legacy: httpx.AsyncClient) -> None:
    async def compare(**params):
        actual = (await native.get("/api/timeline", params=params)).raise_for_status().json()
        expected = (await legacy.get("/api/timeline", params=params)).raise_for_status().json()
        if actual != expected:
            raise RuntimeError(f"Native timeline differs from legacy for {params}")
        return actual

    expected = await compare(date=FIXTURE_DATE, granularity="raw", sources="window", limit=3)
    assert expected["count"] == 3
    windows = (await compare(date=FIXTURE_DATE, granularity="raw", sources="window"))["items"]
    by_title = {item["meta"]["window_title"]: item for item in windows}
    assert by_title["Short capture"]["duration_formatted"] == "4s"
    assert by_title["Recovered duration"]["duration_formatted"] == "6s"
    assert "Idle row" not in by_title
    session_windows = (await compare(date=FIXTURE_DATE, sources="window"))["items"]
    assert not any(item["meta"]["window_title"] == "Short capture" for item in session_windows)

    cards = (await compare(date=FIXTURE_DATE, sources=" Card "))["items"]
    assert any(item["timestamp"] == f"{FIXTURE_DATE}T00:07" and item["meta"]["is_cross_day"] for item in cards)
    im_git = (await compare(date=FIXTURE_DATE, sources="feishu,giT"))["items"]
    assert {"im_activity", "git_commit"}.issubset(item["source"] for item in im_git)
    text = (await compare(date=FIXTURE_DATE, sources="ocr,input"))["items"]
    assert {item["source"] for item in text} == {"screen_ocr", "input_buffer"}
    assert sum(SEARCH_TERM in item["full_detail"] for item in text) == 2

    session = await compare(date=f" {FIXTURE_DATE}T11:30:00 ")
    assert session["date"] == FIXTURE_DATE
    assert any(item["source"] == "ai_session" for item in session["items"])
    assert not any(item["source"] in {"screen_ocr", "input_buffer"} for item in session["items"])
    assert await compare(date=FIXTURE_DATE, sources=" , ") == session
    raw = await compare(date=FIXTURE_DATE, granularity="raw")
    assert any(item["source"] == "ai_turn" for item in raw["items"])
    assert (await compare(date=FIXTURE_DATE, granularity="raw", limit=[2, 1]))["items"] == raw["items"][:1]
    assert (await compare(date=FIXTURE_DATE, sources="unknown-source"))["items"] == []
    assert (await compare(date="2000-01-01"))["items"] == []

    for invalid_limit in (0, 1001, "invalid"):
        params = {"date": FIXTURE_DATE, "limit": invalid_limit}
        actual = await native.get("/api/timeline", params=params)
        expected = await legacy.get("/api/timeline", params=params)
        assert actual.status_code == expected.status_code == 422
        assert actual.json() == expected.json()


async def verify_browser(url: str) -> None:
    process = await asyncio.create_subprocess_exec("node", str(BROWSER), url, FIXTURE_DATE, SEARCH_TERM)
    try:
        if await asyncio.wait_for(process.wait(), timeout=45) != 0:
            raise RuntimeError("React did not render the Rust timeline")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def smoke(exe: Path, *, browser: bool = False) -> None:
    with TemporaryDirectory(prefix="worktrace_native_timeline_") as directory:
        native_dir, legacy_dir = (Path(directory) / name for name in ("native", "legacy"))
        seed_fixture(native_dir)
        db_file = native_dir / "worktrace.db"
        with closing(WorkTraceDB(db_file)) as db:
            db.insert_work_card(date=FIXTURE_DATE, start_time="23:55", end_time="00:07", title="Across midnight")
        with closing(sqlite3.connect(db_file)) as conn, conn:
            conn.executemany(
                """INSERT INTO window_events (started_at, ended_at, process_name, window_title, duration_sec, is_afk)
                   VALUES (?, ?, 'fixture.exe', ?, ?, ?)""",
                [
                    (f"{FIXTURE_DATE}T21:00:00", f"{FIXTURE_DATE}T21:00:04", "Short capture", 4, 0),
                    (f"{FIXTURE_DATE}T21:10:00", f"{FIXTURE_DATE}T21:10:06", "Recovered duration", 0, 0),
                    (f"{FIXTURE_DATE}T21:20:00", f"{FIXTURE_DATE}T21:25:00", "Idle row", 300, 1),
                ],
            )
        shutil.copytree(native_dir, legacy_dir)
        original = db_file.read_bytes()
        env = {"WORKTRACE_DATA_DIR": str(legacy_dir), "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1"}
        with patch.dict(os.environ, env):
            app = create_app(data_dir=legacy_dir, start_collectors=False)
        try:
            async with (
                native_client(exe, native_dir) as native,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", trust_env=False) as legacy,
            ):
                await verify_timeline(native, legacy)
                if browser:
                    await verify_browser(str(native.base_url))
        finally:
            app.state.db.close()
        if db_file.read_bytes() != original:
            raise RuntimeError("Native timeline modified the legacy database")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--browser", action="store_true", help="Also verify the rendered history in Chromium")
    args = parser.parse_args()
    asyncio.run(smoke(args.exe, browser=args.browser))
    print("Native timeline parity smoke passed.")


if __name__ == "__main__":
    main()
