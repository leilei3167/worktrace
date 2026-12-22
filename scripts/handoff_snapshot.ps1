param(
    [int]$LivePort = 18765
)

$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$VenvPython = Join-Path $RepoRoot ".venv\Scripts\python.exe"
$Python = if (Test-Path $VenvPython) { $VenvPython } else { "python" }

Write-Output "## Git Status"
git status -sb
Write-Output ""
Write-Output "## Recent Commits"
git log -n 5 --oneline
Write-Output ""
Write-Output "## Version Check"
& $Python scripts\bump_version.py --check
Write-Output ""
Write-Output "## Running Process"
$procs = Get-Process WorkTrace -ErrorAction SilentlyContinue
if ($procs) {
    $procs | Select-Object Id, ProcessName, StartTime | Format-Table -AutoSize
} else {
    Write-Output "WorkTrace is not running."
}
Write-Output ""
Write-Output "## Live API Summary (redacted)"
try {
    $status = Invoke-RestMethod -Uri "http://127.0.0.1:$LivePort/api/status" -TimeoutSec 3
    $collectorProps = $status.collectors.PSObject.Properties
    $runningCount = @($collectorProps | Where-Object { $_.Value.running -eq $true }).Count
    $enabledCount = @($collectorProps | Where-Object { $_.Value.enabled -eq $true }).Count
    $summary = [ordered]@{
        version            = $status.version
        privacy_paused     = $status.privacy_paused
        llm_enabled        = $status.llm_enabled
        auto_start         = $status.auto_start
        collectors_running = "$runningCount / $enabledCount enabled"
        auto_daily_report  = [ordered]@{
            enabled          = $status.auto_daily_report.enabled
            schedule_time    = $status.auto_daily_report.schedule_time
            today_has_report = $status.auto_daily_report.today_has_report
        }
        update_state       = $status.update.state
        db_tables          = $status.db_stats.tables
    }
    $summary | ConvertTo-Json -Depth 4
} catch {
    Write-Output "Live API unreachable at http://127.0.0.1:$LivePort/api/status"
}
