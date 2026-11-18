# local-delegate: local LLM for Claude Code offloading

Claude Code stays on Anthropic. This adds an MCP server (`local-llm`) that Claude can hand bulk
reading and boilerplate to; the work runs on a local Qwen3.8-27B model on this PC
(previously Qwen3.6-35B-A3B; see "Model switch (2026-11-10)" below).

| Piece | Where |
|---|---|
| Model (default) | `D:\llm\models\Qwen3.8-27B-UD-IQ4_XS.gguf` (unsloth/Qwen3.8-27B-GGUF, 13.27 GB), alias `qwen3.8-27b` |
| Model (fallback) | `D:\llm\models\Qwen3.6-35B-A3B-UD-Q4_K_M.gguf` (unsloth/Qwen3.6-35B-A3B-GGUF, 22.1 GB), `start-llm.ps1 -Model a3b` |
| llama.cpp | `D:\llm\bin\vulkan` (official b12211 Windows Vulkan build; used), `D:\llm\bin\rocm` (b12211 ROCm 10.0 build; does not run, see below) |
| Server | `http://127.0.0.1:8089` (localhost only) |
| MCP server | `local_llm_mcp.py` (Python, run by `uv`, deps declared inline: `mcp>=2.3,<3`, `httpx`) |
| Registration | user scope in `%USERPROFILE%\.claude.json` → `mcpServers.local-llm` (backup of the original: `claude.json.backup-*`) |
| Rules for Claude | `%USERPROFILE%\.claude\CLAUDE.md` |
| Call log | `D:\llm\logs\delegate-calls.jsonl` |
| Server log | `D:\llm\logs\llama-server.log` |

## Start / stop

```
D:\llm\local-delegate\start-llm.cmd      (27B; or .\start-llm.ps1 [-Ngl 59] | -Model a3b [-NCpuMoe 16])
D:\llm\local-delegate\stop-llm.cmd
```

`start-llm` waits for `/health`, then checks how much **dedicated VRAM the server process** holds and
warns if it is too low (a CPU fallback). For the 27B it also warns if more than 0.3 GB **spilled into shared
GPU memory**; that cuts generation from ~15 to ~5 tok/s. Fix: close VRAM-heavy apps (games, many Chrome tabs)
or restart with a lower `-Ngl`. Normal: about 12.7 GB dedicated, under 0.1 GB shared (A3B: about 13.7 GB).

**Automatic lifecycle (since 2026-11-16).** You normally never run these by hand:
- *On demand:* if the server is down, the first `local_extract`/`local_generate` call runs `start-llm.ps1`
  itself (13 s measured with the file cache warm, longer after a reboot) and says so at the top of its result.
  Output of that start goes to `D:\llm\logs\autostart.log`. Disable with `LOCAL_LLM_AUTOSTART=0`.
- *Idle stop:* `start-llm` launches `idle-watch.ps1` (hidden, one instance via a named mutex). It stops the
  server after 20 minutes with no requests (`-IdleMinutes` / `LOCAL_LLM_IDLE_MINUTES`; 0 = never).
  "Activity" is the mtime of `D:\llm\logs\last-activity`, touched before every chunk, so long jobs aren't cut.
  Log: `D:\llm\logs\idle-watch.log`.
- *Two sessions at once:* a second `start-llm` while the model is still loading waits for it instead of
  starting another server.
- Run `stop-llm.cmd` yourself only to free the GPU right away (e.g. before a game).

If the start fails, the tools tell Claude to do the work itself.

Restart Claude Code (or open a new session) after first install so it picks up the MCP server; check with `/mcp`.

## Tools

