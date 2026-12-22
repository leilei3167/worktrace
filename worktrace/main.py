"""Unified CLI entry point for WorkTrace (--tray, --headless, --mcp-stdio, --setup-mcp)."""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import io
import json
import logging
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any, Sequence

import uvicorn

from worktrace.config import get_data_dir, load_config


def _reattach_stdio_pipes() -> None:
    """Reattach inherited Windows stdio pipes in console=False frozen executables.

    PyInstaller ``console=False`` builds start with ``sys.stdin``, ``sys.stdout``,
    and ``sys.stderr`` set to ``None`` even when the parent process spawns the
    executable with redirected pipes. Reattaching the underlying Win32 standard
    handles lets ``WorkTrace.exe --mcp-stdio`` speak clean JSON-RPC 2.0 over
    stdin/stdout with zero console window.
    """
    if sys.platform != "win32":
        return

    import msvcrt

    kernel32 = ctypes.windll.kernel32
    kernel32.GetStdHandle.argtypes = [ctypes.wintypes.DWORD]
    kernel32.GetStdHandle.restype = ctypes.c_void_p
    invalid_handle = ctypes.c_void_p(-1).value

    def _attach_stream(std_handle_id: int, os_flags: int, mode: str) -> Any | None:
        handle = kernel32.GetStdHandle(std_handle_id)
        if not handle or handle == invalid_handle:
            return None
        try:
            fd = msvcrt.open_osfhandle(int(handle), os_flags)
            raw = os.fdopen(fd, mode, buffering=0)
            return io.TextIOWrapper(
                raw,
                encoding="utf-8",
                line_buffering=(mode == "wb"),
                write_through=(mode == "wb"),
            )
        except OSError:
            return None

    if sys.stdin is None or not hasattr(sys.stdin, "buffer"):
        reattached_in = _attach_stream(-10, os.O_RDONLY, "rb")
        if reattached_in is not None:
            sys.stdin = reattached_in

    if sys.stdout is None or not hasattr(sys.stdout, "buffer"):
        reattached_out = _attach_stream(-11, os.O_WRONLY, "wb")
        if reattached_out is not None:
            sys.stdout = reattached_out

    if sys.stderr is None or not hasattr(sys.stderr, "buffer"):
        reattached_err = _attach_stream(-12, os.O_WRONLY, "wb")
        if reattached_err is not None:
            sys.stderr = reattached_err
        else:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")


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
    mode_group.add_argument(
        "--setup-mcp",
        action="store_true",
        help="Auto-configure WorkTrace MCP in detected local AI clients.",
    )
    parser.add_argument(
        "--client",
        default="all",
        choices=["all", "agy", "codex", "claude-desktop", "claude-code", "cursor"],
        help="Target AI client for --setup-mcp (default: all).",
    )
    parser.add_argument(
        "--transport",
        default="http",
        choices=["http", "stdio"],
        help="MCP transport for --setup-mcp (default: http).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview --setup-mcp changes without modifying any files.",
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
        _reattach_stdio_pipes()
        from worktrace.mcp_server import main as mcp_stdio_main

        mcp_stdio_main()
        return

    if args.setup_mcp:
        if sys.stdout is None or not hasattr(sys.stdout, "buffer"):
            _reattach_stdio_pipes()
        if sys.stdout is None:
            ensure_stdio_streams(args.data_dir)

        from worktrace.mcp_setup import setup_mcp_clients

        cfg = load_config(get_data_dir(args.data_dir))
        host = args.host or cfg.server.host or "127.0.0.1"
        port = int(args.port or cfg.server.port or 18765)
        http_url = f"http://{host}:{port}/mcp"
        result = setup_mcp_clients(
            client=args.client,
            transport=args.transport,
            http_url=http_url,
            data_dir=args.data_dir,
            dry_run=args.dry_run,
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return

    ensure_stdio_streams(args.data_dir)

    if args.headless:
        from worktrace.web.app import create_app

        app = create_app(data_dir=args.data_dir, start_collectors=True)
        cfg = app.state.config
        if getattr(sys, "frozen", False):
            try:
                from worktrace.services.autostart import reconcile_autostart_on_startup

                reconcile_autostart_on_startup(bool(cfg.server.auto_start))
            except Exception as exc:
                logging.getLogger("worktrace.main").warning(
                    "Auto-start startup reconcile failed: %s", exc
                )
        host = args.host or cfg.server.host or "127.0.0.1"
        port = int(args.port or cfg.server.port or 18765)
        browser_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
        if args.open_browser:
            _open_browser_delayed(f"http://{browser_host}:{port}/")
        uvicorn_kwargs: dict[str, Any] = {
            "host": host,
            "port": port,
            "log_level": "info",
        }
        if not (_is_tty(sys.stdout) and _is_tty(sys.stderr)):
            uvicorn_kwargs["log_config"] = None
        uv_config = uvicorn.Config(app, **uvicorn_kwargs)
        server = uvicorn.Server(uv_config)
        restart_args = ["--headless"]
        if args.host:
            restart_args.extend(["--host", str(args.host)])
        if args.port is not None:
            restart_args.extend(["--port", str(args.port)])
        if args.data_dir:
            restart_args.extend(["--data-dir", str(args.data_dir)])
        updater = getattr(app.state, "updater", None)
        if updater is not None:
            updater.set_shutdown_callback(lambda: setattr(server, "should_exit", True))
            updater.set_runtime_context(
                restart_args=restart_args,
                health_url=f"http://{browser_host}:{port}/api/status",
            )
        app.state.request_shutdown = lambda: setattr(server, "should_exit", True)
        server.run()
        return

    # Default to --tray when neither --headless nor --mcp-stdio is specified.
    from worktrace.tray import WorkTraceTrayApp

    tray_restart_args = ["--tray"]
    if args.host:
        tray_restart_args.extend(["--host", str(args.host)])
    if args.port is not None:
        tray_restart_args.extend(["--port", str(args.port)])
    if args.data_dir:
        tray_restart_args.extend(["--data-dir", str(args.data_dir)])
    tray_app = WorkTraceTrayApp(
        data_dir=args.data_dir,
        host=args.host,
        port=args.port,
        open_browser_on_start=args.open_browser,
        restart_args=tray_restart_args,
    )
    tray_app.run()


if __name__ == "__main__":
    main()
