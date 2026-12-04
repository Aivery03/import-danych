# Importer CSV/JSON → PostgreSQL / MySQL

Prosta, **jednostronna** wymiana danych między dwoma niezależnymi systemami:
system źródłowy wystawia dane w pliku (CSV albo JSON), a importer wczytuje je,
sprawdza i zapisuje do relacyjnej bazy danych. Dane płyną tylko w jedną stronę
(plik → baza), a baza nigdy nie zapisuje niczego z powrotem do źródła.

Importer można uruchomić ręcznie albo cyklicznie: wbudowaną pętlą, z `cron`
albo z Harmonogramu zadań Windows.

---

## 1. Jak to działa

```
 ┌──────────────────┐     ┌────────────┐    ┌─────────────┐    ┌──────────────┐    ┌──────────────────┐
 │ System źródłowy  │     │  ODCZYT    │    │ MAPOWANIE   │    │   ZAPIS      │    │ Baza docelowa    │
 │ (eksport plików) │───▶ │ CSV / JSON │──▶ │ i WALIDACJA │──▶ │ 1 transakcja │──▶ │ PostgreSQL/MySQL │
 └──────────────────┘     └────────────┘    └─────────────┘    └──────────────┘    └──────────────────┘
                                │                  │                  │
                                ▼                  ▼                  ▼
                          błąd pliku →       zły rekord →        błąd bazy →
                          plik pominięty     odrzucone/*.csv     rollback całości
```

1. **Odczyt** (`readers.py`): rozpoznaje format po rozszerzeniu, w CSV sam wykrywa
   separator (`;` lub `,`), obsługuje BOM z Excela. W JSON lista rekordów może
   być zagnieżdżona (`json_root`). Liczby z JSON czytane są jako `Decimal`, więc
   ceny nie tracą precyzji.
2. **Mapowanie i walidacja** (`transform.py`, `converters.py`): importer
   **odczytuje strukturę tabeli z bazy** (nazwy kolumn, typy, `NOT NULL`, długości),
   więc typów nie trzeba nigdzie powtarzać. Każda wartość jest konwertowana na
   typ kolumny: liczby z przecinkiem `12,50`, daty `2026-12-04` i `04.12.2026`,
   wartości logiczne `tak/nie`, `true/false`, `1/0`. Rekord z błędną wartością
   jest odrzucany, a reszta pliku idzie dalej.
3. **Zapis** (`database.py`): cały plik zapisuje się w **jednej transakcji**.
   Domyślny tryb `upsert` dodaje nowe rekordy i aktualizuje istniejące
   (po kluczu, np. `id`), więc ponowny import tego samego pliku nie tworzy
   duplikatów. Rekordy idą partiami w `SAVEPOINT`. Jeśli baza odrzuci partię,
   np. przez naruszenie `CHECK`, importer zapisuje ją rekord po rekordzie
   i odrzuca tylko błędne rekordy.
4. **Po imporcie**: odrzucone rekordy trafiają do `odrzucone/<plik>_odrzucone_<data>.csv`
   (numer rekordu, powód, oryginalne dane). Plik źródłowy można przenieść do
   archiwum (`archive_dir`).

## 2. Struktura repozytorium

```
importer/
  cli.py          – parametry wiersza poleceń, logowanie
  config.py       – wczytanie i sprawdzenie pliku .ini
  readers.py      – odczyt CSV i JSON
  converters.py   – konwersja wartości na typy kolumn
  transform.py    – mapowanie pól na kolumny, walidacja, duplikaty kluczy
  database.py     – połączenie (z ponowieniami), upsert, transakcja, savepointy
  runner.py       – przebieg importu, archiwizacja, tryb cykliczny
  errors.py       – własne wyjątki
sql/              – skrypty tworzące tabelę docelową (PostgreSQL i MySQL)
dane/             – przykładowe dane (poprawne CSV, CSV z błędami, JSON z innego systemu)
tests/            – testy (pytest)
config.example.ini        – przykład: CSV → PostgreSQL
config.json.example.ini   – przykład: JSON z innymi nazwami pól → MySQL ([mapping])
docker-compose.yml        – bazy testowe PostgreSQL i MySQL
```

## 3. Instalacja

Wymagany jest Python 3.10 lub nowszy.

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### Baza danych

Najprościej uruchomić bazy z Dockera. Tabela `produkty` utworzy się sama:

```bash
docker compose up -d
```

Na istniejącym serwerze tabelę tworzy się ręcznie:

```bash
psql -U importer -d magazyn -f sql/schema_postgresql.sql      # PostgreSQL
mysql -u importer -p magazyn < sql/schema_mysql.sql           # MySQL
```

## 4. Konfiguracja

```bash
cp config.example.ini config.ini     # Windows: copy config.example.ini config.ini
```

