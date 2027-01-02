"""Verify isolated date deletion and retention cleanup with the legacy database API."""

import argparse
import asyncio
import json
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.storage.db import WorkTraceDB


def indexed_rows(path: Path) -> list[tuple]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute("SELECT * FROM search_index ORDER BY source_type, source_id").fetchall()


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_data_maintenance_") as temporary:
        root = Path(temporary)
        legacy, native, broken = (root / name for name in ("legacy", "native", "broken"))
        seed_fixture(legacy)
        snapshot = legacy / "worktrace.db"
        with closing(WorkTraceDB(snapshot)) as db:
            manual_id = db.insert_work_card(FIXTURE_DATE, title="Preserved manual card", generated_by="manual")
        shutil.copytree(legacy, native)
        shutil.copytree(legacy, broken)
        file = native / "worktrace.db"
        original = file.read_bytes()
        interval = {
            "start_iso": f"{FIXTURE_DATE}T00:00:00", "end_iso": f"{FIXTURE_DATE}T23:59:59.999999",
            "tables": ["ai_sessions", "screen_ocr_records", "work_cards", "ignored_table"],
        }
        async with native_client(exe, native) as client:
            refused = await client.post("/api/data/delete-range", json=interval)
            assert refused.status_code == 409, f"Expected isolated write guard, received {refused.status_code}"
            assert (await client.post("/api/data/cleanup")).status_code == 409
        assert file.read_bytes() == original

        with closing(WorkTraceDB(snapshot)) as db:
            deleted = db.delete_range(**interval)
            cleaned = db.cleanup_old_raw_data(1)
            counts = db.get_stats()["tables"]
        assert deleted["ai_sessions"] > 0 and deleted["screen_ocr_records"] > 0 and counts["ai_turns"] == 0
        (native / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        config = native / "config.json"
        data = json.loads(config.read_text(encoding="utf-8"))
        async with native_client(exe, native, "--write-copy") as client:
            bad = await client.post("/api/data/delete-range", json={**interval, "start_iso": "invalid"})
            assert bad.status_code == 422 and file.read_bytes() == original
            result = (await client.post("/api/data/delete-range", json=interval)).raise_for_status().json()
            assert result == {"ok": True, "deleted": deleted}
            assert (await client.post("/api/data/cleanup")).raise_for_status().json() == {"ok": True, "retention_days": 0, "deleted": {}}
            data["privacy"]["raw_retention_days"] = 1
            (await client.put("/api/config", json=data)).raise_for_status()
            assert (await client.post("/api/data/cleanup")).raise_for_status().json() == {"ok": True, "retention_days": 1, "deleted": cleaned}
        with closing(sqlite3.connect(file)) as db:
            for table, count in counts.items():
                assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (count,)
            assert db.execute("SELECT title FROM work_cards WHERE id = ?", (manual_id,)).fetchone() == ("Preserved manual card",)
        assert indexed_rows(file) == indexed_rows(snapshot)

        (broken / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        broken_file = broken / "worktrace.db"
        with closing(sqlite3.connect(broken_file)) as db, db:
            db.execute("CREATE TRIGGER fixture_failure BEFORE DELETE ON screen_ocr_records BEGIN SELECT RAISE(ABORT, 'fixture rollback'); END")
        saved = broken_file.read_bytes()
        async with native_client(exe, broken, "--write-copy") as client:
            assert (await client.post("/api/data/delete-range", json=interval)).status_code == 500
        assert broken_file.read_bytes() == saved
    print("Native data maintenance matches legacy deletion counts and indexes, and rolls back failures.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    arguments = parser.parse_args()
    asyncio.run(smoke(arguments.exe))
