# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.3,<3", "httpx>=0.27"]
# ///
"""MCP server that lets Claude Code hand bulk work to the local llama-server.

Tools: local_extract, local_generate, local_status.
Every call is logged to D:/llm/logs/delegate-calls.jsonl.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

LLM_URL = os.environ.get("LOCAL_LLM_URL", "http://127.0.0.1:8089")
MODEL = os.environ.get("LOCAL_LLM_MODEL", "qwen3.8-27b")
LOG_FILE = Path(os.environ.get("LOCAL_LLM_LOG", r"D:\llm\logs\delegate-calls.jsonl"))
MAX_FILE_BYTES = int(os.environ.get("LOCAL_LLM_MAX_FILE_MB", "64")) * 1024 * 1024
MAX_PROMPT_CHARS = int(os.environ.get("LOCAL_LLM_MAX_PROMPT_CHARS", "40000"))  # ~10k tokens; server ctx is 20k
# 10k-token chunks: on code, 40k chunks found 11/25 raise sites vs 17-21/25 at 10k (2026-11-10 test).
CHUNK_TOKENS = int(os.environ.get("LOCAL_LLM_CHUNK_TOKENS", "10000"))  # of the 20k context
CHUNK_TIMEOUT_S = float(os.environ.get("LOCAL_LLM_CHUNK_TIMEOUT_S", "600"))
# On-demand start: if the server is down, the first local_extract/local_generate call runs start-llm.ps1
# (which also launches idle-watch.ps1 to stop the server after LOCAL_LLM_IDLE_MINUTES without requests).
AUTOSTART = os.environ.get("LOCAL_LLM_AUTOSTART", "1") != "0"
START_SCRIPT = Path(os.environ.get("LOCAL_LLM_START_SCRIPT", r"D:\llm\local-delegate\start-llm.ps1"))
IDLE_MINUTES = int(os.environ.get("LOCAL_LLM_IDLE_MINUTES", "20"))
START_TIMEOUT_S = 300
ACTIVITY_FILE = LOG_FILE.parent / "last-activity"
MAX_HITS_SHOWN = 200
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
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tool": tool, **fields}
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


def _check_up() -> str:
    """Ensure the server is up, starting it on demand. Returns a note for the result ('' if it was already up)."""
    _touch()
    why = _health()
    if why is None:
        return ""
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
    return f"(Local server was down; started it on demand in {time.time() - t0:.0f}s.{warn})\n"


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
    if schema and not think:
        body["response_format"] = {"type": "json_schema", "json_schema": {"name": "out", "schema": schema}}
    try:
        with _client(CHUNK_TIMEOUT_S) as c:
            r = c.post("/v1/chat/completions", json=body)
    except httpx.TimeoutException:
        raise ToolError(FALLBACK.format(why=f"request timed out after {CHUNK_TIMEOUT_S:.0f}s")) from None
    except httpx.HTTPError as e:
        raise ToolError(FALLBACK.format(why=f"cannot reach {LLM_URL} ({type(e).__name__})")) from None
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

EXTRACT_SYSTEM = (
    "You are a precise extraction engine. You receive a slice of a file; every line is prefixed "
    "with its 1-based line number and a '|'. Follow the user's instructions and report EVERY "
    "relevant line or block in this slice - do not stop after the first few. For each, give the exact "
    "start and end line numbers as printed and a short note (max 25 words). If nothing is relevant, "
    "return an empty hits list. 'summary' is 1-3 sentences about what this slice contains that is "
    "relevant to the instructions (empty string if nothing). Output JSON only."
)


def _make_chunks(lines: list[str], first: int, last: int) -> list[tuple[int, int, str]]:
    """Split lines[first-1:last] into numbered chunks that fit CHUNK_TOKENS (verified by tokenizer)."""
    chunks: list[tuple[int, int, str]] = []
    start = first
    est_chars = CHUNK_TOKENS * 3  # first guess; verified/shrunk below
    while start <= last:
        size, end = 0, start - 1
        while end < last and size < est_chars:
            end += 1
            size += len(lines[end - 1]) + 8
        while True:
            text = "\n".join(f"{n}|{lines[n - 1]}" for n in range(start, end + 1))
            ntok = _count_tokens(text)
            if ntok <= CHUNK_TOKENS or end == start:
                break
            end = start + max(0, int((end - start) * CHUNK_TOKENS / ntok * 0.95))
        if ntok > CHUNK_TOKENS:  # a single line larger than a chunk: cut it, but say so
            text = f"{start}|{lines[start - 1][: CHUNK_TOKENS * 2]} [LINE TRUNCATED FOR LOCAL MODEL]"
        chunks.append((start, end, text))
        start = end + 1
    return chunks


def _quote(lines: list[str], s: int, e: int) -> str:
    out = []
    for n in range(s, min(e, s + QUOTE_LINES - 1) + 1):
        t = lines[n - 1]
        out.append(f"    {n}| {t[:QUOTE_CHARS]}{' ...' if len(t) > QUOTE_CHARS else ''}")
    if e - s + 1 > QUOTE_LINES:
        out.append(f"    ... ({e - s + 1 - QUOTE_LINES} more lines in range)")
    return "\n".join(out)


# ---------------------------------------------------------------- tools
@mcp.tool()
def local_extract(path: str, instructions: str, think: bool = False,
                  start_line: int = 1, end_line: int = 0) -> str:
    """Read a large local file with the LOCAL model and return only the parts relevant to `instructions`.

    Use for files/logs over ~500 lines and first-pass "where is X" searches. Results cite line
    ranges and quote the actual file text (quotes come from the file, not the model) so you can
    spot-check. The file is split into chunks if needed; the result always states coverage.
    The local model can MISS things: treat output as leads, verify cited lines before acting.
    Throughput is roughly 10k tokens/minute (~700 code lines/min), so very large files take minutes.

    Args:
        path: absolute path to a text file.
        instructions: what to find/extract/summarize, e.g. "every ERROR or stack trace and its cause".
        think: enable the model's reasoning for harder extraction jobs (slower).
        start_line / end_line: optional 1-based range to limit the scan (end_line 0 = end of file).
    """
    t0 = time.time()
    p = Path(path)
    size = p.stat().st_size if p.is_file() else 0
    try:
        if not p.is_file():
            raise ToolError(f"Not a file: {path}")
        if size > MAX_FILE_BYTES:
            raise ToolError(f"File is {size / 1e6:.1f} MB, over the {MAX_FILE_BYTES / 1e6:.0f} MB limit "
                            "(LOCAL_LLM_MAX_FILE_MB). Use start_line/end_line on a smaller file or grep first.")
        start_note = _check_up()
    except ToolError as e:
        _fail("local_extract", t0, e, path=str(p), input_bytes=size)
        raise
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    first = max(1, start_line)
    last = total if end_line in (0, None) or end_line > total else end_line
    if total == 0 or first > last:
        return f"Coverage: nothing to process (file has {total} lines; requested {start_line}-{end_line})."

    chunks = _make_chunks(lines, first, last)
    hits: list[tuple[int, int, str]] = []
    summaries: list[str] = []
    failed: list[str] = []
    prompt_tok = completion_tok = 0
    for i, (cs, ce, text) in enumerate(chunks, 1):
        user = (f"Instructions: {instructions}\n\nFile: {p.name} - slice lines {cs}-{ce} of {total}.\n"
                f"----- BEGIN SLICE -----\n{text}\n----- END SLICE -----")
        _touch()  # long multi-chunk jobs must not look idle to idle-watch.ps1
        try:
            content, usage = _chat([{"role": "system", "content": EXTRACT_SYSTEM},
                                    {"role": "user", "content": user}],
                                   max_tokens=8192 if think else 4096, think=think,
                                   schema=EXTRACT_SCHEMA, temperature=0.0)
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
           f"{ok_chunks}/{len(chunks)} chunks OK.")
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
    out.append("(Local model output: verify cited lines before acting.)")
    result = start_note + "\n".join(out)
    _touch()

    _log("local_extract", path=str(p), input_bytes=size, lines=f"{first}-{last}/{total}", chunks=len(chunks),
         failed_chunks=len(failed), think=think, local_prompt_tokens=prompt_tok,
         local_completion_tokens=completion_tok, output_chars=len(result),
         output_tokens_est=len(result) // 4, hits=len(merged), seconds=round(time.time() - t0, 1))
    return result


@mcp.tool()
def local_generate(prompt: str, system: str | None = None, max_tokens: int = 2048, think: bool = False) -> str:
    """Generate text with the LOCAL model: boilerplate, test fixtures, synthetic data, docstrings.

    Not for planning, debugging, real-project code edits, financial logic, or final answers.
    Review the output before using it.

    Args:
        prompt: full task description including any code/context the model needs.
        system: optional system prompt.
        max_tokens: output cap (default 2048, max 6144; prompt + output must fit the 20k context).
        think: enable reasoning (slower, sometimes better for tricky fixtures).
    """
    t0 = time.time()
    if len(prompt) + len(system or "") > MAX_PROMPT_CHARS:
        _fail("local_generate", t0, ValueError("prompt over size limit"), input_chars=len(prompt) + len(system or ""))
        raise ToolError(f"Prompt is {len(prompt):,} chars, over the {MAX_PROMPT_CHARS:,} limit "
                           "(LOCAL_LLM_MAX_PROMPT_CHARS). Trim the context.")
    max_tokens = max(16, min(int(max_tokens), 6144))  # + 4096 think budget + ~10k prompt <= 20k ctx
    msgs = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    try:
        start_note = _check_up()
        content, usage = _chat(msgs, max_tokens=max_tokens + (4096 if think else 0), think=think)
        _touch()
    except ToolError as e:
        _fail("local_generate", t0, e, input_chars=len(prompt) + len(system or ""))
        raise
    note = ""
    if usage.get("finish_reason") == "length":
        note = f"\n\n[WARNING: output was cut off at max_tokens={max_tokens}; raise max_tokens or split the task.]"
    result = start_note + content + note
    _log("local_generate", input_chars=len(prompt) + len(system or ""), think=think,
         local_prompt_tokens=usage.get("prompt_tokens"), local_completion_tokens=usage.get("completion_tokens"),
         output_chars=len(result), output_tokens_est=len(result) // 4, seconds=round(time.time() - t0, 1))
    return result


@mcp.tool()
def local_status() -> str:
    """Report whether the local LLM server is up, which model is loaded, and offload totals so far."""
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
    if LOG_FILE.exists():
        calls = [json.loads(l) for l in LOG_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
        work = [c for c in calls if c["tool"] != "local_status" and c.get("ok", True)]
        pt = sum(c.get("local_prompt_tokens") or 0 for c in work)
        ot = sum(c.get("output_tokens_est") or 0 for c in work)
        lines.append(f"Log: {len(work)} delegated calls; {pt:,} tokens read locally, ~{ot:,} tokens returned "
                     f"to Claude (net ~{max(pt - ot, 0):,} tokens offloaded). File: {LOG_FILE}")
    _log("local_status", seconds=round(time.time() - t0, 2), output_chars=len("\n".join(lines)))
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run()
