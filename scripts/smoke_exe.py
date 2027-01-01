"""Shared smoke-test harness for packaged WorkTrace.exe bundles."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def verify_bundle_dir(exe_path: Path) -> None:
    """Assert the bundle directory contains only the single WorkTrace.exe executable."""
    if not exe_path.is_file() or exe_path.name != "WorkTrace.exe":
        raise AssertionError(f"Expected WorkTrace.exe at {exe_path}")
    plugins = (exe_path.parent / "_internal" / "cv2").glob("opencv_videoio_ffmpeg*.dll")
    for plugin in plugins:
        raise AssertionError(f"Unexpected video plugin: {plugin.name}")
    exe_files = sorted(p.name for p in exe_path.parent.glob("*.exe") if p.is_file())
    if "WorkTrace-mcp.exe" in exe_files:
        raise AssertionError(f"Legacy WorkTrace-mcp.exe found in {exe_path.parent}: {exe_files}")
    if exe_files != ["WorkTrace.exe"]:
        raise AssertionError(
            f"Bundle directory {exe_path.parent} must contain only WorkTrace.exe, got: {exe_files}"
        )


def parse_tools_from_mcp_stdout(stdout: str) -> set[str]:
    """Parse newline-delimited JSON-RPC stdout and return tool names from the id==2 response."""
    if not stdout.strip():
        raise ValueError("Empty stdout from --mcp-stdio")
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid JSON in --mcp-stdio response") from exc
        if isinstance(msg, dict) and msg.get("id") == 2:
            result = msg.get("result")
            if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
                raise ValueError(f"Malformed tools/list result in id==2 response: {msg!r}")
            return {str(tool["name"]) for tool in result["tools"] if isinstance(tool, dict) and "name" in tool}
    raise ValueError("Did not find JSON-RPC response with id==2 in --mcp-stdio output")


def get_expected_mcp_tools(tmp_dir: Path) -> set[str]:
    """Inspect the live create_mcp_server factory so smoke checks never drift from mcp_server.py."""
    prev_data_dir = os.environ.get("WORKTRACE_DATA_DIR")
    os.environ["WORKTRACE_DATA_DIR"] = str(tmp_dir)
    try:
        from worktrace.config import AppConfig
        from worktrace.mcp_server import create_mcp_server
        from worktrace.storage.db import WorkTraceDB

        db = WorkTraceDB(tmp_dir / "expected_tools.db")
        server = create_mcp_server(db=db, config=AppConfig())

        async def _list() -> set[str]:
            tools = await server.list_tools()
            return {t.name for t in tools}

        return asyncio.run(_list())
    finally:
        if prev_data_dir is None:
            os.environ.pop("WORKTRACE_DATA_DIR", None)
        else:
            os.environ["WORKTRACE_DATA_DIR"] = prev_data_dir


def _smoke_mcp_stdio(exe_path: Path, data_dir: Path, expected_tools: set[str], timeout: float) -> None:
    reqs = (
        "\n".join(
            [
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2024-11-05",
                            "capabilities": {},
                            "clientInfo": {"name": "smoke-exe", "version": "1.0"},
                        },
                    }
                ),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            ]
        )
        + "\n"
    )
    env = os.environ.copy()
    env["WORKTRACE_DATA_DIR"] = str(data_dir)
    async def exchange() -> str:
        proc = await asyncio.create_subprocess_exec(
            str(exe_path), "--mcp-stdio", env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        assert proc.stdin is not None

        async def response(request_id: int) -> str:
            assert proc.stdout is not None
            while line := await proc.stdout.readline():
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise AssertionError("Non-JSON output from --mcp-stdio") from exc
                if msg.get("id") == request_id:
                    if "result" not in msg:
                        raise AssertionError(f"MCP request {request_id} failed")
                    return line.decode("utf-8")
            raise AssertionError(f"MCP closed before response {request_id}")

        try:
            async with asyncio.timeout(timeout):
                initialize, remaining = reqs.split("\n", 1)
                proc.stdin.write((initialize + "\n").encode())
                await response(1)
                proc.stdin.write(remaining.encode())
                tools = await response(2)
                proc.stdin.close()
                if await proc.wait() != 0:
                    raise AssertionError(f"--mcp-stdio exited {proc.returncode}")
                return tools
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    actual_tools = parse_tools_from_mcp_stdout(asyncio.run(exchange()))
    if actual_tools != expected_tools:
        missing = sorted(expected_tools - actual_tools)
        extra = sorted(actual_tools - expected_tools)
        raise AssertionError(f"--mcp-stdio tool mismatch: missing={missing}, extra={extra}")
    print(f"smoke_exe: --mcp-stdio OK ({len(actual_tools)} tools verified).")


def _http_get(url: str, timeout: float = 3.0) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", errors="replace")


def _http_post_mcp_initialize(url: str, timeout: float = 5.0) -> int:
    payload = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "smoke-exe-http", "version": "1.0"},
            },
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp.read(256)
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def verify_console(html: str, fetch) -> None:
    assets = re.findall(r'(?:src|href)="(/static/ui/assets/[\w.-]+)"', html)
    if not {'.css', '.js'}.issubset({Path(path).suffix for path in assets}):
        raise AssertionError('Console is missing a script or stylesheet')
    for path in assets:
        code, content = fetch(path)
        if code != 200 or not content.strip() or content.lstrip().startswith('<'):
            raise AssertionError(f'Invalid console asset: {path}')


def _smoke_tray_http(
    exe_path: Path,
    data_dir: Path,
    port: int,
    timeout: float,
    expected_version: str | None,
) -> None:
    env = os.environ.copy()
    env["WORKTRACE_NO_BROWSER"] = "1"
    env["WORKTRACE_DATA_DIR"] = str(data_dir)
    proc = subprocess.Popen(
        [str(exe_path), "--tray", "--port", str(port), "--data-dir", str(data_dir)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        status_url = f"http://127.0.0.1:{port}/api/status"
        deadline = time.monotonic() + timeout
        status_body = ""
        while time.monotonic() < deadline:
            exit_code = proc.poll()
            if exit_code is not None:
                raise AssertionError(f"WorkTrace.exe --tray exited prematurely with code {exit_code}")
            try:
                code, body = _http_get(status_url, timeout=2.0)
                if code == 200:
                    status_body = body
                    break
            except (urllib.error.URLError, TimeoutError, OSError):
                time.sleep(0.3)

        if not status_body:
            raise AssertionError(f"/api/status did not return HTTP 200 within {timeout}s")

        payload: dict[str, Any] = json.loads(status_body)
        for key in ("collectors", "db_stats", "version"):
            if key not in payload:
                raise AssertionError(f"/api/status missing required field {key!r}: {payload!r}")

        if expected_version:
            norm_expected = expected_version.lstrip("v")
            if str(payload["version"]) != norm_expected:
                raise AssertionError(
                    f"/api/status version mismatch: expected {norm_expected!r}, got {payload['version']!r}"
                )

        root_code, html = _http_get(f"http://127.0.0.1:{port}/", timeout=5.0)
        if root_code != 200:
            raise AssertionError(f"GET / returned HTTP {root_code}")

        verify_console(html, lambda path: _http_get(f"http://127.0.0.1:{port}{path}"))
        mcp_code = _http_post_mcp_initialize(f"http://127.0.0.1:{port}/mcp", timeout=5.0)
        if mcp_code in (404, 500, 502, 503):
            raise AssertionError(f"POST /mcp returned unexpected HTTP {mcp_code}")

        print(
            f"smoke_exe: --tray HTTP OK (version={payload['version']}, root={root_code}, mcp={mcp_code})."
        )
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5.0)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smoke-test a packaged WorkTrace.exe bundle.")
    parser.add_argument("--exe", type=Path, required=True, help="Path to WorkTrace.exe")
    parser.add_argument("--port", type=int, default=18999, help="Isolated localhost port for --tray test")
    parser.add_argument("--timeout", type=float, default=25.0, help="Startup timeout in seconds")
    parser.add_argument("--expected-version", default=None, help="Expected version string (optional)")
    args = parser.parse_args(argv)

    exe_path = args.exe.resolve()
    verify_bundle_dir(exe_path)

    expected_ver = args.expected_version
    if expected_ver is None:
        from worktrace import __version__

        expected_ver = __version__

    temp_root = Path(tempfile.mkdtemp(prefix="worktrace_smoke_"))
    try:
        expected_tools = get_expected_mcp_tools(temp_root / "expected")
        _smoke_mcp_stdio(exe_path, temp_root / "stdio", expected_tools, timeout=max(args.timeout, 30.0))
        _smoke_tray_http(
            exe_path,
            temp_root / "tray",
            port=args.port,
            timeout=args.timeout,
            expected_version=expected_ver,
        )
    except Exception as exc:
        print(f"smoke_exe: FAILED — {exc}", file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)

    print("smoke_exe: ALL CHECKS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
