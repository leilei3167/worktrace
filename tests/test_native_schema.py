"""Keep the native initializer compatible with the legacy SQLite file format."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from worktrace.storage.db import WorkTraceDB


def _schema(connection: sqlite3.Connection) -> list[tuple]:
    return connection.execute(
        "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
    ).fetchall()


@pytest.mark.contract
def test_native_schema_matches_a_new_legacy_database(tmp_path: Path) -> None:
    schema = Path(__file__).resolve().parents[1] / "native" / "src" / "schema.sql"
    legacy_path = tmp_path / "legacy.db"
    with closing(WorkTraceDB(legacy_path)):
        pass
    with closing(sqlite3.connect(legacy_path)) as legacy, closing(sqlite3.connect(":memory:")) as native:
        native.executescript(schema.read_text(encoding="utf-8"))
        assert _schema(native) == _schema(legacy)
