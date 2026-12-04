"""Interfejs wiersza poleceń."""

from __future__ import annotations

import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__
from .config import load_config
from .errors import ConfigError
from .runner import EXIT_ERROR, run_forever, run_once

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(message)s"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m importer",
        description="Jednostronny import danych z plików CSV/JSON do bazy PostgreSQL lub MySQL.",
        epilog="Kody wyjścia: 0 = OK, 1 = część rekordów odrzucona, 2 = błąd importu.",
    )
    parser.add_argument("-c", "--config", default="config.ini", help="plik konfiguracyjny (domyślnie config.ini)")
    parser.add_argument("-s", "--source", help="plik lub wzorzec plików – nadpisuje [source] path")
    parser.add_argument(
        "-i", "--interval", type=int, metavar="SEK",
        help="tryb cykliczny: import co SEK sekund (0 = jednorazowo) – nadpisuje [schedule]",
    )
    parser.add_argument(
        "--dry-run", action="store_true",
        help="test: odczyt, walidacja i zapis w transakcji, która jest wycofywana",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="więcej szczegółów w logu")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def setup_logging(log_file: Path | None, verbose: bool) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    formatter = logging.Formatter(LOG_FORMAT)

    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(formatter)
    root.addHandler(console)

    if log_file:
        try:
            log_file.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=5, encoding="utf-8")
        except OSError as exc:
            root.warning("Nie można pisać do pliku logu %s: %s", log_file, exc)
        else:
            handler.setFormatter(formatter)
            root.addHandler(handler)

    logging.getLogger("sqlalchemy").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"BŁĄD konfiguracji: {exc}", file=sys.stderr)
        return EXIT_ERROR

    setup_logging(cfg.log_file, args.verbose)

    source = str(Path(args.source).absolute()) if args.source else None
    interval = cfg.interval if args.interval is None else args.interval
    if interval < 0:
        logging.error("--interval nie może być ujemny")
        return EXIT_ERROR

    if interval > 0:
        return run_forever(cfg, interval, source, args.dry_run)
    return run_once(cfg, source, args.dry_run)
