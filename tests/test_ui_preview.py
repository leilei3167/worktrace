"""Behavioral tests for the isolated Phase 0 UI acceptance preview (scripts/preview_ui.py)."""

from __future__ import annotations

import importlib.util
import os
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "preview_ui.py"


def _load_preview_module() -> Any:
    spec = importlib.util.spec_from_file_location("worktrace_preview_ui", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _today() -> str:
    return datetime.now().astimezone().date().isoformat()


@pytest.fixture(scope="module")
def preview() -> Any:
    return _load_preview_module()


@contextmanager
def preview_client(
    preview: Any, data_dir: Path, *, onboarding: bool = False
) -> Iterator[tuple[Any, TestClient]]:
    previous = os.environ.get("WORKTRACE_DATA_DIR")
    try:
        app = preview.build_preview_app(data_dir, onboarding=onboarding)
        with TestClient(app) as client:
            yield app, client
    finally:
        if previous is None:
            os.environ.pop("WORKTRACE_DATA_DIR", None)
        else:
            os.environ["WORKTRACE_DATA_DIR"] = previous


def test_cli_defaults_to_port_18798_without_onboarding(preview: Any) -> None:
    args = preview.parse_args([])

    assert args.port == 18798
    assert args.onboarding is False


def test_cli_accepts_explicit_port_and_onboarding(preview: Any) -> None:
    args = preview.parse_args(["--port", "18901", "--onboarding"])

    assert args.port == 18901
    assert args.onboarding is True


def test_main_serves_the_built_app_on_the_requested_port(
    preview: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    served: dict[str, Any] = {}

    def fake_run(app: Any, host: str, port: int, **kwargs: Any) -> None:
        served["app"] = app
        served["host"] = host
        served["port"] = port
        served["data_dir"] = Path(app.state.data_dir)
        served["db_seeded"] = (served["data_dir"] / "worktrace.db").exists()

    monkeypatch.setattr(preview.uvicorn, "run", fake_run)
    monkeypatch.setenv("WORKTRACE_DATA_DIR", str(tmp_path / "host_default_data"))
    monkeypatch.setenv("LOCALAPPDATA", str(Path(tempfile.gettempdir()) / "wt-never-used"))

    assert preview.main(["--port", "18902"]) == 0
    assert served["port"] == 18902
    assert served["host"] == "127.0.0.1"
    assert served["db_seeded"] is True
    assert served["data_dir"].is_relative_to(Path(tempfile.gettempdir()))
    assert not served["data_dir"].exists()
    assert not (Path(tempfile.gettempdir()) / "wt-never-used").exists()


def test_preview_cli_with_windows_redirected_stdout(preview, monkeypatch, tmp_path):
    import io
    from contextlib import redirect_stdout

    def interrupt(app, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setenv("WORKTRACE_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(preview.uvicorn, "run", interrupt)
    stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252", write_through=True)
    with redirect_stdout(stream):
        assert preview.main([]) == 0
    assert b"http://127.0.0.1:18798/" in stream.buffer.getvalue()


def test_main_cleans_up_temp_data_dir_when_interrupted(
    preview: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    served: dict[str, Any] = {}

    def interrupting_run(app: Any, host: str, port: int, **kwargs: Any) -> None:
        served["data_dir"] = Path(app.state.data_dir)
        raise KeyboardInterrupt

    monkeypatch.setattr(preview.uvicorn, "run", interrupting_run)
    monkeypatch.setenv("WORKTRACE_DATA_DIR", str(tmp_path / "host_default_data"))

    assert preview.main([]) == 0
    assert served["data_dir"].is_relative_to(Path(tempfile.gettempdir()))
    assert not served["data_dir"].exists()


def test_preview_isolated_from_real_data_dir_and_never_collects(
    preview: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real_dir = tmp_path / "real_user_data"
    real_dir.mkdir()
    marker = real_dir / "config.json"
    marker.write_text('{"llm": {"enabled": true, "api_key": "real-secret"}}', encoding="utf-8")
    monkeypatch.setenv("WORKTRACE_DATA_DIR", str(real_dir))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    data_dir = tmp_path / "preview_data"

    with preview_client(preview, data_dir) as (app, client):
        assert Path(app.state.data_dir) == data_dir
        assert client.get("/").status_code == 200

        status = client.get("/api/status").json()
        assert all(
            collector.get("running") is False
            for collector in status["collectors"].values()
        )
        assert status["privacy_paused"] is False

    assert marker.read_text(encoding="utf-8") == '{"llm": {"enabled": true, "api_key": "real-secret"}}'
    assert sorted(p.name for p in real_dir.iterdir()) == ["config.json"]
    assert not (tmp_path / "localappdata").exists()


def test_preview_blocks_host_access(preview, tmp_path):
    with preview_client(preview, tmp_path / 'preview') as (_, client):
        assert client.post('/api/ai-sources/test', json=None).status_code == 403
        assert client.get('/api/git/defaults').json()['detected_repos'] == []
        assert client.put('/api/config', json={}).status_code == 403


def test_preview_skips_onboarding_wizard_by_default(
    preview: Any, tmp_path: Path
) -> None:
    with preview_client(preview, tmp_path / "preview_skip") as (_app, client):
        onboarding = client.get("/api/onboarding").json()

    assert onboarding["should_show_wizard"] is False
    assert onboarding["show_llm_banner"] is False


def test_preview_can_keep_onboarding_wizard_with_flag(
    preview: Any, tmp_path: Path
) -> None:
    with preview_client(preview, tmp_path / "preview_onboarding", onboarding=True) as (
        _app,
        client,
    ):
        onboarding = client.get("/api/onboarding").json()

    assert onboarding["should_show_wizard"] is True


def test_preview_serves_console_shell(preview: Any, tmp_path: Path) -> None:
    with preview_client(preview, tmp_path / "preview_shell") as (_app, client):
        index = client.get("/")
        assert '/static/ui/assets/' in index.text

    assert index.status_code == 200
    assert "工作总览" in index.text
    assert 'type="module"' in index.text


def test_preview_overview_shows_workday_duration_and_multiple_apps(
    preview: Any, tmp_path: Path
) -> None:
    with preview_client(preview, tmp_path / "preview_overview") as (app, client):
        day = app.state.preview_date
        summary = client.get(f"/api/dashboard?date={day}").json()["summary"]

    assert summary["total_active_sec"] == 27900.0
    assert summary["total_afk_sec"] == 3600.0
    assert summary["total_active_formatted"] == "7h 45m"
    assert summary["total_afk_formatted"] == "1h 0m"
    apps = {item["app_name"]: item["duration_sec"] for item in summary["top_apps"]}
    assert apps == {
        "Visual Studio Code": 11400.0,
        "Google Chrome": 5400.0,
        "飞书": 5100.0,
        "Windows Terminal": 3000.0,
        "Notion": 3000.0,
    }
    assert [item["app_name"] for item in summary["top_apps"]][0] == "Visual Studio Code"
    assert summary["top_domains"][0]["domain"] == "github.com"
    assert {item["domain"] for item in summary["top_domains"]} == {
        "github.com",
        "docs.example.com",
    }
    assert summary["top_projects"][0]["project"] == "WorkTrace"


def test_preview_work_cards_cover_manual_long_title_and_outputs(
    preview: Any, tmp_path: Path
) -> None:
    with preview_client(preview, tmp_path / "preview_cards") as (app, client):
        day = app.state.preview_date
        payload = client.get(f"/api/work-cards?date={day}").json()
        dashboard_cards = client.get(f"/api/dashboard?date={day}").json()["work_cards"]

    cards = payload["cards"]
    assert payload["count"] == 4
    assert len(dashboard_cards) == 4
    assert any(card["is_manual"] for card in cards)
    assert any(len(card["title"]) > 60 for card in cards)
    assert all(card["summary"] for card in cards)
    assert any(len(card["key_outputs"]) >= 2 for card in cards)
    assert {card["project"] for card in cards} == {"WorkTrace"}
    assert {card["category"] for card in cards} == {"coding", "communication", "writing"}


def test_preview_raw_records_cover_timeline_search_and_detail(
    preview: Any, tmp_path: Path
) -> None:
    with preview_client(preview, tmp_path / "preview_raw") as (app, client):
        day = app.state.preview_date
        timeline = client.get(f"/api/timeline?date={day}&granularity=raw").json()
        window_only = client.get(
            f"/api/timeline?date={day}&granularity=raw&sources=window"
        ).json()
        git_only = client.get(f"/api/timeline?date={day}&granularity=raw&sources=git").json()
        search = client.get(
            f"/api/search?q=控制台&start_date={day}&end_date={day}"
        ).json()
        window_item = window_only["items"][0]
        detail = client.get(
            f"/api/item-detail?source={window_item['source']}&id={window_item['id']}"
        ).json()

    sources = {item["source"] for item in timeline["items"]}
    assert {
        "window",
        "ai_turn",
        "im_activity",
        "git_commit",
        "work_card",
        "screen_ocr",
        "input_buffer",
    } <= sources
    assert window_only["count"] == 8
    assert all(item["source"] == "window" for item in window_only["items"])
    assert git_only["count"] == 3
    assert search["count"] >= 1
    assert detail["item"]["source_type"] == "window"
    assert detail["item"]["window_title"] == window_item["meta"]["window_title"]


def test_preview_seeds_multi_turn_ai_sessions(preview: Any, tmp_path: Path) -> None:
    with preview_client(preview, tmp_path / "preview_ai") as (app, client):
        day = app.state.preview_date
        payload = client.get(f"/api/ai-sessions?start_date={day}&end_date={day}").json()
        codex_only = client.get(f"/api/ai-sessions?tool=codex&start_date={day}&end_date={day}").json()

    sessions = payload["sessions"]
    assert payload["count"] == 2
    assert codex_only["count"] == 1
    turn_counts = sorted(len(session["turns"]) for session in sessions)
    assert turn_counts == [2, 3]
    multi = next(session for session in sessions if len(session["turns"]) == 3)
    assert [turn["turn_index"] for turn in multi["turns"]] == [0, 1, 2]
    assert all(turn["user_prompt"] for turn in multi["turns"])
    assert all(turn["assistant_reply"] for turn in multi["turns"])
    assert all(turn["model"] for turn in multi["turns"])


def test_preview_seeds_feishu_and_mail_records(preview: Any, tmp_path: Path) -> None:
    with preview_client(preview, tmp_path / "preview_im") as (app, client):
        day = app.state.preview_date
        payload = client.get(f"/api/im-records?start_date={day}&end_date={day}").json()
        mail_only = client.get(
            f"/api/im-records?platform=imap&start_date={day}&end_date={day}"
        ).json()

    records = payload["records"]
    assert payload["count"] == 3
    assert {(row["platform"], row["category"]) for row in records} == {
        ("feishu", "group_chat"),
        ("feishu", "chat"),
        ("imap", "mail"),
    }
    assert all(row["peer_or_channel"] for row in records)
    assert all(row["summary_text"] for row in records)
    assert any(row["direction"] == "sent" for row in records)
    assert mail_only["count"] == 1


def test_preview_seeds_git_commits_and_file_events(preview: Any, tmp_path: Path) -> None:
    with preview_client(preview, tmp_path / "preview_git") as (app, client):
        day = app.state.preview_date
        commits = client.get(
            f"/api/git-files?event_type=git_commit&start_date={day}&end_date={day}"
        ).json()
        modified = client.get(
            f"/api/git-files?event_type=file_modified&start_date={day}&end_date={day}"
        ).json()

    assert commits["count"] == 2
    assert {event["commit_hash"] for event in commits["events"]} == {"1a2b3c4", "5d6e7f8"}
    assert all(event["branch"] == "feat/console-preview" for event in commits["events"])
    assert all(event["repo_or_root"] == "C:/demo/worktrace" for event in commits["events"])
    assert modified["count"] == 1
    assert modified["events"][0]["title_or_path"] == "worktrace/web/static/app.js"


def test_preview_seeds_report_history_and_calendar(preview: Any, tmp_path: Path) -> None:
    with preview_client(preview, tmp_path / "preview_reports") as (app, client):
        day = app.state.preview_date
        seeded = date.fromisoformat(day)
        month = day[:7]
        reports = client.get("/api/reports?limit=20").json()["reports"]
        calendar = client.get(f"/api/reports/calendar?month={month}").json()
        draft = client.get(f"/api/report?report_type=daily&date={day}").json()

    daily_dates = {
        item["report_date"] for item in reports if item["report_type"] == "daily"
    }
    assert daily_dates == {
        day,
        (seeded - timedelta(days=1)).isoformat(),
        (seeded - timedelta(days=2)).isoformat(),
    }
    sources_by_date = {item["report_date"]: item["source"] for item in reports}
    assert sources_by_date[day] == "manual"
    assert sources_by_date[(seeded - timedelta(days=1)).isoformat()] == "auto"
    assert any(item["report_type"] == "weekly" for item in reports)
    assert day in calendar["days"]
    assert calendar["days"][day][0]["preview"]
    assert day in draft["markdown_draft"]
