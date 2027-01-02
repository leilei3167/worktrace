"""Behavioral checks for the synthetic migration database."""

from contextlib import closing

import pytest

from scripts.r01_fixture import FIXTURE_DATE, SEARCH_TERM, seed_fixture
from worktrace.config import load_config
from worktrace.storage.db import WorkTraceDB


@pytest.mark.integration
def test_seed_fixture_creates_an_isolated_reopenable_database(tmp_path):
    data_dir = tmp_path / "history"
    seed_fixture(data_dir)
    with pytest.raises(FileExistsError):
        seed_fixture(data_dir)

    config = load_config(data_dir)
    assert config.server.host == "127.0.0.1"
    assert not config.server.auto_start
    assert not config.update.enabled
    assert not config.llm.enabled
    assert not config.llm.auto_daily_report_enabled
    assert not config.llm.assist_extraction
    assert not config.collectors.ai_agents.auto_discover
    assert not config.collectors.git_commits.auto_discover_common_dirs
    assert all(not collector.enabled for _, collector in config.collectors)
    assert config.privacy.raw_retention_days == 0

    with closing(WorkTraceDB(data_dir / "worktrace.db")) as db:
        cards = db.query_work_cards(start_date=FIXTURE_DATE, end_date=FIXTURE_DATE)
        reports = db.query_saved_reports(report_type="daily", start_date=FIXTURE_DATE, end_date=FIXTURE_DATE)

    assert [row["title"] for row in cards if row["generated_by"] == "manual"] == ["与团队评审控制台验收清单"]
    assert [(row["report_date"], row["source"]) for row in reports] == [(FIXTURE_DATE, "manual")]
    assert reports[0]["markdown"].startswith("# 日报\n")


@pytest.mark.integration
def test_seed_fixture_can_search_redacted_history_across_midnight(tmp_path):
    data_dir = tmp_path / "history"
    seed_fixture(data_dir)

    with closing(WorkTraceDB(data_dir / "worktrace.db")) as db:
        rows = db.search(SEARCH_TERM, start_date=FIXTURE_DATE, end_date=FIXTURE_DATE, sources=["screen_ocr"])
        across_midnight = db.search("跨日检索样本", start_date=FIXTURE_DATE, end_date="2025-03-06")
        assert db.search("r01-fake-sensitive-value") == []

    same_day = ["2025-03-05T23:59:00+08:00", "2025-03-05T08:01:00+08:00"]
    assert [row["timestamp"] for row in rows] == same_day
    assert [row["timestamp"] for row in across_midnight] == ["2025-03-06T00:01:00+08:00", *same_day]
    assert {row["body"] for row in across_midnight} == {f"跨日检索样本 {SEARCH_TERM} secret=[REDACTED]"}
    assert b"r01-fake-sensitive-value" not in (data_dir / "worktrace.db").read_bytes()
