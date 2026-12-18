"""Unified CLI entry point for WorkTrace (--tray, --headless, --mcp-stdio)."""

from __future__ import annotations

import argparse
import os
import threading
import time
import webbrowser
from typing import Sequence

import uvicorn


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser for WorkTrace."""
    parser = argparse.ArgumentParser(
        prog="worktrace",
        description="WorkTrace - Local Windows Work-Activity Tracker, Web Console & MCP Server",
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--tray",
        action="store_true",
        help="Run with Windows system tray icon and embedded server (default).",
    )
    mode_group.add_argument(
        "--headless",
        action="store_true",
        help="Run FastAPI Web Console, /mcp endpoint, and collectors in foreground.",
    )
    mode_group.add_argument(
        "--mcp-stdio",
        action="store_true",
        help="Run the WorkTrace MCP server over stdio (JSON-RPC 2.0).",
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Bind host override (default from config.json, typically 127.0.0.1).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind port override (default from config.json, typically 18765).",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Override WorkTrace data directory (defaults to WORKTRACE_DATA_DIR or %%LOCALAPPDATA%%\\WorkTrace).",
    )
    parser.add_argument(
        "--open-browser",
        action="store_true",
        help="Open the Web Console in the default browser after startup.",
    )
    return parser


def _open_browser_delayed(url: str, delay_sec: float = 1.0) -> None:
    def _worker() -> None:
        time.sleep(delay_sec)
        webbrowser.open(url)

    threading.Thread(target=_worker, name="OpenBrowser", daemon=True).start()


def main(argv: Sequence[str] | None = None) -> None:
    """Parse CLI arguments and launch the requested WorkTrace runtime mode."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    if args.data_dir:
        os.environ["WORKTRACE_DATA_DIR"] = str(args.data_dir)

    if args.mcp_stdio:
        from worktrace.mcp_server import main as mcp_stdio_main

        mcp_stdio_main()
        return

    if args.headless:
        from worktrace.web.app import create_app

        app = create_app(data_dir=args.data_dir, start_collectors=True)
        cfg = app.state.config
        host = args.host or cfg.server.host or "127.0.0.1"
        port = int(args.port or cfg.server.port or 18765)
        if args.open_browser:
            browser_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
            _open_browser_delayed(f"http://{browser_host}:{port}/")
        uvicorn.run(app, host=host, port=port, log_level="info")
        return

    # Default to --tray when neither --headless nor --mcp-stdio is specified.
    from worktrace.tray import WorkTraceTrayApp

    tray_app = WorkTraceTrayApp(
        data_dir=args.data_dir,
        host=args.host,
        port=args.port,
        open_browser_on_start=args.open_browser,
    )
    tray_app.run()


if __name__ == "__main__":
    main()
