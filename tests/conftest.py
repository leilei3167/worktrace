"""Shared pytest fixtures ensuring tests stay isolated from host environment."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _disable_host_ai_autodiscover(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from scanning real host app directories for AI agent logs."""
    monkeypatch.setenv("WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER", "1")
