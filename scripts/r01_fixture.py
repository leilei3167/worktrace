"""Generate a synthetic history with the stable WorkTrace storage API."""

from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from scripts.preview_ui import seed_demo_workday
from worktrace.config import AppConfig, save_config
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB

FIXTURE_DATE = "2025-03-05"
SEARCH_TERM = "r01contractmarker"


def seed_fixture(data_dir: Path) -> None:
    """Create a fresh data directory that can be reopened without host collection."""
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

    day = date.fromisoformat(FIXTURE_DATE)
    synthetic_value = "r01-fake-sensitive-value"
    text = PrivacyGuard(config).redact(f"跨日检索样本 {SEARCH_TERM} secret={synthetic_value}")
    with closing(WorkTraceDB(data_dir / "worktrace.db")) as db:
        seed_demo_workday(db, day)
        for record_date, hour in ((day, "08:01"), (day, "23:59"), (day + timedelta(days=1), "00:01")):
            db.insert_ocr_record(
                captured_at=f"{record_date}T{hour}:00+08:00",
                process_name="notepad.exe",
                window_title="跨日检索样本",
                ocr_text=text,
            )
