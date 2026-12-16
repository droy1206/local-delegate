# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.3,<3", "httpx>=0.27"]
# ///
"""MCP server that lets Claude Code hand bulk work to the local llama-server.

Tools: local_extract, local_generate, local_status.
Every call is logged to D:/llm/logs/delegate-calls.jsonl.

Also a command line, so long jobs can run in the background (Bash run_in_background) and
scripts can use the model without Claude in the loop:
  uv run --quiet --script local_llm_mcp.py extract <path|glob> "<instructions>" [--regex R] [--context N]
                                                   [--start N] [--end N] [--out FILE]
  uv run --quiet --script local_llm_mcp.py generate --prompt-file F --out FILE [--system S] [--max-tokens N]
  uv run --quiet --script local_llm_mcp.py status
(local-extract.cmd / local-generate.cmd wrap the first two.)
"""
from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

LLM_URL = os.environ.get("LOCAL_LLM_URL", "http://127.0.0.1:8089")
# The Telegram bot's gate (telegram/bot.py): while the bot runs, every request takes a turn in the same line
# as the people chatting with it, one request at a time. Without the bot, requests go straight to LLM_URL.
GATE_URL = os.environ.get("LOCAL_LLM_GATE_URL", "http://127.0.0.1:8090")
GATE_WAIT_S = 1800  # on top of the request itself: time waiting in line behind Telegram users
MODEL = os.environ.get("LOCAL_LLM_MODEL", "qwen4-35b-a3b")  # label only: llama-server serves whatever it loaded
LOG_FILE = Path(os.environ.get("LOCAL_LLM_LOG", r"D:\llm\logs\delegate-calls.jsonl"))
MAX_FILE_BYTES = int(os.environ.get("LOCAL_LLM_MAX_FILE_MB", "64")) * 1024 * 1024
MAX_PROMPT_CHARS = int(os.environ.get("LOCAL_LLM_MAX_PROMPT_CHARS", "40000"))  # ~10k tokens; set when ctx was 32k, kept (largest real prompt: 4.7k chars)
# 8k-token chunks: best recall in the 2026-11-19 sweep (tests/chunk_sweep.py; 4k-24k): 96/98 class/raise
# items at 8k vs 87/98 at 10k and 92/98 at 12k, same speed. 40k chunks found only 11/25 raises (2026-11-10).
CHUNK_TOKENS = int(os.environ.get("LOCAL_LLM_CHUNK_TOKENS", "8000"))  # chosen for recall, not ctx size (ctx is 256k now)
CHUNK_TIMEOUT_S = float(os.environ.get("LOCAL_LLM_CHUNK_TIMEOUT_S", "600"))
# On-demand start: if the server is down, the first model call runs start-llm.ps1
# (which also launches idle-watch.ps1 to stop the server after LOCAL_LLM_IDLE_MINUTES without requests).
AUTOSTART = os.environ.get("LOCAL_LLM_AUTOSTART", "1") != "0"
START_SCRIPT = Path(os.environ.get("LOCAL_LLM_START_SCRIPT", r"D:\llm\local-delegate\start-llm.ps1"))
IDLE_MINUTES = int(os.environ.get("LOCAL_LLM_IDLE_MINUTES", "120"))
# Calls made by benchmarks/tests are tagged so local_status can report real savings separately.
BENCH = os.environ.get("LOCAL_LLM_BENCH", "0") == "1"
BENCH_PATH_MARKERS = ("\\local-delegate\\tests\\", "\\.venv\\")  # test inputs in the log before tagging existed
BENCH_BEFORE_TS = "2026-11-10"  # everything logged before this was setup testing
START_TIMEOUT_S = 300
ACTIVITY_FILE = LOG_FILE.parent / "last-activity"
MAX_HITS_SHOWN = 200
MAX_FILES = 50
QUOTE_LINES = 4
QUOTE_CHARS = 300

