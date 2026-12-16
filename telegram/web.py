# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""Web access for the Telegram bot: Brave web search and page reading. Standard library only.

Page reading for standard users never reaches this PC or the home network: every address a request
connects to (including after redirects) must be a public internet address, and the connection goes to
the address that was checked, so a DNS answer can't change between the check and the connection.
"""
import html.parser
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
try:    # Windows checks the certificate (it fetches missing root certificates; Python's own store doesn't)
    import truststore
    SSL_CTX = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
except ImportError:
    SSL_CTX = ssl.create_default_context()
BRAVE_KEY_FILE = HERE / "brave_key.txt"
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
UA = "Mozilla/5.0 (compatible; LocalAssistantBot/1.0)"      # generic on purpose: nothing about the owner
MAX_BYTES = 2_000_000
PDF_BYTES = 20_000_000          # PDFs are bigger than pages, and useless when cut
TIMEOUT = 20
TEXT_TYPES = ("text/html", "application/xhtml", "text/plain", "application/json", "text/xml", "application/xml",
              "text/csv", "text/markdown")


class Blocked(Exception):
    """The address isn't allowed (not the public internet, or not http/https)."""


class WebError(Exception):
    """The page couldn't be read."""


# ---------- addresses ----------
def public_ip(ip):
    a = ipaddress.ip_address(ip.split("%")[0])
    if a.version == 6 and a.ipv4_mapped:
        a = a.ipv4_mapped
    return a.is_global and not a.is_multicast


def resolve(host, port, allow_private):
    """The addresses to connect to, in order; raises Blocked if any address of `host` is private (unless allowed)."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise WebError(f"{host}: no such site") from None
    ips = list(dict.fromkeys(i[4][0] for i in infos))
    if not allow_private:
        bad = [ip for ip in ips if not public_ip(ip)]
        if bad:
            raise Blocked(f"{host} points to {bad[0]}, which is not a public internet address")
    return ips


def _connect(ips, port, timeout):
    """The first checked address that answers (a site's IPv6 or one of its servers can be down)."""
    err = None
    for ip in ips:
        try:
            return socket.create_connection((ip, port), timeout)
        except OSError as e:
            err = e
    raise err


class _HTTP(http.client.HTTPConnection):
    def __init__(self, host, port, ips, **kw):
        super().__init__(host, port, **kw)
        self._ips = ips

    def connect(self):
        self.sock = _connect(self._ips, self.port, self.timeout)


class _HTTPS(http.client.HTTPSConnection):
    def __init__(self, host, port, ips, **kw):
        super().__init__(host, port, **kw)
        self._ips = ips

    def connect(self):                               # TLS to a checked address, certificate for the name
        self.sock = self._context.wrap_socket(_connect(self._ips, self.port, self.timeout), server_hostname=self.host)


def fetch(url, allow_private=False, max_bytes=MAX_BYTES, pdf_bytes=None):
    """GET a URL, following up to 5 redirects, each one checked. Returns (final_url, content_type, bytes).
    pdf_bytes: a larger limit for a PDF, which is refused when bigger (a cut PDF can't be opened)."""
    for _ in range(6):
        p = urllib.parse.urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            raise Blocked(f"only http and https links can be read ({url[:80]})")
        port = p.port or (443 if p.scheme == "https" else 80)
        ips = resolve(p.hostname, port, allow_private)
        conn = _HTTPS(p.hostname, port, ips, timeout=TIMEOUT, context=SSL_CTX) if p.scheme == "https" else \
            _HTTP(p.hostname, port, ips, timeout=TIMEOUT)
        path = (p.path or "/") + (f"?{p.query}" if p.query else "")
        try:
            conn.request("GET", path, headers={"User-Agent": UA, "Accept": "text/html,text/plain,*/*;q=0.5",
                                               "Accept-Language": "en,*;q=0.5"})
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                url = urllib.parse.urljoin(url, r.getheader("Location"))
                continue
            if r.status >= 400:
                raise WebError(f"the site answered HTTP {r.status}")
            ctype = (r.getheader("Content-Type") or "").lower()
            pdf = bool(pdf_bytes) and ("pdf" in ctype or (p.path.lower().endswith(".pdf") and "html" not in ctype))
            limit = pdf_bytes if pdf else max_bytes
            data = r.read(limit + 1) if limit else r.read()
            if limit and len(data) > limit:
                if pdf:
                    raise WebError(f"this PDF is over {limit // 1_000_000} MB, too big to read")
                data = data[:limit]
            return url, ctype, data
        except (OSError, http.client.HTTPException) as e:
            raise WebError(f"couldn't read the page ({type(e).__name__})") from None
        finally:
            conn.close()
    raise WebError("too many redirects")


# ---------- readable text ----------
class _Text(html.parser.HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template", "iframe", "nav", "footer"}
    BLOCK = {"p", "div", "br", "li", "tr", "section", "article", "pre", "blockquote", "table", "ul", "ol",
             "h1", "h2", "h3", "h4", "h5", "h6", "header", "main", "dd", "dt"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.title, self.skip, self.in_title = [], "", 0, False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag in self.BLOCK:
            self.out.append("\n")
        if tag in ("h1", "h2", "h3") and not self.skip:
            self.out.append("## ")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.skip:
            self.skip -= 1
        elif tag == "title":
            self.in_title = False
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if self.in_title:
            self.title += data
        elif not self.skip:
            self.out.append(data)


def html_text(raw):
    p = _Text()
    p.feed(raw)
    text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.out))
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return " ".join(p.title.split()), text.strip()


def read_page(url, allow_private=False, max_chars=12_000, max_images=0):
    """A page as plain text: {"url", "title", "text", "cut", "images"}. A PDF gives its text with page markers,
    or for a scan, pictures of its first max_images pages (JPEG bytes)."""
    final, ctype, data = fetch(url, allow_private, pdf_bytes=PDF_BYTES)
    if "pdf" in ctype or data[:5] == b"%PDF-":
        import pdfs                                  # pypdfium2 is only needed once a PDF shows up
        try:
            text, images = pdfs.read(data, max_chars, max_images)
        except pdfs.PdfError as e:
            raise WebError(f"couldn't read this PDF: {e}") from None
        name = urllib.parse.unquote(urllib.parse.urlsplit(final).path.rsplit("/", 1)[-1]) or "document.pdf"
        return {"url": final, "title": name, "text": text, "cut": False, "images": images}
    if ctype and not any(t in ctype for t in TEXT_TYPES):
        raise WebError(f"this isn't a text page ({ctype.split(';')[0]})")
    # The header's charset, else the page's own <meta charset> (older European sites often say windows-1252
    # only there), else UTF-8.
    m = re.search(r"charset=([\w-]+)", ctype)
    charset = m.group(1) if m else None
    if not charset and ("html" in ctype or not ctype):
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", data[:4096], re.I)
        charset = m.group(1).decode("ascii") if m else None
    try:
        raw = data.decode(charset or "utf-8", "replace")
    except LookupError:                              # unknown charset name
        raw = data.decode("utf-8", "replace")
    title, text = html_text(raw) if ("html" in ctype or raw.lstrip()[:15].lower().startswith(("<!doctype", "<html"))) \
        else ("", raw)
    cut = bool(max_chars) and len(text) > max_chars
    return {"url": final, "title": title, "text": text[:max_chars] if max_chars else text, "cut": cut, "images": []}


# ---------- search ----------
def brave_key():
    key = os.environ.get("BRAVE_API_KEY", "").strip()
    if not key and BRAVE_KEY_FILE.exists():
        key = BRAVE_KEY_FILE.read_text(encoding="utf-8").strip()
    return key


SEARCH_GAP = 0.6           # seconds between searches: Brave allows about 2 a second
OUT_OF_SEARCHES = "the Brave search allowance for this month is used up, so web search is off until it renews"
_search_lock = threading.Lock()
_last_search = 0.0


def allowance_left(headers):
    """Searches left in the longest (monthly) Brave window, from the rate-limit headers; None if there is no
    monthly cap. Prepaid plans send a monthly limit of 0, meaning "no cap": policy '50;w=1, 0;w=2678400'
    -> None, while a capped plan, policy '50;w=1, 1000;w=2678400' with remaining '49, 0' -> 0."""
    try:
        windows = [int(p.split(";")[1].split("w=")[1]) for p in headers.get("X-RateLimit-Policy", "").split(",")]
        caps = [int(p.split(";")[0]) for p in headers.get("X-RateLimit-Policy", "").split(",")]
        left = [int(v) for v in headers.get("X-RateLimit-Remaining", "").split(",")]
        i = windows.index(max(windows))
        return left[i] if len(left) == len(windows) and windows[i] > 1 and caps[i] > 0 else None
    except (ValueError, IndexError):
        return None


def _brave(req):
    """One request, at least SEARCH_GAP after the previous one (the lock also keeps searches one at a time)."""
    global _last_search
    with _search_lock:
        time.sleep(max(0.0, _last_search + SEARCH_GAP - time.monotonic()))
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT, context=SSL_CTX) as r:
                return json.load(r), r.headers
        finally:
            _last_search = time.monotonic()


