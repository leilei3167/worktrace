"""Verify an offline switch between two trusted Rust portable archives in a disposable lab."""

import argparse
import asyncio
import ctypes
import hashlib
import json
import msvcrt
import os
import subprocess
import time
import zipfile
from ctypes import wintypes
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from scripts.r01_fixture import FIXTURE_DATE, seed_fixture

REPO = Path(__file__).resolve().parents[1]


def run(exe: Path, *args: str | Path) -> dict:
    result = subprocess.run([str(exe), *map(str, args)], capture_output=True, text=True, encoding="utf-8", timeout=30)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed with {result.returncode}: {result.stderr.strip()}")
    return json.loads(result.stdout)


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


async def verify_old(exe: Path, source: Path) -> None:
    async with native_client(exe, source) as client:
        status = (await client.get("/api/status")).raise_for_status().json()
        reports = (await client.get("/api/reports", params={"start_date": FIXTURE_DATE})).raise_for_status().json()
        assert status["runtime"] == "rust" and status["mode"] == "read_only" and reports["reports"]


def tree_digest(path: Path) -> dict[str, str]:
    return {file.relative_to(path).as_posix(): digest(file) for file in path.rglob("*") if file.is_file()}


def init_args(lab: Path, package: Path, data: Path) -> list[str | Path]:
    return ["--init-update-lab", lab, "--baseline-zip", package, "--expected-sha256", digest(package), "--data-copy", data]


def switch_args(lab: Path, package: Path, version: str) -> list[str | Path]:
    return ["--switch-update-lab", lab, "--candidate-zip", package, "--expected-sha256", digest(package), "--expected-version", version]


def check_baseline(lab: Path, before: dict[str, str], data: Path, database: bytes) -> None:
    assert tree_digest(lab / "slots" / "baseline") == before
    readback = lab / "readback"
    readback.mkdir()
    (readback / "worktrace.db").write_bytes(database)
    asyncio.run(verify_old(lab / "slots" / "baseline" / "payload" / "WorkTrace.exe", readback))
    assert (data / "worktrace.db").read_bytes() == database


