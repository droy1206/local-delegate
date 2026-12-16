# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""PDFs for the model: the text of each page, or, for scans with no text in them, pictures of the first pages.

pypdfium2 is Chrome's PDF engine (PDFium) for Python; Pillow makes the JPEGs. The bot runs with both
(`bot.cmd` and the logon task: `--with pypdfium2 --with pillow`). Without them, PDFs get a clear "not installed".
"""
import io
import threading
from pathlib import Path

PAGE_PIXELS = 1280              # long side of a page picture: what Telegram gives a photo, readable at ~110 dpi
SCAN_CHARS = 10                 # fewer text characters than this per page on average: a scan (no text layer)
_lock = threading.Lock()        # PDFium isn't thread-safe; the bot reads uploads and tool PDFs on different threads


class PdfError(Exception):
    """Why a PDF couldn't be read, in words for the person."""


def _pdfium():
    try:
        import pypdfium2
        return pypdfium2
    except ImportError:
        raise PdfError("PDF reading isn't installed here (the pypdfium2 package)") from None


def read(source, max_chars, max_images=5):
    """(text, images) for a PDF given as bytes or a path. The text has a header and "--- page N ---" markers
    and is cut at about max_chars. A scan (almost no text) gives the first max_images pages as JPEG bytes
    instead, and a text that says so; max_images=0 gives only that note."""
    pdfium = _pdfium()
    with _lock:
        try:
            pdf = pdfium.PdfDocument(str(source) if isinstance(source, Path) else source)
        except pdfium.PdfiumError as e:
            msg = str(e).lower()
            raise PdfError("it's password-protected" if "password" in msg else
                           "it isn't a PDF, or it's damaged or incomplete") from None
        try:
            return _read(pdf, max_chars, max_images)
        finally:
            pdf.close()


def _page_text(pdf, i):
    page = pdf[i]
    try:
        tp = page.get_textpage()
        try:
            return tp.get_text_bounded().replace("\r\n", "\n").replace("\r", "\n").strip()
        finally:
            tp.close()
    finally:
        page.close()


def _read(pdf, max_chars, max_images):
    n = len(pdf)
    if n == 0:
        raise PdfError("it has no pages")
    parts, used, text_chars, pages, partial = [], 0, 0, 0, False
    for i in range(n):
        if max_chars and used >= max_chars:
            break
        t = _page_text(pdf, i)
        pages, text_chars = pages + 1, text_chars + len(t)
        piece = f"--- page {i + 1} ---\n{t}\n"
        room = max_chars - used if max_chars else len(piece)
        parts.append(piece[:room])
        used += min(len(piece), room)
        if len(piece) > room:                      # the budget ends inside this page
            partial = True
            break
        if i == 2 and text_chars < SCAN_CHARS * 3:  # the first 3 pages are (nearly) empty: a scan, stop here
            break
    if text_chars < SCAN_CHARS * pages:             # also a one-page flyer that is mostly a picture
        shown = min(n, max_images)
        if not shown:
            return f"[PDF, {n} page(s): a scan with no text in it, so it can't be read as text]", []
        images = [_jpeg(pdf, i) for i in range(shown)]
        more = f"; pages 1-{shown} of {n} are shown as pictures" if shown < n else "; its pages are shown as pictures"
        return f"[PDF, {n} page(s): a scan with no text in it{more}]", images
    if partial:
        tail = f"\n[... cut inside page {pages} of {n}: the rest isn't shown]"
    elif pages < n:
        tail = f"[... cut: pages 1-{pages} of {n} are shown]"
    else:
        tail = ""
    return f"[PDF, {n} page(s)]\n" + "".join(parts) + tail, []


def _jpeg(pdf, i):
    page = pdf[i]
    try:
        w, h = page.get_size()                      # in points (1/72 inch)
        img = page.render(scale=PAGE_PIXELS / max(w, h, 1)).to_pil()
    finally:
        page.close()
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=80)
    return buf.getvalue()
