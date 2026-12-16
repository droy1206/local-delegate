# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (C) 2026 droy1206 - local-delegate, https://github.com/droy1206/local-delegate
from decimal import Decimal
import pytest
from amount import parse_amount


@pytest.mark.parametrize(
    "input_str, expected",
    [
        ("$1,234.50", Decimal("1234.50")),
        ("$0.00", Decimal("0.00")),
        ("$100", Decimal("100.00")),
        ("$100.1", Decimal("100.10")),
        ("$100.123", Decimal("100.12")),
        ("(12.00)", Decimal("-12.00")),
        ("(1,000.50)", Decimal("-1000.50")),
        ("-3", Decimal("-3.00")),
        ("-3.5", Decimal("-3.50")),
        (" 7.1 ", Decimal("7.10")),
        ("$ 1,234.50 ", Decimal("1234.50")),
        ("$0.005", Decimal("0.01")),
    ],
)
def test_parse_amount_valid(input_str, expected):
    assert parse_amount(input_str) == expected


@pytest.mark.parametrize(
    "input_str",
    [
        "",
        "   ",
        "abc",
        "$abc",
        "12.34.56",
    ],
)
def test_parse_amount_invalid(input_str):
    with pytest.raises(ValueError):
        parse_amount(input_str)
