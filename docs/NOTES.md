# local-delegate: engineering notes

A dated log of how this setup was built, measured and tuned, kept as written on the original PC (paths like
`D:\llm` and the hardware are that machine's). Start with the [README](../README.md) for an overview.

## Overview (as first written)

Claude Code stays on Anthropic. This adds an MCP server (`local-llm`) that Claude can hand bulk
reading and boilerplate to, plus two terminal commands (`ai`, `qcode`) to use the model directly. The work
runs on a local **Qwen4-35B-A3B** model on this PC (since 2026-12-07; before that Qwen3.8-27B, see
"Qwen4 vs 27B (2026-12-07)" below).

| Piece | Where |
|---|---|
| Model (default) | `D:\llm\models\qwen4\Qwen4-35B-A3B-UD-Q4_K_XL-0000{1,2}-of-00002.gguf` (unsloth/Qwen4-35B-A3B-GGUF, 23.0 + 10.7 GB; shard 2 is the n-gram table) + `mmproj-F16.gguf` (vision, 0.84 GB), alias `qwen4-35b-a3b` |
| Model (alternative) | `D:\llm\models\Qwen3.8-27B-UD-IQ4_XS.gguf` (13.27 GB), alias `qwen3.8-27b`: `start-llm.ps1 -Model 27b` |
| llama.cpp | `D:\llm\bin\vulkan-b13042` (b13042 Vulkan build; needed for Qwen4's `qwen4exp` arch), `D:\llm\bin\vulkan` (b12211; used for the 27B). The b12211 ROCm build did not run (see "ROCm vs Vulkan") and was removed on 2026-12-10. |
| Terminal | `D:\llm\local-delegate\cli` (on the user PATH): `ai` (chat/questions), `qcode` (Qwen Code agent; npm global `@qwen-code/qwen-code`, config `%USERPROFILE%\.qwen\settings.json`) |
| Server | `http://127.0.0.1:8089` (localhost only) |
| MCP server | `local_llm_mcp.py` (Python, run by `uv`, deps declared inline: `mcp>=2.3,<3`, `httpx`) |
| Registration | user scope in `%USERPROFILE%\.claude.json` → `mcpServers.local-llm` (backup of the original: `claude.json.backup-*`) |
| Rules for Claude | `%USERPROFILE%\.claude\CLAUDE.md` |
| Call log | `D:\llm\logs\delegate-calls.jsonl` |
| Server log | `D:\llm\logs\llama-server.log` |

## Start / stop

```
D:\llm\local-delegate\start-llm.cmd      (Qwen4, 256k ctx, vision on; or .\start-llm.ps1 -Model 27b [-Ngl 59] [-Vision])
D:\llm\local-delegate\stop-llm.cmd
```

The Qwen4-specific checks and retries are in "Qwen4 tuning (2026-12-06)". The 27B notes below still apply when
running `-Model 27b`.

`start-llm` waits for `/health`, then checks how much **dedicated VRAM the server process** holds and
warns if it is too low (a CPU fallback: under 10 GB, or 4 GB for qwen4, which keeps its experts in RAM and
holds ~9.9 GB when healthy). For the 27B it also warns if more than 0.3 GB **spilled into shared
GPU memory**; that cuts generation from ~15 to ~5 tok/s. Fix: close VRAM-heavy apps (games, many Chrome tabs)
or restart with a lower `-Ngl`. Normal (since 2026-11-19: all 65 layers + MTP, 32k ctx): about 14.7–14.8 GB
dedicated, ~0.15 GB shared. If other apps hold too much VRAM, `start-llm` now retries on its own with 63, 61,
then 59 GPU layers (see "Tuning (2026-11-19)").

**Automatic lifecycle (since 2026-11-16).** You normally never run these by hand:
- *On demand:* if the server is down, the first `local_extract`/`local_generate` call runs `start-llm.ps1`
  itself (13 s measured with the file cache warm, longer after a reboot) and says so at the top of its result.
  Output of that start goes to `D:\llm\logs\autostart.log`. Disable with `LOCAL_LLM_AUTOSTART=0`.
- *Idle stop:* `start-llm` launches `idle-watch.ps1` (hidden, one instance via a named mutex). It stops the
  server after 2 hours with no requests (since 2026-12-11; was 20 min) (`-IdleMinutes` / `LOCAL_LLM_IDLE_MINUTES`; 0 = never).
  "Activity" is the mtime of `D:\llm\logs\last-activity`, touched before every chunk, so long jobs aren't cut.
  Log: `D:\llm\logs\idle-watch.log`.
- *Two sessions at once:* a second `start-llm` while the model is still loading waits for it instead of
  starting another server.
- Run `stop-llm.cmd` yourself only to free the GPU right away (e.g. before a game).

If the start fails, the tools tell Claude to do the work itself.

Restart Claude Code (or open a new session) after first install so it picks up the MCP server; check with `/mcp`.

## Tools

- `local_extract(path, instructions, start_line=1, end_line=0, regex="", context_lines=5, paths=None)`:
  numbers every line, splits the file into chunks of ≤8k tokens (verified with the server's tokenizer, so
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
`LOCAL_LLM_MAX_FILE_MB` (64), `LOCAL_LLM_MAX_PROMPT_CHARS` (40000), `LOCAL_LLM_CHUNK_TOKENS` (8000, also set in the registration's `env`),
`LOCAL_LLM_CHUNK_TIMEOUT_S` (600 per request; connect timeout 3 s), `LOCAL_LLM_MODEL` (`qwen4-35b-a3b`; a label only, the server answers with whatever model it loaded).
The 27B server runs with a 32k context (20k until 2026-11-19), so chunk (8k) + output cap (4k, or 8k with
think) fit with room to spare. Bigger chunks make the model skim: see "Chunk size (2026-11-19)" below.

Thinking is off by default (`chat_template_kwargs.enable_thinking=false`); pass `think=true` for harder
extraction jobs. Thinking text is separated by `--reasoning-format deepseek` and never returned.

**Throughput (27B, since 2026-11-19):** about 475 prompt tokens/s and 43–48 generated tokens/s (all layers
on the GPU + MTP; was 400 / 15). The "about 700 code lines/minute" figure below and in CLAUDE.md dates from
the old 15 tok/s setup and has not been re-measured; extraction is prompt-bound, so expect a smaller gain
there than for generation-heavy `local_generate` jobs.

## Terminal use: `ai` and `qcode` (2026-12-06)

Both are in `D:\llm\local-delegate\cli`, which is on the user PATH (open a new terminal after install). Since
2026-12-15 both go through the Telegram bot's gate (127.0.0.1:8090) when the bot runs. They take turns with
Telegram users and Claude Code; being streamed (someone waits at the terminal), their requests may also go during
a long Telegram job's breaks. The bot starts the model when needed, and while it is switched off (`/off`) they say
so and exit instead of starting it. Without the bot, `ai` starts the server itself unless `telegram\config.json`
says `/off`; `qcode` starts the bot's scheduled task instead (Qwen Code only knows the gate's address). Both touch
`logs\last-activity` every 60 s while they work, so the idle watcher never stops the server under them. When you
close them, the normal 2-hour idle stop applies.

```
ai                                   chat REPL (/think toggles reasoning, /reset, /exit)
ai "question"                        one answer, streamed
ai -t "harder question"              with thinking (shown dimmed)
ai -f notes.md "summarize"           attach a file (repeatable); piped stdin is attached too:  git diff | ai "review"
ai -i screenshot.png "what is this"  attach an image (Qwen4 has vision always on)
qcode                                Qwen Code, the interactive terminal coding agent, in the current folder
qcode "add a --dry-run flag" --approval-mode yolo    one-shot, headless-ish (see `qwen --help`)
```

- `ai.py` is standard-library Python. It uses the Qwen-recommended sampling (no-think temp 0.7 / top_p 0.8 /
  presence 1.5; think temp 1.0 / top_p 0.95).
- `qcode.ps1` reads the loaded model's id from `/v1/models` and passes it as `-m`, so it works with either model.
  Usage statistics and telemetry are off, both in `settings.json` and through environment variables.
- Qwen Code providers are in `%USERPROFILE%\.qwen\settings.json`. Two entries point at the gate,
  `http://127.0.0.1:8090/v1` (the server itself, `:8089`, before 2026-12-15; a provider's `baseUrl` beats both
  `--openai-base-url` and `OPENAI_BASE_URL`, so the settings file is the only switch):
  - `qwen4-35b-a3b`: 256k context (128k before 2026-12-11), vision.
  - `qwen3.8-27b`: 48k context. Use it only after `start-llm -Model 27b -Ctx 49152`.

## Qwen4 vs 27B (2026-12-07)

Run on the use-case suite in `tests\usecases` (below). Each model ran on its own tuned server. The 27B ran at
48k ctx, plus a separate `-Vision` server for the vision row. Qwen4 ran on one server with 128k ctx and vision.

| Task (what it stands for) | Qwen3.8-27B IQ4_XS | **Qwen4-35B-A3B Q4_K_XL** |
|---|---|---|
| extract_code: `local_extract` recall on pytest sources (186 items) | 178, 1 wrong, 623 s | **183, 1 wrong, 379 s** |
| extract_log: planted incidents | 2/2, 355 s | 2/2, **219 s** |
| codegen: 7 small modules via `local_generate`, hidden tests | 5/7 | 5/7 (different misses) |
| docname: doc_namer on 9 synthetic documents (34 checks) | 31/34 | **33/34** |
| vision: photo/screenshot names, graded by eye (14) | 14/14 accurate, 12/14 follow rules, 4.5 s/img | 14/14 accurate, 12/14 follow rules, 8.2 s/img |
| tools: assistant function calling (10) | **10/10** | 9/10 (one call for "Paris and Tokyo") |
| reason: thinking-mode word problems (8) | 8/8, 411 tok/question | 8/8, 509 tok/question |
| longctx: 6 needles in household-treasury source | 24k 6/6 (48k max) | 24k 6/6, **60k 6/6**; 120k see below |
| docfill: household-treasury `doc:local` on 2 stripped files | 2/2, 55/55 blanks | 1/2 + 31/31 blanks (the other request hit the busy server after the 120k timeout) |
| agent: Qwen Code headless, 4 repo tasks with hidden checks | 4/4, 148–1203 s (1 hit wall time) | **4/4, 66–197 s** |

**Decision: Qwen4 is the default for everything.** That covers the MCP tools, `ai`, `qcode`, and the
file-organizer scripts, which send to whatever the server has loaded.
- Accuracy is equal or better on every task except one function-calling case.
- Prompt-heavy work is 1.6× faster (extraction), and agent work is 2–6× faster.
- One server covers vision, 128k context and the agent, so there is no restart to switch modes.
- The 27B stays on disk as `-Model 27b`.
- MCP limits are unchanged: 8k chunks were the best size in "Chunk size" below, and `MAX_PROMPT_CHARS` 40k
  is still well within context.

**Long prompts (over ~50–60k tokens) are slow.** The attention buffer grows with prompt depth and lives in
shared GPU memory, which is system RAM; next to the ~34 GB model, that runs the 48 GB PC out of RAM (see the
2026-12-09 sweep). Measured with a 1-token completion, prompt cache off
(`tests\usecases\probe_prefill.py 60000 90000 120000`):

| prompt tokens | prefill tok/s | peak shared GPU memory |
|---|---|---|
| 52k | 626 | 3.2 GB |
| 86k | 349 | 4.0 GB |
| 106k | 106 | 4.3 GB (17 min) |

A 120k request in the suite timed out at 30 min. For whole-repo questions, stay under ~60k tokens or expect
long waits. The 2026-12-09 sweep (below) found the real limit is system RAM, and `-Ubatch 2048` doesn't help.

## Qwen4 tuning (2026-12-06)

Qwen4-35B-A3B has 40 layers and 256 experts (8 routed + 1 shared active). It uses hybrid Gated DeltaNet plus
sparse attention, has built-in MTP, and carries a 20B-parameter n-gram "engram" table (GGUF shard 2). Measured with
`bench.ps1 -ModelPath ... -BinDir vulkan-b13042` (6.9k-token prompt, 200 generated, greedy).
Raw rows: `bench-qwen4-results.csv`.

| Setting (ctx 64k unless noted) | prompt tok/s | gen tok/s | VRAM | shared |
|---|---|---|---|---|
| `--n-cpu-moe 20` + MTP | 53 | 19.4 | 14.69 | 1.11 (spills) |
| same + `--moe-cache-mib 2048` | 53 | 8.4 | 14.69 | 3.09 |
| `--fit on` | 113 | 7.7 | 14.76 | 13.35 |
| `--n-cpu-moe 30` + MTP | 149 | 40.5 | 10.27 | 0.26 |
| **same + `-b 4096 -ub 4096`** | **524** | **40.8** | 12.65 | 0.87 |
| ncmoe 28 / 32, ub 4096 | 554 / 496 | 42.6 / 40.6 | 13.75 / 11.55 | 0.87 |
| ncmoe 30, ub 4096, + mmproj, 96k ctx | 464 | 39.5 | 14.64 | 2.20 (spills) |
| **ncmoe 34, ub 4096, + mmproj, 128k ctx (default; plus `--load-mode none` since 12-09)** | **466** | **37.7** | 14.61 | 1.12 |
| ncmoe 36, same | 445 | 35.6 | 13.51 | 1.12 |
| ncmoe 30, + mmproj, 256k ctx | 345 | 33.1 | 14.76 | 9.44 (spills) |

- **`-ot per_layer_token_embd=CPU`** keeps the 10.7 GB n-gram table off the GPU. It is a lookup, not a matmul, so the
  CPU side is fine for it. It is memory-mapped and read from the SSD on demand, not held in RAM: see
  "Qwen4 context and n-gram table (2026-12-11)".
- **`-b/-ub 4096` tripled prompt speed.** Experts kept in RAM are streamed to the GPU once per batch, so bigger
  batches amortize the PCIe copy. The cost is a fixed ~0.87 GB buffer in shared memory, which is harmless. It
  grows with ctx, ~0.25 GB per extra 64k, and `start-llm` allows for it when checking for a spill.
- `--moe-cache-mib` and `--fit on` both spilled and are not used. `-t 8` made no difference.
- `start-llm -Model qwen4` retries with `--n-cpu-moe` 36, 38, then 40 if other apps hold VRAM and the start spills.
- Generation is about the same as the 27B's (38 vs 44 tok/s). On this card, Qwen4 buys context, vision and
  prompt speed, not the 3–4× generation speedup reported on GPUs that hold all experts.

## Qwen4 sweep (2026-12-09): `--load-mode none` is now on

`tests\sweep-qwen4-2026-12-09.ps1` runs `bench.ps1` (6.9k-token prompt, 200 generated tokens). Rows are tagged
`-sweep1209` in `bench-qwen4-results.csv`. On this day other apps held about 2.2 GB of VRAM (dwm 1.5 GB), so
the baseline came out lower than on 12-06.

| Candidate | prompt tok/s | gen tok/s | shared |
|---|---|---|---|
| 128k, ncmoe 34, ub 4096, MTP 2 (old default) | 416 | 33.6 | 2.62 |
| same, `-ub 2048` | 297 | 33.9 | 0.74 |
| **same, `--load-mode none` (new default)** | **775** | 33.4 | 19.16* |
| same, MTP draft 3 | 443 | 28.2 | 2.37 |
| 64k, ncmoe 28 | 520 | 38.1 | 2.45 |
| 64k, ncmoe 28, `--load-mode none` | 866 | 36.9 | 15.95* |

\* Not a spill. With `--load-mode none` the RAM-side experts go into pinned, GPU-visible system memory, which
Windows counts as "shared". That is about 0.485 GB per RAM-side layer, and `start-llm` adds it to the spill
threshold. The GPU reads pinned memory over PCIe directly, with no staging copy, so prompt speed nearly doubles.
`-Mmap` restores the old behaviour.

On the real tasks, compared with 12-07 (mmap), even though the server had to fall back to ncmoe 36 that day:
- extract_code: 356 s, against 379 s
- extract_log: 180 s, against 219 s
- docfill: 2/2 in 162 s
- agent tasks: 66–117 s, against 66–197 s

Not adopted:
- `-ub 2048` was slower everywhere.
- MTP draft 3 lowered generation speed.
- The 64k profile (`-Ctx 65536 -NCpuMoe 28`) is about 12% faster but drops the 64k–128k range. Use it when
  you never send prompts that long.

**Long prompts are limited by system RAM, not GPU flags.** Same-day probes (`probe_prefill.py`):

| prompt tokens | mmap | `--load-mode none` |
|---|---|---|
| 52k | 82 tok/s | 79 tok/s |
| 86k | 195 tok/s | 111 tok/s |
| 106k | 103 tok/s | 46 tok/s |

Free RAM fell to 2.1 GB (mmap) and 6.8 GB (none). The attention buffer grows with prompt depth, and it lives in
shared GPU memory, which is system RAM. Together with the ~34 GB model, that pushes the machine into paging. On
12-06, with more RAM free, 52k ran at 626 tok/s. A fresh prompt past ~50k tokens is a coffee-break job either
way. Agent sessions are unaffected because each turn reuses the cached prefix.

## Qwen4 context and n-gram table (2026-12-11): 256k ctx, table on the SSD, 2 h idle stop

**N-gram table on the SSD.** `-lv 4` shows that since `--load-mode none` (12-09) the 10.7 GB `per_layer_token_embd`
table was already memory-mapped (`CPU_Mapped`, "lazy read enabled"): `--lazy-mode auto` does that for any tensor
over 4 GiB, and it works with `--load-mode none` even though `--help` says lazy mode needs mmap. Only the RAM-side
experts go to pinned memory (`Vulkan_Host`). `start-llm` now passes `--lazy-mode on` explicitly so this no longer
hangs on the 4 GiB threshold. Rows are read from the NVMe on demand and Windows keeps hot rows in its file cache
(reclaimable, so it gives way under memory pressure). `-NgramInRam` (`--lazy-mode off`) makes it resident again.
Not to be confused with `--load-mode mmap --lazy-mode on` (experts mmapped too): that one is 1.7x slower on
prompts and hung once at 28k tokens of a 52k prompt (`bench-ngram-results.jsonl`, 12-11 01:39).

**Context 128k -> 256k at the same speed.** At startup, llama.cpp reserves compute buffers of about ubatch x ctx
(the sparse-attention indexer scores every cached token for each batch token), and the MTP draft context reserved
one as big as the main one (2.3 GB at 128k, 4.1 GB at 256k) although it only drafts 2 tokens.
`--spec-draft-n-ubatch 256` shrinks that to 0.3 GB. The KV cache itself is small (10 of 40 layers keep one:
1.7 GB at 128k incl. the indexer keys). The model's native context is 1M (`n_ctx_train` 1048576).

Startup sweep (`--load-mode none --lazy-mode on`; "spill" = shared memory beyond pinned experts + host buffers),
then a 5.7k-token prompt + 200 generated, cache off:

| ctx | ncmoe | ubatch | draft ub | VRAM | spill | prompt tok/s | gen tok/s |
|---|---|---|---|---|---|---|---|
| 128k (old default) | 34 | 4096 | = ub | 14.37 | none | 730 | 33.7 |
| 256k | 34 | 4096 | = ub | 14.93 | 5.1 GB | | |
| 256k | 40 | 4096 | = ub | 14.76 | 2.0 GB | | |
| 256k | 34 | 4096 | 256 | 14.92 | ~1.4 GB | | |
| **256k (new default)** | **36** | **4096** | **256** | **14.35** | **none** | **698** | **33.3** |
| 256k | 36 | 2048 | 256 | 12.93 | none | 555 | 31.0 |
| 384k (`-Ctx 393216`) | 36 | 2048 (auto) | 256 | 14.90 | none | 556 | 30.9 |
| 512k | 38 | 2048 | 256 | 14.97 | 3.1 GB | | |
| 512k | 40 | 2048 | = ub | 14.62 | 5.8 GB | | |

- Past 256k the 4096 batch no longer fits, so `start-llm` picks `-ub 2048` above 262144 (override with `-Ubatch`).
  384k works but costs ~24% prompt and ~8% generation speed on every request; 512k spills. Hence 256k.
- The spill check now counts 0.5 GB of pinned memory per RAM-side layer (measured 0.55 GB/layer at 34->36) and
  retries only up to ncmoe 40.

**Deep fresh prompts freeze for ~2 min at a time (pre-existing, not caused by the SSD table).** A fresh ~170k-token
prompt ran at 900 -> 765 tok/s up to 36k tokens, then sat at 0% CPU, 0% GPU, no disk I/O and 17 GB free RAM for
~133 s, ran a few batches, froze again ~144 s at 49k, and so on. The same prompt with `-NgramInRam` froze at the same
depths (135 s at ~36k, 144 s at ~49k; 68k tokens in 374 s = 183 tok/s). So the freezes come from something else (no
paging, nothing busy: it looks like a timeout or wait in the Vulkan driver / WDDM). This also explains the 12-09
"RAM-limited" long-prompt numbers (79 tok/s at 52k). Until it is found: fresh prompts under ~35k tokens are
unaffected; deeper fresh prompts work but expect +2 min per freeze. Agent sessions grow their context a few
thousand tokens per turn from the prompt cache; whether they hit the freezes at the same depths is untested.

**Idle stop 20 min -> 2 h.** Defaults changed in `start-llm.ps1`, `idle-watch.ps1`, `local_llm_mcp.py` and
`telegram\bot.py` (its help texts follow `LOCAL_LLM_IDLE_MINUTES`). The watcher takes its limit when it starts,
so a change needs a server restart; MCP clients pick it up in new Claude sessions, the bot on `bot.cmd --stop`/`--start`.

### Update, same day: the "freezes" were a GPU memory spill; ncmoe 40; bot compaction raised

- **Cause found.** At ncmoe 36 the start fit (14.35 GB VRAM), but filling a long context made Windows (WDDM)
  move ~1.9 GB of the model's GPU allocations into shared memory: "shared usage" rose 19.54 → 21.42 GB, and each
  4k prompt chunk went from ~5 s to 74-147 s. A 49k-token fresh prompt took 829 s, and the same again on a
  second run (no warm-up effect). The start-time spill check can't see it: VRAM is committed lazily.
- **Fix: `-NCpuMoe 40` is the default** (12.99 GB VRAM at start). Same 49k prompt: 76 s, a steady ~6 s per chunk,
  shared +0.2 GB; output 29.6 tok/s at that depth (33 at shallow depth).
- **Still near the edge.** A 126k-token fresh prompt: smooth ~600 tok/s to 106k, but one or two stalls of 3-4 min
  each, at random depths (run 1 at 106k and at the end, 11.4 min; run 2 at 12-24k, 6.7 min). Without stalls it
  takes ~3.5 min. Output at 126k: 28.6 tok/s.
- **Image encoder on the CPU is the default** (`--no-mmproj-offload`; `-VisionOnGpu` restores it). It frees
  1.1 GB (11.91 GB VRAM at start). The 126k prompt then ran clean twice: 230 s and 208 s (~600 tok/s), no
  stalls, shared +0.2 GB; output 25.6-26.4 tok/s at that depth. Cost: a 1600x1200 photo takes 32.8 s to read
  instead of 5.4 s (5 photos in one message: ~2.7 min). `-Ctx 393216` is untested at this setting.
- **Telegram bot compaction raised to match** (`bot.py`): summarize at 560k characters (~140-170k tokens),
  keep the newest 100k characters word for word, summary up to 4000 tokens; hard cap 640k, request cap 760k.
  Chats grow through the prompt cache, so a turn only reads what's new. A full re-read (another person's turn in
  between, a `/think` switch, a restart) of a chat near the limit takes ~4-7 min.

## Use-case test suite (`tests\usecases`, 2026-12-06)

The tasks come from how this setup is actually used: Claude offload, file-organizer naming, household-treasury
doc-fill, plus the terminal assistant and coding agent. Every task is scored automatically against ground
truth, except the vision names, which are graded by eye on `contact_sheet.jpg`. Rows are appended to
`tests\usecases\results.csv`, and model outputs go to `tests\usecases\out\<tag>\`.

```
uv run --quiet --with httpx --with pillow --with pillow-heif --with "mcp>=2.3,<3" python tests/usecases/eval_usecases.py --tag NAME [--tasks extract_code,codegen,...]
uv run --quiet python tests/usecases/agent_eval.py --tag NAME --model <alias>
```

- `eval_usecases.py` covers `extract_code`, `extract_log`, `codegen`, `docname`, `vision`, `tools`, `reason`,
  `longctx` and `docfill`. It needs the server already running (autostart is off). `vision` is skipped if the
  server has no mmproj. `docfill` writes `__eval_docfill_*` temp files into household-treasury and deletes them.
- `agent_eval.py` runs Qwen Code on 4 throwaway git repos in %TEMP%: a Python feature, a date bugfix, a Node
  CLI flag and a rename refactor. Hidden checks run afterwards. It keeps the server alive with a heartbeat.
- `vision_set.json`/`contact_sheet.jpg` (private, not in the public repo) hold 14 of the user's photos and screenshots
  (`pick_vision_set.py`). Images whose names suggest IDs or financial documents are excluded.
- Each oracle was checked against a reference solution before use. A 1–2 item difference is within noise.

## Tuning (2026-11-19)

`bench.ps1` (rewritten for the 27B) with a ~6.9k-token code prompt, 200 generated tokens, greedy.
Results: `bench-27b-results.csv`. Only ~0.3–2 GB of VRAM was held by other apps during these runs.

At 20k context:

| Setting | Gen tok/s | Prompt tok/s | VRAM |
|---|---|---|---|
| old default: `-ngl 61` | 13.1 | 378 | 12.75 |
| `-ngl 63` | 16.6 | 429 | 13.15 |
| `-ngl 65` (all layers) | 27.1 | 498 | 13.51 |
| **`-ngl 65` + `--spec-type draft-mtp --spec-draft-n-max 2`** | **44.2** | 473 | 14.35 |
| same, draft 3 (default) | 42.8 | 474 | 14.50 |
| same, draft 4 | 20.8 | 472 | 14.67 |
| MTP + `ngram-mod` | 42.9 | 474 | 14.50 |
| `ngram-mod` alone | 27.3 | 490 | 13.51 |
| MTP + `-ub 1024` | 42.8 | 488 | 14.79 |
| MTP, `-t 8` / `-t 16` | no change (nothing runs on the CPU at 65 layers) | | |

- **MTP**: the GGUF contains the model's multi-token-prediction layer (`blk.64`, previously logged as "unused
  tensor"). `draft-mtp` uses it as a built-in draft model: no extra download, output is verified by the main
  model so greedy results are unchanged, ~70–80% of drafts accepted.
- **All layers on the GPU** only became possible because other apps were holding less VRAM than on
  2026-11-10. When they hold more, `start-llm` falls back to fewer layers (each layer on the CPU costs a lot).

Context sweep (same flags; for each size, the most GPU layers that don't spill):

| ctx | GPU layers | Gen tok/s | Prompt tok/s | VRAM | shared |
|---|---|---|---|---|---|
| 8k | 65 | 42.9 | 474 | 13.92 | 0.12 |
| 16k | 65 | 44.3 | 474 | 14.20 | 0.14 |
| 20k (default until 2026-11-19) | 65 | 43.7 | 474 | 14.35 | 0.15 |
| **32k (default)** | 65 | 44.3 | 474 | 14.82 | 0.17 |
| 48k | 65 | 44.0 | 440 | 15.42 | 0.23 |
| 64k | 62 | 26.7 | 424 | 15.42 | 0.26 |
| 96k | 56 | 14.8 | 350 | 15.39 | 0.30 |
| 128k | 50 | 10.2 | 304 | 15.25 | 0.36 |
| 192k | 42 | 8.0 | 254 | 15.22 | 0.48 |
| 256k (model max) | 35 | 6.7 | 219 | 15.20 | 0.61 |

The KV cache is small (~30 KB/token at q8_0, since only some layers use full attention), but above 48k it
still pushes layers off the GPU. Speeds were measured with a ~7k-token prompt, not a full context; with
the context actually filled, every row gets slower. Some buffers always sit in shared GPU memory and grow
with ctx (~0.25 GB at 96k, 0.56 GB at 256k even at `-ngl 0`), so the spill check compares against that floor.

## Chunk size (2026-11-19)

`tests/chunk_sweep.py` runs `local_extract` at each `CHUNK_TOKENS` on tasks with exact ground truth (ast /
planted incidents), 27B + MTP, 32k ctx. Inputs are copies of pytest 9.2.0 files in `tests/corpus`. Raw rows:
`tests/chunk_sweep.csv`, model outputs: `tests/chunk_sweep_out/`.

| chunk | class + raise, whole file (38) | same, from lines 301 / 701 (60) | total (98) | defs (88) | log incidents (2) | wrong hits |
|---|---|---|---|---|---|---|
| 4k | 36 | – | – | 88 | 2 | 0 |
| 6k | 34 | – | – | 87 | 2 | 0 |
| **8k** | **38** | **58** | **96** | 88 | 2 | 1 |
| 10k (old) | 36 | 51 | 87 | 88 | 2 | 0 |
| 12k | 37 | 55 | 92 | 88 | 2 | 0 |
| 16k | 34 | – | – | 88 | 2 | 0 |
| 20k | 36 | – | – | 88 | 2 | 1 |
| 24k | 33 | – | – | 88 | 2 | 0 |

- Time is the same at every size (~130 s per file, ~340 s for 4,000 log lines): extraction is bound by prompt
  speed, so smaller chunks cost nothing.
- Finding `def` lines and log incidents is easy at any size; the sizes only differ on the "every raise" task,
  where 16k+ starts skimming. 4k/6k were not better than 8k (less surrounding context per chunk).
- `fail(...)` calls (pytest's raising helper) are neither required nor counted wrong.
- Each row is one run at temperature 0, so 1–2 items is within noise; the 8k lead held up with shifted chunk boundaries.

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
--cache-prompt --cache-reuse 256   reuse the KV prefix across calls (the system prompt / repeated context);
                                   --cache-reuse only without vision: llama.cpp turns it off with a projector
--jinja --reasoning-format deepseek  model's own chat template; thinking split out of the answer
--cors-origins localhost           web pages can't read the server's replies (the default let any site)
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
(Qwen4 with the default `--load-mode none` always shows ~17–19 GB there: that's the pinned experts, not an
overflow. `start-llm`'s OK/warning line accounts for it.)
Close GPU-heavy apps or start with a higher `-NCpuMoe` (18, 20). If `llama-server.log` shows an allocation
failure at load, do the same. System RAM: the CPU-side experts plus KV need about 19 GB, so keep about 20 GB free.

**CPU fallback (no GPU):** `start-llm` warns if dedicated VRAM is under 10 GB (4 GB for qwen4). Check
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

## Vision mode (2026-12-05)
- (27B only; Qwen4 always loads its own `models\qwen4\mmproj-F16.gguf`.)
  `start-llm.ps1 -Model 27b -Vision` loads `models\mmproj-F16.gguf` (0.86 GB, unsloth/Qwen3.8-27B-GGUF) so the model reads images.
  It fits 16 GB by turning MTP off and using a 16k context: ~14.4 GB VRAM, ~0.06 GB shared. 16k still fits
  `local_extract` (8k chunks + 4k output), so MCP calls can share a vision server.
- Scripts that call `http://127.0.0.1:8089` directly (not through the MCP server) must touch `logs\last-activity`
  before each request, or `idle-watch.ps1` stops the server after the idle limit (2 h) mid-job. Reference client with heartbeat,
  auto-start and retry: `C:\dev\file-organizer\vision_name.py` (`post()`).
- When auto-starting from a script, give `start-llm.ps1` no output pipes (stdout/stderr to null): the idle watcher it
  spawns inherits pipe handles and the caller waits forever for EOF.
- Measured: ~2.5 s/photo at 640 px, ~4.7 s/photo at 1280 px (names a bit more specific); a video as 3 frames at 768 px ~8 s.

## Telegram bot (2026-12-10)

`telegram\bot.py` lets you, and people you approve, chat with the local model from any device with Telegram
(phone, desktop, web). Standard library only. It polls Telegram, so nothing on this PC is exposed to the internet.
Telegram chats with bots are not end-to-end encrypted.

Setup (once):
1. In Telegram, message @BotFather, send `/newbot`, and paste the token into `telegram\token.txt`.
2. Run `telegram\bot.cmd` and message your bot: the terminal prints your ID.
3. `telegram\bot.cmd --owner <id>` (the running bot picks it up).

| Who | What |
|---|---|
| Everyone allowed | chat (the answer appears as it is written), photos, text files; `/new`, `/think [on\|off]`, `/status`, `/help`; ■ Stop button under an answer, or `/stop` (also withdraws a message still waiting in line); `/retry`, `/undo` (see "Review (2026-12-15)") |
| Admins and super admins | also `/off [note]`, `/on` |
| Super admins | also `/safe`, `/normal`, `/unsafe`, `/mode` (how much PC work asks first; `/new` asks them to pick) |
| Everyone allowed, long jobs | ⏸ Pause button next to Stop (or `/pause`); `/resume [name]` with ▶ / 🗑 buttons |
| Everyone allowed | `/leaderboard` (or `/top`): tokens used per person, rolling 7 days |
| Owner, in Telegram | Allow / Deny buttons when someone asks; `/users`: each person with Standard / Admin / Super admin buttons and Remove |
| Owner, on the PC | `bot.cmd --owner/--allow/--remove <id>`, `--role <id> standard\|admin\|superadmin`, `--list`, `--off [note]`, `--on`, `--stop`, `--start` |

Each person's "/" menu in Telegram lists the commands their role can use (since 2026-12-15).

**Roles: what the model may do in someone's chat** (`telegram\tools.py`; 2026-12-10):

| Role | Tools | Limits per answer |
|---|---|---|
| Standard (default) | `web_search`; `read_page` only for links from those results or that the person sent; public internet only | 8 steps, 3 searches, 5 pages, 12k chars a page |
| Admin | + `read_page` of any link (home network too), headless browser: `browser_open/click/type/back/read/screenshot` | 30 steps, 10 searches, 20 pages, 20k chars |
| Super admin (owners always) | + `run_command` (PowerShell 5.1), `list_folder`, `read_file` (images come back as images), `write_file`, `send_file` | none (a 200-step runaway guard); no request size cap either |

- Only the owner sets roles or approves people. `run_command` and `write_file` post the exact command, or the
  path plus a preview, with **▶ Run / ✖ Cancel**. Only that person can tap, it waits 5 min, and the line waits
  with it. Reading files and listing folders don't ask.
- **Live status line and `/compact` (2026-12-11).** Every allowed chat gets one message pinned at the top
  (created on that person's next message; `/pin` posts it again), edited in place, never notifying:
  `🔴 Offline: <note>` · `😴 Asleep: wakes on your next message` · `⏰ Waking up the model` ·
  `⏳ In line: next/2nd` · `🟡 Busy: answering someone else / Claude Code is using the model` ·
  `📖 Reading the conversation 45%` (llama-server's `return_progress`, shown when over 3,000 uncached tokens) ·
  `🤔 Thinking` · `✍️ Writing` · `🛠 Picking a tool` · `💻 Running …` / `🔎 Searching …` · `✋ Waiting for your
  Run / Cancel tap` · `⏸ Saving a checkpoint` · `🗜 Compacting` · `🟢 Ready`, each followed by the context circle
  `○ ◔ ◑ ◕ ●  N% context` (100% = the auto-compaction point, 560k characters). One thread (`status_loop`) owns
  the edits: code only records the current activity, and each chat's line is edited at most every 3 s, so
  quick tool steps can't hit Telegram's rate limit. Health is checked every 15 s for Asleep. Pins in
  `telegram\chats\pins.json`. From 75% full, answers end with a hint to `/compact` or `/new`.
  `/compact` is a turn in the line (the summary needs the model): it summarizes everything except about the
  last exchange (12k characters, vs 100k for automatic compaction) and reports the size before → after.
- **Pause and resume (2026-12-11):** ⏸ Pause lets a running tool finish, stops the model's writing, answers any
  tool calls it hadn't run with "not run: paused", then asks the model (same request plus one instruction, so
  the prompt cache holds) for a checkpoint: Name, Goal, Done, State, Next, Open questions. The bot appends its
  own record of every tool call this conversation (command/path/URL → first line of the result; last 80).
  Saved in the chat and in `telegram\chats\checkpoints\<chat id>\<name>.md`; pausing a resumed project
  updates the same file. The line moves on, so other people and other chats get the model. `/resume` lists
  them; resuming starts a new conversation holding the checkpoint (plus "the PC may have changed: check"),
  shows the next steps, asks super admins for a mode, and waits for "continue". A checkpoint made after web
  text keeps its taint for the first resumed answer. Tested offline with a scripted model.
- **Cut off by a restart (2026-12-11):** on 12-11 at 15:29 Windows Update restarted the PC in the middle of a
  19-minute coding answer; the answer's message stayed frozen with live Stop / Pause buttons, and the steps it
  had done were lost (the chat was only saved at the end of an answer). Now the chat file carries an
  `inflight` record (message ids, steps done, the step running), saved before and after every tool step and
  when a long answer starts a new message. A normal end clears it. At the next start the bot finds it, edits
  the frozen message to "⚠️ Cut off at about HH:MM: the PC restarted" (or "the assistant's program
  restarted", by the boot time; editing also removes the buttons), and gives the model a note with the
  steps that ran, so "carry on" continues. Log line `cut-off`. Windows active hours: set them to 08:00-02:00
  (they were 18:00-11:00) so update restarts happen at night.
- **Cutting in (2026-12-12):** coding answers had run 54 and 68 minutes, and everyone else waited for all of it.
  Now a long job steps aside between rounds of tool steps, and while a Run / Cancel question waits for its tap:
  the people in line are answered, then the job goes on. First break after 60 s, then 5 min after the last one
  ended (`CUT_IN_FIRST`, `CUT_IN_EVERY`); a break takes everyone waiting at its start, plus anyone who joins in
  its first 3 min (`CUT_IN_MAX`). Waiting for a tap counts as one break however many people come by. The cost is
  the job re-reading its conversation afterwards (one slot, one prompt cache). The quick turns run inside the
  long one on the same thread (`let_others_in`, `aside`), because Playwright can't change threads. So someone
  cutting in with a long job of their own holds the first one up until it ends (others can cut into it).
  Claude Code's requests and the person's own next message don't cut in. Stop / Pause / `/off` reach the job that
  stepped aside; Run followed by Stop during a break doesn't run. Log line `cut-in`; `away=` on `answer`.
- **The line and the job survive a restart (2026-12-12):** `chats\line.json` holds everyone waiting and what is
  being answered; at the next start they go back in line in the same order (the model is started for them). A
  question that was being answered without any steps yet is answered again, at most twice; one older than 24 h
  gets "send it again". A job with steps isn't restarted by itself (its last step may have half run): it waits
  for "carry on". Claude Code's requests aren't kept: their connection died with the bot.
  Every tool step of the running answer is appended to `chats\work\<chat id>.jsonl` with its whole result
  (deleted when the answer ends). After a restart that record is the model's note: the newest steps in full up
  to 120k characters, older ones one line each. Each time a job steps aside it is also written as a checkpoint,
  `checkpoints\<chat id>\autosave.md` ("Auto-save: ..." under `/resume`), without asking the model: instant and
  complete, where a model-written one took 96 s. It is removed when the job finishes or a real checkpoint is
  made, and kept after a model crash, `/off` or Stop. Text typed into web pages and the pages' field lists are
  left out (passwords). The record carries marks that keep the web-text and leak guards on while it is in the
  conversation, so those ask more often until `/new` or compaction.
- **Leaderboard (2026-12-11):** every model request appends one line to `telegram\chats\usage.jsonl`
  (time, user id, name, tokens newly read, reused from the cache, written; exact numbers from llama-server's
  `timings`, or estimated from the progress and streamed pieces when Stop / Pause ends a request early).
  Answers, tool steps, checkpoints and compaction count for the chat's person; requests through the gate
  are logged as `api:<client>` but hidden from the board and its total. `/leaderboard` ranks by read + written over the last 7 days
  (cached tokens aren't counted: a long chat would otherwise be charged its full length on every tool step)
  and marks the asker's row. Lines older than 8 days are pruned once a day. No history before 2026-12-11.
- **PC modes (super admins, per conversation; `telegram\modes.py`, 2026-12-11).** `/new` and `/start` ask with
  three buttons; until they tap, Safe applies. `/safe` `/normal` `/unsafe` switch at any time, even mid-answer
  (the next action uses the new mode); `/mode` shows it, `/status` too. A role change resets it.
  - 🛡 **Safe**: Run / Cancel on every command and file change (the behavior above).
  - ⚖ **Normal** (like Claude Code's auto mode): looking around runs at once, changes ask. Fixed rules, not a
    model judge: a second request would evict the one-slot server's prompt cache on every command, and a
    judge reading the same pages could be talked into "allow" by them. A command runs unasked only if every
    command in it (pipes, `;`, script blocks, `$x = …` right sides) is read-only: any `Get-*`, `Select-*`/
    `Where-*`/`Sort-*`/`Measure-*`/`Format-Table|List`, `Test-Path`, `ConvertTo/From-*`, `cd`, their aliases,
    `whoami`/`ipconfig [/all]`/`tasklist`/`ping`/…, and `git status|log|diff|show|…`, `winget list|search|show`,
    `pip list|show|freeze`. `2>&1`, `2>$null`, text methods (`.Trim()`, `.Split()`, …) and a few `[regex]::`/
    `[math]::`/`[string]::` calls are fine; any other `>`, `&`, backtick, `::`, `.Method(`, or `"$(…)"` asks.
    Since 2026-12-12 every yes must also be confirmed by PowerShell's own parser, which describes the command
    without running it (~0.3 s; `modes._parser_agrees`): unknown constructs ask. The pattern check alone had
    let through tricks such as `ls | % Delete` and `return Remove-Item a`; 48 of those are tested. A file write runs
    unasked only for a new file under your user folder, not hidden or in AppData, and not a script/program
    type (.ps1 .bat .cmd .vbs .js .lnk .reg .exe …). 40 cases tested, including `Get-Item x#; Remove-Item y`.
  - ⚡ **Unsafe**: commands and writes just run, with two guards. **Taint:** once an answer has read outside
    text (`web_search`, `read_page`, any `browser_*`, or `read_file` of a file with Windows' Mark of the Web,
    the `Zone.Identifier` stream on downloads), the rest of that answer follows the Normal rules, and
    `ping`/`nslookup`/`Test-Connection` (data can leak in a host name) ask too. **Always asks:** disk/boot
    tools, deleting a drive or whole user/system folder, Defender/firewall/execution-policy changes, new
    users/services/scheduled tasks, HKLM registry writes, shutdown, uploads (POST/-Body/-InFile, curl -F/-d,
    ftp/scp), `-EncodedCommand`, and `iex` of downloaded code. The prompt says why it asks. A list is a
    seatbelt (a disguised command can pass it); the taint rule is the real guard. The taint also carries into
    the **next** answer (an answer can relay a page's instructions), then clears.
    Fewer questions (2026-12-12): a browser click that fails before any page was read no longer counts as web
    text (one such click caused 32 questions in a coding job). The question names what was read and has a third
    button, **▶▶ Run, and trust what you've read so far**: no more questions because of those pages; reading
    anything new starts them again. An approved command may repeat in the same answer, also with other
    read-only filters behind it (`npx vitest run | Select-Object -Last 6`), until a new file is written unasked.
    "Always asks" and the data-leaving check below don't offer the button and aren't affected by it.
  - **Paths on other computers, after web text (2026-12-12, `telegram\reach.py`).** Opening `\\server\share\<text>`
    sends that text to the server. Commands that open paths run unasked only if the parser's tree shows every path
    is local: written out in full, starting at a fixed folder (`$HOME\…`, `$env:TEMP\…`), or real files listed by
    `Get-ChildItem`/`Get-Item`. Computed paths, paths read from a file, objects with made-up properties, unlisted
    `Get-*` commands and `Get-Help`/`Select-Xml` ask. `read_file`, `list_folder`, `send_file`, `write_file` with a
    server path ask in every mode, before touching it (`Toolbox._may_reach`). New `.library-ms`, `.theme`,
    `desktop.ini` and the like ask, because Explorer follows paths in them. 109 tricks and 34 everyday commands tested.
  - **Browser addresses:** only `http(s)`. Super admins can also open `file:///C:/…`, which asks after web text;
    `file://server` is refused. Before 2026-12-12 the admin role could read this PC's files through `file:///`.
  - **Data leaving the PC (every mode, super admins):** once an answer has read the PC's files, folders or
    command output, `read_page`/`browser_open` of a link that could carry data asks first (`modes.carries_data`:
    a query over 100 chars or a value of 32+, a path part of 80+, a 32+ run of base64/hex, a long host label),
    unless the link came from search results or the user. `browser_type` always asks then. Normal links
    (Google, Microsoft docs, Stack Overflow, YouTube) pass. Typed text is never written to the action record.
  - In Normal and Unsafe the answer ends with "Done without asking" listing each command and file write
    (shown only, not saved into the conversation). The model's instructions change with the mode. The log
    records `mode` switches and `unasked=N` per answer.
- **Web search** uses the Brave Search API. Create a free account and key on Brave's API site, then put the
  key in `telegram\brave_key.txt` (gitignored), or set `BRAVE_API_KEY`. Without a key, search says it isn't set
  up, and pasted links still work. DuckDuckGo was tried first: it answered the bot with a bot check, which the
  bot must not get around, so it was dropped.
- **Page reading** (`telegram\web.py`, standard library) resolves each host and refuses any non-public address
  (127/8, 10/8, 192.168/16, 172.16/12, 169.254/16, ::1, fd00::/8, mapped IPv4…), for standard users. It then
  connects to the exact addresses it checked (each in turn, so one dead IPv6 route doesn't make a site
  unreachable), so DNS can't switch it, and checks every redirect again.
  Certificates are checked by Windows through `truststore`: Python's own store lacked the root certificate
  for example.com, and an expired certificate is still refused. Text only (no PDFs yet), up to 2 MB downloaded.
  The encoding comes from the HTTP header, else the page's `<meta charset>`, else UTF-8.
- **Browser** (`telegram\browser.py`): Playwright drives the installed Chrome (Edge as a fallback), headless.
  Each chat gets a fresh profile, never your own Chrome's: no logins, nothing saved to disk, no downloads,
  pop-up dialogs dismissed. A chat's page closes on `/new` or after 15 idle minutes, and Chrome itself once no
  chat has a page (since 2026-12-15; the next browser step starts it again in under a second). Elements are numbered for the model
  ("[12] a Next page"). Real check: open example.com → click → read the new title, 16 s.
- **The tool loop:** the model may call tools until it answers. While it works, the placeholder shows what it's
  doing ("🔎 Searching …", "📖 Reading …", "✋ Waiting for you to tap Run"). Tool steps aren't saved in the
  conversation, only the question and answer. The bot lists the pages actually read under the answer
  ("Sources:"), and drops any "Sources:" block the model writes itself. Page content is introduced to the model
  as information, not instructions. Real checks: pasted link answered in 6 s and 13 s.

- **Several people at once:** answers are written one at a time, at full speed and full context. Waiting
  people see "Next in line / 2nd in line, about N min", updated every 15 s. Messages sent while waiting are
  combined into the same turn, so one person can't fill the line.
- **Offline (GPU needed for something else):** `/off gaming until 10pm`, or `bot.cmd --off ...` on the PC,
  stops the model. The answer being written and everyone waiting are told, with the note. Anyone who messages
  is told too, instead of the model starting. `/on` tells all of them it's back. The bot's profile line shows
  🟢 Online / 🔴 Offline, and turns Offline when the bot program exits.
  `stop-llm.cmd` alone does **not** go offline: the next message would start the model again.
- **Conversations** are saved in `telegram\chats\<chat id>.json` (photos aren't kept). `/new` starts over.
  Access lives in `telegram\config.json`. Token, config and chats are gitignored.
- **Auto-compaction:** once a chat passes ~560k characters (~140–170k tokens; raised 2026-12-11 from ~60k
  for the 256k context), right after the answer the model summarizes the conversation (up to 4000 tokens)
  into the system message and keeps the newest ~100k characters word for word. Hard cap 640k characters,
  whole request 760k. The rest of the window is room for one answer's tool steps and reply.
  The summary rolls up any earlier one. It runs inside that person's turn while the chat is still in the
  server's prompt cache, so it costs ~10–30 s once per ~15k tokens (31 s measured on an uncached 68k-character chat;
  planted facts all survived). The user isn't interrupted; `/status` shows "summarized Nx". If it fails, the old
  fallback stays: past 640k characters the oldest turns are dropped.
- **Claude Code takes turns too (the gate):** while the bot runs, it listens on `127.0.0.1:8090`
  (`/v1/chat/completions`, not streamed, plus `GET /gate`). The `local-llm` MCP tools send their model calls
  there instead of straight to llama-server. Each call is one turn in the same line as Telegram messages:
  Claude's next call goes to the back, behind anyone who wrote meanwhile, and people's wait estimates include
  it. `/status` says "Claude Code is taking turns too". After `/off` the tools fail with "owner switched the
  local model off… don't start the server", and Claude does the work itself. A call already in line is
  released the same way. Without the bot, the tools go straight to llama-server as before. `/tokenize` and the
  on-demand start stay direct; they don't use the slot. `ai`/`qcode` in a terminal still go direct.
  Web pages are refused (403, since 2026-12-15): any request with an `Origin` header, or with a Host other than
  127.0.0.1/localhost (DNS rebinding). Claude Code's MCP calls send neither.
  Test: `uv run --quiet --script tests\test_gate.py` (13 checks: real bot + real MCP code, fake Telegram and model).
- **Thinking is on by default** (the model's "high" effort; it thinks only as long as a question needs). Measured:
  +0.4 s on casual chat, +1.9 s on a trick sum it got wrong without thinking, +14 s writing code. `/think off`
  turns it off per chat (`/think on` turns it back on, bare `/think` switches), and that choice is kept. Auto-compaction summarizes without thinking (31 s vs 128 s).
- **While waiting for the first words** (model waking up, or thinking), the placeholder animates: a moon
  spinner, a random fun phrase that changes every ~10 s ("🧶 Untangling the question..."), and the seconds
  waited, one edit every 2 s. The first real words replace it.
- **Isolation (what a user can and can't do):** in a standard chat, the model can only search, read public pages
  and write text. The home network and this PC are out of reach. Admin chats add a separate, fresh browser
  that can reach the home network. Super admin chats can control the PC, with Run/Cancel on every command and
  file change in Safe mode (fewer in Normal, none in Unsafe). Anyone who gets into a super admin's Telegram account gets that too, so turn on Telegram's
  two-step verification for those accounts. The bot itself never runs what a user sends, and uploads stay in
  memory, never on disk.
  Chat files are named by Telegram's numeric chat ID. Nothing listens on the network: the bot polls Telegram
  over outbound connections, and llama-server binds 127.0.0.1. The logon task runs as your normal,
  non-admin account. Only approved IDs get answers. Only owners approve people or change roles, and only
  admins and super admins can use `/off` and `/on`. The bot works in private chats only and leaves any group it's added to. Load limits protect the PC:
  text files up to 120 KB, 5 photos per turn, and about 760k characters (~190-230k tokens) per request; past that,
  the 256k context is full. Big files get less history for that turn, and anything larger is refused.
- **Guidance:** `/start`, `/new` and the "You now have access" message show the essentials (`/new`, `/think off`,
  ■ Stop, `/retry`) and point to `/help`, which lists every command plus tips.
- **Runs at logon, hidden:** Windows task "Local LLM Telegram bot" (created 2026-12-10) runs `uvw run --gui-script telegram\bot.py` 30 s after sign-in, with no time limit, at normal priority (the Windows default for tasks is below normal, and the model the bot starts would inherit it), and restarts every 5 min, up to 10 times, if it crashes. Right after a restart the bot waits up to 2 min for Telegram to release the old copy's connection. Stop it with `bot.cmd --stop` and start it with `bot.cmd --start`. `Stop-ScheduledTask` alone is not enough: it ends only `uvw`, and the `pythonw` running the bot keeps going, so `--stop` also ends the bot by the PID in `telegram\bot.pid` and sets the profile to Offline. Remove the task with `Unregister-ScheduledTask 'Local LLM Telegram bot'`. Only one copy can run, so `bot.cmd --stop` before running `bot.cmd` in a terminal.
- Log: `D:\llm\logs\telegram-bot.log` (events, IDs and sizes; never message text).
- Every turn switches conversations, so the model re-reads the whole chat each turn: up to ~25 s at ~20k tokens.
- Tests (no Telegram, no GPU):
  - `uv run --no-project python -I tests\test_telegram_bot.py` (65 checks: chat, line, offline, compaction, limits,
    `/think on|off`, `/stop`, `/retry`, `/undo`).
  - `uv run --quiet --script tests\test_gate.py` (13 checks: Claude Code taking turns, a streamed request relayed).
  - `python tests\test_schedtime.py` (the time language of `/remind` and `/schedule`; no bot needed).
  - `uv run --quiet --no-project --with playwright --with truststore python -I tests\test_web.py` (68 checks:
    blocked addresses, a redirect into the home network, what each role may do, real headless Chrome,
    the tool loop, Run/Cancel, roles from Telegram, and the history clean-up fix).
  - All three write only to a temp folder (since 2026-12-15; before, they also wrote the live bot's waiting line,
    pinned-status ids, token counts and checkpoints, so a run while the bot was up could overwrite its line).
- The bot runs with `--with playwright --with truststore` (`bot.cmd` and the logon task); everything else is the
  standard library. Playwright uses the Chrome already installed, so no browser download is needed.

## Review (2026-12-15): bugs fixed, commands added

A full pass over the bot, its tools, `start-llm.ps1` and the tests. Each fix was reproduced first, then tested
offline (fake Telegram and model) plus real PowerShell and real headless Chrome; the old suites all still pass.

**Bugs fixed**
- **PC commands garbled non-English text.** `run_command` output came back in the console's OEM code page:
  "café" → "caf�", "日本" → "??". Each command now first switches PowerShell's output to UTF-8 (on its own line;
  not for scripts that start with `using` or `param`, which must come first).
- **A timed-out command could hang the answer for good.** The timeout ended PowerShell but not what it started,
  and those programs kept the output pipe open: `ping -n 30` with a 4 s timeout was still waiting after 20 s.
  Now the whole process tree is ended (`taskkill /T /F`) and the output is read on a side thread: back in 4.1 s.
  Output past the cap is counted, not kept (5.9 MB test), and errors stay in order with the output.
- **`read_file` loaded the whole file** before cutting it to 20,000 characters (a 3 GB file = 3 GB of RAM). It now
  reads only what it shows (3 GB test file: 0.01 s) and reports the real size.
- **Chrome never closed.** Pages closed after 15 idle minutes but the browser didn't: one `browser_open` at 02:19
  left node + 6 Chrome processes (251 MB) running 12 hours later. The worker now closes it when idle (above).
- **A truncated reply could end the bot.** `http.client` errors (IncompleteRead, BadStatusLine) weren't caught: in
  the Telegram poll loop they ended the program until the logon task restarted it, and mid-answer they skipped the
  clean-up. Now handled wherever the bot talks HTTP.
- **One typo in `config.json` broke every message** and killed the thread that watches for `/off` `/on`. The bot
  now keeps the last good settings and logs `config-unreadable` once. The threads that update the "in line"
  estimates and watch for `/off` `/on` also survive an unexpected error now (`ticker-error`, `watch-error`).
- **Web pages could use the model.** Any site open in a browser here could send questions to the gate (a plain-text
  POST needs no CORS check) and, by DNS rebinding, read the answers; llama-server itself answered every site with
  `Access-Control-Allow-Origin` set to that site. Fixed in the gate (above) and with `--cors-origins localhost`.
  Programs send no `Origin`, so the bot, MCP tools, `ai` and `qcode` are unaffected. A page may still be able to
  send llama-server a plain-text request blind; it can't read the reply.
- **"likely CPU fallback" on every qwen4 start** (9.91 GB VRAM against a 10 GB floor). It also hid the shared-memory
  spill check and the OK line. The floor is 4 GB for qwen4; a real CPU fallback holds well under 1 GB.
- **Pages that give their encoding only in `<meta charset>`** were read as UTF-8 and lost accented letters.
- **One unreachable address made a whole site fail**; `read_page` now tries each checked address.
- **`/think off` switched thinking on** when it was already off: `/think` ignored "on"/"off", though the help said
  to type `/think off`. **`/compact` twice** queued two compactions; the second now says it's already in line.
- **The tests wrote to the live bot's files** (see Tests above). Two checks were also out of date.
- `--cache-reuse 256` is passed only without vision (llama.cpp turns it off with a projector, and says so).

**New commands** (everyone; each person's "/" menu now lists what their role can use: 12 commands for everyone,
plus `off on` for admins and super admins, `mode safe normal unsafe` for super admins, `users` for owners;
before, the same 7 for all)
- `/stop` (or `/cancel`): the ■ Stop button as a command (the button scrolls away in long chats). For a message
  still waiting in line, it takes it out instead.
- `/retry`: answers your last message again. When an answer failed (model crash, `/off` mid-answer, the model
  didn't start), that message is now kept (`failed` in the chat file) and is what `/retry` sends. Otherwise the
  last answer is dropped and the question asked again; if that answer ran tool steps, the model first gets the
  list of them ("they already ran; check before repeating"). A photo lost to a restart: it asks for it again.
- `/undo`: forgets your last message and the answer (or the unanswered message). It says how many PC or web
  steps that answer took: those stay done.
- `/retry` and `/undo` wait until nothing of yours is running or waiting ("/stop it first").
- Menus are set at the start and within 15 s of a role change (button or `bot.cmd`), only when they changed;
  a failed set (someone who never opened the bot) is tried again after 10 minutes.

## New features (2026-12-15, evening)

**PDFs** (`telegram\pdfs.py`, PDFium via `pypdfium2` + Pillow; both launchers add `--with pypdfium2 --with pillow`)
- Upload a PDF (up to 20 MB, Telegram's download limit) or send a link to one: the text goes to the model with
  `--- page N ---` marks, cut at the usual text budget with a note saying where. `read_page` and `read_file` read
  PDFs too.
- A scan (under 10 characters of text per page) comes back as pictures instead: the first 5 pages of an upload, 3
  of a link, at 1280 px. A password-protected or broken PDF gets a plain explanation.

**`/export`** (everyone): this conversation as a Markdown file, including the kept summary of older messages.
Photos show as notes; the bot's internal marks are left out.

**`/allow <ID> [name]`** (owner): lets someone in by Telegram ID (they see it when they message without access).
Denied people are listed under `/users` with an Allow button each, and Deny now remembers the name.
`bot.cmd --list` shows them too.

**Nightly backup** (owner: `/backup` for one now)
- After 04:00, once a day: `%USERPROFILE%\Backups\Albert\albert-chats-YYYY-MM-DD.zip` holds the `chats` folder
  (conversations, checkpoints, usage, reminders) and `config.json`. The token files are not in it.
- The newest 30 are kept. The target is on C:, not OneDrive (other people's chats stay on this PC); the
  `LOCAL_LLM_BACKUP_DIR` variable moves it.
- Restore (files made after the backup stay; the rest go back to that night's state):
  `telegram\bot.cmd --stop`, then
  `Expand-Archive "$HOME\Backups\Albert\albert-chats-YYYY-MM-DD.zip" D:\llm\local-delegate\telegram -Force`, then
  `telegram\bot.cmd --start`. (`Stop-ScheduledTask` alone would leave the bot running; see above.)

**Daily token limits** (`/limits` for everyone, `/limit` for admins and up)
- Per role, with a per-person override. Counted like `/leaderboard` (read new + written), per calendar day on
  the PC's clock, reset at midnight. The owner is never limited.
- You set only roles and people below your own: admins set Standard users, super admins also Admins, the owner
  everyone. Example: `/limit standard 300k`, `/limit Sam 1M`, `/limit Sam unlimited`, and `/limit Sam off` (back
  to the role's limit).
- Over the limit, a message is refused at once, with when it resets. A tool job pauses at its next step with
  a checkpoint, so `/resume` goes on after midnight. Answers show a note from 80%.
- Stored in `config.json` (`limits`, `user_limits`).

**Reminders and scheduled tasks** (`telegram\schedtime.py`; `chats\schedule.json`)
- Commands: `/remind <when> <text>`, `/schedule <when> <question>` (asked then, as your message), and
  `/reminders` (a list with ✖ buttons). Or just ask: the model has a `schedule` tool.
- Times: `in 30m`, `18:30`, `tomorrow 9:00`, `fri 17:00`, `2026-12-24 18:00`, `daily 8:00`, `weekdays 8:00`,
  `every mon 9:00`. At most 20 per chat.
- The model sets reminders freely. A **task** it wants to set always asks Run / Cancel first: a web page it read
  could otherwise plant a job that runs later, in a conversation that never saw the page.
- Due tasks go through the line like messages, so limits and `/off` apply. A reminder missed while the PC was
  off is sent late, with a note. A task missed by more than an hour is skipped, and the person is told.

**`ai` and `qcode` through the gate** (see "Terminal use"; the gate now relays streamed answers line by line)
- A client that hangs up closes the model's request, which stops the writing. Each relayed answer's tokens are
  logged as `api:<client>` (not on the board).
- `GET /v1/models` and `/props` pass through read-only. `ai.py` also no longer crashes on a stream chunk that
  carries only token counts.

**Voice messages** (whisper.cpp on the CPU; ffmpeg converts Telegram's OGG/Opus)
- Voice notes, audio files and round videos are transcribed off the message thread, one at a time, up to 15
  minutes. The person sees "🎙️ I heard: …", then it's answered like a typed message; the log has no words from it.
- Needs `D:\llm\bin\whisper\...\whisper-cli.exe` (from ggml-org's `whisper-bin-x64.zip`, release b5907) and
  `models\whisper\ggml-small-q8_0.bin` (264 MB, multilingual). Until both are there, it says it can't listen yet.

**n-cpu-moe 38 vs 40** (same flags otherwise, a spare port, 2026-12-15)

| ncmoe | VRAM at start | 7k prompt | 40k prompt | output |
|---|---|---|---|---|
| 40 | 11.91 GB | 734 tok/s | 698 tok/s (56.9 s) | 32.7 tok/s |
| 38 | 13.0 GB | 761 tok/s | 717 tok/s (55.3 s) | 32.6 tok/s |

- Kept at 40. 38 is 3% faster on prompts and costs the same 1.1 GB that moving the image encoder to the CPU freed,
  which is what ended the random 3-4 min stalls at 126k depth (above). A 40k prompt can't show those.

**Also fixed**
- Saves could fail with "access denied" while another program had the file open (Windows refuses a rename over
  an open file). Saves now retry for up to a second, and so do the backup's reads. A stress test went from ~1000
  failed saves to 0.
- `bench.ps1` defaulted to port 8090, which is the gate's now: 8091.

**Tests:** `tests\test_schedtime.py` (new: the time language), `test_gate.py` (streaming now passes through) and
`test_web.py` (Standard users also get `schedule`).
