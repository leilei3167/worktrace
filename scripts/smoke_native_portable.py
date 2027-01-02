"""Exercise the Windows portable archive without an installation or user data."""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import tempfile
from pathlib import Path
from zipfile import ZipFile


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def verify(exe: Path, directory: Path) -> None:
    archive = directory / "WorkTrace portable candidate.zip"
    command = [
        "powershell.exe",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(Path(__file__).with_name("package_native.ps1")),
        "-Exe",
        str(exe),
        "-OutputZip",
        str(archive),
    ]
    result = subprocess.run(command, capture_output=True, timeout=30, check=False)
    if result.returncode != 0:
        detail = result.stderr.decode(errors="replace").strip()
        raise RuntimeError(f"Packaging failed with exit code {result.returncode}: {detail}")

    unpacked = directory / "unpacked portable candidate"
    with ZipFile(archive) as source:
        if sorted(source.namelist()) != ["LICENSE", "README.md", "WorkTrace.exe"]:
            raise RuntimeError("Portable archive did not contain exactly the documented files")
        source.extractall(unpacked)
    if digest(unpacked / "WorkTrace.exe") != digest(exe):
        raise RuntimeError("The unpacked native executable did not match the built executable")
    version = subprocess.run(
        [str(unpacked / "WorkTrace.exe"), "--version"],
        cwd=unpacked,
        capture_output=True,
        timeout=10,
        check=True,
    )
    if not version.stdout.startswith(b"WorkTrace "):
        raise RuntimeError("The unpacked executable did not report a WorkTrace version")

    before = digest(archive)
    repeated = subprocess.run(command, capture_output=True, timeout=30, check=False)
    if repeated.returncode == 0 or digest(archive) != before:
        raise RuntimeError("Packaging did not preserve an existing output archive")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    options = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="worktrace-native-portable-") as root:
        verify(options.exe.resolve(strict=True), Path(root))
    print("Native portable archive contents, unpacked executable, and no-overwrite gate passed.")


if __name__ == "__main__":
    main()
