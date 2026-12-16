# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
"""The time language of reminders and scheduled tasks (telegram/schedtime.py): /remind, /schedule, the schedule tool.
Fixed "now" (Tue 2026-12-15 23:20), no bot, no network. Run: python tests\\test_schedtime.py
"""
import sys, pathlib, time
from datetime import datetime
sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "telegram")); import schedtime
NOW = datetime(2026, 12, 15, 23, 20).timestamp()     # Tuesday 23:20
fails = []
def at(text):
    try:
        e = schedtime.parse(text, NOW); return datetime.fromtimestamp(e["next"]).strftime("%a %Y-%m-%d %H:%M") + (f" {e['repeat']}" if e["repeat"] else "")
    except ValueError as err:
        return "ERR " + str(err)
cases = {
    "in 30m": "Tue 2026-12-15 23:50", "in 2h": "Wed 2026-12-16 01:20", "in 1h30m": "Wed 2026-12-16 00:50",
    "45 min": "Wed 2026-12-16 00:05", "in 3 days": "Fri 2026-12-18 23:20", "in an hour": "Wed 2026-12-16 00:20",
    "in 10 minutes": "Tue 2026-12-15 23:30", "18:30": "Wed 2026-12-16 18:30", "23:45": "Tue 2026-12-15 23:45",
    "6:30pm": "Wed 2026-12-16 18:30", "9am": "Wed 2026-12-16 09:00", "9 am": "Wed 2026-12-16 09:00",
    "18h30": "Wed 2026-12-16 18:30", "at 9": "Wed 2026-12-16 09:00", "tomorrow": "Wed 2026-12-16 09:00",
    "tomorrow at 7": "Wed 2026-12-16 07:00", "tomorrow 7pm": "Wed 2026-12-16 19:00", "today 23:50": "Tue 2026-12-15 23:50",
    "fri 17:00": "Fri 2026-12-18 17:00", "tuesday 9am": "Tue 2026-12-22 09:00", "tues 23:30": "Tue 2026-12-15 23:30",
    "on monday": "Mon 2026-12-21 09:00", "2026-12-24 18:00": "Thu 2026-12-24 18:00", "24 dec 18:00": "Thu 2026-12-24 18:00",
    "dec 24": "Thu 2026-12-24 09:00", "1 january": "Fri 2027-01-01 09:00", "daily 8:00": "Wed 2026-12-16 08:00 daily",
    "every day at 8": "Wed 2026-12-16 08:00 daily", "weekdays 8:00": "Wed 2026-12-16 08:00 weekdays",
    "every weekday 7am": "Wed 2026-12-16 07:00 weekdays", "every mon 9:00": "Mon 2026-12-21 09:00 weekly",
    "mondays": "Mon 2026-12-21 09:00 weekly", "every tue 23:30": "Tue 2026-12-15 23:30 weekly",
    "today 18:00": "ERR That time has already passed.", "2026-12-01 10:00": "ERR That time has already passed.",
    "today": "ERR Today at what time? E.g. today 18:30.", "2026-02-30": "ERR That date doesn't exist.",
    "in 2 years": "ERR I couldn't read “in 2 years” as a time. Tr", "in 400 days": "ERR Pick a time between a minute and a year",
    "2027-12-31 10:00": "ERR That's more than a year away.", "9": "ERR I couldn't read “9” as a time. Try: in 3",
    "25:00": "ERR I couldn't read “25:00” as a time. Try: in", "call mom": "ERR I couldn't read “call mom” as a time. Try",
    "": "ERR I couldn't read “” as a time. Try: in 30m, 1",
}
for text, want in cases.items():
    got = at(text)
    if not got.startswith(want): fails.append((text, got, want))
print(f"parse: {len(cases) - len(fails)} of {len(cases)} as expected")
for f in fails: print("  FAIL", f)
sp = {"tomorrow 9:00 call the bank": ("tomorrow 9:00", "call the bank"), "in 2 hours check the oven": ("in 2 hours", "check the oven"),
      "every monday 8:00 bins out": ("every monday 8:00", "bins out"), "18:30 call mom": ("18:30", "call mom"),
      "tomorrow call mom": ("tomorrow", "call mom"), "weekdays 8am standup in 5": ("weekdays 8am", "standup in 5")}
for text, want in sp.items():
    got = schedtime.split_when(text, NOW)
    if got != want: fails.append(("split", text, got)); print("  FAIL split", text, got)
for bad in ("call mom at 5", "18:30", "today 18:00 x"):
    try: schedtime.split_when(bad, NOW); fails.append(("split should fail", bad)); print("  FAIL split accepted", bad)
    except ValueError as e: print(f"  split refuses “{bad}”: {str(e)[:60]}")
e = schedtime.parse("weekdays 8:00", NOW); seq = []
t = NOW
for _ in range(6): t = schedtime.advance(e, t); seq.append(datetime.fromtimestamp(t).strftime("%a %d %H:%M"))
print("weekdays from Tue night:", seq); seq == ["Wed 16 08:00", "Thu 17 08:00", "Fri 18 08:00", "Mon 21 08:00", "Tue 22 08:00", "Wed 23 08:00"] or fails.append("advance")
dst = schedtime.parse("daily 9:00", datetime(2027, 3, 27, 12, 0).timestamp()); t = dst["next"]; t2 = schedtime.advance(dst, t)
print("daily over the March DST change:", datetime.fromtimestamp(t).strftime("%d %H:%M"), "->", datetime.fromtimestamp(t2).strftime("%d %H:%M"))
datetime.fromtimestamp(t2).strftime("%H:%M") == "09:00" or fails.append("dst")
print("describe:", [schedtime.describe(schedtime.parse(x, NOW), NOW) for x in ("in 30m", "tomorrow 9:00", "fri 17:00", "daily 8:00", "weekdays 8:00", "every mon 9:00", "2027-01-05 10:00")])
print("\nALL PASS" if not fails else f"\n{len(fails)} FAILED: {fails}")
sys.exit(1 if fails else 0)
