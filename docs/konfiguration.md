# Konfiguration und Authentifizierung

Alle Skripte lesen ihre Zugangsdaten aus Umgebungsvariablen oder aus einer `.env`-Datei. Als Vorlage dient `.env.example`.

```bash
cp .env.example .env
```

## `.env`-Datei finden

1. Mit `--env-file /pfad/zur.env` wird genau diese Datei geladen.
2. Sonst sucht `find_dotenv(usecwd=True)` im aktuellen Verzeichnis und danach in den übergeordneten Verzeichnissen.
3. Bereits gesetzte Umgebungsvariablen werden von `load_dotenv` nicht überschrieben.

## Variablen für `main.py` und `server.py`

| Variable | Pflicht | Beschreibung |
|---|---|---|
| `PROMETHEUS_URL` | ja | Basis-URL des Prometheus-Servers, z. B. `https://prometheus.example.com` |
| `PROMETHEUS_USER` | nein | Benutzername für Basic Auth |
| `PROMETHEUS_PASSWORD` | nein | Passwort für Basic Auth |
| `PROMETHEUS_TOKEN` | nein | Bearer-Token, z. B. für Prometheus hinter OpenShift oder einem OAuth-Proxy |
| `PROMETHEUS_VERIFY_SSL` | nein | `true`/`false`, Standard `true`. Die Werte `false`, `0`, `no` und `off` schalten die Prüfung aus |
| `PROMETHEUS_CA_BUNDLE` | nein | Pfad zu einem CA-Bundle für eine eigene CA |

Fehlt `PROMETHEUS_URL`, endet das Skript mit Exit-Code 1.

## Authentifizierung

- Ist `PROMETHEUS_TOKEN` gesetzt, sendet der Client `Authorization: Bearer …`. Das Token hat Vorrang vor Basic Auth.
- Basic Auth wird nur verwendet, wenn Benutzer und Passwort beide gesetzt sind. Ist nur eines gesetzt, läuft der Abruf ohne Authentifizierung.
- Eine Antwort mit HTTP 401 meldet das Tool als „Authentifizierung fehlgeschlagen“.

## TLS

`requests` nutzt standardmäßig nur das certifi-Bundle, nicht den System-Store. Bei einem Zertifikat einer eigenen CA gibt es drei Wege:

| Weg | Wirkung |
|---|---|
| `PROMETHEUS_CA_BUNDLE` | dauerhaft, per Umgebung |
| `--ca-file /pfad/ca.pem` | gilt für diesen Lauf und überschreibt die Variable |
| `--insecure` bzw. `PROMETHEUS_VERIFY_SSL=false` | schaltet die Prüfung ab, nur als Notlösung |

`--insecure` hat Vorrang vor `PROMETHEUS_VERIFY_SSL`. Existiert das CA-Bundle nicht, bricht das Skript mit einer Fehlermeldung ab. Bei abgeschalteter Prüfung wird die `InsecureRequestWarning` unterdrückt.

## Gemeinsame Kommandozeilenoptionen

Diese Optionen gelten für `main.py` und `server.py`:

| Option | Standard | Beschreibung |
|---|---|---|
| `--env-file` | `.env` suchen | abweichende `.env`-Datei |
| `--insecure` | aus | TLS-Prüfung für diesen Lauf abschalten |
| `--ca-file` | keiner | CA-Bundle, überschreibt `PROMETHEUS_CA_BUNDLE` |
| `--timeout` | 10 | Timeout je HTTP-Request in Sekunden, muss größer als 0 sein |
| `--key-label` | keiner | zusätzliches Label zur Unterscheidung von Targets, mehrfach angebbar (siehe [target-analyse.md](target-analyse.md)) |
| `--top-n` | 5 | Anzahl der Einträge je TSDB-Rangliste (siehe [tsdb-und-runtime.md](tsdb-und-runtime.md)) |

Variablen und Optionen von `spring-client.py` stehen in [spring-client.md](spring-client.md).
