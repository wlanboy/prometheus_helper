# Prometheus Helper

Kommandozeilen-Tool, das den Status eines Prometheus-Servers abfragt und einen Überblick über dessen aktive Scrape-Targets liefert. Die Anmeldung erfolgt per HTTP Basic Auth oder Bearer-Token. Für jedes Target werden folgende Werte ermittelt:

- Anzahl der gescrapten Metriken (`scrape_samples_scraped`) sowie der davon tatsächlich gespeicherten nach `metric_relabel_configs` (`scrape_samples_post_metric_relabeling`)
- Anzahl der Target-Labels nach dem Relabeling sowie roh vor dem Relabeling (`discoveredLabels`). Die Differenz zeigt, wie viele Labels durch Relabeling entfernt werden
- Scrape-Dauer (`scrape_duration_seconds`)
- Anzahl neu hinzugekommener Serien pro Scrape (`scrape_series_added`)
- letzter Scrape-Fehler (`lastError`)

Neben den aktiven Targets aus `/api/v1/targets` werden auch Targets berücksichtigt, deren Scrape-Ergebnisse nur per Remote-Write ankommen (z. B. von Grafana Alloy). Sie werden über die Serien `up`/`scrape_samples_scraped` erkannt und mit der Quelle `remote_write` gekennzeichnet. Labelanzahl und Fehlertext sind für sie nicht verfügbar; die Health wird aus `up` abgeleitet.

Targets, deren Metrik- und/oder Labelanzahl über dem Doppelten des Medians aller Targets liegt (Faktor per `--factor` einstellbar), werden in der Ausgabe als auffällig markiert. Der Median wird im Gegensatz zum Mittelwert nicht von einzelnen Ausreißern verzerrt. So lassen sich Targets identifizieren, die besonders viele Metriken oder besonders viele Labels liefern. Targets mit fehlgeschlagenem letzten Scrape werden gesondert aufgelistet.

Zusätzlich wird eine globale TSDB-Übersicht (`/api/v1/status/tsdb`) ausgegeben: Serien-/Label-Paar-/Chunk-Anzahl sowie die Top-Metriken und -Labels nach Serienanzahl und Speicherverbrauch. Das ist nützlich, um Cardinality-Probleme unabhängig von einzelnen Targets zu erkennen.

Weitere Abschnitte (Details in [docs/server-analyse.md](docs/server-analyse.md)): veraltete Targets, Nähe zum `sample_limit`, verworfene Targets, Jobs ohne `metric_relabel_configs`, Regeln und Alerts, Alertmanager, Server-Version und WAL-Replay sowie Eigenmetriken zu Series-Churn, Speicher, Remote-Write und Scrape-Limits.

Außerdem wird eine Runtime-Info-Übersicht (`/api/v1/status/runtimeinfo`) ausgegeben: Startzeit, letzter Config-Reload, konfigurierte Storage-Retention sowie erkannte WAL-/Storage-Korruptionen. Das ist nützlich, um den Prometheus-Server selbst (nicht nur seine Targets) im Blick zu behalten.

## Bauen

