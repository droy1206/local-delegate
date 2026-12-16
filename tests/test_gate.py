# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp>=2.3,<3", "httpx>=0.27"]
# ///
"""Claude Code's local-llm calls take turns with Telegram users through the bot's gate.

Real bot.py and real local_llm_mcp.py, fake Telegram, fake model. No GPU, no network.
Run: uv run --quiet --script tests\\test_gate.py
"""
import importlib.util, itertools, json, sys, tempfile, threading, time, urllib.error, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent.parent
tmp = Path(tempfile.mkdtemp())


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


bot = load("bot", HERE / "telegram" / "bot.py")
mcp = load("local_llm_mcp", HERE / "local_llm_mcp.py")
bot.CONFIG_FILE, bot.CHATS, bot.LOG_FILE = tmp / "config.json", tmp / "chats", tmp / "bot.log"

# Everything else the bot writes goes to the temp folder too: the live bot's waiting line, pinned status ids,
# token counts and checkpoints must not be touched by a test run.
bot.CHECKPOINTS, bot.WORK, bot.LINE_FILE = bot.CHATS / "checkpoints", bot.CHATS / "work", bot.CHATS / "line.json"
bot.PINS_FILE, bot.USAGE_FILE, bot.PID_FILE = bot.CHATS / "pins.json", bot.CHATS / "usage.jsonl", tmp / "bot.pid"
bot.BACKUP_DIR = tmp / "backups"                  # the nightly backup, if anything triggers it here
bot.ACTIVITY = tmp / "last-activity"; bot.ACTIVITY.touch()
bot.cfg = bot.Config()
bot.EDIT_EVERY, bot.ANIMATE_EVERY, bot.GATE_PORT = 0.2, 0.5, 18090
bot.start_server = lambda: (True, 0.0)
bot.stop_server = lambda: True
mcp.LOG_FILE, mcp.ACTIVITY_FILE = tmp / "calls.jsonl", tmp / "last-activity"
mcp.LLM_URL, mcp.GATE_URL, mcp.AUTOSTART = "http://127.0.0.1:18091", "http://127.0.0.1:18090", False

order = []                                       # what the model was asked, in order


class LLM(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"status": "ok"}')

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        last = req["messages"][-1]["content"]
        order.append(last if isinstance(last, str) else "photo")
        if not req.get("stream"):
            time.sleep(1.0)
            body = json.dumps({"choices": [{"message": {"content": "API ANSWER"}, "finish_reason": "stop"}],
                               "usage": {"prompt_tokens": 5, "completion_tokens": 2}}).encode()
            self.send_response(200); self.end_headers(); self.wfile.write(body); return
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        try:
            for i in range(20):
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': f'w{i} '}}]})}\n\n".encode())
                self.wfile.flush(); time.sleep(0.05)
            self.wfile.write(b"data: [DONE]\n\n")
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass                                 # /off cut the answer off


threading.Thread(target=ThreadingHTTPServer(("127.0.0.1", 18091), LLM).serve_forever, daemon=True).start()
bot.LLM = "http://127.0.0.1:18091"

ids, calls = itertools.count(100), []


def fake_tg(method, http_timeout=30, **p):
    calls.append((method, p))
    return {"message_id": next(ids)} if method == "sendMessage" else True


bot.tg, bot.API = fake_tg, "fake"
for target in (bot.worker, bot.serve_gate):
    threading.Thread(target=target, daemon=True).start()
OWNER, A, B = 1, 2, 3
bot.cli(["--owner", str(OWNER)]); bot.cli(["--allow", str(A)]); bot.cli(["--allow", str(B)])


def msg(uid, text):
    bot.handle_message({"chat": {"id": uid, "type": "private"}, "from": {"id": uid, "first_name": f"U{uid}"}, "text": text})


def wait_idle(timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        with bot.line_lock:
            if not bot.waiting and bot.current is None:
                return
        time.sleep(0.05)
    raise AssertionError("line never emptied")


fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name); cond or fails.append(name)


for _ in range(50):                              # gate listening?
    if mcp._gate() is not None:
        break
    time.sleep(0.1)
check("MCP sees the bot's gate", mcp._gate() == {"paused": False, "note": "", "busy": 0})

# A is being answered; Claude Code asks; then B asks. Claude must wait for A, and B for Claude.
msg(A, "from A"); time.sleep(0.2)
res = {}
th = threading.Thread(target=lambda: res.update(r=mcp.generate("from Claude")))
th.start(); time.sleep(0.3)
msg(B, "from B")
th.join(30); wait_idle()
check("one at a time, in arrival order: A, Claude, B", order == ["from A", "from Claude", "from B"])
check("Claude got the model's answer", "API ANSWER" in res.get("r", ""))
check("Claude's result says it took turns", "Shared with Telegram users" in res.get("r", ""))
check("B's wait estimate counted Claude's turn",
      any(m == "sendMessage" and p.get("chat_id") == B and "2nd in line" in p.get("text", "") for m, p in calls))
check("logged as an api turn", '"Claude Code"' in bot.LOG_FILE.read_text(encoding="utf-8"))

# Owner /off: Claude is told to do the work itself, and nothing reaches the model.
n = len(order)
bot.cli(["--off", "gaming"])
try:
    mcp.generate("while off"); err = ""
except Exception as e:                           # noqa: BLE001
    err = str(e)
check("/off: MCP refuses with the owner's note", "switched the local model off" in err and "gaming" in err
      and "don't start the server" in err)
check("/off: model not asked", len(order) == n)
req = urllib.request.Request("http://127.0.0.1:18090/v1/chat/completions", data=b'{"messages": []}',
                             headers={"Content-Type": "application/json"})
try:
    urllib.request.urlopen(req, timeout=5); status = 200
except urllib.error.HTTPError as e:
    status = e.code
check("/off: gate answers 503", status == 503)
bot.cli(["--on"])

# A request waiting in line when /off happens is released with the reason, not left hanging.
msg(A, "long one"); time.sleep(0.2)
res2 = {}


def queued():
    try:
        res2["r"] = mcp.generate("queued")
    except Exception as e:                       # noqa: BLE001
        res2["err"] = str(e)


th = threading.Thread(target=queued); th.start(); time.sleep(0.3)
bot.cli(["--off"]); bot.sync_offline_switch()
th.join(15)
check("queued Claude request released on /off", "switched the local model off" in res2.get("err", ""))
bot.cli(["--on"]); bot.sync_offline_switch(); wait_idle()

# Streaming goes through too (ai, qcode): passed on line by line, as a turn of its own.
req = urllib.request.Request("http://127.0.0.1:18090/v1/chat/completions",
                             data=json.dumps({"messages": [{"role": "user", "content": "streamed"}], "stream": True}).encode(),
                             headers={"Content-Type": "application/json", "X-Client": "ai (terminal)"})
with urllib.request.urlopen(req, timeout=30) as r:
    status, ctype, text = r.status, r.headers.get("Content-Type", ""), r.read().decode()
check("streaming passed through (200, event stream, every chunk, [DONE])",
      status == 200 and "event-stream" in ctype and "w19 " in text and text.rstrip().endswith("data: [DONE]"))
check("the streamed request was a turn of its own", order[-1] == "streamed")

# Without the bot, MCP goes straight to the model.
mcp.GATE_URL = "http://127.0.0.1:18099"
n = len(order)
r = mcp.generate("direct")
check("no bot: straight to the model", order[n:] == ["direct"] and "Shared" not in r)

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