- `local_extract(path, instructions, start_line=1, end_line=0, regex="", context_lines=5, paths=None)`:
  numbers every line, splits the file into chunks of ≤10k tokens (verified with the server's tokenizer, so
  nothing is cut off silently), asks the model for line ranges and notes as JSON (schema-constrained), then
  **quotes the cited lines from the file itself**, so the line numbers and text Claude sees are real and not
  model output. Always starts with `Coverage: processed lines A-B of N in K chunk(s); K/K chunks OK`. Any chunk
  that failed or hit the output cap is listed under `INCOMPLETE - re-read these ranges yourself`.
  - `regex`: Python regex prefilter. The model reads only matching lines ± `context_lines`; skipped stretches
    are marked in the slice, and the Coverage line states how many lines matched and were read. No match → the
    model isn't run (or started) at all. Use it for logs; leave it empty for code where you need full recall.
  - `path` may be a glob (`C:/repo/docs/**/*.md`), `paths` adds more; max 50 files, one section per file.
  - No `think` option any more (2026-11-17): llama.cpp drops the JSON schema when thinking is on, and the only
    real thinking call ran 560 s, hit the 8k output cap and returned nothing. Use `regex`/ranges instead.
  - The slice comes **before** the instructions in the prompt, so asking a second question about the same
    (single-chunk) file reuses the server's cached prompt and skips most of the prompt work.
