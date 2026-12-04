-- Tabela docelowa dla przykładowych danych (MySQL 8.0.16+ / MariaDB 10.4+).
-- Uruchomienie: mysql -u importer -p magazyn < sql/schema_mysql.sql

CREATE TABLE IF NOT EXISTS produkty (
    id                INT            NOT NULL PRIMARY KEY,
    nazwa             VARCHAR(200)   NOT NULL,
    kategoria         VARCHAR(100),
    cena              DECIMAL(10, 2) NOT NULL CHECK (cena >= 0),
    stan_magazynowy   INT            NOT NULL DEFAULT 0 CHECK (stan_magazynowy >= 0),
    aktywny           BOOLEAN        NOT NULL DEFAULT TRUE,
    data_aktualizacji DATE,
    utworzono         DATETIME       NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE = InnoDB DEFAULT CHARSET = utf8mb4 COLLATE = utf8mb4_unicode_ci;
