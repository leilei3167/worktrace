"""Exercise the native offline update staging command with synthetic ZIP files."""

import argparse
import hashlib
import json
import os
import stat
import subprocess
import warnings
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

PAYLOAD = b"MZ-synthetic-stage-fixture-not-an-executable"


def archive(path: Path, entries: list[tuple[str | zipfile.ZipInfo, bytes]], *, compression=zipfile.ZIP_DEFLATED) -> str:
    with zipfile.ZipFile(path, "w", compression=compression) as bundle:
        for name, data in entries:
            bundle.writestr(name, data)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stage(
    exe: Path, package: Path, digest: str, target: Path, *options: str, env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(exe), "--stage-update", str(package), "--stage-dir", str(target), "--expected-sha256", digest, *options],
        cwd=package.parent, timeout=15, capture_output=True, text=True, encoding="utf-8", env=env,
    )


def expect_failure(result: subprocess.CompletedProcess, code: str, target: Path, *, clean: bool = True) -> None:
    if not result.returncode or code not in result.stderr:
        raise RuntimeError(f"Expected {code}: got exit {result.returncode}, {result.stderr.strip()}")
    assert not result.stdout
    assert not (target / "staged.json").exists()
    if clean:
        assert not target.exists()


def verify_refusals(exe: Path, root: Path, package: Path, digest: str) -> None:
    target = root / "cannot-stage"
    expect_failure(stage(exe, package, "0" * 64, target), "digest_mismatch", target)
    expect_failure(stage(exe, package, "short", target), "invalid_sha256", target)
    for args in [
        ("--headless", "--port", "0"), ("--data-dir", str(root)), ("--port", "0"), ("--write-copy",),
        ("--capture-process", "notepad.exe"),
    ]:
        expect_failure(stage(exe, package, digest, target, *args), "cannot be used with", target)
    for arg in ("--stage-dir", "--expected-sha256"):
        malformed = subprocess.run(
            [str(exe), "--stage-update", str(package), arg, str(target) if arg == "--stage-dir" else digest],
            cwd=root, timeout=15, capture_output=True, text=True, encoding="utf-8",
        )
        expect_failure(malformed, "required arguments were not provided", target)

    already_exists = root / "existing"
    already_exists.mkdir()
    sentinel = already_exists / "sentinel"
    sentinel.write_bytes(PAYLOAD)
    expect_failure(stage(exe, package, digest, already_exists), "stage_exists", already_exists, clean=False)
    assert list(already_exists.iterdir()) == [sentinel] and sentinel.read_bytes() == PAYLOAD

    not_temp = root / "new-temp"
    not_temp.mkdir()
    isolated_env = {**os.environ, "TEMP": str(not_temp), "TMP": str(not_temp)}
    expect_failure(stage(exe, package, digest, target, env=isolated_env), "stage_path", target)
    fake_local = root / "fake-local-app-data"
    installed = fake_local / "Programs" / "WorkTrace"
    installed.mkdir(parents=True)
    victim = installed / "untouched.exe"
    victim.write_bytes(PAYLOAD)
    env = {**os.environ, "LOCALAPPDATA": str(fake_local)}
    expect_failure(stage(exe, package, digest, installed / "fresh", env=env), "stage_path", installed / "fresh")
    assert list(installed.iterdir()) == [victim] and victim.read_bytes() == PAYLOAD

    hardlink = root / "linked.zip"
    os.link(package, hardlink)
    try:
        expect_failure(stage(exe, hardlink, digest, target), "archive_path", target)
    finally:
        hardlink.unlink()
    outside = root / "outside"
    outside.mkdir()
    junction = root / "redirect"
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "New-Item -ItemType Junction -Path $env:PROBE_LINK -Target $env:PROBE_TARGET -ErrorAction Stop | Out-Null"],
        env={**os.environ, "PROBE_LINK": str(junction), "PROBE_TARGET": str(outside)},
        timeout=15, check=True, capture_output=True,
    )
    expect_failure(stage(exe, package, digest, junction / "untrusted"), "reparse_path", junction / "untrusted")
    assert list(outside.iterdir()) == []


