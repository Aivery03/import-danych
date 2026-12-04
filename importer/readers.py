"""Odczyt plików źródłowych CSV i JSON.

Każdy czytnik zwraca listę SourceRecord. Rekord z błędem struktury
(np. zła liczba kolumn w CSV) nie przerywa odczytu – dostaje pole `error`
i zostanie później odrzucony. Błąd całego pliku (brak pliku, zły JSON)
kończy się wyjątkiem SourceError.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from .config import SourceConfig
from .errors import SourceError

CANDIDATE_DELIMITERS = ";,\t|"


@dataclass
class SourceRecord:
    number: int              # CSV: numer linii w pliku, JSON: numer elementu listy (od 1)
    data: dict[str, Any]
    error: str | None = None


def detect_format(path: Path, configured: str) -> str:
    if configured != "auto":
        return configured
    suffix = path.suffix.lower()
    if suffix in (".csv", ".txt"):
        return "csv"
    if suffix == ".json":
        return "json"
    raise SourceError(
        f"Nie rozpoznano formatu pliku {path.name} – ustaw [source] format = csv albo json"
    )


def read_records(path: Path, cfg: SourceConfig) -> list[SourceRecord]:
    fmt = detect_format(path, cfg.format)
    text = _read_text(path, cfg.encoding)
    if fmt == "csv":
        return parse_csv(text, cfg.csv_delimiter)
    return parse_json(text, cfg.json_root)


def source_fields(records: list[SourceRecord]) -> list[str]:
    """Nazwy wszystkich pól występujących w rekordach (w kolejności wystąpienia)."""
    seen: dict[str, None] = {}
    for record in records:
        for name in record.data:
            if not name.startswith("_"):
                seen.setdefault(name, None)
    return list(seen)


def _read_text(path: Path, encoding: str) -> str:
    try:
        text = path.read_text(encoding=encoding)
    except FileNotFoundError:
        raise SourceError(f"Plik nie istnieje: {path}") from None
    except UnicodeDecodeError:
        raise SourceError(
            f"Plik {path.name} nie jest zapisany w kodowaniu {encoding} "
            "(ustaw [source] encoding, np. cp1250)"
        ) from None
    except LookupError:
        raise SourceError(f"Nieznane kodowanie znaków: {encoding}") from None
    except OSError as exc:
        raise SourceError(f"Nie można odczytać pliku {path}: {exc}") from exc
    if not text.strip():
        raise SourceError(f"Plik {path.name} jest pusty")
    return text


# ---------------------------------------------------------------- CSV

def guess_delimiter(text: str) -> str:
    """Separator = znak, który najczęściej występuje w wierszu nagłówka.

    Patrzymy tylko na nagłówek, bo w danych mogą być przecinki dziesiętne
    (np. 12,50), które myliłyby wykrywanie.
    """
    header = text.lstrip().splitlines()[0]
    counts = {d: header.count(d) for d in CANDIDATE_DELIMITERS}
    best = max(counts, key=counts.get)
    return best if counts[best] > 0 else ","


def parse_csv(text: str, delimiter: str = "auto") -> list[SourceRecord]:
    if delimiter == "auto":
        delimiter = guess_delimiter(text)

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        header = [name.strip() for name in next(reader)]
        _check_header(header)

        records: list[SourceRecord] = []
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue  # pusta linia – pomijamy
            data = dict(zip(header, row))
            error = None
            if len(row) != len(header):
                error = f"zła liczba kolumn: oczekiwano {len(header)}, jest {len(row)}"
                if len(row) > len(header):
                    data["_nadmiarowe"] = row[len(header):]
            records.append(SourceRecord(reader.line_num, data, error))
    except csv.Error as exc:
        raise SourceError(f"Błąd składni CSV w linii {reader.line_num}: {exc}") from exc
    return records


def _check_header(header: list[str]) -> None:
    if any(not name for name in header):
        raise SourceError("Nagłówek CSV zawiera pustą nazwę kolumny")
    lowered = [name.lower() for name in header]
    duplicates = sorted({name for name in lowered if lowered.count(name) > 1})
    if duplicates:
        raise SourceError(f"Nagłówek CSV zawiera powtórzone kolumny: {', '.join(duplicates)}")


# ---------------------------------------------------------------- JSON

def parse_json(text: str, root: str = "") -> list[SourceRecord]:
    try:
        # parse_float=Decimal – ceny typu 19.99 nie tracą precyzji przez float
        data = json.loads(text, parse_float=Decimal)
    except json.JSONDecodeError as exc:
        raise SourceError(
            f"Niepoprawny JSON (linia {exc.lineno}, kolumna {exc.colno}): {exc.msg}"
        ) from exc

    if root:
        for part in root.split("."):
            if not isinstance(data, dict) or part not in data:
                raise SourceError(f"W pliku JSON nie ma klucza '{root}' ([source] json_root)")
            data = data[part]

    if not isinstance(data, list):
        hint = "" if root else " – jeśli lista jest głębiej, ustaw [source] json_root"
        raise SourceError(f"Oczekiwano listy obiektów JSON, a jest {type(data).__name__}{hint}")

    records = []
    for number, item in enumerate(data, start=1):
        if isinstance(item, dict):
            records.append(SourceRecord(number, item))
        else:
            records.append(SourceRecord(number, {"_wartosc": item}, "element listy nie jest obiektem JSON"))
    return records
