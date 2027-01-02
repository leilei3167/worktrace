"""Compare native GET /api/summary with the legacy ASGI route on synthetic history."""

import argparse
import asyncio
import json
import os
import shutil
import subprocess
from contextlib import asynccontextmanager, closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx

from worktrace.config import AppConfig, save_config
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app

FIXTURE_DATE = "2025-03-05"


@asynccontextmanager
async def native_client(exe: Path, data_dir: Path):
    process = subprocess.Popen(
        [str(exe.resolve(strict=True)), "--headless", "--data-dir", str(data_dir.resolve()), "--port", "0"],
        cwd=data_dir.parent,
        stdout=subprocess.PIPE,
    )
    assert process.stdout is not None
    try:
        ready = await asyncio.wait_for(asyncio.to_thread(process.stdout.readline), timeout=10)
        if not ready:
            raise RuntimeError("Native candidate exited without a readiness message")
        address = json.loads(ready)["listening"]
        url = urlsplit(f"http://{address}")
        if url.hostname != "127.0.0.1" or not url.port:
            raise RuntimeError("Native candidate did not bind an isolated loopback port")
        async with httpx.AsyncClient(base_url=url.geturl(), trust_env=False) as client:
            yield client
    finally:
        if process.poll() is None:
            process.kill()
        await asyncio.to_thread(process.wait)
        process.stdout.close()


def _without_live_duration(summary: dict) -> dict:
    # The legacy API can inject ActiveWorkTracker data for today; native summaries are persisted-only.
    return {key: value for key, value in summary.items() if key != "live_duration"}


async def _compare(native: httpx.AsyncClient, legacy: httpx.AsyncClient, params: dict) -> dict:
    actual = await native.get("/api/summary", params=params)
    expected = await legacy.get("/api/summary", params=params)
    if actual.status_code != 200:
        raise AssertionError(f"Native summary returned {actual.status_code}: {actual.text}")
    if expected.status_code != 200:
        raise AssertionError(f"Legacy summary returned {expected.status_code}: {expected.text}")
    actual_body = actual.json()
    expected_body = expected.json()
    if _without_live_duration(actual_body) != _without_live_duration(expected_body):
        raise AssertionError(f"Native summary differs from legacy for {params}")
    return actual_body


async def verify_summary(native: httpx.AsyncClient, legacy: httpx.AsyncClient) -> None:
    alias = await _compare(native, legacy, {"date": FIXTURE_DATE})
    assert alias["start_date"] == alias["end_date"] == FIXTURE_DATE

    ranged = await _compare(native, legacy, {"start_date": FIXTURE_DATE, "end_date": "2025-03-06"})
    assert ranged["start_date"] == FIXTURE_DATE
    assert ranged["end_date"] == "2025-03-06"

    precedence = await _compare(
        native,
        legacy,
        {"date": "2025-03-06", "start_date": FIXTURE_DATE, "end_date": FIXTURE_DATE},
    )
    assert precedence["start_date"] == FIXTURE_DATE

    detailed = await _compare(native, legacy, {"date": FIXTURE_DATE, "include_raw_details": True})
    assert detailed["raw_details"]["ocr_snippets"]
    defaulted_start = await _compare(native, legacy, {"end_date": FIXTURE_DATE})
    assert defaulted_start["end_date"] == FIXTURE_DATE

    today = await _compare(native, legacy, {})
    live = today["live_duration"]
    assert live["is_today"] is True
    assert live["state"] == "idle"
    assert live["total_active_sec"] == today["total_active_sec"]

    past_live = alias["live_duration"]
    assert past_live["is_today"] is False
    assert past_live["state"] == "idle"

    for invalid_date in ("not-a-date", f"{FIXTURE_DATE}T00:00:00"):
        response = await native.get("/api/summary", params={"date": invalid_date})
        assert response.status_code == 422
        assert response.json()["detail"] == "Expected a date in YYYY-MM-DD format"


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_summary_") as directory:
        native_dir, legacy_dir = (Path(directory) / name for name in ("native", "legacy"))
        seed_summary_fixture(native_dir)
        shutil.copytree(native_dir, legacy_dir)
        native_db = native_dir / "worktrace.db"
        legacy_db = legacy_dir / "worktrace.db"
        native_before = native_db.read_bytes()
        env = {
            "WORKTRACE_DATA_DIR": str(legacy_dir),
            "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1",
        }
        with patch.dict(os.environ, env):
            app = create_app(data_dir=legacy_dir, start_collectors=False)
        legacy_before = legacy_db.read_bytes()
        try:
            async with (
                native_client(exe, native_dir) as native,
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url="http://127.0.0.1",
                    trust_env=False,
                ) as legacy,
            ):
                await verify_summary(native, legacy)
        finally:
            app.state.db.close()
        if native_db.read_bytes() != native_before:
            raise RuntimeError("Native summary modified the isolated legacy database")
        if legacy_db.read_bytes() != legacy_before:
            raise RuntimeError("Legacy summary GET modified the isolated database")


