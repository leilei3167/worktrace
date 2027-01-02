"""Check the native settings API on an isolated, synthetic history."""

import argparse
import asyncio
import json
import os
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from scripts.r01_fixture import seed_fixture
from worktrace.config import AppConfig
from worktrace.storage.db import WorkTraceDB


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_settings_") as directory:
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        config_path = data_dir / "config.json"
        config_path.unlink()
        async with native_client(exe, data_dir) as client:
            response = await client.get("/api/config")
            if response.status_code != 200:
                raise RuntimeError(f"Native config read returned HTTP {response.status_code}")
            if response.json() != AppConfig().model_dump() or config_path.exists():
                raise RuntimeError("Native config defaults differ from Python or created a file")

        partial = {
            "collectors": {"ai_agents": {"custom_sources": [{"id": "synthetic"}]}},
            "llm": {"model": "synthetic-local"},
            "future_settings": {"revision": 7},
        }
        config_path.write_text(json.dumps(partial), encoding="utf-8")
        original = config_path.read_bytes()
        async with native_client(exe, data_dir) as client:
            actual = (await client.get("/api/config")).raise_for_status().json()
            expected = AppConfig.model_validate(partial).model_dump() | {"future_settings": partial["future_settings"]}
            if actual != expected or config_path.read_bytes() != original:
                raise RuntimeError("Native config read lost saved values or rewrote the input")
            response = await client.put("/api/config", json={"llm": {"model": "unsaved"}})
            if response.status_code != 409 or config_path.read_bytes() != original:
                raise RuntimeError(f"Native config write did not require a lease (HTTP {response.status_code})")

        (data_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        update = {"llm": {"report_prompt": "Synthetic template"}, "server": {"auto_start": True}}
        async with native_client(exe, data_dir, "--write-copy") as client:
            result = (await client.put("/api/config", json=update)).raise_for_status().json()
            saved = (await client.get("/api/config")).raise_for_status().json()
            if saved != result["config"] or not result["ok"] or result["applied"]:
                raise RuntimeError("Native config write did not distinguish persistence from activation")
            if result["autostart"] != {"applied": False, "changed": True, "enabled": True}:
                raise RuntimeError("Native config did not report requested autostart without applying it")
            if (
                saved["future_settings"] != partial["future_settings"]
                or saved["llm"]["model"] != "synthetic-local"
                or saved["llm"]["report_prompt"] != "Synthetic template"
                or not saved["server"]["auto_start"]
            ):
                raise RuntimeError("Native config write lost fields or did not save the requested patch")
            after_save = config_path.read_bytes()
            if (await client.put("/api/config", json={"collectors": []})).status_code != 422:
                raise RuntimeError("Native config write accepted an invalid section")
            if (await client.put("/api/config", json={"privacy": {"redaction_rules": [{}]}})).status_code != 422:
                raise RuntimeError("Native config write accepted a rule without a name and pattern")
            if config_path.read_bytes() != after_save:
                raise RuntimeError("Native config rejected a patch after mutating the file")

        outside = Path(directory) / "outside.json"
        outside.write_bytes(b"{}")
        config_path.unlink()
        os.link(outside, config_path)
        async with native_client(exe, data_dir, "--write-copy") as client:
            response = await client.put("/api/config", json={"llm": {"model": "blocked"}})
            if response.status_code != 409 or outside.read_bytes() != b"{}":
                raise RuntimeError("Native config write accepted a linked file")
        config_path.unlink()
        async with native_client(exe, data_dir, "--write-copy") as client:
            response = (await client.put("/api/config", json=update)).raise_for_status().json()
            with config_path.open(encoding="utf-8") as saved:
                if AppConfig.model_validate(json.load(saved)).model_dump() != response["config"]:
                    raise RuntimeError("The native-created configuration was not readable by the legacy model")
    print("Native config defaults, isolated persistence, validation, and hard-link protection passed.")

    with TemporaryDirectory(prefix="worktrace_native_onboarding_") as directory:
        data_dir = Path(directory) / "history"
        seed_fixture(data_dir)
        with closing(WorkTraceDB(data_dir / "worktrace.db")) as legacy:
            legacy.set_state("onboarding_skipped", "1")
        async with native_client(exe, data_dir) as client:
            state = (await client.get("/api/onboarding")).raise_for_status().json()
            if state != {
                "completed": False, "skipped": True, "banner_dismissed": False,
                "llm_configured": False, "should_show_wizard": False, "show_llm_banner": False,
            }:
                raise RuntimeError("Read-only native onboarding did not preserve legacy state")
            if (await client.post("/api/onboarding", json={"completed": True})).status_code != 409:
                raise RuntimeError("Native onboarding writes did not require a lease")
        (data_dir / ".worktrace-native-copy").write_bytes(b"worktrace-native-isolated-copy-v1\n")
        async with native_client(exe, data_dir, "--write-copy") as client:
            state = (await client.get("/api/onboarding")).raise_for_status().json()
            if not state["show_llm_banner"] or state["should_show_wizard"]:
                raise RuntimeError("Native onboarding incorrectly displayed the wizard after a legacy skip")
            malformed = {"completed": {}, "skipped": False}
            if (await client.post("/api/onboarding", json=malformed)).status_code != 422:
                raise RuntimeError("Native onboarding accepted an invalid state update")
            update = {"completed": True, "skipped": False, "banner_dismissed": True}
            state = (await client.post("/api/onboarding", json=update)).raise_for_status().json()
            if state != update | {"llm_configured": False, "should_show_wizard": False, "show_llm_banner": False}:
                raise RuntimeError("Native onboarding write returned stale state")
        with closing(WorkTraceDB(data_dir / "worktrace.db")) as legacy:
            for key, expected in (("completed", "1"), ("skipped", "0"), ("dismissed_banner", "1")):
                if legacy.get_state(f"onboarding_{key}") != expected:
                    raise RuntimeError("Legacy database reader could not see the native onboarding update")
    print("Native onboarding reads and writes the legacy SQLite state on an isolated copy.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    asyncio.run(smoke(parser.parse_args().exe))


if __name__ == "__main__":
    main()
