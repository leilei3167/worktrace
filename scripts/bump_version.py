"""Single-source-of-truth version checker and bumper for WorkTrace."""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$")
_PYPROJECT_VER_RE = re.compile(r'^(\s*version\s*=\s*")([^"]+)(")', re.MULTILINE)
_INIT_VER_RE = re.compile(r'^(__version__\s*=\s*")([^"]+)(")', re.MULTILINE)


def _normalize_version(raw: str) -> str:
    cleaned = (raw or "").strip()
    if cleaned.startswith("v"):
        cleaned = cleaned[1:]
    if not _SEMVER_RE.match(cleaned):
        raise ValueError(f"Invalid semantic version: {raw!r} (expected X.Y.Z)")
    return cleaned


def read_versions(root: Path) -> dict[str, str]:
    """Read declared package versions from pyproject.toml and worktrace/__init__.py."""
    pyproject_path = root / "pyproject.toml"
    init_path = root / "worktrace" / "__init__.py"

    with pyproject_path.open("rb") as fh:
        data = tomllib.load(fh)
    pyproject_ver = str(data.get("project", {}).get("version", "")).strip()

    init_text = init_path.read_text(encoding="utf-8")
    init_match = _INIT_VER_RE.search(init_text)
    init_ver = init_match.group(2).strip() if init_match else ""

    return {
        "pyproject.toml": pyproject_ver,
        "worktrace/__init__.py": init_ver,
    }


def check_versions(root: Path, expected_tag: str | None = None) -> tuple[bool, list[str]]:
    """Verify all version declarations match (and optionally match a git tag)."""
    versions = read_versions(root)
    errors: list[str] = []

    py_ver = versions["pyproject.toml"]
    init_ver = versions["worktrace/__init__.py"]

    if not py_ver:
        errors.append("pyproject.toml is missing [project].version")
    if not init_ver:
        errors.append("worktrace/__init__.py is missing __version__")
    if py_ver and init_ver and py_ver != init_ver:
        errors.append(
            f"Version mismatch: pyproject.toml={py_ver!r} != worktrace/__init__.py={init_ver!r}"
        )

    if expected_tag is not None:
        try:
            normalized_tag = _normalize_version(expected_tag)
        except ValueError as exc:
            errors.append(str(exc))
        else:
            if py_ver and py_ver != normalized_tag:
                errors.append(
                    f"Tag mismatch: tag {expected_tag!r} ({normalized_tag}) != pyproject.toml {py_ver!r}"
                )
            if init_ver and init_ver != normalized_tag:
                errors.append(
                    f"Tag mismatch: tag {expected_tag!r} ({normalized_tag}) != worktrace/__init__.py {init_ver!r}"
                )

    return (len(errors) == 0), errors


def bump_version(root: Path, new_version: str) -> str:
    """Atomically update version in pyproject.toml and worktrace/__init__.py."""
    normalized = _normalize_version(new_version)

    pyproject_path = root / "pyproject.toml"
    init_path = root / "worktrace" / "__init__.py"

    pyproject_text = pyproject_path.read_text(encoding="utf-8")
    init_text = init_path.read_text(encoding="utf-8")

    new_pyproject, py_count = _PYPROJECT_VER_RE.subn(rf"\g<1>{normalized}\g<3>", pyproject_text, count=1)
    if py_count != 1:
        raise ValueError("Could not locate [project].version line in pyproject.toml")

    new_init, init_count = _INIT_VER_RE.subn(rf"\g<1>{normalized}\g<3>", init_text, count=1)
    if init_count != 1:
        raise ValueError("Could not locate __version__ line in worktrace/__init__.py")

    pyproject_path.write_text(new_pyproject, encoding="utf-8")
    init_path.write_text(new_init, encoding="utf-8")
    return normalized


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check or bump WorkTrace version consistently.")
    parser.add_argument("version", nargs="?", help="New semantic version (e.g. 0.3.0 or v0.3.0)")
    parser.add_argument("--check", action="store_true", help="Verify version consistency without editing files")
    parser.add_argument("--tag", default=None, help="Verify versions match the given git tag (e.g. v0.2.2)")
    parser.add_argument("--root", type=Path, default=Path("."), help="Repository root directory")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    if args.check or not args.version:
        ok, errors = check_versions(root, expected_tag=args.tag)
        if not ok:
            for err in errors:
                print(f"bump_version: {err}", file=sys.stderr)
            return 1
        ver = read_versions(root)["pyproject.toml"]
        print(f"bump_version: ok (version={ver})")
        return 0

    try:
        updated = bump_version(root, args.version)
    except ValueError as exc:
        print(f"bump_version: {exc}", file=sys.stderr)
        return 1
    print(f"bump_version: updated pyproject.toml and worktrace/__init__.py to {updated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
