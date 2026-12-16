# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
from decimal import Decimal, InvalidOperation

def parse_amount(s: str) -> Decimal:
    """Parse a money string like "$1,234.50", "(12.00)" (negative), "-3", " 7.1 " into Decimal (2 dp).
    Raises ValueError for empty or non-numeric input."""
    t = s.strip()
    if not t:
        raise ValueError("empty")
    neg = t.startswith("(") and t.endswith(")")
    if neg:
        t = t[1:-1]
    t = t.replace("$", "").replace(",", "").strip()
    try:
        d = Decimal(t)
    except InvalidOperation:
        raise ValueError(f"not a number: {s!r}") from None
    if neg:
        d = -d
    return d.quantize(Decimal("0.01"))
