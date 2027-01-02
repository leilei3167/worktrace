"""Smoke-test one isolated native tray in an interactive Windows session."""

import argparse
import asyncio
import ctypes
import json
import os
from ctypes import wintypes
from pathlib import Path
from subprocess import CREATE_NO_WINDOW
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import httpx

from scripts.r01_fixture import FIXTURE_DATE, seed_fixture

WINDOW_CLASS = "WorkTraceRustIsolatedTray"
WINDOW_TITLE = "WorkTrace Rust (Isolated)"
WM_COMMAND = 0x0111
EXIT_COMMAND = 102


def own_window(pid: int) -> tuple[ctypes.WinDLL, int]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    hwnd = None
    while hwnd := user32.FindWindowExW(None, hwnd, WINDOW_CLASS, WINDOW_TITLE):
        owner = wintypes.DWORD()
        if user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner)) and owner.value == pid:
            return user32, hwnd
    raise RuntimeError("Could not find the candidate's isolated tray window")


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_tray_") as directory:
        root = Path(directory)
        data_dir = root / "history"
        seed_fixture(data_dir)
        paths = [data_dir / name for name in ("worktrace.db", "config.json")]
        before = [path.read_bytes() for path in paths]
        # Test the installed-data refusal with a fake installation, not the user's directory.
        fake_local = root / "local-app-data"
        fake_data = fake_local / "WorkTrace"
        fake_data.mkdir(parents=True)
        env = {**os.environ, "LOCALAPPDATA": str(fake_local), "WORKTRACE_DATA_DIR": str(data_dir)}
        command = [str(exe.resolve(strict=True)), "--tray", "--port", "0", "--data-dir"]
        denied = await asyncio.create_subprocess_exec(
            *command, str(fake_data), cwd=root, env=env, creationflags=CREATE_NO_WINDOW,
            stderr=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        )
        try:
            _, stderr = await asyncio.wait_for(denied.communicate(), 10)
            if denied.returncode == 0 or b"installed data directory" not in stderr:
                raise RuntimeError("The candidate did not refuse a simulated installed data directory")
        finally:
            if denied.returncode is None:
                denied.kill()
                await denied.wait()

        candidate = await asyncio.create_subprocess_exec(
            *command, str(data_dir), cwd=root, env=env, creationflags=CREATE_NO_WINDOW,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        assert candidate.stdout is not None and candidate.stderr is not None
        try:
            async with asyncio.timeout(20):
                line = await candidate.stdout.readline()
                if not line:
                    raise RuntimeError(f"Tray did not reach readiness: {await candidate.stderr.read()!r}")
                ready = json.loads(line)
                url = urlsplit(f"http://{ready['listening']}")
                assert url.hostname == "127.0.0.1" and url.port and ready["mode"] == "tray"
                own_window(candidate.pid)
                async with httpx.AsyncClient(base_url=url.geturl(), trust_env=False) as client:
                    status = (await client.get("/api/status")).raise_for_status().json()
                    assert (status["runtime"], status["mode"], status["report_edits"]) == ("rust", "read_only", False)
                    assert (await client.post("/api/reports", json={})).status_code == 409
                    assert (await client.get("/api/status", headers={"Host": "external.example.invalid"})).status_code == 403
                    assert (await client.get("/api/status", headers={"Origin": "https://external.example.invalid"})).status_code == 403
                    assert "/static/ui/assets/" in (await client.get("/")).raise_for_status().text
                    timeline = (await client.get("/api/timeline", params={"date": FIXTURE_DATE})).raise_for_status().json()
                    assert timeline["date"] == FIXTURE_DATE and timeline["items"]

                user32, hwnd = own_window(candidate.pid)
                if not user32.PostMessageW(hwnd, WM_COMMAND, EXIT_COMMAND, 0):
                    raise ctypes.WinError(ctypes.get_last_error())
                assert await candidate.wait() == 0
                try:
                    connection = await asyncio.open_connection(url.hostname, url.port)
                except OSError:
                    pass
                else:
                    _, writer = connection
                    writer.close()
                    await writer.wait_closed()
                    raise RuntimeError("The isolated HTTP listener remained open after tray exit")
        finally:
            if candidate.returncode is None:
                candidate.kill()
                await candidate.wait()
        assert [path.read_bytes() for path in paths] == before
        assert not list(fake_data.iterdir())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe))
    print("Native isolated tray smoke passed.")


if __name__ == "__main__":
    main()
