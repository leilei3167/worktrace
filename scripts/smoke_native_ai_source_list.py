"""Compare the native settings tool catalog without reading any configured source directory."""

import argparse
import asyncio
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

from scripts.native_probe import native_client
from scripts.r01_fixture import seed_fixture
from worktrace.config import CustomAgentSourceConfig, load_config, save_config
from worktrace.storage.db import WorkTraceDB
from worktrace.web.app import create_app


async def smoke(exe: Path) -> None:
    with TemporaryDirectory(prefix="worktrace_native_ai_source_list_") as temporary:
        root = Path(temporary) / "history"
        seed_fixture(root)
        config = load_config(root)
        settings = config.collectors.ai_agents
        settings.codex = False
        settings.auto_discover_exclude = ["ignored-demo-tool"]
        settings.custom_sources = [
            CustomAgentSourceConfig(name="Custom Source ___", root_path="not-a-real-source", enabled=False),
            CustomAgentSourceConfig(id="custom source", name="Latest duplicate", root_path="another-unused-root", parser="jsonl"),
        ]
        save_config(config, root)
        file = root / "worktrace.db"
        with closing(WorkTraceDB(file)) as db:
            for tool in ("extra-zeta", "extra-alpha", "codex"):
                db.upsert_ai_session(tool, f"synthetic-{tool}")
        env = {"WORKTRACE_DATA_DIR": str(root), "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1"}
        with patch.dict("os.environ", env):
            app = create_app(data_dir=root, start_collectors=False)
            try:
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", trust_env=False) as legacy:
                    expected = (await legacy.get("/api/ai-sources/tools")).raise_for_status().json()
            finally:
                app.state.db.close()
        before = file.read_bytes()
        text = (root / "config.json").read_bytes()
        async with native_client(exe, root) as client:
            actual = (await client.get("/api/ai-sources/tools")).raise_for_status().json()
            assert actual == expected
            assert actual["discovered"] == [] and not actual["auto_discover"]
            assert [row["id"] for row in actual["tools"][-2:]] == ["extra-alpha", "extra-zeta"]
        assert file.read_bytes() == before and (root / "config.json").read_bytes() == text
    print("Native AI source catalog matches legacy configuration and historical tools without discovery.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    arguments = parser.parse_args()
    asyncio.run(smoke(arguments.exe))
