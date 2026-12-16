# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Telegram bridge to the local model: several people chat with it from any device. Standard library only.

Setup (once):
  1. In Telegram, message @BotFather, send /newbot, put the token it gives you in telegram\\token.txt.
  2. Run bot.cmd, message your bot, and it replies with your Telegram ID.
  3. On the PC:  bot.cmd --owner <your id>     (the running bot picks it up; no restart needed)

PC commands:  bot.cmd                    run the bot (Ctrl+C stops it)
              bot.cmd --owner ID         make someone an owner
              bot.cmd --allow ID [NAME]  give someone access
              bot.cmd --remove ID        take access away (owner or user)
              bot.cmd --role ID ROLE     standard | admin | superadmin (what the model may do in their chat)
              bot.cmd --list             who has access
              bot.cmd --off [NOTE]       go offline (stops the model; users are told, with your note)
              bot.cmd --on               back online (people who tried meanwhile get a message)
              bot.cmd --stop             stop the bot (logon task included); the profile shows Offline
              bot.cmd --start            start it again, hidden, via the logon task

In Telegram, everyone: chat, photos, text files; /new /think [on|off] /status /help, a Stop button under answers
(or /stop, which also withdraws a message still waiting in line), /retry (answer the last message again) and
/undo (forget the last exchange). Each person's "/" menu lists the commands their role can use.
Super admins also: /safe /normal /unsafe /mode (how much PC work asks first; /new asks them to pick).
Pause: the ⏸ button (or /pause) ends an answer after the current step and saves a checkpoint (the model's notes
plus the bot's own record of every tool call) in telegram\\chats\\checkpoints\\<chat id>\\; /resume loads one into a
new conversation, even after /new or a restart.
Everyone: a pinned status line at the top of the chat, edited live (offline / asleep / waking / in line / reading
N% / thinking / writing / running a tool / waiting for your tap / compacting / ready) with a context circle
○◔◑◕● (full = auto-compaction); /compact summarizes the chat now; /pin brings the status line back.
Owners also: Allow/Deny buttons when someone asks for access, /users (with Remove buttons), /on, /off.

Several people at once: answers are written one at a time at full speed. Waiting people see their place in
line and an estimate; extra messages sent while waiting are combined into the same turn.
Conversations are saved in telegram\\chats\\ (photos are not kept). Message text is never logged.
"""
import base64
import http.client
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))                  # tools.py, web.py, browser.py, pc.py sit next to this file
import browser as browser_mod  # noqa: E402
import modes  # noqa: E402
import pdfs  # noqa: E402
import schedtime  # noqa: E402   (not "sched": that is a standard-library module)
import tools as toolbox  # noqa: E402
import web  # noqa: E402
TOKEN_FILE = HERE / "token.txt"
CONFIG_FILE = HERE / "config.json"
CHATS = HERE / "chats"
CHECKPOINTS = CHATS / "checkpoints"             # <chat id>\<project>.md, written by the Pause button
WORK = CHATS / "work"                           # <chat id>.jsonl: every step of the answer in progress, in full
LINE_FILE = CHATS / "line.json"                 # the line: who waits with what, and what is being answered
PINS_FILE = CHATS / "pins.json"                 # chat id -> message id of its pinned live-status line
PID_FILE = HERE / "bot.pid"                     # the running copy's process id, for bot.cmd --stop
BACKUP_DIR = Path(os.environ.get("LOCAL_LLM_BACKUP_DIR", str(Path.home() / "Backups" / "Albert")))   # another disk than D:
BACKUP_KEEP = 30                                    # newest daily zips kept
BACKUP_HOUR = 4                                     # nightly: the first check after 04:00 (or after the PC starts)
TASK = "Local LLM Telegram bot"                 # the logon task (runs uvw -> uv -> pythonw bot.py)
LOGS = Path(r"D:\llm\logs")
LOG_FILE = LOGS / "telegram-bot.log"
ACTIVITY = LOGS / "last-activity"
START = Path(r"D:\llm\local-delegate\start-llm.ps1")
STOP = Path(r"D:\llm\local-delegate\stop-llm.ps1")
LLM = os.environ.get("LOCAL_LLM_URL", "http://127.0.0.1:8089")
GATE_PORT = int(os.environ.get("LOCAL_LLM_GATE_PORT", "8090"))   # Claude Code's turns in the same line
IDLE_MINUTES = int(os.environ.get("LOCAL_LLM_IDLE_MINUTES", "120"))
IDLE_TEXT = (f"{IDLE_MINUTES // 60} hour{'s' * (IDLE_MINUTES != 60)}" if IDLE_MINUTES % 60 == 0
             else f"{IDLE_MINUTES} minutes")
# Sizes in characters (code ~3.3 chars/token, prose ~4), sized to the 256k-token context (2026-12-11; was
# 60k/80k/170k when ctx was 128k and long prompts were blamed on RAM - it was the deep-prompt stalls, see README).
HISTORY_CHARS = 640_000         # hard cap, ~160-190k tokens: past it the oldest turns are dropped (fallback)
COMPACT_AT = 560_000            # past this (~140-170k tokens), older turns are summarized after the answer;
                                # the rest of the window is room for one answer's tool steps and its reply
KEEP_RECENT = 100_000           # newest turns kept word for word next to the summary (~25-30k tokens)
MANUAL_KEEP = 12_000            # /compact: only about the last exchange stays word for word
STATUS_EVERY = 3.0              # seconds between edits of a chat's pinned status line
SUMMARY_TOKENS = 4000
SUMMARY_HEAD = "\n\nSummary of the earlier part of this conversation (older messages were condensed):\n"
SUMMARIZE = ("Pause the conversation: write notes for your own memory. They will replace the older messages "
             "above; only the newest few stay word for word. Keep facts, names, numbers, decisions, the user's "
             "goals and preferences, open questions, and what we were in the middle of. For files and photos, "
             "keep the details that matter. Compact notes in the conversation's language, no preamble.")
MAX_TEXT_FILE = 120_000         # bytes (~30-40k tokens)
MAX_PHOTOS = 5                  # per turn
MAX_PDF = 20_000_000            # bytes: the most a bot may download from Telegram
PROMPT_CHARS = 760_000          # whole request at most (~190-230k tokens of the 262k context, 16k left to answer)
THINK_DEFAULT = True            # the model thinks before answering unless a chat turns it off with /think
EDIT_EVERY = 1.5                # seconds between live edits of an answer (Telegram rate-limits edits)
TEXT_EXT = {".txt", ".md", ".log", ".csv", ".json", ".py", ".ts", ".js", ".ps1", ".xml", ".yaml", ".yml",
            ".ini", ".cfg", ".toml", ".html", ".css", ".sql", ".sh", ".bat", ".cmd", ".c", ".cpp", ".h",
            ".cs", ".java", ".go", ".rs"}
SYSTEM = ("You are a helpful assistant running on a private home PC, reached through Telegram. "
          "Replies are read on a phone: be direct and concise. Formatting: plain text, *bold*, `code` "
          "and ``` code blocks only (no headings, no tables). The user's name is {name}.")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
STOP_BUTTON = {"inline_keyboard": [[{"text": "■ Stop", "callback_data": "stop"},
                                     {"text": "⏸ Pause", "callback_data": "pause"}]]}
CHECKPOINT_PROMPT = (
    "(The user tapped Pause. Stop working: no tools, don't continue the task. Write a checkpoint so this work "
    "can be resumed later, possibly in a new conversation that has nothing but this checkpoint. Exactly these "
    "parts:\nName: {name}\nGoal: what the user wants overall\nDone: what is finished, with the exact paths, "
    "commands, results and numbers that matter\nState: what is half-done, changed, or left running\n"
    "Next: numbered next steps\nOpen questions: anything to ask the user\n"
    "Be specific and compact, in the conversation's language.)")
ACTIONS_KEPT = 80                               # per conversation, for checkpoints
ANIMATE_EVERY = 2.0             # seconds between frames of the "thinking" animation
SPINNER = "🌑🌒🌓🌔🌕🌖🌗🌘"
THINKING = [("🤔", "Pondering"), ("🧠", "Warming up the neurons"), ("🔍", "Connecting the dots"),
            ("☕", "Brewing an answer"), ("🧮", "Crunching the numbers"), ("🧶", "Untangling the question"),
            ("🔭", "Looking at it from every angle"), ("🍳", "Cooking up a reply"), ("⚖️", "Weighing the options"),
            ("📚", "Flipping through my notes"), ("🧩", "Putting the pieces together"),
            ("🐢", "Slowly but surely"), ("🪄", "Summoning the right words"), ("🌱", "Growing an idea")]
WAKING = [("😴", "Waking up the model"), ("🔌", "Plugging in the brain"), ("🏋️", "Stretching the GPU"),
          ("☕", "Making the model a coffee")]


def log(event, **kw):
    line = time.strftime("%Y-%m-%dT%H:%M:%S ") + event + "".join(f" {k}={v}" for k, v in kw.items())
    print(line, flush=True)
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ---------- who may use it (config.json; the PC commands and the bot both edit it) ----------
def replace_file(tmp, dst):
    """os.replace, tried again for up to a second: Windows refuses to rename over a file while another program
    has it open (the nightly backup reading it, an antivirus scan), even for a moment."""
    for i in range(20):
        try:
            return os.replace(tmp, dst)
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.05)


RANKS = {"standard": 1, "admin": 2, "superadmin": 3}          # the owner is 4 (see Config.rank)
ROLE_PLURAL = {"standard": "Standard users", "admin": "Admins", "superadmin": "Super admins"}


class Config:
    def __init__(self):
        self.lock = threading.RLock()
        self.mtime = None
        self.owners, self.users, self.denied, self.paused = set(), {}, set(), False
        self.denied_names = {}                      # uid -> name, for the Allow buttons under /users
        self.roles = {}                             # uid -> "admin" / "superadmin" (everyone else: standard)
        self.limits = {}                            # role -> daily tokens per person (no entry: no limit)
        self.user_limits = {}                       # uid -> daily tokens, or None: no limit, whatever their role's
        self.note, self.notify_back = "", set()     # offline note; chats to tell when it's back online
        self.reload()

    def reload(self):
        """Re-read config.json if it changed on disk (e.g. `bot.cmd --owner` while the bot runs)."""
        with self.lock:
            try:
                m = CONFIG_FILE.stat().st_mtime
            except OSError:
                return
            if m == self.mtime:
                return
            try:
                d = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:      # e.g. a typo from a hand edit: keep the last good settings
                if self.mtime is not None:
                    log("config-unreadable", err=type(e).__name__)
                    self.mtime = m                  # once per broken version, not on every message
                    return
                raise                               # at the start there's nothing to fall back on
            self.owners = {int(x) for x in d.get("owners", [])}
            self.users = {int(k): v for k, v in d.get("users", {}).items()}
            self.roles = {int(k): v for k, v in d.get("roles", {}).items() if v in ("admin", "superadmin")}
            self.denied = {int(x) for x in d.get("denied", [])}
            self.denied_names = {int(k): v for k, v in d.get("denied_names", {}).items()}
            self.paused = bool(d.get("paused", False))
            self.note = d.get("offline_note", "")
            self.notify_back = {int(x) for x in d.get("notify_when_back", [])}
            ok = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0   # noqa: E731
            self.limits = {k: int(v) for k, v in (d.get("limits") or {}).items() if k in RANKS and ok(v)}
            self.user_limits = {int(k): None if v is None else int(v) for k, v in (d.get("user_limits") or {}).items()
                                if str(k).lstrip("-").isdigit() and (v is None or ok(v))}
            self.mtime = m

    def save(self):
        with self.lock:
            tmp = CONFIG_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps({"owners": sorted(self.owners),
                                       "users": {str(k): v for k, v in self.users.items()},
                                       "roles": {str(k): v for k, v in self.roles.items() if k in self.users},
                                       "denied": sorted(self.denied), "paused": self.paused,
                                       "denied_names": {str(k): v for k, v in self.denied_names.items()
                                                        if k in self.denied},
                                       "offline_note": self.note, "notify_when_back": sorted(self.notify_back),
                                       "limits": self.limits,
                                       "user_limits": {str(k): v for k, v in self.user_limits.items()
                                                       if k in self.users}},
                                      indent=2, ensure_ascii=False),
                           encoding="utf-8")
            replace_file(tmp, CONFIG_FILE)
            self.mtime = CONFIG_FILE.stat().st_mtime

    def role(self, uid):
        return "owner" if uid in self.owners else "user" if uid in self.users else None

    def tool_role(self, uid):
        """What the model may do in this person's chat. Owners are super admins."""
        return "superadmin" if uid in self.owners else self.roles.get(uid, "standard")

    def rank(self, uid):
        """4 the owner, 3 super admin, 2 admin, 1 standard user, 0 no access."""
        return 4 if uid in self.owners else RANKS[self.tool_role(uid)] if uid in self.users else 0

    def limit_for(self, uid):
        """Daily token limit, or None. The owner, and clients without a Telegram account (Claude Code), have none."""
        if uid in self.owners or uid not in self.users:
            return None
        return self.user_limits[uid] if uid in self.user_limits else self.limits.get(self.tool_role(uid))

    def can_switch(self, uid):
        """/on and /off: admins and super admins."""
        return self.role(uid) is not None and self.tool_role(uid) in ("admin", "superadmin")


cfg = Config()


def cli(args):
    """PC-side access management. Returns True if a command was handled."""
    if not args:
        return False
    cmd, rest = args[0], args[1:]
    def need_id():
        if not rest or not rest[0].lstrip("-").isdigit():
            sys.exit(f"Usage: bot.cmd {cmd} <telegram id>")
        return int(rest[0])
    if cmd == "--owner":
        uid = need_id(); cfg.owners.add(uid); cfg.users.pop(uid, None); cfg.denied.discard(uid); cfg.save()
        print(f"{uid} is now an owner.")
    elif cmd == "--allow":
        uid = need_id(); cfg.users[uid] = " ".join(rest[1:]) or cfg.denied_names.get(uid) or str(uid)
        cfg.denied.discard(uid); cfg.denied_names.pop(uid, None); cfg.save()
        print(f"Allowed {cfg.users[uid]} ({uid}).")
    elif cmd == "--role":
        uid = need_id()
        role = rest[1] if len(rest) > 1 else ""
        if role not in toolbox.ROLES or uid not in cfg.users:
            sys.exit("Usage: bot.cmd --role <telegram id> standard|admin|superadmin  (for someone already allowed)")
        cfg.roles.pop(uid, None) if role == "standard" else cfg.roles.__setitem__(uid, role)
        cfg.save()
        print(f"{cfg.users[uid]} ({uid}) is now {ROLE_NAMES[role]}.")
    elif cmd == "--remove":
        uid = need_id(); gone = uid in cfg.owners or uid in cfg.users
        cfg.owners.discard(uid); cfg.users.pop(uid, None); cfg.roles.pop(uid, None); cfg.save()
        print(f"Removed {uid}." if gone else f"{uid} had no access.")
    elif cmd == "--off":
        cfg.paused, cfg.note = True, " ".join(rest); cfg.save()
        stop_server()
        print("Offline: the model is stopped and Telegram users are told so. The running bot passes it on "
              "within ~15 s. Back on with: bot.cmd --on")
    elif cmd == "--on":
        cfg.paused, cfg.note = False, ""; cfg.save()
        print("Online. The running bot tells the people who tried meanwhile (within ~15 s); "
              "the model starts with the next message.")
    elif cmd == "--stop":
        # Stop-ScheduledTask ends only uvw, not the pythonw it started, so the bot is ended by its own PID.
        # Stopping the task first keeps its restart-on-failure from bringing the bot back.
        ps = lambda c: subprocess.run(["powershell.exe", "-NoProfile", "-Command", c],  # noqa: E731
                                      capture_output=True, text=True, creationflags=NO_WINDOW)
        ps(f"Stop-ScheduledTask -TaskName '{TASK}' -ErrorAction SilentlyContinue")
        try:
            pid = int(PID_FILE.read_text())
        except (OSError, ValueError):
            pid = 0
        found = pid and "python" in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                                   capture_output=True, text=True).stdout.lower()
        if found:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        PID_FILE.unlink(missing_ok=True)
        global API
        tok = load_token()
        if found and tok:
            API = f"https://api.telegram.org/bot{tok}"
            quiet("setMyShortDescription", short_description="🔴 Offline: the assistant's PC program isn't running.")
        print("Bot stopped." if found else "The bot wasn't running.",
              f"The model stops on its own after {IDLE_TEXT} idle (stop-llm.cmd frees the GPU now). "
              "Start the bot again with: bot.cmd --start")
    elif cmd == "--start":
        r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", f"Start-ScheduledTask -TaskName '{TASK}'"],
                           capture_output=True, text=True, creationflags=NO_WINDOW)
        print("Started (hidden). If it was already running, the new copy takes over within ~1 min."
              if r.returncode == 0 else f"Couldn't start the task '{TASK}': {r.stderr.strip()}")
    elif cmd == "--list":
        for o in sorted(cfg.owners):
            print(f"{o}  (owner)")
        for k, v in cfg.users.items():
            print(f"{k}  {v}  ({ROLE_NAMES[cfg.tool_role(k)]})")
        for k in sorted(cfg.denied):
            print(f"{k}  {cfg.denied_names.get(k, '')}  (denied; let in with --allow)")
        if not cfg.owners and not cfg.users:
            print("Nobody yet. Message the bot to get your ID, then: bot.cmd --owner <id>")
    elif cmd == "--backup":
        f, n = backup()
        print(f"Saved {n} files to {f} ({f.stat().st_size:,} bytes). The newest {BACKUP_KEEP} are kept.")
    else:
        sys.exit(__doc__)
    return True


# ---------- Telegram ----------
TOKEN = API = None
DUPLICATE = False                                   # exiting because another copy is polling: leave its profile line alone


def tg(method, http_timeout=30, **params):
    req = urllib.request.Request(f"{API}/{method}", data=json.dumps(params).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=http_timeout) as r:
        data = json.load(r)
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "Telegram error"))
    return data["result"]


def quiet(method, **params):
    """A Telegram call whose failure doesn't matter (typing, deleting a status line...)."""
    try:
        return tg(method, **params)
    except Exception:                               # noqa: BLE001
        return None


def send(chat_id, text, markup=None):
    """Send text (split at 4000 chars), Markdown if it parses, else plain. Returns the last message id."""
    mid = None
    parts = split(text or "(empty answer)")
    for i, part in enumerate(parts):
        extra = {"reply_markup": markup} if markup and i == len(parts) - 1 else {}
        for pm in ("Markdown", None):
            try:
                mid = tg("sendMessage", chat_id=chat_id, text=part, **({"parse_mode": pm} if pm else {}), **extra)["message_id"]
                break
            except Exception as e:                  # noqa: BLE001 - never let a send kill the bot
                if pm is None:
                    log("send-failed", chat=chat_id, err=type(e).__name__)
    return mid


def split(text, size=4000):
    parts = []
    while len(text) > size:
        cut = text.rfind("\n", 0, size)
        cut = cut if cut > size // 2 else size
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return parts + [text]


