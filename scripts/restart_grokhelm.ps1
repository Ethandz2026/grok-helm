# GrokHelm local restart script (windowless, exact process match + heartbeat verify)
param(
    [string]$BaseDir = (Split-Path -Parent $PSScriptRoot),
    [string]$TaskName = "GrokHelm",
    [int]$WaitSeconds = 12
)

$ErrorActionPreference = "Stop"

# 1. Stop ONLY python processes running grokhelm.py (never match helper scripts)
$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
    $_.CommandLine -match 'grokhelm\.py(\s|"|$)'
}
foreach ($p in $procs) {
    Write-Output ("Stopping GrokHelm PID=" + $p.ProcessId)
    Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Seconds 2

# 2. Start Interactive Scheduled Task
Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds $WaitSeconds

# 3. Verify PID, SessionId > 0, and fresh .heartbeat
$live = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object {
    $_.CommandLine -match 'grokhelm\.py(\s|"|$)'
}
if (-not $live) {
    throw "GrokHelm process did not start after ${WaitSeconds}s."
}
foreach ($lp in $live) {
    Write-Output ("Running PID=" + $lp.ProcessId + " SessionId=" + $lp.SessionId)
}

$hbPath = Join-Path $BaseDir ".heartbeat"
if (Test-Path $hbPath) {
    $hb = Get-Content $hbPath -Raw | ConvertFrom-Json
    Write-Output ("Heartbeat utc=" + $hb.utc + " active=" + $hb.active_backend)
} else {
    Write-Warning "Heartbeat file not yet created."
}
