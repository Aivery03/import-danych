"""Konwersja wartości z pliku na typy kolumn w bazie.

Typ docelowy odczytujemy ze struktury tabeli (SQLAlchemy reflection), więc
nie trzeba go nigdzie powtarzać w konfiguracji. Pusta wartość ("" lub null)
zawsze zamienia się na None (NULL w bazie).
"""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Callable

from sqlalchemy import types as sqltypes

from .errors import ConversionError

Converter = Callable[[Any], Any]

TRUE_VALUES = {"1", "true", "t", "tak", "yes", "y", "prawda"}
FALSE_VALUES = {"0", "false", "f", "nie", "n", "no", "falsz", "fałsz"}
DATE_FORMATS = ("%d.%m.%Y",)
DATETIME_FORMATS = ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y")


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and value.strip() == "")


def to_str(value: Any, max_length: int | None = None) -> str:
    if isinstance(value, (dict, list)):
        raise ConversionError("oczekiwano tekstu, a jest obiekt/lista")
    text = value.strip() if isinstance(value, str) else str(value)
    if max_length is not None and len(text) > max_length:
        raise ConversionError(f"tekst za długi ({len(text)} znaków, maks. {max_length})")
    return text


def to_decimal(value: Any) -> Decimal:
    if isinstance(value, bool):
        raise ConversionError("oczekiwano liczby, a jest wartość logiczna")
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, int):
        number = Decimal(value)
    elif isinstance(value, float):
        number = Decimal(repr(value))
    else:
        text = str(value).strip().replace(" ", "").replace(" ", "")
        if text.count(",") == 1 and "." not in text:
            text = text.replace(",", ".")  # polski zapis: 12,50
        try:
            number = Decimal(text)
        except InvalidOperation:
            raise ConversionError(f"'{value}' nie jest liczbą") from None
    if not number.is_finite():
        raise ConversionError(f"'{value}' nie jest skończoną liczbą")
    return number


def to_float(value: Any) -> float:
    return float(to_decimal(value))


def to_int(value: Any) -> int:
    number = to_decimal(value)
    if number != number.to_integral_value():
        raise ConversionError(f"'{value}' nie jest liczbą całkowitą")
    return int(number)


def to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    text = str(value).strip().lower()
    if text in TRUE_VALUES:
        return True
    if text in FALSE_VALUES:
        return False
    raise ConversionError(f"'{value}' nie jest wartością logiczną (tak/nie, true/false, 1/0)")


def to_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ConversionError(f"'{value}' nie jest poprawną datą (RRRR-MM-DD lub DD.MM.RRRR)")


def to_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    text = str(value).strip()
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        return datetime.fromisoformat(iso)
    except ValueError:
        pass
    for fmt in DATETIME_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    raise ConversionError(f"'{value}' nie jest poprawną datą i godziną")


def passthrough(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


def converter_for(column) -> Converter:
    """Dobiera funkcję konwertującą do typu kolumny i dokłada obsługę pustych wartości."""
    convert = _base_converter(column.type)

    def wrapped(value: Any) -> Any:
        return None if is_blank(value) else convert(value)

    return wrapped


def _base_converter(col_type) -> Converter:
    if _is_mysql_bool(col_type):  # BOOLEAN w MySQL to w praktyce TINYINT(1)
        return to_bool
    if isinstance(col_type, sqltypes.Boolean):
        return to_bool
    if isinstance(col_type, sqltypes.Float):  # Float dziedziczy po Numeric – sprawdzamy pierwszy
        return to_float
    if isinstance(col_type, sqltypes.Integer):
        return to_int
    if isinstance(col_type, sqltypes.Numeric):
        return to_decimal
    if isinstance(col_type, sqltypes.DateTime):
        return to_datetime
    if isinstance(col_type, sqltypes.Date):
        return to_date
    if isinstance(col_type, sqltypes.JSON):
        return lambda v: v
    if isinstance(col_type, sqltypes.String):
        length = getattr(col_type, "length", None)
        return lambda v: to_str(v, length)
    return passthrough


def _is_mysql_bool(col_type) -> bool:
    try:
        from sqlalchemy.dialects.mysql import TINYINT
    except ImportError:  # pragma: no cover
        return False
    return isinstance(col_type, TINYINT) and getattr(col_type, "display_width", None) == 1
