"""Mapowanie pól z pliku na kolumny tabeli i walidacja rekordów.

Wynik to dwie listy: rekordy gotowe do zapisu i rekordy odrzucone
(z numerem rekordu i powodem).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy import Column, Table

from .converters import converter_for
from .errors import ConfigError, ConversionError
from .readers import SourceRecord

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ColumnPlan:
    column: str                      # nazwa kolumny w bazie
    source_field: str                # nazwa pola w pliku
    convert: Callable[[Any], Any]
    required: bool


@dataclass
class PreparedRow:
    number: int
    values: dict[str, Any]           # gotowe do INSERT
    source: dict[str, Any] = field(default_factory=dict)


@dataclass
class Rejected:
    number: int
    reason: str
    data: dict[str, Any]


def find_column(table: Table, name: str) -> Column:
    """Szuka kolumny po nazwie, bez względu na wielkość liter."""
    if name in table.c:
        return table.c[name]
    for column in table.columns:
        if column.name.lower() == name.lower():
            return column
    raise ConfigError(f"Kolumna '{name}' nie istnieje w tabeli {table.name}")


def resolve_key_columns(table: Table, keys: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(find_column(table, key).name for key in keys)


def is_required(column: Column) -> bool:
    """Kolumna wymagana = NOT NULL i baza nie wstawi wartości sama."""
    return (
        not column.nullable
        and column.default is None
        and column.server_default is None
        and getattr(column, "identity", None) is None
        and column.autoincrement is not True
    )


def plan_columns(
    table: Table,
    mapping: dict[str, str],
    fields: list[str],
    key_columns: tuple[str, ...],
) -> list[ColumnPlan]:
    """Ustala, które pole z pliku trafia do której kolumny."""
    fields_lower = {f.lower() for f in fields}

    if mapping:
        pairs = [(find_column(table, col).name, fld) for col, fld in mapping.items()]
        absent = [fld for _, fld in pairs if fld.lower() not in fields_lower]
        if absent and fields:
            log.warning("Pól z [mapping] nie ma w pliku: %s", ", ".join(absent))
    else:
        by_lower = {f.lower(): f for f in fields}
        pairs = [(c.name, by_lower[c.name.lower()]) for c in table.columns if c.name.lower() in by_lower]
        column_names = {c.name.lower() for c in table.columns}
        skipped = [f for f in fields if f.lower() not in column_names]
        if skipped:
            log.warning("Pola pominięte (brak takich kolumn w tabeli): %s", ", ".join(skipped))

    if not pairs:
        raise ConfigError(
            f"Żadne pole z pliku nie pasuje do kolumn tabeli {table.name} – "
            "sprawdź nagłówki albo dodaj sekcję [mapping]"
        )

    used = {col for col, _ in pairs}
    missing_keys = [k for k in key_columns if k not in used]
    if missing_keys:
        raise ConfigError(f"W danych brakuje kolumn klucza: {', '.join(missing_keys)}")
    missing_required = [c.name for c in table.columns if is_required(c) and c.name not in used]
    if missing_required:
        raise ConfigError(f"W danych brakuje wymaganych kolumn: {', '.join(missing_required)}")

    return [
        ColumnPlan(col, fld, converter_for(table.c[col]), is_required(table.c[col]) or col in key_columns)
        for col, fld in pairs
    ]


def prepare_rows(
    records: list[SourceRecord],
    plans: list[ColumnPlan],
    key_columns: tuple[str, ...],
) -> tuple[list[PreparedRow], list[Rejected], int]:
    """Konwertuje i waliduje rekordy. Zwraca (poprawne, odrzucone, liczba_duplikatów)."""
    by_key: dict[tuple, PreparedRow] = {}
    without_key: list[PreparedRow] = []
    rejected: list[Rejected] = []
    duplicates = 0

    for record in records:
        if record.error:
            rejected.append(Rejected(record.number, record.error, record.data))
            continue

        lookup = {name.lower(): value for name, value in record.data.items()}
        values: dict[str, Any] = {}
        problems: list[str] = []
        for plan in plans:
            try:
                value = plan.convert(lookup.get(plan.source_field.lower()))
            except ConversionError as exc:
                problems.append(f"{plan.column}: {exc}")
                continue
            if value is None and plan.required:
                problems.append(f"{plan.column}: brak wymaganej wartości")
                continue
            values[plan.column] = value

        if problems:
            rejected.append(Rejected(record.number, "; ".join(problems), record.data))
            continue

        row = PreparedRow(record.number, values, record.data)
        if not key_columns:
            without_key.append(row)
            continue

        key = tuple(values[k] for k in key_columns)
        if key in by_key:
            duplicates += 1
            log.warning(
                "Rekord %d ma ten sam klucz %s co rekord %d – zostaje nowszy (rekord %d)",
                record.number, _fmt_key(key_columns, key), by_key[key].number, record.number,
            )
        by_key[key] = row

    return list(by_key.values()) + without_key, rejected, duplicates


def _fmt_key(names: tuple[str, ...], values: tuple) -> str:
    return ", ".join(f"{n}={v}" for n, v in zip(names, values))
