# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Generate a synthetic app log with planted problems; writes the log and a ground-truth JSON."""
import json
import random
import sys
from datetime import datetime, timedelta

n = int(sys.argv[1]) if len(sys.argv) > 1 else 50_000
out = sys.argv[2] if len(sys.argv) > 2 else "synthetic.log"
rng = random.Random(42)
t = datetime(2026, 11, 8, 0, 0, 0)
svc = ["api", "worker", "db", "cache", "auth"]
normal = [
    "INFO  {s}: request GET /v1/items/{i} 200 in {ms}ms",
    "DEBUG {s}: cache hit key=item:{i}",
    "INFO  {s}: job {i} completed in {ms}ms",
    "DEBUG {s}: pool size=16 active={a}",
    "WARN  {s}: slow query {ms}ms (threshold 500ms)",   # benign noise, not a planted error
    "INFO  {s}: heartbeat ok",
]
# (line, lines-of-text) planted problems; multi-line entries are a single incident.
planted = {
    7_431: ["ERROR db: deadlock detected on table ledger_entries, transaction 88121 rolled back"],
    15_002: ["ERROR api: unhandled exception in /v1/payments",
             "Traceback (most recent call last):",
             '  File "app/payments.py", line 212, in charge',
             "KeyError: 'currency'"],
    23_777: ["FATAL worker: out of memory, killing job 50123 (rss=31.8GB)"],
    31_150: ["INFO  auth: token refresh failed for user 9921 - upstream returned 503, retry scheduled"],
    38_909: ["ERROR cache: connection reset by peer 10.0.4.17:6379"],
    49_990: ["CRITICAL api: disk /var/data 99% full, writes will fail"],
}
truth = []
lines = []
while len(lines) < n:
    ln = len(lines) + 1
    t += timedelta(milliseconds=rng.randint(5, 400))
    ts = t.strftime("%H:%M:%S.%f")[:-3]
    if ln in planted:
        block = planted[ln]
        truth.append({"start": ln, "end": ln + len(block) - 1, "text": block[0]})
        lines.extend(f"{ts} {b}" if j == 0 else b for j, b in enumerate(block))
        continue
    tmpl = rng.choice(normal)
    lines.append(f"{ts} " + tmpl.format(s=rng.choice(svc), i=rng.randint(1, 99999), ms=rng.randint(1, 900), a=rng.randint(0, 16)))
lines = lines[:n]
with open(out, "w", encoding="utf-8", newline="\n") as f:
    f.write("\n".join(lines) + "\n")
with open(out + ".truth.json", "w") as f:
    json.dump(truth, f, indent=1)
print(f"wrote {len(lines)} lines to {out}; planted {len(truth)} incidents at {[x['start'] for x in truth]}")
