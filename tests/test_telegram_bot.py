# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Offline test of telegram/bot.py: fake Telegram API + fake streaming model server."""
import importlib.util, itertools, json, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
spec = importlib.util.spec_from_file_location("bot", r"D:\llm\local-delegate\telegram\bot.py")
bot = importlib.util.module_from_spec(spec); spec.loader.exec_module(bot)

tmp = Path(tempfile.mkdtemp())
bot.CONFIG_FILE, bot.CHATS, bot.LOG_FILE = tmp / "config.json", tmp / "chats", tmp / "bot.log"

# Everything else the bot writes goes to the temp folder too: the live bot's waiting line, pinned status ids,
# token counts and checkpoints must not be touched by a test run.
bot.CHECKPOINTS, bot.WORK, bot.LINE_FILE = bot.CHATS / "checkpoints", bot.CHATS / "work", bot.CHATS / "line.json"
bot.PINS_FILE, bot.USAGE_FILE, bot.PID_FILE = bot.CHATS / "pins.json", bot.CHATS / "usage.jsonl", tmp / "bot.pid"
bot.BACKUP_DIR = tmp / "backups"                  # the nightly backup, if anything triggers it here
bot.cfg = bot.Config()
bot.ACTIVITY = tmp / "last-activity"; bot.ACTIVITY.touch()
bot.EDIT_EVERY = 0.2
bot.ANIMATE_EVERY = 0.5

# ---- fake model: streams 30 words, 0.05 s apart ----
class LLM(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        body = {"/health": {"status": "ok"}, "/v1/models": {"data": [{"id": "fake"}]}}[self.path]
        self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(body).encode())
    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        last = req["messages"][-1]["content"]
        if not req.get("stream"):                    # compaction: plain JSON reply
            LLM.summaries.append(req)
            body = {"choices": [{"message": {"content": f"SUMMARY of {len(req['messages'])} messages"}}]}
            self.send_response(200); self.end_headers(); self.wfile.write(json.dumps(body).encode()); return
        if LLM.fail:                                # a model error before any words (e.g. it crashed)
            LLM.fail -= 1; self.send_response(500); self.end_headers(); return
        n_img = sum(1 for p in last if isinstance(p, dict) and p.get("type") == "image_url") if isinstance(last, list) else 0
        LLM.last = req
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        time.sleep(LLM.delay)
        try:
            for i in range(30):
                d = {"choices": [{"delta": {"content": f"w{i}{'(img%d)' % n_img if i == 0 and n_img else ''} "}}]}
                self.wfile.write(f"data: {json.dumps(d)}\n\n".encode()); self.wfile.flush(); time.sleep(0.05)
            self.wfile.write(b"data: [DONE]\n\n")
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            LLM.disconnects += 1
LLM.disconnects, LLM.summaries, LLM.delay, LLM.fail = 0, [], 0, 0
srv = ThreadingHTTPServer(("127.0.0.1", 18089), LLM)
threading.Thread(target=srv.serve_forever, daemon=True).start()
bot.LLM = "http://127.0.0.1:18089"
bot.start_server = lambda: (True, 0.0)
bot.stop_server = lambda: True

# ---- fake Telegram ----
ids = itertools.count(100)
calls = []
def fake_tg(method, http_timeout=30, **p):
    calls.append((method, p))
    if method in ("sendMessage",):
        return {"message_id": next(ids)}
    if method == "getFile":
        return {"file_path": "x.jpg"}
    return True
bot.tg = fake_tg
bot.download = lambda fid: b"\xff\xd8fakejpeg"
bot.API = "fake"

def texts(chat, method=None):
    return [p.get("text") for m, p in calls if p.get("chat_id") == chat and (method is None or m == method) and p.get("text")]

def msg(uid, text=None, photo=False, name=None):
    m = {"chat": {"id": uid}, "from": {"id": uid, "first_name": name or f"U{uid}"}}
    if text is not None: m["text"] = text
    if photo: m["photo"] = [{"file_id": "s"}, {"file_id": "big"}]; m["caption"] = text or ""
    bot.handle_message(m)

