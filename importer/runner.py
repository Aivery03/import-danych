"""Przebieg importu: znajdź pliki -> odczytaj -> zwaliduj -> zapisz -> zarchiwizuj."""

from __future__ import annotations

import csv
import glob
import json
import logging
import shutil
import signal
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import Table
from sqlalchemy.engine import Engine

from .config import Config
from .database import check_unique_key, connect, reflect_table, write_rows
from .errors import ImporterError
from .readers import read_records, source_fields
from .transform import Rejected, plan_columns, prepare_rows, resolve_key_columns

log = logging.getLogger(__name__)

EXIT_OK = 0        # wszystko zaimportowane
EXIT_PARTIAL = 1   # import się udał, ale część rekordów odrzucono
EXIT_ERROR = 2     # import przerwany (konfiguracja, plik, baza)

MIN_FILE_AGE = 5.0  # s – w trybie cyklicznym nie ruszamy plików, które ktoś właśnie zapisuje


@dataclass
class FileResult:
    path: Path
    read: int = 0
    written: int = 0
    rejected: int = 0
    duplicates: int = 0
    error: str | None = None

    @property
    def exit_code(self) -> int:
        if self.error:
            return EXIT_ERROR
        return EXIT_PARTIAL if self.rejected else EXIT_OK


def find_source_files(pattern: str) -> list[Path]:
    """Pojedynczy plik albo wzorzec (np. przychodzace/*.csv) – posortowane po nazwie."""
    if glob.has_magic(pattern):
        return sorted(Path(p) for p in glob.glob(pattern) if Path(p).is_file())
    path = Path(pattern)
    return [path] if path.is_file() else []


def run_once(
    cfg: Config,
    source: str | None = None,
    dry_run: bool = False,
    missing_ok: bool = False,
    min_age: float = 0.0,
) -> int:
    """Jeden przebieg importu. Zwraca kod wyjścia (EXIT_*).

    min_age – pomija pliki zmienione w ciągu ostatnich N sekund (mogą być
    jeszcze kopiowane); używane w trybie cyklicznym.
    """
    pattern = source or cfg.source.path
    files = find_source_files(pattern)
    if min_age > 0:
        fresh = [f for f in files if time.time() - f.stat().st_mtime < min_age]
        for f in fresh:
            log.info("Pomijam %s – plik zmieniony przed chwilą, wezmę go w następnym cyklu", f.name)
        files = [f for f in files if f not in fresh]
    if not files:
        if missing_ok:
            log.info("Brak plików do importu (%s)", pattern)
            return EXIT_OK
        log.error("Nie znaleziono pliku do importu: %s", pattern)
        return EXIT_ERROR

    target = cfg.target
    try:
        engine = connect(target.url, target.connect_retries, target.retry_delay)
    except ImporterError as exc:
        log.error("%s", exc)
        return EXIT_ERROR

    try:
        table = reflect_table(engine, target.table, target.schema)
        keys = resolve_key_columns(table, target.key_columns)
        if target.mode == "upsert":
            check_unique_key(engine, table, keys)
        results = [import_file(path, cfg, engine, table, keys, dry_run) for path in files]
    except ImporterError as exc:
        log.error("%s", exc)
        return EXIT_ERROR
    finally:
        engine.dispose()

    return max(r.exit_code for r in results)


def import_file(
    path: Path,
    cfg: Config,
    engine: Engine,
    table: Table,
    keys: tuple[str, ...],
    dry_run: bool = False,
) -> FileResult:
    result = FileResult(path)
    log.info("--- Import pliku %s -> tabela %s%s", path.name, table.name, " (TEST)" if dry_run else "")
    rejected: list[Rejected] = []
    try:
        records = read_records(path, cfg.source)
        result.read = len(records)
        if not records:
            log.warning("Plik %s nie zawiera żadnych rekordów", path.name)

        plans = plan_columns(table, cfg.mapping, source_fields(records), keys)
        rows, rejected, result.duplicates = prepare_rows(records, plans, keys)

        written = write_rows(
            engine, table, rows, keys, cfg.target.mode, cfg.target.batch_size, dry_run
        )
        result.written = written.written
        rejected += written.rejected
    except ImporterError as exc:
        result.error = str(exc)
        log.error("Import pliku %s przerwany: %s", path.name, exc)

    result.rejected = len(rejected)
    for item in sorted(rejected, key=lambda r: r.number):
        log.warning("Odrzucono rekord %d: %s", item.number, item.reason)
    if rejected:
        saved = save_rejected(path, rejected, cfg.rejects_dir)
        if saved:
            log.info("Odrzucone rekordy zapisano w %s", saved)

    if not result.error and not dry_run and cfg.source.archive_dir:
        try:
            moved = archive_file(path, cfg.source.archive_dir)
            log.info("Plik przeniesiono do archiwum: %s", moved)
        except OSError as exc:
            result.error = f"nie udało się przenieść pliku do archiwum: {exc}"
            log.error("%s", result.error)

    log.info(
        "Podsumowanie %s: odczytano %d, zapisano %d, odrzucono %d, duplikatów klucza %d%s",
        path.name, result.read, result.written, result.rejected, result.duplicates,
        " – BŁĄD" if result.error else "",
    )
    return result


def save_rejected(source: Path, rejected: list[Rejected], directory: Path) -> Path | None:
    """Zapisuje odrzucone rekordy do CSV, żeby można je było poprawić i wgrać ponownie."""
    target = directory / f"{source.stem}_odrzucone_{_timestamp()}.csv"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(["nr_rekordu", "powod", "dane"])
            for item in sorted(rejected, key=lambda r: r.number):
                writer.writerow([item.number, item.reason, json.dumps(item.data, ensure_ascii=False, default=str)])
    except OSError as exc:
        log.error("Nie udało się zapisać pliku z odrzuconymi rekordami: %s", exc)
        return None
    return target


def archive_file(path: Path, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / f"{_timestamp()}_{path.name}"
    return Path(shutil.move(str(path), str(target)))


def run_forever(cfg: Config, interval: int, source: str | None = None, dry_run: bool = False) -> int:
    """Tryb cykliczny: import co `interval` sekund aż do Ctrl+C / SIGTERM."""
    stop = threading.Event()

    def request_stop(signum, _frame):
        log.info("Otrzymano sygnał %s – kończę po bieżącym cyklu", signal.Signals(signum).name)
        stop.set()

    signal.signal(signal.SIGINT, request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)

    log.info("Tryb cykliczny: import co %d s (zatrzymanie: Ctrl+C)", interval)
    while not stop.is_set():
        started = time.monotonic()
        try:
            run_once(cfg, source, dry_run, missing_ok=True, min_age=MIN_FILE_AGE)
        except Exception:  # pętla ma przetrwać każdy nieprzewidziany błąd
            log.exception("Nieoczekiwany błąd – spróbuję ponownie w następnym cyklu")
        stop.wait(max(0.0, interval - (time.monotonic() - started)))

    log.info("Importer zatrzymany")
    return EXIT_OK


def _timestamp() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")
