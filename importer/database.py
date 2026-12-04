"""Połączenie z bazą i zapis rekordów.

Zasady zapisu:
- cały plik zapisujemy w JEDNEJ transakcji – albo wchodzą wszystkie poprawne
  rekordy, albo (przy awarii bazy) nic,
- rekordy idą partiami (batch_size), każda partia w osobnym SAVEPOINT,
- jeśli baza odrzuci partię (np. naruszenie CHECK), partia jest wycofywana
  i zapisywana rekord po rekordzie – odrzucone zostają tylko błędne rekordy.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Iterator, Sequence

from sqlalchemy import MetaData, Table, create_engine, event, inspect, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import (
    ArgumentError,
    DBAPIError,
    NoSuchModuleError,
    NoSuchTableError,
    ProgrammingError,
    SQLAlchemyError,
)

from .errors import ConfigError, DatabaseError
from .transform import PreparedRow, Rejected

log = logging.getLogger(__name__)

CONNECT_TIMEOUT = 10  # s – bez limitu Windows potrafi czekać na martwy serwer ponad 2 minuty


@dataclass
class WriteResult:
    written: int = 0
    rejected: list[Rejected] = field(default_factory=list)


def safe_url(url: str) -> str:
    """Adres bazy z ukrytym hasłem – do logów."""
    try:
        return make_url(url).render_as_string(hide_password=True)
    except ArgumentError:
        return "<niepoprawny adres>"


def short_error(exc: BaseException) -> str:
    """Pierwsza linia komunikatu sterownika bazy, bez śmieci SQLAlchemy."""
    original = getattr(exc, "orig", None) or exc
    lines = str(original).strip().splitlines()
    return lines[0] if lines else type(original).__name__


def connect(url: str, retries: int = 3, delay: float = 5.0) -> Engine:
    """Tworzy połączenie i sprawdza je zapytaniem SELECT 1 (z ponowieniami)."""
    try:
        engine = create_engine(url, pool_pre_ping=True, connect_args=_timeout_args(url))
    except (ArgumentError, NoSuchModuleError) as exc:
        raise ConfigError(f"Niepoprawny adres bazy {safe_url(url)}: {exc}") from exc
    except ImportError as exc:
        raise ConfigError(
            f"Brak sterownika bazy danych ({exc.name}) – zainstaluj: pip install -r requirements.txt"
        ) from exc

    if engine.dialect.name == "sqlite":
        _fix_sqlite_transactions(engine)

    last_error: BaseException | None = None
    for attempt in range(1, retries + 1):
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            log.info("Połączono z bazą %s", safe_url(url))
            return engine
        except DBAPIError as exc:
            last_error = exc
            log.warning("Próba połączenia %d/%d nieudana: %s", attempt, retries, short_error(exc))
            if attempt < retries:
                time.sleep(delay)

    engine.dispose()
    raise DatabaseError(
        f"Nie udało się połączyć z bazą {safe_url(url)} po {retries} próbach: {short_error(last_error)}"
    )


def _timeout_args(url: str) -> dict:
    """Limit czasu nawiązania połączenia (chyba że podano go już w adresie)."""
    try:
        parsed = make_url(url)
    except ArgumentError:
        return {}
    if parsed.get_backend_name() in ("postgresql", "mysql", "mariadb") and "connect_timeout" not in parsed.query:
        return {"connect_timeout": CONNECT_TIMEOUT}
    return {}


def _fix_sqlite_transactions(engine: Engine) -> None:
    """SQLite (używany w testach): sterownik pysqlite domyślnie sam zarządza
    transakcjami i psuje SAVEPOINT/ROLLBACK. Przejmujemy BEGIN – przepis z
    dokumentacji SQLAlchemy."""

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection, _record):
        dbapi_connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _on_begin(conn):
        conn.exec_driver_sql("BEGIN")


def reflect_table(engine: Engine, name: str, schema: str | None = None) -> Table:
    """Odczytuje strukturę tabeli z bazy (kolumny, typy, NOT NULL, klucze)."""
    try:
        return Table(name, MetaData(), autoload_with=engine, schema=schema)
    except NoSuchTableError:
        raise ConfigError(
            f"Tabela '{name}' nie istnieje w bazie – utwórz ją skryptem z katalogu sql/"
        ) from None
    except SQLAlchemyError as exc:
        raise DatabaseError(f"Nie można odczytać struktury tabeli '{name}': {short_error(exc)}") from exc


def check_unique_key(engine: Engine, table: Table, keys: Sequence[str]) -> None:
    """Upsert wymaga PRIMARY KEY albo UNIQUE na kolumnach klucza – sprawdzamy to od razu."""
    wanted = set(keys)
    if wanted == {c.name for c in table.primary_key.columns}:
        return
    insp = inspect(engine)
    try:
        for uc in insp.get_unique_constraints(table.name, schema=table.schema):
            if set(uc["column_names"]) == wanted:
                return
    except NotImplementedError:  # pragma: no cover - zależy od dialektu
        pass
    for index in insp.get_indexes(table.name, schema=table.schema):
        if index.get("unique") and set(index["column_names"]) == wanted:
            return
    raise ConfigError(
        f"Kolumny klucza ({', '.join(keys)}) nie mają PRIMARY KEY ani UNIQUE w tabeli "
        f"{table.name} – tryb upsert nie zadziała"
    )


def build_statement(dialect: str, table: Table, columns: list[str], keys: Sequence[str], mode: str):
    """INSERT albo INSERT ... ON CONFLICT / ON DUPLICATE KEY UPDATE (upsert)."""
    if mode == "insert":
        return table.insert()

    to_update = [c for c in columns if c not in keys]

    if dialect in ("postgresql", "sqlite"):
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            from sqlalchemy.dialects.sqlite import insert
        stmt = insert(table)
        if not to_update:
            return stmt.on_conflict_do_nothing(index_elements=list(keys))
        return stmt.on_conflict_do_update(
            index_elements=list(keys),
            set_={c: stmt.excluded[c] for c in to_update},
        )

    if dialect in ("mysql", "mariadb"):
        from sqlalchemy.dialects.mysql import insert

        stmt = insert(table)
        if not to_update:
            return stmt.prefix_with("IGNORE")
        return stmt.on_duplicate_key_update({c: stmt.inserted[c] for c in to_update})

    raise ConfigError(f"Tryb upsert nie jest obsługiwany dla bazy '{dialect}' – użyj mode = insert")


def write_rows(
    engine: Engine,
    table: Table,
    rows: list[PreparedRow],
    keys: Sequence[str],
    mode: str,
    batch_size: int = 500,
    dry_run: bool = False,
) -> WriteResult:
    result = WriteResult()
    if not rows:
        return result

    columns = list(rows[0].values)
    stmt = build_statement(engine.dialect.name, table, columns, keys, mode)

    try:
        with engine.connect() as conn:
            with conn.begin() as transaction:
                for batch in _chunks(rows, batch_size):
                    if _execute_in_savepoint(conn, stmt, [r.values for r in batch]) is None:
                        result.written += len(batch)
                        continue

                    log.warning(
                        "Baza odrzuciła partię %d rekordów – zapisuję je pojedynczo, "
                        "żeby znaleźć błędne", len(batch),
                    )
                    for row in batch:
                        error = _execute_in_savepoint(conn, stmt, [row.values])
                        if error is None:
                            result.written += 1
                        else:
                            result.rejected.append(Rejected(row.number, f"baza danych: {error}", row.source))

                if dry_run:
                    transaction.rollback()
                    log.info("Tryb testowy (--dry-run) – transakcja wycofana, baza bez zmian")
    except DBAPIError as exc:
        raise DatabaseError(f"Błąd zapisu – cała transakcja wycofana: {short_error(exc)}") from exc
    except SQLAlchemyError as exc:
        raise DatabaseError(f"Błąd zapisu – cała transakcja wycofana: {exc}") from exc

    return result


def _execute_in_savepoint(conn: Connection, stmt, params: list[dict]) -> str | None:
    """Wykonuje zapis w SAVEPOINT. Zwraca None albo treść błędu odrzuconych danych.

    Błędy, które nie dotyczą danych (zerwane połączenie, błąd w SQL), są
    przekazywane dalej i przerywają import całego pliku.
    """
    try:
        with conn.begin_nested():
            conn.execute(stmt, params)
        return None
    except DBAPIError as exc:
        if exc.connection_invalidated or isinstance(exc, ProgrammingError):
            raise
        return short_error(exc)


def _chunks(items: list, size: int) -> Iterator[list]:
    for start in range(0, len(items), size):
        yield items[start:start + size]