FALLBACK = (
    "LOCAL LLM UNAVAILABLE: {why}. Do this task yourself instead "
    "(read the file / write the output directly). To start the local server run "
    r"D:\llm\local-delegate\start-llm.cmd"
)

logging.getLogger("httpx").setLevel(logging.WARNING)
mcp = MCPServer("local-llm")


# ---------------------------------------------------------------- helpers
def _log(tool: str, **fields) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": tool, **({"bench": True} if BENCH else {}), **fields}
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def _fail(tool: str, t0: float, err: Exception, **fields) -> None:
    """Log a failed call (so the call log has every call), then the caller re-raises."""
    _log(tool, ok=False, error=str(err)[:200], seconds=round(time.time() - t0, 2), **fields)


def _client(timeout: float) -> httpx.Client:
    return httpx.Client(base_url=LLM_URL, timeout=httpx.Timeout(timeout, connect=3.0))


def _touch() -> None:
    """Mark activity so idle-watch.ps1 does not stop the server mid-task."""
    try:
        ACTIVITY_FILE.parent.mkdir(parents=True, exist_ok=True)
        ACTIVITY_FILE.touch()
    except OSError:
        pass


def _health() -> str | None:
    """None if healthy, else a short reason."""
    try:
        with _client(5) as c:
            r = c.get("/health")
            if r.status_code == 200 and r.json().get("status") == "ok":
                return None
            return f"server at {LLM_URL} not ready (HTTP {r.status_code})"
    except httpx.HTTPError as e:
        return f"cannot reach {LLM_URL} ({type(e).__name__})"


def _gate() -> dict | None:
    """The Telegram bot's line, if the bot is running: {"paused", "note", "busy"}; else None."""
    try:
        with httpx.Client(base_url=GATE_URL, timeout=httpx.Timeout(3.0, connect=1.0)) as c:
            r = c.get("/gate")
            return r.json() if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None


def _paused_error(note: str = "") -> ToolError:
    return ToolError("LOCAL LLM UNAVAILABLE: the owner switched the local model off (Telegram bot /off"
                     + (f": {note}" if note else "") + "), so the GPU is in use for something else. "
                     "Do this task yourself instead, and don't start the server.")


def _check_up() -> str:
    """Ensure the server is up, starting it on demand. Returns a note for the result ('' if it was already up).
    While the Telegram bot runs, the bot starts the model in our turn, and /off means: don't use it."""
    _touch()
    g = _gate()
    if g is not None and g.get("paused"):
        raise _paused_error(g.get("note") or "")
    shared = (f"(Shared with Telegram users: {g['busy']} request(s) were ahead in line.)\n"
              if g and g.get("busy") else "")
    why = _health()          # still start it here: extract counts tokens (/tokenize) outside the line
    if why is None:
        return shared
    if not AUTOSTART:
        raise ToolError(FALLBACK.format(why=why))
    t0 = time.time()
    # Output goes to a file, not a pipe: llama-server is a detached child of the script and would
    # otherwise inherit the pipe and keep it open forever.
    out = LOG_FILE.parent / "autostart.log"
    try:
        with out.open("w", encoding="utf-8") as f:
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(START_SCRIPT),
                 "-IdleMinutes", str(IDLE_MINUTES)],
                stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                timeout=START_TIMEOUT_S, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ToolError(FALLBACK.format(why=f"on-demand start failed ({type(e).__name__})")) from None
    why = _health()
    if why is not None:
        tail = out.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-3:]
        raise ToolError(FALLBACK.format(why=f"on-demand start failed: {why}; {' | '.join(tail)[:300]}"))
    _touch()
    log = out.read_text(encoding="utf-8", errors="replace")
    warn = " WARNING: model spilled into shared GPU memory, expect ~3x slower output." if "spilled" in log else ""
    _log("autostart", seconds=round(time.time() - t0, 1), spilled=bool(warn))
    return shared + f"(Local server was down; started it on demand in {time.time() - t0:.0f}s.{warn})\n"


