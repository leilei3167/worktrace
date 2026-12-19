param(
    [string]$Version = ""
)

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ScriptDir

if ([string]::IsNullOrWhiteSpace($Version)) {
    $PyProjectPath = Join-Path $ScriptDir "pyproject.toml"
    $Match = Select-String -Path $PyProjectPath -Pattern '^\s*version\s*=\s*"([^"]+)"' | Select-Object -First 1
    if ($Match) {
        $Version = $Match.Matches[0].Groups[1].Value
    } else {
        $Version = "0.1.0"
    }
}
$Version = $Version.TrimStart("v")

$VenvPython = Join-Path $ScriptDir ".venv\Scripts\python.exe"
if (-not (Test-Path $VenvPython)) {
    Write-Error "未找到 .venv\Scripts\python.exe，请先初始化虚拟环境。"
    exit 1
}

$prevErrAction = $ErrorActionPreference
$ErrorActionPreference = "Continue"
& $VenvPython -c "import PyInstaller" *> $null
$hasPyInstaller = ($LASTEXITCODE -eq 0)
$ErrorActionPreference = $prevErrAction

if (-not $hasPyInstaller) {
    Write-Host "正在安装 PyInstaller 到 .venv ..."
    & $VenvPython -m pip install pyinstaller
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

$IconPath = Join-Path $ScriptDir "assets\worktrace.ico"
if (-not (Test-Path $IconPath)) {
    Write-Host "正在生成应用图标 assets\worktrace.ico ..."
    & $VenvPython (Join-Path $ScriptDir "scripts\generate_icon.py")
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

Write-Host "开始使用 worktrace.spec 打包 WorkTrace v$Version ..."
& $VenvPython -m PyInstaller --noconfirm --clean (Join-Path $ScriptDir "worktrace.spec")
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$DistBundleDir = Join-Path $ScriptDir "dist\WorkTrace"
Copy-Item (Join-Path $ScriptDir "README.md") (Join-Path $DistBundleDir "README.md") -Force
if (Test-Path (Join-Path $ScriptDir "LICENSE")) {
    Copy-Item (Join-Path $ScriptDir "LICENSE") (Join-Path $DistBundleDir "LICENSE") -Force
}

$ZipName = "WorkTrace-v$Version-windows-x64.zip"
$ZipPath = Join-Path $ScriptDir "dist\$ZipName"
if (Test-Path $ZipPath) {
    Remove-Item $ZipPath -Force
}

Write-Host "正在生成便携压缩包 $ZipPath ..."
Compress-Archive -Path "$DistBundleDir\*" -DestinationPath $ZipPath -CompressionLevel Optimal

$HashObj = Get-FileHash -Path $ZipPath -Algorithm SHA256
$ShaLine = "$($HashObj.Hash.ToLowerInvariant())  $ZipName"
$ShaPath = Join-Path $ScriptDir "dist\SHA256SUMS.txt"
Set-Content -Path $ShaPath -Value $ShaLine -Encoding UTF8

Write-Host "打包完成："
Write-Host "  GUI 主程序: dist\WorkTrace\WorkTrace.exe"
Write-Host "  MCP stdio:  dist\WorkTrace\WorkTrace-mcp.exe"
Write-Host "  便携压缩包: dist\$ZipName"
Write-Host "  SHA256:     $($HashObj.Hash.ToLowerInvariant())"
