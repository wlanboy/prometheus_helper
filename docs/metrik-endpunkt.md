# Metrik-Endpunkt (`server.py`)

`server.py` stellt dieselben Werte wie `main.py` dauerhaft unter `/metrics` bereit, sodass ein Prometheus-Server den Helper selbst scrapen kann. Die einzelnen Metriken stehen in [metriken.md](metriken.md).

```bash
uv run server.py
uv run server.py --port 9877 --bind 127.0.0.1 --refresh-interval 30
```

## Optionen

Zusätzlich zu den gemeinsamen Optionen aus [konfiguration.md](konfiguration.md):

| Option | Standard | Beschreibung |
|---|---|---|
| `--port` | 9877 | Port des Endpunkts |
| `--bind` | `0.0.0.0` | Adresse, auf der der Endpunkt lauscht |
| `--refresh-interval` | 30 | Abstand der Hintergrund-Abfrage in Sekunden, 0 = live je Scrape |

## Cache-Modus (Standard)

Ein Hintergrund-Thread fragt den Ziel-Prometheus alle `--refresh-interval` Sekunden ab. Jeder Scrape von `/metrics` liefert den letzten vollständigen Stand.

- `/metrics` antwortet sofort, auch wenn der Ziel-Prometheus hängt. Der betroffene Abschnitt meldet nach Ablauf von `--timeout` `prometheus_helper_scrape_success 0`, statt dass der Scrape in den `scrape_timeout` läuft.
- Mehrere scrapende Prometheus-Instanzen vervielfachen die Abfragen nicht.
- Der Stand wird als neue Liste zugewiesen, ein Scrape sieht also nie einen halb aktualisierten Zustand.
- Wirft ein Refresh eine unerwartete Ausnahme, bleibt der alte Stand erhalten und der Thread läuft weiter.
- `prometheus_helper_last_refresh_timestamp_seconds` zeigt das Alter der Daten. Vor dem ersten Refresh enthält sie den Startzeitpunkt, damit ein Stale-Alert auch greift, wenn der erste Refresh nie fertig wird.

## Live-Modus (`--refresh-interval 0`)

Jeder Scrape fragt den Ziel-Prometheus direkt ab, mit rund 40 Requests nacheinander: Targets, Konfiguration, Query-API (eine Abfrage für die Target-Metriken, eine je Eigenmetrik), TSDB, Runtime-Info, Regeln, Alerts und Server-Info.

- `--timeout` sollte deutlich unter `scrape_timeout / 4` liegen.
- Gleichzeitige Scrapes arbeitet der Server nacheinander ab, weil sich alle Anfragen eine HTTP-Session teilen. Bei mehreren scrapenden Prometheus-Instanzen wartet jeder auf die vorherigen und kann in den `scrape_timeout` laufen. Dafür ist der Cache-Modus gedacht.

## Fehlerverhalten

Der Endpunkt antwortet immer mit 200. Schlägt die Abfrage eines Abschnitts fehl, setzt `server.py` nur `prometheus_helper_scrape_success{section="…"}` auf 0. Das gilt auch für unerwartete Antworten wie eine HTML-Loginseite oder eine fehlerhafte Query-API. Die übrigen Abschnitte bleiben unberührt.

Metriken ohne Wert fehlen ganz, statt mit 0 zu erscheinen. Beispiele: `prometheus_helper_target_up` bei Health `unknown`, oder die Runtime-Metriken, wenn die Runtime-Info nicht abrufbar ist.

## Sicherheit

Der Endpunkt hat keine Authentifizierung und lauscht standardmäßig auf `0.0.0.0`. Wer den Port erreicht, löst Abfragen gegen den Ziel-Prometheus aus, die mit den hinterlegten Zugangsdaten laufen. Im Live-Modus kostet jeder Aufruf rund 40 Requests, darunter das teure `/api/v1/status/tsdb`.

- Den Port nur für den scrapenden Prometheus erreichbar machen, etwa über eine NetworkPolicy.
- Alternativ mit `--bind 127.0.0.1` hinter einem Sidecar betreiben.

## Betrieb

- `SIGTERM` beendet den Prozess sofort mit Exit-Code 0. Als PID 1 im Container ignoriert der Kernel das Signal sonst ohne eigenen Handler, und Kubernetes würde bis zum `SIGKILL` warten.
- Fehlermeldungen gehen auf stderr.
- Der Start meldet `Metrik-Endpunkt laeuft auf http://<bind>:<port>/metrics`.
