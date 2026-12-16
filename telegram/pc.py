# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""This PC, for super admin chats only: PowerShell commands and files, as the Windows account the bot runs as.

Commands and file changes run only after the super admin taps Run on the exact action (tools.py asks first);
reading files and listing folders don't ask. Output handed back to the model is capped (OUTPUT_CHARS) so one
command can't flood the prompt; super admins can ask for more with max_chars.
"""
import base64
import os
import re
import subprocess
import threading
from pathlib import Path

HOME = Path.home()
OUTPUT_CHARS = 20_000
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
             ".webp": "image/webp", ".bmp": "image/bmp"}
# PowerShell 5.1 writes into a pipe in the console's OEM code page (437 here), and decodes native programs'
# output the same way: "café" came back as "caf�" and "日本" as "??". UTF-8 both ways fixes it.
_UTF8 = "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"   # its own line: error messages quote
                                                                         # the command's line, not this one


def _cap(text, max_chars):
    if max_chars and len(text) > max_chars:
        return text[:max_chars] + f"\n[... cut: {len(text) - max_chars:,} more characters]"
    return text


def _utf8(command):
    """The UTF-8 line goes first, except before `using` / `param`, which must be a script's first statement."""
    return command if re.match(r"\s*(using|param)\b", command, re.I) else _UTF8 + command


def run_command(command, timeout=300, cwd=None, max_chars=OUTPUT_CHARS):
    """Run in Windows PowerShell 5.1. Returns exit code and the output (errors included, in order).

    The timeout ends the whole process tree: a program the command started (ping -t, a server...) holds the
    output pipe open, and subprocess.run's own timeout then waited for it forever, freezing the bot. Only the
    start of the output is kept in memory (a command that prints gigabytes must not fill the RAM)."""
    p = subprocess.Popen(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _utf8(command)],
                         cwd=cwd or HOME, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    keep, buf, total = (max_chars * 4 if max_chars else None), bytearray(), [0]

    def drain():                                     # read it all (a full pipe would stall the command)
        for chunk in iter(lambda: p.stdout.read1(65536), b""):
            total[0] += len(chunk)
            if keep is None or len(buf) < keep:
                buf.extend(chunk)
    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        code = p.wait(timeout)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, creationflags=NO_WINDOW)
        code = None
    reader.join(10)                                  # something that left the tree may hold the pipe: don't wait
    out = bytes(buf).decode("utf-8", "replace").strip()
    if max_chars and (len(out) > max_chars or total[0] > len(buf)):
        out = out[:max_chars] + f"\n[... cut: {total[0]:,} bytes of output; the first {max_chars:,} characters are shown]"
    return (f"Stopped after {timeout} s (timeout)." if code is None else f"Exit code {code}.") + "\n" + \
        (out or "(no output)")


def _path(p):
    path = Path(os.path.expandvars(os.path.expanduser(p)))
    return path if path.is_absolute() else HOME / path


def list_dir(path, max_chars=OUTPUT_CHARS):
    d = _path(path)
    if not d.is_dir():
        return f"{d} is not a folder."
    rows = []
    for e in sorted(d.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower())):
        try:
            rows.append(f"{e.name}/" if e.is_dir() else f"{e.name}  ({e.stat().st_size:,} bytes)")
        except OSError:
            rows.append(f"{e.name}  (unreadable)")
    return _cap(f"{d} ({len(rows)} entries):\n" + "\n".join(rows), max_chars)


def read_file(path, max_chars=OUTPUT_CHARS):
    """(text, image) - an image file comes back as an image for the model to look at."""
    f = _path(path)
    if not f.is_file():
        return f"{f} doesn't exist or isn't a file.", None
    mime = IMAGE_EXT.get(f.suffix.lower())
    if mime:
        if f.stat().st_size > 15_000_000:
            return f"{f} is too large to look at ({f.stat().st_size:,} bytes).", None
        return f"{f}: image attached.", {"type": "image_url", "image_url": {
            "url": f"data:{mime};base64," + base64.b64encode(f.read_bytes()).decode()}}
    if f.suffix.lower() == ".pdf":
        import pdfs                                  # pypdfium2 reads the file itself: a big PDF isn't loaded whole
        try:
            text, pages = pdfs.read(f, max_chars, 5)
        except pdfs.PdfError as e:
            return f"{f}: couldn't read this PDF: {e}.", None
        return f"{f} ({f.stat().st_size:,} bytes):\n{text}", [{"type": "image_url", "image_url": {
            "url": "data:image/jpeg;base64," + base64.b64encode(j).decode()}} for j in pages] or None
    size = f.stat().st_size
    with f.open("rb") as h:                          # only what can be shown: a 20 GB file must not fill the RAM
        data = h.read(max_chars * 4 if max_chars else -1)   # UTF-8: at most 4 bytes a character
    if b"\0" in data[:4096]:
        return f"{f} is a binary file ({size:,} bytes); it can be sent to the chat with send_file.", None
    text = data.decode("utf-8", "replace")
    if max_chars and (len(text) > max_chars or len(data) < size):
        text = text[:max_chars] + f"\n[... cut: the file has {size:,} bytes; the first {max_chars:,} characters are shown]"
    return f"{f} ({size:,} bytes):\n" + text, None


def write_file(path, content, append=False):
    f = _path(path)
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a" if append else "w", encoding="utf-8", newline="") as h:
        h.write(content)
    return f"{'Appended' if append else 'Wrote'} {len(content):,} characters to {f}."


def file_for_sending(path):
    """(Path, None) if it can be sent to Telegram (bots can send up to 50 MB), else (None, reason)."""
    f = _path(path)
    if not f.is_file():
        return None, f"{f} doesn't exist or isn't a file."
    if f.stat().st_size > 50_000_000:
        return None, f"{f} is over Telegram's 50 MB limit for bots."
    return f, None
