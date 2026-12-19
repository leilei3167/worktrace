param(
    [string]$InstallDir = $(Join-Path $env:LOCALAPPDATA "Programs\WorkTrace"),
    [string]$Client = "all",
    [switch]$NoStart,
    [switch]$NoMcpSetup
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$RepoApiUrl = "https://api.github.com/repos/leilei3167/worktrace/releases/latest"
$Headers = @{ "User-Agent" = "WorkTrace-Installer" }

Write-Host "==> Fetching latest WorkTrace release..." -ForegroundColor Cyan
$release = Invoke-RestMethod -Uri $RepoApiUrl -Headers $Headers -UseBasicParsing
$zipAsset = $release.assets | Where-Object { $_.name -match '^WorkTrace-v.*-windows-x64\.zip$' } | Select-Object -First 1
$shaAsset = $release.assets | Where-Object { $_.name -eq 'SHA256SUMS.txt' } | Select-Object -First 1

if (-not $zipAsset -or -not $shaAsset) {
    throw "Latest release ($($release.tag_name)) is missing WorkTrace-v*-windows-x64.zip or SHA256SUMS.txt."
}

$tempDir = Join-Path $env:TEMP ("worktrace-install-" + [Guid]::NewGuid().ToString("N").Substring(0, 8))
New-Item -ItemType Directory -Path $tempDir -Force | Out-Null

try {
    $zipPath = Join-Path $tempDir $zipAsset.name
    $shaPath = Join-Path $tempDir "SHA256SUMS.txt"

    Write-Host "==> Downloading $($zipAsset.name) ($($release.tag_name))..." -ForegroundColor Cyan
    Invoke-WebRequest -Uri $zipAsset.browser_download_url -OutFile $zipPath -Headers $Headers -UseBasicParsing
    Invoke-WebRequest -Uri $shaAsset.browser_download_url -OutFile $shaPath -Headers $Headers -UseBasicParsing

    $shaLine = Get-Content -Path $shaPath -Encoding UTF8 | Where-Object { $_ -match [regex]::Escape($zipAsset.name) } | Select-Object -First 1
    if (-not $shaLine) {
        throw "SHA256SUMS.txt does not contain an entry for $($zipAsset.name)."
    }
    $expectedHash = ($shaLine.Trim() -split '\s+')[0].ToLowerInvariant()
    $actualHash = (Get-FileHash -Path $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($expectedHash -ne $actualHash) {
        throw "SHA256 verification failed! Expected $expectedHash, got $actualHash"
    }
    Write-Host "==> SHA256 verified: $actualHash" -ForegroundColor Green

    New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
    $resolvedInstallDir = (Resolve-Path $InstallDir).Path

    Get-Process -Name "WorkTrace" -ErrorAction SilentlyContinue | ForEach-Object {
        if ($_.Path -and $_.Path.StartsWith($resolvedInstallDir, [System.StringComparison]::OrdinalIgnoreCase)) {
            Write-Host "==> Stopping existing WorkTrace.exe in $resolvedInstallDir..." -ForegroundColor Yellow
            Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 500
        }
    }

    Write-Host "==> Extracting to $resolvedInstallDir..." -ForegroundColor Cyan
    Expand-Archive -Path $zipPath -DestinationPath $resolvedInstallDir -Force

    $exePath = Join-Path $resolvedInstallDir "WorkTrace.exe"
    if (-not (Test-Path $exePath)) {
        throw "WorkTrace.exe not found in $resolvedInstallDir after extraction."
    }

    # Create Start Menu shortcut
    $startMenuDir = Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"
    $shortcutPath = Join-Path $startMenuDir "WorkTrace.lnk"
    try {
        $shell = New-Object -ComObject WScript.Shell
        $shortcut = $shell.CreateShortcut($shortcutPath)
        $shortcut.TargetPath = $exePath
        $shortcut.Arguments = "--tray"
        $shortcut.WorkingDirectory = $resolvedInstallDir
        $shortcut.Description = "WorkTrace - Local Work Memory & MCP Server"
        $shortcut.Save()
    } catch {
        Write-Warning "Failed to create Start Menu shortcut: $_"
    }

    $ready = $false
    if (-not $NoStart) {
        Write-Host "==> Starting WorkTrace..." -ForegroundColor Cyan
        Start-Process -FilePath $exePath -ArgumentList "--tray" -WorkingDirectory $resolvedInstallDir
        $deadline = (Get-Date).AddSeconds(15)
        while ((Get-Date) -lt $deadline) {
            try {
                $resp = Invoke-WebRequest -Uri "http://127.0.0.1:18765/api/status" -UseBasicParsing -TimeoutSec 2
                if ($resp.StatusCode -eq 200) {
                    $ready = $true
                    break
                }
            } catch {
                Start-Sleep -Milliseconds 400
            }
        }
        if (-not $ready) {
            Write-Warning "WorkTrace did not respond on http://127.0.0.1:18765/api/status within 15s."
        }
    }

    $setupSummary = $null
    if (-not $NoMcpSetup) {
        Write-Host "==> Configuring local AI MCP clients (--client $Client)..." -ForegroundColor Cyan
        if (-not $NoStart -and $ready) {
            $body = @{ client = $Client; transport = "http" } | ConvertTo-Json
            $setupSummary = Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:18765/api/mcp/auto-setup" -ContentType "application/json" -Body $body -UseBasicParsing
        } else {
            $setupOutFile = Join-Path $tempDir "setup-mcp.json"
            $setupProc = Start-Process -FilePath $exePath -ArgumentList "--setup-mcp", "--client", $Client, "--transport", "http" -Wait -PassThru -RedirectStandardOutput $setupOutFile
            if ($setupProc.ExitCode -eq 0 -and (Test-Path $setupOutFile)) {
                $rawJson = Get-Content -Path $setupOutFile -Raw -Encoding UTF8
                if (-not [string]::IsNullOrWhiteSpace($rawJson)) {
                    $setupSummary = $rawJson | ConvertFrom-Json
                }
            }
        }
    }

    Write-Host ""
    Write-Host "WorkTrace $($release.tag_name) installed successfully!" -ForegroundColor Green
    Write-Host "  Install Path : $resolvedInstallDir"
    Write-Host "  Web Console  : http://127.0.0.1:18765/"
    Write-Host "  MCP Endpoint : http://127.0.0.1:18765/mcp"
    if ($setupSummary) {
        $names = @($setupSummary.configured | ForEach-Object { "$($_.client) ($($_.status))" })
        if ($names.Count -gt 0) {
            Write-Host "  MCP Clients  : $($names -join ', ')"
        } else {
            Write-Host "  MCP Clients  : none detected (you can run 'WorkTrace.exe --setup-mcp --client <name>' later)"
        }
    }
} finally {
    if (Test-Path $tempDir) {
        Remove-Item -Path $tempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
