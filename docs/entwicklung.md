# Entwicklung und Tests

## Umgebung

Das Projekt nutzt [uv](https://docs.astral.sh/uv/). Die Python-Version steht in `.python-version` (3.14), `pyproject.toml` verlangt mindestens diese Version. Das Docker-Image nutzt sie ebenfalls (`PYTHON_TAG` im `Dockerfile`).

```bash
uv sync
```

Laufzeit-Abhängigkeiten: `requests`, `python-dotenv`, `prometheus-client`, `pyyaml`. Dev-Gruppe: `pytest`, `ruff`, `pyright`, `types-pyyaml`.

Nach Änderungen an den Laufzeit-Abhängigkeiten die `requirements.txt` für das Docker-Image neu erzeugen. Der Befehl steht in ihrer Kopfzeile.

## Prüfungen

```bash
uv run ruff check
uv run pyright
uv run pytest
```

Genau diese drei Schritte führt auch `.github/workflows/ci.yml` bei Push auf `main`, bei Pull Requests und manuell aus. Der Workflow installiert mit `uv sync --locked`.

## Tests

| Datei | Gegenstand |
|---|---|
| `tests/test_main.py` | Client, Target-Auswertung, Median-Schwelle, Remote-Write, `--key-label`, `--fail-on`, Berichte |
| `tests/test_analysis.py` | Scrape-Prüfungen, Konfiguration, Regeln, Alerts, Server-Info, Eigenmetriken |
| `tests/test_server.py` | Collector, Cache-Modus, Fehlerverhalten je Abschnitt, Dauer-Parser |
| `tests/test_spring_client.py` | Parser, alle Fundarten, Schwellen, Abruf, Exit-Codes |
| `tests/conftest.py` | gemeinsame Testhilfen (Fake-Client, Beispiel-Serien, Fixture `use_main`) |

`pytest` findet die Module über `pythonpath = ["."]`. Die Tests laufen ohne laufenden Prometheus.

## Aufbau des Codes

| Datei | Aufgabe |
|---|---|
| `main.py` | Einstieg für den einmaligen Report |
| `server.py` | `PrometheusHelperCollector` (Live-Abfrage), `CachingCollector` (Hintergrund-Thread), HTTP-Server |
| `spring-client.py` | Parser für das Textformat, Prüfungen je Fundart, Bericht |
| `client.py` | `PrometheusClient`, `ConnectionSettings` (Anmeldung und TLS, auch für `spring-client.py`), Laden der Konfiguration |
| `models.py` | Datenklassen, Aufzählungen (`Health`, `Condition`, `ValueKind`), Umrechnung von Zeiten und Größen |
| `queries.py` | `SELF_QUERIES` für die Eigenmetriken |
| `collect.py` | Abfragefunktionen (`collect_*`) |
| `checks.py` | Bewertung: Median-Schwellen, Scrape-Prüfungen, Probleme aus Eigenmetriken |
| `report.py` | Textausgabe (`print_*`) |
| `cli.py` | gemeinsame Argumente, `--fail-on`, Exit-Codes |

Ein neues Modul muss auch in die `COPY`-Zeile des `Dockerfile`.

Eine neue Target-Metrik braucht das Feld in `TargetStatus`, seine Befüllung in `collect.py`, je einen Eintrag in `TARGET_GAUGES` (`server.py`) und `_target_columns` (`report.py`) sowie die Doku.

`spring-client.py` hat einen Bindestrich im Namen und lässt sich deshalb nicht per `import` laden. Die Tests laden es über den Dateipfad.

## Konventionen

- Texte für Ausgaben und Fehlermeldungen sind deutsch. Im Code stehen sie ohne Umlaute (ASCII), damit die Ausgabe in jedem Terminal stimmt.
- Fehler beim Abruf sind `PrometheusError` bzw. `MetricsError`. Die Einstiegsfunktionen fangen sie ab und beenden mit Exit-Code 1.
- Neue Metriken in `server.py` brauchen einen Eintrag in [metriken.md](metriken.md), neue Funde in `spring-client.py` einen in [spring-client.md](spring-client.md).
