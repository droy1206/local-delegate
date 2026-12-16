# Local LLM delegation (local-llm MCP server)

A local model (Qwen4-35B-A3B, 4-bit, 256k context, vision on, on this PC, via the `local-llm` MCP tools) can take bulk work off
Claude's context. It is cheaper, not smarter: use it for reading and boilerplate, never for judgment.

## Start and stop: automatic, don't manage it
- Just call `local_extract` / `local_generate`. If the server is down, the call starts it (~15 s
  warm, longer after a reboot) and says so in its result. No `local_status` check first.
- The server stops itself after 2 hours without requests (`idle-watch.ps1`). Don't stop it
  at the end of a task, unless the user wants the GPU back now (games etc.): then run
  `D:\llm\local-delegate\stop-llm.cmd`.
- Saving Claude tokens matters more than speed: offload everything on the USE list below.

## USE the local tools for
- Reading/summarizing files over ~500 lines, and logs: `local_extract(path, instructions)`.
  For logs and other output where the lines that matter share words, pass `regex`
  (e.g. `(?i)error|fatal|exception|fail|warn`): the model reads only matching lines ± `context_lines`,
  10-50x faster. Leave `regex` empty for code when recall matters.
- First-pass "where is X" searches inside large files or across many files: `path` takes a glob
  (`C:/repo/docs/**/*.md`, max 50 files); then confirm with Read/Grep.
- Long command output (test suites, builds, installs, linters) expected to run past ~200 lines:
  first use the project's quiet variant if it has one (e.g. `pnpm -s check:brief`). Otherwise
  redirect it to a file in the scratchpad (`cmd > out.txt 2>&1`), then `local_extract` it with a `regex`.
  Still Read the exact failing lines before fixing anything.
- Generating fixtures, boilerplate, synthetic data, docstrings: `local_generate(prompt, out_path=...)`.
  With `out_path` the text goes straight to the file and only a receipt comes back; then validate the
  file (run it, grep it, read parts) instead of reading all of it. Omit `out_path` only for short text.
- Jobs expected to take minutes (big files, many files): run them in the background with Bash
  `run_in_background` via `D:\llm\local-delegate\local-extract.cmd <path|glob> "<instructions>"
  [--regex R] --out <scratchpad file>`, keep working, then Read the result file.

## Keep in Claude's own context (quality over savings)
- Any code Claude will edit: Read the relevant part directly before changing it.
- Diffs under review, failing test code, and anything needed to decide on a fix.

## DON'T use them for
- Planning, debugging, or deciding what to change.
- Code edits to real projects (generated fixtures/boilerplate still get reviewed before use).
- Financial mapping, matching, or reconciliation logic.
- Any final answer to the user.

## Always
- Spot-check local output against the cited line ranges (Read those lines) before acting on it.
- Check the "Coverage:" line. If it is partial, lists INCOMPLETE ranges, or the output looks wrong
  or thin, re-read the source directly.
- If a tool returns "LOCAL LLM UNAVAILABLE", do the work yourself; don't retry in a loop.
- Speed is ~700 code lines/minute, so for a quick look at a small part of a file, Read it directly
  or narrow with `start_line`/`end_line`. `local_status` shows the server state and offload totals.
