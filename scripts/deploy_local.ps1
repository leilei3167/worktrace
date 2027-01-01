param(
    [string]$InstallDir = "$env:LOCALAPPDATA\Programs\WorkTrace",
    [int]$SmokePort = 18799,
    [int]$LivePort = 18765,
    [switch]$SkipTests
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    throw "Missing .venv\Scripts\python.exe; initialize the virtual environment first."
}

$StageDist = Join-Path $RepoRoot "dist_stage"
$StageWork = Join-Path $RepoRoot "build_stage"
$StageBundle = Join-Path $StageDist "WorkTrace"
$StageExe = Join-Path $StageBundle "WorkTrace.exe"

if (-not $SkipTests) {
    Write-Host "[1/5] Running scripts\check.ps1..."
    & (Join-Path $PSScriptRoot "check.ps1")
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

Write-Host "[2/5] Building staging executable..."
# check.ps1 already built and tested this UI. With -SkipTests, build it from source.
& (Join-Path $RepoRoot "build_exe.ps1") -DistDir $StageDist -WorkDir $StageWork -SkipUiBuild:(-not $SkipTests) -SkipArchive
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

Write-Host "[3/5] Smoke-testing staging executable on port $SmokePort..."
& $VenvPython (Join-Path $PSScriptRoot "smoke_exe.py") --exe $StageExe --port $SmokePort
if ($LASTEXITCODE -ne 0) {
    throw "Staging smoke test failed; aborting local deployment."
}

Write-Host "[4/5] Stopping running WorkTrace process and mirroring bundle..."
$running = Get-Process WorkTrace -ErrorAction SilentlyContinue
if ($running) {
    foreach ($p in $running) {
        $null = $p.CloseMainWindow()
    }
    $deadline = (Get-Date).AddSeconds(8)
    while ((Get-Date) -lt $deadline) {
        $still = Get-Process WorkTrace -ErrorAction SilentlyContinue
        if (-not $still) {
            break
        }
        Start-Sleep -Milliseconds 300
    }
    $still = Get-Process WorkTrace -ErrorAction SilentlyContinue
    if ($still) {
        Stop-Process -Name WorkTrace -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 500
    }
}

$LocalDist = Join-Path $RepoRoot "dist\WorkTrace"
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
New-Item -ItemType Directory -Path $LocalDist -Force | Out-Null

& robocopy $StageBundle $InstallDir /MIR /NFL /NDL /NJH /NJS /NC /NS | Out-Null
if ($LASTEXITCODE -ge 8) {
    throw "robocopy to $InstallDir failed with exit code $LASTEXITCODE"
}

& robocopy $StageBundle $LocalDist /MIR /NFL /NDL /NJH /NJS /NC /NS | Out-Null
if ($LASTEXITCODE -ge 8) {
    throw "robocopy to $LocalDist failed with exit code $LASTEXITCODE"
}

Remove-Item -Path $StageDist -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -Path $StageWork -Recurse -Force -ErrorAction SilentlyContinue

Write-Host "[5/5] Launching detached WorkTrace.exe --tray via WMI..."
$ExePath = Join-Path $InstallDir "WorkTrace.exe"
$CmdLine = "`"$ExePath`" --tray"
$res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $CmdLine }
if ($res.ReturnValue -ne 0) {
    throw "Failed to launch $CmdLine via WMI (ReturnValue=$($res.ReturnValue))"
}

$expectedVer = (& $VenvPython -c "import worktrace; print(worktrace.__version__)").Trim()
$statusUrl = "http://127.0.0.1:$LivePort/api/status"
$deadline = (Get-Date).AddSeconds(20)
$verified = $false
while ((Get-Date) -lt $deadline) {
    try {
        $resp = Invoke-RestMethod -Uri $statusUrl -TimeoutSec 2
        if ($resp.version -eq $expectedVer) {
            Write-Host "deploy_local.ps1: OK (PID=$($res.ProcessId), version=$($resp.version), url=$statusUrl)"
            $verified = $true
            break
        }
    } catch {
        Start-Sleep -Milliseconds 400
    }
}

if (-not $verified) {
    throw "Launched PID $($res.ProcessId), but $statusUrl did not report version $expectedVer within 20s."
}
