from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.smoke_exe import (
    _smoke_mcp_stdio,
    get_expected_mcp_tools,
    parse_tools_from_mcp_stdout,
    verify_bundle_dir,
    verify_console,
)


@pytest.mark.unit
def test_packaged_console_requires_working_script_and_stylesheet():
    html = '<script src="/static/ui/assets/app.js"></script><link href="/static/ui/assets/main.css">'
    with pytest.raises(AssertionError):
        verify_console(html, lambda path: (200, 'body{}') if path.endswith('.css') else (404, ''))
    with pytest.raises(AssertionError):
        verify_console('<html></html>', lambda path: (200, 'ok'))
    verify_console(html, lambda path: (200, 'body{}' if path.endswith('.css') else 'main()'))


@pytest.mark.unit
def test_verify_bundle_dir_accepts_single_worktrace_exe(tmp_path: Path) -> None:
    exe = tmp_path / "WorkTrace.exe"
    exe.write_bytes(b"MZ")
    verify_bundle_dir(exe)


@pytest.mark.unit
def test_bundle_excludes_unused_video_plugin(tmp_path: Path) -> None:
    exe = tmp_path / "WorkTrace.exe"
    exe.write_bytes(b"MZ")
    plugin = tmp_path / "_internal" / "cv2" / "opencv_videoio_ffmpeg510_64.dll"
    plugin.parent.mkdir(parents=True)
    plugin.touch()
    with pytest.raises(AssertionError, match="opencv_videoio"):
        verify_bundle_dir(exe)


@pytest.mark.unit
def test_verify_bundle_dir_rejects_missing_exe(tmp_path: Path) -> None:
    with pytest.raises(AssertionError, match="WorkTrace.exe"):
        verify_bundle_dir(tmp_path / "WorkTrace.exe")


@pytest.mark.unit
def test_verify_bundle_dir_rejects_legacy_mcp_exe(tmp_path: Path) -> None:
    exe = tmp_path / "WorkTrace.exe"
    exe.write_bytes(b"MZ")
    (tmp_path / "WorkTrace-mcp.exe").write_bytes(b"MZ")
    with pytest.raises(AssertionError, match="WorkTrace-mcp.exe"):
        verify_bundle_dir(exe)


@pytest.mark.unit
def test_verify_bundle_dir_rejects_extra_exe(tmp_path: Path) -> None:
    exe = tmp_path / "WorkTrace.exe"
    exe.write_bytes(b"MZ")
    (tmp_path / "helper.exe").write_bytes(b"MZ")
    with pytest.raises(AssertionError, match="helper.exe"):
        verify_bundle_dir(exe)


@pytest.mark.unit
def test_parse_tools_from_mcp_stdout_extracts_id2_tools() -> None:
    stdout = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "WorkTrace"}}}),
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "result": {
                        "tools": [
                            {"name": "get_work_cards"},
                            {"name": "get_collector_status"},
                        ]
                    },
                }
            ),
        ]
    )
    assert parse_tools_from_mcp_stdout(stdout) == {"get_work_cards", "get_collector_status"}


@pytest.mark.unit
def test_parse_tools_from_mcp_stdout_raises_on_missing_or_malformed() -> None:
    with pytest.raises(ValueError):
        parse_tools_from_mcp_stdout('{"jsonrpc":"2.0","id":1,"result":{}}\n')
    with pytest.raises(ValueError):
        parse_tools_from_mcp_stdout("not-json-at-all\n")


def test_stdio_smoke_waits_for_handshake_before_sending_more(tmp_path: Path):
    import asyncio
    import sys
    from unittest.mock import patch

    server = tmp_path / 'server.py'
    server.write_text('''import json, sys, threading
assert json.loads(input())['method'] == 'initialize'
received = threading.Event()
def read_next():
    input()
    received.set()
threading.Thread(target=read_next, daemon=True).start()
if received.wait(0.2):
    sys.exit(2)
print(json.dumps({'jsonrpc':'2.0', 'id':1, 'result':{}}), flush=True)
assert received.wait(3)
assert json.loads(input())['method'] == 'tools/list'
print(json.dumps({'jsonrpc':'2.0', 'id':2, 'result':{'tools':[{'name':'demo'}]}}), flush=True)
''', encoding='utf-8')
    launch = asyncio.create_subprocess_exec

    async def run_fixture(*args, **kwargs):
        return await launch(sys.executable, str(server), **kwargs)

    with patch('asyncio.create_subprocess_exec', run_fixture):
        _smoke_mcp_stdio(Path(sys.executable), tmp_path, {'demo'}, timeout=5)


@pytest.mark.unit
def test_get_expected_mcp_tools_matches_registered_server(tmp_path: Path) -> None:
    tools = get_expected_mcp_tools(tmp_path)
    assert "get_work_cards" in tools
    assert "get_saved_reports" in tools
    assert "get_collector_status" in tools
    assert len(tools) >= 11