Das Projekt braucht Python 3.14 und nutzt [uv](https://docs.astral.sh/uv/) zur Verwaltung der virtuellen Umgebung und der Abhängigkeiten.

```bash
uv sync
```

Damit wird die virtuelle Umgebung angelegt und `requests`, `python-dotenv`, `prometheus-client` und `pyyaml` installiert.

## Konfigurieren

Die Zugangsdaten werden über Umgebungsvariablen bzw. eine `.env`-Datei bereitgestellt. Als Vorlage dient `.env.example`:

```bash
cp .env.example .env
```

Die Skripte suchen die `.env` im aktuellen Verzeichnis und, falls dort keine liegt, in den übergeordneten Verzeichnissen. Mit `--env-file` lässt sich eine andere Datei angeben.

Anschließend in der `.env` anpassen:

| Variable | Pflicht | Beschreibung |
|---|---|---|
| `PROMETHEUS_URL` | ja | Basis-URL des Prometheus-Servers, z. B. `https://prometheus.example.com` |
| `PROMETHEUS_USER` | nein | Benutzername für Basic Auth |
| `PROMETHEUS_PASSWORD` | nein | Passwort für Basic Auth |
| `PROMETHEUS_VERIFY_SSL` | nein | `true`/`false`, SSL-Zertifikatsprüfung aktivieren/deaktivieren (Standard: `true`) |
| `PROMETHEUS_CA_BUNDLE` | nein | Pfad zu einem CA-Bundle, z. B. `/etc/ssl/certs/ca-certificates.crt` für eine eigene CA |
| `PROMETHEUS_TOKEN` | nein | Bearer-Token, z. B. für Prometheus hinter OpenShift oder einem OAuth-Proxy. Hat Vorrang vor Basic Auth |

Ist das Zertifikat von einer eigenen CA signiert, `PROMETHEUS_CA_BUNDLE` bzw. `--ca-file` auf das CA-Bundle setzen. `requests` nutzt standardmäßig nur das certifi-Bundle und nicht den System-Store. Nur als Notlösung: `PROMETHEUS_VERIFY_SSL=false` oder `--insecure`.

## Starten

```bash
uv run main.py
```

Optionale Parameter:

```bash
uv run main.py --env-file /pfad/zu/anderer.env   # abweichende .env-Datei verwenden
uv run main.py --insecure                        # SSL-Zertifikatsprüfung für diesen Lauf deaktivieren
uv run main.py --factor 3                        # auffällig erst ab dem 3-fachen Median (Standard: 2)
uv run main.py --ca-file /pfad/zu/ca.pem         # CA-Bundle für die Zertifikatsprüfung
uv run main.py --timeout 5                       # Timeout je HTTP-Request in Sekunden (Standard: 10)
uv run main.py --key-label cluster               # Targets zusätzlich nach dem Label cluster unterscheiden
uv run main.py --top-n 20                        # Anzahl der Top-Einträge je TSDB-Rangliste (Standard: 5)
uv run main.py --fail-on down,conspicuous,reload # Exit-Code 2, wenn eine der Bedingungen zutrifft
uv run main.py --deep                            # zusätzlich Label-Cardinality der Top-Metriken
```

### Gleiche job/instance-Paare

Targets werden über `job` und `instance` zugeordnet. Schicken mehrere Alloy-Agents oder Cluster per Remote-Write Serien mit gleichem `job`/`instance`, die sich nur in einem weiteren Label (z. B. `cluster`) unterscheiden, bliebe pro Paar nur ein Wert übrig. Das Tool warnt dann auf stderr. Mit `--key-label cluster` (mehrfach angebbar) wird das Label Teil des Schlüssels: Die Targets erscheinen getrennt, in der Tabelle als `job/instance cluster=…`, in `server.py` als zusätzliches Label an allen `prometheus_helper_target_*`-Metriken.

### Exit-Codes

| Code | Bedeutung |
|---|---|
| 0 | Abfrage erfolgreich, keine `--fail-on`-Bedingung trifft zu |
| 1 | Fehler: Konfiguration, Verbindung, Authentifizierung oder ungültige Antwort von Prometheus. Gilt auch, wenn nur die Metrikabfrage scheitert und der Report deshalb unvollständig ist. Code 1 hat dann Vorrang vor Code 2 |
| 2 | Eine der per `--fail-on` gewählten Bedingungen trifft zu |

Bedingungen für `--fail-on` (kommagetrennt):

- `down`: mindestens ein Target ist `down` oder hat einen Scrape-Fehler
- `conspicuous`: mindestens ein Target ist auffällig (siehe `--factor`)
- `reload`: der letzte Config-Reload ist fehlgeschlagen. Ist die Runtime-Info nicht abrufbar, löst die Bedingung nicht aus
- `stale`, `rules`, `alerts`, `alertmanager`, `storage`, `remote-write`, `limits`: siehe [docs/exit-codes.md](docs/exit-codes.md)

## Metrik-Endpunkt (`server.py`)

Neben der einmaligen Kommandozeilen-Ausgabe kann `server.py` dieselben Werte dauerhaft als Prometheus-Metriken unter `/metrics` bereitstellen, sodass ein Prometheus-Server diesen Helper selbst scrapen kann. Die Werte werden in einem Hintergrund-Thread alle 30 Sekunden abgefragt (`--refresh-interval`), ein Scrape liefert den letzten Stand. Dadurch antwortet `/metrics` auch dann sofort, wenn der Ziel-Prometheus hängt: Der Abschnitt meldet nach Ablauf von `--timeout` `prometheus_helper_scrape_success 0`, statt dass der Scrape in den `scrape_timeout` läuft. Mehrere scrapende Prometheus-Instanzen vervielfachen die Abfragen nicht. Mit `--refresh-interval 0` wird wie früher bei jedem Scrape live abgefragt. Dann sollte `--timeout` deutlich unter `scrape_timeout` / 4 liegen, weil pro Scrape rund 40 Requests nacheinander laufen.

Im Live-Modus arbeitet `server.py` gleichzeitige Scrapes nacheinander ab, weil sich alle Anfragen eine HTTP-Session zum Ziel-Prometheus teilen. Scrapen mehrere Prometheus-Instanzen, wartet jeder Scrape auf die vorherigen und kann dabei in den `scrape_timeout` laufen. Für mehrere Scraper ist deshalb der Cache-Modus gedacht.

Der Endpunkt hat keine Authentifizierung und lauscht standardmäßig auf `0.0.0.0`. Wer den Port erreicht, löst damit Abfragen gegen den Ziel-Prometheus aus, die mit den hinterlegten Zugangsdaten laufen. Im Live-Modus kostet jeder Aufruf rund 40 Requests, darunter `/api/v1/status/tsdb`, das bei großen Heads teuer ist. Der Port sollte deshalb nur für den scrapenden Prometheus erreichbar sein, etwa über eine NetworkPolicy oder mit `--bind 127.0.0.1` hinter einem Sidecar.

Unter `/llms.txt` liefert derselbe Port eine Projektbeschreibung für LLMs als `text/plain` aus der Datei [llms.txt](llms.txt).

Fehler bei einzelnen Abfragen, auch unerwartete Antworten wie eine HTML-Loginseite, setzen nur `prometheus_helper_scrape_success` des Abschnitts auf 0. Der Endpunkt selbst antwortet weiter mit 200.

```bash
uv run server.py
```

Optionale Parameter:

```bash
uv run server.py --env-file /pfad/zu/anderer.env   # abweichende .env-Datei verwenden
uv run server.py --insecure                        # SSL-Zertifikatsprüfung für diesen Lauf deaktivieren
uv run server.py --port 9877                        # Port des Metrik-Endpunkts (Standard: 9877)
uv run server.py --bind 127.0.0.1                   # Adresse des Metrik-Endpunkts (Standard: 0.0.0.0)
uv run server.py --refresh-interval 30              # Abstand der Hintergrund-Abfrage in s, 0 = live je Scrape (Standard: 30)
uv run server.py --timeout 5                        # Timeout je HTTP-Request in Sekunden (Standard: 10)
uv run server.py --key-label cluster                # zusätzliches Label an den Target-Metriken (siehe oben)
uv run server.py --top-n 5                           # Anzahl der Top-Einträge je TSDB-Rangliste (Standard: 5)
```

Bereitgestellte Metriken:

| Metrik | Beschreibung |
|---|---|
| `prometheus_helper_target_info{job,instance,source}` | Herkunft des Targets (`scrape` oder `remote_write`), Wert immer 1 |
| `prometheus_helper_target_up{job,instance}` | 1 = Target-Health `up`, sonst 0. Fehlt, solange ein Target noch nicht gescrapt wurde (Health `unknown`), und bei Remote-Write-Targets ohne `up`-Serie |
| `prometheus_helper_target_label_count{job,instance}` | Anzahl der Target-Labels nach dem Relabeling |
| `prometheus_helper_target_discovered_label_count{job,instance}` | Anzahl der Target-Labels vor dem Relabeling (`discoveredLabels`) |
| `prometheus_helper_target_relabel_dropped_labels{job,instance}` | Durch Relabeling entfernte Labels (`discoveredLabels` - `labels`) |
| `prometheus_helper_target_metric_count{job,instance}` | Anzahl gescrapter Metriken (`scrape_samples_scraped`) |
| `prometheus_helper_target_metric_count_post_relabeling{job,instance}` | Anzahl gespeicherter Metriken nach `metric_relabel_configs` (`scrape_samples_post_metric_relabeling`) |
| `prometheus_helper_target_scrape_duration_seconds{job,instance}` | Scrape-Dauer (`scrape_duration_seconds`) |
| `prometheus_helper_target_series_added{job,instance}` | Neue Serien pro Scrape (`scrape_series_added`) |
| `prometheus_helper_target_last_scrape_error{job,instance}` | 1 wenn letzter Scrape fehlgeschlagen ist (bei Remote-Write-Targets: `up == 0`). Den Fehlertext zeigt `main.py`; als Label würde er pro Fehlermeldung eine neue Serie erzeugen |
| `prometheus_helper_tsdb_head_series` | Serienanzahl im TSDB-Head |
| `prometheus_helper_tsdb_head_label_pairs` | Label-Paar-Anzahl im TSDB-Head |
| `prometheus_helper_tsdb_head_chunks` | Chunk-Anzahl im TSDB-Head |
| `prometheus_helper_tsdb_series_count_by_metric_name{name}` | Top-Metriken nach Serienanzahl |
| `prometheus_helper_tsdb_label_value_count_by_label_name{name}` | Top-Labels nach Cardinality |
| `prometheus_helper_tsdb_memory_bytes_by_label_name{name}` | Top-Labels nach Speicherverbrauch |
| `prometheus_helper_runtime_start_time_seconds` | Startzeitpunkt des Prometheus-Prozesses als Unix-Timestamp (Uptime: `time() - prometheus_helper_runtime_start_time_seconds`) |
| `prometheus_helper_runtime_reload_config_success` | 1 wenn der letzte Config-Reload erfolgreich war, sonst 0 |
| `prometheus_helper_runtime_goroutines` | Anzahl laufender Goroutinen im Prometheus-Prozess |
| `prometheus_helper_runtime_corruptions` | Anzahl erkannter WAL-/Storage-Korruptionen (`corruptionCount`) |
| `prometheus_helper_runtime_storage_retention_seconds` | Konfigurierte Storage-Retention in Sekunden (aus `storageRetention`, z. B. `15d`) |
| `prometheus_helper_target_last_scrape_age_seconds{job,instance}` | Sekunden seit dem letzten Scrape (nur gescrapte Targets) |
| `prometheus_helper_target_scrape_interval_seconds{job,instance}` | Scrape-Intervall des Targets |
| `prometheus_helper_target_sample_limit_ratio{job,instance}` | Gespeicherte Samples im Verhältnis zum `sample_limit` des Jobs (nur Jobs mit Limit) |
| `prometheus_helper_dropped_targets{job}` | Durch Relabeling verworfene Targets je Job |
| `prometheus_helper_rules_failing`, `prometheus_helper_rule_groups_slow` | Fehlgeschlagene Regeln und zu langsame Regelgruppen |
| `prometheus_helper_alerts{state}`, `prometheus_helper_alertmanagers{state}` | Alerts und Alertmanager nach Zustand |
| `prometheus_helper_server_info{version}`, `prometheus_helper_wal_replay_progress` | Version des Prometheus-Servers und Fortschritt des WAL-Replays |
| `prometheus_helper_scrape_success{section}` | 1 wenn die Abfrage des Abschnitts (`targets`, `config`, `dropped_targets`, `tsdb`, `runtime`, `rules`, `alerts`, `self`, `build`) vollständig erfolgreich war, sonst 0, auch bei Teilfehlern wie gestörter Query-API |
| `prometheus_helper_scrape_duration_seconds{section}` | Dauer der Abfrage je Abschnitt in Sekunden |
| `prometheus_helper_last_refresh_timestamp_seconds` | Zeitpunkt der letzten Hintergrund-Aktualisierung als Unix-Timestamp, vor der ersten der Startzeitpunkt des Helpers (nur mit `--refresh-interval` > 0) |

Dazu kommen die Eigenmetriken von Prometheus. Die vollständige Referenz steht in [docs/metriken.md](docs/metriken.md).

Beispiel-Alert, der anschlägt, wenn der Helper den Ziel-Prometheus nicht (vollständig) abfragen kann:

```yaml
- alert: PrometheusHelperScrapeFailed
  expr: prometheus_helper_scrape_success == 0
  for: 5m
```

Beispiel-Alert, falls die Hintergrund-Aktualisierung stehen bleibt. Er greift auch, wenn schon die erste Aktualisierung nach dem Start nicht fertig wird:

```yaml
- alert: PrometheusHelperStale
  expr: time() - prometheus_helper_last_refresh_timestamp_seconds > 300
  for: 5m
```

## Spring-Boot-Endpunkt analysieren (`spring-client.py`)

`spring-client.py` liest den Prometheus-Endpunkt einer einzelnen Spring-Boot-Anwendung (`/actuator/prometheus`) und sucht nach Ursachen für hohe Cardinality, bevor sie im Prometheus landen.

Die Ausgabe trennt Cardinality-Probleme von Hinweisen zur Metrik-Qualität. Zu den Cardinality-Problemen gehören:

- **Zu viele Serien insgesamt (`GESAMT`).** Das Skript meldet Endpunkte mit mehr als `--max-total-series` Serien (Standard: 10000). Das fällt auch dann auf, wenn keine einzelne Metrik ihre Grenze überschreitet.

- **Bucket-Bomben (`BUCKETS`).** Das Skript meldet Histogramme mit mehr als `--max-buckets` Buckets (Standard: 30). Typische Ursache ist `management.metrics.distribution.percentiles-histogram`, womit Micrometer bis zu 276 Buckets je Serie erzeugt. Mit `service-level-objectives` oder `minimum-expected-value`/`maximum-expected-value` sinkt die Zahl der Buckets.
- **Große Metriken (`SERIEN`).** Das Skript meldet Metriken mit mehr als `--max-series` Serien (Standard: 1000) und listet die Zahl der Werte je Label auf. Daran sieht man, welche Labels die Serien vervielfachen, auch wenn keines für sich die Grenze überschreitet.
- **Label-Bomben (`LABEL`).** Das Skript meldet Labels mit mehr als `--max-label-values` verschiedenen Werten je Metrik (Standard: 100).
- **IDs als Label (`ID-LABEL`, `ID-WERT`).** Labelnamen wie `user_id`, `session_id`, `trace_id` oder `email` meldet das Skript ab 10 Werten als Cardinality-Problem, darunter als Hinweis. `client_id` gehört nicht dazu, weil Kafka-Metriken dieses Label immer haben und es dort einen fest konfigurierten Namen enthält. In den Werten erkennt es UUIDs, E-Mail-Adressen, Hex-IDs, lange Zahlen, Query-Strings und Zahlen als Pfadsegment (`/orders/4711` statt `/orders/{id}`). Letzteres entsteht meist, wenn ein Client wie `RestTemplate` oder `WebClient` mit fertig zusammengesetzter URL statt URI-Template aufgerufen wird. Hat das Label in der Metrik mindestens zwei Werte, gilt der Treffer als Cardinality-Problem, weil solche Werte mit der Zeit unbegrenzt wachsen. Bei genau einem Wert ist er meist fest konfiguriert, etwa ein Git-Commit in `build_info` oder eine Instanz-UUID. Dann erscheint der Treffer nur als Hinweis.
- **Lange Labelwerte (`LANGER-WERT`).** Das Skript meldet Labelwerte über `--max-value-length` Zeichen (Standard: 100).

Die Hinweise zur Metrik-Qualität erhöhen die Serienzahl nicht oder nur wenig:

- **`BUCKET-GRENZEN`.** Bei der Mehrheit der Histogramme einer Metrik liegen 99 % der Werte im kleinsten Bucket, oder die Hälfte liegt über der größten Grenze. Die Grenzen passen dann nicht zum Wertebereich, oft wegen einer falschen Einheit. Histogramme mit weniger als 20 Beobachtungen zählen nicht.
- **`SCHREIBWEISE`.** Labelwerte unterscheiden sich nur in der Groß-/Kleinschreibung (`GET`/`get`), jede Variante ist eine eigene Serie.
- **`LEERER-WERT`.** Ein Label ist in manchen Serien leer und in anderen gesetzt. Ein Histogramm zählt dabei als eine Serie, nicht jeder Bucket einzeln.
- **`EINHEIT`.** Der Name enthält eine Nicht-Basiseinheit wie `_ms` oder `_ns`, oder ein Zeitwert wie `latency` hat keine Einheit im Namen.
- **`COUNTER-NULL`.** Ein Counter mit mehreren Serien steht in allen auf 0. Counter mit nur einer Serie ignoriert das Skript, weil Spring viele davon anlegt (z.B. `tomcat_sessions_rejected_sessions`).

Ob ein Gauge konstant ist oder sich wie ein Counter verhält, lässt sich aus einem einzelnen Abruf nicht erkennen. Das prüft das Skript nicht.

Dazu kommen Ranglisten der Metriken nach Serien, der Histogramme nach Bucket-Serien und der Labels nach Anzahl verschiedener Werte.

Zu jedem Timer legt Micrometer eine Gauge `<name>_max` mit denselben Labels an, etwa `http_server_requests_seconds_max`. Damit Funde nicht doppelt erscheinen, prüft das Skript diese Gauge nicht, wenn der zugehörige Timer am Endpunkt als Histogramm oder Summary vorhanden ist. In den Ranglisten taucht sie weiterhin auf.

```bash
uv run spring-client.py http://app:8080/actuator/prometheus
uv run spring-client.py --file metrics.txt             # gespeicherte Ausgabe analysieren, '-' für stdin
uv run spring-client.py --max-total-series 5000
uv run spring-client.py --max-buckets 20 --top-n 10
uv run spring-client.py --fail-on-findings             # Exit-Code 2 bei Cardinality-Problemen, Hinweise zählen nicht
```

Die URL kommt aus dem Argument oder aus `SPRING_METRICS_URL`. Zugangsdaten liest das Skript nur aus Umgebungsvariablen bzw. der `.env`, damit sie nicht in der Shell-History landen. Für Basic Auth sind das `SPRING_METRICS_USER`/`SPRING_METRICS_PASSWORD`, `SPRING_METRICS_TOKEN` für Bearer-Token (hat Vorrang), dazu `SPRING_METRICS_VERIFY_SSL` und `SPRING_METRICS_CA_BUNDLE`. Ist nur eine der beiden Basic-Auth-Variablen gesetzt, bricht das Skript mit einer Fehlermeldung ab. `--insecure`, `--ca-file`, `--timeout` und `--env-file` funktionieren wie bei `main.py`.

Eine URL und `--file` schließen sich gegenseitig aus. Dateien dürfen im Textformat 0.0.4 oder in OpenMetrics vorliegen. OpenMetrics erkennt das Skript an der abschließenden Zeile `# EOF`. Die Eingabe muss UTF-8 sein, sonst endet das Skript mit einer Fehlermeldung.

Im Docker-Image liegt das Skript neben `server.py`. Weil das Image standardmäßig `server.py` startet, braucht der Aufruf `--entrypoint python`:

```bash
docker run --rm --entrypoint python -e SPRING_METRICS_TOKEN \
  wlanboy/prometheus-helper spring-client.py http://app:8080/actuator/prometheus
```

## Dokumentation

Jeder Aspekt hat eine eigene Seite im Ordner [docs/](docs/):

| Seite | Inhalt |
|---|---|
| [konfiguration.md](docs/konfiguration.md) | `.env`, Zugangsdaten, TLS, gemeinsame Optionen |
| [target-analyse.md](docs/target-analyse.md) | Target-Tabelle, Median-Schwelle, Remote-Write, `--key-label` |
| [tsdb-und-runtime.md](docs/tsdb-und-runtime.md) | TSDB-Übersicht und Runtime-Info |
| [server-analyse.md](docs/server-analyse.md) | Scrape-Prüfungen, Regeln, Alerts, Eigenmetriken, `--deep` |
| [exit-codes.md](docs/exit-codes.md) | Exit-Codes und `--fail-on` |
| [metrik-endpunkt.md](docs/metrik-endpunkt.md) | `server.py`: Cache- und Live-Modus, Sicherheit, Betrieb |
| [metriken.md](docs/metriken.md) | Referenz aller bereitgestellten Metriken |
| [alerts.md](docs/alerts.md) | Alert-Beispiele |
| [spring-client.md](docs/spring-client.md) | Cardinality-Analyse für Spring Boot |
| [docker.md](docs/docker.md) | Image, Start, Veröffentlichung |
| [entwicklung.md](docs/entwicklung.md) | Tests, CI, Code-Aufbau |
