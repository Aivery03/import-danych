"""Wczytywanie i sprawdzanie pliku konfiguracyjnego (.ini).

Ścieżki względne w konfiguracji liczone są od katalogu, w którym leży plik
konfiguracyjny – dzięki temu skrypt działa tak samo z crona / Harmonogramu
zadań, niezależnie od bieżącego katalogu.
"""

from __future__ import annotations

import configparser
import os
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from .errors import ConfigError

ENV_DB_URL = "IMPORTER_DB_URL"  # zmienna środowiskowa nadpisująca [target] url
FORMATS = ("auto", "csv", "json")
MODES = ("upsert", "insert")


@dataclass(frozen=True)
class SourceConfig:
    path: str                      # plik albo wzorzec, np. dane/przychodzace/*.csv
    format: str = "auto"           # auto = po rozszerzeniu pliku
    encoding: str = "utf-8-sig"    # utf-8-sig radzi sobie też z BOM z Excela
    csv_delimiter: str = "auto"
    json_root: str = ""            # klucz z listą rekordów, np. "produkty" lub "dane.produkty"
    archive_dir: Path | None = None


@dataclass(frozen=True)
class TargetConfig:
    url: str
    table: str
    schema: str | None = None
    key_columns: tuple[str, ...] = ()
    mode: str = "upsert"
    batch_size: int = 500
    connect_retries: int = 3
    retry_delay: float = 5.0


@dataclass(frozen=True)
class Config:
    source: SourceConfig
    target: TargetConfig
    mapping: dict[str, str] = field(default_factory=dict)  # kolumna_w_bazie -> pole_w_pliku
    rejects_dir: Path = Path("odrzucone")
    log_file: Path | None = None
    interval: int = 0


def load_config(path: str | Path) -> Config:
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"Nie znaleziono pliku konfiguracyjnego: {path}")

    parser = configparser.ConfigParser(interpolation=None)
    parser.optionxform = str  # zachowaj wielkość liter (ważne w [mapping])
    try:
        with path.open(encoding="utf-8") as f:
            parser.read_file(f)
    except (configparser.Error, UnicodeDecodeError) as exc:
        raise ConfigError(f"Niepoprawny plik konfiguracyjny {path}: {exc}") from exc

    base_dir = path.resolve().parent

    def resolve(value: str) -> Path:
        p = Path(value).expanduser()
        return p if p.is_absolute() else base_dir / p

    for section in ("source", "target"):
        if not parser.has_section(section):
            raise ConfigError(f"Brak sekcji [{section}] w {path}")

    src = parser["source"]
    tgt = parser["target"]

    # --- [source] ---
    if not src.get("path", "").strip():
        raise ConfigError("[source] path: podaj plik lub wzorzec plików do importu")
    fmt = src.get("format", "auto").strip().lower()
    if fmt not in FORMATS:
        raise ConfigError(f"[source] format: dozwolone wartości to {', '.join(FORMATS)}, jest '{fmt}'")
    delimiter = src.get("csv_delimiter", "auto").strip() or "auto"
    if delimiter.lower() == "tab":
        delimiter = "\t"
    if delimiter != "auto" and len(delimiter) != 1:
        raise ConfigError("[source] csv_delimiter: podaj jeden znak, 'tab' albo 'auto'")
    archive = src.get("archive_dir", "").strip()

    source = SourceConfig(
        path=str(resolve(src["path"].strip())),
        format=fmt,
        encoding=src.get("encoding", "utf-8-sig").strip() or "utf-8-sig",
        csv_delimiter=delimiter,
        json_root=src.get("json_root", "").strip(),
        archive_dir=resolve(archive) if archive else None,
    )

    # --- [target] ---
    url = os.environ.get(ENV_DB_URL) or tgt.get("url", "").strip()
    if not url:
        raise ConfigError(f"[target] url: podaj adres bazy danych (albo ustaw zmienną {ENV_DB_URL})")
    try:
        make_url(url)
    except ArgumentError as exc:
        raise ConfigError(f"[target] url: niepoprawny adres bazy danych ({exc})") from exc

    table = tgt.get("table", "").strip()
    if not table:
        raise ConfigError("[target] table: podaj nazwę tabeli docelowej")

    mode = tgt.get("mode", "upsert").strip().lower()
    if mode not in MODES:
        raise ConfigError(f"[target] mode: dozwolone wartości to {', '.join(MODES)}, jest '{mode}'")

    keys = tuple(k.strip() for k in tgt.get("key_columns", "").split(",") if k.strip())
    if mode == "upsert" and not keys:
        raise ConfigError("[target] key_columns: tryb upsert wymaga kolumn klucza (np. id)")

    target = TargetConfig(
        url=url,
        table=table,
        schema=tgt.get("schema", "").strip() or None,
        key_columns=keys,
        mode=mode,
        batch_size=_positive_int(tgt, "batch_size", 500),
        connect_retries=_positive_int(tgt, "connect_retries", 3),
        retry_delay=_non_negative_float(tgt, "retry_delay", 5.0),
    )

    # --- [mapping] (opcjonalnie) ---
    mapping: dict[str, str] = {}
    if parser.has_section("mapping"):
        mapping = {col.strip(): fld.strip() for col, fld in parser["mapping"].items() if fld.strip()}

    # --- [general] i [schedule] (opcjonalnie) ---
    general = parser["general"] if parser.has_section("general") else {}
    rejects_dir = resolve(general.get("rejects_dir", "odrzucone").strip() or "odrzucone")
    log_value = general.get("log_file", "logs/importer.log").strip()
    log_file = resolve(log_value) if log_value else None

    interval = 0
    if parser.has_section("schedule"):
        interval = _non_negative_int(parser["schedule"], "interval_seconds", 0)

    return Config(
        source=source,
        target=target,
        mapping=mapping,
        rejects_dir=rejects_dir,
        log_file=log_file,
        interval=interval,
    )


def _positive_int(section, key: str, default: int) -> int:
    value = _number(section, key, default, int)
    if value < 1:
        raise ConfigError(f"[{section.name}] {key}: wartość musi być większa od 0")
    return value


def _non_negative_int(section, key: str, default: int) -> int:
    value = _number(section, key, default, int)
    if value < 0:
        raise ConfigError(f"[{section.name}] {key}: wartość nie może być ujemna")
    return value


def _non_negative_float(section, key: str, default: float) -> float:
    value = _number(section, key, default, float)
    if value < 0:
        raise ConfigError(f"[{section.name}] {key}: wartość nie może być ujemna")
    return value


def _number(section, key, default, kind):
    raw = section.get(key, "").strip()
    if not raw:
        return default
    try:
        return kind(raw)
    except ValueError:
        raise ConfigError(f"[{section.name}] {key}: '{raw}' nie jest liczbą") from None
