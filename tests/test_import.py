"""Testy całego przebiegu importu na prawdziwej bazie.

Domyślnie na SQLite (plik w katalogu tymczasowym). Żeby uruchomić te same
testy na PostgreSQL albo MySQL, ustaw zmienną IMPORTER_TEST_DB_URL, np.:

    IMPORTER_TEST_DB_URL=postgresql+psycopg://importer:importer@localhost:5432/magazyn pytest
"""

import os
import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from importer.config import load_config
from importer.runner import EXIT_ERROR, EXIT_OK, EXIT_PARTIAL, run_once

ROOT = Path(__file__).resolve().parent.parent
TEST_DB_URL = os.environ.get("IMPORTER_TEST_DB_URL")

pytestmark = pytest.mark.filterwarnings("ignore::sqlalchemy.exc.SAWarning")


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    shutil.copytree(ROOT / "dane", tmp_path / "dane")
    return tmp_path


@pytest.fixture
def db_url(workdir: Path) -> str:
    url = TEST_DB_URL or f"sqlite:///{workdir / 'test.db'}"
    engine = create_engine(url)
    schema_file = "schema_mysql.sql" if engine.dialect.name in ("mysql", "mariadb") else "schema_postgresql.sql"
    schema = (ROOT / "sql" / schema_file).read_text(encoding="utf-8")
    statement = schema[schema.index("CREATE TABLE"):]
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS produkty"))
        conn.execute(text(statement))
    engine.dispose()
    return url


def make_config(
    workdir: Path,
    db_url: str,
    source: str = "dane/produkty.csv",
    source_extra: str = "",
    extra: str = "",
) -> Path:
    path = workdir / "config.ini"
    path.write_text(
        f"[source]\npath = {source}\n{source_extra}"
        f"[target]\nurl = {db_url}\ntable = produkty\nkey_columns = id\n"
        f"connect_retries = 1\nretry_delay = 0\n"
        f"[general]\nlog_file =\n{extra}",
        encoding="utf-8",
    )
    return path


def query(db_url: str, sql: str):
    engine = create_engine(db_url)
    with engine.connect() as conn:
        rows = conn.execute(text(sql)).all()
    engine.dispose()
    return rows


def test_import_csv_is_repeatable(workdir, db_url):
    cfg = load_config(make_config(workdir, db_url))
    assert run_once(cfg) == EXIT_OK
    assert run_once(cfg) == EXIT_OK  # drugi raz: upsert, bez duplikatów
    assert query(db_url, "SELECT COUNT(*) FROM produkty")[0][0] == 8
    nazwa, cena, aktywny = query(db_url, "SELECT nazwa, cena, aktywny FROM produkty WHERE id = 6")[0]
    assert nazwa == "Router 4G (wycofany)"
    assert Decimal(str(cena)) == Decimal("399.00")
    assert not aktywny


def test_import_json_with_mapping_updates_rows(workdir, db_url):
    run_once(load_config(make_config(workdir, db_url)))
    mapping = (
        "[mapping]\nid = sku\nnazwa = name\nkategoria = category\ncena = price\n"
        "stan_magazynowy = stock\naktywny = active\ndata_aktualizacji = updated\n"
    )
    cfg = load_config(make_config(
        workdir, db_url, source="dane/produkty.json", source_extra="json_root = produkty\n", extra=mapping,
    ))

    assert run_once(cfg) == EXIT_OK
    assert query(db_url, "SELECT COUNT(*) FROM produkty")[0][0] == 10
    assert Decimal(str(query(db_url, "SELECT cena FROM produkty WHERE id = 2")[0][0])) == Decimal("1249.99")


def test_bad_records_are_rejected_and_reported(workdir, db_url):
    cfg = load_config(make_config(workdir, db_url, source="dane/produkty_z_bledami.csv"))
    assert run_once(cfg) == EXIT_PARTIAL

    rows = query(db_url, "SELECT id, nazwa FROM produkty ORDER BY id")
    assert rows == [(11, "Tester okablowania PRO"), (19, "Wkrętak precyzyjny")]

    reports = list((workdir / "odrzucone").glob("*.csv"))
    assert len(reports) == 1
    lines = reports[0].read_text(encoding="utf-8-sig").splitlines()[1:]
    rejected_lines = sorted(int(line.split(";")[0]) for line in lines)
    assert rejected_lines == [3, 4, 5, 6, 7, 8, 10]
    assert "baza danych" in next(line for line in lines if line.startswith("5;"))  # CHECK (cena >= 0)


def test_dry_run_does_not_change_database(workdir, db_url):
    cfg = load_config(make_config(workdir, db_url))
    assert run_once(cfg, dry_run=True) == EXIT_OK
    assert query(db_url, "SELECT COUNT(*) FROM produkty")[0][0] == 0


def test_archive_after_success(workdir, db_url):
    cfg = load_config(make_config(workdir, db_url, source="dane/*.csv", source_extra="archive_dir = archiwum\n"))

    assert run_once(cfg) == EXIT_PARTIAL           # jeden z plików ma błędne rekordy
    assert not list((workdir / "dane").glob("*.csv"))
    assert len(list((workdir / "archiwum").glob("*.csv"))) == 2
    assert run_once(cfg, missing_ok=True) == EXIT_OK  # nic nowego do importu


def test_missing_file_and_missing_table(workdir, db_url):
    cfg = load_config(make_config(workdir, db_url, source="dane/nie_ma.csv"))
    assert run_once(cfg) == EXIT_ERROR

    engine = create_engine(db_url)
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE produkty"))
    engine.dispose()
    cfg = load_config(make_config(workdir, db_url))
    assert run_once(cfg) == EXIT_ERROR


def test_unreachable_database(workdir):
    pytest.importorskip("psycopg")
    cfg = load_config(make_config(workdir, "postgresql+psycopg://x:y@10.255.255.1:5432/brak?connect_timeout=2"))
    assert run_once(cfg) == EXIT_ERROR
