# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Call local_extract directly (no MCP transport) and score it against the ground truth.
Usage: python run_extract.py <log> [start_line] [end_line] [regex]"""
import importlib.util
import json
import os
import re
import sys
import time
from pathlib import Path

here = Path(__file__).resolve().parent
os.environ["LOCAL_LLM_BENCH"] = "1"  # keep test runs out of the real-savings totals
spec = importlib.util.spec_from_file_location("local_llm_mcp", here.parent / "local_llm_mcp.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

log = str((here / sys.argv[1]).resolve())
s = int(sys.argv[2]) if len(sys.argv) > 2 else 1
e = int(sys.argv[3]) if len(sys.argv) > 3 else 0
rx = sys.argv[4] if len(sys.argv) > 4 else ""
instr = ("Find every error, failure, crash, or serious problem (ERROR/FATAL/CRITICAL lines, stack traces, "
         "and failures described in INFO lines). Ignore routine slow-query WARN lines.")
t0 = time.time()
out = mod.extract(log, instr, start_line=s, end_line=e, regex=rx)
dt = time.time() - t0
print(out)
print(f"\n=== elapsed {dt:.0f}s")

truth = json.loads(Path(log + ".truth.json").read_text())
hi = e or 10**9
truth = [t for t in truth if s <= t["start"] <= hi]
cited = [(int(a), int(b or a)) for a, b in re.findall(r"^- L(\d+)(?:-(\d+))?:", out, flags=re.M)]
found = [t for t in truth if any(a <= t["start"] <= b or a <= t["end"] <= b for a, b in cited)]
exact = [t for t in truth if (t["start"], t["end"]) in cited or (t["start"], t["start"]) in cited]
extra = [c for c in cited if not any(c[0] <= t["end"] and t["start"] <= c[1] for t in truth)]
print(f"=== planted {len(truth)} | found {len(found)} | exact start line {len(exact)} | extra hits {len(extra)} {extra[:10]}")
for t in truth:
    print(("  FOUND " if t in found else "  MISSED ") + f"L{t['start']}-{t['end']}: {t['text'][:70]}")
