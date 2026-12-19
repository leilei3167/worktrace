"""Auto-setup configurator for local AI MCP clients (Antigravity, Codex, Claude, Cursor)."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from worktrace.config import get_data_dir

SUPPORTED_CLIENTS = ("agy", "codex", "claude-desktop", "claude-code", "cursor")
_TOML_HEADER_RE = re.compile(r"^\s*\[([^\[\]]+)\]\s*(?:#.*)?$")


def _resolve_stdio_command(exe_path: str | Path | None) -> tuple[str, list[str]]:
    if exe_path is not None:
        return str(exe_path), ["--mcp-stdio"]
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable)), ["--mcp-stdio"]
    return str(Path(sys.executable)), ["-m", "worktrace.main", "--mcp-stdio"]


def _build_json_entry(
    transport: str,
    http_url: str,
    exe_path: str | Path | None,
    data_dir: Path,
) -> dict[str, Any]:
    if transport == "http":
        return {"type": "http", "url": http_url}
    cmd, args = _resolve_stdio_command(exe_path)
    return {
        "command": cmd,
        "args": args,
        "env": {"WORKTRACE_DATA_DIR": str(data_dir)},
    }


def _toml_str(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def _render_codex_worktrace_block(
    transport: str,
    http_url: str,
    exe_path: str | Path | None,
    data_dir: Path,
) -> str:
    if transport == "http":
        return "\n".join(
            [
                "[mcp_servers.worktrace]",
                f"url = {_toml_str(http_url)}",
            ]
        )
    cmd, args = _resolve_stdio_command(exe_path)
    args_toml = ", ".join(_toml_str(a) for a in args)
    return "\n".join(
        [
            "[mcp_servers.worktrace]",
            f"command = {_toml_str(cmd)}",
            f"args = [{args_toml}]",
            "",
            "[mcp_servers.worktrace.env]",
            f"WORKTRACE_DATA_DIR = {_toml_str(str(data_dir))}",
        ]
    )


def _merge_codex_toml(existing_text: str, block: str) -> str:
    """Replace existing [mcp_servers.worktrace] (and sub-tables) or append cleanly."""
    lines = existing_text.splitlines()
    out: list[str] = []
    skipping = False
    inserted = False

    for line in lines:
        m = _TOML_HEADER_RE.match(line)
        if m:
            section = m.group(1).strip()
            is_worktrace = section == "mcp_servers.worktrace" or section.startswith(
                "mcp_servers.worktrace."
            )
            if is_worktrace:
                if not inserted:
                    if out and out[-1].strip() != "":
                        out.append("")
                    out.append(block)
                    inserted = True
                skipping = True
                continue
            skipping = False
        if not skipping:
            out.append(line)

    if not inserted:
        while out and out[-1].strip() == "":
            out.pop()
        if out:
            out.append("")
        out.append(block)

    result = "\n".join(out)
    if result and not result.endswith("\n"):
        result += "\n"
    return result


def _client_targets(home: Path, appdata: Path) -> dict[str, dict[str, Any]]:
    return {
        "agy": {
            "path": home / ".gemini" / "antigravity" / "mcp_config.json",
            "format": "json",
            "detected": lambda p: p.exists() or p.parent.exists(),
        },
        "codex": {
            "path": home / ".codex" / "config.toml",
            "format": "toml",
            "detected": lambda p: p.exists() or p.parent.exists(),
        },
        "claude-desktop": {
            "path": appdata / "Claude" / "claude_desktop_config.json",
            "format": "json",
            "detected": lambda p: p.exists() or p.parent.exists(),
        },
        "claude-code": {
            "path": home / ".claude.json",
            "format": "json",
            "detected": lambda p: p.exists() or (home / ".claude").exists(),
        },
        "cursor": {
            "path": home / ".cursor" / "mcp.json",
            "format": "json",
            "detected": lambda p: p.exists() or p.parent.exists(),
        },
    }


def _backup_and_write(
    path: Path,
    new_text: str,
    dry_run: bool,
) -> tuple[bool, str | None]:
    """Write new_text if changed, creating a .bak backup of existing files."""
    existing_text = path.read_text(encoding="utf-8") if path.exists() else None
    if existing_text == new_text:
        return False, None

    backup_path: str | None = None
    if path.exists():
        bak = path.with_name(f"{path.name}.bak")
        backup_path = str(bak)
        if not dry_run:
            shutil.copy2(path, bak)

    if not dry_run:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(new_text, encoding="utf-8")

    return True, backup_path


def setup_mcp_clients(
    client: str = "all",
    transport: str = "http",
    http_url: str = "http://127.0.0.1:18765/mcp",
    exe_path: str | Path | None = None,
    data_dir: str | Path | None = None,
    dry_run: bool = False,
    home_dir: str | Path | None = None,
    appdata_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Configure WorkTrace MCP in one or all detected AI clients idempotently."""
    if client != "all" and client not in SUPPORTED_CLIENTS:
        raise ValueError(
            f"Unsupported client '{client}'. Expected 'all' or one of {SUPPORTED_CLIENTS}."
        )
    if transport not in ("http", "stdio"):
        raise ValueError(f"Unsupported transport '{transport}'. Expected 'http' or 'stdio'.")

    home = Path(home_dir) if home_dir is not None else Path.home()
    appdata = (
        Path(appdata_dir)
        if appdata_dir is not None
        else Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
    )
    resolved_data_dir = get_data_dir(data_dir)
    targets = _client_targets(home, appdata)

    selected = list(SUPPORTED_CLIENTS) if client == "all" else [client]
    configured: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []

    for name in selected:
        spec = targets[name]
        path: Path = spec["path"]
        fmt: str = spec["format"]

        if client == "all" and not spec["detected"](path):
            skipped.append(
                {
                    "client": name,
                    "path": str(path),
                    "reason": "not_detected",
                }
            )
            continue

        try:
            if fmt == "json":
                raw_text = path.read_text(encoding="utf-8") if path.exists() else ""
                doc: dict[str, Any] = json.loads(raw_text) if raw_text.strip() else {}
                if not isinstance(doc, dict):
                    raise ValueError(f"Expected JSON object in {path}")
                servers = doc.get("mcpServers")
                if servers is None:
                    servers = {}
                elif not isinstance(servers, dict):
                    raise ValueError(f"Expected 'mcpServers' object in {path}")
                servers["worktrace"] = _build_json_entry(
                    transport, http_url, exe_path, resolved_data_dir
                )
                doc["mcpServers"] = servers
                new_text = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
            else:
                raw_text = path.read_text(encoding="utf-8") if path.exists() else ""
                block = _render_codex_worktrace_block(
                    transport, http_url, exe_path, resolved_data_dir
                )
                new_text = _merge_codex_toml(raw_text, block)

            changed, backup_path = _backup_and_write(path, new_text, dry_run=dry_run)
            configured.append(
                {
                    "client": name,
                    "path": str(path),
                    "backup_path": backup_path,
                    "changed": changed,
                    "status": "would_update" if (dry_run and changed) else (
                        "updated" if changed else "unchanged"
                    ),
                }
            )
        except Exception as exc:
            errors.append(
                {
                    "client": name,
                    "path": str(path),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    return {
        "ok": len(errors) == 0,
        "client": client,
        "transport": transport,
        "http_url": http_url,
        "dry_run": dry_run,
        "configured": configured,
        "skipped": skipped,
        "errors": errors,
    }
