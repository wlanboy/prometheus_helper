"""Zugriff auf die HTTP-API von Prometheus und die Verbindungseinstellungen."""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Any

import requests
import urllib3
from dotenv import find_dotenv, load_dotenv

DEFAULT_TIMEOUT = 10.0


class PrometheusError(Exception):
    pass


def str_to_bool(value: str) -> bool:
    return value.strip().lower() not in ("false", "0", "no", "off")


@dataclass(frozen=True)
class ConnectionSettings:
    """Anmeldung, TLS und Timeout eines HTTP-Zugriffs, gemeinsam fuer Prometheus- und Spring-Endpunkte."""

    user: str | None = None
    password: str | None = None
    token: str | None = None
    verify_ssl: bool = True
    ca_bundle: str | None = None
    timeout: float = DEFAULT_TIMEOUT

    @classmethod
    def from_env(cls, prefix: str) -> ConnectionSettings:
        """Liest <prefix>_USER, _PASSWORD, _TOKEN, _VERIFY_SSL und _CA_BUNDLE."""
        return cls(
            user=os.getenv(f"{prefix}_USER") or None,
            password=os.getenv(f"{prefix}_PASSWORD") or None,
            token=os.getenv(f"{prefix}_TOKEN") or None,
            verify_ssl=str_to_bool(os.getenv(f"{prefix}_VERIFY_SSL", "true")),
            ca_bundle=os.getenv(f"{prefix}_CA_BUNDLE") or None,
        )

    def with_overrides(
        self, insecure: bool = False, ca_file: str | None = None, timeout: float = DEFAULT_TIMEOUT
    ) -> ConnectionSettings:
        """Wendet die Kommandozeilenoptionen an, sie haben Vorrang vor der Umgebung."""
        return replace(
            self,
            verify_ssl=False if insecure else self.verify_ssl,
            ca_bundle=ca_file or self.ca_bundle,
            timeout=timeout,
        )

    @property
    def basic_auth(self) -> tuple[str, str] | None:
        # Bearer-Token (z.B. OpenShift, OAuth-Proxy) hat Vorrang vor Basic Auth
        if self.token or not (self.user and self.password):
            return None
        return (self.user, self.password)

    @property
    def auth_headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    @property
    def verify(self) -> bool | str:
        # requests akzeptiert fuer verify entweder bool oder den Pfad zu einem CA-Bundle
        return self.ca_bundle if self.verify_ssl and self.ca_bundle else self.verify_ssl

    @property
    def missing_ca_bundle(self) -> str | None:
        """Pfad eines benoetigten, aber nicht vorhandenen CA-Bundles."""
        if self.verify_ssl and self.ca_bundle and not os.path.isfile(self.ca_bundle):
            return self.ca_bundle
        return None

    def silence_insecure_warning(self) -> None:
        if not self.verify_ssl:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


@dataclass
class PrometheusConfig:
    url: str
    connection: ConnectionSettings


def load_dotenv_file(env_file: str | None) -> None:
    load_dotenv(dotenv_path=env_file or find_dotenv(usecwd=True))


class PrometheusClient:
    def __init__(self, base_url: str, settings: ConnectionSettings | None = None):
        settings = settings or ConnectionSettings()
        self.base_url = base_url.rstrip("/")
        self.timeout = settings.timeout
        # Eine Session haelt die TLS-Verbindung ueber alle API-Aufrufe hinweg offen
        self.session = requests.Session()
        self.session.auth = settings.basic_auth
        self.session.headers.update(settings.auth_headers)
        self.session.verify = settings.verify
        settings.silence_insecure_warning()

    def _get(self, path: str, params: dict | None = None, kind: type = dict) -> Any:
        url = f"{self.base_url}{path}"
        try:
            response = self.session.get(url, params=params, timeout=self.timeout)
        except requests.exceptions.RequestException as exc:
            raise PrometheusError(f"Verbindung zu {url} fehlgeschlagen: {exc}") from exc

        if response.status_code == 401:
            raise PrometheusError("Authentifizierung fehlgeschlagen (401) - Zugangsdaten bzw. Token pruefen")
        if not response.ok:
            raise PrometheusError(f"{url} antwortete mit HTTP {response.status_code}: {response.text[:200]}")

        # Reverse-Proxies oder SSO-Loginseiten liefern oft HTML mit Status 200
        try:
            payload = response.json()
        except ValueError as exc:
            content_type = response.headers.get("Content-Type", "unbekannt")
            raise PrometheusError(
                f"{url} lieferte kein JSON (Content-Type: {content_type}): {response.text[:200]}"
            ) from exc
        if not isinstance(payload, dict):
            raise PrometheusError(f"{url} lieferte unerwartetes JSON: {str(payload)[:200]}")
        if payload.get("status") != "success":
            raise PrometheusError(f"Prometheus meldete Fehler: {payload.get('error', payload)}")
        data = payload.get("data")
        if not isinstance(data, kind):
            what = "Objekt" if kind is dict else "Liste"
            raise PrometheusError(f"{url} lieferte kein 'data'-{what}: {str(payload)[:200]}")
        return data

    def active_targets(self) -> list[dict]:
        data = self._get("/api/v1/targets", params={"state": "active"})
        return data.get("activeTargets", [])

    def instant_query(self, promql: str) -> list[dict]:
        data = self._get("/api/v1/query", params={"query": promql})
        return data.get("result", [])

    def tsdb_status(self, limit: int | None = None) -> dict:
        return self._get("/api/v1/status/tsdb", params={"limit": limit} if limit is not None else None)

    def runtime_info(self) -> dict:
        return self._get("/api/v1/status/runtimeinfo")

    def dropped_targets(self) -> list[dict]:
        data = self._get("/api/v1/targets", params={"state": "dropped"})
        return data.get("droppedTargets", [])

    def rules(self) -> list[dict]:
        return self._get("/api/v1/rules").get("groups", [])

    def alerts(self) -> list[dict]:
        return self._get("/api/v1/alerts").get("alerts", [])

    def alertmanagers(self) -> dict:
        return self._get("/api/v1/alertmanagers")

    def build_info(self) -> dict:
        return self._get("/api/v1/status/buildinfo")

    def flags(self) -> dict:
        return self._get("/api/v1/status/flags")

    def wal_replay(self) -> dict:
        return self._get("/api/v1/status/walreplay")

    def config_yaml(self) -> str:
        return str(self._get("/api/v1/status/config").get("yaml", ""))

    def series(self, match: str, limit: int) -> list[dict]:
        return self._get("/api/v1/series", params={"match[]": match, "limit": limit}, kind=list)


def load_config(env_file: str | None) -> PrometheusConfig:
    load_dotenv_file(env_file)
    url = os.getenv("PROMETHEUS_URL")
    if not url:
        raise PrometheusError("PROMETHEUS_URL ist nicht gesetzt (Umgebungsvariable oder .env-Datei).")
    return PrometheusConfig(url=url, connection=ConnectionSettings.from_env("PROMETHEUS"))


def build_client(
    config: PrometheusConfig,
    insecure: bool = False,
    ca_file: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> PrometheusClient:
    settings = config.connection.with_overrides(insecure=insecure, ca_file=ca_file, timeout=timeout)
    if settings.missing_ca_bundle:
        raise PrometheusError(f"CA-Bundle {settings.missing_ca_bundle} existiert nicht.")
    return PrometheusClient(config.url, settings)
