# Target-Analyse (`main.py`)

`main.py` fragt `/api/v1/targets` und die Query-API ab und gibt pro Target eine Tabelle aus.

```bash
uv run main.py
uv run main.py --factor 3
uv run main.py --key-label cluster
```

## Ermittelte Werte

| Spalte | Quelle |
|---|---|
| `METRIKEN` | `scrape_samples_scraped` |
| `GESPEICHERT` | `scrape_samples_post_metric_relabeling`, also nach `metric_relabel_configs` |
| `LABELS` | Anzahl der Target-Labels nach dem Relabeling (`labels`) |
| `LABELS_ROH` | Anzahl vor dem Relabeling (`discoveredLabels`) |
| `RELABEL_ENTF` | Differenz aus `LABELS_ROH` und `LABELS`, also die durch Relabeling entfernten Labels |
| `DAUER(s)` | `scrape_duration_seconds` |
| `NEUE_SERIEN` | `scrape_series_added` |
| `HEALTH` | `health` aus der Targets-API, bei Remote-Write aus `up` abgeleitet |
| `AUFFAELLIG` | Markierung `METRIKEN`, `LABELS` oder `METRIKEN+LABELS` |

Fehlende Werte erscheinen als `n/a`. Die Tabelle ist nach der Metrikanzahl absteigend sortiert.

Alle Metrikwerte kommen aus einer einzigen Instant-Query (`{__name__=~"up|scrape_samples_scraped|…"}`). Scheitert sie, gibt das Tool eine Warnung auf stderr aus und zeigt die Targets ohne Scrape-Werte. Der Lauf endet dann mit Exit-Code 1.

## Auffällige Targets

Ein Target ist auffällig, wenn seine Metrik- oder Labelanzahl über `Median × Faktor` liegt. Der Standardfaktor ist 2, einstellbar per `--factor`. Der Median wird von einzelnen Ausreißern nicht verzerrt, der Mittelwert würde es.

- Die Metrikschwelle berücksichtigt alle Targets mit bekannter Metrikanzahl.
- Die Labelschwelle berücksichtigt nur gescrapte Targets, weil Remote-Write-Targets keine Labelanzahl haben.
- Die Ausgabe nennt Median und Schwelle beider Werte.

## Targets mit Scrape-Fehler

Als fehlerhaft gilt ein Target mit gesetztem `lastError` oder mit Health `down`. Diese Targets werden unter der Tabelle gesondert aufgelistet. Bei Remote-Write-Targets gibt es keinen Fehlertext, die Liste vermerkt dann `up == 0`.

## Remote-Write-Targets

Scrape-Ergebnisse, die nur per Remote-Write ankommen (z. B. von Grafana Alloy), tauchen nicht in `/api/v1/targets` auf. Das Tool erkennt sie an den Serien `up` und `scrape_samples_scraped`, die zu keinem aktiven Target gehören, und kennzeichnet sie mit der Quelle `remote_write`.

- Labelanzahl und Fehlertext sind für sie nicht verfügbar.
- Die Health ist `up`, `down` oder `n/a`, wenn keine `up`-Serie existiert.

## Gleiche job/instance-Paare

Targets werden über `job` und `instance` zugeordnet. Gibt es mehrere Serien mit gleichem Paar, bleibt pro Paar nur ein Wert übrig. Das Tool warnt dann auf stderr. Typische Ursachen:

- Mehrere Alloy-Agents oder Cluster schicken per Remote-Write gleiche `job`/`instance`-Paare.
- Relabeling setzt `instance` auf den Pod-Namen, und der Pod hat mehrere Ports.

Mit `--key-label cluster` wird das Label Teil des Schlüssels. Die Option ist mehrfach angebbar. Die Targets erscheinen dann getrennt, in der Tabelle als `job/instance cluster=…`, in `server.py` als zusätzliches Label an den `prometheus_helper_target_*`-Metriken.

Labelnamen müssen gültige Prometheus-Labelnamen sein und dürfen nicht mit `__` beginnen. Reserviert sind `job`, `instance`, `source`, `name` und `section`.
