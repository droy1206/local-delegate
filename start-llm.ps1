# Start the local llama-server (Vulkan) on 127.0.0.1:8089.
# Tuned on Ryzen 7 5800X3D / 48 GB / RX 7800 XT 16 GB. See README.md for why each flag is set.
#   .\start-llm.ps1                 -> Qwen3.8-27B UD-IQ4_XS (default since 2026-11-10, better recall on code)
#   .\start-llm.ps1 -Model a3b      -> previous Qwen3.6-35B-A3B (3x faster generation, less accurate)
param(
  [ValidateSet("27b", "a3b")]
  [string]$Model = "27b",
  [int]$Ngl = 61,          # 27b: layers on GPU. 61 fits ~12.7 GB with no spill; 62+ spills to shared memory and halves speed
  [int]$NCpuMoe = 17,      # a3b: experts of the first N layers stay in system RAM
  [int]$Ctx = 0,           # 0 = per-model default (27b: 20480, a3b: 65536)
  [int]$Port = 8089,
  [string]$Backend = "vulkan",
  [int]$IdleMinutes = 20   # auto-stop after this long without requests (idle-watch.ps1); 0 = never
)
$ErrorActionPreference = "Stop"
$root  = "D:\llm"
$exe   = Join-Path $root "bin\$Backend\llama-server.exe"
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

if ($Model -eq "27b") {
  $modelPath = Join-Path $root "models\Qwen3.8-27B-UD-IQ4_XS.gguf"; $alias = "qwen3.8-27b"
  if ($Ctx -eq 0) { $Ctx = 20480 }
  $placement = @("-ngl", $Ngl)
  $minVramGb = 10
} else {
  $modelPath = Join-Path $root "models\Qwen3.6-35B-A3B-UD-Q4_K_M.gguf"; $alias = "qwen3.6-35b-a3b"
  if ($Ctx -eq 0) { $Ctx = 65536 }
  $placement = @("-ngl", "99", "--n-cpu-moe", $NCpuMoe, "--load-mode", "none")
  $minVramGb = 8
}

try {
  $h = Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2
  if ($h.status -eq "ok") { Start-IdleWatch; Write-Host "Already running on 127.0.0.1:$Port (run stop-llm.ps1 first to switch models)"; exit 0 }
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

$serverArgs = @(
  "-m", $modelPath, "--alias", $alias,
  "-c", $Ctx, "-np", "1"
) + $placement + @(
  "--fit", "off",
  "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
  "--cache-prompt", "--cache-reuse", "256",
  "--jinja", "--reasoning-format", "deepseek",
  "--host", "127.0.0.1", "--port", $Port, "--no-webui"
)
$log = Join-Path $logs "llama-server.log"
$p = Start-Process -FilePath $exe -ArgumentList $serverArgs -PassThru -WindowStyle Hidden `
       -RedirectStandardError $log -RedirectStandardOutput "$log.stdout"
$p.Id | Set-Content $pidF
Write-Host "Starting llama-server (pid $($p.Id)), loading $alias..."

$deadline = (Get-Date).AddMinutes(4); $ok = $false
while ((Get-Date) -lt $deadline -and -not $p.HasExited) {
  try { if ((Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 2).status -eq "ok") { $ok = $true; break } } catch {}
  Start-Sleep -Milliseconds 500
}
if ($ok) { Start-IdleWatch }
if (-not $ok) {
  if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force }
  Remove-Item $pidF -ErrorAction SilentlyContinue
  Write-Error "llama-server failed to start. Last log lines:`n$((Get-Content $log -Tail 15) -join "`n")"
}

# GPU check: most of the model must be in dedicated VRAM, and (for the dense 27b) almost nothing in
# shared memory - spill to shared memory drops generation from ~15 to ~5 tok/s.
Start-Sleep -Seconds 1
$vram = 0; $shared = 0
try {
  $vram   = ((Get-Counter "\GPU Process Memory(pid_$($p.Id)*)\Dedicated Usage" -ErrorAction Stop).CounterSamples | Measure-Object CookedValue -Sum).Sum
  $shared = ((Get-Counter "\GPU Process Memory(pid_$($p.Id)*)\Shared Usage" -ErrorAction Stop).CounterSamples | Measure-Object CookedValue -Sum).Sum
} catch {}
$vramGb = [math]::Round($vram / 1GB, 2); $sharedGb = [math]::Round($shared / 1GB, 2)
if ($vramGb -lt $minVramGb) {
  Write-Warning "Server is up but only $vramGb GB is in dedicated VRAM - likely CPU fallback. See README > Troubleshooting."
} elseif ($Model -eq "27b" -and $sharedGb -gt 0.3) {
  Write-Warning "$sharedGb GB spilled to shared GPU memory - generation will be ~3x slower. Close VRAM-heavy apps or restart with -Ngl $($Ngl - 2)."
} else {
  Write-Host "OK: listening on http://127.0.0.1:$Port, model $alias, ctx $Ctx, $vramGb GB VRAM, $sharedGb GB shared ($Backend)."
}
