# Spring-Boot-Analyse (`spring-client.py`)

`spring-client.py` liest den Prometheus-Endpunkt einer einzelnen Spring-Boot-Anwendung (`/actuator/prometheus`) und sucht nach Ursachen für hohe Cardinality, bevor die Serien im Prometheus landen.

```bash
uv run spring-client.py http://app:8080/actuator/prometheus
uv run spring-client.py --file metrics.txt
uv run spring-client.py --max-buckets 20 --top-n 10
uv run spring-client.py --fail-on-findings
```

## Quelle der Metriken

Eine URL und `--file` schließen sich aus.

- **URL:** als Argument oder aus `SPRING_METRICS_URL`.
- **Datei:** `--file metrics.txt`, `-` liest von stdin.
- **Kodierung:** UTF-8. Eine Datei oder Eingabe in anderer Kodierung beendet das Skript mit Exit-Code 1.
- **Format:** Textformat 0.0.4 oder OpenMetrics. OpenMetrics erkennt das Skript an der letzten Zeile `# EOF`.
- Beim HTTP-Abruf sendet das Skript `Accept: text/plain;version=0.0.4`, weil Spring sonst je nach Header OpenMetrics liefert.
- Antworten mit HTML-Inhalt (typisch bei SSO-Loginseiten) und HTTP 401/403 sind Fehler.

## Zugangsdaten

Die Zugangsdaten stehen nur in Umgebungsvariablen oder in der `.env`, damit sie nicht in der Shell-History landen.

| Variable | Beschreibung |
|---|---|
| `SPRING_METRICS_URL` | URL des Endpunkts |
| `SPRING_METRICS_USER`, `SPRING_METRICS_PASSWORD` | Basic Auth. Ist nur eine der beiden gesetzt, bricht das Skript ab |
| `SPRING_METRICS_TOKEN` | Bearer-Token, hat Vorrang vor Basic Auth |
| `SPRING_METRICS_VERIFY_SSL` | `true`/`false`, Standard `true` |
| `SPRING_METRICS_CA_BUNDLE` | Pfad zu einem CA-Bundle |

`--insecure`, `--ca-file`, `--timeout` und `--env-file` funktionieren wie bei `main.py` (siehe [konfiguration.md](konfiguration.md)).

## Schwellen

| Option | Standard | Wirkung |
|---|---|---|
| `--max-total-series` | 10000 | Serien am gesamten Endpunkt |
| `--max-series` | 1000 | Serien je Metrik |
| `--max-buckets` | 30 | Buckets je Histogramm |
| `--max-label-values` | 100 | verschiedene Werte je Label und Metrik |
| `--max-value-length` | 100 | Zeichen je Labelwert |
| `--top-n` | 5 | Einträge je Rangliste |

## Cardinality-Probleme

Diese Funde treiben die Serienzahl. Sie zählen für `--fail-on-findings`.

| Kennung | Fund |
|---|---|
| `GESAMT` | mehr Serien am Endpunkt als `--max-total-series`. Das fällt auch auf, wenn keine einzelne Metrik ihre Grenze überschreitet |
| `BUCKETS` | Histogramm mit mehr Buckets als `--max-buckets`. Typische Ursache ist `management.metrics.distribution.percentiles-histogram` mit bis zu 276 Buckets je Serie. Abhilfe: `service-level-objectives` oder `minimum-expected-value`/`maximum-expected-value` |
| `SERIEN` | Metrik mit mehr Serien als `--max-series`. Die Meldung nennt die Zahl der Werte je Label und zeigt, welche Labels die Serien vervielfachen |
| `LABEL` | Label mit mehr Werten als `--max-label-values` |
| `ID-LABEL` | Labelname lässt IDs erwarten (siehe unten) |
| `ID-WERT` | Labelwerte sehen wie IDs aus (siehe unten) |
| `LANGER-WERT` | Labelwert länger als `--max-value-length` |

### IDs als Label

`ID-LABEL` prüft den Namen: `user_id`, `session_id`, `request_id`, `trace_id`, `span_id`, `customer_id`, `order_id`, `account_id`, `transaction_id`, `correlation_id`, `email`, `username`, `ip`, `remote_addr` und Varianten. `client_id` gehört nicht dazu, weil Kafka-Metriken es immer tragen, mit einem fest konfigurierten Namen.