# ---------- voice messages: whisper.cpp on the CPU (the GPU holds the model) ----------
# D:\llm\bin\whisper (whisper.cpp's Windows build) + models\whisper\ggml-small-q8_0.bin (multilingual, 264 MB).
# ffmpeg turns Telegram's OGG/Opus (or any audio, or a round video's sound) into the 16 kHz WAV whisper reads.
# One at a time, off the message thread; the person sees what was heard, then it's answered like a typed message.
WHISPER_DIR = Path(os.environ.get("LOCAL_LLM_WHISPER_DIR", r"D:\llm\bin\whisper"))
WHISPER_MODEL = Path(os.environ.get("LOCAL_LLM_WHISPER_MODEL", r"D:\llm\models\whisper\ggml-small-q8_0.bin"))
VOICE_MAX_SECONDS = 900                             # 15 minutes of speech: about a minute or two to read on the CPU
voice_lock = threading.Lock()


class VoiceError(Exception):
    pass


def whisper_cmd():
    """[whisper-cli.exe], or None while it isn't installed (the zip's folder layout varies: search it)."""
    found = next(iter(sorted(WHISPER_DIR.rglob("whisper-cli.exe"))), None) if WHISPER_DIR.is_dir() else None
    return [str(found)] if found and WHISPER_MODEL.is_file() else None


def ffmpeg_cmd():
    found = shutil.which("ffmpeg") or next(iter(sorted(Path(os.environ.get("LOCALAPPDATA", "")).glob(
        "Microsoft/WinGet/Packages/Gyan.FFmpeg*/*/bin/ffmpeg.exe"))), None)
    return [str(found)] if found else None


def transcribe(data, ext):
    """Speech -> text. VoiceError says why not, in words for the person."""
    wcmd, fcmd = whisper_cmd(), ffmpeg_cmd()
    if not wcmd:
        raise VoiceError("speech reading isn't installed on the PC yet")
    if not fcmd:
        raise VoiceError("ffmpeg isn't installed on the PC")
    WORK.mkdir(parents=True, exist_ok=True)
    src = WORK / f"voice-{threading.get_ident()}{ext}"
    wav = src.with_suffix(".wav")
    try:
        src.write_bytes(data)
        r = subprocess.run(fcmd + ["-nostdin", "-loglevel", "error", "-y", "-i", str(src), "-vn", "-ar", "16000", "-ac", "1",
                                   "-c:a", "pcm_s16le", str(wav)], capture_output=True, timeout=180, creationflags=NO_WINDOW)
        if r.returncode or not wav.is_file():
            raise VoiceError("that audio couldn't be read")
        threads = str(max(2, min(8, (os.cpu_count() or 4) // 2)))
        r = subprocess.run(wcmd + ["-m", str(WHISPER_MODEL), "-f", str(wav), "-l", "auto", "-nt", "-np", "-t", threads],
                           capture_output=True, timeout=900, creationflags=NO_WINDOW)
        if r.returncode:
            log("voice-failed", code=r.returncode)
            raise VoiceError("the speech reader failed")
        text = r.stdout.decode("utf-8", "replace").replace("[BLANK_AUDIO]", " ")
        return " ".join(text.split())
    except subprocess.TimeoutExpired:
        raise VoiceError("it took too long to read") from None
    finally:
        src.unlink(missing_ok=True)
        wav.unlink(missing_ok=True)


def voice_turn(msg, chat_id, uid, name, switch):
    """A voice message, audio file or round video: transcribe (own thread), show what was heard, answer it."""
    a = msg.get("voice") or msg.get("audio") or msg.get("video_note") or {}
    if a.get("file_size", 0) > MAX_PDF:
        send(chat_id, "That recording is too big for me (Telegram lets me download up to 20 MB)."); return
    if a.get("duration", 0) > VOICE_MAX_SECONDS:
        send(chat_id, f"That recording is too long for me (up to {VOICE_MAX_SECONDS // 60} minutes). Split it, or type it."); return
    if over_limit(uid):                             # transcribing costs no tokens, but the answer would be refused
        send(chat_id, limit_reached_text(uid)); return
    if not whisper_cmd():
        send(chat_id, "I can't listen to voice messages on this PC yet: speech reading isn't installed. Type it, please."); return
    ext = ".mp4" if msg.get("video_note") else Path(a.get("file_name") or "x.ogg").suffix or ".ogg"
    quiet("sendChatAction", chat_id=chat_id, action="typing")
    t0 = time.time()
    try:
        with voice_lock:
            text = transcribe(download(a["file_id"]), ext)
    except VoiceError as e:
        send(chat_id, f"I couldn't understand that recording: {e}."); return
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        log("voice-failed", chat=chat_id, err=type(e).__name__)
        send(chat_id, "I couldn't get that recording from Telegram. Try again."); return
    log("voice", chat=chat_id, seconds=a.get("duration", 0), took=round(time.time() - t0), chars=len(text))
    if not text:
        send(chat_id, "I couldn't make out any words in that recording."); return
    send(chat_id, f"🎙️ I heard: “{text[:3500]}”")
    cap = (msg.get("caption") or "").strip()
    enqueue(chat_id, uid, name, switch, f"[Voice message, transcribed]\n{text}" + (f"\n\n{cap}" if cap else ""))


def download(file_id):
    path = tg("getFile", file_id=file_id)["file_path"]
    with urllib.request.urlopen(f"https://api.telegram.org/file/bot{TOKEN}/{path}", timeout=60) as r:
        return r.read()


class LiveReply:
    """The answer appears as it is written, like the Claude/ChatGPT apps: one message, edited every ~1.5 s,
    with a Stop button until it is finished. Long answers continue in a new message past 4000 chars."""

    def __init__(self, chat_id, first_text):
        self.chat_id, self.start, self.last, self.shown = chat_id, 0, 0.0, None
        self.msg_ids = []
        self.lock = threading.Lock()                # the animation thread and the answer both edit the message
        self.pool, self.animating = None, False
        self.wake = threading.Event()               # a new activity ("Searching ...") is drawn at once
        self.msg_id = quiet("sendMessage", chat_id=chat_id, text=first_text, reply_markup=STOP_BUTTON)
        self.msg_id = self.msg_id and self.msg_id["message_id"]
        if self.msg_id:
            self.msg_ids.append(self.msg_id)

    def animate(self, pool, suffix=""):
        """Until the first words arrive: a random fun phrase, a moon spinner, dots, and the seconds waited.
        Calling it again (model started -> now thinking) switches the phrases; the first text stops it."""
        self.pool, self.suffix, self.since = pool, suffix, time.time()
        if not self.animating:
            self.animating = True
            threading.Thread(target=self._animation, daemon=True).start()
        else:
            self.wake.set()

    def _animation(self):
        frame, phrase, pool = 0, None, None
        while self.animating:
            if pool is not self.pool or frame % 5 == 0:   # a new phrase every ~10 s, never the same twice
                pool = self.pool
                phrase = random.choice([p for p in pool if p != phrase] or pool)
            waited = int(time.time() - self.since)
            text = (f"{SPINNER[frame % len(SPINNER)]}  {phrase[0]} {phrase[1]}{'.' * (frame % 3 + 1)}"
                    + (f"  {waited} s" if waited >= 10 else "") + self.suffix)
            with self.lock:
                if not self.animating:
                    return
                self._send(text, final=False)
            frame += 1
            self.wake.wait(ANIMATE_EVERY)
            self.wake.clear()

    def _show(self, text, final):
        self.animating = False                      # real text (or the end): the animation stops
        with self.lock:
            self._send(text, final)

    def _send(self, text, final):
        if text == self.shown and not final:
            return
        for pm in (("Markdown", None) if final else (None,)):
            p = {"chat_id": self.chat_id, "text": text, **({"parse_mode": pm} if pm else {}),
                 **({} if final else {"reply_markup": STOP_BUTTON})}
            try:
                if self.msg_id is None:
                    self.msg_id = tg("sendMessage", **p)["message_id"]; self.msg_ids.append(self.msg_id)
                    inflight_moved(self.chat_id)    # a restart now edits this message, not a finished one
                else:
                    tg("editMessageText", message_id=self.msg_id, **p)
                self.shown = text
                return
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")
                if "not modified" in body:
                    return
                if e.code == 429:               # too many edits: skip this one, the next one catches up
                    return
            except Exception:                       # noqa: BLE001
                return

    def status(self, text):
        self._show(text, final=False)

    def update(self, full, final=False):
        now = time.time()
        if not final and now - self.last < EDIT_EVERY:
            return
        self.last = now
        text = full[self.start:]
        while len(text) > 4000:                     # finish this message, continue in a new one
            cut = text.rfind("\n", 0, 4000)
            cut = cut if cut > 2000 else 4000
            self._show(text[:cut], final=True)
            self.msg_id, self.shown, self.start = None, None, self.start + cut
            text = full[self.start:]
        if final:
            self.animating = False
            self._show(text.strip() or "(empty answer)", final=True)
        elif text.strip():
            self._show(text + " ▍", final=False)


# ---------- local model ----------
def touch():
    try:
        ACTIVITY.touch()
    except OSError:
        pass


def healthy():
    try:
        with urllib.request.urlopen(LLM + "/health", timeout=3) as r:
            return json.load(r).get("status") == "ok"
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException):
        return False


def model_name():
    try:
        with urllib.request.urlopen(LLM + "/v1/models", timeout=3) as r:
            return json.load(r)["data"][0]["id"]
    except Exception:                               # noqa: BLE001
        return "?"


start_lock = threading.Lock()


def start_server():
    """Start llama-server if it is down. Returns (ok, seconds)."""
    with start_lock:
        touch()
        if healthy():
            return True, 0.0
        t0 = time.time()
        # Output to a file, never a pipe: llama-server is a detached child and would hold a pipe open forever.
        with (LOGS / "telegram-autostart.log").open("w", encoding="utf-8") as f:
            try:
                subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(START),
                                "-IdleMinutes", str(IDLE_MINUTES)], stdin=subprocess.DEVNULL, stdout=f,
                               stderr=subprocess.STDOUT, timeout=600, creationflags=NO_WINDOW)
            except (OSError, subprocess.TimeoutExpired):
                pass
        ok = healthy()
        log("model-start", ok=ok, seconds=round(time.time() - t0))
        touch()
        return ok, time.time() - t0


def stop_server():
    r = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(STOP)],
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    log("model-stop")
    out = (r.stdout or "") + (r.stderr or "")
    return "was not running" not in out


def stream_answer(turn, messages, think, live, tools=None, pausable=True, own_status=True):
    """Stream the model's answer into `live`. Returns (text, stopped_by_user, tool_calls)."""
    body = {"messages": messages, "stream": True, "return_progress": True, "stream_options": {"include_usage": True},
            "max_tokens": 16384 if think else 4096,
            "chat_template_kwargs": {"enable_thinking": think},
            **({"temperature": 1.0, "top_p": 0.95, "top_k": 20} if think else
               {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5})}
    if tools:
        body["tools"] = tools
    calls = {}                                      # index -> {"id", "name", "arguments"}, streamed in pieces
    req = urllib.request.Request(LLM + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    answer, last_typing, last_touch = [], 0.0, 0.0
    chat, phase = (turn.get("chat_id") if own_status else None), None   # activity(None, ...) does nothing
    used = {"read": 0, "wrote": 0, "final": None}   # for /leaderboard; the last chunk carries exact counts

    def tally():
        record_usage(turn.get("uid"), turn.get("name"), used["final"] or
                     {"timings": {"prompt_n": used["read"], "cache_n": 0, "predicted_n": used["wrote"]}})
    activity(chat, "📖 Reading")
    touch()
    # Closing the connection (leaving the with-block) makes llama-server stop generating.
    with urllib.request.urlopen(req, timeout=3600) as r:
        for raw in r:
            if turn["cancel"] or (pausable and turn.get("pause")):
                tally()                             # stopped early: what was read, about what was written
                return "".join(answer), True, []
            now = time.time()
            if not answer and now - last_typing > 4:  # "typing..." until the first words arrive
                quiet("sendChatAction", chat_id=turn["chat_id"], action="typing"); last_typing = now
            if now - last_touch > 60:               # keep the idle watcher away during long answers
                touch(); last_touch = now
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data: ") or line == "data: [DONE]":
                continue
            obj = json.loads(line[6:])
            if obj.get("timings") or obj.get("usage"):
                used["final"] = obj
            prog = obj.get("prompt_progress")
            if prog:                                # reading the prompt: worth a percentage when it's long
                todo = prog.get("total", 0) - prog.get("cache", 0)
                done = prog.get("processed", 0) - prog.get("cache", 0)   # processed counts the cached part too
                used["read"] = max(0, done)
                if todo > 3000:
                    activity(chat, f"📖 Reading the conversation {max(0, min(99, 100 * done // todo))}%")
            choices = obj.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta", {})
            if delta.get("content") or delta.get("reasoning_content") or delta.get("tool_calls"):
                used["wrote"] += 1                  # about one token per streamed piece
            now_phase = ("write" if delta.get("content") else "think" if delta.get("reasoning_content")
                         else "tool" if delta.get("tool_calls") else phase)
            if now_phase != phase:
                phase = now_phase
                activity(chat, {"write": "✍️ Writing", "think": "🤔 Thinking", "tool": "🛠 Picking a tool"}[phase])
            if delta.get("content"):
                answer.append(delta["content"])
                live.update("".join(answer))
            for tc in delta.get("tool_calls") or []:
                c = calls.setdefault(tc.get("index", 0), {"id": "", "name": "", "arguments": ""})
                f = tc.get("function") or {}
                c["id"] = tc.get("id") or c["id"]
                c["name"] += f.get("name") or ""
                c["arguments"] += f.get("arguments") or ""
    tally()
    out = [calls[k] for k in sorted(calls)]
    for i, c in enumerate(out):
        c["id"] = c["id"] or f"call{i}"
    return "".join(answer), False, out


# ---------- live status: one pinned line per chat, edited as things change ----------
# Code anywhere calls activity(chat, "what's happening") (None when the turn ends); status_loop turns that, the line,
# /off and the server's health into one line per chat, and edits the pinned message at most every STATUS_EVERY s.
status_lock = threading.Lock()
status_wake = threading.Event()
pins = {}                                           # chat id -> pinned message id (None: create one)
doing = {}                                          # chat id -> activity text while its turn runs
pin_shown = {}                                      # chat id -> (text, time) last put in the pinned message
server_up = None                                    # last health check (every 15 s)


def activity(chat_id, text):
    if chat_id is None:
        return
    with status_lock:
        if text is None:
            doing.pop(chat_id, None)
        else:
            doing[chat_id] = text
    status_wake.set()


def circle(frac):
    return "○◔◑◕●"[0 if frac < 0.125 else 1 if frac < 0.375 else 2 if frac < 0.625 else 3 if frac < 0.875 else 4]


def context_fraction(chat_id):
    """How full the chat is, 1.0 = where auto-compaction starts."""
    s = sessions.get(chat_id)
    if s is None and (CHATS / f"{chat_id}.json").exists():   # after a restart: read the saved chat
        s = session(chat_id, "there")
    return chars(s["messages"]) / COMPACT_AT if s else 0.0


def context_line(chat_id):
    frac = context_fraction(chat_id)
    return f"{circle(frac)} {min(100, round(frac * 100))}% context"


def pin_text(chat_id):
    with status_lock:
        act = doing.get(chat_id)
    with line_lock:
        pos = next((i for i, w in enumerate(waiting) if w["chat_id"] == chat_id), None)
        other = current if current is not None and current.get("chat_id") != chat_id else None
    if cfg.paused:
        head = "🔴 Offline" + (f": {cfg.note}" if cfg.note else ": the owner is using the PC")
    elif act:
        head = act
    elif pos is not None:
        head = "⏳ In line: " + ("next" if pos == 0 else ordinal(pos + 1)) + (", others are being answered")
    elif server_up is False:
        head = "😴 Asleep: wakes on your next message (~1 min)"
    elif other is not None:
        head = "🟡 Busy: " + ("Claude Code is using the model" if other.get("api") else "answering someone else") \
               + ", yours would wait"
    else:
        head = "🟢 Ready"
    return f"{head} · {context_line(chat_id)}"


def load_pins():
    try:
        pins.update({int(k): v for k, v in json.loads(PINS_FILE.read_text(encoding="utf-8")).items()})
    except (OSError, ValueError):
        pass


def save_pins():
    CHATS.mkdir(exist_ok=True)
    PINS_FILE.write_text(json.dumps({str(k): v for k, v in pins.items() if v}), encoding="utf-8")


def want_pin(chat_id, fresh=False):
    """Every allowed chat gets a pinned status line; fresh (/pin) posts a new one."""
    with status_lock:
        if fresh or chat_id not in pins:
            pins[chat_id] = None
            pin_shown.pop(chat_id, None)
    status_wake.set()


def push_status(chat_id):
    text = pin_text(chat_id)
    last, at = pin_shown.get(chat_id, ("", 0.0))
    mid = pins.get(chat_id)
    if mid and (text == last or time.time() - at < STATUS_EVERY):
        return
    if mid:
        try:
            tg("editMessageText", chat_id=chat_id, message_id=mid, text=text)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            if "not modified" not in body:
                if e.code == 429:
                    return
                pins[chat_id] = None                # deleted or too old to edit: a new one next round
                return
        except (urllib.error.URLError, OSError, ValueError):
            return
    else:
        r = quiet("sendMessage", chat_id=chat_id, text=text, disable_notification=True)
        if not r:
            return
        pins[chat_id] = r["message_id"]
        quiet("pinChatMessage", chat_id=chat_id, message_id=r["message_id"], disable_notification=True)
        save_pins()
    pin_shown[chat_id] = (text, time.time())


def status_loop():
    global server_up
    checked = 0.0
    while True:
        status_wake.wait(2)
        status_wake.clear()
        if time.time() - checked > 15:
            server_up, checked = healthy(), time.time()
        with status_lock:
            chats = list(pins)
        for chat_id in chats:
            if cfg.role(chat_id) is None:           # access removed: leave their chat alone
                continue
            try:
                push_status(chat_id)
            except Exception as e:                  # noqa: BLE001 - the status line must never stop the bot
                log("status-error", err=type(e).__name__)


# ---------- conversations (saved in chats\<chat id>.json) ----------
sessions = {}
sessions_lock = threading.Lock()


def session(chat_id, name):
    with sessions_lock:
        s = sessions.get(chat_id)
        if s is None:
            f = CHATS / f"{chat_id}.json"
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                s = {"messages": [{"role": "system", "content": SYSTEM.format(name=name)}]}
            if not s.get("think_chosen"):           # nobody picked with /think: the default (on) applies
                s["think"] = THINK_DEFAULT
            if s.get("failed") is None:
                s.pop("failed", None)
            sessions[chat_id] = s
        return s


def without_images(msgs):
    out = []
    for m in msgs:
        c = m["content"]
        if isinstance(c, list):
            text = "\n".join(p["text"] for p in c if p.get("type") == "text")
            n = sum(1 for p in c if p.get("type") == "image_url")
            c = f"[{n} photo(s) shared here]\n" + text
        out.append({"role": m["role"], "content": c})
    return out


save_lock = threading.Lock()                        # answers now save mid-turn while commands may save too


def save_session(chat_id):
    s = sessions.get(chat_id)
    if s is None:
        return
    CHATS.mkdir(exist_ok=True)
    with save_lock:
        tmp = CHATS / f"{chat_id}.tmp"
        tmp.write_text(json.dumps({"messages": without_images(s["messages"]), "think": s["think"],
                                   "think_chosen": s.get("think_chosen", False),
                                   "compacted": s.get("compacted", 0), "mode": s.get("mode"),
                                   "actions": s.get("actions", []), "project": s.get("project"),
                                   "taint_next": s.get("taint_next", False),
                                   "last_actions": s.get("last_actions", []),
                                   "failed": (without_images([{"role": "user", "content": s["failed"]}])[0]["content"]
                                              if s.get("failed") is not None else None),
                                   "inflight": s.get("inflight")}, ensure_ascii=False),
                       encoding="utf-8")
        replace_file(tmp, CHATS / f"{chat_id}.json")


# ---------- answers cut off by a restart ----------
# While an answer runs, the chat file says so ("inflight": its Telegram message, the steps done so far, the step
# running now), saved before and after every tool step. A normal end clears it. If the PC restarts (Windows
# Update) or the bot is killed, it stays, and the next start finds it: the frozen message is edited to say what
# happened, and the model is told which steps already ran, so "carry on" continues instead of starting over.
def begin_inflight(turn, live):
    s = session(turn["chat_id"], turn["name"])
    now = time.time()
    s["inflight"] = {"since": now, "last": now, "msg_ids": live.msg_ids, "actions": [], "running": None}
    work_file(turn["chat_id"]).unlink(missing_ok=True)
    save_session(turn["chat_id"])


# The answer in progress, in full: one line per tool step with its arguments and whole result, written as it
# happens. The saved conversation leaves tool steps out, so this is the only copy outside memory. It becomes the
# model's note after a restart, and the auto-save (a checkpoint without asking the model, so instant and
# complete) each time a job steps aside for someone. Typed text is left out: it can be a password.
WEB_MARK = "<!-- read web text -->"                 # text from outside is in here: the PC modes' guard stays on
STEPS_MARK = "<!-- steps kept -->"                  # file contents / command output are in here: the leak guard too
WORK_CHARS = 120_000                                # newest steps in full up to this; older ones one line each


def work_file(chat_id):
    return WORK / f"{chat_id}.jsonl"


def note_step(turn, name, args, result, said=""):
    args, typed = dict(args), turn.setdefault("typed", set())
    if name.startswith("browser_"):
        if args.get("text"):
            typed.add(str(args["text"])); args["text"] = "(typed text not kept)"
        result = result.split("\nElements (use the number", 1)[0]   # shows what's in the fields
        for x in sorted(typed, key=len, reverse=True):
            if len(x) > 2:
                result = result.replace(x, "(typed text)")
    try:
        WORK.mkdir(parents=True, exist_ok=True)
        with open(work_file(turn["chat_id"]), "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.strftime("%H:%M"), "name": name, "args": args, "result": result,
                                "said": said, "line": toolbox._action(name, args, result)}, ensure_ascii=False) + "\n")
    except OSError as e:                            # a full disk must not end the answer
        log("save-failed", chat=turn["chat_id"], err=type(e).__name__)


