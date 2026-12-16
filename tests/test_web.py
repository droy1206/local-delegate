# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Web, browser and PC tools of the Telegram bot, by role. Fake Telegram and fake model; real Chrome (headless)
for the browser part, real PowerShell for one harmless command. No internet needed.
Run: uv run --quiet --no-project --with playwright python -I tests\\test_web.py
"""
import importlib.util, itertools, json, sys, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
HERE = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("bot", HERE / "telegram" / "bot.py")
bot = importlib.util.module_from_spec(spec); spec.loader.exec_module(bot)
web, toolbox, browser_mod = bot.web, bot.toolbox, bot.browser_mod
tmp = Path(tempfile.mkdtemp())
bot.CONFIG_FILE, bot.CHATS, bot.LOG_FILE = tmp / "config.json", tmp / "chats", tmp / "bot.log"

# Everything else the bot writes goes to the temp folder too: the live bot's waiting line, pinned status ids,
# token counts and checkpoints must not be touched by a test run.
bot.CHECKPOINTS, bot.WORK, bot.LINE_FILE = bot.CHATS / "checkpoints", bot.CHATS / "work", bot.CHATS / "line.json"
bot.PINS_FILE, bot.USAGE_FILE, bot.PID_FILE = bot.CHATS / "pins.json", bot.CHATS / "usage.jsonl", tmp / "bot.pid"
bot.BACKUP_DIR = tmp / "backups"                  # the nightly backup, if anything triggers it here
bot.ACTIVITY = tmp / "last-activity"; bot.ACTIVITY.touch()
bot.cfg = bot.Config()
bot.EDIT_EVERY, bot.ANIMATE_EVERY = 0.2, 0.3
bot.start_server = lambda: (True, 0.0)
bot.stop_server = lambda: True
bot.compact = lambda turn, s: None

fails = []


def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name); cond or fails.append(name)


# ---------- 1. addresses ----------
for host in ("localhost", "127.0.0.1", "10.1.2.3", "192.168.1.1", "172.16.0.5", "169.254.169.254", "::1",
             "::ffff:127.0.0.1", "0.0.0.0", "fd00::1"):
    try:
        web.resolve(host, 80, allow_private=False); ok = False
    except web.Blocked:
        ok = True
    check(f"blocked: {host}", ok)
check("public address allowed", web.resolve("1.1.1.1", 443, allow_private=False) == ["1.1.1.1"])
check("private allowed when asked (admins)", web.resolve("127.0.0.1", 80, allow_private=True) == ["127.0.0.1"])
try:
    web.fetch("file:///C:/Windows/win.ini"); ok = False
except web.Blocked:
    ok = True
check("only http/https", ok)


# ---------- 2. pages: a "public" server (127.0.0.1) and a "private" one (127.0.0.2) ----------
class Site(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        if self.path == "/to-private":
            self.send_response(302); self.send_header("Location", f"http://127.0.0.2:{PRIV}/secret"); self.end_headers()
            return
        pages = {
            "/page": "<html><head><title>Test page</title><script>var x=1</script></head><body><nav>menu</nav>"
                     "<h1>Hello</h1><p>Visible text.</p><a href='/next'>Next page</a>"
                     "<form action='/found'><input name='q' placeholder='Search here'></form></body></html>",
            "/next": "<html><head><title>Second</title></head><body><p>You followed the link.</p></body></html>",
            "/secret": "<html><body>router admin</body></html>",
        }
        body = pages.get(self.path.split("?")[0], "")
        if self.path.startswith("/found"):
            body = f"<html><head><title>Found</title></head><body>Results for {self.path.split('=')[-1]}</body></html>"
        self.send_response(200 if body else 404); self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers(); self.wfile.write(body.encode())


pub = ThreadingHTTPServer(("127.0.0.1", 0), Site); PUB = pub.server_address[1]
priv = ThreadingHTTPServer(("127.0.0.2", 0), Site); PRIV = priv.server_address[1]
for s in (pub, priv):
    threading.Thread(target=s.serve_forever, daemon=True).start()
real_public = web.public_ip
web.public_ip = lambda ip: ip == "127.0.0.1"          # pretend 127.0.0.1 is the internet, 127.0.0.2 the home network

p = web.read_page(f"http://127.0.0.1:{PUB}/page")
check("page text: title, headings, no script/nav", p["title"] == "Test page" and "## Hello" in p["text"]
      and "Visible text." in p["text"] and "var x" not in p["text"] and "menu" not in p["text"])
try:
    web.read_page(f"http://127.0.0.1:{PUB}/to-private"); ok = False
except web.Blocked:
    ok = True
check("redirect into the home network blocked", ok)
check("admins may follow it", "router admin" in web.read_page(f"http://127.0.0.1:{PUB}/to-private", allow_private=True)["text"])

# ---------- 2b. Brave search: pacing, monthly allowance, per-second limit (fake Brave, no real searches) ----------
import email.message, io, urllib.error


def hdrs(policy, remaining):
    m = email.message.Message(); m["X-RateLimit-Policy"] = policy; m["X-RateLimit-Remaining"] = remaining
    return m


class FakeResp(io.BytesIO):
    def __init__(self, body, headers): super().__init__(json.dumps(body).encode()); self.headers = headers
    def __enter__(self): return self
    def __exit__(self, *a): self.close()


brave_replies, brave_times = [], []


def fake_urlopen(req, timeout=None, context=None):
    brave_times.append(time.monotonic())
    reply = brave_replies.pop(0)
    if isinstance(reply, int):
        raise urllib.error.HTTPError(req.full_url, reply, "err", reply_headers, None)
    return reply


real_urlopen, real_key = web.urllib.request.urlopen, web.brave_key
web.urllib.request.urlopen, web.brave_key = fake_urlopen, lambda: "test-key"
MONTH = "2;w=1, 1000;w=2678400"
ok_body = {"web": {"results": [{"title": "T", "url": "https://example.com/", "description": "<b>d</b>"}]}}

check("allowance: monthly window read", web.allowance_left(hdrs(MONTH, "1, 0")) == 0
      and web.allowance_left(hdrs(MONTH, "1, 640")) == 640 and web.allowance_left(hdrs("", "")) is None)
check("allowance: prepaid plan's monthly 0 means no cap", web.allowance_left(hdrs("50;w=1, 0;w=2678400", "49, 0")) is None)
brave_replies[:] = [FakeResp(ok_body, hdrs(MONTH, "1, 640")) for _ in range(3)]
res = [web.search("q") for _ in range(3)]
gaps = [b - a for a, b in zip(brave_times, brave_times[1:])]
check("search: results parsed", res[0] == [{"title": "T", "url": "https://example.com/", "snippet": "d"}])
check("search: spaced at least SEARCH_GAP apart", len(gaps) == 2 and min(gaps) >= web.SEARCH_GAP - 0.02)


def search_error(replies, headers=None):
    global reply_headers
    reply_headers = headers or hdrs(MONTH, "0, 640")
    brave_replies[:] = replies
    try:
        return web.search("q")
    except web.WebError as e:
        return str(e)


check("allowance used up: empty answer explained", search_error([FakeResp({"type": "search"}, hdrs(MONTH, "1, 0"))])
      == web.OUT_OF_SEARCHES)
check("allowance used up: 429 explained", search_error([429], hdrs(MONTH, "0, 0")) == web.OUT_OF_SEARCHES)
check("usage limit hit: 402 explained", search_error([402]) == web.OUT_OF_SEARCHES)
check("prepaid plan, nothing found: just empty", search_error([FakeResp({"type": "search"}, hdrs("50;w=1, 0;w=2678400", "49, 0"))]) == [])
brave_times.clear()
check("per-second 429: waits and retries once", search_error([429, FakeResp(ok_body, hdrs(MONTH, "1, 639"))])[0]["title"] == "T"
      and brave_times[1] - brave_times[0] >= 0.9)
check("per-second 429 twice: gives up politely", search_error([429, 429]) == "search limit reached, try later")
check("bad key (422) explained", search_error([422]) == "search refused the API key")
check("ordinary empty results stay empty", search_error([FakeResp({"type": "search"}, hdrs(MONTH, "1, 600"))]) == [])
web.urllib.request.urlopen, web.brave_key = real_urlopen, real_key

# ---------- 3. what each role may do ----------
def fake_search(q, count=6):
    time.sleep(0.8)                                   # a real search takes a moment
    return [{"title": "Result", "url": f"http://127.0.0.1:{PUB}/page", "snippet": "s"}]


web.search = fake_search
std = toolbox.Toolbox("standard", 5, [], None, confirm=lambda *a: True, send_file=lambda p: None)
names = lambda box: {t["function"]["name"] for t in box.specs()}  # noqa: E731
check("standard: search, read, schedule", names(std) == {"web_search", "read_page", "schedule"})
txt, _ = std.run("read_page", {"url": f"http://127.0.0.1:{PUB}/next"})
check("standard: a link it made up is refused", "Only pages from your search results" in txt)
std.run("web_search", {"query": "x"})
txt, _ = std.run("read_page", {"url": f"http://127.0.0.1:{PUB}/page"})
check("standard: a search result can be read", "Visible text." in txt and std.sources)
txt, _ = std.run("browser_open", {"url": "http://127.0.0.1"})
check("standard: browser refused", "isn't available" in txt)
txt, _ = std.run("run_command", {"command": "whoami"})
check("standard: commands refused", "isn't available" in txt)
pasted = toolbox.Toolbox("standard", 5, [f"http://127.0.0.1:{PUB}/next"], None, lambda *a: True, lambda p: None)
check("standard: a pasted link can be read", "followed the link" in pasted.run("read_page", {"url": f"http://127.0.0.1:{PUB}/next#top"})[0])
for _ in range(3):
    std.run("web_search", {"query": "y"})
check("standard: search limit per answer", "limit" in std.run("web_search", {"query": "z"})[0])
web.public_ip = real_public
check("standard: home network blocked even when pasted", "not a public internet address" in toolbox.Toolbox(
    "standard", 5, ["http://127.0.0.2/"], None, lambda *a: True, lambda p: None).run("read_page", {"url": "http://127.0.0.2/"})[0])
web.public_ip = lambda ip: ip == "127.0.0.1"
adm = toolbox.Toolbox("admin", 6, [], None, lambda *a: True, lambda p: None)
check("admin: browser yes, PC no", "browser_open" in names(adm) and "run_command" not in names(adm))
check("admin: commands refused", "isn't available" in adm.run("run_command", {"command": "whoami"})[0])
check("admin: home network readable", "router admin" in adm.run("read_page", {"url": f"http://127.0.0.2:{PRIV}/secret"})[0])
sup = toolbox.Toolbox("superadmin", 7, [], None, lambda *a: True, lambda p: None)
check("super admin: everything", {"run_command", "write_file", "send_file", "browser_open", "web_search"} <= names(sup))
check("super admin: no search limit", toolbox.LIMITS["superadmin"]["searches"] is None)
no = toolbox.Toolbox("superadmin", 7, [], None, confirm=lambda *a: False, send_file=lambda p: None)
target = tmp / "should-not-exist.txt"
check("super admin: cancelled write changes nothing", "didn't approve" in no.run(
    "write_file", {"path": str(target), "content": "x"})[0] and not target.exists())
check("super admin: approved command runs", "hello-from-test" in sup.run(
    "run_command", {"command": "Write-Output hello-from-test"})[0])

# ---------- 4. headless Chrome (admins) ----------
b = browser_mod.Browser()
try:
    st = b.open(1, f"http://127.0.0.1:{PUB}/page")
    check("browser: opens, numbers elements", "Title: Test page" in st and "Next page" in st and "Search here" in st)
    link = next(l for l in st.splitlines() if l.startswith("[") and "Next page" in l).split("]")[0].strip("[")
    check("browser: click follows the link", "You followed the link" in b.click(1, link))
    b.back(1)
    box = next(l for l in b.read(1).splitlines() if l.startswith("[") and "Search here" in l).split("]")[0].strip("[")
    check("browser: type + Enter submits", "Results for hello" in b.type(1, box, "hello", submit=True))
    shot = b.screenshot(1)
    check("browser: screenshot is a JPEG", shot.startswith("/9j/"))
    b.close_chat(1)
    check("browser: /new closes the chat's browser", 1 not in b.chats)
except browser_mod.BrowserError as e:
    check(f"browser available ({e})", False)
finally:
    b.shutdown()

# ---------- 5. the bot's tool loop, end to end (fake model asks for tools) ----------
script, requests = [], []


class LLM(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b'{"status": "ok"}')

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        requests.append(req)
        step = script.pop(0) if script else {"text": "done"}
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.end_headers()
        if "tool" in step:
            args = json.dumps(step["args"])
            chunks = [{"index": 0, "id": "c1", "type": "function", "function": {"name": step["tool"], "arguments": args[:5]}},
                      {"index": 0, "function": {"arguments": args[5:]}}]
            for c in chunks:
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'tool_calls': [c]}}]})}\n\n".encode())
        else:
            for w in step["text"].split(" "):
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': w + ' '}}]})}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


llm = ThreadingHTTPServer(("127.0.0.1", 0), LLM)
threading.Thread(target=llm.serve_forever, daemon=True).start()
bot.LLM = f"http://127.0.0.1:{llm.server_address[1]}"
ids, calls = itertools.count(100), []


def fake_tg(method, http_timeout=30, **p):
    calls.append((method, p))
    return {"message_id": next(ids)} if method == "sendMessage" else True


bot.tg, bot.API = fake_tg, "fake"
sent_files = []
bot.send_document = lambda chat, path: sent_files.append((chat, Path(path).name))
threading.Thread(target=bot.worker, daemon=True).start()
OWNER, A = 1, 2
bot.cli(["--owner", str(OWNER)]); bot.cli(["--allow", str(A), "Ann"])


def msg(uid, text=None, photo=False):
    m = {"chat": {"id": uid, "type": "private"}, "from": {"id": uid, "first_name": f"U{uid}"}}
    if text is not None:
        m["text" if not photo else "caption"] = text
    if photo:
        m["photo"] = [{"file_id": "big"}]
    bot.handle_message(m)


def wait_idle(timeout=30):
    t0 = time.time()
    while time.time() - t0 < timeout:
        with bot.line_lock:
            if not bot.waiting and bot.current is None:
                return
        time.sleep(0.05)
    raise AssertionError("line never emptied")


def texts(chat):
    return [p.get("text", "") for m, p in calls if p.get("chat_id") == chat]


script[:] = [{"tool": "web_search", "args": {"query": "test page"}},
             {"tool": "read_page", "args": {"url": f"http://127.0.0.1:{PUB}/page"}},
             {"text": "The page says hello."}]
requests.clear(); msg(A, "what does the test page say?"); wait_idle()
check("loop: standard chat offered only web tools (+ schedule)", {t["function"]["name"] for t in requests[0]["tools"]} == {"web_search", "read_page", "schedule"})
check("loop: tool results fed back to the model", requests[2]["messages"][-1]["role"] == "tool"
      and "Visible text." in requests[2]["messages"][-1]["content"])
check("loop: system prompt explains tools + date", "web_search" in requests[0]["messages"][0]["content"]
      and "Today is" in requests[0]["messages"][0]["content"])
final = texts(A)[-1]
check("loop: answer + Sources listed by the bot", final.startswith("The page says hello.") and f"/page" in final.split("Sources:")[-1])
check("loop: 'Searching' shown while it searched", any("Searching" in t for t in texts(A)))
saved = bot.sessions[A]["messages"]
check("loop: only question + answer saved (no tool steps)", [m["role"] for m in saved[-2:]] == ["user", "assistant"]
      and not any(m["role"] == "tool" for m in saved))

script[:] = [{"tool": "read_page", "args": {"url": f"http://127.0.0.1:{PUB}/page"}},
             {"text": "Again hello.\n\nSources:\n• http://made.up/link"}]
msg(A, f"and once more? http://127.0.0.1:{PUB}/page"); wait_idle()
final = texts(A)[-1]
check("loop: the model's own Sources block dropped, bot's kept once", final.count("Sources:") == 1
      and "made.up" not in final and "/page" in final)

script[:] = [{"tool": "run_command", "args": {"command": "whoami"}}, {"text": "ok"}]
requests.clear(); msg(A, "run whoami"); wait_idle()
check("loop: standard user's model can't run commands", "isn't available" in requests[1]["messages"][-1]["content"])

# Super admin (the owner): Run / Cancel
script[:] = [{"tool": "run_command", "args": {"command": "Write-Output approved-run"}}, {"text": "ran it"}]
requests.clear(); msg(OWNER, "say hi from the PC")
for _ in range(100):
    ask = [p for m, p in calls if m == "sendMessage" and p.get("chat_id") == OWNER and "wants to run" in p.get("text", "")]
    if ask:
        break
    time.sleep(0.05)
check("approval asked with the exact command", ask and "Write-Output approved-run" in ask[-1]["text"])
token = ask[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
bot.handle_button({"id": "q", "data": token, "from": {"id": A}, "message": {"chat": {"id": OWNER}, "message_id": 1}})
time.sleep(0.5)
check("someone else can't approve", bot.confirms.get(token[3:]) is not None)
bot.handle_button({"id": "q", "data": token, "from": {"id": OWNER}, "message": {"chat": {"id": OWNER}, "message_id": 1}})
wait_idle()
check("approved: command ran, output to the model", "approved-run" in requests[1]["messages"][-1]["content"])

script[:] = [{"tool": "run_command", "args": {"command": "Write-Output never"}}, {"text": "ok, not run"}]
requests.clear(); n = len(calls); msg(OWNER, "try again")
for _ in range(100):
    ask = [p for m, p in calls[n:] if m == "sendMessage" and "wants to run" in p.get("text", "")]
    if ask:
        break
    time.sleep(0.05)
bot.handle_button({"id": "q", "data": ask[-1]["reply_markup"]["inline_keyboard"][0][1]["callback_data"],
                   "from": {"id": OWNER}, "message": {"chat": {"id": OWNER}, "message_id": 1}})
wait_idle()
check("cancelled: not run, model told", "didn't approve" in requests[1]["messages"][-1]["content"])

script[:] = [{"tool": "send_file", "args": {"path": str(HERE / "README.md")}}, {"text": "sent"}]
msg(OWNER, "send me the readme"); wait_idle()
check("super admin: file sent to the chat", sent_files == [(OWNER, "README.md")])

# ---------- 6. roles from Telegram ----------
bot.handle_button({"id": "q", "data": f"role:{A}:admin", "from": {"id": A}, "message": {"chat": {"id": A}, "message_id": 1}})
check("only the owner can change roles", bot.cfg.tool_role(A) == "standard")
bot.handle_button({"id": "q", "data": f"role:{A}:admin", "from": {"id": OWNER}, "message": {"chat": {"id": OWNER}, "message_id": 1}})
check("owner makes A an admin", bot.cfg.tool_role(A) == "admin" and "Your access changed" in texts(A)[-1])
msg(A, "/off"); check("admin can switch off", bot.cfg.paused); msg(A, "/on")
check("admin still can't manage users", (msg(A, "/users"), "Only the owner" in texts(A)[-1])[1])
script[:] = [{"text": "hi"}]
requests.clear(); msg(A, "hello"); wait_idle()
check("admin chat offered the browser, not the PC", "browser_open" in {t["function"]["name"] for t in requests[0]["tools"]}
      and "run_command" not in {t["function"]["name"] for t in requests[0]["tools"]})
bot.cli(["--role", str(A), "standard"])
check("PC: --role back to standard", bot.cfg.tool_role(A) == "standard")

# ---------- 7. history cleanup runs again (was skipped by a bug) ----------
bot.download = lambda fid: b"\xff\xd8fake"
script[:] = [{"text": "a photo"}, {"text": "fine"}]
msg(A, "/new"); msg(A, "look", photo=True); wait_idle(); msg(A, "and now?"); wait_idle()
first_user = next(m for m in bot.sessions[A]["messages"] if m["role"] == "user")
check("older photo becomes a note in memory", isinstance(first_user["content"], str) and "photo(s) shared" in first_user["content"])

print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
