"""Dedicated PyInstaller entrypoint for WorkTrace-mcp.exe (stdio MCP server)."""

from __future__ import annotations

from worktrace.mcp_server import main

if __name__ == "__main__":
    main()
