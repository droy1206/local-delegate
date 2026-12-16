# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Terminal coding agent evaluation: Qwen Code (headless) against the local server, scored by hidden tests.

Usage (server up with the model to test; ~/.qwen/settings.json has a provider entry with this id):
  python tests/usecases/agent_eval.py --tag qwen4-q4kxl --model qwen4-35b-a3b [--tasks a,b] [--minutes 20]
Rows are appended to tests/usecases/results.csv (task "agent:<name>"); transcripts go to out/<tag>/agent_<name>.json.

Each task is a tiny project written to a fresh temp git repo. The agent gets one prompt, runs with
--approval-mode yolo inside that folder only, and the hidden check runs afterwards. Visible tests (if any)
are part of the project; hidden checks are never shown to the agent.
"""
import argparse
import csv
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACTIVITY = Path(r"D:\llm\logs\last-activity")
PY = sys.executable

TASKS = {}

# ---------------------------------------------------------------- A: implement a function from its spec
TASKS["feature_py"] = {
    "files": {
        "budget/__init__.py": "",
        "budget/categorize.py": '''"""Assign a spending category to a bank transaction."""


def categorize(description: str, amount_cents: int, rules: list[tuple[str, str]]) -> str:
    """Return the category for one transaction.

    rules is an ordered list of (keyword, category). The FIRST rule whose keyword appears in the
    description wins. Matching ignores case and treats any run of whitespace as a single space
    (in both the keyword and the description). Rules with an empty or blank keyword are ignored.
    If no rule matches: "Income" when amount_cents > 0, otherwise "Uncategorized".
    """
    raise NotImplementedError
''',
        "tests/__init__.py": "",
        "tests/test_categorize.py": '''import unittest
from budget.categorize import categorize


class T(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(categorize("METRO #123 MONTREAL", -4599, [("metro", "Groceries")]), "Groceries")

    def test_no_match(self):
        self.assertEqual(categorize("ATM", -2000, [("metro", "Groceries")]), "Uncategorized")


if __name__ == "__main__":
    unittest.main()
''',
    },
    "prompt": "Implement categorize() in budget/categorize.py exactly as its docstring says. Add a few more unit "
              "tests for the edge cases in the docstring to tests/test_categorize.py, and run the tests with "
              "`python -m unittest -v` until they all pass.",
    "check": f'''import sys; sys.path.insert(0, ".")
from budget.categorize import categorize as c
R = [("", "Blank"), ("hydro  quebec", "Utilities"), ("metro", "Groceries"), ("METRO PLUS", "Never")]
assert c("Hydro   QUEBEC bill", -100, R) == "Utilities"
assert c("metro plus 22", -100, R) == "Groceries"
assert c("Payroll EV", 425000, R) == "Income"
assert c("Payroll EV", 0, R) == "Uncategorized"
assert c("x", -1, [("   ", "Blank")]) == "Uncategorized"
assert c("A\\tMETRO\\nB", -5, R) == "Groceries"
''',
}

# ---------------------------------------------------------------- B: find and fix two bugs
TASKS["bugfix_py"] = {
    "files": {
        "payroll/__init__.py": "",
        "payroll/schedule.py": '''"""Semi-monthly pay dates: the 15th and the last day of each month, moved back to the
