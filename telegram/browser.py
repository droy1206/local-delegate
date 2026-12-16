# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Headless Chrome for admin and super admin chats (Playwright, using the Chrome installed on this PC).

Each chat gets its own fresh browser profile: no logins, cookies or history from your own Chrome, and nothing
is saved to disk. A chat's page closes with /new or after IDLE_MINUTES without use; Chrome itself closes once no
chat has a page open, and starts again with the next browser step (bot.py's tidy_browser, when nobody waits).
Playwright's sync API isn't thread-safe: only the bot's worker thread (one turn at a time) calls into this.
"""
import base64
import time

IDLE_MINUTES = 15
TEXT_CHARS = 8000          # page text handed to the model per step (None = all, for super admins)
MAX_ELEMENTS = 80

# Numbers the visible links, buttons and fields, so the model can say "click 12" or "type into 3".
_ELEMENTS_JS = """(max) => {
  document.querySelectorAll('[data-bot-id]').forEach(e => e.removeAttribute('data-bot-id'));
  const out = []; let n = 0;
  for (const e of document.querySelectorAll(
      'a[href], button, input:not([type=hidden]), textarea, select, [role=button], [role=link], [onclick]')) {
    const r = e.getBoundingClientRect(), st = getComputedStyle(e);
    if (r.width < 1 || r.height < 1 || st.visibility === 'hidden' || st.display === 'none') continue;
    n += 1; e.setAttribute('data-bot-id', n);
    const label = (e.innerText || e.value || e.getAttribute('aria-label') || e.getAttribute('placeholder')
                   || e.getAttribute('title') || e.name || '').trim().replace(/\\s+/g, ' ').slice(0, 80);
    out.push({n, tag: e.tagName.toLowerCase(), type: e.type || '', label, href: e.getAttribute('href') || ''});
    if (n >= max) break;
  }
  return out;
}"""


class BrowserError(Exception):
    pass


class Browser:
    def __init__(self):
        self.pw = self.chrome = None
        self.chats = {}                              # chat id -> {"context", "page", "used"}

    def _start(self):
        if self.chrome is None:
            try:
                from playwright.sync_api import sync_playwright
            except ImportError:
                raise BrowserError("the browser isn't installed for the bot (Playwright missing)") from None
            self.pw = sync_playwright().start()
            try:
                self.chrome = self.pw.chromium.launch(channel="chrome", headless=True)
            except Exception:                        # noqa: BLE001 - no Chrome: Edge is on every Windows 11
                self.chrome = self.pw.chromium.launch(channel="msedge", headless=True)

    def _page(self, chat_id):
        self.close_idle()
        c = self.chats.get(chat_id)
        if c is None:
            self._start()
            ctx = self.chrome.new_context(viewport={"width": 1280, "height": 900}, accept_downloads=False,
                                          locale="en-US")
            ctx.set_default_timeout(15_000)
            ctx.set_default_navigation_timeout(30_000)
            page = ctx.new_page()
            c = self.chats[chat_id] = {"context": ctx, "page": page}
            ctx.on("page", lambda p: c.update(page=p))   # links that open a new tab: follow it
            page.on("dialog", lambda d: d.dismiss())
        c["used"] = time.time()
        return c["page"]

    def close_chat(self, chat_id):
        c = self.chats.pop(chat_id, None)
        if c:
            try:
                c["context"].close()
            except Exception:                        # noqa: BLE001
                pass

    def close_idle(self):
        for chat_id in [k for k, c in self.chats.items() if time.time() - c.get("used", 0) > IDLE_MINUTES * 60]:
            self.close_chat(chat_id)

    def tidy(self):
        """Close chats unused for IDLE_MINUTES, and Chrome once no chat has a page. True if Chrome closed."""
        self.close_idle()
        if self.chrome is not None and not self.chats:
            self.shutdown()
            return True
        return False

    def shutdown(self):
        for chat_id in list(self.chats):
            self.close_chat(chat_id)
        try:
            if self.chrome:
                self.chrome.close()
            if self.pw:
                self.pw.stop()
        except Exception:                            # noqa: BLE001
            pass
        self.pw = self.chrome = None

    # ---------- what the model sees ----------
    def state(self, page, text_chars=TEXT_CHARS):
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10_000)
        except Exception:                            # noqa: BLE001
            pass
        els = page.evaluate(_ELEMENTS_JS, MAX_ELEMENTS)
        text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
        cut = bool(text_chars) and len(text) > text_chars
        lines = [f"URL: {page.url}", f"Title: {page.title()}", "", "Page text" + (" (cut)" if cut else "") + ":",
                 text[:text_chars] if text_chars else text, "", "Elements (use the number to click or type):"]
        for e in els:
            kind = e["tag"] + (f"[{e['type']}]" if e["type"] and e["tag"] == "input" else "")
            lines.append(f"[{e['n']}] {kind} {e['label']}" + (f" -> {e['href'][:100]}" if e["href"] else ""))
        return "\n".join(lines)

    # ---------- actions ----------
    def open(self, chat_id, url, text_chars=TEXT_CHARS):
        page = self._page(chat_id)
        if "://" not in url:
            url = "https://" + url
        page.goto(url, wait_until="domcontentloaded")
        return self.state(page, text_chars)

    def click(self, chat_id, n, text_chars=TEXT_CHARS):
        page = self._page(chat_id)
        el = page.query_selector(f"[data-bot-id='{int(n)}']")
        if el is None:
            raise BrowserError(f"there is no element {n} on the page now; read the page again")
        el.click()
        page.wait_for_timeout(800)
        return self.state(self.chats[chat_id]["page"], text_chars)   # a click may have opened a new tab

    def type(self, chat_id, n, text, submit=False, text_chars=TEXT_CHARS):
        page = self._page(chat_id)
        el = page.query_selector(f"[data-bot-id='{int(n)}']")
        if el is None:
            raise BrowserError(f"there is no element {n} on the page now; read the page again")
        el.fill(text)
        if submit:
            el.press("Enter")
            page.wait_for_timeout(1200)
        return self.state(self.chats[chat_id]["page"], text_chars)

    def back(self, chat_id, text_chars=TEXT_CHARS):
        page = self._page(chat_id)
        page.go_back(wait_until="domcontentloaded")
        return self.state(page, text_chars)

    def read(self, chat_id, text_chars=TEXT_CHARS):
        return self.state(self._page(chat_id), text_chars)

    def screenshot(self, chat_id):
        """JPEG of what's visible, base64 (the model looks at it with vision)."""
        page = self._page(chat_id)
        return base64.b64encode(page.screenshot(type="jpeg", quality=60)).decode()
