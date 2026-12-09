# LogLens

LogLens analizuje logi Serilog w formacie CLEF / compact JSON. Pakiet Pythona
strumieniowo wczytuje logi, analizuje błędy i czasy odpowiedzi w DuckDB/pandas
oraz tworzy raporty Markdown, HTML i CSV. Generator przykładowych logów
korzysta z C# i .NET 8.
Plan rozwoju: [ROADMAP.md](ROADMAP.md).
Mapa kodu: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Instalacja i uruchomienie

Wymagany jest Python 3.12 lub nowszy. Z katalogu repozytorium:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -c 'import loglens; print(loglens.__version__)'
```

Na Windows aktywuj środowisko poleceniem `.venv\Scripts\Activate.ps1`
w PowerShell. Instalacja zależności wymaga indeksu pakietów lub lokalnie
przygotowanych pakietów.

## Przykładowa analiza

Po instalacji uruchom `loglens demo`, aby zobaczyć raport Markdown z próbki
CLEF dołączonej do pakietu. Próbka zawiera jedno nieudane żądanie do
`/api/orders`. Polecenie działa z dowolnego katalogu i nie wymaga .NET.
Użyj `loglens demo --out demo.md`, aby zapisać raport do pliku. Rozszerzenia
`.html` i `.csv` wybierają odpowiednio HTML i CSV.

## Sprawdzenie projektu

```bash
ruff check . --fix
pytest -q
```

Testy korzystają z `src/` przez konfigurację pytest, więc po zainstalowaniu
narzędzi można je uruchamiać bez instalacji samego pakietu.
Testy Pythona działają niezależnie od środowiska .NET.
