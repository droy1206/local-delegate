# Benchmark llama-server configs for Qwen3.6-35B-A3B on this PC.
# Usage: .\bench.ps1 -Backend vulkan -NCpuMoe 14,16,17,18,20 [-PromptTokens 8000] [-UseFit]
param(
  [string]$Backend = "vulkan",
  [int[]]$NCpuMoe = @(16, 17, 18, 20),
  [int]$Ctx = 65536,
  [int]$PromptTokens = 8000,
  [int]$GenTokens = 256,
  [switch]$UseFit,
  [int]$Port = 8089,
  [string[]]$Extra = @(),
  [string]$Tag = ""
)
$ErrorActionPreference = "Stop"
$root   = "D:\llm"
$exe    = Join-Path $root "bin\$Backend\llama-server.exe"
$model  = Join-Path $root "models\Qwen3.6-35B-A3B-UD-Q4_K_M.gguf"
$outCsv = Join-Path $PSScriptRoot "bench-results.csv"

# ~1.3 tokens per word for this filler; trimmed by n_predict, prompt size reported by server.
$words = ("The quick brown fox jumps over the lazy dog while the log rotates at midnight. " * [math]::Ceiling($PromptTokens / 18))
$prompt = "Summarize the following text in one sentence.`n`n$words`n`nSummary:"

function Measure-Config($label, [string[]]$extra) {
  $sargs = @("-m", $model, "-c", $Ctx, "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
            "-np", "1", "--host", "127.0.0.1", "--port", $Port, "--no-webui") + $extra + $Extra
  $log = Join-Path $env:TEMP "llama-bench-$label.log"
  $p = Start-Process -FilePath $exe -ArgumentList $sargs -PassThru -WindowStyle Hidden `
         -RedirectStandardError $log -RedirectStandardOutput "$log.out"
  $m = @{ vram = 0; ram = 0; shared = 0 }; $ok = $false
  $sample = {
    try {
      $c = Get-Counter "\GPU Process Memory(pid_$($p.Id)*)\Dedicated Usage" -ErrorAction Stop
      $v = ($c.CounterSamples | Measure-Object CookedValue -Sum).Sum
      if ($v -gt $m.vram) { $m.vram = $v }
      $s = Get-Counter "\GPU Process Memory(pid_$($p.Id)*)\Shared Usage" -ErrorAction Stop
      $sv = ($s.CounterSamples | Measure-Object CookedValue -Sum).Sum
      if ($sv -gt $m.shared) { $m.shared = $sv }
    } catch {}
    try { $p.Refresh(); if ($p.PeakWorkingSet64 -gt $m.ram) { $m.ram = $p.PeakWorkingSet64 } } catch {}
  }
  try {
    $deadline = (Get-Date).AddMinutes(4)
    while ((Get-Date) -lt $deadline -and -not $p.HasExited) {
      try { $h = Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2; if ($h.status -eq "ok") { $ok = $true; break } } catch {}
      & $sample; Start-Sleep -Milliseconds 500
    }
    if (-not $ok) { return [pscustomobject]@{ config=$label; status="FAILED to load (see $log)" } }
    $body = @{ prompt=$prompt; n_predict=$GenTokens; cache_prompt=$false; temperature=0; ignore_eos=$true } | ConvertTo-Json
    $job = Start-Job { param($u,$b) Invoke-RestMethod $u -Method Post -Body $b -ContentType "application/json" -TimeoutSec 900 } -ArgumentList "http://127.0.0.1:$Port/completion", $body
    while ($job.State -eq "Running") { & $sample; Start-Sleep -Milliseconds 300 }
    $r = Receive-Job $job -ErrorAction Stop; Remove-Job $job
    & $sample
    $gpuLine = (Select-String -Path $log -Pattern "offloaded \d+/\d+ layers|using device Vulkan|ggml_vulkan: \d|ROCm\d|CPU_Mapped model buffer" | ForEach-Object { $_.Line.Trim() }) -join " | "
    [pscustomobject]@{
      backend      = $Backend
      config       = "$label$Tag"
      ctx          = $Ctx
      prompt_tok   = $r.timings.prompt_n
      prompt_tps   = [math]::Round($r.timings.prompt_per_second, 1)
      gen_tps      = [math]::Round($r.timings.predicted_per_second, 1)
      peak_vram_gb = [math]::Round($m.vram / 1GB, 2)
      peak_ram_gb  = [math]::Round($m.ram / 1GB, 2)
      shared_gb    = [math]::Round($m.shared / 1GB, 2)
      status       = "ok"
      gpu_evidence = $gpuLine
    }
  } finally {
    if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force }
    Start-Sleep -Seconds 2
  }
}

$results = @()
if ($UseFit) { $results += Measure-Config "fit" @("--fit", "on") }
foreach ($n in $NCpuMoe) { $results += Measure-Config "ncmoe=$n" @("-ngl", "99", "--n-cpu-moe", "$n", "--fit", "off") }
$results | Export-Csv $outCsv -NoTypeInformation -Append
$results | Format-Table backend, config, ctx, prompt_tok, prompt_tps, gen_tps, peak_vram_gb, shared_gb, peak_ram_gb, status -AutoSize
