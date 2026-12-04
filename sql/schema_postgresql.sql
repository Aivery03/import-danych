-- Tabela docelowa dla przykładowych danych (PostgreSQL).
-- Uruchomienie: psql -U importer -d magazyn -f sql/schema_postgresql.sql

CREATE TABLE IF NOT EXISTS produkty (
    id                INTEGER        PRIMARY KEY,
    nazwa             VARCHAR(200)   NOT NULL,
    kategoria         VARCHAR(100),
    cena              NUMERIC(10, 2) NOT NULL CHECK (cena >= 0),
    stan_magazynowy   INTEGER        NOT NULL DEFAULT 0 CHECK (stan_magazynowy >= 0),
    aktywny           BOOLEAN        NOT NULL DEFAULT TRUE,
    data_aktualizacji DATE,
    utworzono         TIMESTAMP      NOT NULL DEFAULT CURRENT_TIMESTAMP
);
