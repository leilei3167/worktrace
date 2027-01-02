"""Probe model connectivity with no activity tables and a disposable loopback server."""

import argparse
import asyncio
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.native_probe import native_client
from scripts.r01_fixture import seed_fixture
from scripts.smoke_native_model_report import FAKE_AUTH, FAKE_MODEL, fake_model
from worktrace.config import AppConfig, save_config
from worktrace.storage.db import WorkTraceDB

ROUTE = "/api/llm/test"
PING = {"model": FAKE_MODEL, "messages": [{"role": "user", "content": "Reply with OK."}],
        "temperature": 0, "max_tokens": 5}
BROWSER = Path(__file__).resolve().parents[1] / "frontend" / "scripts" / "smoke_native_model_connectivity.mjs"


def fixture(data_dir: Path, base: str) -> AppConfig:
    data_dir.mkdir()
    with closing(sqlite3.connect(data_dir / "worktrace.db")) as db:
        # No history, reports, or app_state: this endpoint must not need any of them.
        db.execute("CREATE TABLE sentinel (value TEXT)")
        db.commit()
    return configure(data_dir, base)


def configure(data_dir: Path, base: str) -> AppConfig:
    (data_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
    settings = AppConfig()
    settings.llm.enabled = True
    settings.llm.model = FAKE_MODEL
    settings.llm.base_url = f"{base}/v1"
    settings.llm.api_key = FAKE_AUTH
    save_config(settings, data_dir)
    return settings


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_connectivity_") as directory, fake_model() as (base, calls, reply):
        data_dir = Path(directory) / "history"
        fixture(data_dir, base)
        database_path = data_dir / "worktrace.db"
        before = database_path.read_bytes()
        reply["body"] = {"choices": [{"message": {"content": "OK"}}]}
        async with native_client(exe, data_dir, "--write-copy") as client:
            response = await client.post(ROUTE)
            if response.status_code != 200:
                raise RuntimeError(f"Native model connectivity endpoint returned HTTP {response.status_code}")
            result = response.json()
        assert result == {"ok": True, "status": "connected", "model": FAKE_MODEL, "base_url": base, "reply": "OK"}
        assert calls == [("/v1/chat/completions", PING, f"Bearer {FAKE_AUTH}")]
        assert database_path.read_bytes() == before


async def guards(exe: Path) -> None:
    with (
        TemporaryDirectory(prefix="worktrace_native_connectivity_guards_") as directory,
        fake_model() as (base, calls, reply),
        fake_model() as (unexpected, unexpected_calls, _),
        patch.dict(os.environ, {"HTTP_PROXY": unexpected, "ALL_PROXY": unexpected, "NO_PROXY": ""}),
    ):
        data_dir = Path(directory) / "history"
        settings = fixture(data_dir, base)
        database_path = data_dir / "worktrace.db"
        config_path = data_dir / "config.json"
        before = database_path.read_bytes()
        async with native_client(exe, data_dir) as read_only:
            assert (await read_only.post(ROUTE)).status_code == 409
            assert not calls and not unexpected_calls
        async with native_client(exe, data_dir, "--write-copy") as client:
            settings.llm.enabled = False
            save_config(settings, data_dir)
            result = (await client.post(ROUTE)).raise_for_status().json()
            assert result["ok"] is False and result["status"] == "disabled"
            settings.llm.enabled = True
            for invalid in (base.replace("127.0.0.1", "localhost"), f"{base}/v1?secret=synthetic", base.replace("http:", "https:")):
                settings.llm.base_url = invalid
                save_config(settings, data_dir)
                resp = (await client.post(ROUTE)).raise_for_status()
                assert resp.json()["status"] == "not_configured" and invalid not in resp.text
            settings.llm.base_url = f"{base}/fixture-private-url-path"
            save_config(settings, data_dir)
            config_before = config_path.read_bytes()
            assert (await client.post(ROUTE, headers={"Origin": "http://127.0.0.1:1"})).status_code == 403
            assert (await client.post(ROUTE, headers={"Host": "fixture-refused.invalid"})).status_code == 403
            assert not calls and not unexpected_calls

            reply["body"] = {"choices": [{"message": {"content": f"fixture-private-provider-note {FAKE_AUTH}"}}]}
            changed = {"base_url": unexpected, "messages": [{"role": "user", "content": "fixture-unapproved-content"}]}
            resp = (await client.post(ROUTE, json=changed)).raise_for_status()
            assert resp.json()["ok"] is True and resp.json()["reply"] == ""
            assert all(item not in resp.text for item in (FAKE_AUTH, "fixture-private-provider-note", "fixture-private-url-path"))
            assert calls.pop() == ("/fixture-private-url-path/chat/completions", PING, f"Bearer {FAKE_AUTH}")
            for status, body, headers in (
                (307, {"diagnostic": FAKE_AUTH}, {"Location": f"{unexpected}/redirected"}),
                (401, {"error": FAKE_AUTH}, {}),
                (200, {"choices": []}, {}),
                (200, {"choices": [{"message": {"content": FAKE_AUTH * 900}}]}, {"Transfer-Encoding": "chunked"}),
            ):
                reply.update(status=status, body=body, headers=headers)
                resp = (await client.post(ROUTE)).raise_for_status()
                assert resp.json()["ok"] is False and resp.json()["status"] == "error"
                assert FAKE_AUTH not in resp.text and len(calls) == 1 and not unexpected_calls
                calls.clear()
            assert config_path.read_bytes() == config_before
        assert database_path.read_bytes() == before


async def browser_smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_connectivity_browser_") as directory, fake_model() as (base, calls, reply):
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        with closing(WorkTraceDB(data_dir / "worktrace.db")) as legacy:
            legacy.set_state("onboarding_completed", "1")
            legacy.set_state("onboarding_dismissed_banner", "1")
        configure(data_dir, base)
        reply["body"] = {"choices": [{"message": {"content": "OK"}}]}
        async with native_client(exe, data_dir, "--write-copy") as client:
            process = await asyncio.create_subprocess_exec("node", str(BROWSER), str(client.base_url), FAKE_MODEL)
            try:
                assert await asyncio.wait_for(process.wait(), 25) == 0
            finally:
                if process.returncode is None:
                    process.kill()
                    await process.wait()
        assert calls == [("/v1/chat/completions", PING, f"Bearer {FAKE_AUTH}")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    asyncio.run(smoke(exe))
    asyncio.run(guards(exe))
    if args.browser:
        asyncio.run(browser_smoke(exe))
    print("Native model connectivity used only a fixed loopback ping and left the database unchanged.")


if __name__ == "__main__":
    main()
