# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
# Start the local llama-server (Vulkan) on 127.0.0.1:8089.
# Tuned on Ryzen 7 5800X3D / 48 GB / RX 7800 XT 16 GB. See README.md for why each flag is set.
#   .\start-llm.ps1                 -> default model (see $Model)
#   .\start-llm.ps1 -Model 27b      -> Qwen3.8-27B UD-IQ4_XS, dense, all on the GPU (b12211 build)
#   .\start-llm.ps1 -Model qwen4    -> Qwen4-35B-A3B UD-Q4_K_XL, MoE: attention + some experts on the GPU, the rest
#                                      of the experts in pinned RAM, the n-gram table read from the SSD on demand;
#                                      256k ctx, vision always on (b13042 build)
#   .\start-llm.ps1 -Ctx 393216     -> qwen4 at 384k (ubatch drops to 2048: ~24% slower prompts, ~8% slower gen)
param(
  [ValidateSet("27b", "qwen4")]
  [string]$Model = "qwen4",  # default since 2026-12-07: won the use-case suite (README "Qwen4 vs 27B")
  [int]$NCpuMoe = 40,      # qwen4: MoE experts of the first N of 40 layers stay in RAM (more = less VRAM, slower).
                           # 40 since 2026-12-11: at 36 the start fit, but a filling 256k context spilled ~1.9 GB into
                           # shared memory and deep prompts crawled (49k tokens: 829 s); at 40, 76 s. README "Qwen4 context".
  [int]$Ubatch = 0,        # qwen4: prompt batch size. 0 = 4096 up to 256k ctx, 2048 above. Bigger = faster prefill
                           # (experts stream once per batch), but the compute buffer is ~ubatch x ctx (README "Qwen4 tuning")
  [int]$DraftUbatch = 256, # qwen4: batch size of the MTP draft context. It drafts 2 tokens, but by default reserves
                           # a compute buffer as big as the main one (2.3 GB at 128k); 256 frees that VRAM.
  [switch]$NgramInRam,     # qwen4: keep the 10.7 GB n-gram table resident in RAM instead of reading it from the SSD
  [switch]$Mmap,           # qwen4: memory-map RAM-side experts (old behaviour) instead of --load-mode none
  [int]$MoeCacheMib = 0,   # qwen4: GPU cache for RAM-resident experts. 0 = off: with 2048 every tested
                           # placement spilled into shared GPU memory and generation halved
  [int]$Ngl = 65,          # layers on GPU (65 = all, incl. output). If that spills into shared GPU memory (other apps
                           # holding VRAM), the script retries with 2, 4, then 6 fewer layers. See README "Tuning (2026-11-19)".
  [int]$Ctx = 0,           # 0 = default (32768; same speed as 20k, ~0.5 GB more VRAM - README "Tuning (2026-11-19)")
  [int]$DraftMax = 2,      # MTP speculative decoding: tokens drafted per step (2 was fastest); 0 = MTP off
  [int]$Port = 8089,
  [string]$Backend = "vulkan",
  [int]$IdleMinutes = 120, # auto-stop after this long without requests (idle-watch.ps1); 0 = never
  [switch]$VisionOnGpu,    # qwen4: image encoder on the GPU: photos 5 s instead of 33 s, but it takes ~1.1 GB of VRAM
                           # and long prompts then stall 3-4 min at random. Default: CPU (--no-mmproj-offload).
  [switch]$Vision          # load the vision projector (models\mmproj-F16.gguf) so the model can read images.
                           # Fits 16 GB by turning MTP off (-0.9 GB, about what the projector needs) and
                           # defaulting ctx to 16k (still fits local_extract's 8k chunks + 4k output).
)
$ErrorActionPreference = "Stop"
$root  = "D:\llm"
$binDir = if ($Model -eq "qwen4") { "vulkan-b13042" } else { $Backend }   # Qwen4 needs llama.cpp >= b13000
$exe   = Join-Path $root "bin\$binDir\llama-server.exe"
$logs  = Join-Path $root "logs"
$pidF  = Join-Path $logs "llama-server.pid"
New-Item -ItemType Directory -Force $logs | Out-Null

