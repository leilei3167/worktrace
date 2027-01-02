"""Verify read-only MCP setup snippets served by a native candidate."""

import argparse
import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from scripts.native_probe import native_client
from scripts.r01_fixture import seed_fixture
from worktrace.config import AppConfig
from worktrace.web.app import _build_mcp_snippets

BROWSER = Path(__file__).resolve().parents[1] / "frontend" / "scripts" / "smoke_native_mcp_snippets.mjs"
SYNTHETIC_CREDENTIAL = "synthetic-redaction-canary-for-mcp"


def fetch_snippets(base_url: str) -> dict:
    with httpx.Client(base_url=base_url, trust_env=False) as client:
        response = client.get("/api/mcp-snippets")
        if response.status_code != 200:
            raise RuntimeError(f"Native MCP snippets returned HTTP {response.status_code}")
        assert SYNTHETIC_CREDENTIAL not in response.text
        for dry_run in (True, False):
            rejected = client.post("/api/mcp/auto-setup", json={"client": "all", "transport": "http", "dry_run": dry_run})
            assert rejected.status_code == 409
        assert client.post("/api/mcp/auto-setup", content=b"unsupported body").status_code == 409
        return response.json()


async def smoke(exe: Path, *, browser: bool) -> None:
    with TemporaryDirectory(prefix="worktrace_native_mcp_snippets_") as directory:
        data_dir = Path(directory) / "isolated history"
        seed_fixture(data_dir)
        config_path = data_dir / "config.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        config["server"].update(host="0.0.0.0", port=1)
        config["feishu_openapi"].update(app_id=SYNTHETIC_CREDENTIAL, app_secret=SYNTHETIC_CREDENTIAL)
        config_path.write_text(json.dumps(config), encoding="utf-8")
        original = {path.name: path.read_bytes() for path in (config_path, data_dir / "worktrace.db")}
        async with native_client(exe, data_dir) as client:
            base_url = str(client.base_url)
            snippets = await asyncio.to_thread(fetch_snippets, base_url)
            url = str(client.base_url.join("/mcp"))
            expected_config = AppConfig()
            expected_config.server.port = client.base_url.port
            expected = _build_mcp_snippets(expected_config, data_dir)
            assert snippets.keys() == expected.keys() | {"auto_setup_available"}
            assert snippets["auto_setup_available"] is False
            assert snippets["http_url"] == expected["http_url"] == url, (snippets["http_url"], expected["http_url"], url)
            assert snippets["lark_mcp"] == expected["lark_mcp"]
            assert snippets["clients"].keys() == expected["clients"].keys()
            for key, entry in snippets["clients"].items():
                legacy = expected["clients"][key]
                assert entry.keys() == legacy.keys()
                assert entry["label"] == legacy["label"] and entry["streamable_http"] == legacy["streamable_http"]
                config = entry["stdio"]["mcpServers"]["worktrace"]
                assert config.keys() == {"command", "args", "env"}
                assert Path(config["command"]).samefile(exe)
                assert config["args"][:2] == ["--mcp-stdio", "--data-dir"] and len(config["args"]) == 3
                assert Path(config["args"][2]).samefile(data_dir)
                assert set(config["env"]) == {"WORKTRACE_DATA_DIR"}
                assert Path(config["env"]["WORKTRACE_DATA_DIR"]).samefile(data_dir)
                assert snippets["stdio_command"] == f'"{config["command"]}" --mcp-stdio --data-dir "{config["args"][2]}"'

            stdio = snippets["clients"]["agy"]["stdio"]["mcpServers"]["worktrace"]
            local = StdioServerParameters(**stdio, cwd=data_dir)
            async with asyncio.timeout(20), stdio_client(local) as (read, write), ClientSession(read, write) as session:
                await session.initialize()
                assert any(tool.name == "get_saved_reports" for tool in (await session.list_tools()).tools)

            if browser:
                process = await asyncio.create_subprocess_exec("node", str(BROWSER), base_url)
                try:
                    if await asyncio.wait_for(process.wait(), 40) != 0:
                        raise RuntimeError("Chromium did not display the isolated native MCP configuration")
                finally:
                    if process.returncode is None:
                        process.kill()
                        await process.wait()
        assert all((data_dir / name).read_bytes() == contents for name, contents in original.items())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--browser", action="store_true")
    args = parser.parse_args()
    asyncio.run(smoke(args.exe.resolve(strict=True), browser=args.browser))
    print("Native read-only MCP snippets smoke passed.")


if __name__ == "__main__":
    main()
