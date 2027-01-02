"""Compare native activity-library responses with WorkTrace's legacy server."""

import argparse
import asyncio
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.web.app import create_app

QUERIES = (
    ("/api/ai-sessions", "sessions", {"tool": "claude", "q": "\u63a7\u5236\u53f0", "limit": 1}, {"q": "%"}),
    ("/api/im-records", "records", {"platform": "feishu", "q": "\u65e5\u62a5"}, {"category": "unknown"}),
    ("/api/git-files", "events", {"event_type": "commit", "limit": 1}, {"event_type": "file_modify"}),
)


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_library_") as directory:
        native_dir, legacy_dir = (Path(directory) / name for name in ("native", "legacy"))
        seed_fixture(native_dir)
        shutil.copytree(native_dir, legacy_dir)
        db_file = native_dir / "worktrace.db"
        original = db_file.read_bytes()
        with patch.dict(os.environ, {"WORKTRACE_DATA_DIR": str(legacy_dir), "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1"}):
            app = create_app(data_dir=legacy_dir, start_collectors=False)
        try:
            async with (
                native_client(exe, native_dir) as native,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", trust_env=False) as legacy,
            ):
                days = {"start_date": FIXTURE_DATE, "end_date": FIXTURE_DATE}
                for path, collection, filtered, alternate in QUERIES:
                    valid = ({}, filtered, alternate, {"limit": "2.0"}, {"limit": "2_0"})
                    invalid = ({"limit": limit} for limit in ("0", "-1", "501", "not-a-limit"))
                    cases = [(200, {**days, **params}) for params in valid]
                    cases.extend((422, params) for params in invalid)
                    for index, (status, params) in enumerate(cases):
                        expected = await legacy.get(path, params=params)
                        actual = await native.get(path, params=params)
                        if expected.status_code != status or actual.status_code != status or expected.json() != actual.json():
                            raise RuntimeError(f"Native activity library differs on {path}, case {index + 1}")
                        if index == 0 and not actual.json()[collection]:
                            raise RuntimeError(f"The synthetic fixture did not exercise {path}")
        finally:
            app.state.db.close()
        if db_file.read_bytes() != original:
            raise RuntimeError("Native activity library modified the legacy database")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe))
    print("Native activity-library parity smoke passed.")


if __name__ == "__main__":
    main()
