# WorkTrace Testing & TDD Playbook

## The Red → Green Loop

1. **Pick and confirm the seam.** State which public interface is under test, what it catches, and what it misses.
2. **Red:** Write **one** failing behavioral test against that seam. Run pytest and confirm it fails for the expected reason.
3. **Green:** Write minimal production code to pass that single test. Run pytest and confirm it passes.
4. **Repeat vertically.** Add the next behavior slice only after the previous slice is green.
5. **Refactor separately.** Once green, improve clarity or structure only while keeping all tests green.

## Refactor-for-Testability Protocol

If a feature touches code coupled to Win32 APIs, `datetime.now()`, global singletons, or live HTTP calls:
1. Confirm existing tests covering that area are green.
2. Introduce dependency injection (e.g., `clock=`, `config_provider=`, fake adapter) or extract a pure function **without changing behavior**.
3. Re-run the existing suite to prove zero behavior change.
4. Now start the Red → Green TDD loop for the new feature at the clean seam.

## Public Seams Map

| Area | Public Seam | Notes |
| --- | --- | --- |
| Pure domain rules | Pure functions (e.g. `secret_guard.scan_text`, `bump_version.check_versions`, date/interval math) | Mark `@pytest.mark.unit`; no OS/IO side effects. |
| Collectors | Collector class methods with injected `db`, `privacy`, and faked Win32/window providers | Never depend on real desktop focus in tests. |
| Storage | `WorkTraceDB(tmp_path / "test.db")` | Always isolate in `tmp_path`. |
| Aggregation & LLM | `WorkAggregator(db, data_dir=tmp_path)`, `LLMSummarizer` with mocked HTTP client | Verify behavior on realistic recorded payloads. |
| Web Console API | FastAPI `TestClient(create_app(...))` | Test status codes, response shapes, and persistence. |
| MCP Server | `create_mcp_server(db=db, config=..., config_provider=...)` | Verify `list_tools()`, tool outputs, and prompt priority. |
| Cross-artifact contracts | `tests/test_contracts.py` | Version parity, MCP docs parity, static assets, JS syntax, secret guard. |
| Packaged EXE | `scripts/smoke_exe.py` | Single-exe bundle check, `--mcp-stdio`, `--tray` HTTP `/api/status`, `/`, `/mcp`. |

## Pytest Markers & Naming

- Markers defined in `pyproject.toml`: `unit`, `integration`, `contract`, `e2e`.
- Name new test files by domain: `tests/test_<domain>.py` (e.g. `tests/test_duration_afk.py`, `tests/test_autostart.py`).
- Keep legacy `tests/test_v013_features.py`–`tests/test_v022_saved_reports.py` intact as regression shields; every release must keep them green.

## Anti-Patterns to Avoid

- **Implementation-coupled:** testing private helpers or internal call order instead of observable behavior at the seam.
- **Tautological:** computing the expected value with the same formula as the implementation. Derive expectations from independent worked examples or specs.
- **Mock drift:** faking dependency behavior that the real dependency never produces.
- **Horizontal slicing:** writing a huge batch of speculative tests before any implementation.
- **Weakening regression tests:** deleting or loosening existing assertions just to make a new change pass.
