"""Compare Work Cards in the native executable against isolated legacy copies."""

import argparse
import asyncio
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app

MANUAL = {
    "date": f" {FIXTURE_DATE}T12:30:00 ",
    "title": "  Native card workcardscontract password=synthetic  ",
    "time": "9:5:90",
    "summary": "secret=synthetic",
    "category": "  ",
    "project": " Demo project ",
    "key_outputs": [" First output ", "  ", "pwd=synthetic"],
}
BROWSER = Path(__file__).resolve().parents[1] / "frontend" / "scripts" / "smoke_native_work_cards.mjs"


async def read_compare(native: httpx.AsyncClient, legacy: httpx.AsyncClient) -> None:
    for params in (
        {"date": FIXTURE_DATE},
        {"date": f" {FIXTURE_DATE}T12:30:00 ", "project": " DEMO ", "category": " RESeArCH "},
        {"date": "bad-date"},
        {"date": "2000-01-01"},
    ):
        expected = (await legacy.get("/api/work-cards", params=params)).raise_for_status().json()
        actual = (await native.get("/api/work-cards", params=params)).raise_for_status().json()
        assert actual == expected, params


async def write_compare(native: httpx.AsyncClient, legacy: httpx.AsyncClient) -> int:
    for body in ({}, {"title": "  "}, {"title": "bad date", "date": "2025-02-29"},
                 {"title": "bad time", "time": "25:99"}, {"title": "bad format", "time": "001:00"},
                 {"date": 42, "title": None, "key_outputs": ["ok", 37]}):
        bad_native = await native.post("/api/work-cards", json=body)
        bad_legacy = await legacy.post("/api/work-cards", json=body)
        assert bad_native.status_code == bad_legacy.status_code >= 400
        assert bad_native.json() == bad_legacy.json()
    expected = (await legacy.post("/api/work-cards", json=MANUAL)).raise_for_status().json()
    actual = (await native.post("/api/work-cards", json=MANUAL)).raise_for_status().json()
    card_id = expected["id"]
    for created in (expected, actual):
        assert datetime.fromisoformat(created["card"].pop("created_at")).utcoffset() is not None
    assert actual == expected
    card = actual["card"]
    assert card["time_point"] == "09:05"
    assert card["summary"] == "secret=[REDACTED]"
    assert card["key_outputs"] == ["First output", "pwd=[REDACTED]"]
    params = {"source": "work_card", "id": card_id}
    native_detail = (await native.get("/api/item-detail", params=params)).raise_for_status().json()
    legacy_detail = (await legacy.get("/api/item-detail", params=params)).raise_for_status().json()
    for detail in (native_detail, legacy_detail):
        detail["item"].pop("created_at")
    assert native_detail == legacy_detail

    params = {"date": FIXTURE_DATE, "sources": "work_card", "granularity": "raw"}
    native_timeline = (await native.get("/api/timeline", params=params)).raise_for_status().json()
    legacy_timeline = (await legacy.get("/api/timeline", params=params)).raise_for_status().json()
    assert native_timeline == legacy_timeline
    assert any(item["id"] == card_id for item in native_timeline["items"])

    index_params = {"q": "workcardscontract", "sources": "work_card"}
    hits = (await native.get("/api/search", params=index_params)).raise_for_status().json()["results"]
    assert [hit["source_id"] for hit in hits] == [card_id]
    return card_id


async def remove_compare(native: httpx.AsyncClient, legacy: httpx.AsyncClient, card_id: int) -> None:
    for client in (legacy, native):
        assert (await client.delete("/api/work-cards/not-an-id")).status_code == 422
    for status in (200, 404):
        path = f"/api/work-cards/{card_id}"
        expected = await legacy.delete(path)
        actual = await native.delete(path)
        assert actual.status_code == expected.status_code == status
        assert actual.json() == expected.json()
    detail = await native.get("/api/item-detail", params={"source": "work_card", "id": card_id})
    assert detail.status_code == 404
    params = {"q": "workcardscontract", "sources": "work_card"}
    assert (await native.get("/api/search", params=params)).raise_for_status().json()["count"] == 0


