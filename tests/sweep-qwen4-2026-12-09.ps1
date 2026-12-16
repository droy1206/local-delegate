# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
# Phase 1 of the 2026-12-09 Qwen4 sweep: short-prompt speed (6.9k-token prompt, 200 generated) for each candidate.
# Stops the main server first (same VRAM). Rows go to bench-qwen4-results.csv tagged -sweep1209.
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot\..
& .\stop-llm.ps1 | Out-Null
$m  = "D:\llm\models\qwen4\Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
$mm = "--mmproj D:\llm\models\qwen4\mmproj-F16.gguf"
$common = "-ot per_layer_token_embd=CPU -b 4096"
$mtp2 = "--spec-type draft-mtp --spec-draft-n-max 2"
$mtp3 = "--spec-type draft-mtp --spec-draft-n-max 3"
$configs = @(
  "131072:99:--n-cpu-moe 34 $common -ub 4096 $mtp2 $mm",                      # current default (re-baseline)
  "131072:99:--n-cpu-moe 34 $common -ub 2048 $mtp2 $mm",                      # smaller ubatch
  "131072:99:--n-cpu-moe 34 $common -ub 4096 $mtp2 $mm --load-mode none",     # no mmap
  "131072:99:--n-cpu-moe 34 $common -ub 4096 $mtp3 $mm",                      # draft 3
  "65536:99:--n-cpu-moe 28 $common -ub 4096 $mtp2 $mm",                       # 64k profile
  "65536:99:--n-cpu-moe 28 $common -ub 4096 $mtp2 $mm --load-mode none"
)
& .\bench.ps1 -ModelPath $m -BinDir vulkan-b13042 -OutCsv bench-qwen4-results.csv -Base "-fa on -ctk q8_0 -ctv q8_0" -Tag "-sweep1209" -Configs $configs