def _chat(messages: list[dict], max_tokens: int, think: bool, schema: dict | None = None,
          temperature: float = 0.2) -> tuple[str, dict]:
    body: dict = {
        "model": MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "chat_template_kwargs": {"enable_thinking": think},
        "cache_prompt": True,
    }
    if schema:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}
    gate = _gate() is not None
    try:
        if gate:
            with httpx.Client(base_url=GATE_URL, timeout=httpx.Timeout(CHUNK_TIMEOUT_S + GATE_WAIT_S, connect=3.0),
                              headers={"X-Client": "Claude Code"}) as c:
                r = c.post("/v1/chat/completions", json=body)
        else:
            with _client(CHUNK_TIMEOUT_S) as c:
                r = c.post("/v1/chat/completions", json=body)
    except httpx.TimeoutException:
        raise ToolError(FALLBACK.format(why=f"request timed out after {CHUNK_TIMEOUT_S:.0f}s")) from None
    except httpx.HTTPError as e:
        raise ToolError(FALLBACK.format(why=f"cannot reach {LLM_URL} ({type(e).__name__})")) from None
    if r.status_code == 503 and gate and "switched the local model off" in r.text:
        raise _paused_error()
    if r.status_code != 200:
        raise ToolError(FALLBACK.format(why=f"server error HTTP {r.status_code}: {r.text[:300]}"))
    data = r.json()
    msg = data["choices"][0]["message"]
    content = msg.get("content") or ""
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.S).strip()
    usage = data.get("usage", {})
    usage["finish_reason"] = data["choices"][0].get("finish_reason")
    return content, usage


def _count_tokens(text: str) -> int:
    with _client(60) as c:
        r = c.post("/tokenize", json={"content": text})
        r.raise_for_status()
        return len(r.json()["tokens"])


def _parse_json(text: str) -> dict:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, flags=re.S)
        if not m:
            raise
        return json.loads(m.group(0))


EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "hits": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "start": {"type": "integer"},
                    "end": {"type": "integer"},
                    "note": {"type": "string"},
                },
                "required": ["start", "end", "note"],
            },
        },
        "summary": {"type": "string"},
    },
    "required": ["hits", "summary"],
}

# The slice comes BEFORE the instructions in the user message, so a second question about the same
# file reuses the server's cached prompt prefix (system + slice) and skips most of the prompt work.
EXTRACT_SYSTEM = (
    "You are a precise extraction engine. You receive a slice of a file; every line is prefixed "
    "with its 1-based line number and a '|'. Lines marked '... (lines A-B not shown ...)' were skipped "
    "and must not be cited. The instructions follow the slice. Report EVERY relevant line or block in "
    "this slice - do not stop after the first few. For each, give the exact start and end line numbers "
    "as printed and a short note (max 25 words). If nothing is relevant, return an empty hits list. "
    "'summary' is 1-3 sentences about what this slice contains that is relevant to the instructions "
    "(empty string if nothing). Output JSON only."
)


def _render(lines: list[str], nums: list[int]) -> str:
    out: list[str] = []
    prev = None
    for n in nums:
        if prev is not None and n != prev + 1:
            out.append(f"... (lines {prev + 1}-{n - 1} not shown: no regex match nearby)")
        out.append(f"{n}|{lines[n - 1]}")
        prev = n
    return "\n".join(out)


