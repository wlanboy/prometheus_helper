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
| `stale` | ein Target länger als das 3-Fache seines Scrape-Intervalls nicht gescrapt wurde |
| `rules` | eine Regel `health=err` hat oder eine Regelgruppe länger braucht als ihr Intervall |
| `alerts` | mindestens ein Alert feuert (ohne `Watchdog` und `InfoInhibitor`) |
| `alertmanager` | Alert-Regeln ohne aktiven Alertmanager existieren oder Benachrichtigungen verworfen werden bzw. fehlschlagen |
| `storage` | das Retention-Limit zu mindestens 90 % belegt ist oder Compactions bzw. Block-Reloads fehlschlugen |
| `remote-write` | Remote-Write Samples verwirft, fehlschlägt oder mehr als 5 Minuten zurückliegt |
| `limits` | ein Target mindestens 90 % seines `sample_limit` nutzt oder ein Scrape-Limit überschritten wurde |

Ist die Runtime-Info nicht abrufbar, ist der Reload-Status unbekannt. Die Bedingung `reload` löst dann nicht aus. Das gilt auch für die neuen Bedingungen: Ist die zugehörige Abfrage nicht verfügbar, löst sie nicht aus. Details zu den Prüfungen stehen in [server-analyse.md](server-analyse.md).

Eine unbekannte Bedingung lehnt der Parser mit einer Fehlermeldung ab. Welche Bedingungen zugetroffen haben, steht auf stderr („Fehlschlag wegen --fail-on: …“).

## `spring-client.py`

`spring-client.py --fail-on-findings` liefert ebenfalls Exit-Code 2, wenn Cardinality-Probleme vorliegen. Hinweise zur Metrik-Qualität zählen nicht. Fehler beim Abruf oder Parsen ergeben Code 1 (siehe [spring-client.md](spring-client.md)).

## Beispiel für CI

```bash
uv run main.py --fail-on down,reload || echo "Exit-Code: $?"
```
