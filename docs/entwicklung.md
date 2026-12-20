# Entwicklung und Tests

## Umgebung

Das Projekt nutzt [uv](https://docs.astral.sh/uv/). Die Python-Version steht in `.python-version` (3.14), `pyproject.toml` verlangt mindestens 3.11.

```bash
uv sync
```

Laufzeit-Abhängigkeiten: `requests`, `python-dotenv`, `prometheus-client`. Dev-Gruppe: `pytest`, `ruff`, `pyright`.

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
| `tests/test_server.py` | Collector, Cache-Modus, Fehlerverhalten je Abschnitt, Dauer-Parser |
| `tests/test_spring_client.py` | Parser, alle Fundarten, Schwellen, Abruf, Exit-Codes |
| `tests/conftest.py` | gemeinsame Testhilfen (Fake-Client, Beispiel-Serien) |

`pytest` findet die Module über `pythonpath = ["."]`. Die Tests laufen ohne laufenden Prometheus.

## Aufbau des Codes

| Datei | Aufgabe |
|---|---|
| `main.py` | `PrometheusClient`, Datenklassen, Abfragefunktionen (`collect_*`), Ausgabe (`print_*`), `SELF_QUERIES` für die Eigenmetriken, gemeinsame Argumente. Die anderen Skripte importieren daraus |
| `server.py` | `PrometheusHelperCollector` (Live-Abfrage), `CachingCollector` (Hintergrund-Thread), HTTP-Server |
| `spring-client.py` | Parser für das Textformat, Prüfungen je Fundart, Bericht |

`spring-client.py` hat einen Bindestrich im Namen und lässt sich deshalb nicht per `import` laden. Die Tests laden es über den Dateipfad.

## Konventionen

- Texte für Ausgaben und Fehlermeldungen sind deutsch. Im Code stehen sie ohne Umlaute (ASCII), damit die Ausgabe in jedem Terminal stimmt.
- Fehler beim Abruf sind `PrometheusError` bzw. `MetricsError`. Die Einstiegsfunktionen fangen sie ab und beenden mit Exit-Code 1.
- Neue Metriken in `server.py` brauchen einen Eintrag in [metriken.md](metriken.md), neue Funde in `spring-client.py` einen in [spring-client.md](spring-client.md).
