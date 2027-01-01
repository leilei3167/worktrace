param(
    [switch]$Fast,
    [switch]$Coverage
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$Python = if (Test-Path $VenvPython) { $VenvPython } else { "python" }
$FrontendDir = Join-Path $RepoRoot "frontend"

$NpmCmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
if ($null -eq $NpmCmd) {
    Write-Error "未找到 npm.cmd，请安装 Node.js 24 并确保已加入 PATH。"
    exit 1
}
$Npm = $NpmCmd.Source

function Invoke-Npm {
    param([string[]]$NpmArgs)
    Push-Location $FrontendDir
    try {
        # npm writes warnings to stderr; Windows PowerShell 5.1 turns that into a
        # terminating error under ErrorActionPreference=Stop.
        $ErrorActionPreference = "Continue"
        & $Npm @NpmArgs | Out-Host
        $exitCode = $LASTEXITCODE
    } finally {
        Pop-Location
    }
    if ($exitCode -ne 0) {
        exit $exitCode
    }
}

Write-Host "[1/8] Checking version consistency..."
& $Python scripts\bump_version.py --check
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "[2/8] Running secret and privacy guard..."
& $Python scripts\secret_guard.py
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "[3/8] Running ruff lint..."
& $Python -m ruff check worktrace tests scripts
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "[4/8] Building React console..."
& (Join-Path $PSScriptRoot "build_ui.ps1")
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "[5/8] Running frontend unit tests..."
Invoke-Npm -NpmArgs @("test")

Write-Host "[6/8] Running UI guard..."
& $Python scripts\ui_guard.py
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "[7/8] Running pytest..."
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

if ($Fast) {
    Write-Host "[8/8] Skipping frontend e2e tests (-Fast)."
} else {
    Write-Host "[8/8] Running frontend e2e tests..."
    Invoke-Npm -NpmArgs @("run", "e2e")
}

Write-Host "check.ps1: ALL CHECKS PASSED."
