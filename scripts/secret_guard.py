"""Privacy and secret leak scanner for WorkTrace."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ALLOW_MARKER = "secret-guard: allow"

FORBIDDEN_EXACT_NAMES = frozenset(
    {
        "config.json",
        ".env",
        "id_rsa",
        "id_ed25519",
    }
)
FORBIDDEN_SUFFIXES = (
    ".db",
    ".db-wal",
    ".db-shm",
    ".sqlite",
    ".sqlite3",
    ".pem",
    ".key",
    ".pfx",
)

PLACEHOLDER_USERS = frozenset(
    {
        "me",
        "user",
        "alice",
        "bob",
        "dev",
        "demo",
        "test",
        "example",
        "yourname",
        "username",
        "runneradmin",
        "administrator",
        "default",
        "public",
        "<user>",
        "<username>",
    }
)

KNOWN_TEST_SECRET_FIXTURES = frozenset(
    {
        "sk-abcdefghijklmnopqrstuvwxyz1234",
        "sk-1234567890abcdef",
        "sk-1234567890abcdef1234",
        "sk-1234567890abcdef1234567890abcdef",
        "sk-secret1234567890abcdef",
        "sk-secretapikey1234567890abcd",
        "sk-proj-abcdefghijklmnop1234",
        "sk-proj-abc1234567890XYZ123456",
        "AKIAIOSFODNN7EXAMPLE",
    }
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_like_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{30,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b")),
    ("private_key_header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
)

_HOME_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[\\/]+Users[\\/]+|(?<![A-Za-z0-9_])/(?:Users|home)/)([^\\/\s\"'`<>]+|<[^>]+>)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    detail: str

    def format(self) -> str:
        loc = f"{self.path}:{self.line}" if self.line > 0 else self.path
        return f"[{self.rule}] {loc} — {self.detail}"


def _normalize_rel(rel_path: str) -> str:
    norm = rel_path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _is_test_path(rel_path: str) -> bool:
    norm = _normalize_rel(rel_path)
    return norm.startswith("tests/") or "/tests/" in norm


def _is_forbidden_file(rel_path: str) -> bool:
    norm = rel_path.replace("\\", "/")
    name = norm.rsplit("/", 1)[-1].lower()
    if name in FORBIDDEN_EXACT_NAMES:
        return True
    if name.startswith(".env.") and name != ".env.example":
        return True
    return name.endswith(FORBIDDEN_SUFFIXES)


def _normalize_local_username(local_username: str | None) -> str | None:
    if not local_username:
        return None
    cleaned = local_username.strip()
    if len(cleaned) < 4:
        return None
    if cleaned.lower() in PLACEHOLDER_USERS:
        return None
    return cleaned


def scan_text(path: str, text: str, local_username: str | None = None) -> list[Finding]:
    """Scan file contents for secrets, non-placeholder home paths, and dynamic local username."""
    findings: list[Finding] = []
    in_tests = _is_test_path(path)
    checked_user = _normalize_local_username(local_username)
    user_re = (
        re.compile(rf"(?<![A-Za-z0-9_]){re.escape(checked_user)}(?![A-Za-z0-9_])", re.IGNORECASE)
        if checked_user
        else None
    )

    for line_no, line in enumerate(text.splitlines(), start=1):
        if ALLOW_MARKER in line:
            continue

        for label, pattern in _SECRET_PATTERNS:
            for match in pattern.finditer(line):
                token = match.group(0)
                if in_tests and token in KNOWN_TEST_SECRET_FIXTURES:
                    continue
                findings.append(Finding(path=path, line=line_no, rule="secret_pattern", detail=f"matched {label}"))

        for match in _HOME_PATH_RE.finditer(line):
            user_seg = match.group(1).strip()
            if user_seg.lower() in PLACEHOLDER_USERS:
                continue
            if user_seg.startswith("<") and user_seg.endswith(">"):
                continue
            findings.append(
                Finding(
                    path=path,
                    line=line_no,
                    rule="user_home_path",
                    detail=f"hardcoded user home path segment '{user_seg}'",
                )
            )

        if user_re and user_re.search(line):
            findings.append(
                Finding(
                    path=path,
                    line=line_no,
                    rule="local_username",
                    detail="matched current local username",
                )
            )

    return findings


def _list_tracked_files(root: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=root,
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git ls-files failed in {root}: {proc.stderr.decode('utf-8', errors='replace')}")
    raw = proc.stdout.decode("utf-8", errors="replace")
    return list(dict.fromkeys(entry for entry in raw.split("\0") if entry))


def scan_repo(
    root: Path,
    files: list[str] | None = None,
    local_username: str | None = None,
) -> list[Finding]:
    """Scan repository files for forbidden tracked files and sensitive content."""
    target_files = files if files is not None else _list_tracked_files(root)
    findings: list[Finding] = []
    self_norm = "scripts/secret_guard.py"

    for rel in target_files:
        norm = _normalize_rel(rel)
        if _is_forbidden_file(norm):
            findings.append(Finding(path=rel, line=0, rule="forbidden_file", detail="forbidden tracked file"))
            continue

        file_path = root / rel
        if not file_path.is_file():
            continue

        if norm == self_norm:
            continue

        try:
            data = file_path.read_bytes()
        except OSError:
            continue

        if b"\x00" in data[:8192]:
            continue

        text = data.decode("utf-8", errors="ignore")
        findings.extend(scan_text(rel, text, local_username=local_username))

    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan repository for secrets, local paths, and forbidden files.")
    parser.add_argument("--root", type=Path, default=Path("."), help="Repository root directory")
    parser.add_argument("--files", nargs="*", default=None, help="Explicit relative file paths to scan")
    parser.add_argument("--no-local-user", action="store_true", help="Disable current-user environment check")
    args = parser.parse_args(argv)

    local_user = None
    if not args.no_local_user:
        local_user = os.environ.get("USERNAME") or os.environ.get("USER")

    findings = scan_repo(args.root.resolve(), files=args.files, local_username=local_user)
    if findings:
        print(f"secret_guard: found {len(findings)} issue(s):", file=sys.stderr)
        for item in findings:
            print(f"  - {item.format()}", file=sys.stderr)
        return 1

    print("secret_guard: clean (0 findings).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