| Sekcja / klucz | Opis | Domyślnie |
|---|---|---|
| `[source] path` | plik albo wzorzec, np. `przychodzace/*.csv` | wymagane |
| `[source] format` | `auto` (po rozszerzeniu), `csv`, `json` | `auto` |
| `[source] encoding` | kodowanie pliku, dla starych plików z Windows `cp1250` | `utf-8-sig` |
| `[source] csv_delimiter` | `auto`, `;`, `,`, `tab` | `auto` |
| `[source] json_root` | klucz z listą rekordów, np. `produkty` albo `dane.produkty` | cały plik |
| `[source] archive_dir` | dokąd przenieść plik po udanym imporcie | nie przenosi |
| `[target] url` | adres bazy (patrz niżej) | wymagane |
| `[target] table` / `schema` | tabela docelowa (i opcjonalnie schemat) | wymagane |
| `[target] key_columns` | kolumny identyfikujące rekord, np. `id` | wymagane dla `upsert` |
| `[target] mode` | `upsert` (dodaj lub zaktualizuj) albo `insert` (tylko dodaj) | `upsert` |
| `[target] batch_size` | ile rekordów w jednej partii | `500` |
| `[target] connect_retries` / `retry_delay` | ponowienia połączenia i odstęp w sekundach | `3` / `5` |
| `[mapping]` | `kolumna_w_bazie = pole_w_pliku`, gdy nazwy się różnią | dopasowanie po nazwie |
| `[general] rejects_dir` | katalog na odrzucone rekordy | `odrzucone` |
| `[general] log_file` | plik logu (rotowany, 5 × 1 MB); puste = tylko konsola | `logs/importer.log` |
| `[schedule] interval_seconds` | `0` = jednorazowo, `>0` = co tyle sekund | `0` |

Adresy baz:

```
postgresql+psycopg://użytkownik:hasło@host:5432/baza
mysql+pymysql://użytkownik:hasło@host:3306/baza?charset=utf8mb4
```

Hasła nie trzeba trzymać w pliku. Zmienna środowiskowa `IMPORTER_DB_URL`
nadpisuje `[target] url`. Plik `config.ini` jest w `.gitignore`, więc
nie trafi do repozytorium.

Ścieżki względne w konfiguracji liczą się **od katalogu pliku .ini**, a nie od
bieżącego katalogu. Dzięki temu z crona działają tak samo jak z terminala.

## 5. Uruchomienie

```bash
# jednorazowo (ręcznie)
python -m importer -c config.ini

# inny plik niż w konfiguracji
python -m importer -c config.ini -s dane/produkty_z_bledami.csv

# test: odczyt, walidacja i zapis w transakcji, którą importer na końcu wycofuje
python -m importer -c config.ini --dry-run

# JSON z innego systemu, z mapowaniem nazw pól
python -m importer -c config.json.example.ini

# pomoc
python -m importer --help
```

### Tryb cykliczny

**Wbudowana pętla** importuje co N sekund, aż do Ctrl+C albo `SIGTERM`. Pojedynczy błąd,
np. chwilowy brak bazy, nie zatrzymuje pętli. Pliki zmienione w ostatnich
5 sekundach są pomijane do następnego cyklu, bo mogą być jeszcze kopiowane.

```bash
python -m importer -c config.ini --interval 60
```

Typowy układ to katalog skrzynki odbiorczej z archiwum:

```ini
[source]
path = przychodzace/*.csv
archive_dir = archiwum
```

**cron (Linux)**: import co 15 minut. `flock` pilnuje, żeby dwa przebiegi
nie ruszyły jednocześnie:

```cron
*/15 * * * * cd /opt/import-danych && flock -n /tmp/importer.lock .venv/bin/python -m importer -c config.ini >> logs/cron.log 2>&1
```

**Harmonogram zadań (Windows)**:

```bat
schtasks /Create /TN "Import produktow" /SC MINUTE /MO 15 ^
  /TR "C:\import-danych\.venv\Scripts\python.exe -m importer -c C:\import-danych\config.ini"
```

## 6. Obsługa błędów

