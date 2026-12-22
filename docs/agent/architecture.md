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

## Progressive Split Policy for Large Files

Avoid big-bang rewrites. When a TODO requires non-trivial edits inside a large file, split only the domain slice you are touching along a clean seam:

- `worktrace/web/static/app.js` (~3,100 lines): gradually extract cohesive browser-native ES modules under `worktrace/web/static/js/` without introducing a build bundler.
- `worktrace/storage/db.py` (~2,500 lines): split table domains into focused helper/mixin modules when adding new storage domains while keeping `WorkTraceDB`'s public interface intact.
- `worktrace/services/llm_summarizer.py` (~1,700 lines): extract prompt builders, response parsers, or trigger scoring as pure functions for direct unit testing.
