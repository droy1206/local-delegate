# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
# qcode: Qwen Code (terminal coding agent) on the local model.
#   qcode                      interactive session in the current folder
#   qcode "fix the failing test"   one task, then exit (add -y / --approval-mode yolo to skip approvals)
# Any Qwen Code option passes through (qcode --help).
# Qwen Code reaches the model through the Telegram bot's gate (~/.qwen/settings.json: baseUrl
# http://127.0.0.1:8090/v1), so its requests take turns with Telegram users and Claude Code, the bot starts
# the model when needed, and nothing starts it while it is switched off (/off). This script checks /off first,
# starts the bot if its gate is down, picks the model the server has loaded, and keeps the idle watcher from
# stopping the server while the session is open.
$ErrorActionPreference = "Stop"
$gate = "http://127.0.0.1:8090"
$act = "D:\llm\logs\last-activity"

function Get-Gate { try { Invoke-RestMethod "$gate/gate" -TimeoutSec 3 } catch { $null } }
$g = Get-Gate
if (-not $g) {
  Write-Host "(the Telegram bot isn't running; starting it: its gate is how Qwen Code reaches the model)" -ForegroundColor DarkGray
  Start-ScheduledTask -TaskName "Local LLM Telegram bot"
  for ($i = 0; $i -lt 30 -and -not $g; $i++) { Start-Sleep -Seconds 2; $g = Get-Gate }
  if (-not $g) { Write-Error "The bot's gate (127.0.0.1:8090) didn't come up. See D:\llm\logs\telegram-bot.log" }
}
if ($g.paused) {
  $why = if ($g.note) { ": $($g.note)" } else { "" }
  Write-Host "The local model is switched off from Telegram (/off)$why. /on in Telegram turns it back on." -ForegroundColor Yellow
  exit 1
}
if ($g.busy) { Write-Host "($($g.busy) ahead in the bot's line: Qwen Code's requests take turns with them)" -ForegroundColor DarkGray }
# The model the server has loaded (its alias matches a provider id in ~/.qwen/settings.json). Asleep, the first
# request starts the default model, which is also Qwen Code's default (settings.json model.name).
$model = $null
try { $model = (Invoke-RestMethod "$gate/v1/models" -TimeoutSec 5).data[0].id } catch { }

# Heartbeat: touch the activity file every minute while Qwen Code runs.
$beat = Start-Job -ScriptBlock { param($f) while ($true) { (Get-Item $f).LastWriteTime = Get-Date; Start-Sleep 60 } } -ArgumentList $act
try {
  $env:QWEN_USAGE_STATISTICS_ENABLED = "false"; $env:QWEN_TELEMETRY_ENABLED = "false"
  if ($model -and $args -notcontains "-m" -and $args -notcontains "--model") { & qwen -m $model @args } else { & qwen @args }
} finally {
  Stop-Job $beat; Remove-Job $beat
}
