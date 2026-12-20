# TSDB- und Runtime-Übersicht

Nach der Target-Tabelle gibt `main.py` zwei Abschnitte aus, die den Prometheus-Server selbst betreffen. Beide laufen unabhängig von den Targets. Schlägt einer fehl, meldet das Tool „nicht verfügbar“ und macht mit dem nächsten Abschnitt weiter.

## TSDB-Übersicht (`/api/v1/status/tsdb`)

Die globale Sicht hilft, Cardinality-Probleme unabhängig von einzelnen Targets zu finden.

| Wert | Bedeutung |
|---|---|
| Serien | `headStats.numSeries` |
| Label-Paare | `headStats.numLabelPairs` |
| Chunks | `headStats.chunkCount` |
| Top-Metriken nach Serienanzahl | `seriesCountByMetricName` |
| Top-Labels nach Cardinality | `labelValueCountByLabelName`, also Anzahl unterschiedlicher Werte |
| Top-Labels nach Speicherverbrauch | `memoryInBytesByLabelName`, ausgegeben in B/KiB/MiB/GiB |

`--top-n` (Standard 5) bestimmt die Länge der Ranglisten. Der Wert geht als `limit` an die API. Zusätzlich kürzt das Tool selbst, falls eine Prometheus-Version `limit` ignoriert.

Der Aufruf von `/api/v1/status/tsdb` ist bei großen Heads teuer. Das spielt vor allem im Live-Modus von `server.py` eine Rolle (siehe [metrik-endpunkt.md](metrik-endpunkt.md)).

## Runtime-Info (`/api/v1/status/runtimeinfo`)

| Wert | Quelle |
|---|---|
| Startzeit und Uptime | `startTime`. Die Uptime nutzt `serverTime` des Servers, damit eine falsch gehende lokale Uhr sie nicht verfälscht |
| Config-Reload erfolgreich | `reloadConfigSuccess` |
| Letzte Config-Änderung | `lastConfigTime` |
| Storage-Retention | `storageRetention`, z. B. `15d` |
| WAL-/Storage-Korruptionen | `corruptionCount` |
| Goroutinen | `goroutineCount` |

Zeitstempel ohne Zeitzone behandelt das Tool als unbekannt. Die Uptime wird dann nicht angezeigt.

## Verwendung in der Automatisierung

- Ein fehlgeschlagener Config-Reload lässt sich mit `--fail-on reload` in einen Exit-Code übersetzen (siehe [exit-codes.md](exit-codes.md)).
- `server.py` veröffentlicht beide Abschnitte als Metriken (siehe [metriken.md](metriken.md)).
