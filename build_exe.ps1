param(
    [string]$Version = "",
    [string]$DistDir = "dist",
    [string]$WorkDir = "build",
    [switch]$SkipUiBuild,
    [switch]$SkipArchive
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
        $Version = "0.1.2"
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

$UiIndexPath = Join-Path $ScriptDir "worktrace\web\static\ui\index.html"
if ($SkipUiBuild) {
    if (-not (Test-Path $UiIndexPath)) {
        throw "未找到前端构建产物 $UiIndexPath，不能使用 -SkipUiBuild。"
    }
} else {
    Write-Host "正在构建 React 控制台 ..."
    & (Join-Path $ScriptDir "scripts\build_ui.ps1")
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

$ResolvedDistDir = if ([System.IO.Path]::IsPathRooted($DistDir)) { $DistDir } else { Join-Path $ScriptDir $DistDir }
$ResolvedWorkDir = if ([System.IO.Path]::IsPathRooted($WorkDir)) { $WorkDir } else { Join-Path $ScriptDir $WorkDir }

Write-Host "开始使用 worktrace.spec 打包 WorkTrace v$Version ..."
& $VenvPython -m PyInstaller --noconfirm --clean --distpath $ResolvedDistDir --workpath $ResolvedWorkDir (Join-Path $ScriptDir "worktrace.spec")
if ($LASTEXITCODE -ne 0) {
    exit $LASTEXITCODE
}

$DistBundleDir = Join-Path $ResolvedDistDir "WorkTrace"
$ExeFiles = Get-ChildItem -Path $DistBundleDir -Filter "*.exe" -File | Select-Object -ExpandProperty Name
if ($ExeFiles -contains "WorkTrace-mcp.exe") {
    throw "意外发现 WorkTrace-mcp.exe，单文件打包应仅包含 WorkTrace.exe。"
}
if ($ExeFiles -notcontains "WorkTrace.exe" -or $ExeFiles.Count -ne 1) {
    throw "打包目录 $DistBundleDir 应仅包含 WorkTrace.exe，实际为: $($ExeFiles -join ', ')"
}

Copy-Item (Join-Path $ScriptDir "README.md") (Join-Path $DistBundleDir "README.md") -Force
if (Test-Path (Join-Path $ScriptDir "LICENSE")) {
    Copy-Item (Join-Path $ScriptDir "LICENSE") (Join-Path $DistBundleDir "LICENSE") -Force
}

if ($SkipArchive) {
    Write-Host "Staging bundle ready: $DistBundleDir"
    return
}

$ZipName = "WorkTrace-v$Version-windows-x64.zip"
$ZipPath = Join-Path $ResolvedDistDir $ZipName
if (Test-Path $ZipPath) {
    Remove-Item $ZipPath -Force
}

Write-Host "正在生成便携压缩包 $ZipPath ..."
Compress-Archive -Path "$DistBundleDir\*" -DestinationPath $ZipPath -CompressionLevel Optimal

$HashObj = Get-FileHash -Path $ZipPath -Algorithm SHA256
$ShaLine = "$($HashObj.Hash.ToLowerInvariant())  $ZipName"
$ShaPath = Join-Path $ResolvedDistDir "SHA256SUMS.txt"
Set-Content -Path $ShaPath -Value $ShaLine -Encoding UTF8

Write-Host "打包完成："
Write-Host "  单文件主程序: $DistDir\WorkTrace\WorkTrace.exe"
Write-Host "  便携压缩包:   $DistDir\$ZipName"
Write-Host "  SHA256:       $($HashObj.Hash.ToLowerInvariant())"