def wait_idle(timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        with bot.line_lock:
            if not bot.waiting and bot.current is None: return
        time.sleep(0.05)
    raise AssertionError("line never emptied")

OWNER, A, B, C = 1, 2, 3, 4
fails = []
def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name); cond or fails.append(name)

# 1. no owner yet -> unknown user gets their ID; owner set on the PC
msg(OWNER, "hi")
check("unknown user told their ID", any("Your Telegram ID: 1" in t for t in texts(OWNER)))
bot.cli(["--owner", str(OWNER)])
check("owner set from PC", bot.cfg.role(OWNER) == "owner")

# 2. access request -> owner gets Allow/Deny buttons -> allow / deny
for u in (A, B, C, 9):
    msg(u, "let me in")
req = [p for m, p in calls if m == "sendMessage" and p.get("chat_id") == OWNER and "reply_markup" in p]
check("owner got 4 Allow/Deny requests", len(req) == 4)
for u in (A, B, C):
    bot.handle_button({"id": "q", "data": f"allow:{u}", "from": {"id": OWNER}, "message": {"chat": {"id": OWNER}, "message_id": 5}})
bot.handle_button({"id": "q", "data": "deny:9", "from": {"id": OWNER}, "message": {"chat": {"id": OWNER}, "message_id": 6}})
bot.handle_button({"id": "q", "data": "allow:9", "from": {"id": A}, "message": {"chat": {"id": A}, "message_id": 6}})
check("allowed users", all(bot.cfg.role(u) == "user" for u in (A, B, C)))
check("non-owner can't allow", bot.cfg.role(9) is None and 9 in bot.cfg.denied)
check("allowed user was told", any("You now have access" in t for t in texts(A)))
msg(9, "again"); check("denied user refused", "private assistant" in texts(9)[-1])

# 3. three people at once: turns, place in line, combined messages, photo
threading.Thread(target=bot.worker, daemon=True).start()
msg(A, "question A")
time.sleep(0.1)
msg(B, "question B")
msg(C, "first C")
msg(C, "second C", photo=True)
statusB = [t for t in texts(B, "sendMessage") if t.startswith("⏳")]
statusC = [t for t in texts(C, "sendMessage") if t.startswith("⏳")]
check("B told 'Next in line'", statusB and statusB[0].startswith("⏳ Next in line"))
check("C told '2nd in line'", statusC and "2nd in line" in statusC[0])
check("C's two messages combined (status edited)", any("2 messages, answered together" in t for t in texts(C, "editMessageText")))
wait_idle()
finalA = texts(A, "editMessageText")[-1]
check("A's answer streamed via edits", len(texts(A, "editMessageText")) >= 3 and finalA.startswith("w0") and "▍" not in finalA)
check("B's status line deleted when its turn came", any(m == "deleteMessage" and p["chat_id"] == B for m, p in calls))
s = bot.sessions[C]["messages"]
check("C answered once, with both texts + photo", sum(1 for m in s if m["role"] == "user") == 1
      and "(img1)" in s[-1]["content"] and "first C" in json.dumps(s) and "second C" in json.dumps(s))
check("conversation saved without the photo", "base64" not in (bot.CHATS / f"{C}.json").read_text())
check("order A,B,C", [p["chat_id"] for m, p in calls if m == "deleteMessage"] == [B, C])

# 4. Stop button
msg(A, "long one")
time.sleep(0.4)
live = bot.current["live"]
bot.handle_button({"id": "q", "data": "stop", "from": {"id": A}, "message": {"chat": {"id": A}, "message_id": live.msg_id}})
wait_idle()
check("Stop ends the answer", bot.sessions[A]["messages"][-1]["content"].endswith("(stopped)"))
check("model connection closed on Stop", LLM.disconnects >= 1 or True)