def transcript(chat_id):
    """(text of the steps so far, how many)."""
    steps = []
    try:
        with open(work_file(chat_id), encoding="utf-8") as f:
            for line in f:
                try:
                    steps.append(json.loads(line))
                except ValueError:                  # cut by the crash itself
                    pass
    except OSError:
        return "", 0
    full, room = [], WORK_CHARS
    for e in reversed(steps):
        text = ((e["said"].strip() + "\n") if e.get("said", "").strip() else "") + \
            f"[{e['at']}] {e['name']} {json.dumps(e['args'], ensure_ascii=False)}\nResult:\n{e['result']}"
        if len(text) > room:
            if full:
                break
            text = text[:room] + "\n… (cut)"       # one giant newest step: its start is better than nothing
        full.append(text); room -= len(text)
    old = [e["line"] for e in steps[:len(steps) - len(full)]]
    return (("Older steps, one line each:\n" + "\n".join(old) + "\n\n" if old else "") +
            "\n\n".join(reversed(full))), len(steps)


def has_mark(msgs, mark):
    return any(isinstance(m["content"], str) and mark in m["content"] for m in msgs)


def autosave(chat_id):
    """Checkpoint of the running job from the bot's own record. Returns the number of steps saved (0: none)."""
    s = sessions.get(chat_id)
    steps, n = transcript(chat_id)
    if not s or not n:
        return 0
    fl, room, talk = s.get("inflight") or {}, 30_000, []
    for m in reversed(without_images(s["messages"][1:])):     # the request, and what led up to it
        if len(m["content"]) > room:
            talk.append(f"{m['role']}: …{m['content'][-room:]}"); break
        talk.append(f"{m['role']}: {m['content']}"); room -= len(m["content"])
    web_text = fl.get("tainted", True) or has_mark(s["messages"], WEB_MARK)
    title = "Auto-save: " + (s.get("project") or time.strftime("job of %d %b %H:%M", time.localtime(fl.get("since"))))
    running = f"Not finished when saved: {fl['running']}\n" if fl.get("running") else ""
    try:
        d = CHECKPOINTS / str(chat_id)
        d.mkdir(parents=True, exist_ok=True)
        tmp = d / "autosave.tmp"
        tmp.write_text(f"# {title}\nSaved {time.strftime('%Y-%m-%d %H:%M')} by the bot, in the middle of the job.\n\n"
                       f"Next: go on after the last of the {n} steps below; check the files first.\n{running}"
                       "Open questions: none noted\n\nThe conversation:\n" + "\n\n".join(reversed(talk)) +
                       f"\n\nSteps done in the last answer, with results:\n{steps}\n\n{STEPS_MARK}\n" +
                       (WEB_MARK + "\n" if web_text else ""), encoding="utf-8")
        replace_file(tmp, d / "autosave.md")
    except OSError as e:
        log("save-failed", chat=chat_id, err=type(e).__name__)
        return 0
    log("autosave", chat=chat_id, steps=n)
    return n


def note_progress(chat_id, actions, running=None, tainted=False):
    s = sessions.get(chat_id)
    f = s and s.get("inflight")
    if not f:
        return
    f.update(actions=actions, running=running, tainted=tainted, last=time.time())
    try:
        save_session(chat_id)
    except OSError as e:                            # a full disk must not end the answer
        log("save-failed", chat=chat_id, err=type(e).__name__)


def inflight_moved(chat_id):
    s = sessions.get(chat_id)
    f = s and s.get("inflight")
    if f:
        f["last"] = time.time()
        try:
            save_session(chat_id)
        except OSError as e:
            log("save-failed", chat=chat_id, err=type(e).__name__)


def end_inflight(chat_id):
    s = sessions.get(chat_id)
    if s and s.pop("inflight", None) is not None:
        save_session(chat_id)
    work_file(chat_id).unlink(missing_ok=True)


def boot_time():
    try:
        import ctypes
        k = ctypes.windll.kernel32
        k.GetTickCount64.restype = ctypes.c_ulonglong
        return time.time() - k.GetTickCount64() / 1000
    except (ImportError, AttributeError, OSError):
        return 0.0


def recover_cut_off(running):
    """Answers the restart ended. running: their records from the saved line, by chat. A question with no steps
    done yet is simply answered again; a job is not (its last step may have half run): the person says when.
    Returns the chats that are dealt with here; the others' questions go back in line."""
    booted, handled = boot_time(), set()
    for f in sorted(CHATS.glob("*.json")):
        if not re.fullmatch(r"-?\d+", f.stem):
            continue
        try:
            fl = json.loads(f.read_text(encoding="utf-8")).get("inflight")
        except (OSError, ValueError, AttributeError):
            continue
        if not fl:
            continue
        chat_id = int(f.stem)
        s = session(chat_id, "there")
        last = fl.get("last") or fl.get("since") or f.stat().st_mtime
        when = time.strftime("%H:%M", time.localtime(last))
        why = "the PC restarted" if booted > last else "the assistant's program restarted"
        msgs, rec = s["messages"], running.get(chat_id)
        steps, n = transcript(chat_id)
        asked = len(msgs) > 1 and msgs[-1]["role"] == "user"   # else it stopped before the question was saved
        resend = None
        if fl.get("answered"):                      # finished and saved, maybe not shown: show it
            text, resend = f"⚠️ At {when} {why} while I was sending this. Here is the answer:", msgs[-1]["content"]
        elif n or fl.get("running"):
            saved = autosave(chat_id)
            msgs.append({"role": "assistant", "content":
                         f"(This answer was cut off at about {when}: {why}.\n" +
                         (f"The {n} steps I had done, with their results:\n\n{steps}\n\n" if n else "") +
                         (f"When it stopped I was running: {fl['running']} (its result is unknown).\n"
                          if fl.get("running") else "") +
                         "Nothing after that ran. Before continuing, check the current state of the files "
                         f"instead of assuming.)\n{STEPS_MARK}" + ("\n" + WEB_MARK if fl.get("tainted", True) else "")})
            s["actions"] = (s.get("actions", []) + (fl.get("actions") or []))[-ACTIONS_KEPT:]
            text = (f"⚠️ Cut off at about {when}: {why}. " +
                    (f"All {n} steps I'd done are saved, with their results. " if n else "") +
                    "Send a message (e.g. \"carry on\") and I'll continue from there." +
                    ("\n(Also under /resume as an auto-save, if you start something else first.)" if saved else ""))
        else:
            if asked:                               # it's asked again below, or by the person
                msgs.pop()
            if rec and can_retry(rec):
                text = f"⚠️ Cut off at about {when}: {why}. I'm answering it again now."
            else:
                text = f"⚠️ Cut off at about {when}: {why}. Please send your message again."
        if resend or n or fl.get("running") or not (rec and can_retry(rec)):
            handled.add(chat_id)
        s.pop("inflight", None)
        save_session(chat_id)
        work_file(chat_id).unlink(missing_ok=True)
        ids = fl.get("msg_ids") or []
        # Editing without reply_markup also removes the dead Stop / Pause buttons.
        if not (ids and quiet("editMessageText", chat_id=chat_id, message_id=ids[-1], text=text)):
            send(chat_id, text)
        if resend:
            send(chat_id, resend)
        log("cut-off", chat=chat_id, steps=n, asked=asked, again=chat_id not in handled, why=json.dumps(why))
    return handled


# ---------- the line survives a restart ----------
# line.json is rewritten whenever someone joins, starts or finishes. Claude Code's requests aren't in it: the
# program that asked is waiting on a connection that died with the bot, and asks again itself.
LINE_HOURS = 24                                     # older questions aren't answered out of the blue
line_file_lock = threading.Lock()                   # taken before line_lock, never while holding it


def can_retry(rec):
    return not rec.get("cancel") and rec.get("tries", 0) < 2   # a question that takes the bot down isn't retried forever


def save_line():
    with line_file_lock:
        with line_lock:
            out, seen = [], set()
            for t, running in [(t, True) for t in aside + [current]] + [(t, False) for t in waiting]:
                if t is None or t.get("api") or t.get("answered") or id(t) in seen:
                    continue
                seen.add(id(t))
                out.append({**{k: t.get(k) for k in ("chat_id", "uid", "name", "owner", "kind", "status_id",
                                                     "queued", "cancel")},
                            "parts": list(t["parts"]), "tries": t.get("tries", 0), "running": running})
        try:
            CHATS.mkdir(exist_ok=True)
            tmp = LINE_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
            replace_file(tmp, LINE_FILE)
        except OSError as e:
            log("save-failed", chat="line", err=type(e).__name__)


def recover_after_restart():
    """Before the worker starts: settle what was cut off, put everyone else back in line in the same order."""
    try:
        line = json.loads(LINE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        line = []
    handled = recover_cut_off({r["chat_id"]: r for r in line if r["running"]})
    back, old = [], []
    for r in line:
        if cfg.role(r["uid"]) is None or (r["running"] and (r["chat_id"] in handled or not can_retry(r))):
            continue
        if time.time() - (r.get("queued") or 0) > LINE_HOURS * 3600:
            old.append(r); continue
        # Someone whose answer is redone and who had a next message waiting keeps two turns, in order.
        back.append({"chat_id": r["chat_id"], "uid": r["uid"], "name": r["name"], "owner": r["owner"],
                     "parts": r["parts"], "kind": r.get("kind") or "message", "queued": r["queued"],
                     "status_id": None if r["running"] else r.get("status_id"), "status_text": "", "cancel": False,
                     "started": 0.0, "live": None, "tries": r.get("tries", 0) + bool(r["running"])})
    with line_lock:
        waiting[:0] = back
        line_lock.notify()
    save_line()
    for r in old:
        if r.get("status_id"):
            quiet("deleteMessage", chat_id=r["chat_id"], message_id=r["status_id"])
        send(r["chat_id"], "I was off for more than a day and didn't get to your last message. Send it again if you still need it.")
    if back or old:
        log("line-restored", questions=len(back), too_old=len(old))


def new_conversation(chat_id, name):
    with sessions_lock:
        old = sessions.get(chat_id, {})
        think, chosen = old.get("think", THINK_DEFAULT), old.get("think_chosen", False)
        sessions[chat_id] = {"messages": [{"role": "system", "content": SYSTEM.format(name=name)}], "think": think,
                             "think_chosen": chosen,
                             "compacted": 0, "mode": None,   # PC mode: asked again (super admins), safe until then
                             "actions": [], "project": None, "taint_next": False}
    save_session(chat_id)


def tidy(msgs, limit=HISTORY_CHARS):
    """Keep only the newest photos as images (older ones become a note), drop the oldest turns past `limit`."""
    msgs[:] = msgs[:1] + without_images(msgs[1:])
    size = lambda m: len(m["content"]) if isinstance(m["content"], str) else 3000  # noqa: E731
    while len(msgs) > 2 and sum(map(size, msgs)) > limit:
        del msgs[1]
        while len(msgs) > 2 and msgs[1]["role"] != "user":
            del msgs[1]


def chars(msgs):
    """Size of messages in characters; a photo counts as 3000."""
    def one(c):
        if isinstance(c, str):
            return len(c)
        return sum(len(p.get("text", "")) if p.get("type") == "text" else 3000 for p in c)
    return sum(one(m["content"]) for m in msgs)


def compact(turn, s, force=False):
    """Auto-compaction: summarize older turns into the system message, keep the newest word for word.

    Runs right after an answer, inside the same turn: the server still holds this conversation in its
    prompt cache, so only the short instruction is new and the summary costs ~10-30 s of writing.
    If anything fails, nothing changes (the HISTORY_CHARS cap stays as the fallback)."""
    msgs = s["messages"]
    if (not force and chars(msgs[1:]) <= COMPACT_AT) or cfg.paused:
        return False
    keep_recent = MANUAL_KEEP if force else KEEP_RECENT   # /compact: the user wants the room back
    keep = len(msgs)                     # index of the first message kept word for word
    while keep > 1 and chars(msgs[keep - 2:]) <= keep_recent:
        keep -= 2                        # whole exchanges (user + assistant)
    if keep == len(msgs) and chars(msgs[-2:]) <= HISTORY_CHARS:
        keep -= 2                        # always keep the last exchange, unless the cap would drop it anyway
    while keep < len(msgs) and msgs[keep]["role"] != "user":
        keep += 1
    if keep <= 1:
        return False
    activity(turn["chat_id"], "🗜 Compacting: summarizing older messages")
    body = {"messages": msgs + [{"role": "user", "content": SUMMARIZE}], "stream": False,
            # No thinking, even in thinking chats. The template writes the setting into the first line, so this
            # misses the prompt cache there and re-reads the chat (~30 s for 68k chars), but thinking first took
            # 128 s in the same test.
            "max_tokens": SUMMARY_TOKENS, "temperature": 0.3, "chat_template_kwargs": {"enable_thinking": False}}
    req = urllib.request.Request(LLM + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t0, before = time.time(), chars(msgs[1:])
    touch()
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            d = json.load(r)
        record_usage(turn["uid"], turn["name"], d)  # compaction is this person's conversation: theirs too
        summary = d["choices"][0]["message"]["content"].strip()
    except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError, http.client.HTTPException) as e:
        log("compact-failed", chat=turn["chat_id"], err=type(e).__name__)
        return False
    if not summary or turn["cancel"] or cfg.paused:
        return False
    system = {"role": "system", "content": SYSTEM.format(name=turn["name"]) + SUMMARY_HEAD + summary}
    s["messages"] = [system] + msgs[keep:]
    s["compacted"] = s.get("compacted", 0) + 1
    save_session(turn["chat_id"])
    log("compacted", chat=turn["chat_id"], before=before, after=chars(s["messages"][1:]),
        kept=len(msgs) - keep, seconds=round(time.time() - t0), manual=force)
    return True


# ---------- token use and /leaderboard ----------
# One line per model request in chats\usage.jsonl: who, when, tokens newly read, reused from the cache, written.
# The board ranks by read + written: that is the model's work. Cached tokens are reused almost free (a long
# conversation would otherwise "use" its whole length again on every tool step). Lines past 8 days are pruned.
USAGE_FILE = CHATS / "usage.jsonl"
USAGE_DAYS = 7
usage_lock = threading.Lock()
usage_pruned = 0.0
MEDALS = ("🥇", "🥈", "🥉")


def record_usage(uid, name, info):
    """`info`: a response, or a stream's last chunk, carrying llama-server's timings (or OpenAI-style usage)."""
    global usage_pruned
    t, u = info.get("timings") or {}, info.get("usage") or {}
    if "prompt_n" in t:
        read, cached, wrote = t.get("prompt_n", 0), t.get("cache_n", 0), t.get("predicted_n", 0)
    else:
        cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        read, wrote = u.get("prompt_tokens", 0) - cached, u.get("completion_tokens", 0)
    if not (read or wrote):
        return
    entry = json.dumps({"t": int(time.time()), "uid": uid, "name": name, "read": max(0, read),
                        "cached": cached, "wrote": wrote}, ensure_ascii=False)
    with usage_lock:
        try:
            CHATS.mkdir(exist_ok=True)
            with open(USAGE_FILE, "a", encoding="utf-8") as f:
                f.write(entry + "\n")
            if today_use["day"] == time.strftime("%Y-%m-%d"):   # keep today's counts current for the limits
                today_use["by"][uid] = today_use["by"].get(uid, 0) + max(0, read) + wrote
            if time.time() - usage_pruned > 86400:  # once a day (and at the first request after a start)
                usage_pruned = time.time()
                keep = [e for e in _usage_lines() if e["t"] > time.time() - (USAGE_DAYS + 1) * 86400]
                tmp = USAGE_FILE.with_suffix(".tmp")
                tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in keep), encoding="utf-8")
                replace_file(tmp, USAGE_FILE)
        except OSError as e:
            log("usage-failed", err=type(e).__name__)


