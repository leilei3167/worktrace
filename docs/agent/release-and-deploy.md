# Release, Local Deployment & Handoff Guide

## Publishing a Release (Single Publisher: GitHub Actions)

GitHub Actions (`.github/workflows/release.yml`) is the single source for published GitHub Releases.

1. Bump version consistently:
   ```powershell
   .venv\Scripts\python.exe scripts\bump_version.py 0.3.0
   ```
2. Run the full local gate (identical checks to CI):
   ```powershell
   .\scripts\check.ps1
   ```
3. Commit on a branch, push, open a PR (`gh pr create`), and auto-merge once all 3 CI jobs (`quality-and-guard`, `test`, `package-smoke`) pass (`gh pr merge --auto --squash --delete-branch`), then sync local `master` (`git checkout master; git pull --ff-only`).
4. Tag and push to trigger `release.yml`:
   ```powershell
   git tag v0.3.0
   git push origin v0.3.0
   ```
   `release.yml` verifies `tag == pyproject.toml == worktrace.__version__`, runs `.\scripts\check.ps1`, builds via `.\build_exe.ps1`, runs `scripts\smoke_exe.py`, and publishes `WorkTrace-v0.3.0-windows-x64.zip` + `SHA256SUMS.txt`.

## Upgrading the Local Running `WorkTrace.exe`

Use the automated script instead of stopping/copying/launching manually:

```powershell
.\scripts\deploy_local.ps1
```

Why the script uses these steps:
- Builds into `dist_stage` / `build_stage` so the live binary is untouched until smoke tests pass.
- Runs `scripts\smoke_exe.py` on an isolated port (`18799`) before stopping the live process.
- Gracefully stops `WorkTrace.exe` (waiting up to 8s before forcing), mirrors via `robocopy` into `%LOCALAPPDATA%\Programs\WorkTrace` and `dist\WorkTrace`, and cleans up staging dirs.
- Launches detached via WMI (`Win32_Process.Create`) so closing a shell or worker never terminates the tray app.
- Polls `http://127.0.0.1:18765/api/status` to confirm the new version is live.

Pass `-SkipTests` only if `.\scripts\check.ps1` just passed on the exact same tree.

## Session Handoff Snapshot

Generate a clean, redacted runtime summary before switching conversations or agents:

```powershell
.\scripts\handoff_snapshot.ps1
```