def search(query, count=6):
    """Brave web search: [{"title", "url", "snippet"}]. Raises WebError if search isn't set up or fails."""
    key = brave_key()
    if not key:
        raise WebError("web search isn't set up on the PC yet (no Brave Search API key); links you paste still work")
    q = urllib.parse.urlencode({"q": query[:400], "count": count})
    req = urllib.request.Request(f"{BRAVE_URL}?{q}", headers={"Accept": "application/json",
                                                               "X-Subscription-Token": key, "User-Agent": UA})
    for attempt in (1, 2):
        try:
            data, headers = _brave(req)
            break
        except urllib.error.HTTPError as e:
            if e.code == 402 or (e.code == 429 and allowance_left(e.headers) == 0):   # 402: usage limit hit
                raise WebError(OUT_OF_SEARCHES) from None
            if e.code == 429 and attempt == 1:      # per-second limit: wait a moment, try once more
                time.sleep(min(float(e.headers.get("Retry-After") or 1), 5))
                continue
            raise WebError("search refused the API key" if e.code in (401, 403, 422) else
                           "search limit reached, try later" if e.code == 429 else
                           f"search failed (HTTP {e.code})") from None
        except (OSError, ValueError) as e:
            raise WebError(f"search failed ({type(e).__name__})") from None
    if "web" not in data and allowance_left(headers) == 0:   # Brave answers, but with nothing in it
        raise WebError(OUT_OF_SEARCHES)
    out = []
    for r in (data.get("web") or {}).get("results", [])[:count]:
        snippet = re.sub(r"<[^>]+>", "", r.get("description", ""))
        out.append({"title": r.get("title", ""), "url": r.get("url", ""), "snippet": snippet})
    return out


URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def urls_in(text):
    return [u.rstrip(".,;:!?") for u in URL_RE.findall(text or "")]


def norm(url):
    """For comparing links: no #fragment, no trailing slash."""
    p = urllib.parse.urlsplit(url.strip())
    return urllib.parse.urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), p.query, ""))
