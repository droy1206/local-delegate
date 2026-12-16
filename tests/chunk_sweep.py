# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Find the best LOCAL_LLM_CHUNK_TOKENS: run local_extract at several chunk sizes on tasks with exact
ground truth and score recall, wrong hits, failed chunks and time.

Usage (server must be up):
  uv run --with "mcp>=2.3,<3" --with httpx python tests/chunk_sweep.py [sizes...] [--tasks classes_raises,defs,log]
Results are appended to tests/chunk_sweep.csv.

Tasks (inputs are copies of pytest 9.2.0 files in tests/corpus, so results stay comparable):
  classes_raises  pytest_fixtures.py (2,622 lines): every top-level class + every raise (ast ground truth;
                  the 2026-11-10 model-switch test)
  defs            pytest_python.py (1,857 lines): every def line (dense task, many hits per chunk)
  log             synthetic.log lines 7001-9000 and 14001-16000, no regex (planted incidents)
"""
import ast
import csv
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
mod.MAX_HITS_SHOWN = 10**6  # score every hit, not just the first 200

CITE = re.compile(r"^- L(\d+)(?:-(\d+))?:", re.M)


def cited(out: str) -> list[tuple[int, int]]:
    return [(int(a), int(b or a)) for a, b in CITE.findall(out)]


def failed_chunks(out: str) -> int:
    m = re.search(r"in (\d+) chunk\(s\); (\d+)/\d+ chunks OK", out)
    return (int(m.group(1)) - int(m.group(2))) if m else -1


def n_chunks(out: str) -> int:
    m = re.search(r"in (\d+) chunk\(s\)", out)
    return int(m.group(1)) if m else -1


def score(truth: list[tuple[int, int]], cites: list[tuple[int, int]], slack: list[tuple[int, int]] | None = None):
    """truth: ranges that must be cited; slack: extra ranges a cite may overlap without counting as wrong."""
    ov = lambda a, b: a[0] <= b[1] and b[0] <= a[1]
    found = sum(1 for t in truth if any(ov(t, c) for c in cites))
    ok_ranges = truth + (slack or [])
    wrong = sum(1 for c in cites if not any(ov(c, t) for t in ok_ranges))
    return found, len(truth), wrong


def task_classes_raises():
    p = here / "corpus" / "pytest_fixtures.py"
    tree = ast.parse(p.read_text(encoding="utf-8"))
    classes = [(n.lineno, n.lineno) for n in tree.body if isinstance(n, ast.ClassDef)]
    raises = [(n.lineno, n.end_lineno) for n in ast.walk(tree) if isinstance(n, ast.Raise)]
    deco = [(min(d.lineno for d in n.decorator_list), n.lineno) for n in tree.body
            if isinstance(n, ast.ClassDef) and n.decorator_list]
    # pytest's fail() raises internally: citing it is reasonable, so neither required nor wrong.
    deco += [(n.lineno, n.end_lineno) for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "id", getattr(n.func, "attr", "")) == "fail"]
    instr = ("List every top-level class definition (the `class` line) and every line that raises an exception "
             "(every `raise` statement, including a bare `raise`). Nothing else.")
    out = mod.extract(str(p), instr)
    c = cited(out)
    fc, tc, _ = score(classes, c)
    fr, tr, wrong = score(raises + classes, c, deco)
    return out, {"found": f"classes {fc}/{tc}, raises {fr - fc}/{tr - tc}", "recall": (fr) / (tr), "wrong": wrong}


def task_classes_raises_shift():
    """Same as classes_raises, but starting at lines 301 and 701, so chunk boundaries fall elsewhere."""
    p = here / "corpus" / "pytest_fixtures.py"
    tree = ast.parse(p.read_text(encoding="utf-8"))
    instr = ("List every top-level class definition (the `class` line) and every line that raises an exception "
             "(every `raise` statement, including a bare `raise`). Nothing else.")
    outs, f_tot, t_tot, w_tot = [], 0, 0, 0
    for s in (301, 701):
        truth = [(n.lineno, n.lineno) for n in tree.body if isinstance(n, ast.ClassDef) and n.lineno >= s]
        truth += [(n.lineno, n.end_lineno) for n in ast.walk(tree) if isinstance(n, ast.Raise) and n.lineno >= s]
        slack = [(n.lineno, n.end_lineno) for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and getattr(n.func, "id", getattr(n.func, "attr", "")) == "fail"]
        slack += [(min(d.lineno for d in n.decorator_list), n.lineno) for n in tree.body
                  if isinstance(n, ast.ClassDef) and n.decorator_list]
        out = mod.extract(str(p), instr, start_line=s)
        f, t, w = score(truth, cited(out), slack)
        f_tot, t_tot, w_tot = f_tot + f, t_tot + t, w_tot + w
        outs.append(out)
    return "\n\n".join(outs), {"found": f"items {f_tot}/{t_tot}", "recall": f_tot / t_tot, "wrong": w_tot,
                               "failed": sum(max(0, failed_chunks(o)) for o in outs),
                               "chunks": sum(n_chunks(o) for o in outs)}


def task_defs():
    p = here / "corpus" / "pytest_python.py"
    tree = ast.parse(p.read_text(encoding="utf-8"))
    fns = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    truth = [(n.lineno, n.lineno) for n in fns]
    slack = [(min([d.lineno for d in n.decorator_list] + [n.lineno]), n.lineno) for n in fns]
    instr = "List every function and method definition: each `def` (or `async def`) line. Nothing else."
    out = mod.extract(str(p), instr)
    f, t, wrong = score(truth, cited(out), slack)
    return out, {"found": f"defs {f}/{t}", "recall": f / t, "wrong": wrong}


def task_log():
    p = here / "synthetic.log"
    truth_all = json.loads((here / "synthetic.log.truth.json").read_text())
    instr = ("Find every error, failure, crash, or serious problem (ERROR/FATAL/CRITICAL lines, stack traces, "
             "and failures described in INFO lines). Ignore routine slow-query WARN lines.")
    outs, f_tot, t_tot, w_tot, fail, ch = [], 0, 0, 0, 0, 0
    for s, e in [(7001, 9000), (14001, 16000)]:
        out = mod.extract(str(p), instr, start_line=s, end_line=e)
        truth = [(t["start"], t["end"]) for t in truth_all if s <= t["start"] <= e]
        f, t, w = score(truth, cited(out))
        f_tot, t_tot, w_tot = f_tot + f, t_tot + t, w_tot + w
        fail += max(0, failed_chunks(out)); ch += n_chunks(out)
        outs.append(out)
    return "\n\n".join(outs), {"found": f"incidents {f_tot}/{t_tot}", "recall": f_tot / t_tot, "wrong": w_tot,
                               "failed": fail, "chunks": ch}


TASKS = {"classes_raises": task_classes_raises, "classes_raises_shift": task_classes_raises_shift,
         "defs": task_defs, "log": task_log}

def main():
    argv = sys.argv[1:]
    tasks = list(TASKS)
    if "--tasks" in argv:
        i = argv.index("--tasks")
        tasks = argv[i + 1].split(",")
        argv = argv[:i] + argv[i + 2:]
    sizes = [int(a) for a in argv] or [4000, 6000, 8000, 10000, 12000, 16000, 20000, 24000]

    csv_path = here / "chunk_sweep.csv"
    outdir = here / "chunk_sweep_out"
    outdir.mkdir(exist_ok=True)
    new = not csv_path.exists()
    with csv_path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if new:
            w.writerow(["when", "chunk_tokens", "task", "found", "recall", "wrong", "chunks", "failed_chunks", "seconds"])
        for size in sizes:
            mod.CHUNK_TOKENS = size
            for name in tasks:
                t0 = time.time()
                out, r = TASKS[name]()
                dt = round(time.time() - t0)
                r.setdefault("failed", max(0, failed_chunks(out)))
                r.setdefault("chunks", n_chunks(out))
                (outdir / f"{name}-{size}.txt").write_text(out, encoding="utf-8")
                row = [time.strftime("%Y-%m-%dT%H:%M:%S"), size, name, r["found"], f"{r['recall']:.2f}", r["wrong"],
                       r["chunks"], r["failed"], dt]
                w.writerow(row); fh.flush()
                print(f"chunk {size:>6}  {name:<15} {r['found']:<28} wrong {r['wrong']:<3} "
                      f"chunks {r['chunks']:<3} failed {r['failed']}  {dt}s", flush=True)


if __name__ == "__main__":
    main()
