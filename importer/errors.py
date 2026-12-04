"""Wyjątki importera.

Podział jest prosty:
- ImporterError i jego podklasy przerywają import CAŁEGO pliku,
- ConversionError dotyczy JEDNEJ wartości – odrzucany jest tylko ten rekord.
"""


class ImporterError(Exception):
    """Bazowy wyjątek – błąd, przez który nie da się zaimportować pliku."""


class ConfigError(ImporterError):
    """Błędna lub niekompletna konfiguracja (plik .ini, mapowanie, tabela)."""


class SourceError(ImporterError):
    """Nie da się odczytać pliku źródłowego (brak pliku, zły format, kodowanie)."""


class DatabaseError(ImporterError):
    """Brak połączenia z bazą albo błąd zapisu – transakcja została wycofana."""


class ConversionError(ValueError):
    """Wartość nie pasuje do typu kolumny – odrzucamy tylko ten rekord."""
