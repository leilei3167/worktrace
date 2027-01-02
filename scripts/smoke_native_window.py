"""Verify the experimental sampler's isolation and pause controls."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx

from scripts.r01_fixture import seed_fixture


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_window_") as directory:
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        command = (
            str(exe.resolve(strict=True)), "--headless", "--port", "0", "--data-dir", str(data_dir),
            "--capture-process", f"worktrace-{Path(directory).name}-not-installed.exe",
        )

        async def refusal(message: bytes, *, argv: tuple[str, ...] = command) -> None:
            process = await asyncio.create_subprocess_exec(
                *argv, cwd=directory, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
            )
            try:
                _, stderr = await asyncio.wait_for(process.communicate(), 5)
                if process.returncode == 0 or message not in stderr:
                    raise RuntimeError(f"Native capture did not report the expected refusal: {message!r}")
            finally:
                await stop(process)

        await refusal(b"isolated write marker")
        (data_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        await refusal(b"disabled in the legacy configuration")
        config_path = data_dir / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["collectors"]["window"]["enabled"] = True
        config_path.write_text(json.dumps(config), encoding="utf-8")

        alias = Path(directory) / "linked-copy"
        alias.mkdir()
        (alias / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        os.link(data_dir / "worktrace.db", alias / "worktrace.db")
        try:
            await refusal(b"hard-linked database", argv=(*command[:5], str(alias), *command[6:]))
        finally:
            (alias / "worktrace.db").unlink()

        process = await asyncio.create_subprocess_exec(*command, cwd=directory, stdout=asyncio.subprocess.PIPE)
        assert process.stdout is not None
        try:
            async with asyncio.timeout(10):
                ready = await process.stdout.readline()
                if not ready:
                    raise RuntimeError("Native capture exited before reporting readiness")
                await refusal(b"Cannot acquire the isolated write marker")
                address = json.loads(ready)["listening"]
                async with httpx.AsyncClient(base_url=f"http://{address}", trust_env=False) as client:
                    status = (await client.get("/api/status")).raise_for_status().json()
                    if status["mode"] != "window_capture" or not status["collectors"]["window"]["running"]:
                        raise RuntimeError("Native sampler did not start in its isolated copy")
                    paused = (await client.post("/api/control/pause", json={"minutes": 1})).raise_for_status().json()
                    if not paused["privacy_paused"] or not paused["paused_until"]:
                        raise RuntimeError("Native sampler did not pause")
                    resumed = (await client.post("/api/control/resume")).raise_for_status().json()
                    if resumed != {"privacy_paused": False, "paused_until": None}:
                        raise RuntimeError("Native sampler did not resume")
                    status = (await client.get("/api/status")).raise_for_status().json()
                    if status["collectors"]["window"]["captures_count"]:
                        raise RuntimeError("Native sampler recorded an app outside the synthetic allowlist")
        finally:
            await stop(process)


async def stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
    await process.wait()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe))
    print("Native window isolation and pause smoke passed.")


if __name__ == "__main__":
    main()
