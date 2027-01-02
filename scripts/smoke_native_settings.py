"""Check the native settings API on an isolated, synthetic history."""

import argparse
import asyncio
import json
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

        partial = {"llm": {"model": "synthetic-local"}, "future_settings": {"revision": 7}}
        config_path.write_text(json.dumps(partial), encoding="utf-8")
        original = config_path.read_bytes()
        async with native_client(exe, data_dir) as client:
            actual = (await client.get("/api/config")).raise_for_status().json()
            expected = AppConfig.model_validate(partial).model_dump() | {"future_settings": partial["future_settings"]}
            if actual != expected or config_path.read_bytes() != original:
                raise RuntimeError("Native config read lost saved values or rewrote the input")
    print("Native config reading matches legacy defaults and preserves unknown fields.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    asyncio.run(smoke(parser.parse_args().exe))


if __name__ == "__main__":
    main()
