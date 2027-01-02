"""Compare the native offline Git importer with Python using only temporary data."""

import argparse
import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from worktrace.collectors.git_file_collector import GitCommitsCollector
from worktrace.config import AppConfig
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB


def fixture_git_environment() -> dict[str, str]:
    return {
        **{key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")},
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_DATE": "2025-02-03T08:15:00+00:00",
        "GIT_COMMITTER_DATE": "2025-02-03T08:15:00+00:00",
    }


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "commit.gpgSign=false", *args],
        capture_output=True,
        check=True,
        env=fixture_git_environment(),
        timeout=10,
    )


def create_repo(repo: Path, subject: str) -> None:
    repo.mkdir()
    git(repo, "init", "-b", "main", "--template=")
    git(repo, "config", "user.name", "Synthetic Author")
    git(repo, "config", "user.email", "fixture@example.test")
    git(repo, "commit", "--allow-empty", "-m", subject)


def contents(data_dir: Path) -> tuple[list[tuple], list[tuple]]:
    with closing(sqlite3.connect(data_dir / "worktrace.db")) as db:
        rows = db.execute("SELECT * FROM git_and_file_events ORDER BY id").fetchall()
        index = [
            (*row, json.loads(metadata))
            for *row, metadata in db.execute(
                "SELECT source_type, source_id, timestamp, title, body, metadata_json "
                "FROM search_index ORDER BY source_id"
            )
        ]
    return rows, index


def native_run(
    exe: Path, repo: Path, data: Path, *, writes: bool = True, git_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    args = [str(exe), "--import-git", str(repo), "--data-dir", str(data)]
    if writes:
        args.append("--write-copy")
    return subprocess.run(
        args, cwd=data.parent, capture_output=True, timeout=35,
        env={**fixture_git_environment(), **(git_env or {})},
    )


def assert_inserted(result: subprocess.CompletedProcess, count: int) -> None:
    assert result.returncode == 0, result.stderr.decode(errors="replace")
    assert json.loads(result.stdout) == {"commits_inserted": count}


def assert_refused(result: subprocess.CompletedProcess, message: bytes) -> None:
    assert result.returncode != 0
    assert message in result.stderr, result.stderr.decode(errors="replace")
    assert not result.stdout


def smoke(exe: Path) -> None:
    exe = exe.resolve(strict=True)
    with TemporaryDirectory(prefix="worktrace_native_git_") as directory:
        root = Path(directory)
        repo = root / "fixture repo"
        create_repo(repo, "Synthetic delivery ref-42 password=synthetic")
        git(repo, "commit", "--allow-empty", "--author=Other Author <other@example.test>", "-m", "Excluded author")
        other_repo = root / "unselected repo"
        create_repo(other_repo, "Must not import this repository")

        settings = {
            "watched_dirs": [str(repo)],
            "collectors": {"git_commits": {"author_filter": "Synthetic Author"}},
            "privacy": {"redaction_rules": [{"name": "demo-ref", "pattern": "ref-[0-9]+"}]},
        }
        legacy = root / "legacy"
        native = root / "native"
        native.mkdir()
        config = AppConfig.model_validate(settings)
        db = WorkTraceDB(legacy / "worktrace.db")
        try:
            collector = GitCommitsCollector(config, db, PrivacyGuard(config))
            with patch.dict(os.environ, fixture_git_environment(), clear=True):
                assert collector.sync_now()["commits_inserted"] == 1
        finally:
            db.close()
        expected = contents(legacy)
        assert "[REDACTED] password=[REDACTED]" in expected[0][0][-2]

        db = WorkTraceDB(native / "worktrace.db")
        db.close()
        native_config = native / "config.json"
        native_config.write_text(json.dumps(settings), encoding="utf-8")
        assert_refused(native_run(exe, repo, native, writes=False), b"--write-copy")
        assert_refused(native_run(exe, repo, native), b"isolated write marker")
        marker = native / ".worktrace-native-copy"
        marker.write_bytes(b"worktrace-native-isolated-copy-v1\n")
        assert_refused(native_run(exe, root, native), b"local Git working tree")
        assert contents(native) == ([], [])

        assert_inserted(native_run(exe, repo, native, git_env={
            "GIT_DIR": str(other_repo / ".git"),
            "GIT_WORK_TREE": str(other_repo),
            "GIT_OBJECT_DIRECTORY": str(other_repo / ".git" / "objects"),
        }), 1)
        assert contents(native) == expected
        assert_inserted(native_run(exe, repo, native), 0)
        assert contents(native) == expected

        native_config.write_text("{}", encoding="utf-8")
        assert_refused(native_run(exe, repo, native), b"author_filter explicitly")
        assert contents(native) == expected

        settings["collectors"]["git_commits"]["author_filter"] = "*"
        native_config.write_text(json.dumps(settings), encoding="utf-8")
        git(repo, "config", "include.path", str(other_repo / ".git" / "config"))
        assert_refused(native_run(exe, repo, native), b"included configuration")
        assert contents(native) == expected
        git(repo, "config", "--unset", "include.path")

        marker = repo / ".git" / "objects" / "pack" / "fixture.promisor"
        marker.touch()
        assert_refused(native_run(exe, repo, native), b"partial history")
        assert contents(native) == expected
        marker.unlink()

        # Missing FTS rejects the entire import even after the event insert has succeeded.
        with closing(sqlite3.connect(native / "worktrace.db")) as conn:
            conn.execute("DROP TABLE search_index")
        assert_refused(native_run(exe, repo, native), b"Cannot write Git history and search index")
        with closing(sqlite3.connect(native / "worktrace.db")) as conn:
            assert conn.execute("SELECT * FROM git_and_file_events ORDER BY id").fetchall() == expected[0]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    smoke(args.exe)
    print("Native offline Git import smoke passed.")


if __name__ == "__main__":
    main()
