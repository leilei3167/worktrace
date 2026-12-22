param(
    [switch]$Fast,
    [switch]$Coverage,
    [switch]$SkipJs
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$Python = if (Test-Path $VenvPython) { $VenvPython } else { "python" }

Write-Host "[1/5] Checking version consistency..."
& $Python scripts\bump_version.py --check
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "[2/5] Running secret and privacy guard..."
& $Python scripts\secret_guard.py
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "[3/5] Running ruff lint..."
& $Python -m ruff check worktrace tests scripts
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "[4/5] Checking frontend JavaScript syntax..."
if ($SkipJs) {
    Write-Host "Skipped (-SkipJs)."
} else {
    $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
    if ($null -eq $nodeCmd) {
        Write-Warning "node not found on PATH; skipping JS syntax check."
    } else {
        & $nodeCmd.Source --check worktrace\web\static\app.js
        if ($LASTEXITCODE -ne 0) {
            exit $LASTEXITCODE
        }
        Write-Host "app.js syntax OK."
    }
}

Write-Host "[5/5] Running pytest..."
$pytestArgs = @("-m", "pytest", "-v", "--tb=short")
if ($Fast) {
    $pytestArgs += @("-m", "not e2e")
}
if ($Coverage) {
    $pytestArgs += @("--cov=worktrace", "--cov-report=term-missing:skip-covered")
}

& $Python @pytestArgs
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "check.ps1: ALL CHECKS PASSED."
