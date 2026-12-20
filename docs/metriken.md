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

## Zusätzliche Target-Metriken

Gleiche Labels wie die Target-Metriken.

| Metrik | Beschreibung |
|---|---|
| `prometheus_helper_target_last_scrape_age_seconds` | Sekunden seit dem letzten Scrape. Nur für gescrapte Targets |
| `prometheus_helper_target_scrape_interval_seconds` | Scrape-Intervall des Targets |
| `prometheus_helper_target_sample_limit_ratio` | gespeicherte Samples im Verhältnis zum `sample_limit` des Jobs. Nur für Jobs mit Limit |
| `prometheus_helper_dropped_targets{job}` | durch Relabeling verworfene Targets je Job |

## Regeln, Alerts und Server-Info

| Metrik | Beschreibung |
|---|---|
| `prometheus_helper_rules_failing` | Regeln mit `health=err` |
| `prometheus_helper_rule_groups_slow` | Regelgruppen, deren Auswertung länger als das Intervall dauert |
| `prometheus_helper_alerts{state}` | Alerts nach `firing` und `pending`, ohne `Watchdog` und `InfoInhibitor` |
| `prometheus_helper_alertmanagers{state}` | Alertmanager nach `active` und `dropped` |
| `prometheus_helper_server_info{version}` | Version des Prometheus-Servers, Wert immer 1 |
| `prometheus_helper_wal_replay_progress` | Fortschritt des WAL-Replays, 1 = abgeschlossen |

## Eigenmetriken von Prometheus

Je eine Gauge ohne Labels. Sie fehlt, wenn die zugrunde liegende Serie nicht existiert. Die Abfragen stehen in [server-analyse.md](server-analyse.md).

| Metrik | Beschreibung |
|---|---|
| `prometheus_helper_head_series_created_1h` | neue Serien der letzten Stunde |
| `prometheus_helper_head_series_churn_1h` | neue Serien der letzten Stunde je Head-Serie |
| `prometheus_helper_head_series_delta_24h` | Veränderung der Head-Serien in 24 Stunden |
| `prometheus_helper_samples_appended_rate` | eingehende Samples pro Sekunde |
| `prometheus_helper_storage_blocks_bytes` / `storage_wal_bytes` | Größe von Blocks und WAL |
| `prometheus_helper_storage_retention_size_bytes` | Retention-Limit, fehlt ohne Größenlimit |
| `prometheus_helper_storage_used_ratio` | Belegung des Retention-Limits |
| `prometheus_helper_compactions_failed_1d` / `reloads_failed_1d` | fehlgeschlagene Compactions und Block-Reloads in 24 Stunden |
| `prometheus_helper_remote_write_failed_rate` / `remote_write_dropped_rate` | fehlgeschlagene und verworfene Samples pro Sekunde |
| `prometheus_helper_remote_write_lag_seconds` | Rückstand von Remote-Write |
| `prometheus_helper_notifications_dropped_rate` / `notifications_errors_1h` | verworfene Benachrichtigungen und Sendefehler |
| `prometheus_helper_limit_exceeded_{sample,body_size,label,target}_1h` | Überschreitungen der Scrape-Limits in der letzten Stunde |

## Status des Helpers

| Metrik | Beschreibung |
|---|---|
| `prometheus_helper_scrape_success{section}` | 1, wenn die Abfrage des Abschnitts (`targets`, `config`, `dropped_targets`, `tsdb`, `runtime`, `rules`, `alerts`, `self`, `build`) vollständig erfolgreich war, sonst 0. Auch Teilfehler wie eine gestörte Query-API setzen 0 |
| `prometheus_helper_scrape_duration_seconds{section}` | Dauer der Abfrage je Abschnitt in Sekunden |
| `prometheus_helper_last_refresh_timestamp_seconds` | Zeitpunkt der letzten Hintergrund-Aktualisierung, vor der ersten der Startzeitpunkt. Nur mit `--refresh-interval` größer als 0 |

Beispiele für Alerts auf diese Metriken stehen in [alerts.md](alerts.md).