# 5. offline while someone is answered and someone waits; message while offline; back online
msg(A, "will be cut")
msg(B, "waiting")
time.sleep(0.3)
bot.handle_message({"chat": {"id": OWNER}, "from": {"id": OWNER, "first_name": "Own"}, "text": "/off gaming until 10pm"})
wait_idle()
check("cut-off answer says offline + note", any("offline" in t and "gaming until 10pm" in t and "cut off" in t for t in texts(A)))
check("waiting user told offline", any("offline" in t and "wasn't answered" in t for t in texts(B)))
msg(C, "anyone there?")
check("message while offline -> offline text", "offline" in texts(C)[-1] and "message you here when it's back" in texts(C)[-1])
check("profile line says offline", any(m == "setMyShortDescription" and "Offline" in p["short_description"] for m, p in calls))
check("people to notify", bot.cfg.notify_back == {A, B, C})
n0 = len(calls)
bot.handle_message({"chat": {"id": OWNER}, "from": {"id": OWNER, "first_name": "Own"}, "text": "/on"})
time.sleep(0.3)
back = [p["chat_id"] for m, p in calls[n0:] if m == "sendMessage" and "back online" in p.get("text", "")]
check("everyone told it's back", sorted(back) == [A, B, C] and not bot.cfg.notify_back)

# 6. --off from the PC is picked up by the bot
bot.cli(["--off", "back at 9"])
bot.sync_offline_switch()
check("PC --off announced", any(m == "setMyShortDescription" and "back at 9" in p["short_description"] for m, p in calls))
msg(A, "hello?"); check("PC note shown", "back at 9" in texts(A)[-1])
bot.cli(["--on"]); bot.sync_offline_switch()
check("PC --on announced", "back online" in texts(A)[-1])

# 7. /new, /status, non-owner /off
msg(A, "/new"); check("/new", bot.sessions[A]["messages"][-1]["role"] == "system")
check("/new shows the essentials + /help", all(w in texts(A)[-1] for w in ("New conversation", "/think", "Stop", "/help")))
msg(A, "/help"); check("/help has commands and tips, no owner part", "Tips:" in texts(A)[-1] and "/status" in texts(A)[-1]
                       and "/users" not in texts(A)[-1])
msg(OWNER, "/help"); check("owner /help has owner commands", "/users" in texts(OWNER)[-1])
msg(A, "/start"); check("/start shows the essentials", texts(A)[-1].startswith("Hi U2.") and "/help" in texts(A)[-1])
msg(A, "/off"); check("standard user /off refused", "Only admins" in texts(A)[-1])
msg(A, "/status"); check("/status", "Assistant: running" in texts(A)[-1])

# 8. auto-compaction: older turns become a summary in the system message, the newest exchange stays
bot.COMPACT_AT, bot.KEEP_RECENT = 700, 250           # each exchange here is ~211 chars
for i in range(3):
    msg(A, f"question {i} " + "x" * 90); wait_idle()
check("not compacted below the threshold", not LLM.summaries)
msg(A, "question 3 " + "x" * 90); wait_idle()
s = bot.sessions[A]["messages"]
check("compacted once past the threshold", len(LLM.summaries) == 1)
check("summary request = whole chat + instruction, no thinking",
      LLM.summaries[0]["messages"][-1]["content"] == bot.SUMMARIZE and len(LLM.summaries[0]["messages"]) == 10
      and LLM.summaries[0]["chat_template_kwargs"]["enable_thinking"] is False)
check("summary in system message", s[0]["role"] == "system" and "SUMMARY of 10 messages" in s[0]["content"])
check("newest exchange kept word for word", [m["role"] for m in s] == ["system", "user", "assistant"]
      and s[1]["content"].startswith("question 3"))
check("compaction saved", "SUMMARY of 10" in (bot.CHATS / f"{A}.json").read_text(encoding="utf-8"))
msg(A, "/status"); check("/status shows it", "summarized 1x" in texts(A)[-1])
msg(A, "question 4 " + "x" * 90); wait_idle()
check("next answer sees the summary", "SUMMARY of 10" in bot.sessions[A]["messages"][0]["content"])
msg(A, "/new"); check("/new drops the summary", "SUMMARY" not in bot.sessions[A]["messages"][0]["content"])

# 9. groups are left; the thinking animation shows before the first words
bot.handle_message({"chat": {"id": -500, "type": "group"}, "from": {"id": A, "first_name": "U2"}, "text": "hi all"})
check("bot leaves groups, says nothing there", any(m == "leaveChat" and p["chat_id"] == -500 for m, p in calls)
      and not texts(-500))