def verify_archives(exe: Path, root: Path) -> None:
    package = root / "edge.zip"
    target = root / "cannot-stage"
    valid_entry = ("WorkTrace.exe", PAYLOAD)
    link = zipfile.ZipInfo("linked")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    special = zipfile.ZipInfo("special")
    special.create_system = 3
    special.external_attr = (stat.S_IFIFO | 0o600) << 16
    reparse = zipfile.ZipInfo("reparse")
    reparse.create_system = 0
    reparse.external_attr = 0x400
    for item in (
        "../escape.txt", "/absolute.txt", "C:/absolute.txt", "\\bad.txt", "dir/file.txt:alternate",
        "NUL.txt", "COM1.ini", "trailing.", "space ", "dir//gap.txt", "dir/./dot.txt", "worktrace.EXE",
        "WorkTrace.exe/a.txt", "doc/../a.txt", "WorkTrace.exe",
        link, special, reparse,
    ):
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Duplicate name:.*", category=UserWarning)
            digest = archive(package, [valid_entry, (item, b"synthetic")])
        expect_failure(stage(exe, package, digest, target), "unsafe_member", target)
        assert not (root / "escape.txt").exists()

    digest = archive(package, [("Readme.txt", b"synthetic")])
    expect_failure(stage(exe, package, digest, target), "missing_entry_point", target)
    digest = archive(package, [("Wrapped/WorkTrace.exe", PAYLOAD), ("different/notes.txt", b"synthetic")])
    expect_failure(stage(exe, package, digest, target), "invalid_archive", target)
    digest = archive(package, [valid_entry, ("Dir/notes.txt", b"one"), ("dir/other.txt", b"two")])
    expect_failure(stage(exe, package, digest, target), "unsafe_member", target)
    digest = archive(package, [valid_entry, *((f"notes/{i}.txt", b"") for i in range(4096))])
    expect_failure(stage(exe, package, digest, target), "size_limit", target)
    digest = archive(package, [valid_entry, *((f"tree{i}/" + "sub/" * 14 + "file", b"") for i in range(550))])
    expect_failure(stage(exe, package, digest, target), "size_limit", target)
    with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr(*valid_entry)
        block = bytes(1024 * 1024)
        with bundle.open("large.bin", "w") as body:
            for _ in range(257):
                body.write(block)
    digest = hashlib.sha256(package.read_bytes()).hexdigest()
    expect_failure(stage(exe, package, digest, target), "size_limit", target)

    with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_STORED) as bundle:
        bundle.writestr(*valid_entry)
    corrupt = package.read_bytes().replace(PAYLOAD, b"ZN" + PAYLOAD[2:], 1)
    package.write_bytes(corrupt)
    broken = stage(exe, package, hashlib.sha256(corrupt).hexdigest(), target)
    if not broken.returncode or (target / "staged.json").exists() or (target / "payload").exists():
        raise RuntimeError("A package with a damaged entry was published")

    nested = root / "nested"
    digest = archive(
        package, [("Wrapped/", b""), ("Wrapped/WorkTrace.exe", PAYLOAD), ("Wrapped/docs/", b"")],
        compression=zipfile.ZIP_STORED,
    )
    good = stage(exe, package, digest.upper(), nested)
    if good.returncode:
        raise RuntimeError(f"Could not stage the wrapped synthetic archive: {good.stderr.strip()}")
    assert (nested / "payload" / "WorkTrace.exe").read_bytes() == PAYLOAD
    assert (nested / "payload" / "docs").is_dir()
    assert json.loads(good.stdout)["archive_sha256"] == digest


def smoke(exe: Path) -> None:
    exe = exe.resolve(strict=True)
    with TemporaryDirectory(prefix="worktrace_update_stage_smoke_") as directory:
        root = Path(directory)
        package = root / "candidate.zip"
        digest = archive(package, [("WorkTrace.exe", PAYLOAD), ("docs/notes.txt", b"synthetic notes")])
        target = root / "ready"
        result = stage(exe, package, digest, target)
        if result.returncode:
            raise RuntimeError(f"Could not stage the flat synthetic archive: {result.stderr.strip()}")
        manifest = json.loads(result.stdout)
        assert manifest == json.loads((target / "staged.json").read_text(encoding="utf-8"))
        assert manifest == {
            "schema_version": 1, "state": "staged", "archive_sha256": digest, "entry_point": "payload/WorkTrace.exe",
        }
        assert (target / "payload" / "WorkTrace.exe").read_bytes() == PAYLOAD
        assert (target / "payload" / "docs" / "notes.txt").read_bytes() == b"synthetic notes"
        assert hashlib.sha256(package.read_bytes()).hexdigest() == digest
        verify_refusals(exe, root, package, digest)
        verify_archives(exe, root)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    smoke(args.exe)
    print("Native offline update staging smoke passed.")


if __name__ == "__main__":
    main()
