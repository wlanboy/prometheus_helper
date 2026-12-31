# Docker-Image

Das Image enthält `main.py`, `server.py`, `spring-client.py`, die gemeinsamen Module (siehe [entwicklung.md](entwicklung.md)) und die `llms.txt`, die `server.py` unter `/llms.txt` ausliefert. Standardmäßig startet es den Metrik-Endpunkt aus [metrik-endpunkt.md](metrik-endpunkt.md).

## Aufbau

- Zweistufiger Build auf `python:3.14-slim`, dieselbe Python-Version wie lokal und in der CI. Die Abhängigkeiten kommen aus `requirements.txt` und werden nur als Binary-Wheels installiert (`--only-binary=:all:`).
- Die virtuelle Umgebung liegt in `/opt/venv` und wird in die Runtime-Stufe kopiert.
- Der Prozess läuft als `appuser` (UID/GID 1000), nicht als root.
- `EXPOSE 9877`, `ENTRYPOINT ["python", "server.py"]`.
- OCI-Labels für Titel, Quelle, Lizenz und Revision. Die Revision kommt per `--build-arg REVISION=<sha>`.
- `PYTHONUNBUFFERED=1` sorgt für sofortige Log-Ausgabe, `PYTHONDONTWRITEBYTECODE=1` verhindert `.pyc`-Dateien.
- Die `.dockerignore` hält unter anderem `.env`, Tests, Markdown-Dateien und `.git` aus dem Build-Kontext.

## Bauen

```bash
docker build --build-arg REVISION=$(git rev-parse HEAD) -t prometheus-helper .
```

## Metrik-Endpunkt starten

Die Konfiguration kommt per Umgebung. Weitere Optionen werden als Argumente angehängt.

```bash
docker run --rm -p 9877:9877 \
  -e PROMETHEUS_URL=https://prometheus.example.com \
  -e PROMETHEUS_TOKEN \
  wlanboy/prometheus-helper --refresh-interval 30 --key-label cluster
```

Der Container lauscht auf `0.0.0.0`. Den Port nicht ungeschützt veröffentlichen, siehe den Abschnitt „Sicherheit“ in [metrik-endpunkt.md](metrik-endpunkt.md).

Eine eigene CA lässt sich per Volume einbinden:

```bash
docker run --rm -p 9877:9877 \
  -e PROMETHEUS_URL=https://prometheus.example.com \
  -e PROMETHEUS_CA_BUNDLE=/certs/ca.pem \
  -v /pfad/ca.pem:/certs/ca.pem:ro \
  wlanboy/prometheus-helper
```

## Einmalige Auswertung und Spring-Analyse

Wegen des Entrypoints braucht jedes andere Skript `--entrypoint python`:

```bash
docker run --rm --entrypoint python --env-file .env \
  wlanboy/prometheus-helper main.py --fail-on down

docker run --rm --entrypoint python -e SPRING_METRICS_TOKEN \
  wlanboy/prometheus-helper spring-client.py http://app:8080/actuator/prometheus
```

## Veröffentlichung

Der Workflow `.github/workflows/docker-publish.yml` baut das Image bei Tags `v*` oder manuell und pusht es als `wlanboy/prometheus-helper:latest`. Bei einem Tag kommt die Version ohne `v` als zusätzlicher Tag dazu. Die Anmeldung läuft über `docker/login-action` mit den Secrets `DOCKER_USERNAME` und `DOCKER_PASSWORD`.