def _make_chunks(lines: list[str], nums: list[int]) -> list[tuple[int, int, str, int]]:
    """Split the selected line numbers into chunks that fit CHUNK_TOKENS (verified by tokenizer).

    Returns (first line, last line, text, number of lines in the chunk)."""
    chunks: list[tuple[int, int, str, int]] = []
    est_chars = CHUNK_TOKENS * 3  # first guess; verified/shrunk below
    i = 0
    while i < len(nums):
        size, j = 0, i
        while j < len(nums) and size < est_chars:
            size += len(lines[nums[j] - 1]) + 8
            j += 1
        while True:
            text = _render(lines, nums[i:j])
            ntok = _count_tokens(text)
            if ntok <= CHUNK_TOKENS or j - i == 1:
                break
            j = i + max(1, int((j - i) * CHUNK_TOKENS / ntok * 0.95))
        if ntok > CHUNK_TOKENS:  # a single line larger than a chunk: cut it, but say so
            text = f"{nums[i]}|{lines[nums[i] - 1][: CHUNK_TOKENS * 2]} [LINE TRUNCATED FOR LOCAL MODEL]"
        chunks.append((nums[i], nums[j - 1], text, j - i))
        i = j
    return chunks


def _quote(lines: list[str], s: int, e: int) -> str:
    out = []
    for n in range(s, min(e, s + QUOTE_LINES - 1) + 1):
        t = lines[n - 1]
        out.append(f"    {n}| {t[:QUOTE_CHARS]}{' ...' if len(t) > QUOTE_CHARS else ''}")
    if e - s + 1 > QUOTE_LINES:
        out.append(f"    ... ({e - s + 1 - QUOTE_LINES} more lines in range)")
    return "\n".join(out)


def _select_lines(lines: list[str], first: int, last: int, rx: re.Pattern | None,
                  context: int) -> tuple[list[int], int]:
    """Line numbers the model will read, and how many lines matched the regex (0 if no regex)."""
    if rx is None:
        return list(range(first, last + 1)), 0
    keep: set[int] = set()
    matches = 0
    for n in range(first, last + 1):
        if rx.search(lines[n - 1]):
            matches += 1
            keep.update(range(max(first, n - context), min(last, n + context) + 1))
    return sorted(keep), matches


def _is_text(p: Path) -> bool:
    with p.open("rb") as f:
        return b"\0" not in f.read(8192)


def _resolve_paths(path: str, paths: list[str] | None) -> tuple[list[Path], list[str]]:
    """Expand a file path or glob (plus optional extra paths) into files; returns (files, notes)."""
    files: list[Path] = []
    notes: list[str] = []
    for spec in [path, *(paths or [])]:
        if not spec:
            continue
        if any(ch in spec for ch in "*?["):
            found = sorted(Path(m) for m in glob.glob(spec, recursive=True) if Path(m).is_file())
            if not found:
                notes.append(f"pattern matched no files: {spec}")
            files.extend(found)
        else:
            files.append(Path(spec))
    seen: set[Path] = set()
    unique = [f for f in files if not (f in seen or seen.add(f))]
    if len(unique) > MAX_FILES:
        notes.append(f"{len(unique)} files matched; only the first {MAX_FILES} were processed "
                     f"(not processed: {', '.join(str(f) for f in unique[MAX_FILES:MAX_FILES + 5])}"
                     f"{' ...' if len(unique) > MAX_FILES + 5 else ''})")
        unique = unique[:MAX_FILES]
    return unique, notes


class _Up:
    """Starts the server lazily: a regex with no matches never needs the model."""

    def __init__(self) -> None:
        self.note: str | None = None

    def __call__(self) -> str:
        if self.note is None:
            self.note = _check_up()
        return self.note