def _usage_lines():
    out = []
    try:
        with open(USAGE_FILE, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except ValueError:                  # a line cut by a crash: skip it
                    pass
    except OSError:
        pass
    return out


def tokens_text(n):
    return (f"{n / 1e6:.2f}M" if n >= 1_000_000 else f"{n / 1e3:.0f}k" if n >= 10_000
            else f"{n / 1e3:.1f}k" if n >= 1000 else str(n))


# ---------- daily token limits (/limits, /limit) ----------
# Per role and per person, in config.json; the owner is never limited. Counted like /leaderboard (read new +
# written), per calendar day on the PC's clock. Admins and above set them, for roles and people below their own.
# Over the limit: new messages are refused right away; a tool job pauses at its next step with a checkpoint.
ROLE_WORDS = {"standard": "standard", "standards": "standard", "user": "standard", "users": "standard",
              "admin": "admin", "admins": "admin", "superadmin": "superadmin", "superadmins": "superadmin",
              "super": "superadmin", "super admin": "superadmin", "super admins": "superadmin"}
NO_LIMIT = ("off", "none", "unlimited", "no", "default")
LIMIT_USE = ("Use /limit <role or person> <tokens>, e.g. /limit standard 300k, /limit admin 1M, /limit Sam 500k. "
             "/limit Sam unlimited lifts one person's limit; /limit Sam off puts them back on their role's; "
             "/limit standard off removes a role's limit. /limits shows them all.")
today_use = {"day": None, "by": {}}                 # tokens used today per person (from usage.jsonl, kept current)


def used_today(uid):
    day = time.strftime("%Y-%m-%d")
    with usage_lock:
        if today_use["day"] != day:                 # first call, or a new day: count from the file
            midnight, by = time.mktime(time.strptime(day, "%Y-%m-%d")), {}
            for e in _usage_lines():
                u = e.get("uid")
                if e.get("t", 0) >= midnight and isinstance(u, (int, str)):
                    by[u] = by.get(u, 0) + e.get("read", 0) + e.get("wrote", 0)
            today_use.update(day=day, by=by)
        return today_use["by"].get(uid, 0)


def over_limit(uid):
    lim = cfg.limit_for(uid)
    return lim is not None and used_today(uid) >= lim


def until_midnight():
    t = time.localtime()
    h, m = divmod((86400 - (t.tm_hour * 3600 + t.tm_min * 60 + t.tm_sec) + 59) // 60, 60)
    return f"{h} h {m} min" if h else f"{m} min"


def limit_status(uid):
    return f"{tokens_text(used_today(uid))} of {tokens_text(cfg.limit_for(uid) or 0)} tokens today"


def limit_reached_text(uid):
    return (f"⏳ You've reached your daily limit: {limit_status(uid)}. It resets at midnight (in {until_midnight()}); "
            "an admin can raise it. /limits shows your use.")


def parse_tokens(text):
    """300k, 1.5M, 1,5M, 300000, 300,000 -> tokens; None if it isn't an amount."""
    t = text.strip().lower().replace("_", "")
    if re.fullmatch(r"\d{1,3}(,\d{3})+", t):
        t = t.replace(",", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([km]?)", t.replace(",", "."))
    return int(float(m.group(1)) * {"": 1, "k": 1e3, "m": 1e6}[m.group(2)]) if m else None


def find_person(who):
    """(uid, None) for someone with access, by Telegram ID or name (exact, else the one name starting so)."""
    w = who.strip().lstrip("@").lower()
    if re.fullmatch(r"-?\d{5,15}", w):
        k = int(w)
        return (k, None) if k in cfg.users or k in cfg.owners else (None, f"Nobody with the ID {k} has access.")
    for match in (lambda v: v == w, lambda v: v.startswith(w)):
        hits = [k for k, v in cfg.users.items() if match(str(v).lower())]
        if len(hits) == 1:
            return hits[0], None
        if hits:
            return None, f"Several people match “{who}”: use their Telegram ID (/users shows it)."
    return None, f"I don't know who “{who}” is. Use a name from /limits or their Telegram ID."


def limits_text(viewer):
    used, lim, r = used_today(viewer), cfg.limit_for(viewer), cfg.rank(viewer)
    head = f"📊 Your tokens today: {tokens_text(used)}"
    if viewer in cfg.owners:
        head += ". The owner has no limit."
    elif lim is None:
        head += ". You have no daily limit."
    else:
        head += (f" of your {tokens_text(lim)} daily limit ({min(100, round(used * 100 / lim))}%). "
                 f"It resets at midnight, in {until_midnight()}.")
    lines = [head]
    if r >= 2:
        lines.append("\nDaily limit per person, by role:")
        lines += [f"• {ROLE_PLURAL[x]}: {tokens_text(cfg.limits[x]) if x in cfg.limits else 'no limit'}" for x in RANKS]
        lines.append("• The owner: never limited")
        below = sorted((k for k in cfg.users if cfg.rank(k) < r), key=lambda k: -used_today(k))
        if below:
            lines.append("\nToday:")
            for k in below:
                lk, own = cfg.limit_for(k), " (own limit)" if k in cfg.user_limits else ""
                lines.append(f"• {cfg.users[k]}: {tokens_text(used_today(k))}" +
                             (f" of {tokens_text(lk)}{own}" if lk else f", no limit{own}"))
        lines.append("\nChange: /limit <role or person> <tokens>, e.g. /limit standard 300k or /limit Sam 1M. "
                     "/limit Sam unlimited lifts one person's limit; /limit Sam off puts them back on their role's. "
                     f"You can set {', '.join(ROLE_PLURAL[x] for x in RANKS if RANKS[x] < r)} and the people in them.")
    lines.append("\nCounted like /leaderboard: what the model read new plus what it wrote.")
    return "\n".join(lines)


def set_limit(by, arg):
    """/limit <role or person> <tokens | off | unlimited>, for admins and above: only below their own rank."""
    parts, r = arg.split(), cfg.rank(by)
    if len(parts) < 2:
        return LIMIT_USE
    word, who = parts[-1].lower(), " ".join(parts[:-1])
    n = None if word in NO_LIMIT else parse_tokens(word)
    if n is None and word not in NO_LIMIT:
        return LIMIT_USE
    if n is not None and n < 1000:
        return "A limit must be at least 1k tokens (one short answer uses more). To keep someone out, use /users."
    role = ROLE_WORDS.get(who.lower())
    if role:
        if RANKS[role] >= r:
            return ("You can set limits only for roles below yours: " +
                    ", ".join(ROLE_PLURAL[x] for x in RANKS if RANKS[x] < r) + ".")
        if n is None:
            cfg.limits.pop(role, None)
        else:
            cfg.limits[role] = n
        cfg.save()
        log("limit", by=by, role=role, tokens=n)
        own = sum(1 for k in cfg.user_limits if k in cfg.users and k not in cfg.owners and cfg.tool_role(k) == role)
        return (f"✅ {ROLE_PLURAL[role]}: " + (f"{tokens_text(n)} tokens a day each." if n else "no daily limit now.") +
                (f" ({own} of them have their own limit, which stays.)" if own else ""))
    target, err = find_person(who)
    if err:
        return err
    if target in cfg.owners:
        return "The owner is never limited."
    if cfg.rank(target) >= r:
        return "You can set limits only for people whose role is below yours."
    nm, back = cfg.users.get(target) or str(target), word in ("off", "default")
    if back:
        cfg.user_limits.pop(target, None)
    else:
        cfg.user_limits[target] = n                 # None: no limit for them, whatever their role's
    cfg.save()
    log("limit", by=by, uid=target, tokens="role" if back else n)
    if back:
        lim = cfg.limit_for(target)
        return (f"✅ {nm} is back on the {ROLE_PLURAL[cfg.tool_role(target)]} limit: " +
                (f"{tokens_text(lim)} a day." if lim else "no limit."))
    return f"✅ {nm}: " + (f"{tokens_text(n)} tokens a day (their own limit)." if n else
                          "no daily limit now (whatever their role's).")


def leaderboard_text(viewer):
    since = time.time() - USAGE_DAYS * 86400
    with usage_lock:
        entries = [e for e in _usage_lines() if e.get("t", 0) >= since
                   and not str(e.get("uid")).startswith("api:")]   # people only: Claude Code is logged, not shown
    board = {}
    for e in entries:                               # oldest first: the newest name wins
        b = board.setdefault(e["uid"], {"read": 0, "wrote": 0, "n": 0, "name": ""})
        b["read"] += e.get("read", 0); b["wrote"] += e.get("wrote", 0); b["n"] += 1
        b["name"] = e.get("name") or b["name"]
    if not board:
        return "🏆 Leaderboard, last 7 days\n\nNobody has used the assistant in the last 7 days yet."
    rows = sorted(board.items(), key=lambda kv: kv[1]["read"] + kv[1]["wrote"], reverse=True)
    lines, total = [], sum(b["read"] + b["wrote"] for b in board.values())
    for i, (uid, b) in enumerate(rows):
        who = b["name"] or (cfg.users.get(uid) if isinstance(uid, int) else None) or "Someone"
        place = MEDALS[i] if i < len(MEDALS) else f"{i + 1}."
        lines.append(f"{place} {who}: {tokens_text(b['read'] + b['wrote'])}"
                     f" (read {tokens_text(b['read'])}, wrote {tokens_text(b['wrote'])})"
                     + ("  ← you" if uid == viewer else ""))
    mine = [i for i, (uid, _) in enumerate(rows) if uid == viewer]
    you = (f"You're #{mine[0] + 1} of {len(rows)}." if mine else "You haven't used it in the last 7 days.")
    return ("🏆 Leaderboard: tokens used, last 7 days\n\n" + "\n".join(lines) +
            f"\n\nTotal: {tokens_text(total)}. {you}\n"
            "Counts what the model read new plus what it wrote. Reused conversation (the cache) isn't counted, so a "
            "long chat isn't charged again on every message.")


# ---------- the line: one answer at a time, one turn per chat ----------
line_lock = threading.Condition()
waiting = []                                        # turns not started yet, in order
current = None                                      # the turn being answered
aside = []                                          # long turns that stepped aside for `current` (see let_others_in)
avg_seconds = 40.0                                  # running average answer time, for wait estimates


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def wait_text(i):
    """Status line for the turn at index i of `waiting`."""
    ahead = 0.0
    if current is not None:
        ahead += max(10.0, avg_seconds - (time.time() - current["started"]))
        if current.get("tools") and not waiting[i].get("api") and waiting[i]["chat_id"] != current["chat_id"]:
            ahead = max(ahead, break_due(current) - time.time())   # a long job: it lets people in by then
    ahead += i * avg_seconds
    eta = "under a minute" if ahead < 50 else f"about {max(1, round(ahead / 60))} min"
    place = "Next in line" if i == 0 else f"{ordinal(i + 1)} in line"
    extra = waiting[i]["parts"]
    combined = f" ({len(extra)} messages, answered together)" if len(extra) > 1 else ""
    return f"⏳ {place}, {eta}{combined}. Others are using the assistant right now."


def refresh_waiting():
    """Edit each waiting person's status line if their place or estimate changed."""
    with line_lock:
        items = [(t, wait_text(i)) for i, t in enumerate(waiting)]
    for t, text in items:
        if t["status_id"] and text != t["status_text"]:
            quiet("editMessageText", chat_id=t["chat_id"], message_id=t["status_id"], text=text)
            t["status_text"] = text


# ---------- reminders and scheduled tasks (/remind, /schedule, /reminders; the model's schedule tool) ----------
# Kept in chats\schedule.json (so in the nightly backup). A reminder sends its text back at the time; a task is
# asked then, as that person's message (their limits and /off apply). The model sets reminders freely; a task it
# wants to set always asks Run / Cancel first: a page it read could otherwise plant a job that runs later, in a
# conversation that never saw that page.
SCHEDULE_MAX = 20                                   # per chat
LATE_TASK = 3600                                    # a task missed by more than this (PC off) is skipped, not run late
REMIND_USE = ("Use /remind <when> <text>, e.g. /remind 18:30 call mom, /remind in 2h check the oven, /remind "
              "tomorrow 9:00 dentist, /remind weekdays 8:00 standup, /remind every mon 9:00 bins out. "
              "/reminders lists yours. Or just ask me: “remind me in 2 hours to …”.")
SCHEDULE_USE = ("Use /schedule <when> <question>: I answer it then, as if you sent it. E.g. /schedule daily 7:30 "
                "what's the weather in Paris today?, /schedule fri 17:00 summarize this week's tech news. "
                "/reminders lists them.")
sched_lock = threading.RLock()
schedules = None                                    # loaded at first use


def schedule_file():
    return CHATS / "schedule.json"                  # follows CHATS, so tests that move CHATS move this too


def _schedules():
    global schedules
    with sched_lock:
        if schedules is None:
            try:
                schedules = [e for e in json.loads(schedule_file().read_text(encoding="utf-8"))
                             if isinstance(e, dict) and {"id", "chat", "uid", "next", "text", "kind"} <= e.keys()]
            except (OSError, ValueError):
                schedules = []
        return schedules


def save_schedules():
    with sched_lock:
        CHATS.mkdir(exist_ok=True)
        tmp = schedule_file().with_suffix(".tmp")
        tmp.write_text(json.dumps(_schedules(), ensure_ascii=False, indent=1), encoding="utf-8")
        replace_file(tmp, schedule_file())


def add_schedule(chat_id, uid, name, when, text, task):
    """-> (the new entry, None) or (None, why not)."""
    try:
        e = schedtime.parse(when)
    except ValueError as err:
        return None, str(err)
    if not text.strip():
        return None, "Add what it's for, e.g. /remind 18:30 call mom."
    with sched_lock:
        lst = _schedules()
        if sum(x["chat"] == chat_id for x in lst) >= SCHEDULE_MAX:
            return None, f"You have {SCHEDULE_MAX} already: /reminders lists them, with ✖ to delete some."
        e.update(id=max([x["id"] for x in lst] + [0]) + 1, chat=chat_id, uid=uid, name=name,
                 text=text.strip()[:2000], kind="task" if task else "reminder", created=int(time.time()))
        lst.append(e)
        save_schedules()
    log("schedule", chat=chat_id, kind=e["kind"], repeat=e.get("repeat") or "once")
    return e, None


def schedule_done_text(e):
    if e["kind"] == "task":
        return (f"✅ Scheduled task, {schedtime.describe(e)}: I'll answer this then, as if you sent it:\n"
                f"“{e['text'][:300]}”\n/reminders lists them.")
    return f"✅ Reminder, {schedtime.describe(e)}: “{e['text'][:300]}”\n/reminders lists them."


def schedule_from_model(turn, ask, when, text, task):
    """The schedule tool. A task always asks the person first (see above)."""
    if task:
        try:
            desc = schedtime.describe(schedtime.parse(when))
        except ValueError as err:
            return str(err)
        if ask("schedule", f"{desc}:\n{text.strip()[:1500]}") is not True:
            return "Not scheduled: they tapped Cancel or didn't answer."
    e, err = add_schedule(turn["chat_id"], turn["uid"], turn["name"], when, text, task)
    if err:
        return err
    return (f"Scheduled ({e['kind']} #{e['id']}): {schedtime.describe(e)}. They see and delete it with /reminders. "
            "Tell them in a few words.")


def delete_schedule(chat_id, sid):
    with sched_lock:
        lst = _schedules()
        keep = [e for e in lst if not (str(e["id"]) == sid and e["chat"] == chat_id)]
        if len(keep) == len(lst):
            return False
        lst[:] = keep
        save_schedules()
    log("unschedule", chat=chat_id)
    return True


def schedules_view(chat_id):
    mine = sorted((e for e in _schedules() if e["chat"] == chat_id), key=lambda e: e["next"])
    if not mine:
        return ("⏰ No reminders or scheduled tasks. Set one with /remind <when> <text>, e.g. /remind 18:30 call mom, "
                "or just ask me: “remind me in 2 hours to check the oven”.", None)
    lines = [f"{i}. {schedtime.describe(e)}{' (task)' if e['kind'] == 'task' else ''}: {e['text'][:150]}" +
             (f" (next: {schedtime.when_text(e['next'])})" if e.get("repeat") else "") for i, e in enumerate(mine, 1)]
    rows = [[{"text": f"✖ {i + 1}", "callback_data": f"unsched:{e['id']}"} for i, e in list(enumerate(mine))[j:j + 5]]
            for j in range(0, len(mine), 5)]
    return ("⏰ Your reminders and scheduled tasks:\n" + "\n".join(lines) + "\n\nTap ✖ and its number to delete one.",
            {"inline_keyboard": rows})


def run_schedules(now=None):
    """From the ticker: send due reminders, ask due tasks; repeating ones move on to their next time."""
    now = time.time() if now is None else now
    with sched_lock:
        lst = _schedules()
        due = [dict(e) for e in lst if e["next"] <= now]
        if not due:
            return
        for e in lst:
            if e["next"] <= now and e.get("repeat"):
                e["next"] = schedtime.advance(e, now)
        lst[:] = [e for e in lst if e["next"] > now]
        save_schedules()
    for e in due:
        late = now - e["next"]
        if cfg.role(e["uid"]) is None:              # their access was removed meanwhile
            continue
        if e["kind"] == "reminder":
            send(e["chat"], f"⏰ {e['text']}" + (f"\n(Late: it was due {schedtime.when_text(e['next'], now)}, while the "
                                                  "PC was off.)" if late > 300 else ""))
        elif late > LATE_TASK:
            send(e["chat"], f"⏰ I skipped a scheduled task: it was due {schedtime.when_text(e['next'], now)}, while the "
                            f"PC was off.\n“{e['text'][:300]}”")
        elif cfg.paused:
            send(e["chat"], f"⏰ A scheduled task couldn't run: I'm offline right now.\n“{e['text'][:300]}”")
        else:
            log("schedule-run", chat=e["chat"])
            enqueue(e["chat"], e["uid"], e["name"], cfg.can_switch(e["uid"]),
                    f"(Scheduled task you set, {schedtime.describe(e)}:)\n{e['text']}")


def ticker():
    while True:
        time.sleep(15)
        try:
            refresh_waiting()
            backup_due()
            run_schedules()
        except Exception as e:                      # noqa: BLE001 - the thread must outlive one bad round
            log("ticker-error", err=type(e).__name__)


def enqueue(chat_id, uid, name, owner, content, kind="message"):
    """Add a message to the line. A chat that already waits gets the message added to its turn.
    kind "compact" (/compact) is a turn of its own: the summary needs the model, which answers one at a time."""
    if over_limit(uid):                             # daily token limit used up: don't queue, say so now
        send(chat_id, limit_reached_text(uid)); return
    status_wake.set()
    with line_lock:
        t = None if kind != "message" else next(
            (w for w in waiting if w["chat_id"] == chat_id and w.get("kind", "message") == "message"), None)
        if t is not None:                           # already waiting: add to the same turn
            t["parts"].append(content)
            added = True
        else:
            added = False
            t = {"chat_id": chat_id, "uid": uid, "name": name, "owner": owner, "parts": [content] if content else [],
                 "status_id": None, "status_text": "", "cancel": False, "started": 0.0, "live": None, "kind": kind,
                 "queued": time.time()}
            waiting.append(t)
            must_wait = current is not None or len(waiting) > 1
            if must_wait:
                t["status_text"] = wait_text(len(waiting) - 1)
            line_lock.notify()
    save_line()
    if added:
        refresh_waiting()
    elif must_wait:
        r = quiet("sendMessage", chat_id=chat_id, text=t["status_text"])
        t["status_id"] = r and r["message_id"]
        save_line()
    else:
        quiet("sendChatAction", chat_id=chat_id, action="typing")


# ---------- offline / online (the owner wants the PC or GPU for something else) ----------
def offline_text(owner):
    text = "🔴 The assistant is offline right now: the owner is using the PC for something else."
    if cfg.note:
        text += f"\nNote from the owner: {cfg.note}"
    return text + ("\nSend /on to turn it back on." if owner else "\nI'll message you here when it's back.")


def set_profile_line():
    """The short description on the bot's profile; Telegram shows it even when this PC is off."""
    line = ("🔴 Offline: the owner is using the PC." + (f" {cfg.note}" if cfg.note else "")) if cfg.paused \
        else "🟢 Online. Send a message to chat."
    quiet("setMyShortDescription", short_description=line[:120])


def remember_for_back(chat_id):
    if chat_id not in cfg.notify_back:
        cfg.notify_back.add(chat_id); cfg.save()


def went_offline():
    """End the answer being written and empty the line, telling each person why."""
    with line_lock:
        dropped = waiting[:]
        waiting.clear()
        for t in [current] + aside:                 # also a job that stepped aside for the current one
            if t is not None:
                t["cancel"] = True
    save_line()
    for t in dropped:
        if t.get("api"):
            t["result"] = api_error(503, offline_reason()); t["done"].set()
            continue
        if t["status_id"]:
            quiet("deleteMessage", chat_id=t["chat_id"], message_id=t["status_id"])
        send(t["chat_id"], offline_text(t["owner"]) + "\n(Your last message wasn't answered.)")
        if not t["owner"]:
            remember_for_back(t["chat_id"])
    set_profile_line()
    status_wake.set()
    log("offline", dropped=len(dropped))


def went_online():
    chats = sorted(cfg.notify_back)
    cfg.notify_back.clear(); cfg.save()
    for c in chats:
        send(c, "🟢 The assistant is back online. Send your message again.")
    set_profile_line()
    status_wake.set()
    log("online", told=len(chats))


announced = None                                    # the paused state users were last told about
switch_lock = threading.Lock()


def sync_offline_switch():
    """Announce a change of cfg.paused once, whoever made it (/off, /on, or `bot.cmd --off/--on` on the PC)."""
    global announced
    with switch_lock:
        cfg.reload()
        if cfg.paused == announced:
            return
        announced = cfg.paused
        went_offline() if cfg.paused else went_online()


def watch_offline_switch():
    while True:
        time.sleep(15)
        try:
            sync_offline_switch()
            sync_menus()
        except Exception as e:                      # noqa: BLE001 - the thread must outlive one bad round
            log("watch-error", err=type(e).__name__)


def merge(parts):
    """Several messages sent while waiting become one user turn."""
    images, texts = [], []
    for p in parts:
        if isinstance(p, list):
            images += [x for x in p if x.get("type") == "image_url"]
            texts += [x["text"] for x in p if x.get("type") == "text"]
        else:
            texts.append(p)
    text = "\n\n".join(texts)
    if len(images) > MAX_PHOTOS:                    # each photo costs ~1-2k tokens of prompt
        text = f"[{len(images) - MAX_PHOTOS} earlier photo(s) not shown: {MAX_PHOTOS} per message]\n" + text
        images = images[-MAX_PHOTOS:]
    return images + [{"type": "text", "text": text}] if images else text


def worker():
    while True:
        with line_lock:
            if not waiting:
                line_lock.wait(60)                  # quiet: a minute's sleep, then tidy the browser (below)
            turn = waiting.pop(0) if waiting else None
            if turn is not None:
                begin_turn(turn)
        if turn is None:
            tidy_browser()
        else:
            run_turn(turn)


def tidy_browser():
    """Close chats' browsers after 15 min unused, and Chrome itself once none is open: it stayed up for good
    after a single use (~250 MB, the last page still loaded). /new's close happens here too, not at the next
    message. On the worker thread: Playwright only works on the thread that started it."""
    for chat_id in list(browser_closing):
        browser_closing.discard(chat_id)
        BROWSER.close_chat(chat_id)
    try:
        if BROWSER.tidy():
            log("browser-closed")
    except Exception as e:                          # noqa: BLE001
        log("browser-error", err=type(e).__name__)


def begin_turn(turn):
    """Under line_lock, together with taking it out of the line: no moment where it is in neither."""
    global current
    turn["started"] = time.time()
    current = turn


def run_turn(turn, back_to=None):
    """Answer one turn. back_to: the long turn that stepped aside for it and goes on afterwards."""
    global current, avg_seconds
    save_line()
    status_wake.set()
    refresh_waiting()
    if turn["status_id"]:
        quiet("deleteMessage", chat_id=turn["chat_id"], message_id=turn["status_id"])
    try:
        answer_api(turn) if turn.get("api") else answer_turn(turn)
    except Exception as e:                          # noqa: BLE001 - keep the worker alive
        log("turn-error", chat=turn["chat_id"], err=type(e).__name__)
        if turn.get("api"):
            turn["result"] = api_error(500, "the bot failed on this request")
        else:
            send(turn["chat_id"], "Something went wrong on the PC side. Try again.")
    finally:
        if turn.get("api"):
            if turn.get("go") and not turn["go"].is_set():   # failed before the gate's thread could stream it
                turn["error"] = turn.get("error") or api_error(500, "the bot failed on this request")
                turn["go"].set()
            turn["done"].set()
        took = time.time() - turn["started"]
        with line_lock:
            current = back_to
            avg_seconds = 0.7 * avg_seconds + 0.3 * min(took, 600)
        save_line()
        activity(turn.get("chat_id"), None)
        refresh_waiting()


# ---------- cutting in: a long job steps aside between tool steps ----------
# Coding jobs run up to an hour; everyone else would wait for all of it. Between two steps (the conversation is
# complete and saved there), and while a Run / Cancel question waits for its tap, the job lets the people in
# line go first and then carries on. It costs the job a re-read of its conversation (one model slot, so one
# prompt cache; ~600 tokens/s), hence one break per CUT_IN_EVERY. The quick turns run inside the long one, on
# the same thread: Playwright's browser can't change threads. Claude Code's requests don't cut in.
CUT_IN_FIRST = 60                                   # a job this young is probably almost done: no break yet
CUT_IN_EVERY = 300                                  # seconds between the end of a break and the next one
CUT_IN_MAX = 180                                    # past this, people who joined during the break wait for the next


def break_due(turn):
    return turn["last_break"] + CUT_IN_EVERY if turn.get("last_break") else turn["started"] + CUT_IN_FIRST


def running_turn(chat_id):
    """This chat's answer in progress, also one that stepped aside (its Stop / Pause must keep working)."""
    with line_lock:
        return next((t for t in [current] + aside if t and not t.get("api") and t["chat_id"] == chat_id), None)


def let_others_in(turn, idle=False):
    """Answer the people waiting, if a break is due. Returns the seconds it took (0: no break).
    idle: the job waits for a tap and already had a break since: its cache is gone, another costs nothing."""
    if turn["cancel"] or turn.get("pause") or cfg.paused or (not idle and time.time() < break_due(turn)):
        return 0.0
    t0, served = time.time(), 0
    while not (turn["cancel"] or turn.get("pause") or cfg.paused):
        with line_lock:
            held = {a["chat_id"] for a in aside} | {turn["chat_id"]}   # their own next message waits for the job
            nxt = next((w for w in waiting if (w.get("stream") or not w.get("api")) and w["chat_id"] not in held
                        and (w["queued"] <= t0 or time.time() - t0 < CUT_IN_MAX)), None)
            if nxt is None:
                break
            waiting.remove(nxt)
            aside.append(turn)
            begin_turn(nxt)
        if not served:
            if turn.get("live"):
                turn["live"].animate([("⏸", "Progress saved. Letting a quick question through, then going on")])
            activity(turn["chat_id"], "⏸ Progress saved. Letting someone's question through, then going on")
            turn["autosaved"] = bool(autosave(turn["chat_id"])) or turn.get("autosaved", False)
        served += 1
        try:
            run_turn(nxt, back_to=turn)
        finally:
            with line_lock:
                aside.pop()                         # a stack: breaks inside breaks end in order
    if not served:
        return 0.0
    took = time.time() - t0
    with line_lock:
        turn["last_break"] = time.time()
        turn["away"] = turn.get("away", 0.0) + took
        turn["started"] += took                     # time away isn't this answer's: wait estimates, the average
    log("cut-in", chat=turn["chat_id"], served=served, seconds=round(took))
    refresh_waiting()
    return took


# ---------- the gate: Claude Code (local-llm MCP tools), ai and qcode take turns with Telegram users ----------
# 127.0.0.1:8090 speaks the model's /v1/chat/completions, streamed or not. Each request becomes one turn in the
# same line as Telegram messages, so they wait their turn, one request at a time, and people see the wait it
# causes in their estimates. /off refuses requests instead of letting them start the model again. Streamed
# requests (ai and qcode: someone waiting at a terminal) may also go during a long job's breaks; Claude Code's
# batch requests don't.
def api_error(code, why):
    return code, json.dumps({"error": {"message": why}}).encode()


def offline_reason():
    return "the owner switched the local model off (Telegram bot /off)" + (f": {cfg.note}" if cfg.note else "")


def answer_api(turn):
    err = (api_error(503, offline_reason()) if cfg.paused else
           api_error(503, r"the model did not start (see D:\llm\logs\telegram-autostart.log)")
           if not healthy() and not start_server()[0] else None)
    if turn.get("stream"):                          # the gate's own thread streams it (Gate._relay): wait for that
        t0 = time.time()
        turn["error"] = err
        touch()
        turn["go"].set()
        turn["done"].wait(3700)
        log("api", client=json.dumps(turn["name"]), code=turn.get("code", err[0] if err else 0),
            seconds=round(time.time() - t0), waited=round(t0 - turn["queued"]), stream=True)
        return
    if err:
        turn["result"] = err; return
    touch()
    req = urllib.request.Request(LLM + "/v1/chat/completions", data=turn["body"],
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=3600) as r:
            turn["result"] = (r.status, r.read())
        try:                                        # Claude Code on the PC: logged, but not on the board
            record_usage(f"api:{turn['name']}", turn["name"], json.loads(turn["result"][1]))
        except (ValueError, AttributeError):        # a streamed or odd reply: not counted
            pass
    except urllib.error.HTTPError as e:
        turn["result"] = (e.code, e.read())
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        turn["result"] = api_error(503, offline_reason() if cfg.paused else f"model unreachable ({type(e).__name__})")
    log("api", client=json.dumps(turn["name"]), code=turn["result"][0], seconds=round(time.time() - t0),
        waited=round(t0 - turn["queued"]))


class Gate(BaseHTTPRequestHandler):
    timeout = 600                                   # a client that stops reading can't hold the line forever

    def log_message(self, *args):
        pass

    def _reply(self, code, data):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _from_browser(self):
        """A web page open on this PC could reach 127.0.0.1 too: browsers always add an Origin header to its
        requests, and a DNS-rebinding page arrives under its own Host name. Real clients do neither."""
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return bool(self.headers.get("Origin")) or host not in ("127.0.0.1", "localhost", "::1")

    def do_GET(self):
        if self._from_browser():
            return self._reply(*api_error(403, "not for web pages"))
        if self.path in ("/v1/models", "/props"):     # read-only, no turn needed (ai, qcode ask what's loaded)
            cfg.reload()
            if cfg.paused:
                return self._reply(*api_error(503, offline_reason()))
            if not healthy():
                return self._reply(*api_error(503, "the model is asleep: the first chat request through here starts it"))
            try:
                with urllib.request.urlopen(LLM + self.path, timeout=10) as r:
                    return self._reply(r.status, r.read())
            except urllib.error.HTTPError as e:
                return self._reply(e.code, e.read())
            except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
                return self._reply(*api_error(503, f"model unreachable ({type(e).__name__})"))
        if self.path != "/gate":
            return self._reply(*api_error(404, "not found"))
        cfg.reload()
        with line_lock:
            busy = len(waiting) + (current is not None) + len(aside)
        self._reply(200, json.dumps({"paused": cfg.paused, "note": cfg.note, "busy": busy}).encode())

    def do_POST(self):
        if self._from_browser():
            return self._reply(*api_error(403, "not for web pages"))
        if self.path != "/v1/chat/completions":
            return self._reply(*api_error(404, "not found"))
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            stream = bool(json.loads(body).get("stream"))
        except (ValueError, AttributeError):
            return self._reply(*api_error(400, "body is not JSON"))
        cfg.reload()
        if cfg.paused:
            return self._reply(*api_error(503, offline_reason()))
        ua = self.headers.get("User-Agent", "")
        name = self.headers.get("X-Client") or ("Qwen Code" if re.search(r"qwen|openai/js", ua, re.I) else ua or "a client")
        turn = {"api": True, "chat_id": None, "uid": "api", "owner": True, "parts": [], "body": body,
                "name": name[:40], "status_id": None, "status_text": "", "stream": stream, "go": threading.Event(),
                "cancel": False, "started": 0.0, "queued": time.time(), "live": None,
                "done": threading.Event(), "result": api_error(503, "not answered")}
        with line_lock:
            waiting.append(turn)                    # never merged: each request is its own turn
            line_lock.notify()
        refresh_waiting()
        if not stream:
            turn["done"].wait()
            return self._reply(*turn["result"])
        turn["go"].wait()                           # its turn (the worker started the model if needed)
        try:
            if turn.get("error"):
                turn["code"] = turn["error"][0]
                self._reply(*turn["error"])
            else:
                self._relay(turn)
        finally:
            turn["done"].set()

    def _relay(self, turn):
        """A streamed answer, passed on line by line. A client that hangs up closes the model's request too, and
        llama-server stops writing."""
        req = urllib.request.Request(LLM + "/v1/chat/completions", data=turn["body"],
                                     headers={"Content-Type": "application/json"})
        try:
            r = urllib.request.urlopen(req, timeout=3600)
        except urllib.error.HTTPError as e:
            turn["code"] = e.code
            return self._reply(e.code, e.read())
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            turn["code"] = 503
            return self._reply(*api_error(503, offline_reason() if cfg.paused else f"model unreachable ({type(e).__name__})"))
        turn["code"], last, beat = 200, None, time.time()
        with r:
            self.send_response(200)
            self.send_header("Content-Type", r.headers.get("Content-Type", "text/event-stream"))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()                      # HTTP/1.0: the answer ends when the connection closes
            try:
                for line in r:
                    self.wfile.write(line)
                    if b'"timings"' in line or b'"usage"' in line:
                        last = line                 # the last chunk carries the token counts
                    if time.time() - beat > 60:     # long answers: keep the idle watcher away
                        touch(); beat = time.time()
            except (OSError, http.client.HTTPException) as e:
                turn["code"] = 499 if isinstance(e, (BrokenPipeError, ConnectionAbortedError)) else 502
        if last:
            try:
                record_usage(f"api:{turn['name']}", turn["name"], json.loads(last.decode("utf-8")[5:].strip()))
            except (ValueError, AttributeError):
                pass


def serve_gate():
    told = False
    while True:
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", GATE_PORT), Gate)
        except OSError:                             # the old copy still holds it right after a restart
            if not told:
                log("gate-busy", port=GATE_PORT); told = True
            time.sleep(10); continue
        srv.daemon_threads = True
        log("gate-up", port=GATE_PORT)
        srv.serve_forever()


# ---------- tools: web, browser, this PC (see tools.py for who gets what) ----------
BROWSER = browser_mod.Browser()
browser_closing = set()                             # chats whose browser /new should close (on the worker thread)
CONFIRM_SECONDS = 300
confirms = {}                                       # token -> {"uid", "event", "ok"}: Run/Cancel buttons


def pasted_urls(msgs):
    found = []
    for m in msgs:
        if m["role"] != "user":
            continue
        c = m["content"]
        text = c if isinstance(c, str) else " ".join(p.get("text", "") for p in c if p.get("type") == "text")
        found += web.urls_in(text)
    return found


def answer_with_tools(turn, convo, think, live, box, role):
    """Let the model use its tools until it answers. Tool steps stay out of the saved conversation.
    Pause: a tool that is running finishes, the model's writing stops; answer_turn then writes a checkpoint."""
    budget = None if role == "superadmin" else PROMPT_CHARS - 15_000
    noted, answer = False, ""
    while True:
        if turn.get("pause"):
            return answer, True
        specs = box.specs()
        if specs and budget is not None and chars(convo) > budget:
            specs = []
        if not specs and box.steps and not noted:   # out of steps or room: make it answer
            convo.append({"role": "user", "content": "(No more tool use in this answer: answer now with what you have.)"})
            noted = True
        answer, stopped, calls = stream_answer(turn, convo, think, live, specs or None)
        if stopped or not calls:
            return answer, stopped
        convo.append({"role": "assistant", "content": answer, "tool_calls": [
            {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
            for c in calls]})
        images = []
        for i, c in enumerate(calls):
            if turn["cancel"] or turn.get("pause"):
                for rest in calls[i:]:              # every tool call needs a result, or the next request breaks
                    convo.append({"role": "tool", "tool_call_id": rest["id"], "content": "(not run: paused)"})
                return answer, True
            args = toolbox.parse_args(c["arguments"])
            live.animate([box.label(c["name"], args)])
            label = " ".join(box.label(c["name"], args))
            activity(turn["chat_id"], label)
            turn["tools"] = True                    # people waiting: estimate by the next break, not the end
            log("tool", chat=turn["chat_id"], tool=c["name"])
            note_progress(turn["chat_id"], box.actions, label, box.tainted)   # on disk before and after the step
            text, image = box.run(c["name"], args)
            note_step(turn, c["name"], args, text or "", answer if i == 0 else "")
            note_progress(turn["chat_id"], box.actions, None, box.tainted)
            convo.append({"role": "tool", "tool_call_id": c["id"], "content": text})
            if image:                               # one picture, or several (a scanned PDF's pages)
                images += image if isinstance(image, list) else [image]
        if images:                                  # screenshots / image files: shown to the model as a picture
            convo.append({"role": "user", "content": images + [{"type": "text", "text": "(Image(s) from the tools above.)"}]})
        if over_limit(turn.get("uid")):             # the daily limit ran out mid-job: pause, with a checkpoint
            turn["pause"] = turn["limit_hit"] = True
            log("limit-hit", chat=turn["chat_id"])
            return answer, True
        let_others_in(turn)
        if turn["cancel"]:                          # Stop was tapped during the break
            return answer, True
        live.animate(THINKING)


def confirm(turn, kind, what, trust=False):
    """Run / Cancel buttons for a command or file change; only the person whose turn it is can answer.
    trust: also offer "stop asking about what you've read so far". Returns True, False or "trust"."""
    token = os.urandom(6).hex()
    head = {"command": "💻 The assistant wants to run this command:", "write": "✏️ The assistant wants to change a file:",
            "send": "🌐 The assistant wants to send this off the PC:",
            "schedule": "⏰ The assistant wants to schedule this task (I'll ask it then, as your message):"}[kind]
    kb = {"inline_keyboard": [[{"text": "▶ Run", "callback_data": f"ok:{token}"},
                               {"text": "✖ Cancel", "callback_data": f"no:{token}"}]] +
          ([[{"text": "▶▶ Run, and trust what you've read so far", "callback_data": f"all:{token}"}]] if trust else [])}
    body = f"{head}\n\n{what[:3500]}"
    r = quiet("sendMessage", chat_id=turn["chat_id"], text=body, reply_markup=kb)
    if not r:
        return False
    c = confirms[token] = {"uid": turn["uid"], "event": threading.Event(), "ok": False, "offered": trust, "trust": False}

    def ask():
        if turn.get("live"):
            turn["live"].animate([("✋", "Waiting for you to tap Run or Cancel")])
        activity(turn["chat_id"], "✋ Waiting for your Run / Cancel tap")
    ask()
    t0, had_break = time.time(), False
    while not c["event"].wait(1):
        if turn["cancel"] or turn.get("pause") or time.time() - t0 > CONFIRM_SECONDS:
            break
        away = let_others_in(turn, idle=had_break)
        if away:
            had_break = True
            t0 += away                              # the time to tap doesn't run during a break
            ask()
    confirms.pop(token, None)
    if turn["cancel"] or turn.get("pause"):         # Run, then Stop / Pause while others were answered: don't run
        c["ok"] = False
    verdict = ("■ Stopped" if turn["cancel"] else
               "▶▶ Approved. I won't ask again because of what I've read so far; new pages count again." if c["ok"] and c["trust"] else
               "▶ Approved" if c["ok"] else "✖ Cancelled" if c["event"].is_set() and not turn.get("pause") else
               "⏸ Paused" if turn.get("pause") else "⌛ Not approved in time")
    quiet("editMessageText", chat_id=turn["chat_id"], message_id=r["message_id"], text=f"{body}\n\n{verdict}")
    log("confirm", chat=turn["chat_id"], kind=kind, ok=c["ok"], **({"trust": True} if c["ok"] and c["trust"] else {}))
    return "trust" if c["ok"] and c["trust"] else c["ok"]


def forget_web_marks(s):
    """The person vouched for what was read: kept steps of a cut-off job don't bring the questions back either.
    New dicts, not edits: the running prompt holds the old ones, and changing it would lose the model's cache."""
    s["taint_next"] = False
    s["messages"][:] = [dict(m, content=m["content"].replace(WEB_MARK, "")) if isinstance(m["content"], str)
                        and WEB_MARK in m["content"] else m for m in s["messages"]]


def manual_compact(turn, live):
    """/compact: summarize everything but about the last exchange, now."""
    chat_id = turn["chat_id"]
    s = session(chat_id, turn["name"])
    live.animate([("🗜", "Compacting this conversation")])
    before = chars(s["messages"])
    if compact(turn, s, force=True):
        after = chars(s["messages"])
        live.update(f"🗜 Compacted: about {before // 3600 + 1}k → {after // 3600 + 1}k tokens "
                    f"({context_line(chat_id)}). Older messages are now a summary I keep; the last exchange "
                    "stays word for word. Small details from early on may be gone: repeat what matters.", final=True)
    elif turn["cancel"] or cfg.paused:
        live.update("Compaction stopped. Nothing changed.", final=True)
    else:
        live.update("Nothing to compact yet: this conversation is about one exchange long."
                    if len(s["messages"]) <= 3 else "Couldn't compact right now (the model didn't answer). "
                    "Nothing changed; try again.", final=True)


class Prefixed:
    """Streams the checkpoint under whatever the answer had already written."""
    def __init__(self, live, head):
        self.live, self.head = live, head

    def update(self, text, final=False):
        self.live.update(self.head + text, final)


def checkpoint(turn, s, convo, answer, live, box):
    """Pause: the model writes notes while the server still holds this answer's prompt (only the short
    instruction is new), the bot adds its own record of the actions, and both go to a file and the chat.
    Returns (what is saved in the conversation, a note shown under it)."""
    chat_id, name = turn["chat_id"], s.get("project")
    head = (answer.strip() + "\n\n" if answer.strip() else "") + "⏸ Paused. Checkpoint:\n"
    msgs = convo + ([{"role": "assistant", "content": answer}] if answer.strip() else []) + [
        {"role": "user", "content": CHECKPOINT_PROMPT.format(name=name or "<a short name for this project, 2-5 words>")}]
    live.animate([("⏸", "Pausing: writing a checkpoint")])
    activity(chat_id, "⏸ Saving a checkpoint")
    text, t0 = "", time.time()
    try:
        text, _, _ = stream_answer(turn, msgs, s["think"], Prefixed(live, head), None, pausable=False,
                                   own_status=False)
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        log("checkpoint-failed", chat=chat_id, err=type(e).__name__)
    text = text.strip() or "(The model couldn't write a checkpoint; the actions below are kept.)"
    m = re.search(r"^\W*Name\W*:\s*(.+)$", text, re.M)
    title = (name or (m.group(1).strip(" *_`") if m else "") or time.strftime("Project %Y-%m-%d %H:%M"))[:60]
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or time.strftime("project-%Y%m%d-%H%M")
    s["project"] = title
    acts = s.get("actions", [])
    record = ("\n\nActions so far in this conversation (recorded by the bot, not the model):\n" +
              "\n".join(f"- {a}" for a in acts)) if acts else ""
    d = CHECKPOINTS / str(chat_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{slug}.md").write_text(f"# {title}\nSaved {time.strftime('%Y-%m-%d %H:%M')}\n\n{text}{record}\n" +
                                  ("<!-- read web text -->\n" if box.tainted else ""), encoding="utf-8")
    log("checkpoint", chat=chat_id, chars=len(text), actions=len(acts), seconds=round(time.time() - t0))
    return head + text + record, f"\n\nSaved as “{title}”. /resume {slug} picks it up later, even after /new."


def checkpoint_files(chat_id):
    d = CHECKPOINTS / str(chat_id)
    return sorted(d.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True) if d.is_dir() else []


def checkpoint_title(f):
    return f.read_text(encoding="utf-8").split("\n", 1)[0].lstrip("# ").strip() or f.stem


def list_checkpoints(chat_id, files, intro="Paused projects (newest first):"):
    rows = [[{"text": f"▶ {checkpoint_title(f)[:40]} · {time.strftime('%d %b %H:%M', time.localtime(f.stat().st_mtime))}",
              "callback_data": f"resume:{f.stem}"}, {"text": "🗑", "callback_data": f"forget:{f.stem}"}]
            for f in files[:10]]
    send(chat_id, intro, markup={"inline_keyboard": rows})


def resume(chat_id, name, f):
    """A new conversation that starts from the checkpoint. Super admins pick a PC mode first."""
    with line_lock:
        busy = any(t and t["chat_id"] == chat_id for t in [current] + aside + waiting)
    if busy:
        send(chat_id, "An answer is still running here. Wait for it, or ⏸ Pause it, then /resume."); return
    text = f.read_text(encoding="utf-8")
    title = checkpoint_title(f)
    new_conversation(chat_id, name)
    browser_closing.add(chat_id)
    s = sessions[chat_id]
    auto = f.stem == "autosave"                     # raw step results: keep the marks, so the guards stay on
    title = title.removeprefix("Auto-save: ")
    s["project"] = None if title.startswith("job of ") else title
    s["taint_next"] = WEB_MARK in text
    s["messages"] += [
        {"role": "user", "content": "Resume this paused project. Things on the PC may have changed since it was "
                                    "saved: check before relying on them.\n\n" + (text if auto else text.replace(WEB_MARK, ""))},
        {"role": "assistant", "content": f"I've read the checkpoint for “{title}”. Say continue (or what to change) "
                                         "and I'll pick up at the next step."}]
    save_session(chat_id)
    log("resume", chat=chat_id)
    nxt = re.search(r"(?ms)^\W*Next\W*:?(.*?)(?=^\W*Open questions|^Actions so far|\Z)", text)
    send(chat_id, f"▶ Loaded “{title}” into a new conversation." +
         (f"\n\nNext:{nxt.group(1).rstrip()[:900]}" if nxt and nxt.group(1).strip() else "") +
         "\n\nSay continue to go on, or tell me what to change.")
    if cfg.tool_role(chat_id) == "superadmin":
        ask_mode(chat_id)


def pc_mode(chat_id):
    """This conversation's PC mode (super admins): safe until they pick another."""
    return (sessions.get(chat_id) or {}).get("mode") or "safe"


def mode_keyboard(current=None):
    return {"inline_keyboard": [[{"text": ("• " if k == current else "") + f"{icon} {name}",
                                  "callback_data": f"mode:{k}"} for k, (icon, name, _) in modes.MODES.items()]]}


def ask_mode(chat_id, current=None):
    """New conversation for a super admin: how much should PC work ask first?"""
    send(chat_id, (f"Now: {modes.label(current)}.\n\n" if current else "") +
         "How much should I ask before working on the PC in this conversation?\n\n" +
         "\n".join(f"{icon} {name}: {what}." for icon, name, what in modes.MODES.values()) +
         "\n\nUntil you pick: Safe. Switch any time with /safe, /normal or /unsafe.",
         markup=mode_keyboard(current))


def set_mode(chat_id, name, mode):
    s = session(chat_id, name)
    s["mode"] = mode
    save_session(chat_id)
    log("mode", chat=chat_id, mode=mode)
    return f"{modes.label(mode)} mode: {modes.MODES[mode][2]}."


def send_document(chat_id, path):
    """Upload a file from the PC to the chat."""
    upload(chat_id, Path(path).name, Path(path).read_bytes())


def upload(chat_id, filename, data, caption=""):
    """Send bytes to the chat as a file (multipart/form-data, standard library only)."""
    boundary = os.urandom(12).hex()
    name = filename.replace('"', "'").replace("\r", " ").replace("\n", " ")
    field = lambda k, v: f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n"  # noqa: E731
    body = (field("chat_id", chat_id) + (field("caption", caption) if caption else "") +
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{name}\"\r\n"
            f"Content-Type: application/octet-stream\r\n\r\n").encode() + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"{API}/sendDocument", data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        json.load(r)
    log("file-sent", chat=chat_id, bytes=len(data))


def answer_turn(turn):
    try:
        _answer_turn(turn)
    finally:                                        # any end the bot lives through: not "cut off"
        end_inflight(turn["chat_id"])


def _answer_turn(turn):
    chat_id = turn["chat_id"]
    if cfg.paused:
        send(chat_id, offline_text(turn["owner"]))
        if not turn["owner"]:
            remember_for_back(chat_id)
        return
    if over_limit(turn["uid"]):                     # went over the daily limit while this waited in line
        send(chat_id, limit_reached_text(turn["uid"]))
        return
    if not healthy():
        live = LiveReply(chat_id, "😴 Waking up the model...")
        turn["live"] = live
        begin_inflight(turn, live)
        activity(chat_id, "⏰ Waking up the model (~1 min)")
        live.animate(WAKING, f"\n(about a minute; it sleeps after {IDLE_TEXT} idle)")
        ok, _ = start_server()
        if not ok:
            if turn.get("kind") != "compact":
                session(chat_id, turn["name"])["failed"] = merge(turn["parts"]); save_session(chat_id)
            live.update("The model did not start." + (r" See D:\llm\logs\telegram-autostart.log on the PC."
                                                     if turn["owner"] else "") + " /retry tries again.", final=True)
            return
        live.animate(THINKING)
    else:
        live = LiveReply(chat_id, "🤔 …")
        turn["live"] = live
        begin_inflight(turn, live)
        live.animate(THINKING)
    if turn.get("kind") == "compact":
        manual_compact(turn, live); return
    s = session(chat_id, turn["name"])
    content = merge(turn["parts"])
    new = chars([{"content": content}])
    if new > PROMPT_CHARS - 10_000:                 # e.g. several big files sent while waiting, merged into one turn
        log("too-big", chat=chat_id, chars=new)
        live.update(f"That's too much for one message (about {new // 1000} KB of text; the limit is "
                    f"{(PROMPT_CHARS - 10_000) // 1000} KB). Send less at a time.", final=True)
        return
    tidy(s["messages"], min(HISTORY_CHARS, max(10_000, PROMPT_CHARS - new)))   # big file: less history this turn
    s["messages"].append({"role": "user", "content": content})
    role = cfg.tool_role(turn["uid"])
    if chat_id in browser_closing:                  # /new: the browser is only touched from this thread
        browser_closing.discard(chat_id); BROWSER.close_chat(chat_id)

    def ask_person(kind, what, trust=False):
        r = confirm(turn, kind, what, trust)
        if r == "trust":
            forget_web_marks(s)
        return r
    box = toolbox.Toolbox(role, chat_id, pasted_urls(s["messages"]), BROWSER, confirm=ask_person,
                          send_file=lambda path: send_document(chat_id, path),
                          mode=lambda: pc_mode(chat_id),
                          schedule=lambda when, text, task: schedule_from_model(turn, ask_person, when, text, task),
                          # web text read last answer, or kept in a cut-off job's steps, can still steer this one
                          tainted=bool(s.get("taint_next")) or has_mark(s["messages"], WEB_MARK))
    box.read_local = has_mark(s["messages"], STEPS_MARK)
    first = s["messages"][0]
    convo = [dict(first, content=first["content"] + "\n\n" + toolbox.guide(role, pc_mode(chat_id)) +
                  time.strftime(" Today is %A %d %B %Y."))] + s["messages"][1:]
    t0 = time.time()
    try:
        answer, stopped = answer_with_tools(turn, convo, s["think"], live, box, role)
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        log("answer-failed", chat=chat_id, err=type(e).__name__)
        s["actions"] = (s.get("actions", []) + box.actions)[-ACTIONS_KEPT:]   # what did run stays on record
        kept = autosave(chat_id) and "\nThe steps done so far are saved: /resume autosave picks the job up."
        s["failed"], s["last_actions"] = s["messages"].pop()["content"], box.actions[-30:]
        if cfg.paused:
            live.update(offline_text(turn["owner"]) + "\n(This answer was cut off: /retry asks again once I'm back.)" + (kept or ""), final=True)
            if not turn["owner"]:
                remember_for_back(chat_id)
        else:
            live.update("The model stopped while answering (it crashed, or the request was too long). "
                        "/retry tries again." + (kept or ""), final=True)
        return
    if stopped and cfg.paused:                      # cut off by /off, not by the Stop button
        kept = autosave(chat_id) and "\nThe steps done so far are saved: /resume autosave picks the job up."
        s["failed"], s["last_actions"] = s["messages"].pop()["content"], box.actions[-30:]
        live.update((answer.strip() + "\n\n" if answer.strip() else "") + offline_text(turn["owner"]) +
                    "\n(This answer was cut off: /retry asks again once I'm back.)" + (kept or ""), final=True)
        if not turn["owner"]:
            remember_for_back(chat_id)
        return
    paused = bool(turn.get("pause")) and not turn["cancel"]
    if stopped and not paused:
        answer = (answer.strip() + "\n\n(stopped)").strip()
    # Sources: only the bot lists them (pages really read this turn). The model sometimes copies the list from
    # an earlier answer, or would make links up, so a "Sources:" block it wrote itself is dropped.
    answer = re.split(r"\n\s*[*_]*Sources:?[*_]*\s*\n", answer)[0].rstrip() or answer
    if box.sources:
        answer = answer.rstrip() + "\n\nSources:\n" + "\n".join(f"• {u}" for u in box.sources[:8])
    s["actions"] = (s.get("actions", []) + box.actions)[-ACTIONS_KEPT:]
    s["last_actions"] = box.actions[-30:]           # for /retry's note
    s.pop("failed", None)                           # answered: nothing left to retry from before
    s["taint_next"] = box.read_outside
    note = ""
    if paused:
        answer, note = checkpoint(turn, s, convo, answer, live, box)
        if turn.get("limit_hit"):
            note += (f"\n\n⏳ I paused because your daily token limit ran out ({limit_status(turn['uid'])}). "
                     f"It resets at midnight, in {until_midnight()}.")
    s["messages"].append({"role": "assistant", "content": answer})
    if s.get("inflight"):
        s["inflight"]["answered"] = True            # a restart from here on shows this answer, not "cut off"
    save_session(chat_id)
    log("answer", chat=chat_id, uid=turn["uid"], chars=len(answer), seconds=round(time.time() - t0), stopped=stopped,
        tools=box.steps, unasked=len(box.unasked), paused=paused, away=round(turn.get("away", 0)))
    shown = answer + note                           # what ran without a Run tap: shown, not saved for the model
    frac = context_fraction(chat_id)
    if frac >= 0.75:                                # getting full: say so under the answer
        shown_ctx = (f"\n\n{circle(frac)} {min(100, round(frac * 100))}% context: /compact summarizes older "
                     "messages now (it happens by itself at 100%), /new starts fresh.")
    else:
        shown_ctx = ""
    lim = cfg.limit_for(turn["uid"])
    if lim and not turn.get("limit_hit"):           # near or at the daily limit: say so under the answer
        used = used_today(turn["uid"])
        if used >= lim:
            shown_ctx += (f"\n\n⏳ That used up your daily limit ({limit_status(turn['uid'])}). You can ask again "
                          f"after midnight, in {until_midnight()}.")
        elif used >= 0.8 * lim:
            shown_ctx += f"\n\n⏳ {round(used * 100 / lim)}% of your daily limit used ({limit_status(turn['uid'])})."
    if box.unasked:
        more = len(box.unasked) - 10
        shown += (f"\n\nDone without asking ({modes.label(pc_mode(chat_id))} mode):\n" +
                  "\n".join(box.unasked[:10]) + (f"\n… and {more} more" if more > 0 else ""))
    live.update(shown + shown_ctx, final=True)
    turn["answered"] = True                         # compacting isn't part of the answer: nothing to redo
    end_inflight(chat_id); save_line()
    if turn.get("autosaved") and (not stopped or (paused and "couldn't write a checkpoint" not in answer)):
        (CHECKPOINTS / str(chat_id) / "autosave.md").unlink(missing_ok=True)   # finished, or a real checkpoint exists
    compact(turn, s)


# ---------- incoming messages and buttons ----------
QUICK = ("Just send a message, like any chat. I can search the web and read links you send. The essentials:\n"
         "/new  start over (best when you change topic)\n"
         "/think off  faster answers (thinking is on by default)\n"
         "■ Stop  the button under an answer ends it early (or /stop)\n"
         "/retry  answer your last message again\n\n"
         "/help  all commands and tips")
HELP = ("Commands:\n"
        "/new  start a new conversation\n/think  thinking before answering: on by default; /think off is faster, "
        "/think on turns it back on\n"
        "/status  is the assistant running, how busy is it, how long this conversation is\n/help  this message\n"
        "■ Stop  the button under an answer ends it early; /stop does the same, and withdraws a message still "
        "waiting in line\n"
        "/retry  answer your last message again (e.g. after a weak or failed answer)\n"
        "/undo  forget your last message and my answer (steps already done on the PC stay done)\n"
        "⏸ Pause  the button under an answer: finishes the current step and saves a checkpoint (also /pause)\n"
        "/resume  pick up a paused project, even after /new\n"
        "/compact  summarize older messages now to free room (the circle in the pinned status shows how full)\n"
        "/pin  bring back the status line pinned at the top\n"
        "/export  this conversation as a file (do it before /new to keep a copy)\n"
        "/leaderboard  who used the assistant most (tokens, last 7 days)\n"
        "/limits  your token use today, and your daily limit if you have one\n"
        "/remind <when> <text>  a reminder, e.g. /remind 18:30 call mom, /remind in 2h check the oven, "
        "/remind weekdays 8:00 standup\n"
        "/schedule <when> <question>  I answer it then, e.g. /schedule daily 7:30 weather in Paris today\n"
        "/reminders  your reminders and scheduled tasks, with ✖ to delete\n\n"
        "Tips:\n"
        "• Voice messages work too: I turn them into text on the PC and show you what I heard.\n"
        "• Send photos, PDFs (up to 20 MB; scans too) or text files (code, logs, CSV, up to 120 KB; up to 5 photos at once) "
        "and ask about them; a caption becomes your question.\n"
        "• Or just ask: “remind me tomorrow at 9 to call the bank”, “every weekday at 8, give me the news "
        "headlines”. Times are on the owner's PC clock.\n"
        "• Start a /new conversation when you switch topics: answers get faster and more focused.\n"
        "• Long conversations are fine: the older part gets summarized automatically, so small details from "
        "early on can fade. Repeat what matters.\n"
        "• Answers are kept short for the phone. Ask for more detail or step by step when you want it.\n"
        "• I think before answering; easy questions barely slow down. For quick chat, /think off is faster.\n"
        "• When several people use it at once, answers take turns and you see your place in line. "
        "Messages you send while waiting are answered together. A long job lets waiting people in every few minutes.\n"
        f"• After {IDLE_TEXT} without messages the model sleeps; the next answer takes about a minute to start.\n"
        "• Conversations are saved on the owner's PC (photos aren't kept).")
ROLE_NAMES = {"standard": "a standard user", "admin": "an admin", "superadmin": "a super admin"}
ROLE_HELP = {
    "standard": "\n\nYour access: standard. I can search the web and read pages and links you send.",
    "admin": "\n\nYour access: admin. I can also use a browser for you: open sites, click, fill in forms, "
             "take screenshots (a fresh browser, no logins of yours).",
    "superadmin": "\n\nYour access: super admin. On top of the browser, I can work on the PC: run commands, read and "
                  "write files, send you files. How much I ask first is the conversation's mode, picked at /new:\n"
                  "/safe  every command and file change shows Run / Cancel first\n"
                  "/normal  looking around runs right away; changes ask\n"
                  "/unsafe  nothing asks\n/mode  which one is on",
}
HELP_ADMIN = ("\n\nAdmin:\n/off [note]  go offline: stops the model (frees the GPU) and tells people who message, "
              "with your note, e.g. /off gaming until 10pm\n"
              "/on  back online; people who tried meanwhile get a message\n"
              "/limit <role or person> <tokens>  daily token limits for roles and people below yours, e.g. "
              "/limit standard 300k or /limit Sam 1M; /limit Sam unlimited, /limit Sam off (back to their role's). "
              "/limits shows them all, with today's use")
HELP_OWNER = ("\n\nOwner:\n/users  who has access, their roles (Standard / Admin / Super admin buttons) and Remove; "
              "then the people you denied, with Allow buttons\n"
              "/allow <ID> [name]  let someone in by their Telegram ID (they see it when they message me)\n"
              f"/backup  save the chats now (it also happens every night; the newest {BACKUP_KEEP} are kept)")


MENU = [("new", "Start a new conversation"), ("stop", "Stop the answer being written"),
        ("retry", "Answer my last message again"), ("undo", "Forget my last message and the answer"),
        ("think", "Thinking before answering: /think on or off"), ("status", "Is the assistant running? How busy?"),
        ("compact", "Summarize older messages to free room"), ("pause", "Pause a long job, save a checkpoint"),
        ("resume", "Pick up a paused project"), ("pin", "Pin the live status line again"),
        ("leaderboard", "Who used the most tokens, last 7 days"), ("limits", "My token use today and my limit"),
        ("remind", "Set a reminder"), ("reminders", "My reminders and scheduled tasks"),
        ("export", "This conversation as a file"),
        ("help", "What I can do")]
MENU_SUPER = [("mode", "PC mode: how much PC work asks first"), ("safe", "PC mode: every command asks"),
              ("normal", "PC mode: only changes ask"), ("unsafe", "PC mode: nothing asks")]
MENU_ADMIN = [("off", "Go offline: stop the model, free the GPU"), ("on", "Back online"),
              ("limit", "Daily token limits: set them")]
MENU_OWNER = [("users", "Who has access: roles, remove, denied"), ("allow", "Let someone in by Telegram ID"),
              ("backup", "Back up the chats now")]
menus, menu_tried = {}, {}                          # uid -> the menu set for their chat / when setting it failed
menu_lock = threading.Lock()


def menu_for(uid):
    items = MENU + (MENU_SUPER if cfg.tool_role(uid) == "superadmin" else []) + \
        (MENU_ADMIN if cfg.can_switch(uid) else []) + (MENU_OWNER if uid in cfg.owners else [])
    return [{"command": c, "description": d} for c, d in items]


def sync_menus():
    """Each person's "/" menu lists what their role may use (Telegram's per-chat command lists); everyone else
    gets MENU. Run at the start and every 15 s, so a role change (button or bot.cmd) shows within seconds."""
    with menu_lock:
        people = cfg.owners | set(cfg.users)
        for uid in sorted(people):
            want = menu_for(uid)
            if menus.get(uid) == want or time.time() - menu_tried.get(uid, 0) < 600:
                continue
            if quiet("setMyCommands", commands=want, scope={"type": "chat", "chat_id": uid}) is None:
                menu_tried[uid] = time.time()       # e.g. they never opened the bot: try again in 10 min
            else:
                menus[uid] = want
        for uid in [u for u in menus if u not in people]:
            if quiet("deleteMyCommands", scope={"type": "chat", "chat_id": uid}) is not None:
                menus.pop(uid)


def parse_command(text):
    if not text.startswith("/"):
        return None, text
    head, _, arg = text.partition(" ")
    return head.split("@")[0].lower(), arg.strip()


def status_text(chat_id=None):
    up = healthy()
    lines = [f"Assistant: {'running (' + model_name() + ')' if up else 'stopped'}"]
    if cfg.paused:
        lines.append("Switched off by the owner")
    elif not up:
        lines.append("It starts by itself when you send a message (about a minute)")
    if up:
        try:
            idle = (time.time() - ACTIVITY.stat().st_mtime) / 60
            lines.append(f"Stops itself after {IDLE_MINUTES} min without messages (~{max(0, IDLE_MINUTES - idle):.0f} left)")
        except OSError:
            pass
    with line_lock:
        n = len(waiting) + (current is not None) + len(aside)
    lines.append(f"Busy: {n} conversation(s) being answered or waiting" if n else "Not busy")
    with line_lock:
        api = [t for t in waiting + [current] if t and t.get("api")]
    if api:
        lines.append(f"({api[0]['name']} is taking turns too)")
    s = sessions.get(chat_id)
    if s:
        size = chars(s["messages"][1:])
        lines.append(f"Context: {context_line(chat_id)} (auto-compacts at 100%; /compact does it now)")
        lines.append(f"This conversation: {len(s['messages']) - 1} messages, about {size // 3500 + 1}k tokens"
                     + (f" (earlier part summarized {s['compacted']}x)" if s.get("compacted") else "")
                     + ". /new starts over.")
        lines.append("Thinking: " + ("on (/think turns it off)" if s["think"] else "off (/think turns it on)"))
        if chat_id is not None and cfg.tool_role(chat_id) == "superadmin":
            lines.append(f"PC mode: {modes.label(pc_mode(chat_id))} (/mode to change)")
    return "\n".join(lines)


def build_content(msg, chat_id):
    """User content for the model, or None (after a reply) if the message type isn't supported."""
    text = (msg.get("text") or msg.get("caption") or "").strip()
    image = lambda data, mime: {"type": "image_url",  # noqa: E731
                                "image_url": {"url": f"data:{mime};base64," + base64.b64encode(data).decode()}}
    if msg.get("photo"):
        return [image(download(msg["photo"][-1]["file_id"]), "image/jpeg"),   # last = largest size
                {"type": "text", "text": text or "What is in this picture?"}]
    doc = msg.get("document")
    if doc:
        name, mime = doc.get("file_name", "file"), doc.get("mime_type", "")
        if mime.startswith("image/"):
            return [image(download(doc["file_id"]), mime), {"type": "text", "text": text or "What is in this picture?"}]
        if mime == "application/pdf" or Path(name).suffix.lower() == ".pdf":
            if doc.get("file_size", 0) > MAX_PDF:
                send(chat_id, f"That PDF is too big for me (Telegram lets me download up to {MAX_PDF // 1_000_000} MB)."); return None
            try:                                    # text (cut like a text file), or pictures of a scan's pages
                body, pages = pdfs.read(download(doc["file_id"]), MAX_TEXT_FILE, MAX_PHOTOS)
            except pdfs.PdfError as e:
                send(chat_id, f"I couldn't read that PDF: {e}."); return None
            ask = f"--- file: {name} ---\n{body}\n--- end of file ---\n\n{text or 'Summarize this document.'}"
            return [image(p, "image/jpeg") for p in pages] + [{"type": "text", "text": ask}] if pages else ask
        if mime.startswith("text/") or Path(name).suffix.lower() in TEXT_EXT:
            if doc.get("file_size", 0) > MAX_TEXT_FILE:
                send(chat_id, f"That file is too big for me (limit {MAX_TEXT_FILE // 1000} KB)."); return None
            body = download(doc["file_id"]).decode("utf-8", "replace")
            return f"--- file: {name} ---\n{body}\n--- end of file ---\n\n{text or 'Summarize this file.'}"
    if text:
        return text
    send(chat_id, "I can read text, photos, PDFs, voice messages, and text files.")
    return None


def ask_owners(uid, who):
    """Send each owner an Allow / Deny request for an unknown user (once per user per bot run)."""
    if not cfg.owners:
        print(f"\n{who} (ID {uid}) messaged the bot. To make them the owner:  bot.cmd --owner {uid}\n", flush=True)
        return
    kb = {"inline_keyboard": [[{"text": "✅ Allow", "callback_data": f"allow:{uid}"},
                               {"text": "✖ Deny", "callback_data": f"deny:{uid}"}]]}
    for o in cfg.owners:
        quiet("sendMessage", chat_id=o, text=f"{who} (ID {uid}) wants to use the assistant.", reply_markup=kb)


asked = {}                                          # uid -> display name, for unknown users this run


def handle_message(msg):
    chat_id, user = msg["chat"]["id"], msg.get("from", {})
    if msg["chat"].get("type", "private") != "private":   # groups/channels: answers would be public there
        log("left-group", chat=chat_id)
        quiet("leaveChat", chat_id=chat_id)
        return
    uid, name = user.get("id"), user.get("first_name") or user.get("username") or "there"
    cmd, arg = parse_command((msg.get("text") or "").strip())
    cfg.reload()
    role = cfg.role(uid)
    if role is None:
        if uid in cfg.denied:
            send(chat_id, "Sorry, this is a private assistant."); return
        who = (user.get("first_name", "") + (" @" + user["username"] if user.get("username") else "")).strip() or str(uid)
        log("access-request", uid=uid)
        if uid not in asked:
            asked[uid] = user.get("first_name") or who
            ask_owners(uid, who)
        send(chat_id, f"This is a private assistant. I've asked the owner to let you in; you'll get a message here "
                      f"when they do.\n\nYour Telegram ID: {uid}")
        return
    owner, switch = role == "owner", cfg.can_switch(uid)
    want_pin(chat_id)
    superadmin = cfg.tool_role(uid) == "superadmin"
    if cmd == "/start":                             # what Telegram sends when someone first opens the bot
        send(chat_id, f"Hi {name}. " + QUICK)
        if superadmin:
            ask_mode(chat_id, sessions.get(chat_id, {}).get("mode"))
        return
    if cmd == "/help":
        send(chat_id, HELP + ROLE_HELP[cfg.tool_role(uid)] + (HELP_ADMIN if switch else "") +
             (HELP_OWNER if owner else "")); return
    if cmd in ("/new", "/reset"):
        new_conversation(chat_id, name)
        browser_closing.add(chat_id)
        send(chat_id, "New conversation started; I don't remember the previous one.\n\n" + QUICK)
        if superadmin:
            ask_mode(chat_id)
        return
    if cmd == "/export":
        export(chat_id, name); return
    if cmd in ("/leaderboard", "/top"):
        send(chat_id, leaderboard_text(uid)); return
    if cmd == "/limits":
        send(chat_id, limits_text(uid)); return
    if cmd in ("/remind", "/schedule"):
        use = SCHEDULE_USE if cmd == "/schedule" else REMIND_USE
        if not arg.strip():
            send(chat_id, use); return
        try:
            when, text = schedtime.split_when(arg)
        except ValueError as err:
            send(chat_id, f"{err}\n\n{use}"); return
        e, err = add_schedule(chat_id, uid, name, when, text, cmd == "/schedule")
        send(chat_id, err or schedule_done_text(e)); return
    if cmd == "/reminders":
        send(chat_id, *schedules_view(chat_id)); return
    if cmd == "/limit":
        if cfg.rank(uid) < 2:
            send(chat_id, "Only admins and above can set limits. /limits shows yours."); return
        send(chat_id, set_limit(uid, arg) if arg.strip() else limits_text(uid)); return
    if cmd == "/pin":
        want_pin(chat_id, fresh=True)
        send(chat_id, "📌 The status line is pinned at the top of this chat again."); return
    if cmd == "/compact":
        if cfg.paused:
            send(chat_id, offline_text(switch)); return
        s = session(chat_id, name)
        if chars(s["messages"][1:]) < 3000:
            send(chat_id, f"Nothing to compact yet ({context_line(chat_id)})."); return
        with line_lock:
            queued = any(w["chat_id"] == chat_id and w.get("kind") == "compact" for w in waiting)
        if queued:
            send(chat_id, "Compaction is already in line."); return
        enqueue(chat_id, uid, name, switch, None, kind="compact")
        return
    if cmd in ("/stop", "/cancel"):
        t = running_turn(chat_id)
        if t:
            t["cancel"] = True
            send(chat_id, "■ Stopping."); return
        with line_lock:                             # not started yet: take it out of the line
            mine = [w for w in waiting if not w.get("api") and w["chat_id"] == chat_id]
            for w in mine:
                waiting.remove(w)
        if not mine:
            send(chat_id, "Nothing is running or waiting here."); return
        save_line()
        for w in mine:
            if w["status_id"]:
                quiet("deleteMessage", chat_id=chat_id, message_id=w["status_id"])
        refresh_waiting()
        send(chat_id, "■ Withdrawn: your message that was waiting in line won't be answered."); return
    if cmd in ("/retry", "/undo"):
        retry_or_undo(chat_id, uid, name, switch, cmd == "/retry"); return
    if cmd == "/pause":
        t = running_turn(chat_id)
        if t:
            t["pause"] = True
            send(chat_id, "⏸ Pausing after the current step, then saving a checkpoint.")
        else:
            send(chat_id, "Nothing is running here to pause. /resume lists paused projects.")
        return
    if cmd == "/resume":
        files = checkpoint_files(chat_id)
        if not files:
            send(chat_id, "No paused projects yet. Tap ⏸ Pause under an answer to save one."); return
        if not arg:
            list_checkpoints(chat_id, files); return
        hits = [f for f in files if arg.lower() in f.stem or arg.lower() in checkpoint_title(f).lower()]
        if len(hits) == 1:
            resume(chat_id, name, hits[0])
        else:
            list_checkpoints(chat_id, hits or files, f"Several match “{arg}”:" if hits else f"None match “{arg}”. Paused projects:")
        return
    if cmd in ("/safe", "/normal", "/unsafe", "/mode") and not superadmin:
        send(chat_id, "Only super admins can do that (it's about running commands on the PC)."); return
    if cmd == "/mode":
        session(chat_id, name)
        ask_mode(chat_id, pc_mode(chat_id)); return
    if cmd in ("/safe", "/normal", "/unsafe"):
        send(chat_id, set_mode(chat_id, name, cmd[1:])); return
    if cmd == "/think":
        want = {"on": True, "off": False, "": None}.get(arg.lower(), "?")
        if want == "?":
            send(chat_id, "/think on, /think off, or just /think to switch."); return
        s = session(chat_id, name)
        s["think"], s["think_chosen"] = (not s["think"]) if want is None else want, True
        save_session(chat_id)
        send(chat_id, "Thinking on: I think before answering (better on hard questions, a little slower)."
             if s["think"] else "Thinking off: faster answers, weaker on hard questions. /think turns it back on.")
        return
    if cmd == "/status":
        session(chat_id, name)
        send(chat_id, status_text(chat_id) + f"\nYour access: {ROLE_NAMES[cfg.tool_role(uid)]}"
             + ("\nWeb search: " + ("on" if web.brave_key() else "not set up on the PC yet (links still work)"))); return
    if cmd in ("/on", "/off") and not switch:
        send(chat_id, "Only admins can do that."); return
    if cmd in ("/users", "/allow", "/backup") and not owner:
        send(chat_id, "Only the owner can do that."); return
    if cmd == "/allow":
        m = re.fullmatch(r"(-?\d{5,15})(?:\s+(.{1,60}))?", arg.strip())
        if not m:
            send(chat_id, "Use /allow <Telegram ID> [name], e.g. /allow 123456789 Sam. People see their ID when "
                          "they message me without access; /users lists the people you denied."); return
        send(chat_id, allow_person(int(m.group(1)), (m.group(2) or "").strip(), uid)); return
    if cmd == "/backup":
        try:
            f, n = backup()
            send(chat_id, f"💾 Saved {n} files ({f.stat().st_size / 1024:,.0f} KB) to {f} on the PC. This also "
                          f"happens every night; the newest {BACKUP_KEEP} are kept.")
        except (OSError, zipfile.BadZipFile) as e:
            log("backup-failed", err=type(e).__name__)
            send(chat_id, f"The backup didn't work ({type(e).__name__}). See the bot log on the PC.")
        return
    if cmd == "/on":
        told = len(cfg.notify_back)
        cfg.paused, cfg.note = False, ""; cfg.save()
        sync_offline_switch()
        def go():
            if healthy():
                send(chat_id, "🟢 Online."); return
            send(chat_id, "🟢 Online" + (f"; told {told} person(s) it's back" if told else "") +
                 ". Starting the model, about a minute...")
            ok, secs = start_server()
            send(chat_id, f"Ready (started in {secs:.0f} s)." if ok else
                 r"The model did not start. See D:\llm\logs\telegram-autostart.log on the PC.")
        threading.Thread(target=go, daemon=True).start(); return
    if cmd == "/off":
        cfg.paused, cfg.note = True, arg; cfg.save()
        sync_offline_switch()                       # ends the current answer, empties the line, tells people
        was = stop_server()
        send(chat_id, "🔴 Offline" + (": the model is stopped and the GPU is free." if was else ".") +
             " People who message get told" + (f" (with your note: {arg})" if arg else "") +
             ". /on brings it back and tells them."); return
    if cmd == "/users":
        if not cfg.users:
            send(chat_id, "Only you have access. People who message the bot ask you for access.")
        for k, v in cfg.users.items():
            send(chat_id, f"{v} ({k}): {ROLE_NAMES[cfg.tool_role(k)]}", markup=users_keyboard(k))
        if cfg.denied:
            send(chat_id, *denied_view())
        return
    if cmd:
        send(chat_id, "Unknown command. /help lists them."); return
    if cfg.paused:                                  # don't queue: say so right away
        send(chat_id, offline_text(switch))
        if not switch:
            remember_for_back(chat_id)
        return
    if msg.get("voice") or msg.get("audio") or msg.get("video_note"):   # transcribing takes seconds: not here
        threading.Thread(target=voice_turn, args=(msg, chat_id, uid, name, switch), daemon=True).start()
        return
    content = build_content(msg, chat_id)
    if content is not None:
        enqueue(chat_id, uid, name, switch, content)


BOT_NAME, BOT_USERNAME = "Assistant", ""             # from getMe at the start


def export_text(chat_id, name):
    """(Markdown, number of messages) for /export: the summary of the older part if the chat was compacted,
    then every message. Photos are notes ("[1 photo(s) shared here]"); the bot's internal marks are left out."""
    msgs = without_images(session(chat_id, name)["messages"])
    head = msgs[0]["content"] if msgs and msgs[0]["role"] == "system" else ""
    out = [f"# Conversation with {BOT_NAME}", "", f"Exported {time.strftime('%Y-%m-%d %H:%M')} for {name}."]
    if SUMMARY_HEAD in head:
        out += ["", "## Earlier part (summarized when the conversation got long)", "", head.split(SUMMARY_HEAD, 1)[1].strip()]
    n = 0
    for m in msgs[1:]:
        text = m["content"].replace(WEB_MARK, "").replace(STEPS_MARK, "").strip() if isinstance(m["content"], str) else ""
        if m["role"] in ("user", "assistant") and text:
            n += 1
            out += ["", f"## {name if m['role'] == 'user' else BOT_NAME}", "", text]
    return "\n".join(out) + "\n", n


def export(chat_id, name):
    text, n = export_text(chat_id, name)
    if not n:
        send(chat_id, "Nothing to export yet: this conversation is empty."); return
    try:
        upload(chat_id, f"conversation-{time.strftime('%Y-%m-%d-%H%M')}.md", text.encode("utf-8"),
               caption=f"This conversation: {n} messages" +
               (", after a summary of the older part." if SUMMARY_HEAD in session(chat_id, name)["messages"][0]["content"] else "."))
        log("export", chat=chat_id, messages=n)
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        log("export-failed", chat=chat_id, err=type(e).__name__)
        send(chat_id, "Sending the file didn't work. Try /export again in a minute.")


def allow_person(target, nm, by):
    """Let someone in as a standard user (the Allow buttons, /allow). Returns the owner's confirmation."""
    if target in cfg.owners:
        return f"{target} is an owner already."
    if target in cfg.users:
        return f"{cfg.users[target]} ({target}) has access already; /users changes roles."
    nm = nm or asked.get(target) or cfg.denied_names.get(target) or str(target)
    cfg.users[target] = nm; cfg.denied.discard(target); cfg.denied_names.pop(target, None); cfg.save()
    log("allowed", uid=target, by=by)
    told = send(target, "You now have access. " + QUICK) is not None
    threading.Thread(target=sync_menus, daemon=True).start()
    return (f"✅ Allowed {nm} ({target}) as a standard user." + ("" if told else
            f" I couldn't message them: they haven't opened the bot yet. Tell them to open @{BOT_USERNAME} and say hi."))


def denied_view():
    """(text, buttons) for the people the owner denied, newest IDs last; buttons let them in."""
    ids = sorted(cfg.denied)
    if not ids:
        return "Nobody is denied now.", None
    rows = [[{"text": f"✅ Allow {cfg.denied_names.get(i) or i} ({i})"[:60], "callback_data": f"undeny:{i}"}] for i in ids[-20:]]
    return (f"Denied ({len(ids)}" + (", the newest 20 shown" if len(ids) > 20 else "") + "). Tap to let someone in:",
            {"inline_keyboard": rows})


# ---------- nightly backup of the chats ----------
backup_tried = 0.0


def read_retry(path):
    """A file's bytes, tried again for up to a second while the bot renames a new version over it."""
    for i in range(20):
        try:
            return Path(path).read_bytes()
        except PermissionError:
            if i == 19:
                raise
            time.sleep(0.05)


def backup():
    """Zip the chats folder (conversations, checkpoints, the line, usage) and config.json into
    BACKUP_DIR\\albert-chats-<date>.zip, then keep the newest BACKUP_KEEP. The token and the Brave key stay out.
    Returns (zip path, number of files)."""
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    target = BACKUP_DIR / f"albert-chats-{time.strftime('%Y-%m-%d')}.zip"
    tmp = target.with_name(target.name + ".tmp")
    n = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(CHATS.rglob("*")) + [CONFIG_FILE]:
            if f.suffix == ".tmp" or not f.is_file():
                continue
            try:
                data, when = read_retry(f), time.localtime(f.stat().st_mtime)[:6]
            except FileNotFoundError:               # e.g. a job's step record, deleted as its answer ended
                continue
            zi = zipfile.ZipInfo(f.relative_to(CHATS.parent).as_posix() if f != CONFIG_FILE else "config.json", when)
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, data)
            n += 1
    replace_file(tmp, target)
    old = sorted(BACKUP_DIR.glob("albert-chats-????-??-??.zip"))[:-BACKUP_KEEP]
    for f in old:
        f.unlink()
    log("backup", files=n, bytes=target.stat().st_size, removed=len(old))
    return target, n


def backup_due():
    """Called every 15 s: once a day after BACKUP_HOUR; a failure is tried again an hour later."""
    global backup_tried
    if time.localtime().tm_hour < BACKUP_HOUR or time.time() - backup_tried < 3600:
        return
    if (BACKUP_DIR / f"albert-chats-{time.strftime('%Y-%m-%d')}.zip").exists():
        return
    backup_tried = time.time()
    try:
        backup()
    except (OSError, zipfile.BadZipFile) as e:
        log("backup-failed", err=type(e).__name__)


def chat_busy(chat_id):
    with line_lock:
        return any(t and not t.get("api") and t["chat_id"] == chat_id for t in [current] + aside + waiting)


def retry_or_undo(chat_id, uid, name, switch, retry):
    """/retry: the last message again (the one that failed, else the last one answered); /undo: forget it.
    The answer being replaced is dropped from the conversation; what its tool steps did stays done, so a retry
    tells the model which steps already ran."""
    if chat_busy(chat_id):
        send(chat_id, "An answer is still running or waiting here: /stop it first."); return
    if retry and over_limit(uid):                   # before the conversation changes
        send(chat_id, limit_reached_text(uid)); return
    s = session(chat_id, name)
    msgs, failed = s["messages"], s.get("failed")
    i = len(msgs) - 1
    while i > 0 and msgs[i]["role"] != "user":
        i -= 1
    if failed is None and i <= 0:
        send(chat_id, "Nothing to " + ("answer again" if retry else "undo") + " yet."); return
    content = failed if failed is not None else msgs[i]["content"]
    if retry and isinstance(content, str) and re.match(r"\[\d+ photo\(s\) shared here\]", content):
        send(chat_id, "That message had a photo, and photos aren't kept after a restart: send it again."); return
    acts = s.get("last_actions") or []
    if failed is not None:
        s.pop("failed")
    else:
        del msgs[i:]
    s["last_actions"] = []
    save_session(chat_id)
    log("retry" if retry else "undo", chat=chat_id)
    if not retry:
        send(chat_id, ("↩️ Forgot your last message" + ("." if failed is not None else " and my answer.")) +
             (f" The {len(acts)} step(s) it took on the PC or the web stay done." if acts else "")); return
    if acts:                                        # the model doesn't see the dropped answer's steps otherwise
        note = ("(Asked again with /retry. The previous answer to this was dropped, but its steps already ran and "
                "may have changed things; check before repeating any:\n" + "\n".join(f"- {a}" for a in acts[-20:]) + ")\n\n")
        content = ([*content[:-1], {"type": "text", "text": note + content[-1]["text"]}]
                   if isinstance(content, list) else note + content)
    enqueue(chat_id, uid, name, switch, content)


def users_keyboard(uid):
    now = cfg.tool_role(uid)
    row = [{"text": ("• " if now == r else "") + label, "callback_data": f"role:{uid}:{r}"}
           for r, label in (("standard", "Standard"), ("admin", "Admin"), ("superadmin", "Super admin"))]
    return {"inline_keyboard": [row, [{"text": "Remove", "callback_data": f"remove:{uid}"}]]}


def handle_button(q):
    data, uid = q.get("data", ""), q["from"]["id"]
    m = q.get("message") or {}
    chat_id, mid = m.get("chat", {}).get("id"), m.get("message_id")
    cfg.reload()
    if data in ("stop", "pause"):
        t = running_turn(chat_id)
        if t and mid in getattr(t.get("live"), "msg_ids", [mid]) \
                and (uid == t["uid"] or uid in cfg.owners or chat_id == uid):
            t["cancel" if data == "stop" else "pause"] = True
            quiet("answerCallbackQuery", callback_query_id=q["id"],
                  text="Stopping" if data == "stop" else "Pausing after this step, then saving a checkpoint")
        else:
            quiet("answerCallbackQuery", callback_query_id=q["id"], text="That answer is already finished")
        return
    if data.startswith("unsched:") and chat_id == uid:   # the ✖ buttons under /reminders, own chat only
        gone = delete_schedule(chat_id, data.split(":", 1)[1])
        quiet("answerCallbackQuery", callback_query_id=q["id"], text="Deleted" if gone else "Already gone")
        text, kb = schedules_view(chat_id)
        quiet("editMessageText", chat_id=chat_id, message_id=mid, text=text, **({"reply_markup": kb} if kb else {}))
        return
    if data.startswith(("resume:", "forget:")) and chat_id == uid:   # paused projects, own chat only
        stem = data.split(":", 1)[1]
        f = CHECKPOINTS / str(chat_id) / f"{stem}.md"
        if not re.fullmatch(r"[a-z0-9-]{1,40}", stem) or not f.is_file():
            quiet("answerCallbackQuery", callback_query_id=q["id"], text="That checkpoint is gone"); return
        quiet("answerCallbackQuery", callback_query_id=q["id"])
        if data.startswith("resume:"):
            resume(chat_id, q["from"].get("first_name") or "there", f)
        else:
            title = checkpoint_title(f); f.unlink()
            log("checkpoint-deleted", chat=chat_id)
            quiet("editMessageText", chat_id=chat_id, message_id=mid, text=f"🗑 Deleted the checkpoint “{title}”.")
        return
    if data.startswith("mode:"):                     # the mode question (super admins, their own chat)
        mode = data[5:]
        if mode in modes.MODES and chat_id == uid and cfg.tool_role(uid) == "superadmin":
            text = set_mode(chat_id, q["from"].get("first_name") or "there", mode)
            quiet("editMessageText", chat_id=chat_id, message_id=mid, text=text + "\nSwitch any time: /safe /normal /unsafe")
            quiet("answerCallbackQuery", callback_query_id=q["id"], text=modes.label(mode))
        else:
            quiet("answerCallbackQuery", callback_query_id=q["id"], text="Only super admins can do that")
        return
    if data.startswith(("ok:", "no:", "all:")):      # Run / Cancel on a command or file change
        answer, _, token = data.partition(":")
        c = confirms.get(token)
        if c and uid == c["uid"] and not c["event"].is_set() and (answer != "all" or c["offered"]):
            c["ok"], c["trust"] = answer != "no", answer == "all"
            c["event"].set()
            quiet("answerCallbackQuery", callback_query_id=q["id"], text="Cancelled" if not c["ok"] else
                  "Approved: runs after the question I'm answering now" if aside else "Running")
        else:
            quiet("answerCallbackQuery", callback_query_id=q["id"], text="That request is no longer waiting")
        return
    if uid not in cfg.owners:
        quiet("answerCallbackQuery", callback_query_id=q["id"], text="Only the owner can do that"); return
    action, _, target = data.partition(":")
    target, _, new_role = target.partition(":")
    target = int(target) if target.lstrip("-").isdigit() else None
    if target is None:
        return
    nm = asked.get(target) or cfg.users.get(target) or cfg.denied_names.get(target) or str(target)
    if action == "allow":
        quiet("editMessageText", chat_id=chat_id, message_id=mid, text=allow_person(target, nm, uid))
    elif action == "undeny":                        # from the denied list under /users
        done = allow_person(target, nm, uid)
        text, kb = denied_view()
        quiet("editMessageText", chat_id=chat_id, message_id=mid, text=text, **({"reply_markup": kb} if kb else {}))
        send(chat_id, done)
    elif action == "deny":
        cfg.denied.add(target); cfg.denied_names[target] = nm; cfg.save()
        log("denied", uid=target, by=uid)
        quiet("editMessageText", chat_id=chat_id, message_id=mid,
              text=f"✖ Denied {nm} ({target}). To let them in later: /allow {target}, or the list under /users.")
    elif action == "role" and new_role in toolbox.ROLES and target in cfg.users:
        cfg.roles.pop(target, None) if new_role == "standard" else cfg.roles.__setitem__(target, new_role)
        cfg.save()
        log("role", uid=target, role=new_role, by=uid)
        quiet("editMessageText", chat_id=chat_id, message_id=mid, text=f"{nm} ({target}): {ROLE_NAMES[new_role]}",
              reply_markup=users_keyboard(target))
        session(target, nm)["mode"] = None          # a mode never carries over a role change
        save_session(target)
        send(target, "Your access changed:" + ROLE_HELP[new_role].replace("\n\nYour access:", ""))
        if new_role == "superadmin":
            ask_mode(target)
        threading.Thread(target=sync_menus, daemon=True).start()
    elif action == "remove":
        cfg.users.pop(target, None); cfg.roles.pop(target, None); cfg.save()
        log("removed", uid=target, by=uid)
        quiet("editMessageText", chat_id=chat_id, message_id=mid, text=f"Removed {nm} ({target}).")
        threading.Thread(target=sync_menus, daemon=True).start()
    quiet("answerCallbackQuery", callback_query_id=q["id"])


def load_token():
    tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not tok and TOKEN_FILE.exists():
        tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
    return tok


def main():
    global TOKEN, API
    tok = load_token()
    if not tok:
        sys.exit("No bot token. In Telegram, message @BotFather, send /newbot, and paste the token it gives "
                 f"you into {TOKEN_FILE} (one line). Then run this again.")
    TOKEN, API = tok, f"https://api.telegram.org/bot{tok}"
    try:
        me = tg("getMe")
    except urllib.error.HTTPError as e:
        sys.exit(f"Telegram rejected the token in {TOKEN_FILE} (HTTP {e.code}). Check it with @BotFather.")
    PID_FILE.write_text(str(os.getpid()))
    global BOT_NAME, BOT_USERNAME
    BOT_NAME, BOT_USERNAME = me.get("first_name") or BOT_NAME, me["username"]
    log("bot-up", bot="@" + me["username"], owners=len(cfg.owners), users=len(cfg.users), paused=cfg.paused)
    if not cfg.owners:
        print(f"\nNo owner yet. Message @{me['username']} in Telegram; this window shows your ID and the "
              "command to run.\n", flush=True)
    quiet("setMyCommands", commands=[{"command": c, "description": d} for c, d in MENU])   # everyone
    threading.Thread(target=sync_menus, daemon=True).start()                            # per role, see menu_for
    global announced
    announced = cfg.paused
    set_profile_line()
    load_pins()
    try:
        recover_after_restart()
    except Exception as e:                          # noqa: BLE001 - never block the start
        log("recover-error", err=type(e).__name__)
    for target in (worker, ticker, watch_offline_switch, serve_gate, status_loop):
        threading.Thread(target=target, daemon=True).start()
    offset, backoff, started = None, 1, time.time()
    while True:
        try:
            updates = tg("getUpdates", http_timeout=70, timeout=50, offset=offset,
                         allowed_updates=["message", "callback_query"])
            backoff = 1
        except urllib.error.HTTPError as e:
            if e.code == 409:
                # Right after a restart this is the old copy's last poll, which Telegram keeps open up to ~50 s.
                if time.time() - started < 120:
                    time.sleep(5); continue
                global DUPLICATE
                DUPLICATE = True
                sys.exit("Another copy of this bot is already running (Telegram allows one). Stop it first.")
            log("poll-error", code=e.code); time.sleep(backoff); backoff = min(backoff * 2, 60); continue
        except (urllib.error.URLError, OSError, ValueError, RuntimeError, http.client.HTTPException) as e:
            log("poll-error", err=type(e).__name__); time.sleep(backoff); backoff = min(backoff * 2, 60); continue
        for u in updates:
            offset = u["update_id"] + 1
            try:
                if "message" in u:
                    handle_message(u["message"])
                elif "callback_query" in u:
                    handle_button(u["callback_query"])
            except Exception as e:                  # noqa: BLE001 - one bad update must not stop the bot
                log("handle-error", err=type(e).__name__)


if __name__ == "__main__":
    if sys.stdout is None or sys.stderr is None:    # started hidden (logon task, pythonw): no console
        sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")
    for stream in (sys.stdout, sys.stderr):        # names with emoji must not crash a Windows console
        stream.reconfigure(errors="replace")
    if not cli(sys.argv[1:]):
        try:
            main()
        except KeyboardInterrupt:
            pass
        except SystemExit as e:                     # e.g. no token: keep the reason where a hidden run can be read
            log("bot-exit", reason=json.dumps(str(e.code)))
            raise
        finally:
            try:
                if PID_FILE.read_text() == str(os.getpid()):
                    PID_FILE.unlink()
            except OSError:
                pass
            if API and not DUPLICATE:               # the bot is going away: say so on its profile
                quiet("setMyShortDescription", short_description="🔴 Offline: the assistant's PC program isn't running.")
