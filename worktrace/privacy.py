"""Privacy guard: process/title/domain blocking, password guard, timed pause, and credential redaction."""

from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlparse

from worktrace.config import AppConfig

# Built-in credential redaction rules: (pattern, replacement)
_BUILTIN_REDACTION_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # JWTs (three base64url segments starting with eyJ)
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\b"),
        "[REDACTED_JWT]",
    ),
    # Bearer tokens
    (
        re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*"),
        "Bearer [REDACTED]",
    ),
    # OpenAI / Anthropic / similar sk- keys
    (
        re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}\b"),
        "[REDACTED_API_KEY]",
    ),
    # GitHub personal access / OAuth / fine-grained tokens
    (
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
        "[REDACTED_TOKEN]",
    ),
    (
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
        "[REDACTED_TOKEN]",
    ),
    # AWS Access Key IDs
    (
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "[REDACTED_AWS_KEY]",
    ),
    # password=..., passwd=..., secret=..., api_key=..., token=...
    (
        re.compile(
            r"""(?i)\b(password|passwd|pwd|secret|api_key|access_token)\s*([:=])\s*("[^"]*"|'[^']*'|[^\s,;]+)"""
        ),
        r"\1\2[REDACTED]",
    ),
]


def _extract_domain(url: str) -> str:
    """Extract lowercase hostname from a URL or bare host string."""
    raw = url.strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"https://{raw}"
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    return host


class PrivacyGuard:
    """Thread-safe privacy enforcement and text redaction engine."""

    def __init__(self, config: AppConfig) -> None:
        self._lock = threading.RLock()
        self._config = config
        self._paused_until: Optional[datetime] = None
        self._custom_patterns: list[tuple[re.Pattern[str], str]] = []
        self._compile_custom_rules(config)

    def _compile_custom_rules(self, config: AppConfig) -> None:
        compiled: list[tuple[re.Pattern[str], str]] = []
        for rule in config.privacy.redaction_rules:
            if not rule.enabled or not rule.pattern:
                continue
            try:
                compiled.append((re.compile(rule.pattern), rule.replacement))
            except re.error:
                continue
        self._custom_patterns = compiled

    def update_config(self, config: AppConfig) -> None:
        """Hot-reload privacy configuration."""
        with self._lock:
            self._config = config
            self._compile_custom_rules(config)

    def pause_for(self, minutes: float) -> datetime:
        """Pause all collection for ``minutes`` minutes."""
        with self._lock:
            until = datetime.now(timezone.utc) + timedelta(minutes=max(0.0, minutes))
            self._paused_until = until
            return until

    def resume(self) -> None:
        """Immediately resume collection if paused."""
        with self._lock:
            self._paused_until = None

    def is_paused(self) -> bool:
        """Return True if privacy pause is currently active."""
        with self._lock:
            if self._paused_until is None:
                return False
            if datetime.now(timezone.utc) >= self._paused_until:
                self._paused_until = None
                return False
            return True

    def paused_until(self) -> Optional[datetime]:
        """Return the UTC datetime until which collection is paused, or None."""
        with self._lock:
            if not self.is_paused():
                return None
            return self._paused_until

    def is_blocked(
        self,
        process_name: str = "",
        window_title: str = "",
        url: Optional[str] = None,
        is_password: bool = False,
    ) -> tuple[bool, str]:
        """Check whether an event should be blocked from recording.

        Returns ``(blocked, reason)``.
        """
        with self._lock:
            if self.is_paused():
                return True, "privacy_paused"

            priv = self._config.privacy

            if is_password and priv.enable_password_guard:
                return True, "password_field"

            proc_lower = (process_name or "").strip().lower()
            if proc_lower:
                proc_base = proc_lower.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
                for blocked_proc in priv.blacklisted_processes:
                    bp = blocked_proc.strip().lower()
                    if bp and (proc_lower == bp or proc_base == bp):
                        return True, f"blacklisted_process:{bp}"

            title_lower = (window_title or "").lower()
            if title_lower:
                for kw in priv.blacklisted_title_keywords:
                    kw_lower = kw.strip().lower()
                    if kw_lower and kw_lower in title_lower:
                        return True, f"blacklisted_title:{kw_lower}"

            if url:
                domain = _extract_domain(url)
                if domain:
                    for blocked_domain in priv.blacklisted_domains:
                        bd = blocked_domain.strip().lower()
                        if bd and (domain == bd or domain.endswith(f".{bd}")):
                            return True, f"blacklisted_domain:{bd}"

            return False, ""

    def redact(self, text: str) -> str:
        """Redact sensitive credentials from ``text`` using built-in and custom rules."""
        if not text:
            return text

        with self._lock:
            custom = list(self._custom_patterns)

        result = text
        for pattern, replacement in _BUILTIN_REDACTION_PATTERNS:
            result = pattern.sub(replacement, result)
        for pattern, replacement in custom:
            result = pattern.sub(replacement, result)
        return result