def _extract_one(p: Path, instructions: str, first_req: int, end_req: int, rx: re.Pattern | None,
                 context: int, up: _Up) -> str:
    t0 = time.time()
    size = p.stat().st_size if p.is_file() else 0
    try:
        if not p.is_file():
            raise ToolError(f"Not a file: {p}")
        if size > MAX_FILE_BYTES:
            raise ToolError(f"File is {size / 1e6:.1f} MB, over the {MAX_FILE_BYTES / 1e6:.0f} MB limit "
                            "(LOCAL_LLM_MAX_FILE_MB). Use start_line/end_line on a smaller file or grep first.")
        if not _is_text(p):
            raise ToolError(f"Binary file skipped: {p}")
    except ToolError as e:
        _fail("local_extract", t0, e, path=str(p), input_bytes=size)
        raise
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    first = max(1, first_req)
    last = total if end_req in (0, None) or end_req > total else end_req
    if total == 0 or first > last:
        return f"Coverage: nothing to process (file has {total} lines; requested {first_req}-{end_req})."

    nums, matches = _select_lines(lines, first, last, rx, context)
    scope = ""
    if rx is not None:
        scope = (f" Regex prefilter /{rx.pattern}/ matched {matches:,} line(s); the model read only those "
                 f"+/-{context} lines ({len(nums):,} of {last - first + 1:,} lines). Lines outside those "
                 "windows were NOT read.")
        if not nums:
            _log("local_extract", path=str(p), input_bytes=size, lines=f"{first}-{last}/{total}", chunks=0,
                 failed_chunks=0, regex=rx.pattern, regex_matches=0, read_lines=0, local_prompt_tokens=0,
                 local_completion_tokens=0, output_chars=0, output_tokens_est=0, hits=0,
                 seconds=round(time.time() - t0, 1))
            return f"Coverage: regex /{rx.pattern}/ matched no line in {first:,}-{last:,} of {total:,}; model not run."

    try:
        start_note = up()
    except ToolError as e:
        _fail("local_extract", t0, e, path=str(p), input_bytes=size)
        raise
    chunks = _make_chunks(lines, nums)
    hits: list[tuple[int, int, str]] = []
    summaries: list[tuple[bool, str]] = []
    failed: list[str] = []
    prompt_tok = completion_tok = 0
    for i, (cs, ce, text, _n) in enumerate(chunks, 1):
        user = (f"File: {p.name} - slice lines {cs}-{ce} of {total}.\n"
                f"----- BEGIN SLICE -----\n{text}\n----- END SLICE -----\n\nInstructions: {instructions}")
        _touch()  # long multi-chunk jobs must not look idle to idle-watch.ps1
        try:
            content, usage = _chat([{"role": "system", "content": EXTRACT_SYSTEM},
                                    {"role": "user", "content": user}],
                                   max_tokens=4096, think=False, schema=EXTRACT_SCHEMA, temperature=0.0)
            prompt_tok += usage.get("prompt_tokens", 0)
            completion_tok += usage.get("completion_tokens", 0)
            if usage.get("finish_reason") == "length":
                failed.append(f"lines {cs}-{ce}: model output hit max_tokens (results for this chunk may be incomplete)")
            data = _parse_json(content)
            for h in data.get("hits", []):
                s, e = int(h["start"]), int(h.get("end", h["start"]))
                if e < s:
                    s, e = e, s
                if s < cs or e > ce:  # model cited a line outside its slice: clamp and flag
                    s, e = max(s, cs), min(e, ce)
                    if s > e:
                        failed.append(f"lines {cs}-{ce}: model cited out-of-range line {h['start']}, dropped")
                        continue
                hits.append((s, e, str(h.get("note", "")).strip()))
            if data.get("summary"):
                summaries.append((bool(data.get("hits")), f"[{cs}-{ce}] {data['summary'].strip()}"))
        except ToolError as e:
            if "UNAVAILABLE" in str(e) and i == 1:
                _fail("local_extract", t0, e, path=str(p), input_bytes=size)
                raise
            failed.append(f"lines {cs}-{ce}: {e}")
        except (json.JSONDecodeError, KeyError, ValueError, TypeError) as e:
            failed.append(f"lines {cs}-{ce}: unparseable model output ({type(e).__name__})")

    hits.sort()
    merged: list[tuple[int, int, str]] = []
    for s, e, n in hits:
        if merged and s <= merged[-1][1] + 1 and merged[-1][2] == n:
            merged[-1] = (merged[-1][0], max(e, merged[-1][1]), n)
        elif not (merged and (s, e) == merged[-1][:2]):
            merged.append((s, e, n))

    ok_chunks = len(chunks) - len({f.split(':')[0] for f in failed})
    cov = (f"Coverage: processed lines {first:,}-{last:,} of {total:,} in {len(chunks)} chunk(s); "
           f"{ok_chunks}/{len(chunks)} chunks OK.{scope}")
    if first != 1 or last != total:
        cov += f" NOTE: lines outside {first:,}-{last:,} were NOT scanned (range requested)."
    out = [cov]
    if failed:
        out.append("INCOMPLETE - re-read these ranges yourself:\n" + "\n".join(f"  - {f}" for f in failed))
    out.append(f"Hits: {len(merged)}" + (f" (showing first {MAX_HITS_SHOWN})" if len(merged) > MAX_HITS_SHOWN else ""))
    for s, e, n in merged[:MAX_HITS_SHOWN]:
        rng = f"L{s}" if s == e else f"L{s}-{e}"
        out.append(f"- {rng}: {n}\n{_quote(lines, s, e)}")
    if len(merged) > MAX_HITS_SHOWN:
        out.append(f"... {len(merged) - MAX_HITS_SHOWN} more hits not shown; narrow instructions or use start_line/end_line.")
    if summaries:
        # When some chunks had hits, skip the "nothing here" summaries of the others to save tokens.
        if merged:
            kept = [s for has, s in summaries if has]
            skipped = len(summaries) - len(kept)
        else:
            kept, skipped = [s for _, s in summaries], 0
        if kept:
            out.append("Chunk summaries:\n" + "\n".join(kept))
        if skipped:
            out.append(f"({skipped} other chunk(s) reported nothing relevant.)")
    result = "\n".join(out)
    _touch()

    _log("local_extract", path=str(p), input_bytes=size, lines=f"{first}-{last}/{total}", chunks=len(chunks),
         failed_chunks=len(failed), **({"regex": rx.pattern, "regex_matches": matches} if rx else {}),
         read_lines=len(nums), local_prompt_tokens=prompt_tok, local_completion_tokens=completion_tok,
         output_chars=len(result), output_tokens_est=len(result) // 4, hits=len(merged),
         seconds=round(time.time() - t0, 1))
    return start_note + result


