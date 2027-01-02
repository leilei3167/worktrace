"""Check the native settings API on an isolated, synthetic history."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.native_probe import native_client
from scripts.r01_fixture import seed_fixture
from worktrace.config import AppConfig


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
    print("Native config defaults, isolated persistence, validation, and hard-link protection passed.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    asyncio.run(smoke(parser.parse_args().exe))


if __name__ == "__main__":
    main()
