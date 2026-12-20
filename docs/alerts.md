# Alert-Beispiele

Die Regeln arbeiten mit den Metriken aus [metriken.md](metriken.md). Schwellen und `for`-Zeiten sind Ausgangswerte und müssen zur eigenen Umgebung passen.

## Helper kann Prometheus nicht abfragen

```yaml
- alert: PrometheusHelperScrapeFailed
  expr: prometheus_helper_scrape_success == 0
  for: 5m
```

Greift pro Abschnitt (`targets`, `config`, `dropped_targets`, `tsdb`, `runtime`, `rules`, `alerts`, `self`, `build`), auch bei Teilfehlern.

## Hintergrund-Aktualisierung bleibt stehen

```yaml
- alert: PrometheusHelperStale
  expr: time() - prometheus_helper_last_refresh_timestamp_seconds > 300
  for: 5m
```

Greift auch, wenn schon die erste Aktualisierung nach dem Start nicht fertig wird. Dazu steht in der Metrik vor dem ersten Refresh der Startzeitpunkt. Die Regel setzt den Cache-Modus voraus.

## Weitere Ansätze

Diese Regeln sind nicht Teil des Projekts, ergeben sich aber direkt aus den Metriken:

```yaml
- alert: PrometheusConfigReloadFailed
  expr: prometheus_helper_runtime_reload_config_success == 0
  for: 5m

- alert: PrometheusStorageCorruption
  expr: prometheus_helper_runtime_corruptions > 0

- alert: PrometheusTargetDown
  expr: prometheus_helper_target_up == 0
  for: 10m
```

Alerts auf die erweiterten Metriken (siehe [server-analyse.md](server-analyse.md)):

```yaml
- alert: PrometheusTargetStale
  expr: >
    prometheus_helper_target_last_scrape_age_seconds
    > 3 * prometheus_helper_target_scrape_interval_seconds
  for: 5m

- alert: PrometheusTargetNearSampleLimit
  expr: prometheus_helper_target_sample_limit_ratio > 0.9
  for: 15m

- alert: PrometheusRuleEvaluationFailing
  expr: prometheus_helper_rules_failing > 0
  for: 10m

- alert: PrometheusStorageAlmostFull
  expr: prometheus_helper_storage_used_ratio > 0.9
  for: 30m

- alert: PrometheusSeriesChurnHigh
  expr: prometheus_helper_head_series_churn_1h > 0.5
  for: 1h

- alert: PrometheusRemoteWriteBehind
  expr: prometheus_helper_remote_write_lag_seconds > 300
  for: 10m
```

Die Schwellen für Churn und Rückstand sind Ausgangswerte.
