# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
# Stop the local llama-server started by start-llm.ps1.
$pidF = "D:\llm\logs\llama-server.pid"
$stopped = $false
if (Test-Path $pidF) {
  $id = [int](Get-Content $pidF)
  $p = Get-Process -Id $id -ErrorAction SilentlyContinue
  if ($p -and $p.Path -like "D:\llm\bin\*") { Stop-Process -Id $id -Force; $stopped = $true }
  Remove-Item $pidF -ErrorAction SilentlyContinue
}
# Also catch any stray server launched from D:\llm\bin (e.g. by bench.ps1).
Get-Process llama-server -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "D:\llm\bin\*" } |
  ForEach-Object { Stop-Process -Id $_.Id -Force; $stopped = $true }
if ($stopped) { Write-Host "llama-server stopped." } else { Write-Host "llama-server was not running." }
