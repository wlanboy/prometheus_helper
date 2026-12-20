# Alert-Beispiele

Die Regeln arbeiten mit den Metriken aus [metriken.md](metriken.md). Schwellen und `for`-Zeiten sind Ausgangswerte und müssen zur eigenen Umgebung passen.

## Helper kann Prometheus nicht abfragen

```yaml
- alert: PrometheusHelperScrapeFailed
  expr: prometheus_helper_scrape_success == 0
  for: 5m
```

Greift pro Abschnitt (`targets`, `tsdb`, `runtime`), auch bei Teilfehlern.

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
