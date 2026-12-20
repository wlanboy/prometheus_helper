# Metrik-Referenz

Alle Metriken, die `server.py` unter `/metrics` bereitstellt. Alle sind Gauges. Betrieb und Verhalten des Endpunkts stehen in [metrik-endpunkt.md](metrik-endpunkt.md).

## Target-Metriken

Labels: `job`, `instance` sowie die per `--key-label` angegebenen Labels (siehe [target-analyse.md](target-analyse.md)). Doppelte Label-Sets gibt `server.py` nur einmal aus, weil Prometheus Duplikate beim Scrape verwirft.

| Metrik | Beschreibung |
|---|---|
| `prometheus_helper_target_info{…,source}` | Herkunft des Targets (`scrape` oder `remote_write`), Wert immer 1 |
| `prometheus_helper_target_up` | 1 = Health `up`, sonst 0. Fehlt bei Health `unknown` (noch nicht gescrapt) und bei Remote-Write-Targets ohne `up`-Serie |
| `prometheus_helper_target_label_count` | Target-Labels nach dem Relabeling |
| `prometheus_helper_target_discovered_label_count` | Target-Labels vor dem Relabeling (`discoveredLabels`) |
| `prometheus_helper_target_relabel_dropped_labels` | durch Relabeling entfernte Labels |
| `prometheus_helper_target_metric_count` | gescrapte Metriken (`scrape_samples_scraped`) |
| `prometheus_helper_target_metric_count_post_relabeling` | gespeicherte Metriken nach `metric_relabel_configs` |
| `prometheus_helper_target_scrape_duration_seconds` | Dauer des letzten Scrapes |
| `prometheus_helper_target_series_added` | neue Serien pro Scrape (`scrape_series_added`) |
| `prometheus_helper_target_last_scrape_error` | 1 bei fehlgeschlagenem letztem Scrape, bei Remote-Write-Targets `up == 0` |

Den Fehlertext gibt es nur in `main.py`. Als Label würde er pro Fehlermeldung eine neue Serie erzeugen.

Label- und Metrikzahlen fehlen für Targets, zu denen die Quelle sie nicht liefert. Remote-Write-Targets haben zum Beispiel keine Labelzahlen.

## TSDB-Metriken

| Metrik | Beschreibung |
|---|---|
| `prometheus_helper_tsdb_head_series` | Serien im TSDB-Head |
| `prometheus_helper_tsdb_head_label_pairs` | Label-Paare im TSDB-Head |
| `prometheus_helper_tsdb_head_chunks` | Chunks im TSDB-Head |
| `prometheus_helper_tsdb_series_count_by_metric_name{name}` | Top-Metriken nach Serienanzahl |
| `prometheus_helper_tsdb_label_value_count_by_label_name{name}` | Top-Labels nach Cardinality |
| `prometheus_helper_tsdb_memory_bytes_by_label_name{name}` | Top-Labels nach Speicherverbrauch in Bytes |

Die Länge der Ranglisten bestimmt `--top-n`.

## Runtime-Metriken

| Metrik | Beschreibung |
|---|---|
| `prometheus_helper_runtime_start_time_seconds` | Startzeit des Prometheus-Prozesses als Unix-Timestamp. Uptime: `time() - prometheus_helper_runtime_start_time_seconds` |
| `prometheus_helper_runtime_reload_config_success` | 1 bei erfolgreichem letztem Config-Reload, sonst 0 |
| `prometheus_helper_runtime_goroutines` | laufende Goroutinen |
| `prometheus_helper_runtime_corruptions` | erkannte WAL-/Storage-Korruptionen. Kein `_total`-Suffix, weil der Wert ein Gauge ist |
| `prometheus_helper_runtime_storage_retention_seconds` | konfigurierte Retention in Sekunden. Die Dauer `15d` oder `1h30m` wird aus `storageRetention` umgerechnet |

## Status des Helpers

| Metrik | Beschreibung |
|---|---|
| `prometheus_helper_scrape_success{section}` | 1, wenn die Abfrage des Abschnitts (`targets`, `tsdb`, `runtime`) vollständig erfolgreich war, sonst 0. Auch Teilfehler wie eine gestörte Query-API setzen 0 |
| `prometheus_helper_scrape_duration_seconds{section}` | Dauer der Abfrage je Abschnitt in Sekunden |
| `prometheus_helper_last_refresh_timestamp_seconds` | Zeitpunkt der letzten Hintergrund-Aktualisierung, vor der ersten der Startzeitpunkt. Nur mit `--refresh-interval` größer als 0 |

Beispiele für Alerts auf diese Metriken stehen in [alerts.md](alerts.md).
