# local-delegate

**One consumer GPU, one local 35B model, shared three ways:** Claude Code hands it bulk reading to save tokens,
you use it from the terminal, and the people you invite talk to it through a Telegram bot that can also work on
the PC, under guards.

It runs Qwen4-35B-A3B, a mixture-of-experts model with vision. The model uses 256k tokens of context on a single
16 GB card and 48 GB of RAM, through llama.cpp's Vulkan build, with nothing exposed to the internet.

> **Status: a personal setup, published as is.** It was built for and measured on one Windows 11 PC, so paths
> like `D:\llm` are written into the scripts (see [Setup](#setup)). There is no installer. Everything below was
> tested on that machine; the dated engineering log with every measurement is in [docs/NOTES.md](docs/NOTES.md).

## Contents

- [Why](#why)
- [What's in it](#whats-in-it)
- [Features](#features)
- [Benchmarks](#benchmarks)
- [Requirements](#requirements)
- [Setup](#setup)
- [Security model and caveats](#security-model-and-caveats)
- [Tests](#tests)
- [License](#license)

## Why

- **Cheaper Claude Code sessions.** Reading a 50,000-line log or a pile of docs costs a cloud model a lot of
  tokens. The local model reads it instead and returns only the cited lines, quoted from the file itself, so the
  line numbers can be trusted.
- **A private assistant for family and friends.** One GPU, one model slot, several people. The bot queues them
  fairly, shows each person a live status, and remembers where everyone was.
- **Remote control of your own PC from your phone.** It's for super admins only, with Safe / Normal / Unsafe
  modes and guards against prompt injection from web pages.

## What's in it

| Piece | File(s) | What it does |
|---|---|---|
| Model server control | `start-llm.ps1`, `stop-llm.ps1`, `idle-watch.ps1` | Starts llama-server with tuned flags, checks for GPU memory spill and retries, stops after 2 h idle |
| Claude Code offload | `local_llm_mcp.py`, `local-*.cmd` | MCP server with `local_extract`, `local_generate`, `local_status`; the same as command-line tools |
| Terminal | `cli/ai.py`, `cli/qcode.ps1` | `ai`: chat, questions, files, images. `qcode`: the Qwen Code agent on the local model |
| Telegram bot | `telegram/*.py` | Multi-user assistant with roles, tools, queue, checkpoints, reminders, voice, PDFs |
| Benchmarks | `bench.ps1`, `tests/` | Speed sweeps and a use-case quality suite |
| Rules for Claude | [docs/claude-md-snippet.md](docs/claude-md-snippet.md) | Paste into `~/.claude/CLAUDE.md` so Claude knows when to delegate |

## Features

### Model server

- **Fits a 35B MoE with 256k context in 16 GB VRAM.** Experts for 40 layers stay in pinned system RAM
  (`--n-cpu-moe 40 --load-mode none`). The GPU reads them over PCIe with no staging copy, which roughly doubled
  prompt speed.
- **The 10.7 GB n-gram ("engram") table stays on the SSD.** It is memory-mapped and read on demand, and Windows
  caches the hot rows.
- **Big batches (`-b/-ub 4096`) tripled prompt speed.** RAM-side experts are streamed once per batch, so bigger
  batches spread the PCIe cost.
- **A small MTP draft context** (`--spec-draft-n-ubatch 256`) freed 3.8 GB at 256k context. That made 256k
  possible at the same speed as 128k.
- **The image encoder runs on the CPU** by default. This frees 1.1 GB of VRAM and ended random multi-minute
  stalls at deep context. `-VisionOnGpu` brings it back to the GPU.
- **Self-checking start.** It checks the server's dedicated VRAM and its shared (spilled) GPU memory. On a spill
  it retries with more experts on the CPU, and it warns on a CPU fallback.
- **Automatic lifecycle.** The first request starts the server (about 15 s warm), and an idle watcher stops it
  after 2 hours (configurable). Long jobs are never cut off mid-run.
- **Browser protection.** llama-server answers only `localhost` origins.

### Claude Code offload (MCP)

- **`local_extract(path, instructions, regex=…)`**
  - It reads files or globs (up to 50 files) in token-checked 8k chunks and asks the model for line ranges as
    schema-constrained JSON.
  - It then **quotes the cited lines from the file**, so model output never stands in for file content.
  - Every answer starts with a `Coverage:` line, and incomplete chunks are listed for re-reading.
  - A `regex` prefilter lets the model read only the matching lines, 10–50× faster on logs.
- **`local_generate(prompt, out_path=…)`** writes boilerplate, fixtures or synthetic data straight to a file and
  returns a one-line receipt. The generated text costs Claude zero tokens.
- **Fallback.** If the model is unavailable, the tool says `LOCAL LLM UNAVAILABLE` and Claude does the work
  itself.
- **Logging.** Every call is logged with token counts, and `local_status` shows the totals offloaded.
- The same functions run as `local-extract.cmd` and `local-generate.cmd` for background jobs and scripts.

### Terminal

- **`ai`** answers a one-shot question or opens a chat, with `-t` for thinking. `-f file` attaches files, and
  piped input is attached too (`git diff | ai "review"`). `-i image.png` adds images.
- **`qcode`** runs [Qwen Code](https://github.com/QwenLM/qwen-code), the terminal coding agent, on the local
  model, with telemetry off.
- **Sharing the bot's line.** When the Telegram bot runs, both commands go through its queue (the gate), so
  everyone shares the one model slot fairly. Both say so and exit when the owner has switched the model off.

### Telegram bot

**Chat**
- **Answers stream** as they are written, with thinking on by default (`/think off` per chat).
- **Inputs it reads:**
  - photos (up to 5 per message);
  - text files;
  - PDFs (text with page marks; scanned PDFs are read as page images);
  - voice notes, audio files and round videos. They are transcribed by whisper.cpp on the CPU and the bot shows
    "🎙️ I heard: …" first.
- **Commands:** `/new`, `/stop`, `/retry`, `/undo`, `/export` (the conversation as Markdown) and `/compact`
  (summarize now).
- **Auto-compaction** happens at about 140–170k tokens: older turns are summarized, and the newest 100k characters
  are kept word for word.
- **A live pinned status line** in each chat, edited in place, for example:
  `🟢 Ready ◔ 23% context` · `⏳ In line: 2nd` · `📖 Reading the conversation 45%` · `🛠 Picking a tool` · `😴 Asleep`
  · `🔴 Offline: gaming until 10pm`.

**Roles and tools**

| Role | The model may |
|---|---|
| Standard | search the web (Brave Search API) and read public pages only. Home-network and private addresses are refused, including after redirects and DNS tricks |
| Admin | also read any link, and drive a headless Chrome with a fresh profile, no logins, no downloads |
| Super admin | also run PowerShell, and read, write and send files on the PC |

- **Safe mode** (default): every command and file change shows a ▶ Run / ✖ Cancel button.
- **Normal mode** (like Claude Code's auto mode): read-only commands run without asking, and changes ask.
  "Read-only" is decided by fixed rules, then confirmed by PowerShell's own parser. A model judge isn't used,
  because a web page could talk it into "allow".
- **Unsafe mode:** commands run without asking, with two guards:
  - **Taint.** Once an answer has read web text or a downloaded file, the rest of that answer falls back to the
    Normal rules, and a command that could leak data through a host name asks.
  - **An always-ask list:** disk tools, security settings, new services or tasks, uploads, encoded commands.
- **Data-exfiltration checks** (every mode). Links that could carry data out ask, and so do paths on other
  computers (`\\server\share\…`). 109 attack strings and 34 everyday commands are in the tests.
- **Scheduled tasks ask first.** A scheduled task set by the model always asks before it is created, so a web
  page can't plant a job for later.

**Sharing one model slot**
- **A fair line.** Each person sees "2nd in line, about N min". Messages sent while waiting are merged, so one
  person can't flood the line.
- **Cutting in.** A long coding job steps aside between tool steps (first after 60 s, then every 5 min) so
  others get quick answers, then carries on.
- **Claude Code and the terminal tools take turns in the same line** through a local gate on `127.0.0.1:8090`.
  The gate refuses browser origins and DNS rebinding.
- **`/off [note]`** frees the GPU (for games, say). Everyone waiting is told why, and `/on` brings the model back.

**Never losing work**
- **⏸ Pause / `/resume`.** Pausing a long job saves a checkpoint (goal, done, state, next steps), and the job can
  be resumed later.
- **Auto-save checkpoints** whenever a job steps aside.
- **Cut-off recovery.** If Windows Update reboots mid-answer, the frozen message is marked "cut off", and the
  model gets the list of steps that already ran.
- **The waiting line survives restarts.**
- **Nightly zip backup** of chats and settings to a local folder (30 kept).

**Admin features**
- **`/users`** shows each person with role buttons. New people are approved with Allow / Deny, or by
  `/allow <id>`. A Denied list is kept.
- **`/leaderboard`** shows tokens per person over a rolling 7 days.
- **`/limit`** sets daily token limits per role or per person, for admins and up. You can only limit roles below
  your own. When a job hits its limit it pauses with a checkpoint instead of failing.
- **`/remind`, `/schedule`, `/reminders`.** Times are written like `in 30m`, `tomorrow 9:00`, `weekdays 8:00`
  or `every mon 9:00`.
- **Per-role menus.** Each person's "/" menu lists only what their role can use.

## Benchmarks

Measured on: **Ryzen 7 5800X3D, 48 GB DDR4, Radeon RX 7800 XT 16 GB, NVMe SSD, Windows 11**, llama.cpp b13042
(Vulkan), model `unsloth/Qwen4-35B-A3B-GGUF` UD-Q4_K_XL (23.0 GB + 10.7 GB n-gram shard) with `mmproj-F16`.

### Speed with the default settings (256k context, ncmoe 40, vision on CPU)

| Measure | Result |
|---|---|
| Prompt reading, 7k-token prompt | **734 tok/s** |
| Prompt reading, 40k-token prompt | **698 tok/s** (57 s) |
| Prompt reading, 126k-token fresh prompt | ~600 tok/s (208–230 s) |
| Output, shallow context | **32.7 tok/s** |
| Output at 49k / 126k context | 29.6 / ~26 tok/s |
| VRAM at start | 11.9 GB |
| Cold start (file cache warm) | ~15 s |
| Switching between users' chats | ~0.8 s (each chat stays in llama.cpp's RAM prompt cache) |
| Reading a photo (CPU image encoder) | ~33 s at 1600×1200 (5.4 s with `-VisionOnGpu`) |
| Voice note, 5 s, whisper `small` q8 on CPU | 2.7 s, 94% words exact ("nine" → "9") |
| Chat compaction (68k characters) | 31 s |

### How the settings got there

| Setting | prompt tok/s | output tok/s |
|---|---|---|
| `--n-cpu-moe 20` (spilled into shared memory) | 53 | 19.4 |
| `--fit on` | 113 | 7.7 |
| `--n-cpu-moe 30` + MTP | 149 | 40.5 |
| + `-b/-ub 4096` | 524 | 40.8 |
| 128k ctx, ncmoe 34, + `--load-mode none` (pinned experts) | 775 | 33.4 |
| **256k ctx, ncmoe 40, small draft batch, encoder on CPU (default)** | **734** | **32.7** |
| same with ncmoe 38 (1.1 GB more VRAM) | 761 | 32.6 |

ncmoe 38 is 3% faster but brings back the deep-context stalls. Those were caused by Windows quietly moving GPU
allocations to shared memory as the context filled, so ncmoe 40 stays the default. 384k context works at about
24% slower prompts, and 512k spills.

### Quality: Qwen4-35B-A3B vs Qwen3.8-27B (dense) on the use-case suite

| Task | 27B IQ4_XS | **Qwen4-35B-A3B Q4_K_XL** |
|---|---|---|
| `local_extract` recall on pytest sources (186 items) | 178, 1 wrong, 623 s | **183, 1 wrong, 379 s** |
| Planted incidents in a log | 2/2, 355 s | 2/2, **219 s** |
| Code generation, 7 modules, hidden tests | 5/7 | 5/7 |
| Document naming (34 checks) | 31/34 | **33/34** |
| Function calling (10) | **10/10** | 9/10 |
| Reasoning word problems (8) | 8/8 | 8/8 |
| Needles at 24k / 60k context | 6/6 / n.a. (48k max) | 6/6 / **6/6** |
| Coding agent, 4 repo tasks with hidden checks | 4/4, 148–1203 s | **4/4, 66–197 s** |

On the 27B, `local_extract` found all 6 planted incidents in a 50,000-line log, with exact line numbers, 0 false
hits and full coverage. It read 1.72M tokens locally and returned about 2.2k to Claude.

**Rules of thumb:**
- Fresh prompts under ~50k tokens are quick (about a minute).
- A fresh 126k prompt takes ~4 min. Agent sessions and chats grow through the prompt cache, so each turn only
  reads what's new.
- Generation is about the same as a dense 27B on this card. The MoE buys context, vision and prompt speed.

## Requirements

- **Windows 10/11.** The scripts are PowerShell, and the bot's PC tools use PowerShell 5.1.
- **A GPU with Vulkan and 16 GB VRAM** (tested on AMD; NVIDIA should work with the Vulkan or CUDA build).
  Smaller cards can raise `-NCpuMoe` at a speed cost.
- **48 GB RAM** recommended (the experts in RAM plus the KV cache need ~20 GB free), and an **NVMe SSD** for the
  n-gram table.
- [llama.cpp](https://github.com/ggml-org/llama.cpp) Vulkan build (b13042 or newer, for the `qwen4exp`
  architecture).
- [uv](https://docs.astral.sh/uv/) for Python. The MCP server and bot declare their own dependencies.
- **Optional:**
  - [Qwen Code](https://github.com/QwenLM/qwen-code) (`npm i -g @qwen-code/qwen-code`) for `qcode`.
  - Google Chrome or Edge for the bot's browser.
  - [whisper.cpp](https://github.com/ggml-org/whisper.cpp) `whisper-bin-x64` and `ggml-small-q8_0.bin` for voice.
  - ffmpeg on PATH for voice.
  - A Brave Search API key for web search.

## Setup

The scripts expect this layout. Change the paths in `start-llm.ps1`, `local_llm_mcp.py`, `cli/ai.py` and
`telegram/bot.py` if yours differs. Several can also be set by `LOCAL_LLM_*` environment variables (see the top
of each file).

```
D:\llm\local-delegate\        this repo
D:\llm\bin\vulkan-b13042\     llama.cpp (llama-server.exe)
D:\llm\models\qwen4\          Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf, -00002-of-00002.gguf, mmproj-F16.gguf
D:\llm\bin\whisper\           whisper.cpp (optional, voice)
D:\llm\models\whisper\        ggml-small-q8_0.bin (optional, voice)
D:\llm\logs\                  created on first run
```

1. **Start the model** with `D:\llm\local-delegate\start-llm.cmd` and wait for the OK line, which shows VRAM and
   spill. `stop-llm.cmd` stops it. Run `.\start-llm.ps1 -?` for the options (`-Ctx`, `-NCpuMoe`,
   `-IdleMinutes`, `-VisionOnGpu`, …).
2. **Connect Claude Code:**
   ```powershell
   claude mcp add --scope user local-llm -- uv run --script D:\llm\local-delegate\local_llm_mcp.py
   ```
   Then add [docs/claude-md-snippet.md](docs/claude-md-snippet.md) to `%USERPROFILE%\.claude\CLAUDE.md`. Check
   with `/mcp` in a new session.
3. **Terminal:** add `D:\llm\local-delegate\cli` to your user PATH. For `qcode`, add an OpenAI-compatible
   provider in `%USERPROFILE%\.qwen\settings.json` with `baseUrl` `http://127.0.0.1:8090/v1` (through the bot)
   or `http://127.0.0.1:8089/v1` (direct).
4. **Telegram bot:**
   1. Message @BotFather, send `/newbot`, and save the token as `telegram\token.txt`.
   2. Run `telegram\bot.cmd`, message your bot, and copy the ID it prints.
   3. Run `telegram\bot.cmd --owner <id>`.
   4. Optional: put the web-search key in `telegram\brave_key.txt`.
   5. To run it at logon, hidden, register the task below (use your own path to `uvw.exe` from `where.exe uvw`).
      Then stop the bot with `bot.cmd --stop` and start it with `bot.cmd --start`.

      ```powershell
      $a = New-ScheduledTaskAction -Execute (Get-Command uvw).Source -WorkingDirectory D:\llm\local-delegate\telegram -Argument 'run --quiet --no-project --with playwright --with truststore --with pypdfium2 --with pillow --gui-script "D:\llm\local-delegate\telegram\bot.py"'
      $t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; $t.Delay = 'PT30S'
      $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit 0 -Priority 4 -RestartCount 10 -RestartInterval (New-TimeSpan -Minutes 5) -MultipleInstances IgnoreNew
      Register-ScheduledTask "Local LLM Telegram bot" -Action $a -Trigger $t -Settings $s
      ```

   `token.txt`, `brave_key.txt`, `config.json` and `chats/` are gitignored: they hold secrets and other people's
   conversations.

## Security model and caveats

- **Nothing listens on the network.** llama-server and the gate bind `127.0.0.1`, and the bot polls Telegram over
  outbound connections.
- **Telegram bot chats are not end-to-end encrypted.** Turn on two-step verification for every super admin
  account: whoever controls that account controls the PC.
- **The guards are layered, not perfect.**
  - The command rules are a seatbelt: a cleverly disguised command can pass a list.
  - The taint rule and Run / Cancel are the real protection after web content has been read.
  - Use Safe mode unless you understand the trade-off.
- **Logs never contain message text.** They record events, IDs and sizes.
- **The model can be wrong.** `local_generate` output must be reviewed: in one test it produced a plausible
  fixture that assumed the wrong rounding mode.
- **Windows only** as written. The bot's PC tools are PowerShell-specific.

## Tests

The tests run offline, with a fake Telegram and a scripted model, and touch only a temp folder:

```powershell
uv run --no-project python -I tests\test_telegram_bot.py
uv run --quiet --script tests\test_gate.py
uv run --quiet --no-project --with playwright --with truststore python -I tests\test_web.py
python tests\test_schedtime.py
```

- `test_telegram_bot.py` has 65 checks: the chat, the line, offline mode, compaction, limits, `/retry` and
  `/undo`.
- `test_gate.py` has 13 checks: Claude Code and streamed clients taking turns.
- `test_web.py` has 68 checks: blocked addresses, redirects into the home network, roles, real headless Chrome
  and Run / Cancel.
- `test_schedtime.py` tests the time language of `/remind` and `/schedule`.

The MCP tools have `tests\test_mcp_client.py` and `tests\run_extract.py` against a synthetic 50k-line log
(`tests\make_log.py`). The speed sweeps are `bench.ps1` and `tests\sweep-*.ps1`. The quality suite's
runner (`eval_usecases.py`) and its inputs used personal documents and photos, so only its agent tasks
(`tests\usecases\agent_eval.py`), result tables and helpers are included. `tests\corpus\` (pytest 9.2.0 source
files) must be supplied yourself.

## License

**GNU Affero General Public License, version 3 or (at your option) any later version**
(SPDX: `AGPL-3.0-or-later`; full text in [LICENSE](LICENSE); each source file carries the SPDX line).

You may use, study, change and share this code. If you distribute it, or **run a modified version as a service
other people use** (like the Telegram bot), you must make your modified source available under the same license.

```
Copyright (C) 2026 droy1206

This program is free software: you can redistribute it and/or modify it under the terms of the GNU Affero
General Public License as published by the Free Software Foundation, either version 3 of the License, or (at
your option) any later version.

This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the
implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU Affero General Public
License for more details.

You should have received a copy of the GNU Affero General Public License along with this program. If not, see
<https://www.gnu.org/licenses/>.
```

Third-party pieces keep their own licenses, and none are included here: llama.cpp and whisper.cpp (MIT), the
Qwen4 model weights (see the model card), Playwright (Apache-2.0), pypdfium2/PDFium (Apache-2.0/BSD) and Qwen
Code (Apache-2.0).