def seed_summary_fixture(data_dir: Path) -> None:
    data_dir.mkdir()
    config = AppConfig()
    for _, collector in config.collectors:
        collector.enabled = False
    config.collectors.ai_agents.auto_discover = False
    config.collectors.git_commits.auto_discover_common_dirs = False
    config.server.auto_start = False
    config.update.enabled = False
    config.llm.enabled = False
    config.llm.auto_daily_report_enabled = False
    config.llm.assist_extraction = False
    config.privacy.raw_retention_days = 0
    save_config(config, data_dir)
    with closing(WorkTraceDB(data_dir / "worktrace.db")) as db:
        db.upsert_window_heartbeat(
            timestamp=f"{FIXTURE_DATE}T10:00:00+08:00",
            process_name="editor.exe",
            app_name="Editor",
            window_title="Synthetic work",
            url="https://example.test/work",
            category="coding",
            project_hint="Synthetic project",
        )
        db.upsert_window_heartbeat(
            timestamp=f"{FIXTURE_DATE}T10:00:30+08:00",
            process_name="editor.exe",
            app_name="Editor",
            window_title="Synthetic work",
            url="https://example.test/work",
            category="coding",
            project_hint="Synthetic project",
        )
        db.upsert_window_heartbeat(
            timestamp=f"{FIXTURE_DATE}T10:01:00+08:00",
            process_name="idle.exe",
            app_name="Idle",
            window_title="Synthetic idle",
            category="afk",
            is_afk=True,
        )
        db.upsert_window_heartbeat(
            timestamp=f"{FIXTURE_DATE}T10:01:30+08:00",
            process_name="idle.exe",
            app_name="Idle",
            window_title="Synthetic idle",
            category="afk",
            is_afk=True,
        )
        db.insert_work_card(
            date=FIXTURE_DATE,
            start_time="10:00",
            end_time="10:30",
            title="Synthetic summary card",
            category="coding",
            project="Synthetic project",
            summary="Synthetic summary detail",
            key_outputs=["Synthetic output"],
            generated_by="manual",
            created_at=f"{FIXTURE_DATE}T10:30:00+08:00",
        )
        session_id = db.upsert_ai_session(
            tool="codex",
            external_id="synthetic-summary-session",
            title="Synthetic AI session",
            workspace_path="synthetic-workspace",
            started_at=f"{FIXTURE_DATE}T10:05:00+08:00",
            updated_at=f"{FIXTURE_DATE}T10:10:00+08:00",
        )
        db.replace_ai_turns(
            session_id,
            [{
                "turn_index": 0,
                "timestamp": f"{FIXTURE_DATE}T10:05:00+08:00",
                "user_prompt": "Synthetic prompt",
                "assistant_reply": "Synthetic reply",
                "model": "local",
            }],
        )
        db.insert_im_activity(
            timestamp=f"{FIXTURE_DATE}T10:15:00+08:00",
            platform="feishu",
            category="group_chat",
            peer_or_channel="Synthetic room",
            summary_text="Synthetic message",
        )
        db.insert_git_or_file_event(
            timestamp=f"{FIXTURE_DATE}T10:20:00+08:00",
            event_type="git_commit",
            repo_or_root="synthetic-repo",
            branch="main",
            commit_hash="synthetic123",
            author="Synthetic Author",
            title_or_path="feat: synthetic summary fixture",
            detail="Synthetic commit detail",
        )
        db.insert_git_or_file_event(
            timestamp=f"{FIXTURE_DATE}T10:25:00+08:00",
            event_type="file_modified",
            repo_or_root="synthetic-repo",
            title_or_path="src/synthetic.rs",
        )
        db.insert_ocr_record(
            captured_at=f"{FIXTURE_DATE}T10:03:00+08:00",
            process_name="editor.exe",
            window_title="Synthetic work",
            ocr_text="Synthetic OCR detail",
        )
        db.insert_input_buffer(
            started_at=f"{FIXTURE_DATE}T10:04:00+08:00",
            ended_at=f"{FIXTURE_DATE}T10:04:05+08:00",
            process_name="editor.exe",
            window_title="Synthetic work",
            text_content="Synthetic input detail",
        )
        db.insert_clipboard_event(
            captured_at=f"{FIXTURE_DATE}T10:06:00+08:00",
            process_name="editor.exe",
            window_title="Synthetic work",
            content="Synthetic clipboard detail",
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe))
    print("Native summary parity smoke passed.")


if __name__ == "__main__":
    main()