# Starting counts as activity, so the idle clock starts now.
$actF = Join-Path $logs "last-activity"
if (Test-Path $actF) { (Get-Item $actF).LastWriteTime = Get-Date } else { New-Item -ItemType File $actF | Out-Null }

function Start-IdleWatch {
  if ($IdleMinutes -le 0) { return }
  $wPidF = Join-Path $logs "idle-watch.pid"
  if (Test-Path $wPidF) {
    $w = Get-Process -Id ([int](Get-Content $wPidF)) -ErrorAction SilentlyContinue
    if ($w -and $w.ProcessName -eq "powershell") { return }   # already watching
  }
  Start-Process powershell.exe -WindowStyle Hidden -ArgumentList @(
    "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", (Join-Path $PSScriptRoot "idle-watch.ps1"),
    "-IdleMinutes", $IdleMinutes) | Out-Null
}

function Wait-Health([int]$Minutes) {
  $deadline = (Get-Date).AddMinutes($Minutes)
  while ((Get-Date) -lt $deadline) {
    try { if ((Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2).status -eq "ok") { return $true } } catch {}
    Start-Sleep -Milliseconds 500
  }
  return $false
}

$modelPath = Join-Path $root "models\Qwen3.8-27B-UD-IQ4_XS.gguf"; $alias = "qwen3.8-27b"
$mmproj = Join-Path $root "models\mmproj-F16.gguf"
$visionArgs = @(); $moeArgs = @()
if ($Model -eq "qwen4") {
  # The 2nd shard holds the 20B n-gram ("engram") table: a lookup, never multiplied, so it stays on the CPU side
  # (-ot ...=CPU) and costs no VRAM. --lazy-mode on memory-maps it and reads rows from the SSD on demand (Windows
  # caches hot rows while RAM is free), so it does not take 10.7 GB of RAM. Hybrid attention (10 of 40 layers
  # keep a KV cache) keeps the KV cache tiny, hence the large default ctx (native max 1M).
  $modelPath = Join-Path $root "models\qwen4\Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"; $alias = "qwen4-35b-a3b"
  $mmproj = Join-Path $root "models\qwen4\mmproj-F16.gguf"
  $Vision = $true
  if (-not $PSBoundParameters.ContainsKey("Ngl")) { $Ngl = 99 }
  if ($Ctx -eq 0) { $Ctx = 262144 }
  # -b/-ub 4096: experts in RAM are streamed to the GPU once per batch; 4096-token batches tripled prompt speed.
  # Past 256k ctx the 4096 compute buffer no longer fits next to the KV cache, so drop to 2048.
  if ($Ubatch -le 0) { $Ubatch = if ($Ctx -gt 262144) { 2048 } else { 4096 } }
  $moeArgs = @("--n-cpu-moe", $NCpuMoe, "-ot", "per_layer_token_embd=CPU", "-b", "4096", "-ub", $Ubatch,
               "--lazy-mode", $(if ($NgramInRam) { "off" } else { "on" })) +
             $(if ($DraftMax -gt 0) { @("--spec-draft-n-ubatch", $DraftUbatch) } else { @() }) +
             $(if ($MoeCacheMib -gt 0) { @("--moe-cache-mib", $MoeCacheMib) } else { @() }) +
             # --load-mode none: RAM-side experts go into pinned, GPU-visible memory instead of an mmap, so the
             # GPU pulls them over PCIe directly: ~1.7x prompt speed (README "Qwen4 sweep (2026-12-09)").
             $(if (-not $Mmap) { @("--load-mode", "none") } else { @() })
  $visionArgs = @("--mmproj", $mmproj) + $(if (-not $VisionOnGpu) { @("--no-mmproj-offload") } else { @() })
} elseif ($Vision) {
  if (-not (Test-Path $mmproj)) { Write-Error "Vision projector not found: $mmproj" }
  if ($Ctx -eq 0) { $Ctx = 16384 }
  if (-not $PSBoundParameters.ContainsKey("DraftMax")) { $DraftMax = 0 }
  $visionArgs = @("--mmproj", $mmproj)
}
if ($Ctx -eq 0) { $Ctx = 32768 }
$minVramGb = 10
# qwen4 keeps its experts in RAM (-NCpuMoe), so a healthy start holds only ~10 GB of VRAM at n-cpu-moe 40 (9.9 GB
# measured 2026-12-15); the old fixed 10 GB floor warned "likely CPU fallback" on every start. A real fallback to
# the CPU leaves well under 1 GB on the GPU.
if ($Model -eq "qwen4") { $minVramGb = 4 }
# MTP: the GGUF ships the model's multi-token-prediction layer (blk.64); llama.cpp uses it as a built-in
# draft model. Greedy-verified, so output matches no-MTP; ~1.6x generation speed, ~0.9 GB more VRAM.
$spec = if ($DraftMax -gt 0) { @("--spec-type", "draft-mtp", "--spec-draft-n-max", $DraftMax) } else { @() }

