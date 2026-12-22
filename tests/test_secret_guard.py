from __future__ import annotations

from pathlib import Path

import pytest

from scripts.secret_guard import main, scan_repo, scan_text


@pytest.mark.unit
def test_detects_forbidden_tracked_files(tmp_path: Path) -> None:
    forbidden = [
        "config.json",
        "subdir/worktrace.db",
        "worktrace.db-wal",
        ".env",
        "certs/private.pem",
        "id_rsa",
    ]
    for rel in forbidden:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("placeholder\n", encoding="utf-8")

    findings = scan_repo(tmp_path, files=forbidden)
    flagged_paths = {f.path for f in findings if f.rule == "forbidden_file"}
    assert flagged_paths == set(forbidden)


@pytest.mark.unit
@pytest.mark.parametrize(
    "sample",
    [
        "api_key = '" + "sk-" + "liveRealToken9876543210abc'",
        "token = '" + "ghp_" + "1234567890abcdef1234567890abcdef1234'",
        "aws_key = '" + "AKIA" + "IOSFODNN7EXAMPLE'",
        "google = '" + "AIza" + "SyDummyRealLookingKey123456789012345'",
        "-----BEGIN " + "RSA PRIVATE KEY-----",
    ],
)
def test_detects_realistic_secrets_outside_tests(sample: str) -> None:
    findings = scan_text("worktrace/sample.py", sample)
    assert any(f.rule == "secret_pattern" for f in findings)


@pytest.mark.unit
@pytest.mark.parametrize(
    "fixture_token",
    [
        "sk-abcdefghijklmnopqrstuvwxyz1234",
        "sk-1234567890abcdef1234",
        "sk-secret1234567890abcdef",
        "sk-secretapikey1234567890abcd",
    ],
)
def test_allows_known_synthetic_fixtures_inside_tests(fixture_token: str) -> None:
    findings = scan_text("tests/test_example.py", f'raw = "{fixture_token}"\n')
    assert findings == []


@pytest.mark.unit
def test_flags_non_synthetic_secret_even_inside_tests() -> None:
    line = "api_key = '" + "sk-" + "liveRealToken9876543210abc'\n"
    findings = scan_text("tests/test_example.py", line)
    assert any(f.rule == "secret_pattern" for f in findings)


@pytest.mark.unit
def test_allows_inline_allow_marker() -> None:
    line = "api_key = '" + "sk-" + "liveRealToken9876543210abc'  # secret-guard: allow\n"
    findings = scan_text("worktrace/sample.py", line)
    assert findings == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "line",
    [
        "path = r'C:\\Use" + "rs\\jdoe\\Desktop\\app'",
        "path = 'C:/Use" + "rs/jdoe/work'",
        "path = '/Use" + "rs/jdoe/code'",
        "path = '/ho" + "me/jdoe/src'",
    ],
)
def test_detects_hardcoded_non_placeholder_user_home_paths(line: str) -> None:
    findings = scan_text("worktrace/sample.py", line)
    assert any(f.rule == "user_home_path" for f in findings)


@pytest.mark.unit
@pytest.mark.parametrize(
    "placeholder",
    [
        "me",
        "user",
        "alice",
        "bob",
        "dev",
        "test",
        "example",
        "yourname",
        "username",
        "runneradmin",
        "administrator",
        "default",
        "public",
        "<User>",
        "<Username>",
    ],
)
def test_allows_safe_placeholder_home_paths(placeholder: str) -> None:
    win_prefix = "C:\\Use" + "rs\\"
    posix_prefix = "/Use" + "rs/"
    win_line = f'p = "{win_prefix}{placeholder}\\projects\\app"\n'
    posix_line = f'p = "{posix_prefix}{placeholder}/code"\n'
    assert scan_text("docs/example.md", win_line) == []
    assert scan_text("docs/example.md", posix_line) == []


@pytest.mark.unit
def test_detects_dynamic_local_username_when_provided() -> None:
    findings = scan_text(
        "docs/notes.md",
        "Generated in corpuser99 workspace\n",
        local_username="corpuser99",
    )
    assert any(f.rule == "local_username" for f in findings)


@pytest.mark.unit
def test_ignores_short_or_placeholder_local_username() -> None:
    assert scan_text("docs/notes.md", "hello dev\n", local_username="dev") == []
    assert scan_text("docs/notes.md", "hello user\n", local_username="user") == []
    assert scan_text("docs/notes.md", "hello bob\n", local_username="bob") == []


@pytest.mark.unit
def test_main_returns_nonzero_on_finding_and_zero_when_clean(tmp_path: Path) -> None:
    clean = tmp_path / "clean.py"
    clean.write_text("x = 1\n", encoding="utf-8")
    assert main(["--root", str(tmp_path), "--files", "clean.py", "--no-local-user"]) == 0

    leaky = tmp_path / "leaky.py"
    leaky.write_text("token = '" + "ghp_" + "1234567890abcdef1234567890abcdef1234'\n", encoding="utf-8")
    assert main(["--root", str(tmp_path), "--files", "leaky.py", "--no-local-user"]) == 1
