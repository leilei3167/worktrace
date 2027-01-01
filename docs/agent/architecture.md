# WorkTrace Architecture Reference

## Data Pipeline

```text
worktrace/collectors/   (window, screen_content/OCR, keyboard_buffer, clipboard, feishu_local, git_file, ai_agents)
        │
        ▼
worktrace/privacy.py    (PrivacyGuard: redaction + denylist BEFORE persistence)
        │
        ▼
worktrace/storage/db.py (SQLite WAL + FTS5 + app_state watermarks + saved_reports)
        │
        ▼
worktrace/services/     (aggregator.py, llm_summarizer.py, updater.py)
        │
        ├── worktrace/web/app.py + static/   (FastAPI Console & REST API on 127.0.0.1:18765)
        ├── worktrace/mcp_server.py          (Dual transport: HTTP /mcp and --mcp-stdio)
        └── worktrace/tray.py                (Windows system tray + graceful shutdown)
```

## Critical Invariants

- **Single-EXE contract:** PyInstaller output must contain only `WorkTrace.exe` (no separate `WorkTrace-mcp.exe`). Verified by `build_exe.ps1` and `scripts/smoke_exe.py`.
- **`--mcp-stdio` stdout purity:** Logging in stdio mode goes strictly to `stderr`; `stdout` carries only JSON-RPC 2.0 frames.
- **Privacy gate first:** Raw text passes through `PrivacyGuard` before hitting SQLite or LLM prompts.
- **Manual work-card protection:** Cards with `generated_by == "manual"` are delete-only and preserved across AI regeneration and deduplication.
- **Persisted watermarks:** Adaptive LLM trigger state and scheduling watermarks live in `app_state` so restarts resume cleanly.
- **Doc & contract parity:** `mcp_server.py` tool names must match `llms.txt` and `README.md`; `pyproject.toml` version must match `worktrace/__init__.py` (`tests/test_contracts.py`).

## Web Console Build

- React + Vite source lives in `frontend/src/`; `frontend/package.json` defines `test` (vitest), `build` (tsc + vite), and `e2e` (Playwright, self-starts the preview server, Chromium by default).
- `scripts/build_ui.ps1` runs `npm ci` + `npm run build` in `frontend/` and writes `worktrace/web/static/ui/index.html` plus hashed `assets/`. Built output is gitignored; rebuild instead of committing it.
- `scripts/check.ps1`, `build_exe.ps1`, and `.github/workflows/*.yml` all build the console before tests, packaging, or release. `scripts/ui_guard.py` checks the frontend source and built output.
- `worktrace/web/app.py` serves the built console from `worktrace/web/static/ui/`; the legacy `worktrace/web/static/app.js` console is replaced by the React build.

## Progressive Split Policy for Large Files

Avoid big-bang rewrites. When a TODO requires non-trivial edits inside a large file, split only the domain slice you are touching along a clean seam:

- `worktrace/storage/db.py` (~2,500 lines): split table domains into focused helper/mixin modules when adding new storage domains while keeping `WorkTraceDB`'s public interface intact.
- `worktrace/services/llm_summarizer.py` (~1,700 lines): extract prompt builders, response parsers, or trigger scoring as pure functions for direct unit testing.
