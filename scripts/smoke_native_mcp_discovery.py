"""Verify native MCP initialization, tools and prompts against the legacy client contract."""

import argparse
import asyncio
import os
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from scripts.native_probe import native_client
from scripts.r01_fixture import seed_fixture


async def catalog(session: ClientSession) -> tuple:
    info = (await session.initialize()).model_dump(by_alias=True, exclude_none=True)
    tools = (await session.list_tools()).tools
    prompts = (await session.list_prompts()).prompts
    assert info["serverInfo"]["name"] == "WorkTrace"
    assert {"tools", "prompts"} <= info["capabilities"].keys()
    return info.get("instructions"), sorted(item.name for item in tools), sorted(item.name for item in prompts)


async def stdio(command: list[str], directory: Path) -> tuple:
    parameters = StdioServerParameters(
        command=command[0], args=[*command[1:], "--mcp-stdio", "--data-dir", str(directory)], cwd=directory,
        env={"PYTHONPATH": str(Path(__file__).resolve().parents[1]), "WORKTRACE_DATA_DIR": str(directory), "WORKTRACE_DISABLE_HOST_AI_AUTODISCOVER": "1"},
    )
    async with stdio_client(parameters) as (read, write), ClientSession(read, write) as session:
        return await catalog(session)


async def smoke(native: Path, legacy_exe: Path | None) -> None:
    legacy = [str(legacy_exe.resolve(strict=True))] if legacy_exe else [sys.executable, "-m", "worktrace.main"]
    native = native.resolve(strict=True)
    with TemporaryDirectory(prefix="worktrace_native_mcp_discovery_") as directory:
        reference, copy = (Path(directory) / name for name in ("legacy", "native"))
        seed_fixture(reference)
        shutil.copytree(reference, copy)
        expected = await stdio(legacy, reference)
        assert expected[0] and len(expected[1]) == 11 and expected[2] == ["daily_report", "weekly_report"]
        actual_stdio = await stdio([str(native)], copy)
        if actual_stdio != expected:
            raise RuntimeError("Native stdio MCP initializer or discovered tools/prompts differ from legacy")
        async with native_client(native, copy) as client:
            url = str(client.base_url.join("mcp/"))
            with patch.dict(os.environ, {"NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                async with streamable_http_client(url) as (read, write, *_), ClientSession(read, write) as session:
                    if await catalog(session) != expected:
                        raise RuntimeError("Native HTTP MCP initializer or discovered tools/prompts differ from legacy")
    print("Native MCP initializer and all legacy tools and prompts match over both transports.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--legacy-exe", type=Path)
    args = parser.parse_args()
    asyncio.run(smoke(args.exe, args.legacy_exe))
