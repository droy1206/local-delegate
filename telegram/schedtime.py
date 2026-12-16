# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""When reminders and scheduled tasks are due: the small time language of /remind, /schedule and the model's
schedule tool. Times are on the PC's clock, 24-hour or am/pm.

  in 30m, in 2h, in 1h30m, 45 min, in 3 days, in an hour     from now
  18:30, 6:30pm, 9am, 18h30                                  the next time the clock shows it
  today 18:30, tonight, tomorrow 9:00, tomorrow              (tomorrow alone: 9:00, tonight: 20:00)
  fri 17:00, monday 9am                                      the next such day (today if still ahead)
  2026-12-24 18:00, 24 dec 18:00, dec 24                     a date (no time given: 9:00)
  daily 8:00, every day 8:00                                 repeats...
  weekdays 8:00, every weekday 8:00
  every mon 9:00, mondays 9:00
"""
import re
import time
from datetime import date, datetime, timedelta

FULL_DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
DEFAULT_AT = (9, 0)
HORIZON = 366 * 86400                               # nothing further away than a year
EXAMPLES = "in 30m, 18:30, tomorrow 9:00, fri 17:00, 2026-12-24 18:00, daily 8:00, weekdays 8:00, every mon 9:00"
_UNITS = r"(minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|w)"
_REL = re.compile(rf"(?:in\s+)?((?:(?:\d+|an?)\s*{_UNITS}\s*)+)")
_PART = re.compile(rf"(\d+|an?)\s*{_UNITS}")
_CLOCK = re.compile(r"(\d{1,2})(?::(\d{2}))?(am|pm)?")


def _weekday(w):
    """mon / tues / friday -> 0-6; None if not a day."""
    return next((i for i, d in enumerate(FULL_DAYS) if len(w) >= 3 and d.startswith(w)), None)


def _clock(w):
    """18:30 / 6:30pm / 9am -> (h, m); a bare number isn't a time."""
    m = _CLOCK.fullmatch(w)
    if not m or (m.group(2) is None and m.group(3) is None):
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if m.group(3):
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if m.group(3) == "pm" else 0)
    return (h, mi) if h <= 23 and mi <= 59 else None


def _date(words, today):
    """2026-12-24 / 24 dec / dec 24 / 24 december -> (date, words used), else (None, 0)."""
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", words[0])
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3))), 1
        if len(words) >= 2:
            for d, mo in ((words[0], words[1]), (words[1], words[0])):
                if d.isdigit() and mo[:3] in MONTHS and (len(mo) == 3 or mo.startswith(
                        ("january", "february", "march", "april", "may", "june", "july", "august", "september",
                         "october", "november", "december")[MONTHS.index(mo[:3])][:len(mo)])):
                    when = date(today.year, MONTHS.index(mo[:3]) + 1, int(d))
                    return (when if when >= today else when.replace(year=today.year + 1)), 2
    except ValueError:                              # 2026-02-30, 31 apr
        raise ValueError("That date doesn't exist.") from None
    return None, 0


def _fits(e, dt):
    r = e["repeat"]
    return r == "daily" or (r == "weekdays" and dt.weekday() < 5) or (r == "weekly" and dt.weekday() == e["day"])


def advance(e, after):
    """A repeating entry's next time, strictly after `after` (epoch seconds)."""
    h, m = map(int, e["at"].split(":"))
    dt = datetime.fromtimestamp(after).replace(hour=h, minute=m, second=0, microsecond=0)
    while dt.timestamp() <= after or not _fits(e, dt):
        dt = (dt + timedelta(days=1)).replace(hour=h, minute=m)
    return dt.timestamp()


