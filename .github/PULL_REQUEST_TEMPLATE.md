## Summary

- Briefly describe what changed and why.

## Checklist

- [ ] **TDD & Seam Coverage**: New behavior was developed test-first (Red → Green vertical slices) through public seams.
- [ ] **Regression Safety**: Existing behavioral tests remain intact and green (no weakened/deleted assertions to pass new code).
- [ ] **Verification**: `.\scripts\check.ps1` exited `0` (attach key summary if relevant).
- [ ] **Privacy / Secret Guard**: `scripts/secret_guard.py` passed with no real usernames, local paths, or API keys.
- [ ] **Contracts & Docs Sync**: `llms.txt`, `README.md`, and version numbers match code (`tests/test_contracts.py` green).
- [ ] **Executable Smoke** *(if touching packaging, tray, MCP, or entrypoint)*: staging `build_exe.ps1` + `scripts/smoke_exe.py` passed.