def extract(path: str, instructions: str, start_line: int = 1, end_line: int = 0, regex: str = "",
            context_lines: int = 5, paths: list[str] | None = None) -> str:
    try:
        rx = re.compile(regex) if regex else None
    except re.error as e:
        raise ToolError(f"Invalid regex {regex!r}: {e}") from None
    context = max(0, min(int(context_lines), 200))
    files, notes = _resolve_paths(path, paths)
    if not files:
        raise ToolError("No files to process. " + "; ".join(notes))
    up = _Up()
    if len(files) == 1 and not notes:
        return _extract_one(files[0], instructions, start_line, end_line, rx, context, up) + \
            "\n(Local model output: verify cited lines before acting.)"
    out = [f"Files: {len(files)}" + (f" ({'; '.join(notes)})" if notes else "")]
    for f in files:
        try:
            body = _extract_one(f, instructions, start_line, end_line, rx, context, up)
        except ToolError as e:
            if "UNAVAILABLE" in str(e):
                raise
            body = f"SKIPPED: {e}"
        out.append(f"=== {f} ===\n{body}")
    out.append("(Local model output: verify cited lines before acting.)")
    return "\n".join(out)


def generate(prompt: str, system: str | None = None, max_tokens: int = 2048, think: bool = False,
             out_path: str = "", overwrite: bool = False) -> str:
    t0 = time.time()
    in_chars = len(prompt) + len(system or "")
    if in_chars > MAX_PROMPT_CHARS:
        _fail("local_generate", t0, ValueError("prompt over size limit"), input_chars=in_chars)
        raise ToolError(f"Prompt is {len(prompt):,} chars, over the {MAX_PROMPT_CHARS:,} limit "
                        "(LOCAL_LLM_MAX_PROMPT_CHARS). Trim the context.")
    target = Path(out_path) if out_path else None
    if target is not None:
        if not target.is_absolute():
            raise ToolError(f"out_path must be absolute: {out_path}")
        if target.exists() and not overwrite:
            raise ToolError(f"{target} already exists; pass overwrite=true to replace it.")
    max_tokens = max(16, min(int(max_tokens), 6144))  # + 4096 think budget + ~10k prompt: fits any ctx since 32k
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    try:
        start_note = _check_up()
        content, usage = _chat(msgs, max_tokens=max_tokens + (4096 if think else 0), think=think)
        _touch()
    except ToolError as e:
        _fail("local_generate", t0, e, input_chars=in_chars)
        raise
    cut = usage.get("finish_reason") == "length"
    if target is None:
        note = (f"\n\n[WARNING: output was cut off at max_tokens={max_tokens}; raise max_tokens or split the task.]"
                if cut else "")
        result = start_note + content + note
    else:
        # A file wants the bare content: drop one wrapping ```lang ... ``` fence, and say so.
        body, stripped = content, False
        m = re.fullmatch(r"```[\w+-]*\n(.*?)\n?```", content.strip(), flags=re.S)
        if m:
            body, stripped = m.group(1), True
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8", newline="\n") as f:
            f.write(body if body.endswith("\n") else body + "\n")
        n_lines = body.count("\n") + (0 if body.endswith("\n") else 1)
        result = (start_note + f"Wrote {n_lines:,} lines / {len(body):,} chars to {target}."
                  + (" Removed a wrapping ``` code fence." if stripped else "")
                  + (f" WARNING: output was cut off at max_tokens={max_tokens}; the file is incomplete." if cut else "")
                  + " Not shown here: validate it (run/grep/read parts) before use.")
    _log("local_generate", input_chars=in_chars, think=think, out_path=str(target) if target else None,
         local_prompt_tokens=usage.get("prompt_tokens"), local_completion_tokens=usage.get("completion_tokens"),
         output_chars=len(result), output_tokens_est=len(result) // 4, seconds=round(time.time() - t0, 1))
    return result


def _is_bench(c: dict) -> bool:
    return bool(c.get("bench")) or c.get("ts", "") < BENCH_BEFORE_TS or \
        any(m in (c.get("path") or "") for m in BENCH_PATH_MARKERS)


def status() -> str:
    t0 = time.time()
    lines = []
    try:
        with _client(5) as c:
            h = c.get("/health").json()
            models = [m["id"] for m in c.get("/v1/models").json().get("data", [])]
            props = c.get("/props").json()
        n_ctx = (props.get("default_generation_settings") or {}).get("n_ctx") or props.get("n_ctx")
        lines.append(f"UP at {LLM_URL} - status={h.get('status')}, model={', '.join(models)}, context={n_ctx}")
    except Exception as e:  # noqa: BLE001
        lines.append(f"DOWN: cannot reach {LLM_URL} ({type(e).__name__}). "
                     + ("It starts automatically on the next local_extract/local_generate call."
                        if AUTOSTART else r"Start it with D:\llm\local-delegate\start-llm.cmd, or do the work yourself."))
    g = _gate()
    lines.append("Telegram bot: not running (requests go straight to the model)." if g is None else
                 f"Telegram bot: running; requests take turns with its users at {GATE_URL} "
                 f"({g['busy']} in line now)" + (". The owner switched the model OFF: don't use it." if g["paused"] else "."))
    if LOG_FILE.exists():
        calls = [json.loads(l) for l in LOG_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
        work = [c for c in calls if c["tool"] in ("local_extract", "local_generate") and c.get("ok", True)]
        for label, group in (("Real work", [c for c in work if not _is_bench(c)]),
                             ("Benchmarks/tests", [c for c in work if _is_bench(c)])):
            pt = sum(c.get("local_prompt_tokens") or 0 for c in group)
            ot = sum(c.get("output_tokens_est") or 0 for c in group)
            lines.append(f"{label}: {len(group)} calls; {pt:,} tokens read locally, ~{ot:,} returned to Claude "
                         f"(net ~{max(pt - ot, 0):,} offloaded).")
        lines.append(f"Log: {LOG_FILE}")
    _log("local_status", seconds=round(time.time() - t0, 2), output_chars=len("\n".join(lines)))
    return "\n".join(lines)


# ---------------------------------------------------------------- MCP tools
# Docstrings are what Claude sees in every session: keep them short.
@mcp.tool()
def local_extract(path: str, instructions: str, start_line: int = 1, end_line: int = 0, regex: str = "",
                  context_lines: int = 5, paths: list[str] | None = None) -> str:
    """Read large files/logs with the LOCAL model; returns only cited line ranges with quotes from the file.

    For files over ~500 lines, logs, and "where is X" across many files. ~700 code lines/min.
    Output is leads, not truth: verify cited lines. Check the Coverage line.

    Args:
        path: absolute file path, or a glob (e.g. C:/repo/docs/**/*.md; max 50 files).
        instructions: what to find/extract/summarize.
        start_line / end_line: optional 1-based range (end_line 0 = end of file).
        regex: optional Python regex prefilter: the model reads only matching lines +/- context_lines.
            Use it for logs (e.g. "(?i)error|fatal|exception|fail"); much faster on big files.
        context_lines: lines kept around each regex match (default 5).
        paths: optional extra absolute file paths or globs.
    """
    return extract(path, instructions, start_line, end_line, regex, context_lines, paths)


@mcp.tool()
def local_generate(prompt: str, system: str | None = None, max_tokens: int = 2048, think: bool = False,
                   out_path: str = "", overwrite: bool = False) -> str:
    """Generate boilerplate, fixtures, synthetic data or docstrings with the LOCAL model.

    Not for planning, debugging, real-project code edits, financial logic or final answers.
    Prefer out_path: the text goes straight to that file and only a one-line receipt comes back.

    Args:
        prompt: full task incl. any code/context needed.
        system: optional system prompt.
        max_tokens: output cap (default 2048, max 6144).
        think: enable reasoning (slower).
        out_path: absolute file to write the output to (a wrapping ``` fence is removed).
        overwrite: allow replacing an existing out_path.
    """
    return generate(prompt, system, max_tokens, think, out_path, overwrite)


@mcp.tool()
def local_status() -> str:
    """Local LLM server up/down, model, and offload totals (real work vs benchmarks)."""
    return status()


# ---------------------------------------------------------------- command line
def _cli(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="local_llm_mcp.py", description="Local LLM jobs without MCP.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("extract")
    e.add_argument("path")
    e.add_argument("instructions")
    e.add_argument("--regex", default="")
    e.add_argument("--context", type=int, default=5)
    e.add_argument("--start", type=int, default=1)
    e.add_argument("--end", type=int, default=0)
    e.add_argument("--out", default="", help="write the result here instead of stdout")
    g = sub.add_parser("generate")
    g.add_argument("--prompt-file", required=True)
    g.add_argument("--out", required=True)
    g.add_argument("--system", default=None)
    g.add_argument("--max-tokens", type=int, default=2048)
    g.add_argument("--overwrite", action="store_true")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252
        stream.reconfigure(encoding="utf-8")
    try:
        if a.cmd == "extract":
            text = extract(a.path, a.instructions, a.start, a.end, a.regex, a.context)
            if a.out:
                Path(a.out).write_text(text + "\n", encoding="utf-8")
                print(f"Wrote result to {a.out}")
            else:
                print(text)
        elif a.cmd == "generate":
            prompt = Path(a.prompt_file).read_text(encoding="utf-8")
            print(generate(prompt, a.system, a.max_tokens, False, str(Path(a.out).resolve()), a.overwrite))
        else:
            print(status())
    except ToolError as err:
        print(str(err), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(_cli(sys.argv[1:]))
    mcp.run()
