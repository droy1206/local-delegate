# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Does keeping Qwen4's 10.7 GB n-gram table on the SSD (memory-mapped, read lazily) instead of in RAM cost time?

Compares the default setup (--load-mode none: whole table loaded into RAM) with --load-mode mmap --lazy-mode on
(table rows read from the file on demand; Windows keeps them cached while RAM is free).
Phases: B-cold (file cache pushed out first), B-warm (same prompts again), A (default).
Prompts are real, varied code (household-treasury sources), so the hashed n-gram rows are not artificially reused.
The main server and the Telegram bot must be off (same VRAM). Server runs on port 8091 (8090 is the bot's gate).

  uv run --quiet --no-project --with psutil python -I tests\\bench_ngram_table.py
"""
import json
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

import psutil

ROOT = Path(r"D:\llm")
EXE = ROOT / "bin" / "vulkan-b13042" / "llama-server.exe"
MODEL = ROOT / "models" / "qwen4" / "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf"
MMPROJ = ROOT / "models" / "qwen4" / "mmproj-F16.gguf"
FLUSH_FILES = [ROOT / "models" / "Qwen3.8-27B-UD-IQ4_XS.gguf", MODEL]       # big files that are NOT the table
DISK = "PhysicalDrive3"                                                      # D: (the models' NVMe drive)
LAST_ACTIVITY = ROOT / "logs" / "last-activity"
PORT = 8091
OUT = Path(__file__).resolve().parent.parent / "bench-ngram-results.jsonl"
CORPUS = Path(r"C:\dev\household-treasury")

COMMON = ["-m", str(MODEL), "-c", "131072", "-np", "1", "-ngl", "99",
          "--n-cpu-moe", "34", "-ot", "per_layer_token_embd=CPU", "-b", "4096", "-ub", "4096",
          "--spec-type", "draft-mtp", "--spec-draft-n-max", "2", "--mmproj", str(MMPROJ),
          "--fit", "off", "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",
          "--host", "127.0.0.1", "--port", str(PORT), "--no-webui"]
SETUPS = {"A_ram (default)": ["--load-mode", "none"],
          "B_ssd (mmap+lazy)": ["--load-mode", "mmap", "--lazy-mode", "on"]}
# (name, prompt tokens wanted, tokens to generate)
TESTS = [("chat 300", 300, 300), ("chat 2k", 2000, 200), ("extract 7k", 7000, 200),
         ("file 52k", 52000, 1), ("file 86k", 86000, 1)]


def corpus_text():
    skip = {"node_modules", "dist", "build", ".next", "coverage", ".turbo", ".git"}
    parts = []
    for p in sorted(CORPUS.rglob("*")):
        if p.suffix not in (".ts", ".tsx", ".md", ".py") or skip & set(p.parts) or not p.is_file():
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        lines = t.splitlines() or [""]
        if len(t) < 200 or len(t) / len(lines) > 200:            # tiny or minified/generated
            continue
        parts.append(f"// ===== file: {p.relative_to(CORPUS).as_posix()}\n{t}")
    return "\n".join(parts)


def prompts():
    text, at, out = corpus_text(), 0, {}
    for name, toks, _ in TESTS:                                  # each test gets its own, non-overlapping slice
        n = int(toks * 3.2)
        out[name] = "Summarize what the following code does.\n\n" + text[at:at + n] + "\n\nSummary:"
        at += n
    print(f"corpus {len(text):,} chars, used {at:,}", flush=True)
    return out


class Watch:
    """Samples free RAM and the server's memory every 0.5 s; keeps idle-watch from stopping anything."""
    def __init__(self, pid):
        self.proc, self.min_free, self.peak_rss, self.stop = psutil.Process(pid), 1e12, 0, threading.Event()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        last_touch = 0
        while not self.stop.is_set():
            self.min_free = min(self.min_free, psutil.virtual_memory().available)
            try:
                self.peak_rss = max(self.peak_rss, self.proc.memory_info().rss)
            except psutil.Error:
                pass
            if time.time() - last_touch > 30:
                LAST_ACTIVITY.touch(); last_touch = time.time()
            self.stop.wait(0.5)

    def reset(self):
        self.min_free = psutil.virtual_memory().available


def ssd_read():
    return psutil.disk_io_counters(perdisk=True)[DISK].read_bytes


def post(path, body, timeout=3600):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def start(setup):
    log = open(Path(__import__("tempfile").gettempdir()) / "bench-ngram-server.log", "w")
    t0 = time.time()
    p = subprocess.Popen([str(EXE)] + COMMON + SETUPS[setup], stdout=log, stderr=subprocess.STDOUT,
                         creationflags=subprocess.CREATE_NO_WINDOW)
    while time.time() - t0 < 600:
        if p.poll() is not None:
            raise SystemExit(f"server exited while loading ({setup}); see {log.name}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2) as r:
                if json.load(r).get("status") == "ok":
                    return p, time.time() - t0
        except OSError:
            pass
        time.sleep(1)
    p.kill(); raise SystemExit("server did not become ready in 10 min")


def flush_cache():
    """Not admin, so the standby list can't be emptied directly: read ~39 GB of other files to push it out."""
    t0, total = time.time(), 0
    for f in FLUSH_FILES:
        with open(f, "rb", buffering=0) as fh:
            while chunk := fh.read(64 << 20):
                total += len(chunk)
    print(f"flushed file cache: read {total / 2**30:.1f} GB in {time.time() - t0:.0f} s", flush=True)


LIMIT_S = 600       # a long prompt that takes longer than this counts as stalled (one SSD-mode run hung at 28k)


def run_tests(setup, phase, ps, p, load_s, tests=None, record=True):
    w = Watch(p.pid)
    post("/completion", {"prompt": "Hello", "n_predict": 4, "cache_prompt": False})     # compile/warm the graph
    for name, _, gen in tests or TESTS:
        w.reset(); r0, t0 = ssd_read(), time.time()
        try:
            r = post("/completion", {"prompt": ps[name], "n_predict": gen, "cache_prompt": False, "temperature": 0,
                                     "ignore_eos": True}, timeout=LIMIT_S)
        except OSError as e:
            row = {"setup": setup, "phase": phase, "test": name, "error": f"{type(e).__name__} after "
                   f"{time.time() - t0:.0f} s", "ssd_read_mb": round((ssd_read() - r0) / 2**20),
                   "min_free_ram_gb": round(w.min_free / 2**30, 1), "server_rss_gb": round(w.peak_rss / 2**30, 1),
                   "when": time.strftime("%Y-%m-%dT%H:%M:%S")}
            print(json.dumps(row), flush=True)
            with OUT.open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
            break                                             # the server is stuck: stop this setup here
        t = r["timings"]
        if not record:
            continue
        row = {"setup": setup, "phase": phase, "test": name, "prompt_tok": t["prompt_n"],
               "read_s": round(t["prompt_ms"] / 1000, 2), "prompt_tps": round(t["prompt_per_second"], 1),
               "gen_tok": t["predicted_n"], "write_s": round(t["predicted_ms"] / 1000, 2),
               "gen_tps": round(t["predicted_per_second"], 1), "total_s": round(time.time() - t0, 2),
               "ssd_read_mb": round((ssd_read() - r0) / 2**20), "min_free_ram_gb": round(w.min_free / 2**30, 1),
               "server_rss_gb": round(w.peak_rss / 2**30, 1), "load_s": round(load_s),
               "when": time.strftime("%Y-%m-%dT%H:%M:%S")}
        print(json.dumps(row), flush=True)
        with OUT.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
    w.stop.set()


def main():
    ps = prompts()
    if sys.argv[1:] == ["rest"]:      # after the 12-11 hang: SSD warm (short tests), then RAM mode (all tests)
        p, load_s = start("B_ssd (mmap+lazy)")
        try:
            run_tests("B_ssd (mmap+lazy)", "warmup", ps, p, load_s, TESTS[:3], record=False)
            run_tests("B_ssd (mmap+lazy)", "warm", ps, p, load_s, TESTS[:3])
        finally:
            p.kill(); p.wait(); time.sleep(5)
        p, load_s = start("A_ram (default)")
        try:
            run_tests("A_ram (default)", "-", ps, p, load_s)
        finally:
            p.kill(); p.wait()
        return
    flush_cache()
    p, load_s = start("B_ssd (mmap+lazy)")
    try:
        run_tests("B_ssd (mmap+lazy)", "cold", ps, p, load_s)
        run_tests("B_ssd (mmap+lazy)", "warm", ps, p, load_s)
    finally:
        p.kill(); p.wait(); time.sleep(5)
    p, load_s = start("A_ram (default)")
    try:
        run_tests("A_ram (default)", "-", ps, p, load_s)
    finally:
        p.kill(); p.wait()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