previous Friday when they fall on a weekend."""
from datetime import date, timedelta


def _adjust(d: date) -> date:
    if d.weekday() == 5:  # Saturday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday
        return d + timedelta(days=1)
    return d


def semi_monthly_dates(year: int, month: int) -> list[date]:
    mid = date(year, month, 15)
    last = date(year, month + 1, 1) - timedelta(days=1)
    return [_adjust(mid), _adjust(last)]
''',
        "tests/__init__.py": "",
        "tests/test_schedule.py": '''import unittest
from datetime import date
from payroll.schedule import semi_monthly_dates


class T(unittest.TestCase):
    def test_february_weekend(self):
        self.assertEqual(semi_monthly_dates(2026, 2), [date(2026, 2, 13), date(2026, 2, 27)])

    def test_december(self):
        self.assertEqual(semi_monthly_dates(2026, 12), [date(2026, 12, 15), date(2026, 12, 31)])


if __name__ == "__main__":
    unittest.main()
''',
    },
    "prompt": "The tests in tests/test_schedule.py fail. Find and fix the bug(s) in payroll/schedule.py. Do not change "
              "the tests. Run `python -m unittest -v` to confirm everything passes.",
    "check": '''import sys; sys.path.insert(0, ".")
from datetime import date as D
from payroll.schedule import semi_monthly_dates as s
assert s(2026, 2) == [D(2026, 2, 13), D(2026, 2, 27)]
assert s(2026, 12) == [D(2026, 12, 15), D(2026, 12, 31)]
assert s(2026, 3) == [D(2026, 3, 13), D(2026, 3, 31)]
assert s(2026, 5) == [D(2026, 5, 15), D(2026, 5, 29)]
assert s(2024, 2) == [D(2024, 2, 15), D(2024, 2, 29)]
import pathlib; t = pathlib.Path("tests/test_schedule.py").read_text()
assert "date(2026, 12, 31)" in t and "date(2026, 2, 13)" in t, "visible tests were changed"
''',
}

# ---------------------------------------------------------------- C: add a feature to a Node CLI
TASKS["feature_node"] = {
    "files": {
        "todo.mjs": '''#!/usr/bin/env node
// Minimal todo list kept in a JSON file (TODO_FILE, default todos.json).
import { readFileSync, writeFileSync, existsSync } from 'node:fs';

const FILE = process.env.TODO_FILE ?? 'todos.json';
const load = () => (existsSync(FILE) ? JSON.parse(readFileSync(FILE, 'utf8')) : []);
const save = (todos) => writeFileSync(FILE, JSON.stringify(todos, null, 2));

const [cmd, ...rest] = process.argv.slice(2);
const todos = load();
if (cmd === 'add') {
  const id = todos.length ? Math.max(...todos.map((t) => t.id)) + 1 : 1;
  todos.push({ id, text: rest.join(' '), done: false });
  save(todos);
  console.log(`added ${id}`);
} else if (cmd === 'list') {
  for (const t of todos) console.log(`${t.id} [${t.done ? 'x' : ' '}] ${t.text}`);
} else {
  console.error('usage: todo.mjs add <text> | list');
  process.exit(1);
}
''',
        "README.md": "# todo\n\n```\nnode todo.mjs add <text>\nnode todo.mjs list\n```\n",
        "package.json": '{ "name": "todo", "type": "module", "private": true, "scripts": { "test": "node --test" } }\n',
    },
    "prompt": "Extend todo.mjs: (1) a `done <id>` command that marks that todo done and prints `done <id>`; for an "
              "unknown id it prints `no todo <id>` to stderr and exits with code 2; (2) a `--pending` option for "
              "`list` (`node todo.mjs list --pending`) that shows only todos that are not done. Update the usage "
              "line and README.md. Add tests in test/todo.test.mjs using node:test that run the CLI with a temporary "
              "TODO_FILE, and run them with `node --test`.",
    "check_cmd": ["node", "--test", "{hidden}"],
    "hidden_name": "hidden.test.mjs",
    "check": r'''import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { mkdtempSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
const FILE = join(mkdtempSync(join(tmpdir(), 'todo-')), 't.json');
const run = (...a) => spawnSync('node', ['todo.mjs', ...a], { env: { ...process.env, TODO_FILE: FILE }, encoding: 'utf8' });
test('done and pending', () => {
  run('add', 'buy', 'milk'); run('add', 'call', 'bank'); run('add', 'pay', 'rent');
  const d = run('done', '2');
  assert.equal(d.status, 0); assert.match(d.stdout, /done 2/);
  const p = run('list', '--pending').stdout;
  assert.match(p, /buy milk/); assert.match(p, /pay rent/); assert.doesNotMatch(p, /call bank/);
  assert.match(run('list').stdout, /2 \[x\] call bank/);
  const u = run('done', '99');
  assert.equal(u.status, 2); assert.match(u.stderr, /no todo 99/);
});
''',
}

# ---------------------------------------------------------------- D: multi-file rename + types
TASKS["refactor_py"] = {
    "files": {
        "shop/__init__.py": "",
        "shop/pricing.py": '''def calc_total(items, tax_rate):
    """Total in cents of (name, unit_cents, qty) items, tax added and rounded half up to the cent."""
    sub = sum(unit * qty for _, unit, qty in items)
    return (sub * round(tax_rate * 10000) + 5000) // 10000 + sub if tax_rate else sub
''',
        "shop/cart.py": '''from shop.pricing import calc_total


class Cart:
    def __init__(self, tax_rate=0.0):
        self.items, self.tax_rate = [], tax_rate

    def add(self, name, unit_cents, qty=1):
        self.items.append((name, unit_cents, qty))

    def total(self):
        return calc_total(self.items, self.tax_rate)
''',
        "shop/invoice.py": '''from shop import pricing


def invoice_lines(items, tax_rate):
    lines = [f"{n} x{q} {u * q / 100:.2f}" for n, u, q in items]
    lines.append(f"TOTAL {pricing.calc_total(items, tax_rate) / 100:.2f}")
    return lines
''',
        "shop/cli.py": '''import sys
from shop.pricing import calc_total as total_of

if __name__ == "__main__":
    items = [(a, int(b), int(c)) for a, b, c in (x.split(":") for x in sys.argv[1:])]
    print(total_of(items, 0.14975))
''',
        "tests/__init__.py": "",
        "tests/test_shop.py": '''import unittest
from shop.pricing import calc_total
from shop.cart import Cart
from shop.invoice import invoice_lines


class T(unittest.TestCase):
    def test_total(self):
        self.assertEqual(calc_total([("a", 1000, 2)], 0.14975), 2300)

    def test_cart(self):
        c = Cart(0.05); c.add("b", 999, 3)
        self.assertEqual(c.total(), 3147)

    def test_invoice(self):
        self.assertEqual(invoice_lines([("a", 250, 2)], 0)[-1], "TOTAL 5.00")


if __name__ == "__main__":
    unittest.main()
''',
    },
    "prompt": "Rename the function calc_total to compute_total everywhere in this project: its definition, every "
              "import and call site (including aliased and module-qualified uses) and the tests. Also add type "
              "hints to it: items: list[tuple[str, int, int]], tax_rate: float, return int. Do not change its "
              "behaviour. Run `python -m unittest -v` to confirm the tests pass.",
    "check": '''import sys, pathlib, typing; sys.path.insert(0, ".")
src = "".join(p.read_text() for p in pathlib.Path(".").rglob("*.py"))
assert "calc_total" not in src, "old name still present"
from shop.pricing import compute_total as f
h = typing.get_type_hints(f)
assert h.get("return") is int and h.get("tax_rate") is float, h
assert f([("a", 1000, 2)], 0.14975) == 2300 and f([("b", 999, 3)], 0.05) == 3147 and f([], 0.1) == 0
from shop.cart import Cart; c = Cart(0.05); c.add("b", 999, 3); assert c.total() == 3147
from shop.invoice import invoice_lines; assert invoice_lines([("a", 250, 2)], 0)[-1] == "TOTAL 5.00"
import subprocess; r = subprocess.run([sys.executable, "-m", "shop.cli", "a:1000:2"], capture_output=True, text=True)
assert r.stdout.strip() == "2300", r.stdout + r.stderr
''',
}


def setup_repo(task: dict) -> Path:
    d = Path(tempfile.mkdtemp(prefix="agent-"))
    for rel, text in task["files"].items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8", newline="\n")
    for cmd in (["git", "init", "-q"], ["git", "add", "-A"],
                ["git", "-c", "user.name=eval", "-c", "user.email=eval@localhost", "commit", "-qm", "start"]):
        subprocess.run(cmd, cwd=d, check=True, capture_output=True)
    return d


def hidden_check(task: dict, d: Path) -> tuple[bool, str]:
    hd = Path(tempfile.mkdtemp(prefix="hidden-"))
    name = task.get("hidden_name", "hidden_check.py")
    hp = hd / name
    if name.endswith(".mjs"):        # node test must sit next to todo.mjs for relative spawn; copy in, then remove
        hp = d / name
    hp.write_text(task["check"], encoding="utf-8")
    cmd = [c.replace("{hidden}", str(hp)) for c in task.get("check_cmd", [PY, "{hidden}"])]
    try:
        p = subprocess.run(cmd, cwd=d, capture_output=True, text=True, timeout=120)
        msg = (p.stdout + p.stderr).strip().splitlines()
        return p.returncode == 0, (msg[-1] if msg else "")[:200]
    except subprocess.TimeoutExpired:
        return False, "hidden check timed out"
    finally:
        if hp.parent == d:
            hp.unlink(missing_ok=True)


def heartbeat_while(proc: subprocess.Popen):
    while proc.poll() is None:
        try:
            ACTIVITY.touch()
        except OSError:
            pass
        time.sleep(30)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", required=True)
    ap.add_argument("--model", required=True, help="Qwen Code provider model id")
    ap.add_argument("--tasks", default=",".join(TASKS))
    ap.add_argument("--minutes", type=int, default=20)
    a = ap.parse_args()
    out = HERE / "out" / a.tag
    out.mkdir(parents=True, exist_ok=True)
    qwen = shutil.which("qwen") or shutil.which("qwen.cmd")
    csv_path = HERE / "results.csv"
    with csv_path.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        for name in a.tasks.split(","):
            task = TASKS[name]
            d = setup_repo(task)
            t0 = time.time()
            proc = subprocess.Popen([qwen, task["prompt"], "--approval-mode", "yolo", "-o", "json", "-m", a.model,
                                     "--max-wall-time", f"{a.minutes}m", "--chat-recording", "false"],
                                    cwd=d, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                                    text=True, encoding="utf-8", errors="replace",
                                    env={**os.environ, "QWEN_USAGE_STATISTICS_ENABLED": "false",
                                         "QWEN_TELEMETRY_ENABLED": "false"})
            import threading
            threading.Thread(target=heartbeat_while, args=(proc,), daemon=True).start()
            stdout, stderr = proc.communicate()
            dt = round(time.time() - t0)
            ok, why = hidden_check(task, d)
            stats = ""
            try:
                events = json.loads(stdout)
                res = next((e for e in reversed(events if isinstance(events, list) else [events])
                            if isinstance(e, dict) and e.get("type") == "result"), {})
                u = res.get("usage", {})
                stats = (f"turns {res.get('num_turns')}, in {u.get('input_tokens')}, out {u.get('output_tokens')}"
                         + (f", {res.get('subtype')}" if res.get("subtype") not in (None, "success") else ""))
            except (json.JSONDecodeError, StopIteration, AttributeError):
                stats = "no json result: " + (stderr.strip().splitlines() or ["?"])[-1][:150]
            (out / f"agent_{name}.json").write_text(stdout + "\n\n--- stderr ---\n" + stderr, encoding="utf-8")
            diff = subprocess.run(["git", "diff", "--stat"], cwd=d, capture_output=True, text=True).stdout.strip()
            (out / f"agent_{name}.diff.txt").write_text(
                subprocess.run(["git", "diff"], cwd=d, capture_output=True, text=True).stdout, encoding="utf-8")
            w.writerow([time.strftime("%Y-%m-%dT%H:%M:%S"), a.tag, a.model, "", f"agent:{name}",
                        "PASS" if ok else "FAIL", 1.0 if ok else 0.0, "" if ok else why, dt,
                        f"exit {proc.returncode}; {stats}; {diff.splitlines()[-1] if diff else 'no changes'}"])
            fh.flush()
            print(f"agent:{name:<14} {'PASS' if ok else 'FAIL':<5} {dt:>5}s  exit {proc.returncode}  {stats}  "
                  f"{'' if ok else why}", flush=True)
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    main()
