# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
# Stops llama-server after it has been idle for -IdleMinutes. Started (hidden) by start-llm.ps1.
# "Activity" = mtime of D:\llm\logs\last-activity, touched by the MCP server before every request
# chunk and by start-llm.ps1. Exits on its own once the server is gone.
param([int]$IdleMinutes = 120, [int]$PollSeconds = 30)
$logs     = "D:\llm\logs"
$pidF     = Join-Path $logs "llama-server.pid"
$actF     = Join-Path $logs "last-activity"
$selfPidF = Join-Path $logs "idle-watch.pid"
$wlog     = Join-Path $logs "idle-watch.log"
# Only one watcher at a time (two callers can start one in the same second).
$mutex = New-Object System.Threading.Mutex($false, "Local\llm-idle-watch")
if (-not $mutex.WaitOne(0)) { exit 0 }
$PID | Set-Content $selfPidF
function Log($m) { "$(Get-Date -Format s) $m" | Add-Content $wlog }
Log "watching (idle limit $IdleMinutes min)"
try {
  while ($true) {
    Start-Sleep -Seconds $PollSeconds
    if (-not (Test-Path $pidF)) { Log "server pid file gone - exiting"; break }
    $srv = Get-Process -Id ([int](Get-Content $pidF)) -ErrorAction SilentlyContinue
    if (-not $srv) { Log "server not running - exiting"; break }
    $last = if (Test-Path $actF) { (Get-Item $actF).LastWriteTime } else { $srv.StartTime }
    $idle = ((Get-Date) - $last).TotalMinutes
    if ($idle -ge $IdleMinutes) {
      Log ("idle {0:N1} min - stopping server" -f $idle)
      & (Join-Path $PSScriptRoot "stop-llm.ps1") | Out-Null
      break
    }
  }
} finally {
  if ((Test-Path $selfPidF) -and ((Get-Content $selfPidF) -eq "$PID")) { Remove-Item $selfPidF -ErrorAction SilentlyContinue }
}
