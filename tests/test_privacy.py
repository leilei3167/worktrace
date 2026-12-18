"""Tests for configuration, PrivacyGuard, and BaseCollector."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from worktrace.collectors.base import BaseCollector
from worktrace.config import (
    AppConfig,
    RedactionRule,
    get_data_dir,
    load_config,
    save_config,
)
from worktrace.privacy import PrivacyGuard
from worktrace.storage.db import WorkTraceDB


def test_get_data_dir_precedence(tmp_path: Path, monkeypatch) -> None:
    override_dir = tmp_path / "override_dir"
    env_dir = tmp_path / "env_dir"
    monkeypatch.setenv("WORKTRACE_DATA_DIR", str(env_dir))

    assert get_data_dir(override_dir) == override_dir
    assert override_dir.exists()

    assert get_data_dir() == env_dir
    assert env_dir.exists()


def test_config_roundtrip(tmp_path: Path) -> None:
    cfg = AppConfig()
    cfg.collectors.ai_agents.dsh = False
    cfg.collectors.ai_agents.custom_paths = [r"D:\logs\agents"]
    cfg.privacy.raw_retention_days = 14
    cfg.llm.enabled = True
    cfg.llm.model = "deepseek-chat"
    cfg.server.port = 19000

    saved_path = save_config(cfg, tmp_path)
    assert saved_path == tmp_path / "config.json"

    loaded = load_config(tmp_path)
    assert loaded.collectors.ai_agents.dsh is False
    assert loaded.collectors.ai_agents.custom_paths == [r"D:\logs\agents"]
    assert loaded.privacy.raw_retention_days == 14
    assert loaded.llm.enabled is True
    assert loaded.llm.model == "deepseek-chat"
    assert loaded.server.port == 19000


def test_privacy_blocking_rules() -> None:
    cfg = AppConfig()
    guard = PrivacyGuard(cfg)

    # Password field hard circuit breaker
    blocked, reason = guard.is_blocked("chrome.exe", "GitHub", is_password=True)
    assert blocked is True
    assert reason == "password_field"

    # Blacklisted process (case-insensitive + full path)
    blocked, reason = guard.is_blocked(
        r"C:\Program Files\1Password\1Password.exe", "Vault"
    )
    assert blocked is True
    assert reason == "blacklisted_process:1password.exe"

    # Blacklisted window title (Incognito / Chinese)
    blocked, reason = guard.is_blocked(
        "msedge.exe", "New Tab - InPrivate - Microsoft Edge"
    )
    assert blocked is True
    assert "inprivate" in reason

    blocked, reason = guard.is_blocked("chrome.exe", "无痕浏览 - Google Chrome")
    assert blocked is True
    assert "无痕" in reason

    # Blacklisted domain (exact and subdomain)
    blocked, reason = guard.is_blocked(
        "chrome.exe", "Vault", url="https://vault.bitwarden.com/#/login"
    )
    assert blocked is True
    assert reason == "blacklisted_domain:bitwarden.com"

    # Allowed normal activity
    blocked, reason = guard.is_blocked(
        "code.exe",
        "db.py - worktrace - Visual Studio Code",
        url="https://github.com/fastapi/fastapi",
        is_password=False,
    )
    assert blocked is False
    assert reason == ""


def test_privacy_timed_pause_and_resume() -> None:
    guard = PrivacyGuard(AppConfig())
    assert guard.is_paused() is False
    assert guard.paused_until() is None

    until = guard.pause_for(30)
    assert until > datetime.now(timezone.utc)
    assert guard.is_paused() is True
    blocked, reason = guard.is_blocked("code.exe", "main.py")
    assert blocked is True
    assert reason == "privacy_paused"

    guard.resume()
    assert guard.is_paused() is False
    blocked, _ = guard.is_blocked("code.exe", "main.py")
    assert blocked is False

    # Expired pause automatically clears
    guard._paused_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    assert guard.is_paused() is False


def test_privacy_redaction() -> None:
    cfg = AppConfig()
    cfg.privacy.redaction_rules = [
        RedactionRule(
            name="phone",
            pattern=r"\b1[3-9]\d{9}\b",
            replacement="[PHONE]",
            enabled=True,
        ),
        RedactionRule(
            name="disabled_rule",
            pattern=r"SECRETWORD",
            replacement="[X]",
            enabled=False,
        ),
        RedactionRule(
            name="broken_regex",
            pattern=r"[unclosed",
            replacement="[ERR]",
            enabled=True,
        ),
    ]
    guard = PrivacyGuard(cfg)

    sample = (
        "openai=sk-proj-abc1234567890XYZ123456 "
        "gh=ghp_1234567890abcdefghijklmnop "
        "aws=AKIAIOSFODNN7EXAMPLE "
        "auth='Bearer my.secret.token_123' "
        "jwt=eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U "
        "password=MySuperSecret123 "
        "phone=13800138000 "
        "keep=SECRETWORD"
    )
    redacted = guard.redact(sample)

    assert "sk-proj-" not in redacted
    assert "ghp_123456" not in redacted
    assert "AKIAIOSFODNN7EXAMPLE" not in redacted
    assert "my.secret.token_123" not in redacted
    assert "eyJhbGciOiJIUzI1NiJ9" not in redacted
    assert "MySuperSecret123" not in redacted
    assert "13800138000" not in redacted
    assert "[PHONE]" in redacted
    assert "SECRETWORD" in redacted


class _DummyCollector(BaseCollector):
    name = "dummy"

    def __init__(self, config: AppConfig, db: WorkTraceDB, privacy: PrivacyGuard, fail: bool = False):
        super().__init__(config, db, privacy)
        self.fail = fail
        self.runs = 0

    def is_enabled(self, config: AppConfig) -> bool:
        return config.collectors.window.enabled

    def _poll_interval_sec(self) -> float:
        return 0.2

    def _collect_once(self) -> dict:
        self.runs += 1
        if self.fail:
            raise RuntimeError("boom")
        return {"count": self.runs}


def test_base_collector_lifecycle_and_error_isolation(tmp_path: Path) -> None:
    cfg = AppConfig()
    db = WorkTraceDB(tmp_path / "test.db")
    try:
        guard = PrivacyGuard(cfg)
        collector = _DummyCollector(cfg, db, guard, fail=True)

        res = collector.sync_now()
        assert res["ok"] is False
        assert "RuntimeError: boom" in res["error"]
        st = collector.status()
        assert st["error_count"] == 1
        assert st["last_error"] == "RuntimeError: boom"

        collector.fail = False
        res = collector.sync_now()
        assert res["ok"] is True
        assert collector.status()["last_error"] is None

        collector.start()
        assert collector.is_running is True
        cfg.collectors.window.enabled = False
        collector.update_config(cfg)
        assert collector.is_running is False
    finally:
        db.close()
