# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
# Benchmark llama-server settings on this PC (default model Qwen3.8-27B; -ModelPath/-BinDir/-OutCsv for others).
# (Rewritten 2026-11-19 for the 27B; the A3B version went with the A3B model.)
# Usage: .\bench.ps1 -Configs "20480:61", "20480:65:--spec-type draft-mtp", "262144:auto40" [-Base "..."]
#   Each config is "ctx:ngl[:extra server args]".
#   ngl "autoN" starts at N GPU layers and steps down until nothing spills into shared GPU memory.
#   The normal server must be stopped first (stop-llm.cmd); it uses the same VRAM.
param(
  [string[]]$Configs = @("20480:61"),
  [string]$Base = "-fa on -ctk q8_0 -ctv q8_0",   # args every config gets (before its own extras)
  [int]$PromptChars = 24000,   # ~7k tokens of real code (local_llm_mcp.py), same prompt for every config
  [int]$GenTokens = 200,
  [double]$SpillGb = 0.1,      # shared GPU memory above the normal floor for this ctx counts as a spill
  [int]$Port = 8091,           # not 8089 (the server) or 8090 (the bot's gate)
  [string]$Backend = "vulkan",
  [string]$Tag = "",
  [string]$ModelPath = "D:\llm\models\Qwen3.8-27B-UD-IQ4_XS.gguf",
  [string]$BinDir = "",          # folder under D:\llm\bin; default = $Backend
  [string]$OutCsv = ""           # default bench-27b-results.csv
)
$ErrorActionPreference = "Stop"
$root   = "D:\llm"
$exe    = Join-Path $root ("bin\" + $(if ($BinDir) { $BinDir } else { $Backend }) + "\llama-server.exe")
$model  = $ModelPath
$outCsv = if ($OutCsv) { Join-Path $PSScriptRoot $OutCsv } else { Join-Path $PSScriptRoot "bench-27b-results.csv" }   # bench-results.csv holds the old A3B runs

$code = Get-Content (Join-Path $PSScriptRoot "local_llm_mcp.py") -Raw
while ($code.Length -lt $PromptChars) { $code += $code }
$prompt = "List every function defined in this Python file with a one-line description.`n`n" +
          $code.Substring(0, $PromptChars) + "`n`nFunctions:"

function Get-GpuMem($procId) {
  $v = 0; $s = 0
  try {
    $v = ((Get-Counter "\GPU Process Memory(pid_$procId*)\Dedicated Usage" -ErrorAction Stop).CounterSamples | Measure-Object CookedValue -Sum).Sum
    $s = ((Get-Counter "\GPU Process Memory(pid_$procId*)\Shared Usage" -ErrorAction Stop).CounterSamples | Measure-Object CookedValue -Sum).Sum
  } catch {}
  return @($v, $s)
}

# Starts a server; returns the process once healthy, or $null (process killed) if it fails to load.
function Start-Bench([int]$ctx, [int]$ngl, [string]$extra, [hashtable]$m) {
  $sargs = @("-m", $model, "-c", $ctx, "-ngl", $ngl, "--fit", "off", "-np", "1",
             "--host", "127.0.0.1", "--port", $Port, "--no-webui") + ($Base -split " ") +
           $(if ($extra) { $extra -split " " } else { @() })
  $script:log = Join-Path $env:TEMP "llama-bench-$ctx-$ngl.log"
  $p = Start-Process -FilePath $exe -ArgumentList $sargs -PassThru -WindowStyle Hidden `
         -RedirectStandardError $script:log -RedirectStandardOutput "$($script:log).out"
  $deadline = (Get-Date).AddMinutes(5)
  while ((Get-Date) -lt $deadline -and -not $p.HasExited) {
    try { if ((Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2).status -eq "ok") { return $p } } catch {}
    $g = Get-GpuMem $p.Id; if ($g[0] -gt $m.vram) { $m.vram = $g[0] }; if ($g[1] -gt $m.shared) { $m.shared = $g[1] }
    Start-Sleep -Milliseconds 500
  }
  if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force }
  Start-Sleep -Seconds 3
  return $null
}

function Measure-Config([int]$ctx, [string]$nglSpec, [string]$extra) {
  # Some buffers always sit in shared memory, growing with ctx (measured at -ngl 0: 0.25 GB at 96k ...
  # 0.56 GB at 256k; ~0.15 GB at 20k with MTP). Only shared memory above that floor is a spill.
  $MaxSharedGb = [math]::Max(0.15, 0.06 + $ctx * 1.9e-6) + $SpillGb
  $auto = $nglSpec -like "auto*"
  $ngl  = [int]($nglSpec -replace "auto", "")
  while ($true) {
    $m = @{ vram = 0; shared = 0 }
    $loadStart = Get-Date
    $p = Start-Bench $ctx $ngl $extra $m
    $loadS = [math]::Round(((Get-Date) - $loadStart).TotalSeconds)
    if (-not $p) {
      $why = (Get-Content $script:log -Tail 2 -ErrorAction SilentlyContinue) -join " / "
      if ($auto -and $ngl -gt 0) { Write-Host "ctx=$ctx ngl=$ngl failed to load, trying ngl=$($ngl - 2)"; $ngl -= 2; continue }
      return [pscustomobject]@{ ctx=$ctx; ngl=$ngl; extra=$extra; status="FAILED to load: $why" }
    }
    Start-Sleep -Seconds 1
    $g = Get-GpuMem $p.Id; if ($g[1] -gt $m.shared) { $m.shared = $g[1] }; if ($g[0] -gt $m.vram) { $m.vram = $g[0] }
    if ($auto -and $m.shared / 1GB -gt $MaxSharedGb -and $ngl -gt 0) {
      Write-Host ("ctx=$ctx ngl=$ngl spills {0:N2} GB, trying ngl=$($ngl - 1)" -f ($m.shared / 1GB))
      Stop-Process -Id $p.Id -Force; Start-Sleep -Seconds 3; $ngl -= 1; continue
    }
    break
  }
  try {
    $body = @{ prompt=$prompt; n_predict=$GenTokens; cache_prompt=$false; temperature=0; ignore_eos=$true } | ConvertTo-Json
    $job = Start-Job { param($u,$b) Invoke-RestMethod $u -Method Post -Body $b -ContentType "application/json" -TimeoutSec 1800 } `
             -ArgumentList "http://127.0.0.1:$Port/completion", $body
    while ($job.State -eq "Running") {
      $g = Get-GpuMem $p.Id; if ($g[0] -gt $m.vram) { $m.vram = $g[0] }; if ($g[1] -gt $m.shared) { $m.shared = $g[1] }
      Start-Sleep -Milliseconds 300
    }
    $r = Receive-Job $job -ErrorAction Stop; Remove-Job $job
    $t = $r.timings
    $accept = if ($t.draft_n) { "{0}/{1}" -f $t.draft_n_accepted, $t.draft_n } else { "" }
    [pscustomobject]@{
      ctx        = $ctx
      ngl        = $ngl
      extra      = $extra
      load_s     = $loadS
      prompt_tok = $t.prompt_n
      prompt_tps = [math]::Round($t.prompt_per_second, 1)
      gen_tps    = [math]::Round($t.predicted_per_second, 1)
      draft_acc  = $accept
      vram_gb    = [math]::Round($m.vram / 1GB, 2)
      shared_gb  = [math]::Round($m.shared / 1GB, 2)
      ram_gb     = [math]::Round((Get-Process -Id $p.Id).PeakWorkingSet64 / 1GB, 2)
      status     = "ok$Tag"
    }
  } catch {
    [pscustomobject]@{ ctx=$ctx; ngl=$ngl; extra=$extra; status="FAILED during test: $($_.Exception.Message)" }
  } finally {
    if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force }
    Start-Sleep -Seconds 3
  }
}

$results = foreach ($c in $Configs) {
  $ctx, $nglSpec, $extra = $c -split ":", 3
  $r = Measure-Config ([int]$ctx) $nglSpec $extra
  $r | Add-Member base $Base -PassThru | Add-Member when (Get-Date -Format s) -PassThru |
    Export-Csv $outCsv -NoTypeInformation -Append -Force
  $r | Format-Table ctx, ngl, extra, load_s, prompt_tps, gen_tps, draft_acc, vram_gb, shared_gb, ram_gb, status -AutoSize |
    Out-String -Width 250 | Write-Host
  $r
}
$results | Format-Table ctx, ngl, extra, load_s, prompt_tps, gen_tps, draft_acc, vram_gb, shared_gb, ram_gb, status -AutoSize |
  Out-String -Width 250
