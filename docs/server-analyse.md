# Erweiterte Analysen

`main.py` gibt nach Target-Tabelle, TSDB-Übersicht und Runtime-Info weitere Abschnitte aus. `server.py` stellt die Werte als Metriken bereit (siehe [metriken.md](metriken.md)). Jede Zusatzabfrage ist optional: Schlägt sie fehl, steht eine Warnung auf stderr, der Lauf endet deshalb nicht mit Exit-Code 1.

## Scrape-Prüfungen

| Prüfung | Quelle | Beschreibung |
|---|---|---|
| Veraltete Targets | `lastScrape`, `scrapeInterval` aus `/api/v1/targets` | Letzter Scrape liegt länger als das 3-Fache des Intervalls zurück. Ohne bekanntes Intervall oder bei noch nie gescrapten Targets entfällt die Prüfung |
| sample_limit | `/api/v1/status/config` | Ein Target nutzt mindestens 90 % des `sample_limit` seines Jobs. Gezählt werden die Samples nach `metric_relabel_configs` |
| Verworfene Targets | `/api/v1/targets?state=dropped` | Anzahl je Job. Zeigt Relabeling-Regeln, die Targets entfernen |
| Auffällige Jobs ohne Filter | `/api/v1/status/config` | Jobs mit auffälligen Targets (siehe `--factor`), die keine `metric_relabel_configs` haben. Zusätzlich der Hinweis, wenn auch ein `sample_limit` fehlt |

Die Konfiguration wird als YAML gelesen. Prometheus maskiert Passwörter darin selbst.

## Regeln und Alerts

- `/api/v1/rules`: Regeln mit `health=err` samt Fehlertext. Eine Gruppe gilt als langsam, wenn die Auswertung länger dauert als das Intervall.
- `/api/v1/alerts`: feuernde und wartende Alerts. `Watchdog` und `InfoInhibitor` bleiben außen vor.
- `/api/v1/alertmanagers`: aktive und verworfene Alertmanager. Gibt es Alert-Regeln, aber keinen aktiven Alertmanager, wird das als Problem gemeldet.

## Server-Info

Version aus `/api/v1/status/buildinfo`, Retention-Flags aus `/api/v1/status/flags` und der Fortschritt des WAL-Replays aus `/api/v1/status/walreplay`. Die Replay-Abfrage liefert je nach Version nach dem Start einen Fehler und wird dann übersprungen.

## Eigenmetriken

Per Query-API ausgewertet, in der Ausgabe nur, wenn die Serie existiert (Remote-Write-Werte fehlen zum Beispiel ohne Remote-Write):

| Gruppe | Werte |
|---|---|
| Wachstum und Churn | neue Serien der letzten Stunde, Churn relativ zum Head, Veränderung der Head-Serien in 24 h, Samples pro Sekunde |
| Speicher | Blocks, WAL, Retention-Limit, Belegung des Limits, fehlgeschlagene Compactions und Block-Reloads |
| Remote-Write | fehlgeschlagene und verworfene Samples pro Sekunde, Rückstand |
| Alertmanager | verworfene Benachrichtigungen, Sendefehler |
| Limits | Überschreitungen von `sample_limit`, `body_size_limit`, `label_limit` und `target_limit` in der letzten Stunde |

Die Abfragen stehen in `SELF_QUERIES` in `queries.py`.

## `--deep`: Label-Cardinality der Top-Metriken

`uv run main.py --deep` ruft für jede Metrik der Rangliste „Top Metriken nach Serienanzahl“ `/api/v1/series` ab und zählt die unterschiedlichen Werte je Label. So zeigt sich, welches Label eine Metrik aufbläht. Bei mehr als 20 000 Serien kürzt Prometheus die Antwort, die Zählung ist dann als unvollständig markiert. Die Abfrage kann bei großen Metriken dauern und ist deshalb nur auf Anfrage aktiv und nicht Teil von `server.py`.

## Nicht enthalten

Die Prüfung auf fehlende `HELP`- und `TYPE`-Angaben fehlt. `/api/v1/targets/metadata` liefert nur vorhandene Metadaten und taugt deshalb nicht als Vergleichsbasis. `spring-client.py` prüft Metrik-Qualität am einzelnen Endpunkt.