try {
  $h = Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2
  if ($h.status -eq "ok") {
    if ($Vision) {
      $hasVision = $false
      try { $hasVision = [bool](Invoke-RestMethod "http://127.0.0.1:$Port/props" -TimeoutSec 2).modalities.vision } catch {}
      if (-not $hasVision) { Write-Error "A text-only server is running on 127.0.0.1:$Port. Run stop-llm.cmd, then start-llm.ps1 -Vision." }
    }
    Start-IdleWatch; Write-Host "Already running on 127.0.0.1:$Port (run stop-llm.ps1 first to switch models)"; exit 0
  }
} catch {}

# Another caller (e.g. a second Claude session) may be loading the model right now: wait for it.
if (Test-Path $pidF) {
  $other = Get-Process -Id ([int](Get-Content $pidF)) -ErrorAction SilentlyContinue
  if ($other -and $other.ProcessName -eq "llama-server") {
    Write-Host "llama-server (pid $($other.Id)) is already loading; waiting..."
    if (Wait-Health 4) { Start-IdleWatch; Write-Host "OK: listening on http://127.0.0.1:$Port (started by another caller)."; exit 0 }
    Write-Error "llama-server pid $($other.Id) did not become healthy; run stop-llm.cmd and retry."
  }
}

$log = Join-Path $logs "llama-server.log"
# Some buffers always sit in shared GPU memory, growing with ctx (~0.15 GB at 20k with MTP, 0.56 GB at 256k).
# More than 0.1-0.15 GB above that floor is a spill (~3x slower generation).
$maxSharedGb = [math]::Max(0.15, 0.06 + $Ctx * 1.9e-6) + 0.15
# qwen4: the 4096-token batch keeps a fixed ~0.87 GB upload buffer in shared memory, growing ~0.25 GB per +64k ctx.
$qwen4SharedFloor = 0.87 + [math]::Max(0, $Ctx - 65536) * 3.8e-6 + 0.3
if ($Model -eq "qwen4") { $maxSharedGb = $qwen4SharedFloor }
$tries = @($Ngl, ($Ngl - 2), ($Ngl - 4), ($Ngl - 6)) | Where-Object { $_ -ge 0 }
if ($Model -eq "qwen4") { $tries = @(0, 2, 4, 6) | Where-Object { $NCpuMoe + $_ -le 40 } }   # qwen4: a spill moves 2 more layers of experts to RAM instead