| Sytuacja | Reakcja importera |
|---|---|
| Brak lub błąd pliku konfiguracyjnego, zła wartość opcji | komunikat z nazwą sekcji i klucza, kod 2 |
| Plik źródłowy nie istnieje, jest pusty, w złym kodowaniu | plik pominięty, komunikat z podpowiedzią, kod 2 |
| Niepoprawny JSON / CSV | komunikat z numerem linii, plik pominięty, kod 2 |
| Rekord CSV ze złą liczbą kolumn | rekord odrzucony, reszta pliku importowana |
| Wartość niezgodna z typem (`abc` jako cena, `31.02.2026`, `może`) | rekord odrzucony z opisem, który to był błąd |
| Brak wartości w kolumnie `NOT NULL` | rekord odrzucony |
| Tekst dłuższy niż `VARCHAR(n)` | rekord odrzucony |
| Ten sam klucz kilka razy w pliku | ostrzeżenie, zapisuje się ostatnia wersja |
| Baza odrzuca rekord (`CHECK`, `UNIQUE`, zakres) | tylko ten rekord odrzucony (savepoint), reszta zapisana |
| Baza niedostępna przy starcie | 3 próby co 5 s, potem kod 2 |
| Zerwane połączenie w trakcie zapisu | **rollback całego pliku**, plik zostaje na miejscu, kod 2 |
| Brak tabeli, brak `PRIMARY KEY`/`UNIQUE` dla `upsert`, brak wymaganych kolumn w pliku | błąd konfiguracji przed zapisem, kod 2 |
| Brak sterownika bazy | komunikat `pip install -r requirements.txt`, kod 2 |

Hasło do bazy jest w logach zawsze zamaskowane (`importer:***@host`).

### Kody wyjścia

| Kod | Znaczenie |
|---|---|
| `0` | wszystko zaimportowane |
| `1` | import wykonany, ale część rekordów odrzucono (szczegóły w `odrzucone/`) |
| `2` | import przerwany: konfiguracja, plik albo baza |

Kody wyjścia przydają się w skryptach i monitoringu, np. `python -m importer ... || wyślij_alert`.

## 7. Przykład działania

Plik `dane/produkty_z_bledami.csv` celowo zawiera błędy:

```
INFO    --- Import pliku produkty_z_bledami.csv -> tabela produkty
WARNING Rekord 9 ma ten sam klucz id=11 co rekord 2 – zostaje nowszy (rekord 9)
WARNING Baza odrzuciła partię 3 rekordów – zapisuję je pojedynczo, żeby znaleźć błędne
WARNING Odrzucono rekord 3: nazwa: brak wymaganej wartości
WARNING Odrzucono rekord 4: cena: 'abc' nie jest liczbą
WARNING Odrzucono rekord 5: baza danych: new row for relation "produkty" violates check constraint "produkty_cena_check"
WARNING Odrzucono rekord 6: aktywny: 'może' nie jest wartością logiczną (tak/nie, true/false, 1/0)
WARNING Odrzucono rekord 7: data_aktualizacji: '31.02.2026' nie jest poprawną datą (RRRR-MM-DD lub DD.MM.RRRR)
WARNING Odrzucono rekord 8: zła liczba kolumn: oczekiwano 7, jest 6
WARNING Odrzucono rekord 10: stan_magazynowy: '2,5' nie jest liczbą całkowitą
INFO    Odrzucone rekordy zapisano w odrzucone/produkty_z_bledami_odrzucone_20261204_132908.csv
INFO    Podsumowanie produkty_z_bledami.csv: odczytano 10, zapisano 2, odrzucono 7, duplikatów klucza 1
```

W CSV „rekord N” oznacza numer linii w pliku (nagłówek to linia 1). W JSON
oznacza numer elementu listy.

## 8. Testy

```bash
pip install -r requirements-dev.txt
pytest                                      # na SQLite, bez instalowania bazy
```

Te same testy end-to-end działają na prawdziwej bazie:

```bash
IMPORTER_TEST_DB_URL=postgresql+psycopg://importer:importer@localhost:5432/magazyn pytest
IMPORTER_TEST_DB_URL="mysql+pymysql://importer:importer@127.0.0.1:3306/magazyn?charset=utf8mb4" pytest
```

> Uwaga: testy end-to-end usuwają i tworzą od nowa tabelę `produkty`, więc
> uruchamiaj je tylko na bazie testowej.

Testy sprawdzają konwersje typów, odczyt CSV i JSON (BOM, separator, błędy
składni), powtarzalność importu (upsert), mapowanie JSON, odrzucanie błędnych
rekordów (także przez `CHECK` w bazie), `--dry-run`, archiwizację, brak pliku,
brak tabeli i niedostępną bazę. Testy przechodzą na SQLite, PostgreSQL 16
i MariaDB 10.11.

## 9. Ograniczenia i możliwe rozszerzenia

- Plik wczytywany jest w całości do pamięci. Przy plikach rzędu setek MB
  trzeba by przejść na odczyt strumieniowy.
- Importer niczego nie usuwa z bazy: rekordu, który zniknął z pliku, nie
  kasuje. Synchronizacja z usuwaniem to osobny temat (np. kolumna „aktywny”).
- Tabela musi istnieć. Importer jej nie tworzy, bo schemat bazy to decyzja
  administratora, nie skryptu.
- Możliwe rozszerzenia: tabela z historią przebiegów (`import_log`),
  powiadomienie e-mail przy kodzie 2, obsługa JSON Lines.
