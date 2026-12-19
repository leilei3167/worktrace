"""Unified CLI entry point for WorkTrace (--tray, --headless, --mcp-stdio)."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Sequence

import uvicorn

from worktrace.config import get_data_dir


def _has_isatty(stream: object) -> bool:
    return stream is not None and callable(getattr(stream, "isatty", None))


def _is_tty(stream: object) -> bool:
    if not _has_isatty(stream):
        return False
    try:
        return bool(stream.isatty())  # type: ignore[union-attr]
    except Exception:
        return False


def ensure_stdio_streams(data_dir: str | Path | None = None) -> None:
    """Ensure sys.stdout/sys.stderr are valid writable streams in noconsole mode.

    PyInstaller ``console=False`` and ``pythonw.exe`` set ``sys.stdout`` and
    ``sys.stderr`` to ``None``, which crashes Uvicorn's default logging
    formatter (``sys.stdout.isatty()``). Redirect missing streams to
    ``<data_dir>/logs/worktrace.log`` (falling back to ``os.devnull``) and
    configure safe stdlib logging when no TTY is attached.
    """
    resolved_dir = get_data_dir(data_dir)
    logs_dir = resolved_dir / "logs"
    log_path = logs_dir / "worktrace.log"

    needs_stdout = not _has_isatty(sys.stdout)
    needs_stderr = not _has_isatty(sys.stderr)
    stream = None

    if needs_stdout or needs_stderr:
        try:
            logs_dir.mkdir(parents=True, exist_ok=True)
            stream = open(log_path, "a", encoding="utf-8", buffering=1)
        except Exception:
            stream = open(os.devnull, "a", encoding="utf-8", buffering=1)

        if needs_stdout:
            sys.stdout = stream
        if needs_stderr:
            sys.stderr = stream

    if not (_is_tty(sys.stdout) and _is_tty(sys.stderr)):
        root_logger = logging.getLogger()
        if not root_logger.handlers:
            try:
                logs_dir.mkdir(parents=True, exist_ok=True)
                handler: logging.Handler = logging.FileHandler(
                    log_path, encoding="utf-8"
                )
            except Exception:
                handler = logging.NullHandler()
            logging.basicConfig(
                level=logging.INFO,
                format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
                handlers=[handler],
            )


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

    ensure_stdio_streams(args.data_dir)

    if args.headless:
        from worktrace.web.app import create_app

        app = create_app(data_dir=args.data_dir, start_collectors=True)
        cfg = app.state.config
        host = args.host or cfg.server.host or "127.0.0.1"
        port = int(args.port or cfg.server.port or 18765)
        if args.open_browser:
            browser_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
            _open_browser_delayed(f"http://{browser_host}:{port}/")
        uvicorn_kwargs: dict[str, Any] = {
            "host": host,
            "port": port,
            "log_level": "info",
        }
        if not (_is_tty(sys.stdout) and _is_tty(sys.stderr)):
            uvicorn_kwargs["log_config"] = None
        uvicorn.run(app, **uvicorn_kwargs)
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