- `local_generate(prompt, system?, max_tokens=2048, think=false, out_path="", overwrite=false)`: boilerplate,
  fixtures, synthetic data, docstrings. With `out_path` the text is written to that file (LF, UTF-8, a wrapping
  ``` fence removed and reported) and Claude gets a one-line receipt instead of the text, so generated content
  costs Claude no tokens. Refuses to replace an existing file unless `overwrite=true`. Warns if cut off.
- `local_status()`: up/down, model, context size, and offload totals split into **real work** and
  **benchmarks/tests** (test scripts set `LOCAL_LLM_BENCH=1`; older entries are classified by path and date).

### Command line (background jobs, scripts)

The same functions run without MCP, so Claude can start a long job with `run_in_background` and keep working,
and project scripts can call the model with no Claude in the loop:

```
local-extract.cmd <path|glob> "<instructions>" [--regex R] [--context N] [--start N] [--end N] [--out FILE]
local-generate.cmd --prompt-file F --out FILE [--system S] [--max-tokens N] [--overwrite]
local-status.cmd
```

Exit code 2 with the reason on stderr if the server is unavailable.

Limits (environment variables in the MCP registration's `env` block):
`LOCAL_LLM_MAX_FILE_MB` (64), `LOCAL_LLM_MAX_PROMPT_CHARS` (40000), `LOCAL_LLM_CHUNK_TOKENS` (10000),
`LOCAL_LLM_CHUNK_TIMEOUT_S` (600 per request; connect timeout 3 s), `LOCAL_LLM_MODEL` (`qwen3.8-27b`).
The 27B server runs with a 20k context, so chunk (10k) + output cap (4k, or 8k with think) must fit in it.
If you go back to the A3B (64k context) you can raise these, but keep chunks at 10k: see below.

Thinking is off by default (`chat_template_kwargs.enable_thinking=false`); pass `think=true` for harder
extraction jobs. Thinking text is separated by `--reasoning-format deepseek` and never returned.

**Throughput (27B):** about 400 prompt tokens/s and 15 generated tokens/s, so roughly 10k tokens/min end to
end on code (2,622-line Python file: 215 s), i.e. **about 700 code lines/minute**. Generation-heavy
`local_generate` jobs are about 3x slower than on the A3B (43 tok/s).

## Model switch (2026-11-10)

Test: `_pytest/fixtures.py` (2,622 lines), "list every top-level class and every line that raises",
scored against grep (13 classes, 25 raise sites incl. one bare `raise`).

| Model / setting | Classes | Raises found | Wrong hits | Time |
|---|---|---|---|---|
| A3B, 40k chunks (old default) | 13/13 | 11/25 | 0 | – |
| A3B, 10k chunks | 13/13 | 17/25 | 2 | 178 s |
| 27B IQ4_XS, `-ngl 99`, ctx 64k (spills 2.7 GB to shared memory) | 13/13 | 21/25 | 0 | 447 s |
| **27B IQ4_XS, `-ngl 61`, ctx 20k** | 13/13 | **21/25** | **0** | 215 s |

Big chunks make both models skim: the 40k-chunk A3B run missed every `NotImplementedError`/`AttributeError`.
Hence 10k chunks. The 27B also caught all `NotImplementedError` stubs the A3B missed, with no false hits.

27B placement sweep (5.8k-token code prompt, 200 generated tokens; ~12.5 GB of VRAM is free for the model
because dwm/Chrome hold the rest):

| `-ngl` | ctx | prompt tok/s | gen tok/s | VRAM | shared |
|---|---|---|---|---|---|
| 99 | 16k | 313 | 5.5 | 12.33 | 1.21 |
| 64 | 16k | 399 | 11.7 | 12.67 | 0.59 |
| 62 | 16k | 419 | 17.1 | 12.80 | 0.06 |
| 62 | 20k | 376 | 10.3 | 12.31 | 0.69 |
| **61** | **20k** | **403** | **15.0** | 12.74 | 0.06 |
| 60 | 16k | 375 | 13.9 | 12.44 | 0.06 |
| 60 | 24k | 391 | 13.5 | 12.69 | 0.07 |
| 58 | 24k | 367 | 11.4 | 12.28 | 0.07 |
| 54 | 16k | 331 | 8.9 | 11.39 | 0.06 |

Any spill into shared memory is far worse than putting a few layers on the CPU on purpose. Q4_K_M (15.3 GB)
and larger do not fit; IQ4_XS is the largest 4-bit build that does.

## Tuned flags and why (A3B; 27B flags are in start-llm.ps1 and the section above)

```
-c 65536 -np 1                     64k context, one slot (all KV for one request)
-ngl 99 --n-cpu-moe 17 --fit off   all layers on GPU except the MoE experts of the first 17 of 41 layers,
                                   which live in system RAM; --fit off so the tuned value is used as is
-fa on -ctk q8_0 -ctv q8_0         flash attention + 8-bit KV cache: halves KV VRAM, negligible quality loss
--load-mode none                   recommended by llama.cpp when experts are kept on CPU; +~8% gen speed vs mmap
--cache-prompt --cache-reuse 256   reuse the KV prefix across calls (the system prompt / repeated context)
--jinja --reasoning-format deepseek  model's own chat template; thinking split out of the answer
--host 127.0.0.1 --port 8089 --no-webui   localhost only, no browser UI
```

Why `--n-cpu-moe 17` and not 16: 16 was fastest when warm, but it is at the VRAM edge (14.2 GB of 16 GB, plus
the desktop). Anything below 16 spills into Windows **shared** GPU memory (system RAM over PCIe) and gets slow
and erratic. 17 costs about 5–8% and leaves about 0.5 GB more headroom for a browser or game.
Use `start-llm.ps1 -NCpuMoe 16` if the PC is otherwise idle.

## Benchmark (Vulkan, Q4_K_M, ctx 65536, q8_0 KV, flash attention, -np 1)

Ryzen 7 5800X3D, 48 GB DDR4, RX 7800 XT 16 GB, Adrenalin 26.10.1, llama.cpp b12211.
Prompt about 7.1k tokens unless noted, 256 generated tokens. VRAM = dedicated VRAM of the server process;
shared = spill into system RAM via the GPU (bad); RAM = peak working set.

| backend | n-cpu-moe | extra | ctx | prompt t/s | gen t/s | peak VRAM | shared | peak RAM | note |
|---|---|---|---|---|---|---|---|---|---|
| vulkan | `--fit on` (auto, ≈16.5) | | 64k | 314 | 40.7 | 14.10 GB | 0.10 | 19.6 GB | |
| vulkan | 14 | | 64k | 461 | 29.3 | 14.40 GB | **0.75** | 19.6 GB | spills; unstable (12.8 gen on another run) |
| vulkan | 15 | | 64k | 109 | 15.3 | 14.18 GB | **0.52** | 19.2 GB | spills |
| vulkan | 16 | | 64k | 429 | 43.8 | 14.16 GB | 0.09 | 18.6 GB | fastest, no headroom |
| vulkan | 17 | | 64k | 405 | 40.5 | 13.70 GB | 0.09 | 18.6 GB | |
| vulkan | 18 | | 64k | 372 | 37.7 | 13.25 GB | – | 18.5 GB | |
| vulkan | 20 | | 64k | 304 | 39.2 | 12.34 GB | – | 18.3 GB | |
| vulkan | 16 | 48k-token prompt | 64k | 413 | 42.1 | 14.24 GB | 0.09 | 19.5 GB | long-context check |
| vulkan | 17 | 48k-token prompt | 64k | 374 | 41.9 | 13.78 GB | 0.09 | 19.0 GB | long-context check |
| vulkan | 16 | `--load-mode none` | 64k | 432 | 45.5 | 14.16 GB | 0.09 | 18.6 GB | |
| **vulkan** | **17** | **`--load-mode none`** | **64k** | **401** | **43.7** | **13.70 GB** | **0.09** | **18.6 GB** | **chosen** |
| vulkan | 17 | `-b/-ub 2048` or `4096` | 64k | 410–416 | 27–44 | 13.71 GB | 0.09 | 18.8 GB | no gain, not used |
| rocm | – | | – | – | – | – | – | – | **no device found**, see below |

Raw rows: `bench-results.csv`. Re-run with `.\bench.ps1 -NCpuMoe 16,17,18 [-Extra "--load-mode","none"]`
(stop the server first; the benchmark uses the same port). The first run after a reboot is slower (cold file cache).

### ROCm vs Vulkan

The official `llama-b12211-bin-win-rocm-10.0-x64` build includes gfx1101 kernels, but its bundled HIP 7
runtime (`amdhip64_7.dll`) reports **no devices** with the Adrenalin 26.10.1 driver, and this PC has no
system HIP runtime. Making it work would need AMD's HIP SDK / ROCm-for-Windows driver stack (a system-wide
install), which was not done. Vulkan already reaches ~44 t/s generation; with experts partly on the CPU,
generation is mostly limited by RAM bandwidth, so ROCm would mainly help prompt speed, if at all.

## Logging / how much was offloaded

Each call appends one JSON line to `D:\llm\logs\delegate-calls.jsonl`:
`tool, input_bytes/input_chars, local_prompt_tokens, local_completion_tokens, output_chars,
output_tokens_est, seconds` (+ chunks, failed_chunks, hits for extract).
Tokens offloaded ≈ `local_prompt_tokens − output_tokens_est`. `local_status` prints the running totals.

```powershell
Get-Content D:\llm\logs\delegate-calls.jsonl | ConvertFrom-Json | Format-Table ts, tool, local_prompt_tokens, output_tokens_est, seconds
```

## Troubleshooting

**Out of memory / slow, erratic speed:** check shared GPU memory in Task Manager → Performance → GPU →
"Shared GPU memory" while the server runs. If it is more than a few hundred MB above idle, VRAM is overflowing.
Close GPU-heavy apps or start with a higher `-NCpuMoe` (18, 20). If `llama-server.log` shows an allocation
failure at load, do the same. System RAM: the CPU-side experts plus KV need about 19 GB, so keep about 20 GB free.

**CPU fallback (no GPU):** `start-llm` warns if dedicated VRAM is under 8 GB. Check
`D:\llm\bin\vulkan\llama-server.exe --list-devices`; it must list `Vulkan0: AMD Radeon RX 7800 XT`.
If not: update or reinstall the Adrenalin driver (Vulkan ships with it), and make sure you're running the
`bin\vulkan` build, not a CPU build. Generation under ~15 t/s with 0 VRAM means CPU-only.

**Context overflow:** `local_extract` chunks automatically and never truncates silently: check the
`Coverage:` line and any `INCOMPLETE` list. A single line longer than a chunk is cut and marked
`[LINE TRUNCATED FOR LOCAL MODEL]`. For `local_generate`, prompts over 150k characters are rejected; if
the server returns HTTP 400 "exceeds the available context size", shorten the prompt. If output ends with
`[WARNING: output was cut off ...]`, raise `max_tokens`.

**Tool says LOCAL LLM UNAVAILABLE:** the server isn't running (run `start-llm.cmd`) or it crashed (see
`D:\llm\logs\llama-server.log`). Claude falls back to doing the work itself.

**MCP server not showing in Claude Code:** run `/mcp` in a terminal session. Test manually:
`uv run --script D:\llm\local-delegate\local_llm_mcp.py` should start and wait on stdin (Ctrl+C to quit).

## Tests (`tests\`)

- `make_log.py`: synthetic 50k-line log with 6 planted incidents (ground truth in `*.truth.json`).
- `run_extract.py <log> [start] [end]`: runs `local_extract` and scores it against the ground truth.
- `test_mcp_client.py status|fixtures|fallback`: end-to-end over MCP stdio, launched from the
  `~/.claude.json` entry.

Run with: `uv run --no-project --with "mcp>=2.3,<3" --with httpx --with pytest python -I tests\<script>`.

### Results (2026-11-09)

| Test | Result |
|---|---|
| 1. `local_extract` on 50,000-line synthetic log, 6 planted incidents (ERROR, 4-line stack trace, FATAL, failure hidden in an INFO line, ERROR, CRITICAL on line 49,990) | **6/6 found, 6/6 exact line numbers, 0 false hits.** `Coverage: processed lines 1-50,000 of 50,000 in 46 chunk(s); 46/46 chunks OK.` 1.72M tokens read locally, about 2.2k tokens returned. **Took 75 min** (4,483 s). |
| 1b. Same on slices 7,000–8,000 (1 chunk) and 6,000–9,400 (3 chunks) | 1/1 found, exact line, 0 false hits; 88 s and 295 s |
| 2. `local_generate`: pytest fixtures for `parse_amount()` (over MCP, then run) | 17 cases generated, **16 pass**. The failing case expected `"$0.005"` → `0.01`, but `Decimal.quantize` uses banker's rounding (→ `0.00`). It's a plausible-looking wrong assumption, and the reason generated fixtures must be reviewed. |
| 3. Server stopped → fallback | `local_extract` / `local_generate` return `is_error=true` with `LOCAL LLM UNAVAILABLE: cannot reach http://127.0.0.1:8089 (ConnectError). Do this task yourself instead...`; `local_status` reports `DOWN`. Failed calls are logged with `ok: false`. |

Sample call-log entries:

```
{"tool": "local_extract", "lines": "1-50000/50000", "chunks": 46, "failed_chunks": 0, "local_prompt_tokens": 1720697, "local_completion_tokens": 2337, "output_chars": 8727, "output_tokens_est": 2181, "hits": 6, "seconds": 4483.0}
{"tool": "local_generate", "input_chars": 992, "local_prompt_tokens": 285, "local_completion_tokens": 347, "output_chars": 957, "output_tokens_est": 239, "seconds": 76.6}
{"tool": "local_generate", "ok": false, "error": "LOCAL LLM UNAVAILABLE: cannot reach http://127.0.0.1:8089 (ConnectError)...", "seconds": 2.04, "input_chars": 6}
```

(The 76.6 s generate call was queued behind the 50k-line extract; the server handles one request at a time.)

The 50k-line test output was trimmed afterwards: when some chunks have hits, the "nothing relevant" summaries of the
other chunks are replaced by a one-line count, which saved about 1.8k tokens in that test.

## Uninstall

1. `stop-llm.cmd`
2. Remove the `local-llm` entry from `mcpServers` in `%USERPROFILE%\.claude.json` (or restore the backup
   `claude.json.backup-*` in this folder if nothing else changed since).
3. Delete the "Local LLM delegation" section from `%USERPROFILE%\.claude\CLAUDE.md` (the file was created
   by this setup, so it can be deleted if it contains nothing else).
4. Delete `D:\llm` (model, binaries, logs, these scripts).
5. Optional: `uv cache clean` to drop the cached `mcp`/`httpx` packages. (The uv-managed Python 3.13 it ran
   on was already installed before this setup; leave it.)

Nothing else was installed: no drivers, SDKs, PATH or environment changes, services, or admin actions.