def parse(text, now=None):
    """-> {"next": epoch, "repeat": None / "daily" / "weekdays" / "weekly", "at": "HH:MM"} (+ "day" for weekly).
    ValueError with a short explanation if it isn't a time this understands."""
    now = time.time() if now is None else now
    t = text.strip().lower().replace(",", " ")
    t = re.sub(r"(\d{4}-\d{1,2}-\d{1,2})t(?=\d)", r"\1 ", t)   # 2026-12-16T09:00 (from the model)
    t = re.sub(r"\b(\d{1,2}:\d{2}):\d{2}(\.\d+)?\b", r"\1", t)   # 09:00:00 -> 09:00
    t = re.sub(r"(\d)\s+(am|pm)\b", r"\1\2", t)     # 6 pm -> 6pm
    t = re.sub(r"\b(\d{1,2})h(\d{2})\b", r"\1:\2", t)  # 18h30
    t = re.sub(r"\bat\s+(\d{1,2})(?=\s|$)", r"\1:00", t)   # at 9 -> 9:00
    words = [w for w in t.split() if w not in ("at", "on")]
    bad = ValueError(f"I couldn't read “{text.strip()}” as a time. Try: {EXAMPLES}.")
    if not words:
        raise bad
    base = datetime.fromtimestamp(now).replace(second=0, microsecond=0)
    m = _REL.fullmatch(" ".join(words))
    if m:                                           # in 2h
        mins = sum((1 if n in ("a", "an") else int(n)) * {"m": 1, "h": 60, "d": 1440, "w": 10080}[u[0]]
                   for n, u in _PART.findall(m.group(1)))
        if not 1 <= mins * 60 <= HORIZON:
            raise ValueError("Pick a time between a minute and a year from now.")
        nxt = now + mins * 60
        return {"next": nxt, "repeat": None, "at": datetime.fromtimestamp(nxt).strftime("%H:%M")}
    rep, day, w = None, None, words
    if w[0] in ("daily", "everyday"):
        rep, w = "daily", w[1:]
    elif w[:2] == ["every", "day"]:
        rep, w = "daily", w[2:]
    elif w[0] == "weekdays" or w[:2] == ["every", "weekday"]:
        rep, w = "weekdays", w[1 if w[0] == "weekdays" else 2:]
    elif w[0] == "every" and len(w) > 1 and _weekday(w[1]) is not None:
        rep, day, w = "weekly", _weekday(w[1]), w[2:]
    elif w[0].endswith("s") and w[0][:-1] in FULL_DAYS:   # mondays
        rep, day, w = "weekly", FULL_DAYS.index(w[0][:-1]), w[1:]
    if rep:
        hm = _clock(w[0]) if len(w) == 1 else DEFAULT_AT if not w else None
        if hm is None:
            raise bad
        e = {"repeat": rep, "at": f"{hm[0]:02d}:{hm[1]:02d}", **({"day": day} if rep == "weekly" else {})}
        e["next"] = advance(e, now)
        return e
    on, default, roll = None, DEFAULT_AT, None      # roll: what to add when the time has passed already
    if w[0] in ("today", "tonight"):
        on, default, w = base.date(), (20, 0) if w[0] == "tonight" else None, w[1:]
    elif w[0] == "tomorrow":
        on, w = base.date() + timedelta(days=1), w[1:]
    elif _weekday(w[0]) is not None:
        ahead = (_weekday(w[0]) - base.weekday()) % 7
        on, roll, w = base.date() + timedelta(days=ahead), 7, w[1:]
    else:
        on, used = _date(w, base.date())
        if on is not None:
            w = w[used:]
        else:
            roll = 1                                # a time alone: today, else tomorrow
    if len(w) > 1:
        raise bad
    hm = _clock(w[0]) if w else default
    if hm is None:
        raise bad if w else ValueError("Today at what time? E.g. today 18:30.")
    dt = datetime.combine(on or base.date(), datetime.min.time()).replace(hour=hm[0], minute=hm[1])
    if dt.timestamp() <= now and roll:
        dt += timedelta(days=roll)
    if dt.timestamp() <= now:
        raise ValueError("That time has already passed.")
    if dt.timestamp() - now > HORIZON:
        raise ValueError("That's more than a year away.")
    return {"next": dt.timestamp(), "repeat": None, "at": f"{hm[0]:02d}:{hm[1]:02d}"}


def split_when(text, now=None):
    """'/remind tomorrow 9:00 call the bank' -> ("tomorrow 9:00", "call the bank"): the longest start that is a
    time (up to 5 words), and the rest. ValueError if no start is."""
    words, why = text.split(), None
    for k in range(min(5, len(words) - 1), 0, -1):
        try:
            parse(" ".join(words[:k]), now)
        except ValueError as e:
            if why is None and not str(e).startswith("I couldn't read"):
                why = e                             # the longest start that is a time, but a wrong one
            continue
        return " ".join(words[:k]), " ".join(words[k:])
    if why:
        raise why
    try:
        parse(text, now)
    except ValueError:
        raise ValueError(f"I couldn't find a time at the start. Try: {EXAMPLES}.") from None
    raise ValueError("Add what it's for after the time, e.g. 18:30 call mom.")


def when_text(t, now=None):
    d, n = datetime.fromtimestamp(t), datetime.fromtimestamp(time.time() if now is None else now)
    day = ("today" if d.date() == n.date() else "tomorrow" if d.date() == n.date() + timedelta(days=1) else
           d.strftime("%a %d %b") + (f" {d.year}" if d.year != n.year else ""))
    return f"{day} at {d:%H:%M}"


def describe(e, now=None):
    if e.get("repeat") == "daily":
        return f"every day at {e['at']}"
    if e.get("repeat") == "weekdays":
        return f"weekdays at {e['at']}"
    if e.get("repeat") == "weekly":
        return f"every {FULL_DAYS[e['day']].capitalize()} at {e['at']}"
    return when_text(e["next"], now)