`ID-WERT` prüft den Inhalt auf diese Muster:

| Muster | Beispiel |
|---|---|
| UUID | `3f2a9c1e-…` |
| E-Mail-Adresse | `a@example.com` |
| Hex-ID ab 16 Zeichen | `9f86d081884c7d65…` |
| Zahl als Pfadsegment | `/orders/4711` statt `/orders/{id}` |
| Query-String | `/search?q=abc` |
| lange Zahl ab 6 Stellen | `1234567` |

Ein numerisches Pfadsegment entsteht meist, wenn ein Client wie `RestTemplate` oder `WebClient` mit einer fertig zusammengesetzten URL statt mit einem URI-Template aufgerufen wird.

Die Einstufung hängt von der Zahl der Werte ab:

- `ID-LABEL`: ab 10 Werten Cardinality-Problem, darunter Hinweis.
- `ID-WERT`: ab 2 Werten Cardinality-Problem, weil solche Werte mit der Zeit unbegrenzt wachsen. Bei genau einem Wert ist er meist fest konfiguriert, etwa ein Git-Commit in `build_info` oder eine Instanz-UUID. Dann ist es nur ein Hinweis.

## Hinweise zur Metrik-Qualität

Diese Funde erhöhen die Serienzahl nicht oder nur wenig. Sie erscheinen in einem eigenen Abschnitt und zählen nicht für `--fail-on-findings`.

| Kennung | Fund |
|---|---|
| `BUCKET-GRENZEN` | Bei der Mehrheit der Histogramme einer Metrik liegen 99 % der Werte im kleinsten Bucket, oder mindestens die Hälfte liegt über der größten Grenze. Die Grenzen passen nicht zum Wertebereich, oft wegen einer falschen Einheit. Histogramme mit weniger als 20 Beobachtungen zählen nicht |
| `SCHREIBWEISE` | Labelwerte unterscheiden sich nur in der Groß-/Kleinschreibung (`GET`/`get`). Jede Variante ist eine eigene Serie |
| `LEERER-WERT` | Ein Label ist in manchen Serien leer und in anderen gesetzt. Ein Histogramm zählt dabei als eine Serie, nicht jeder Bucket einzeln |
| `EINHEIT` | Der Name enthält eine Nicht-Basiseinheit wie `_ms` oder `_ns`, oder ein Zeitwert wie `latency` hat keine Einheit im Namen |
| `COUNTER-NULL` | Ein Counter mit mehreren Serien steht in allen auf 0. Counter mit nur einer Serie ignoriert das Skript, weil Spring viele davon anlegt, z. B. `tomcat_sessions_rejected_sessions` |

Ob ein Gauge konstant ist oder sich wie ein Counter verhält, lässt sich aus einem einzelnen Abruf nicht erkennen. Das prüft das Skript nicht.

## `_max`-Gauges

Zu jedem Timer legt Micrometer eine Gauge `<name>_max` mit denselben Labels an, etwa `http_server_requests_seconds_max`. Damit Funde nicht doppelt erscheinen, prüft das Skript diese Gauge nicht, wenn der zugehörige Timer am Endpunkt als Histogramm oder Summary vorhanden ist. In den Ranglisten taucht sie weiterhin auf.

## Ausgabe

1. Zahl der Metriken und Serien insgesamt
2. Top-Metriken nach Serien
3. Top-Histogramme nach Bucket-Serien
4. Top-Labels nach Anzahl verschiedener Werte
5. Abschnitt „Cardinality-Probleme“
6. Abschnitt „Hinweise zur Metrik-Qualität“

Gleiche Fundarten stehen jeweils untereinander.

## Exit-Codes

| Code | Bedeutung |
|---|---|
| 0 | Analyse abgeschlossen |
| 1 | Fehler bei Abruf, Datei, Zugangsdaten oder Format |
| 2 | Cardinality-Probleme gefunden, nur mit `--fail-on-findings` |

## Im Container

Das Docker-Image startet standardmäßig `server.py`. Für das Skript wird der Entrypoint überschrieben (siehe [docker.md](docker.md)).
