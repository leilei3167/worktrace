"""Verify the native background Git collector against a disposable repository."""

import argparse
import asyncio
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from scripts.native_probe import native_client
from scripts.smoke_native_git_import import assert_refused, contents, create_repo, fixture_git_environment, git
from worktrace.storage.db import WorkTraceDB


async def wait_for_count(client, expected: int) -> dict:
    async with asyncio.timeout(15):
        while True:
            status = (await client.get("/api/status")).raise_for_status().json()
            collector = status["collectors"].get("git_commits")
            if collector and collector["last_run_at"] and collector["commits_inserted"] == expected:
                return status
            if collector and collector["last_error"]:
                raise RuntimeError(collector["last_error"])
            await asyncio.sleep(0.05)


def refuse(exe: Path, data: Path, reason: bytes, *args: str) -> None:
    result = subprocess.run(
        [str(exe.resolve(strict=True)), "--data-dir", str(data), *args],
        cwd=data.parent, capture_output=True, timeout=15, env=fixture_git_environment(),
    )
    assert_refused(result, reason)


async def mcp_status(client) -> dict:
    url = str(client.base_url.join("/mcp/"))
    async with asyncio.timeout(10), streamable_http_client(url) as (read, write, *_), ClientSession(read, write) as session:
        await session.initialize()
        result = await session.call_tool("get_collector_status", {})
        return json.loads(result.content[0].text)["collectors"]


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_git_watch_") as directory:
        root = Path(directory)
        repo, other, data = (root / name for name in ("fixture git", "unselected git", "isolated data"))
        create_repo(repo, "Synthetic observed ref-42")
        git(repo, "commit", "--allow-empty", "--author=Other Author <other@example.test>", "-m", "Excluded author")
        create_repo(other, "Unselected repository")
        WorkTraceDB(data / "worktrace.db").close()
        settings = {
            "watched_dirs": [str(other)],
            "collectors": {"git_commits": {
                "enabled": True, "author_filter": "Synthetic Author", "poll_interval_min": 1,
                "auto_discover_common_dirs": True,
            }},
            "privacy": {"redaction_rules": [{"name": "fixture-ref", "pattern": "ref-[0-9]+"}]},
        }
        config = data / "config.json"
        config.write_text(json.dumps(settings), encoding="utf-8")
        headless = ("--headless", "--port", "0")
        watch = ("--watch-git", str(repo))
        refuse(exe, data, b"--headless", "--write-copy", *watch)
        refuse(exe, data, b"--write-copy", *headless, *watch)
        refuse(exe, data, b"isolated write marker", *headless, "--write-copy", *watch)
        (data / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        config.write_text('{"collectors":{"git_commits":{"enabled":false}}}', encoding="utf-8")
        refuse(exe, data, b"Git capture is disabled", *headless, "--write-copy", "--watch-git", str(root))
        config.write_text('{"collectors":{"git_commits":{"enabled":true}}}', encoding="utf-8")
        refuse(exe, data, b"author_filter explicitly", *headless, "--write-copy", "--watch-git", str(root))
        config.write_text(json.dumps(settings), encoding="utf-8")
        original_config = config.read_bytes()

        async with native_client(exe, data) as client:
            assert (await client.get("/api/status")).json()["collectors"] == {}
            assert (await client.post("/api/control/pause", json={})).status_code == 409
        assert contents(data) == ([], [])

        async with native_client(exe, data, "--write-copy", *watch) as client:
            status = await wait_for_count(client, 1)
            assert status["mode"] == "git_capture" and status["privacy_paused"] is False
            collector = status["collectors"]["git_commits"]
            assert collector["poll_interval_sec"] == 60 and collector["running"] and collector["enabled"]
            assert (await client.put("/api/config", json={"server": {"auto_start": True}})).status_code == 409
            paused = (await client.post("/api/control/pause", json={"minutes": 1})).raise_for_status().json()
            assert paused["privacy_paused"] and paused["paused_until"]
            assert (await client.get("/api/status")).json()["privacy_paused"]
            tools = await mcp_status(client)
            assert tools["privacy_paused"] and tools["collectors"]["git_commits"]["commits_inserted"] == 1
            assert (await client.post("/api/control/resume")).raise_for_status().json()["privacy_paused"] is False
        commits, index = contents(data)
        assert len(commits) == len(index) == 1
        assert commits[0][-2] == "Synthetic observed [REDACTED]"
        assert config.read_bytes() == original_config

        async with native_client(exe, data, "--write-copy", *watch) as client:
            await wait_for_count(client, 0)
        assert contents(data) == (commits, index)

        git(repo, "commit", "--allow-empty", "-m", "Second selected commit")
        async with native_client(exe, data, "--write-copy", *watch) as client:
            await wait_for_count(client, 1)
        observed, observed_index = contents(data)
        assert observed[:1] == commits and len(observed) == len(observed_index) == 2
        assert observed[1][-2] == "Second selected commit"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe))
    print("Native background Git smoke passed.")


if __name__ == "__main__":
    main()