foreach ($n in $tries) {
  if ($Model -eq "qwen4") {
    $moeArgs[1] = $NCpuMoe + $n; $layersNote = "n-cpu-moe $($moeArgs[1])"; $n = $Ngl
    # Pinned expert memory counts as "shared" too; it is ~0.5 GB per RAM-side layer and is not a spill.
    $maxSharedGb = $qwen4SharedFloor + $(if (-not $Mmap) { 0.5 * $moeArgs[1] } else { 0 })
  }
  else { $layersNote = "$n GPU layers" }
  $serverArgs = @(
    "-m", $modelPath, "--alias", $alias,
    "-c", $Ctx, "-np", "1", "-ngl", $n
  ) + $moeArgs + $spec + $visionArgs + @(
    "--fit", "off",
    "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
    "--cache-prompt"
  ) + $(if ($visionArgs.Count -eq 0) { @("--cache-reuse", "256") } else { @() }) + @(  # llama.cpp turns cache-reuse off with a vision projector
    "--jinja", "--reasoning-format", "deepseek",
    # Web pages open in a browser on this PC can reach 127.0.0.1 too: by default the server let any site read
    # its answers (CORS "*", origin echoed). "localhost" allows only same-origin requests; programs aren't affected.
    "--cors-origins", "localhost",
    "--host", "127.0.0.1", "--port", $Port, "--no-webui"
  )
  $p = Start-Process -FilePath $exe -ArgumentList $serverArgs -PassThru -WindowStyle Hidden `
         -RedirectStandardError $log -RedirectStandardOutput "$log.stdout"
  $p.Id | Set-Content $pidF
  Write-Host "Starting llama-server (pid $($p.Id)), loading $alias with $layersNote..."

  $deadline = (Get-Date).AddMinutes(4); $ok = $false
  while ((Get-Date) -lt $deadline -and -not $p.HasExited) {
    try { if ((Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2).status -eq "ok") { $ok = $true; break } } catch {}
    Start-Sleep -Milliseconds 500
  }
  if (-not $ok) {
    if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force }
    Remove-Item $pidF -ErrorAction SilentlyContinue
    Write-Error "llama-server failed to start. Last log lines:`n$((Get-Content $log -Tail 15) -join "`n")"
  }

  # GPU check: most of the model must be in dedicated VRAM and almost nothing in shared memory.
  Start-Sleep -Seconds 1
  $vram = 0; $shared = 0
  try {
    $vram   = ((Get-Counter "\GPU Process Memory(pid_$($p.Id)*)\Dedicated Usage" -ErrorAction Stop).CounterSamples | Measure-Object CookedValue -Sum).Sum
    $shared = ((Get-Counter "\GPU Process Memory(pid_$($p.Id)*)\Shared Usage" -ErrorAction Stop).CounterSamples | Measure-Object CookedValue -Sum).Sum
  } catch {}
  $vramGb = [math]::Round($vram / 1GB, 2); $sharedGb = [math]::Round($shared / 1GB, 2)
  if ($sharedGb -le $maxSharedGb -or $layersNote -match "^$($tries[-1]) GPU|n-cpu-moe $($NCpuMoe + $tries[-1])$") { break }
  # (Wording avoids "spilled": local_llm_mcp.py warns the caller when the final log contains it.)
  Write-Host "$sharedGb GB went to shared GPU memory (other apps are holding VRAM); retrying with fewer GPU layers."
  Stop-Process -Id $p.Id -Force; Start-Sleep -Seconds 3
}
Start-IdleWatch

if ($vramGb -lt $minVramGb) {
  Write-Warning "Server is up but only $vramGb GB is in dedicated VRAM - likely CPU fallback. See README > Troubleshooting."
} elseif ($sharedGb -gt $maxSharedGb) {
  Write-Warning "$sharedGb GB spilled to shared GPU memory even with $layersNote - generation will be ~3x slower. Close VRAM-heavy apps (games) and restart."
} else {
  Write-Host "OK: listening on http://127.0.0.1:$Port, model $alias, ctx $Ctx, $layersNote, MTP draft $DraftMax, $vramGb GB VRAM, $sharedGb GB shared ($Backend), idle stop $IdleMinutes min."
}