async def verify_rollback(exe: Path, data_dir: Path, card_id: int) -> None:
    db_file = data_dir / "worktrace.db"
    with closing(sqlite3.connect(db_file)) as db, db:
        db.execute("""CREATE TRIGGER fixture_block_card_delete BEFORE DELETE ON work_cards
                      BEGIN SELECT RAISE(ABORT, 'Synthetic delete failure'); END""")
    async with native_client(exe, data_dir, "--write-copy") as native:
        assert (await native.delete(f"/api/work-cards/{card_id}")).status_code == 500
    with closing(sqlite3.connect(db_file)) as db, db:
        assert db.execute("SELECT id FROM work_cards WHERE id = ?", (card_id,)).fetchone() == (card_id,)
        assert db.execute("SELECT source_id FROM search_index WHERE source_type = 'work_card' AND source_id = ?",
                          (card_id,)).fetchone() == (card_id,)
        before = db.execute("SELECT COUNT(*) FROM work_cards").fetchone()
        db.execute("DROP TABLE search_index")
    async with native_client(exe, data_dir, "--write-copy") as native:
        assert (await native.post("/api/work-cards", json=MANUAL)).status_code == 500
    with closing(sqlite3.connect(db_file)) as db:
        assert db.execute("SELECT COUNT(*) FROM work_cards").fetchone() == before


async def exercise_browser(url: str) -> None:
    process = await asyncio.create_subprocess_exec(
        "node", str(BROWSER), url, FIXTURE_DATE, "Native browser card proof",
    )
    try:
        assert await asyncio.wait_for(process.wait(), timeout=45) == 0
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def smoke(exe: Path, *, browser: bool = False) -> None:
    with TemporaryDirectory(prefix="worktrace_native_work_cards_") as directory:
        native_dir, legacy_dir = (Path(directory) / name for name in ("native", "legacy"))
        seed_fixture(native_dir)
        db_file = native_dir / "worktrace.db"
        with closing(WorkTraceDB(db_file)) as legacy:
            legacy.set_state("onboarding_completed", "1")
            legacy.set_state("onboarding_dismissed_banner", "1")
            fixture = {
                "date": FIXTURE_DATE, "start_time": "23:50", "end_time": "00:37", "title": "Over midnight",
                "project": "Demo Archive", "category": "Research", "key_outputs": ["Synthetic decision"],
            }
            legacy.insert_work_card(**fixture, generated_by="llm:old")
            legacy.insert_work_card(**fixture, generated_by="llm:new")
            legacy.insert_work_card(**fixture, generated_by="manual")
            legacy.insert_work_card(**fixture, generated_by="manual")
            legacy.insert_work_card(date=FIXTURE_DATE, title="Fallback time", created_at=f"{FIXTURE_DATE}T03:10:30Z")
        shutil.copytree(native_dir, legacy_dir)
        baseline = db_file.read_bytes()
        env = {"WORKTRACE_DATA_DIR": str(legacy_dir), "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1"}
        with patch.dict(os.environ, env):
            app = create_app(data_dir=legacy_dir, start_collectors=False)
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", trust_env=False,
            ) as legacy:
                async with native_client(exe, native_dir) as native:
                    await read_compare(native, legacy)
                assert db_file.read_bytes() == baseline
                (native_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
                async with native_client(exe, native_dir, "--write-copy") as native:
                    card_id = await write_compare(native, legacy)
                memory = native_dir / "memories" / f"{FIXTURE_DATE}.md"
                assert memory.is_file(), "Saving a manual card must refresh daily memory"
                markdown = memory.read_text(encoding="utf-8")
                assert "workcardscontract" in markdown and "password=synthetic" not in markdown
                broken_dir = Path(directory) / "fault-fixture"
                shutil.copytree(native_dir, broken_dir)
                await verify_rollback(exe, broken_dir, card_id)
                async with native_client(exe, native_dir) as native:
                    refused_create = await native.post("/api/work-cards", json=MANUAL)
                    refused_delete = await native.delete(f"/api/work-cards/{card_id}")
                    assert refused_create.status_code == refused_delete.status_code == 409
                async with native_client(exe, native_dir, "--write-copy") as native:
                    await remove_compare(native, legacy, card_id)
                    await read_compare(native, legacy)
                    if browser:
                        await exercise_browser(str(native.base_url))
        finally:
            app.state.db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--browser", action="store_true", help="Also exercise React create, detail and delete in Chromium")
    args = parser.parse_args()
    asyncio.run(smoke(args.exe, browser=args.browser))
    print("Native work card parity smoke passed.")


if __name__ == "__main__":
    main()
