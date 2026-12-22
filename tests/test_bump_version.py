from __future__ import annotations

from pathlib import Path

import pytest

from scripts.bump_version import bump_version, check_versions, main, read_versions


def _seed_repo(root: Path, pyproject_ver: str = "0.2.2", init_ver: str = "0.2.2") -> None:
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "worktrace"\nversion = "{pyproject_ver}"\nrequires-python = ">=3.12"\n',
        encoding="utf-8",
    )
    pkg = root / "worktrace"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text(
        f'"""WorkTrace package."""\n\n__version__ = "{init_ver}"\n',
        encoding="utf-8",
    )


@pytest.mark.unit
def test_read_and_check_matching_versions(tmp_path: Path) -> None:
    _seed_repo(tmp_path, "0.2.2", "0.2.2")
    versions = read_versions(tmp_path)
    assert versions == {"pyproject.toml": "0.2.2", "worktrace/__init__.py": "0.2.2"}

    ok, errors = check_versions(tmp_path)
    assert ok is True
    assert errors == []

    ok_tag, tag_errors = check_versions(tmp_path, expected_tag="v0.2.2")
    assert ok_tag is True
    assert tag_errors == []


@pytest.mark.unit
def test_check_detects_pyproject_init_mismatch(tmp_path: Path) -> None:
    _seed_repo(tmp_path, "0.2.2", "0.2.3")
    ok, errors = check_versions(tmp_path)
    assert ok is False
    assert errors


@pytest.mark.unit
def test_check_detects_tag_mismatch(tmp_path: Path) -> None:
    _seed_repo(tmp_path, "0.2.2", "0.2.2")
    ok, errors = check_versions(tmp_path, expected_tag="v0.3.0")
    assert ok is False
    assert any("v0.3.0" in e or "0.3.0" in e for e in errors)


@pytest.mark.unit
def test_bump_version_updates_both_files_preserving_unrelated_lines(tmp_path: Path) -> None:
    _seed_repo(tmp_path, "0.2.2", "0.2.2")
    result = bump_version(tmp_path, "v0.3.0")
    assert result == "0.3.0"

    pyproject_text = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    init_text = (tmp_path / "worktrace" / "__init__.py").read_text(encoding="utf-8")
    assert 'name = "worktrace"' in pyproject_text
    assert 'requires-python = ">=3.12"' in pyproject_text
    assert 'version = "0.3.0"' in pyproject_text
    assert '"""WorkTrace package."""' in init_text
    assert '__version__ = "0.3.0"' in init_text


@pytest.mark.unit
@pytest.mark.parametrize("bad_version", ["0.2", "abc", "1.2.3.4", ""])
def test_bump_version_rejects_invalid_semver_without_modifying_files(tmp_path: Path, bad_version: str) -> None:
    _seed_repo(tmp_path, "0.2.2", "0.2.2")
    before_py = (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    before_init = (tmp_path / "worktrace" / "__init__.py").read_text(encoding="utf-8")

    with pytest.raises(ValueError):
        bump_version(tmp_path, bad_version)

    assert (tmp_path / "pyproject.toml").read_text(encoding="utf-8") == before_py
    assert (tmp_path / "worktrace" / "__init__.py").read_text(encoding="utf-8") == before_init


@pytest.mark.unit
def test_cli_check_and_bump(tmp_path: Path) -> None:
    _seed_repo(tmp_path, "0.2.2", "0.2.2")
    assert main(["--check", "--root", str(tmp_path)]) == 0
    assert main(["--check", "--tag", "v0.2.2", "--root", str(tmp_path)]) == 0
    assert main(["--check", "--tag", "v0.2.3", "--root", str(tmp_path)]) == 1
    assert main(["0.3.0", "--root", str(tmp_path)]) == 0
    assert main(["--check", "--tag", "v0.3.0", "--root", str(tmp_path)]) == 0
