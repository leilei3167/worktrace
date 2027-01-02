"""Exercise an on-demand pass of the configured Git watcher without scanning other repositories."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from scripts.r01_fixture import seed_fixture
from scripts.smoke_native_git_import import create_repo, git
from scripts.smoke_native_git_watch import wait_for_count


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_sync_") as directory:
        root = Path(directory)
        data, repo = root / "isolated data", root / "isolated repo"
        seed_fixture(data)
        create_repo(repo, "Original synthetic commit")
        database = data / "worktrace.db"
        before = database.read_bytes()
        async with native_client(exe, data) as client:
            result = await client.post("/api/control/sync")
            assert result.status_code == 409, f"Sync must require the isolated write copy: {result.status_code}"
        assert database.read_bytes() == before and not (data / "memories").exists()

        path = data / "config.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        config["collectors"]["git_commits"].update(enabled=True, author_filter="Synthetic Author")
        path.write_text(json.dumps(config), encoding="utf-8")
        (data / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        async with native_client(exe, data, "--write-copy", "--watch-git", str(repo)) as client:
            await wait_for_count(client, 1)
            git(repo, "commit", "--allow-empty", "-m", "Requested sync synthetic commit")
            async def sync(targets: list[str]) -> dict:
                return (await client.post("/api/control/sync", json={"targets": targets})).raise_for_status().json()

            ignored = await sync(["ai_agents"])
            assert ignored["ok"] and ignored["targets"] == [] and ignored["results"] == {}
            (await client.post("/api/control/pause", json={"minutes": 1})).raise_for_status()
            paused = await sync(["git_commits"])
            assert paused["results"]["git_commits"] == {
                "ok": True, "paused": True, "repos_scanned": 0, "commits_inserted": 0,
            }
            (await client.post("/api/control/resume", json={})).raise_for_status()
            result = await sync(["all"])
            assert result["ok"] and result["targets"] == ["git_commits"]
            assert result["results"]["git_commits"] == {"ok": True, "repos_scanned": 1, "commits_inserted": 1}
            assert Path(result["memory_path"]).resolve().parent.samefile(data / "memories")
            repeated = await sync(["git_commits"])
            assert repeated["results"]["git_commits"]["commits_inserted"] == 0
            hits = (await client.get("/api/search", params={"q": "Requested sync synthetic commit"})).raise_for_status().json()
            assert hits["count"] == 1
    print("Native on-demand sync respected pause, updated the isolated Git index, and deduplicated repeats.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe))
