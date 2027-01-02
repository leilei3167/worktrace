"""Probe the source console and MCP server over an isolated loopback socket."""

import asyncio
import json
import os
import re
import socket
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import uvicorn

from worktrace.web.app import create_app


def _event_data(response: httpx.Response) -> list[dict[str, Any]]:
    if response.headers["content-type"].split(";", 1)[0] != "text/event-stream":
        raise ValueError("Expected a server-sent event stream")
    events = []
    data: list[str] = []
    for line in response.text.splitlines():
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            events.append(json.loads("\n".join(data)))
            data.clear()
    if data:
        raise ValueError("Unterminated server-sent event")
    return events


async def probe_mcp_http(client: httpx.AsyncClient, day: str) -> dict[str, Any]:
    tools, reports = await probe_mcp_http_tool(client, "get_saved_reports", {
        "start_date": day, "end_date": day, "report_type": "daily", "source": "manual",
    })
    return {"tools": tools, "reports": reports}


async def probe_mcp_http_tool(
    client: httpx.AsyncClient, tool: str, arguments: dict[str, Any],
) -> tuple[list[str], dict[str, Any]]:
    headers = {"Accept": "application/json, text/event-stream"}

    async def request(request_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        response = (await client.post("/mcp/", json=payload, headers=headers)).raise_for_status()
        if method == "initialize":
            headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
        if response.headers["content-type"].split(";", 1)[0] == "application/json":
            message = response.json()
        else:
            message = next((item for item in _event_data(response) if item.get("id") == request_id), {})
        if message.get("jsonrpc") != "2.0" or message.get("id") != request_id or "result" not in message:
            raise ValueError(f"Invalid MCP {method} response")
        return message["result"]

    hello = await request(1, "initialize", {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "worktrace-r01", "version": "1"},
    })
    headers["MCP-Protocol-Version"] = hello["protocolVersion"]
    try:
        initialized = await client.post(
            "/mcp/", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=headers,
        )
        if initialized.status_code != 202:
            raise ValueError("MCP initialized notification was rejected")
        tools = await request(2, "tools/list", {})
        result = await request(3, "tools/call", {
            "name": tool,
            "arguments": arguments,
        })
        content = result.get("content", [])
        if result.get("isError") or len(content) != 1 or content[0].get("type") != "text":
            raise ValueError(f"MCP {tool} did not return a text result")
        return sorted(item["name"] for item in tools["tools"]), json.loads(content[0]["text"])
    finally:
        (await client.delete("/mcp/", headers=headers)).raise_for_status()


async def _probe_rest(client: httpx.AsyncClient, day: str, search_term: str) -> dict[str, Any]:
    page = (await client.get("/")).raise_for_status().text
    assets = re.findall(r'(?:src|href)="(/static/ui/assets/[\w.-]+)"', page)
    if not {".css", ".js"}.issubset({Path(asset).suffix for asset in assets}):
        raise ValueError("Console HTML is missing a script or stylesheet")
    for asset in assets:
        content = (await client.get(asset)).raise_for_status().text.strip()
        if not content or content.startswith("<"):
            raise ValueError("Invalid console asset")

    dates = {"start_date": day, "end_date": day}
    dashboard = (await client.get("/api/dashboard", params={"date": day})).raise_for_status().json()
    search = (await client.get("/api/search", params={
        **dates, "q": search_term, "sources": "screen_ocr",
    })).raise_for_status().json()
    reports = (await client.get("/api/reports", params=dates)).raise_for_status().json()
    stream = (await client.post("/api/report/generate-llm-stream", json={
        "date": day, "report_type": "daily", "save_prompt": False,
    })).raise_for_status()

    return {
        "console": {"assets_verified": True},
        "dashboard": {
            "date": dashboard["date"],
            "summary": {key: dashboard["summary"][key] for key in ("total_active_sec", "total_afk_sec", "top_apps")},
            "work_cards": [
                {key: card[key] for key in ("id", "title", "generated_by")} for card in dashboard["work_cards"]
            ],
        },
        "search": search,
        "reports": {
            "count": reports["count"],
            "reports": [
                {key: row[key] for key in (
                    "id", "report_type", "report_date", "start_date", "end_date", "source", "style", "model", "markdown",
                )} for row in reports["reports"]
            ],
        },
        "report_stream": _event_data(stream),
    }


async def probe_source_http(
    data_dir: Path, *, day: str, search_term: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        # The MCP factory reads the environment while the explicit app path is being resolved.
        with patch.dict(os.environ, {"WORKTRACE_DATA_DIR": str(data_dir.resolve())}):
            app = create_app(data_dir=data_dir, start_collectors=False)
        if app.state.config.llm.enabled:
            app.state.db.close()
            raise ValueError("The source HTTP probe requires a disabled LLM")
        server = uvicorn.Server(uvicorn.Config(
            app, lifespan="on", ws="none", log_config=None, access_log=False, timeout_graceful_shutdown=3,
        ))
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(20):
                while not server.started:
                    if task.done():
                        await task
                        raise RuntimeError("Source HTTP probe failed to start")
                    await asyncio.sleep(0.01)
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
                    return await _probe_rest(client, day, search_term), await probe_mcp_http(client, day)
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(task, timeout=5)
            finally:
                app.state.db.close()
