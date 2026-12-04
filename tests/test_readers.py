from decimal import Decimal
from pathlib import Path

import pytest

from importer.config import SourceConfig
from importer.errors import SourceError
from importer.readers import guess_delimiter, parse_csv, parse_json, read_records


def test_guess_delimiter_ignores_decimal_commas():
    assert guess_delimiter("id;cena\n1;12,50\n") == ";"
    assert guess_delimiter("id,cena\n1,12.50\n") == ","
    assert guess_delimiter("id\tcena\n") == "\t"


def test_parse_csv_basic():
    records = parse_csv("id;nazwa\n1;Kabel\n\n2;Patchcord\n")
    assert [r.number for r in records] == [2, 4]          # numery linii w pliku
    assert records[0].data == {"id": "1", "nazwa": "Kabel"}
    assert all(r.error is None for r in records)


def test_parse_csv_wrong_column_count_marks_record():
    records = parse_csv("id;nazwa\n1;Kabel;nadmiar\n2\n")
    assert "oczekiwano 2, jest 3" in records[0].error
    assert records[0].data["_nadmiarowe"] == ["nadmiar"]
    assert "oczekiwano 2, jest 1" in records[1].error


def test_parse_csv_duplicate_header():
    with pytest.raises(SourceError, match="powtórzone"):
        parse_csv("id;ID\n1;2\n")


def test_read_csv_with_bom(tmp_path: Path):
    path = tmp_path / "excel.csv"
    path.write_bytes("﻿id;nazwa\n1;Zażółć\n".encode("utf-8"))
    records = read_records(path, SourceConfig(path=str(path)))
    assert records[0].data == {"id": "1", "nazwa": "Zażółć"}


def test_read_missing_and_empty_file(tmp_path: Path):
    with pytest.raises(SourceError, match="nie istnieje"):
        read_records(tmp_path / "brak.csv", SourceConfig(path="x"))
    empty = tmp_path / "pusty.csv"
    empty.write_text("  \n")
    with pytest.raises(SourceError, match="pusty"):
        read_records(empty, SourceConfig(path="x"))


def test_unknown_extension(tmp_path: Path):
    path = tmp_path / "dane.xml"
    path.write_text("<a/>")
    with pytest.raises(SourceError, match="format"):
        read_records(path, SourceConfig(path=str(path)))


def test_parse_json_root_and_decimal():
    records = parse_json('{"dane": {"produkty": [{"id": 1, "cena": 19.99}, 5]}}', "dane.produkty")
    assert records[0].data["cena"] == Decimal("19.99")
    assert records[1].error == "element listy nie jest obiektem JSON"


def test_parse_json_errors():
    with pytest.raises(SourceError, match="linia"):
        parse_json('[{"id": 1,}]')
    with pytest.raises(SourceError, match="listy"):
        parse_json('{"id": 1}')
    with pytest.raises(SourceError, match="nie ma klucza"):
        parse_json('{"a": []}', "b")