def verify_interruption(exe: Path, lab: Path, fixture: Path, expected_version: str) -> None:
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    candidate = lab / "slots" / "candidate" / "payload" / "WorkTrace.exe"
    with subprocess.Popen([str(exe), *map(str, switch_args(lab, fixture, expected_version))]) as controller:
        child_handle = None
        try:
            deadline = time.monotonic() + 6
            while time.monotonic() < deadline and controller.poll() is None:
                handle = kernel.CreateFileW(str(lab / "state.json"), 0x80000000, 7, None, 3, 0, None)
                if handle == ctypes.c_void_p(-1).value:
                    raise ctypes.WinError(ctypes.get_last_error())
                with os.fdopen(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb") as stream:
                    state = json.load(stream)
                if state["phase"] == "testing" and state.get("probe_pid"):
                    child_handle = kernel.OpenProcess(0x100000 | 0x1000, False, state["probe_pid"])
                    if not child_handle:
                        raise ctypes.WinError(ctypes.get_last_error())
                    size = wintypes.DWORD(32768)
                    image = ctypes.create_unicode_buffer(size.value)
                    if not kernel.QueryFullProcessImageNameW(child_handle, 0, image, ctypes.byref(size)):
                        raise ctypes.WinError(ctypes.get_last_error())
                    assert Path(image.value).samefile(candidate) and kernel.WaitForSingleObject(child_handle, 0) == 258
                    break
                time.sleep(0.035)
            else:
                raise RuntimeError("The disposable controller did not start its candidate probe")

            controller.kill()
            controller.wait(timeout=5)
            assert kernel.WaitForSingleObject(child_handle, 5000) == 0
        finally:
            if controller.poll() is None:
                controller.kill()
                controller.wait(timeout=5)
            if child_handle:
                kernel.CloseHandle(child_handle)
    assert json.loads((lab / "state.json").read_bytes())["phase"] == "testing"
    state = run(exe, "--recover-update-lab", lab)
    assert (state["phase"], state["active"]) == ("rolled_back", "baseline")
    assert run(exe, "--recover-update-lab", lab) == state


def smoke(exe: Path, previous: Path, candidate: Path, expected_version: str, rustc: str) -> None:
    with TemporaryDirectory(prefix="worktrace_update_lab_smoke_") as directory:
        root = Path(directory)
        data, lab = root / "history", root / "lab"
        seed_fixture(data)
        before = (data / "worktrace.db").read_bytes()
        initial = run(exe, *init_args(lab, previous, data))
        assert (initial["phase"], initial["active"]) == ("initialized", "baseline")
        old_bytes = tree_digest(lab / "slots" / "baseline")
        committed = run(exe, *switch_args(lab, candidate, expected_version))
        assert (committed["phase"], committed["active"]) == ("committed", "candidate")
        assert json.loads((lab / "state.json").read_text(encoding="utf-8")) == committed
        assert tree_digest(lab / "slots" / "baseline") == old_bytes
        assert (data / "worktrace.db").read_bytes() == before
        assert run(exe, "--recover-update-lab", lab) == committed

        failure_lab = root / "version-failure"
        run(exe, *init_args(failure_lab, previous, data))
        failed = subprocess.run(
            [str(exe), *map(str, switch_args(failure_lab, candidate, "0.0.0-lab-mismatch"))],
            capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        assert failed.returncode and "unexpected runtime, version or mode" in failed.stderr
        restored = json.loads((failure_lab / "state.json").read_text(encoding="utf-8"))
        assert (restored["phase"], restored["active"]) == ("rolled_back", "baseline")
        check_baseline(failure_lab, old_bytes, data, before)

        changed_lab = root / "tampered-stage"
        run(exe, *init_args(changed_lab, previous, data))
        external_stage = changed_lab / "slots" / "candidate"
        run(exe, "--stage-update", candidate, "--stage-dir", external_stage, "--expected-sha256", digest(candidate))
        replaced = external_stage / "payload" / "WorkTrace.exe"
        replaced.write_bytes(b"synthetic tamper marker, deliberately not executable")
        rejected = subprocess.run([str(exe), *map(str, switch_args(changed_lab, candidate, expected_version))],
                                  capture_output=True, text=True, encoding="utf-8", timeout=25)
        assert rejected.returncode and "stage_exists" in rejected.stderr
        assert json.loads((changed_lab / "state.json").read_bytes())["active"] == "baseline"

        sleepy = root / "sleep.exe"
        subprocess.run([rustc, str(REPO / "native" / "tests" / "fixtures" / "update_lab_timeout.rs"), "-o", str(sleepy)],
                       cwd=root, check=True, timeout=30)
        fixture = root / "sleep.zip"
        with zipfile.ZipFile(fixture, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
            bundle.write(sleepy, "WorkTrace.exe")

        timeout_lab = root / "timeout"
        run(exe, *init_args(timeout_lab, previous, data))
        failed = subprocess.run([str(exe), *map(str, switch_args(timeout_lab, fixture, expected_version))],
                                capture_output=True, text=True, encoding="utf-8", timeout=25)
        assert failed.returncode and "Timed out waiting for the isolated candidate" in failed.stderr
        restored = json.loads((timeout_lab / "state.json").read_bytes())
        assert (restored["phase"], restored["active"]) == ("rolled_back", "baseline")
        check_baseline(timeout_lab, old_bytes, data, before)

        interrupted_lab = root / "interrupted"
        run(exe, *init_args(interrupted_lab, previous, data))
        verify_interruption(exe, interrupted_lab, fixture, expected_version)
        check_baseline(interrupted_lab, old_bytes, data, before)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--expected-version", default="0.1.0-alpha.1")
    parser.add_argument("--rustc", default="rustc")
    args = parser.parse_args()
    if (args.baseline is None) != (args.candidate is None):
        parser.error("--baseline and --candidate must be supplied together")
    exe = args.exe.resolve(strict=True)
    if args.baseline is not None:
        smoke(exe, args.baseline.resolve(strict=True), args.candidate.resolve(strict=True), args.expected_version, args.rustc)
    else:
        with TemporaryDirectory(prefix="worktrace_update_lab_archives_") as directory:
            root = Path(directory)
            baseline, candidate = root / "baseline.zip", root / "candidate.zip"
            for package in (baseline, candidate):
                with zipfile.ZipFile(package, "w", compression=zipfile.ZIP_DEFLATED) as bundle:
                    bundle.write(exe, "WorkTrace.exe")
                    bundle.writestr("fixture.txt", package.stem)
            smoke(exe, baseline, candidate, args.expected_version, args.rustc)
    print("Native offline update lab smoke passed.")


if __name__ == "__main__":
    main()
