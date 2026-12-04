from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import Boolean, Column, Date, DateTime, Integer, Numeric, String

from importer.converters import converter_for, to_bool, to_date, to_datetime, to_decimal, to_int, to_str
from importer.errors import ConversionError


@pytest.mark.parametrize("raw, expected", [
    ("12", 12), (" 7 ", 7), (5, 5), ("1 000", 1000), (Decimal("3.0"), 3), ("4,0", 4),
])
def test_to_int(raw, expected):
    assert to_int(raw) == expected


@pytest.mark.parametrize("raw", ["abc", "2,5", True, "1.2.3"])
def test_to_int_invalid(raw):
    with pytest.raises(ConversionError):
        to_int(raw)


@pytest.mark.parametrize("raw, expected", [
    ("12,50", Decimal("12.50")), ("1299.99", Decimal("1299.99")),
    ("1 150,00", Decimal("1150.00")), (Decimal("19.99"), Decimal("19.99")), (0.1, Decimal("0.1")),
])
def test_to_decimal(raw, expected):
    assert to_decimal(raw) == expected


@pytest.mark.parametrize("raw", ["abc", "NaN", "inf", "1.234,50"])
def test_to_decimal_invalid(raw):
    with pytest.raises(ConversionError):
        to_decimal(raw)


@pytest.mark.parametrize("raw, expected", [
    ("tak", True), ("NIE", False), ("true", True), ("0", False), (1, True), (False, False),
])
def test_to_bool(raw, expected):
    assert to_bool(raw) is expected


def test_to_bool_invalid():
    with pytest.raises(ConversionError):
        to_bool("może")


def test_dates():
    assert to_date("2026-12-04") == date(2026, 12, 4)
    assert to_date("04.12.2026") == date(2026, 12, 4)
    assert to_datetime("2026-12-04T08:00:00Z").utcoffset().total_seconds() == 0
    assert to_datetime("04.12.2026 13:15") == datetime(2026, 12, 4, 13, 15)
    with pytest.raises(ConversionError):
        to_date("31.02.2026")


def test_to_str_length():
    assert to_str("  abc  ", 5) == "abc"
    with pytest.raises(ConversionError):
        to_str("abcdef", 5)
    with pytest.raises(ConversionError):
        to_str({"a": 1})


@pytest.mark.parametrize("column_type", [Integer(), Numeric(10, 2), Boolean(), Date(), DateTime(), String(10)])
def test_blank_values_become_null(column_type):
    convert = converter_for(Column("x", column_type))
    assert convert("") is None
    assert convert("   ") is None
    assert convert(None) is None
