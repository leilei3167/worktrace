"""Compare the React report preview with the legacy read-only report endpoint."""

import argparse
import asyncio
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture
from worktrace.config import load_config, save_config
from worktrace.web.app import create_app


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_report_preview_") as temporary:
        data_dir = Path(temporary) / "history"
        seed_fixture(data_dir)
        config = load_config(data_dir)
        config.llm.weekly_report_prompt = "  Synthetic weekly template  "
        save_config(config, data_dir)

        with patch.dict(os.environ, {"WORKTRACE_DATA_DIR": str(data_dir), "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1"}):
            app = create_app(data_dir=data_dir, start_collectors=False)
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", trust_env=False) as legacy:
                    cases = [
                        {"date": FIXTURE_DATE},
                        {"report_type": "weekly", "date": FIXTURE_DATE, "style": "detailed"},
                        {"report_type": "weekly", "end_date": FIXTURE_DATE},
                        {"report_type": "unknown", "start_date": "2025-03-04", "end_date": FIXTURE_DATE},
                    ]
                    expected = [(await legacy.get("/api/report", params=case)).raise_for_status().json() for case in cases]
            finally:
                app.state.db.close()

        db_file, config_file = data_dir / "worktrace.db", data_dir / "config.json"
        before = db_file.read_bytes(), config_file.read_bytes()
        async with native_client(exe, data_dir) as native:
            for case, reference in zip(cases, expected, strict=True):
                actual = (await native.get("/api/report", params=case)).raise_for_status().json()
                assert actual.pop("generation_available") is False
                for payload in (actual, reference):
                    payload["summary"]["live_duration"].pop("server_ts")
                assert actual == reference, f"Preview differs for {case}"
            assert (await native.get("/api/report", params={"date": "invalid"})).status_code == 422
        assert before == (db_file.read_bytes(), config_file.read_bytes())
    print("Native report preview matches the legacy endpoint without writing data or contacting a model.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    arguments = parser.parse_args()
    asyncio.run(smoke(arguments.exe))
