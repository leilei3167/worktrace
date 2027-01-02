"""Verify native SQLite cloning on a synthetic stopped legacy copy."""

import argparse
import asyncio
import os
import shutil
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, SEARCH_TERM, seed_fixture


def snapshot(path: Path) -> tuple:
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as db:
        tables = ("work_cards", "saved_reports", "window_events", "app_state", "search_index")
        return tuple(db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables)


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_clone_") as directory:
        root = Path(directory)
        source, target = root / "legacy", root / "clone"
        seed_fixture(source)
        target.mkdir()
        database = source / "worktrace.db"
        before, settings = database.read_bytes(), (source / "config.json").read_bytes()
        expected = snapshot(database)

        def clone(src: Path, dst: Path, **env: str) -> subprocess.CompletedProcess:
            return subprocess.run(
                [str(exe.resolve(strict=True)), "--clone-copy", str(src), "--data-dir", str(dst)],
                cwd=root, env={**os.environ, **env}, capture_output=True, timeout=20,
            )

        created = clone(source, target)
        assert created.returncode == 0, created.stderr.decode(errors="replace")
        assert {item.name for item in target.iterdir()} == {"worktrace.db", ".worktrace-native-copy"}
        assert snapshot(target / "worktrace.db") == expected
        original_target = (target / "worktrace.db").read_bytes()
        assert clone(source, target).returncode != 0
        assert (target / "worktrace.db").read_bytes() == original_target

        async with native_client(exe, target, "--write-copy") as client:
            hits = (await client.get("/api/search", params={"q": SEARCH_TERM})).raise_for_status().json()
            assert hits["count"] > 0
            card = (await client.post("/api/work-cards", json={"date": FIXTURE_DATE, "title": "Clone-only fixture"})).raise_for_status().json()
            assert card["ok"]
        assert snapshot(target / "worktrace.db") != expected
        assert database.read_bytes() == before and (source / "config.json").read_bytes() == settings

        unusable, empty = root / "invalid", root / "empty"
        unusable.mkdir()
        empty.mkdir()
        (unusable / "worktrace.db").write_bytes(b"invalid database")
        assert clone(unusable, empty).returncode != 0 and not list(empty.iterdir())
        alias = root / "linked"
        alias.mkdir()
        (alias / "worktrace.db").hardlink_to(database)
        assert clone(alias, empty).returncode != 0 and not list(empty.iterdir())
        fake_local = root / "profile"
        pretend_installed = fake_local / "WorkTrace"
        fake_local.mkdir()
        shutil.copytree(source, pretend_installed)
        assert clone(pretend_installed, empty, LOCALAPPDATA=str(fake_local)).returncode != 0 and not list(empty.iterdir())
    print("Native clone preserved legacy history and FTS, while keeping source and configuration unchanged.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    arguments = parser.parse_args()
    asyncio.run(smoke(arguments.exe))
