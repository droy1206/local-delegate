# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""ai: talk to the local model from any terminal. Standard library only.

  ai                          interactive chat (multi-turn; /reset, /think, /exit)
  ai "question"               one answer, streamed
  ai -f notes.txt "summarize" attach a text file (repeatable)
  ai -i photo.jpg "what is this?"   attach an image (needs a server with vision)
  type log.txt | ai "what failed?"  stdin is attached too
  ai --think "hard question"  let the model reason first (slower, better on hard problems)

Goes through the Telegram bot's gate (127.0.0.1:8090) when the bot runs: you take turns with Telegram users
and Claude Code, the bot starts the model when needed, and nothing starts it while it is switched off (/off).
Without the bot, it starts the server itself (start-llm.ps1, default model), unless the bot's config says /off.
The server still stops 2 hours after the last message. LOCAL_LLM_URL: talk to that server directly instead.
"""
import argparse
import base64
import json
import mimetypes
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

URL = os.environ.get("LOCAL_LLM_URL", "http://127.0.0.1:8089")
GATE = os.environ.get("LOCAL_LLM_GATE_URL", "http://127.0.0.1:8090")
CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "telegram", "config.json")
ACTIVITY = r"D:\llm\logs\last-activity"
START = r"D:\llm\local-delegate\start-llm.ps1"
SYSTEM = ("You are a helpful assistant running locally on the user's Windows PC (PowerShell terminal). "
          "Be direct and concise. Use Markdown only where it helps (code blocks for code and commands).")
DIM, RESET = ("\x1b[2m", "\x1b[0m") if sys.stdout.isatty() else ("", "")


def touch():
    try:
        os.utime(ACTIVITY, None)
    except OSError:
        pass


def healthy() -> bool:
    try:
        with urllib.request.urlopen(URL + "/health", timeout=2) as r:
            return json.load(r).get("status") == "ok"
    except (urllib.error.URLError, OSError, ValueError):
        return False


def ensure_server():
    touch()
    if healthy():
        return
    print(f"{DIM}(starting the local model, ~15-60 s){RESET}", file=sys.stderr, flush=True)
    # No pipes: the idle watcher start-llm spawns would inherit them and keep this process waiting.
    subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", START],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if not healthy():
        sys.exit(r"Local model did not start. See D:\llm\logs\llama-server.log")


def gate():
    """The bot's gate: {"paused", "note", "busy"}; None if the bot isn't running (or LOCAL_LLM_URL is set)."""
    if os.environ.get("LOCAL_LLM_URL"):
        return None
    try:
        with urllib.request.urlopen(GATE + "/gate", timeout=3) as r:
            return json.load(r)
    except (urllib.error.URLError, OSError, ValueError):
        return None


def switched_off():
    """/off from Telegram, from the bot's config: for when the bot itself isn't running."""
    try:
        with open(CONFIG, encoding="utf-8") as f:
            d = json.load(f)
        return bool(d.get("paused")), d.get("offline_note", "")
    except (OSError, ValueError, AttributeError):
        return False, ""


def connect() -> str:
    """Where requests go: the gate if the bot runs, else the server itself (started if needed). Exits while the
    model is switched off."""
    g = gate()
    paused, note = (bool(g.get("paused")), g.get("note", "")) if g else switched_off()
    if paused and not os.environ.get("LOCAL_LLM_URL"):
        sys.exit("The local model is switched off from Telegram (/off)" + (f": {note}" if note else "") +
                 ". /on in Telegram turns it back on.")
    if g is not None:
        if g.get("busy"):
            print(f"{DIM}({g['busy']} ahead in the bot's line: Telegram and Claude Code take turns with you){RESET}",
                  file=sys.stderr, flush=True)
        return GATE
    ensure_server()
    return URL


def has_vision() -> bool:
    try:
        with urllib.request.urlopen(URL + "/props", timeout=5) as r:
            return bool(json.load(r).get("modalities", {}).get("vision"))
    except (urllib.error.URLError, OSError, ValueError):
        return False


def stream(messages, think: bool, server: str = URL) -> str:
    """Send the conversation, print the answer as it arrives, return it."""
    touch()
    body = {"messages": messages, "stream": True, "max_tokens": 16384 if think else 4096,
            "chat_template_kwargs": {"enable_thinking": think},
            # Qwen's recommended sampling (thinking / non-thinking)
            **({"temperature": 1.0, "top_p": 0.95, "top_k": 20} if think else
               {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5})}
    req = urllib.request.Request(server + "/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "X-Client": "ai (terminal)"})
    answer, thinking_shown, last_touch = [], False, time.time()
    try:
        with urllib.request.urlopen(req, timeout=3600) as r:
            for raw in r:
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data: ") or line == "data: [DONE]":
                    continue
                choices = json.loads(line[6:]).get("choices") or [{}]   # the last chunk may carry only counts
                delta = choices[0].get("delta") or {}
                if delta.get("reasoning_content"):
                    if not thinking_shown:
                        print(f"{DIM}thinking: ", end="", flush=True)
                        thinking_shown = True
                    print(delta["reasoning_content"], end="", flush=True)
                if delta.get("content"):
                    if thinking_shown:
                        print(f"{RESET}\n", flush=True)
                        thinking_shown = False
                    answer.append(delta["content"])
                    print(delta["content"], end="", flush=True)
                if time.time() - last_touch > 60:     # long answers: keep the idle watcher away
                    touch(); last_touch = time.time()
    except KeyboardInterrupt:
        print(f"{RESET}\n(stopped)", flush=True)
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read()).get("error", {}).get("message", "")
        except (ValueError, AttributeError):
            why = ""
        print(f"{RESET}\n(error {e.code}" + (f": {why}" if why else "") + ")", file=sys.stderr, flush=True)
    except (urllib.error.URLError, OSError) as e:
        print(f"{RESET}\n(can't reach the model: {getattr(e, 'reason', e)})", file=sys.stderr, flush=True)
    print(RESET, flush=True)
    return "".join(answer)


def user_content(text: str, files: list[str], images: list[str], stdin_text: str):
    parts = []
    for f in files:
        with open(f, encoding="utf-8", errors="replace") as fh:
            parts.append(f"--- file: {os.path.basename(f)} ---\n{fh.read()}\n--- end of file ---")
    if stdin_text:
        parts.append(f"--- input ---\n{stdin_text}\n--- end of input ---")
    text = "\n\n".join(parts + [text]) if parts else text
    if not images:
        return text
    content = []
    for img in images:
        mime = mimetypes.guess_type(img)[0] or "image/jpeg"
        with open(img, "rb") as fh:
            content.append({"type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{base64.b64encode(fh.read()).decode()}"}})
    content.append({"type": "text", "text": text})
    return content


def main():
    ap = argparse.ArgumentParser(prog="ai", description="Chat with the local model.")
    ap.add_argument("prompt", nargs="*")
    ap.add_argument("-f", "--file", action="append", default=[], help="attach a text file")
    ap.add_argument("-i", "--image", action="append", default=[], help="attach an image")
    ap.add_argument("-t", "--think", action="store_true", help="reason before answering")
    ap.add_argument("-s", "--system", default=SYSTEM)
    a = ap.parse_args()
    stdin_text = "" if sys.stdin.isatty() else sys.stdin.read()
    server = connect()
    if a.image and server == URL and not has_vision():
        sys.exit("The running model has no vision projector. Restart it with: start-llm.ps1 -Vision")
    messages = [{"role": "system", "content": a.system}]
    if a.prompt or stdin_text:
        messages.append({"role": "user", "content": user_content(" ".join(a.prompt) or "Respond to the input.",
                                                                 a.file, a.image, stdin_text)})
        stream(messages, a.think, server)
        return
    think = a.think
    print(f"{DIM}Local chat. /think toggles reasoning (now {'on' if think else 'off'}), /reset clears, "
          f"/exit quits.{RESET}")
    pending_files, pending_images = a.file, a.image
    while True:
        try:
            q = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not q:
            continue
        if q in ("/exit", "/quit"):
            return
        if q == "/reset":
            messages = messages[:1]; print(f"{DIM}(cleared){RESET}"); continue
        if q == "/think":
            think = not think; print(f"{DIM}(reasoning {'on' if think else 'off'}){RESET}"); continue
        server = connect()                          # again: /off may have come meanwhile
        messages.append({"role": "user", "content": user_content(q, pending_files, pending_images, "")})
        pending_files, pending_images = [], []
        messages.append({"role": "assistant", "content": stream(messages, think, server)})


if __name__ == "__main__":
    main()
