# WorkTrace Agent Guidelines

Local-first, privacy-guarded Windows work-activity tracker & dual-transport MCP server (single `WorkTrace.exe`).

## Environment & Hard Boundaries

- **Shell:** Windows PowerShell 5.1 — chain commands with `;` and check `$LASTEXITCODE` (never `&&` or `||`). When ExecutionPolicy blocks `.ps1` scripts, invoke via `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\check.ps1`.
- **Python:** Use `.venv\Scripts\python.exe` (Python 3.12). Editable install with `pip install -e ".[dev]"`.
- **Node:** Use Node.js 24 (`npm.cmd`). The React console lives in `frontend/` and builds to `worktrace/web/static/ui/` via `.\scripts\build_ui.ps1` (`npm ci` + `npm run build`). Built output is gitignored; never commit it.
- **User data isolation:** Keep `%LOCALAPPDATA%\WorkTrace\` untouched. Tests and smoke runs always pass `tmp_path` or `WORKTRACE_DATA_DIR`.
- **Privacy / zero secrets:** Never commit real usernames, local workspace paths, API keys, `.env`, `config.json`, or `*.db*`. Enforced by `scripts/secret_guard.py`.
- **Single source of truth:** Version lives in `pyproject.toml` and `worktrace/__init__.py` (keep synced with `scripts/bump_version.py`). MCP tool list is verified against `llms.txt` and `README.md` by `tests/test_contracts.py`.

## TDD & Engineering Workflow

1. **Branch & Auto-Merge PR:** Work on short-lived branches (`feat/...`, `fix/...`, `chore/...`), pass `check.ps1`, push and open a PR (`gh pr create`), then auto-merge with `gh pr merge --auto --squash --delete-branch` (or squash-merge once `quality-and-guard`, `test`, and `package-smoke` are all green) and sync local `master` (`git checkout master; git pull --ff-only`). Do not block waiting for manual PR approval; report verified functional results after merge.
2. **Red → Green TDD (vertical slices):**
   - Agree on the public seam before writing tests.
   - Write **one** failing behavioral test through the public interface (confirm Red).
   - Write only enough code to pass that test (confirm Green).
   - Repeat one vertical slice at a time. Never write implementation first and backfill shallow tests.
3. **Refactor for testability first:** When a module couples core logic to Win32, clocks, globals, or network I/O without a clean seam, first extract a pure seam or inject dependencies **without changing behavior** (all existing tests stay green), then run the TDD loop for the new feature.
4. **Regression durability:** Preserve existing behavioral tests unchanged when adding features. Every release must keep prior features' tests green.
5. **Domain-named tests:** Name new test files by domain (`tests/test_<domain>.py`), never by version (`tests/test_v0XX_*.py`).

## Completion Gate

- Run `.\scripts\check.ps1` and require exit code `0` (runs version check, secret guard, `ruff check`, React console build, `npm test` in `frontend/`, `python scripts/ui_guard.py`, full `pytest`, and `npm run e2e` in `frontend/`).
- Use `.\scripts\check.ps1 -Fast` only for rapid iteration (`-m "not e2e"` and skips the Playwright e2e run). Always run full `.\scripts\check.ps1` before finishing.
- Local e2e tests need Playwright Chromium once: `cd frontend; npx playwright install chromium`.
- When changing packaging, `worktrace.spec`, `tray.py`, `mcp_server.py`, or entrypoints, also build to a staging dir (`.\build_exe.ps1 -DistDir dist_stage -WorkDir build_stage`), run `.venv\Scripts\python.exe scripts\smoke_exe.py --exe dist_stage\WorkTrace\WorkTrace.exe --port 18799`, and delete the staging dirs. `build_exe.ps1` rebuilds the React console before packaging unless `-SkipUiBuild` is passed, and always checks that `worktrace\web\static\ui\index.html` exists.

## Reference Docs (Load Only When Relevant)

- Modifying collectors, storage, aggregator, LLM, Web API, or MCP → [docs/agent/architecture.md](docs/agent/architecture.md)
- Designing seams, TDD cycles, mocks, or testability refactors → [docs/agent/testing.md](docs/agent/testing.md)
- Bumping versions, cutting a GitHub Release, upgrading local `WorkTrace.exe`, or writing a handoff → [docs/agent/release-and-deploy.md](docs/agent/release-and-deploy.md)