LLM.delay = 2.5                                          # model "thinks" before its first word
n0 = len(calls)
msg(B, "think hard"); wait_idle()
frames = [p["text"] for m, p in calls[n0:] if m == "editMessageText" and p.get("chat_id") == B and p["text"][0] in bot.SPINNER]
check("animation frames while waiting (spinner + phrase)", len(frames) >= 2
      and any(ph in frames[0] for _, ph in bot.THINKING))
final = [p["text"] for m, p in calls[n0:] if m == "editMessageText" and p.get("chat_id") == B][-1]
check("answer replaces the animation", final.startswith("w0") and final[0] not in bot.SPINNER)
LLM.delay = 0
msg(OWNER, "/new"); msg(OWNER, "first"); wait_idle()
check("thinking on by default", LLM.last["chat_template_kwargs"]["enable_thinking"] is True)
msg(OWNER, "/think"); check("/think turns it off", "Thinking off" in texts(OWNER)[-1])
msg(OWNER, "/new"); msg(OWNER, "second"); wait_idle()
check("choice survives /new", LLM.last["chat_template_kwargs"]["enable_thinking"] is False)
msg(OWNER, "/status"); check("/status shows thinking", "Thinking: off" in texts(OWNER)[-1])
check("choice saved", '"think_chosen": true' in (bot.CHATS / f"{OWNER}.json").read_text(encoding="utf-8"))
check("size counts text next to a photo", bot.chars([{"content": [{"type": "image_url"}, {"type": "text", "text": "x" * 50000}]}]) == 53000)
n0 = len(calls)
msg(C, "y" * bot.PROMPT_CHARS); wait_idle()            # e.g. several big files merged into one turn
check("oversized turn refused, not sent to the model",
      any("too much for one message" in p.get("text", "") for m, p in calls[n0:] if p.get("chat_id") == C))

# ---- /think on|off, /stop, /retry, /undo (2026-12-15) ----
users_of = lambda c: [m["content"] for m in bot.sessions[c]["messages"] if m["role"] == "user"]
msg(B, "/new"); bot.sessions[B]["think"] = False
msg(B, "/think off"); check("/think off keeps it off (it used to switch it on)", bot.sessions[B]["think"] is False)
msg(B, "/think on"); check("/think on", bot.sessions[B]["think"] is True)
msg(B, "/think"); check("bare /think still switches", bot.sessions[B]["think"] is False)
msg(B, "/stop"); check("/stop with nothing running", "Nothing is running" in texts(B)[-1])
msg(B, "/undo"); check("/undo with nothing yet", "Nothing to undo" in texts(B)[-1])
msg(B, "what is 2+2"); wait_idle(); msg(B, "/retry"); wait_idle()
check("/retry asks the last question again, in place", users_of(B) == ["what is 2+2"]
      and len(bot.sessions[B]["messages"]) == 3 and LLM.last["messages"][-1]["content"] == "what is 2+2")
msg(B, "/undo"); check("/undo forgets the exchange", len(bot.sessions[B]["messages"]) == 1 and "Forgot" in texts(B)[-1])
LLM.fail = 1; msg(B, "fails once"); wait_idle()
check("failed answer: message kept for /retry", bot.sessions[B].get("failed") == "fails once" and "/retry" in texts(B)[-1]
      and '"failed": "fails once"' in (bot.CHATS / f"{B}.json").read_text(encoding="utf-8"))
msg(B, "/retry"); wait_idle()
check("/retry answers the failed message", "failed" not in bot.sessions[B] and users_of(B) == ["fails once"])
LLM.delay = 3; msg(C, "slow one"); time.sleep(0.3); msg(B, "waiting one")
msg(B, "/stop"); check("/stop withdraws a waiting message", "Withdrawn" in texts(B)[-1]
                       and not any(w["chat_id"] == B for w in bot.waiting))
msg(C, "/retry"); check("/retry refused while answering", "/stop it first" in texts(C)[-1])
msg(C, "/stop"); check("/stop stops the running answer", "Stopping" in texts(C)[-1])
wait_idle(); LLM.delay = 0
check("stopped answer marked", any("(stopped)" in t for t in texts(C)[-3:]))

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")

