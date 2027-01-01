param(
    [switch]$SkipInstall
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
$FrontendDir = Join-Path $RepoRoot "frontend"
$UiOutDir = Join-Path $RepoRoot "worktrace\web\static\ui"

$NpmCmd = Get-Command npm.cmd -ErrorAction SilentlyContinue
if ($null -eq $NpmCmd) {
    Write-Error "未找到 npm.cmd，请安装 Node.js 24 并确保已加入 PATH。"
    exit 1
}
$Npm = $NpmCmd.Source

if ($SkipInstall -and -not (Test-Path (Join-Path $FrontendDir "node_modules"))) {
    Write-Error "frontend\node_modules 不存在，无法使用 -SkipInstall。"
    exit 1
}

function Invoke-Npm {
    param([string[]]$NpmArgs)
    # npm writes warnings to stderr; Windows PowerShell 5.1 turns that into a
    # terminating error under ErrorActionPreference=Stop.
    $ErrorActionPreference = "Continue"
    & $Npm @NpmArgs | Out-Host
    return $LASTEXITCODE
}

Push-Location $FrontendDir
try {
    if (-not $SkipInstall) {
        # Windows editors can hold tsc.exe open. Only clean-install in CI or a new checkout.
        $installArgs = @("ci")
        if (-not $env:CI -and (Test-Path "node_modules")) {
            $installArgs = @("install", "--no-save")
        }
        $exitCode = Invoke-Npm -NpmArgs $installArgs
        if ($exitCode -ne 0) {
            exit $exitCode
        }
    }

    Write-Host "正在构建 React 控制台 (npm run build) ..."
    $exitCode = Invoke-Npm -NpmArgs @("run", "build")
    if ($exitCode -ne 0) {
        exit $exitCode
    }
} finally {
    Pop-Location
}

$IndexPath = Join-Path $UiOutDir "index.html"
$AssetsDir = Join-Path $UiOutDir "assets"
if (-not (Test-Path $IndexPath)) {
    Write-Error "前端构建未生成 $IndexPath。"
    exit 1
}
if (-not (Test-Path $AssetsDir) -or -not (Get-ChildItem -Path $AssetsDir -File -Recurse | Select-Object -First 1)) {
    Write-Error "前端构建未生成 $AssetsDir 资源文件。"
    exit 1
}

Write-Host "前端构建完成: worktrace\web\static\ui"
