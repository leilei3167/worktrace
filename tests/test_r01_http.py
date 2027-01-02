import asyncio
from pathlib import Path

import pytest

from scripts.r01_http import probe_source_http
from worktrace.storage.db import WorkTraceDB


@pytest.fixture(autouse=True)
def console_assets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    static = tmp_path / "static"
    assets = static / "ui" / "assets"
    assets.mkdir(parents=True)
    (static / "ui" / "index.html").write_text(
        '<script src="/static/ui/assets/main.js"></script>'
        '<link rel="stylesheet" href="/static/ui/assets/main.css">',
        encoding="utf-8",
    )
    (assets / "main.js").write_text("console.log('fixture')", encoding="utf-8")
    (assets / "main.css").write_text("body { display: block }", encoding="utf-8")
    monkeypatch.setattr("worktrace.web.app.STATIC_DIR", static)
    return assets


@pytest.mark.integration
def test_source_http_reads_saved_report_through_mcp(tmp_path: Path) -> None:
    day = "2025-03-05"
    db = WorkTraceDB(tmp_path / "worktrace.db")
    try:
        report_id = db.insert_saved_report(
            report_type="daily",
            report_date=day,
            start_date=day,
            end_date=day,
            markdown="# Synthetic daily report",
        )
    finally:
        db.close()

    _, mcp = asyncio.run(probe_source_http(tmp_path, day=day, search_term="synthetic"))

    assert "get_saved_reports" in mcp["tools"]
    assert mcp["reports"]["count"] == 1
    assert mcp["reports"]["reports"][0]["id"] == report_id
    assert mcp["reports"]["reports"][0]["markdown"] == "# Synthetic daily report"


@pytest.mark.integration
def test_source_http_snapshots_rest_records_in_response_order(tmp_path: Path) -> None:
    day = "2025-03-05"
    db = WorkTraceDB(tmp_path / "worktrace.db")
    try:
        first = db.insert_ocr_record(f"{day}T08:01:00+08:00", "Demo.exe", "Early", "synthetic search")
        last = db.insert_ocr_record(f"{day}T23:59:00+08:00", "Demo.exe", "Late", "synthetic search")
        db.insert_ocr_record("2025-03-06T00:01:00+08:00", "Demo.exe", "Tomorrow", "synthetic search")
        card_id = db.insert_work_card(day, title="Manual entry", generated_by="manual")
        report_id = db.insert_saved_report(
            report_type="daily", report_date=day, start_date=day, end_date=day, markdown="# Synthetic daily report",
        )
    finally:
        db.close()

    rest, _ = asyncio.run(probe_source_http(tmp_path, day=day, search_term="synthetic"))

    assert [row["source_id"] for row in rest["search"]["results"]] == [last, first]
    assert rest["dashboard"]["work_cards"] == [{"id": card_id, "title": "Manual entry", "generated_by": "manual"}]
    assert rest["reports"]["reports"][0]["id"] == report_id


@pytest.mark.integration
def test_source_http_preserves_the_terminal_disabled_model_event(tmp_path: Path) -> None:
    rest, _ = asyncio.run(probe_source_http(tmp_path, day="2025-03-05", search_term="synthetic"))

    assert [(event["type"], event["reason"]) for event in rest["report_stream"]] == [
        ("error", "llm_not_configured"),
    ]


@pytest.mark.integration
def test_source_http_rejects_an_asset_that_returns_html(tmp_path: Path, console_assets: Path) -> None:
    (console_assets / "main.js").write_text("<html>Not a script</html>", encoding="utf-8")

    with pytest.raises(ValueError, match="console asset"):
        asyncio.run(probe_source_http(tmp_path, day="2025-03-05", search_term="synthetic"))
