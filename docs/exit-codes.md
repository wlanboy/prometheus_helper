# Exit-Codes und `--fail-on`

`main.py` eignet sich für Skripte und CI-Jobs, weil der Exit-Code den Befund widerspiegelt.

| Code | Bedeutung |
|---|---|
| 0 | Abfrage erfolgreich, keine `--fail-on`-Bedingung trifft zu |
| 1 | Fehler bei Konfiguration, Verbindung, Authentifizierung oder Antwort von Prometheus |
| 2 | Eine der per `--fail-on` gewählten Bedingungen trifft zu |

Code 1 hat Vorrang vor Code 2. Er gilt auch, wenn nur die Metrikabfrage scheitert. Der Report ist dann unvollständig, weil Remote-Write-Targets und Metrikzahlen fehlen, und ein grüner Lauf wäre irreführend.

## Bedingungen

`--fail-on` nimmt eine kommagetrennte Liste:

```bash
uv run main.py --fail-on down,conspicuous,reload
```

| Bedingung | Trifft zu, wenn … |
|---|---|
| `down` | mindestens ein Target `down` ist oder einen Scrape-Fehler hat |
| `conspicuous` | mindestens ein Target auffällig ist (siehe `--factor` in [target-analyse.md](target-analyse.md)) |
| `reload` | der letzte Config-Reload fehlgeschlagen ist |

Ist die Runtime-Info nicht abrufbar, ist der Reload-Status unbekannt. Die Bedingung `reload` löst dann nicht aus.

Eine unbekannte Bedingung lehnt der Parser mit einer Fehlermeldung ab. Welche Bedingungen zugetroffen haben, steht auf stderr („Fehlschlag wegen --fail-on: …“).

## `spring-client.py`

`spring-client.py --fail-on-findings` liefert ebenfalls Exit-Code 2, wenn Cardinality-Probleme vorliegen. Hinweise zur Metrik-Qualität zählen nicht. Fehler beim Abruf oder Parsen ergeben Code 1 (siehe [spring-client.md](spring-client.md)).

## Beispiel für CI

```bash
uv run main.py --fail-on down,reload || echo "Exit-Code: $?"
```
