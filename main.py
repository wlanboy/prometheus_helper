from __future__ import annotations

import argparse
import math
import os
import re
import statistics
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, NamedTuple

import requests
import urllib3
import yaml
from dotenv import find_dotenv, load_dotenv


class TargetKey(NamedTuple):
    job: str
    instance: str
    # Werte der per --key-label zusaetzlich unterschiedenen Labels, in Reihenfolge von key_labels
    extra: tuple[str, ...] = ()


SOURCE_SCRAPE = "scrape"
SOURCE_REMOTE_WRITE = "remote_write"


@dataclass
class TargetStatus:
    job: str
    instance: str
    source: str
    health: str
    label_count: int | None
    discovered_label_count: int | None
    metric_count: int | None
    metric_count_post_relabel: int | None
    scrape_duration: float | None
    series_added: int | None
    last_error: str
    key_values: tuple[str, ...] = ()
    scrape_pool: str = ""
    last_scrape: str | None = None
    scrape_interval: float | None = None
    sample_limit: int | None = None

    def scrape_age(self, now: datetime) -> float | None:
        last = parse_timestamp(self.last_scrape)
        # Prometheus liefert fuer noch nie gescrapte Targets 0001-01-01T00:00:00Z
        if last is None or last.year < 2000:
            return None
        return (now - last).total_seconds()

    def is_stale(self, now: datetime) -> bool:
        # Ohne bekanntes Scrape-Intervall laesst sich "zu alt" nicht beurteilen
        age = self.scrape_age(now)
        return age is not None and self.scrape_interval is not None and age > STALE_FACTOR * self.scrape_interval

    def sample_limit_usage(self) -> float | None:
        # Das Limit gilt fuer die Samples nach metric_relabel_configs
        used = self.metric_count_post_relabel if self.metric_count_post_relabel is not None else self.metric_count
        if not self.sample_limit or used is None:
            return None
        return used / self.sample_limit

    def display_name(self, key_labels: tuple[str, ...] = ()) -> str:
        extra = "".join(f" {name}={value}" for name, value in zip(key_labels, self.key_values))
        return f"{self.job}/{self.instance}{extra}"

    @property
    def relabel_dropped_labels(self) -> int | None:
        if self.label_count is None or self.discovered_label_count is None:
            return None
        return self.discovered_label_count - self.label_count

    def conspicuous_flags(self, metric_threshold: float | None, label_threshold: float | None) -> list[str]:
        above_metrics = (
            metric_threshold is not None and self.metric_count is not None and self.metric_count > metric_threshold
        )
        above_labels = (
            label_threshold is not None and self.label_count is not None and self.label_count > label_threshold
        )
        if above_metrics and above_labels:
            return ["METRIKEN+LABELS"]
        if above_metrics:
            return ["METRIKEN"]
        if above_labels:
            return ["LABELS"]
        return []


DEFAULT_CONSPICUOUS_FACTOR = 2.0
# Ein Target gilt als veraltet, wenn der letzte Scrape laenger als das 3-fache Intervall zurueckliegt
STALE_FACTOR = 3.0
# Ab diesem Anteil des sample_limit warnt das Tool
LIMIT_WARN_RATIO = 0.9
STORAGE_WARN_RATIO = 0.9
REMOTE_WRITE_LAG_WARN_SECONDS = 300.0
IGNORED_ALERTS = frozenset({"Watchdog", "InfoInhibitor"})

_DURATION_RE = re.compile(r"(\d+)(ms|s|m|h|d|w|y)")
_DURATION_UNIT_SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}


def parse_duration_to_seconds(value: str) -> float | None:
    matches = _DURATION_RE.findall(value or "")
    if not matches:
        return None
    return sum(int(amount) * _DURATION_UNIT_SECONDS[unit] for amount, unit in matches)


def conspicuous_threshold(values: list[int], factor: float) -> float | None:
    # Median statt Mittelwert: einzelne Ausreisser verschieben die Schwelle nicht
    return statistics.median(values) * factor if values else None


@dataclass
class PrometheusConfig:
    url: str
    user: str | None
    password: str | None
    verify_ssl: bool
    ca_bundle: str | None = None
    token: str | None = None


@dataclass
class TsdbTopEntry:
    name: str
    value: float | int | None


@dataclass
class TsdbStatus:
    num_series: int | None
    num_label_pairs: int | None
    chunk_count: int | None
    top_series_by_metric: list[TsdbTopEntry]
    top_label_value_count: list[TsdbTopEntry]
    top_memory_by_label: list[TsdbTopEntry]


@dataclass
class RuntimeStatus:
    start_time: str | None
    reload_config_success: bool | None
    last_config_time: str | None
    storage_retention: str | None
    corruption_count: int | None
    goroutine_count: int | None
    server_time: str | None = None

    @property
    def uptime_seconds(self) -> float | None:
        start = parse_timestamp(self.start_time)
        if start is None:
            return None
        # serverTime vermeidet Abweichungen durch eine falsch gehende lokale Uhr
        now = parse_timestamp(self.server_time) or datetime.now(UTC)
        return (now - start).total_seconds()


def parse_timestamp(value: str | None) -> datetime | None:
    # Go liefert Nanosekunden und "Z"; datetime.fromisoformat verarbeitet beides seit Python 3.11
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    # Ohne Zeitzone liesse sich der Zeitpunkt nicht eindeutig einordnen
    return parsed if parsed.tzinfo is not None else None


def format_duration(seconds: float) -> str:
    total = int(seconds)
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes, secs = divmod(rest, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def format_bytes(value: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if abs(value) < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    raise AssertionError("unreachable")


class PrometheusError(Exception):
    pass


DEFAULT_TIMEOUT = 10.0
DEFAULT_TOP_N = 5


class PrometheusClient:
    def __init__(
        self,
        base_url: str,
        user: str | None,
        password: str | None,
        verify_ssl: bool = True,
        timeout: float = DEFAULT_TIMEOUT,
        ca_bundle: str | None = None,
        token: str | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        # Eine Session haelt die TLS-Verbindung ueber alle API-Aufrufe hinweg offen
        self.session = requests.Session()
        if token:
            # Bearer-Token (z.B. OpenShift, OAuth-Proxy) hat Vorrang vor Basic Auth
            self.session.auth = None
            self.session.headers["Authorization"] = f"Bearer {token}"
        else:
            self.session.auth = (user, password) if user and password else None
        # requests akzeptiert fuer verify entweder bool oder den Pfad zu einem CA-Bundle
        self.session.verify = ca_bundle if verify_ssl and ca_bundle else verify_ssl
        if not verify_ssl:
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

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


def query_metrics_by_target(
    client: PrometheusClient,
    metric_names: list[str],
    errors: list[PrometheusError] | None = None,
    key_labels: tuple[str, ...] = (),
) -> dict[str, dict[TargetKey, float]]:
    values: dict[str, dict[TargetKey, float]] = {name: {} for name in metric_names}
    promql = '{__name__=~"' + "|".join(metric_names) + '"}'
    try:
        result = client.instant_query(promql)
    except PrometheusError as exc:
        print(f"Warnung: Abfrage von {', '.join(metric_names)} fehlgeschlagen: {exc}", file=sys.stderr)
        if errors is not None:
            errors.append(exc)
        return values

    duplicates: dict[str, set[TargetKey]] = {}
    for entry in result:
        metric = entry.get("metric", {})
        name = metric.get("__name__")
        job = metric.get("job")
        instance = metric.get("instance")
        if name not in values or job is None or instance is None:
            continue
        key = TargetKey(job, instance, tuple(metric.get(label, "") for label in key_labels))
        try:
            value = float(entry["value"][1])
        except (KeyError, IndexError, ValueError):
            continue
        if key in values[name]:
            duplicates.setdefault(name, set()).add(key)
        values[name][key] = value

    if duplicates:
        # Z.B. mehrere Alloy-Agents/Cluster, die per Remote-Write gleiche job/instance-Paare schicken
        keys = set().union(*duplicates.values())
        key_desc = "/".join(("job", "instance", *key_labels))
        example = min(keys)
        print(
            f"Warnung: {len(keys)} Target(s) mit mehreren Serien je {key_desc}, nur ein Wert wird verwendet "
            f"(z.B. {'/'.join((example.job, example.instance, *example.extra))} bei "
            f"{', '.join(sorted(duplicates))}). Unterscheidendes Label per --key-label angeben.",
            file=sys.stderr,
        )
    return values


def collect_target_status(
    client: PrometheusClient,
    errors: list[PrometheusError] | None = None,
    key_labels: tuple[str, ...] = (),
) -> list[TargetStatus]:
    """Fehler der Query-API werden nicht geworfen, sondern (falls uebergeben) in errors gesammelt;
    die Targets aus /api/v1/targets werden dann ohne Scrape-Werte zurueckgegeben."""
    targets = client.active_targets()
    metrics = query_metrics_by_target(
        client,
        [
            "up",
            "scrape_samples_scraped",
            "scrape_samples_post_metric_relabeling",
            "scrape_duration_seconds",
            "scrape_series_added",
        ],
        errors,
        key_labels,
    )
    up = metrics["up"]
    samples_scraped = metrics["scrape_samples_scraped"]
    samples_post_relabel = metrics["scrape_samples_post_metric_relabeling"]
    scrape_duration = metrics["scrape_duration_seconds"]
    series_added = metrics["scrape_series_added"]

    def build_status(key: TargetKey, **kwargs) -> TargetStatus:
        metric_value = samples_scraped.get(key)
        post_relabel_value = samples_post_relabel.get(key)
        series_value = series_added.get(key)
        return TargetStatus(
            job=key.job,
            instance=key.instance,
            key_values=key.extra,
            metric_count=int(metric_value) if metric_value is not None else None,
            metric_count_post_relabel=int(post_relabel_value) if post_relabel_value is not None else None,
            scrape_duration=scrape_duration.get(key),
            series_added=int(series_value) if series_value is not None else None,
            **kwargs,
        )

    statuses = []
    seen: set[TargetKey] = set()
    duplicates: set[TargetKey] = set()
    for target in targets:
        labels = target.get("labels", {})
        key = TargetKey(
            labels.get("job", "unknown"),
            labels.get("instance", "unknown"),
            tuple(labels.get(label, "") for label in key_labels),
        )
        if key in seen:
            duplicates.add(key)
        seen.add(key)
        statuses.append(
            build_status(
                key,
                source=SOURCE_SCRAPE,
                health=target.get("health", "unknown"),
                label_count=len(labels),
                discovered_label_count=len(target.get("discoveredLabels", {})),
                last_error=target.get("lastError", ""),
                scrape_pool=target.get("scrapePool", ""),
                last_scrape=target.get("lastScrape"),
                scrape_interval=parse_duration_to_seconds(target.get("scrapeInterval", "")),
            )
        )

    if duplicates:
        # Z.B. Relabeling setzt instance auf den Pod-Namen und der Pod hat mehrere Ports
        key_desc = "/".join(("job", "instance", *key_labels))
        example = min(duplicates)
        print(
            f"Warnung: {len(duplicates)} Target(s) aus /api/v1/targets mit gleichem {key_desc}, "
            f"die Scrape-Werte sind nicht eindeutig zuzuordnen "
            f"(z.B. {'/'.join((example.job, example.instance, *example.extra))}). "
            f"Unterscheidendes Label per --key-label angeben.",
            file=sys.stderr,
        )

    # Per Remote-Write eingelieferte Scrapes (z.B. Grafana Alloy) tauchen nicht in /api/v1/targets auf,
    # hinterlassen aber up/scrape_*-Serien. Labels und Fehlertext sind fuer diese nicht bekannt.
    remote_keys = (up.keys() | samples_scraped.keys()) - seen
    for key in sorted(remote_keys):
        up_value = up.get(key)
        statuses.append(
            build_status(
                key,
                source=SOURCE_REMOTE_WRITE,
                health="n/a" if up_value is None else ("up" if up_value == 1 else "down"),
                label_count=None,
                discovered_label_count=None,
                last_error="",
            )
        )
    return statuses


def collect_tsdb_status(client: PrometheusClient, top_n: int = DEFAULT_TOP_N) -> TsdbStatus:
    data = client.tsdb_status(limit=top_n)
    head_stats = data.get("headStats", {})

    def top_entries(key: str) -> list[TsdbTopEntry]:
        # Kuerzen nur als Absicherung fuer Prometheus-Versionen, die limit ignorieren
        return [
            TsdbTopEntry(name=str(entry.get("name", "?")), value=entry.get("value"))
            for entry in data.get(key, [])[:top_n]
        ]

    return TsdbStatus(
        num_series=head_stats.get("numSeries"),
        num_label_pairs=head_stats.get("numLabelPairs"),
        chunk_count=head_stats.get("chunkCount"),
        top_series_by_metric=top_entries("seriesCountByMetricName"),
        top_label_value_count=top_entries("labelValueCountByLabelName"),
        top_memory_by_label=top_entries("memoryInBytesByLabelName"),
    )


def collect_runtime_status(client: PrometheusClient) -> RuntimeStatus:
    data = client.runtime_info()
    return RuntimeStatus(
        start_time=data.get("startTime"),
        reload_config_success=data.get("reloadConfigSuccess"),
        last_config_time=data.get("lastConfigTime"),
        storage_retention=data.get("storageRetention"),
        corruption_count=data.get("corruptionCount"),
        goroutine_count=data.get("goroutineCount"),
        server_time=data.get("serverTime"),
    )


def failing_targets(statuses: list[TargetStatus]) -> list[TargetStatus]:
    return [s for s in statuses if s.last_error or s.health == "down"]


def print_report(
    statuses: list[TargetStatus],
    factor: float = DEFAULT_CONSPICUOUS_FACTOR,
    key_labels: tuple[str, ...] = (),
) -> int:
    """Gibt die Target-Tabelle aus und liefert die Anzahl auffaelliger Targets."""
    if not statuses:
        print("Keine aktiven Targets gefunden.")
        return 0

    metric_counts = [s.metric_count for s in statuses if s.metric_count is not None]
    label_counts = [s.label_count for s in statuses if s.label_count is not None]

    metric_threshold = conspicuous_threshold(metric_counts, factor)
    label_threshold = conspicuous_threshold(label_counts, factor)

    remote_count = sum(1 for s in statuses if s.source == SOURCE_REMOTE_WRITE)
    print(f"Targets: {len(statuses)} (davon {remote_count} per Remote-Write)")
    if metric_threshold is not None:
        print(
            f"Metrikanzahl je Target: Median {statistics.median(metric_counts):.1f}, "
            f"auffaellig ab > {metric_threshold:.1f} ({factor:g}x Median)"
        )
    if label_threshold is not None:
        print(
            f"Labelanzahl je Target (nur gescrapte Targets): Median {statistics.median(label_counts):.1f}, "
            f"auffaellig ab > {label_threshold:.1f} ({factor:g}x Median)"
        )
    print()

    def or_na(value) -> str:
        return str(value) if value is not None else "n/a"

    rows = []
    for s in sorted(statuses, key=lambda s: -1 if s.metric_count is None else s.metric_count, reverse=True):
        flags = s.conspicuous_flags(metric_threshold, label_threshold)
        rows.append(
            (
                s.display_name(key_labels),
                s.source,
                s.health,
                or_na(s.metric_count),
                or_na(s.metric_count_post_relabel),
                or_na(s.label_count),
                or_na(s.discovered_label_count),
                or_na(s.relabel_dropped_labels),
                f"{s.scrape_duration:.3f}" if s.scrape_duration is not None else "n/a",
                or_na(s.series_added),
                ", ".join(flags),
            )
        )

    headers = (
        "TARGET",
        "QUELLE",
        "HEALTH",
        "METRIKEN",
        "GESPEICHERT",
        "LABELS",
        "LABELS_ROH",
        "RELABEL_ENTF",
        "DAUER(s)",
        "NEUE_SERIEN",
        "AUFFAELLIG",
    )
    widths = [
        max(len(headers[i]), *(len(r[i]) for r in rows)) for i in range(len(headers))
    ]
    header_line = "  ".join(h.ljust(w) for h, w in zip(headers, widths))
    print(header_line)
    print("-" * len(header_line))
    for row in rows:
        print("  ".join(c.ljust(w) for c, w in zip(row, widths)))

    conspicuous = [r for r in rows if r[-1]]
    print()
    if conspicuous:
        print(f"{len(conspicuous)} Target(s) auffaellig (Metriken und/oder Labels > {factor:g}x Median).")
    else:
        print("Keine auffaelligen Targets gefunden.")

    failing = failing_targets(statuses)
    if failing:
        print()
        print(f"Targets mit Scrape-Fehler ({len(failing)}):")
        for s in failing:
            print(f"  {s.display_name(key_labels)}: {s.last_error or '(up == 0, kein Fehlertext verfuegbar)'}")

    return len(conspicuous)


def print_tsdb_report(client: PrometheusClient, top_n: int = DEFAULT_TOP_N) -> TsdbStatus | None:
    try:
        tsdb = collect_tsdb_status(client, top_n=top_n)
    except PrometheusError as exc:
        print()
        print(f"TSDB-Status nicht verfuegbar: {exc}")
        return None

    print()
    print("TSDB-Uebersicht (global):")
    if tsdb.num_series is not None or tsdb.num_label_pairs is not None or tsdb.chunk_count is not None:
        num_series = tsdb.num_series if tsdb.num_series is not None else "n/a"
        num_label_pairs = tsdb.num_label_pairs if tsdb.num_label_pairs is not None else "n/a"
        chunk_count = tsdb.chunk_count if tsdb.chunk_count is not None else "n/a"
        print(f"  Serien: {num_series}  Label-Paare: {num_label_pairs}  Chunks: {chunk_count}")

    def print_top(title: str, entries: list[TsdbTopEntry], as_bytes: bool = False) -> None:
        print(f"  {title}:")
        if not entries:
            print("    (keine Daten)")
            return
        for entry in entries:
            if entry.value is None:
                value = "?"
            elif as_bytes:
                value = format_bytes(float(entry.value))
            else:
                value = entry.value
            print(f"    {entry.name}: {value}")

    print_top(f"Top {top_n} Metriken nach Serienanzahl", tsdb.top_series_by_metric)
    print_top(f"Top {top_n} Labels nach Anzahl unterschiedlicher Werte (Cardinality)", tsdb.top_label_value_count)
    print_top(f"Top {top_n} Labels nach Speicherverbrauch", tsdb.top_memory_by_label, as_bytes=True)
    return tsdb


def print_runtime_report(client: PrometheusClient) -> RuntimeStatus | None:
    try:
        runtime = collect_runtime_status(client)
    except PrometheusError as exc:
        print()
        print(f"Runtime-Info nicht verfuegbar: {exc}")
        return None

    def or_na(value):
        return value if value is not None else "n/a"

    print()
    print("Runtime-Info:")
    uptime = runtime.uptime_seconds
    uptime_suffix = f" (Uptime: {format_duration(uptime)})" if uptime is not None else ""
    print(f"  Startzeit: {or_na(runtime.start_time)}{uptime_suffix}")
    print(f"  Config-Reload erfolgreich: {or_na(runtime.reload_config_success)}")
    print(f"  Letzte Config-Aenderung: {or_na(runtime.last_config_time)}")
    print(f"  Storage-Retention: {or_na(runtime.storage_retention)}")
    print(f"  WAL-/Storage-Korruptionen: {or_na(runtime.corruption_count)}")
    print(f"  Goroutinen: {or_na(runtime.goroutine_count)}")
    return runtime


@dataclass
class JobConfig:
    name: str
    sample_limit: int | None
    label_limit: int | None
    target_limit: int | None
    has_metric_relabel: bool


@dataclass
class RuleGroupStatus:
    name: str
    interval: float | None
    evaluation_time: float | None
    rule_count: int
    alerting_rule_count: int
    failing: list[str] = field(default_factory=list)

    @property
    def is_slow(self) -> bool:
        # Dauert die Auswertung laenger als das Intervall, ueberspringt Prometheus Auswertungen
        return bool(self.interval and self.evaluation_time and self.evaluation_time > self.interval)


@dataclass
class AlertsStatus:
    firing: list[str]
    pending: int
    active_alertmanagers: int | None
    dropped_alertmanagers: int | None


@dataclass
class BuildStatus:
    version: str | None
    retention_time: str | None
    retention_size: str | None
    wal_replay_current: int | None
    wal_replay_max: int | None


@dataclass(frozen=True)
class SelfQuery:
    key: str
    label: str
    promql: str
    kind: str  # count, rate, bytes, seconds, ratio


_HEAD_CREATED_1H = "sum(increase(prometheus_tsdb_head_series_created_total[1h]))"
SELF_QUERIES = (
    SelfQuery("head_series_created_1h", "Neue Serien (letzte Stunde)", _HEAD_CREATED_1H, "count"),
    SelfQuery(
        "head_series_churn_1h",
        "Churn (neue Serien der letzten Stunde je Head-Serie)",
        f"{_HEAD_CREATED_1H} / max(prometheus_tsdb_head_series)",
        "ratio",
    ),
    SelfQuery(
        "head_series_delta_24h", "Veraenderung der Head-Serien (24h)", "sum(delta(prometheus_tsdb_head_series[24h]))", "count"
    ),
    SelfQuery(
        "samples_appended_rate", "Eingehende Samples", "sum(rate(prometheus_tsdb_head_samples_appended_total[5m]))", "rate"
    ),
    SelfQuery("storage_blocks_bytes", "Blocks auf der Platte", "sum(prometheus_tsdb_storage_blocks_bytes)", "bytes"),
    SelfQuery("storage_wal_bytes", "WAL auf der Platte", "sum(prometheus_tsdb_wal_storage_size_bytes)", "bytes"),
    SelfQuery(
        "storage_retention_size_bytes", "Retention-Limit (Groesse)", "max(prometheus_tsdb_retention_limit_bytes) > 0", "bytes"
    ),
    SelfQuery(
        "storage_used_ratio",
        "Belegung des Retention-Limits",
        "(sum(prometheus_tsdb_storage_blocks_bytes) + sum(prometheus_tsdb_wal_storage_size_bytes))"
        " / (max(prometheus_tsdb_retention_limit_bytes) > 0)",
        "ratio",
    ),
    SelfQuery(
        "compactions_failed_1d",
        "Fehlgeschlagene Compactions (24h)",
        "sum(increase(prometheus_tsdb_compactions_failed_total[1d]))",
        "count",
    ),
    SelfQuery(
        "reloads_failed_1d",
        "Fehlgeschlagene Block-Reloads (24h)",
        "sum(increase(prometheus_tsdb_reloads_failures_total[1d]))",
        "count",
    ),
    SelfQuery(
        "remote_write_failed_rate",
        "Remote-Write: fehlgeschlagene Samples",
        "sum(rate(prometheus_remote_storage_samples_failed_total[5m]))",
        "rate",
    ),
    SelfQuery(
        "remote_write_dropped_rate",
        "Remote-Write: verworfene Samples",
        "sum(rate(prometheus_remote_storage_samples_dropped_total[5m]))",
        "rate",
    ),
    SelfQuery(
        "remote_write_lag_seconds",
        "Remote-Write: Rueckstand",
        "max(prometheus_remote_storage_highest_timestamp_in_seconds)"
        " - max(prometheus_remote_storage_queue_highest_sent_timestamp_seconds)",
        "seconds",
    ),
    SelfQuery(
        "notifications_dropped_rate",
        "Alertmanager: verworfene Benachrichtigungen",
        "sum(rate(prometheus_notifications_dropped_total[5m]))",
        "rate",
    ),
    SelfQuery(
        "notifications_errors_1h",
        "Alertmanager: Sendefehler (1h)",
        "sum(increase(prometheus_notifications_errors_total[1h]))",
        "count",
    ),
    SelfQuery(
        "limit_exceeded_sample_1h",
        "sample_limit ueberschritten (1h)",
        "sum(increase(prometheus_target_scrapes_exceeded_sample_limit_total[1h]))",
        "count",
    ),
    SelfQuery(
        "limit_exceeded_body_size_1h",
        "body_size_limit ueberschritten (1h)",
        "sum(increase(prometheus_target_scrapes_exceeded_body_size_limit_total[1h]))",
        "count",
    ),
    SelfQuery(
        "limit_exceeded_label_1h",
        "label_limit ueberschritten (1h)",
        "sum(increase(prometheus_target_scrape_pool_exceeded_label_limits_total[1h]))",
        "count",
    ),
    SelfQuery(
        "limit_exceeded_target_1h",
        "target_limit ueberschritten (1h)",
        "sum(increase(prometheus_target_scrape_pool_exceeded_target_limit_total[1h]))",
        "count",
    ),
)


def _int_or_none(value: Any) -> int | None:
    # Prometheus schreibt "kein Limit" als 0
    return int(value) if isinstance(value, (int, float)) and value > 0 else None


def collect_scrape_config(client: PrometheusClient) -> dict[str, JobConfig]:
    text = client.config_yaml()
    try:
        config = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise PrometheusError(f"Prometheus-Konfiguration nicht lesbar: {exc}") from exc
    if not isinstance(config, dict):
        raise PrometheusError("Prometheus-Konfiguration hat ein unerwartetes Format")
    jobs: dict[str, JobConfig] = {}
    for entry in config.get("scrape_configs") or []:
        if not isinstance(entry, dict) or "job_name" not in entry:
            continue
        name = str(entry["job_name"])
        jobs[name] = JobConfig(
            name=name,
            sample_limit=_int_or_none(entry.get("sample_limit")),
            label_limit=_int_or_none(entry.get("label_limit")),
            target_limit=_int_or_none(entry.get("target_limit")),
            has_metric_relabel=bool(entry.get("metric_relabel_configs")),
        )
    return jobs


def apply_sample_limits(statuses: list[TargetStatus], jobs: dict[str, JobConfig]) -> None:
    for s in statuses:
        job = jobs.get(s.scrape_pool or s.job)
        if job is not None:
            s.sample_limit = job.sample_limit


def collect_dropped_targets(client: PrometheusClient) -> dict[str, int]:
    """Anzahl verworfener Targets je Job (aus den discoveredLabels)."""
    counts: dict[str, int] = {}
    for target in client.dropped_targets():
        job = target.get("discoveredLabels", {}).get("job", "unknown")
        counts[job] = counts.get(job, 0) + 1
    return counts


def collect_rules(client: PrometheusClient) -> list[RuleGroupStatus]:
    groups = []
    for group in client.rules():
        rules = group.get("rules", [])
        failing = [
            f"{group.get('name', '?')}/{rule.get('name', '?')}: {rule.get('lastError') or 'health=err'}"
            for rule in rules
            if rule.get("health") == "err"
        ]
        groups.append(
            RuleGroupStatus(
                name=str(group.get("name", "?")),
                interval=group.get("interval"),
                evaluation_time=group.get("evaluationTime"),
                rule_count=len(rules),
                alerting_rule_count=sum(1 for rule in rules if rule.get("type") == "alerting"),
                failing=failing,
            )
        )
    return groups


def collect_alerts(client: PrometheusClient) -> AlertsStatus:
    firing: list[str] = []
    pending = 0
    for alert in client.alerts():
        labels = alert.get("labels", {})
        name = labels.get("alertname", "?")
        if name in IGNORED_ALERTS:
            continue
        if alert.get("state") == "firing":
            severity = labels.get("severity")
            firing.append(f"{name} ({severity})" if severity else name)
        elif alert.get("state") == "pending":
            pending += 1
    active = dropped = None
    try:
        managers = client.alertmanagers()
        active = len(managers.get("activeAlertmanagers", []))
        dropped = len(managers.get("droppedAlertmanagers", []))
    except PrometheusError:
        # Die Alert-Liste bleibt auswertbar, auch wenn die Alertmanager-Abfrage scheitert
        pass
    return AlertsStatus(firing=firing, pending=pending, active_alertmanagers=active, dropped_alertmanagers=dropped)


def parse_size_zero(value: str) -> bool:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[A-Za-z]*\s*", value)
    return bool(match) and float(match.group(1)) == 0


def collect_build_status(client: PrometheusClient) -> BuildStatus:
    version = client.build_info().get("version")
    retention_time = retention_size = None
    try:
        flags = client.flags()
        retention_time = flags.get("storage.tsdb.retention.time") or None
        retention_size = flags.get("storage.tsdb.retention.size") or None
        # 0B heisst: kein Groessenlimit
        if retention_size and parse_size_zero(retention_size):
            retention_size = None
    except PrometheusError:
        pass
    current = replay_max = None
    try:
        replay = client.wal_replay()
        current, replay_max = replay.get("current"), replay.get("max")
    except PrometheusError:
        # Nach dem Start liefert die Replay-Abfrage je nach Version einen Fehler
        pass
    return BuildStatus(
        version=version,
        retention_time=retention_time,
        retention_size=retention_size,
        wal_replay_current=current,
        wal_replay_max=replay_max,
    )


def collect_self_metrics(
    client: PrometheusClient, errors: list[PrometheusError] | None = None
) -> dict[str, float | None]:
    """Fragt die Eigenmetriken von Prometheus ab. Fehlt eine Serie (z.B. keine Remote-Write-Konfiguration),
    ist der Wert None; ein Fehler der Query-API landet in errors und die uebrigen Abfragen laufen weiter."""
    values: dict[str, float | None] = {}
    for query in SELF_QUERIES:
        values[query.key] = None
        try:
            result = client.instant_query(query.promql)
        except PrometheusError as exc:
            if errors is not None:
                errors.append(exc)
            continue
        if not result:
            continue
        try:
            number = float(result[0]["value"][1])
        except (KeyError, IndexError, ValueError, TypeError):
            continue
        if math.isfinite(number):
            values[query.key] = number
    return values


def collect_label_cardinality(
    client: PrometheusClient, metric_names: list[str], limit: int = 20000
) -> dict[str, tuple[list[tuple[str, int]], bool]]:
    """Unterschiedliche Werte je Label fuer die genannten Metriken. Liefert je Metrik die Labels absteigend
    sortiert und ob das Serienlimit erreicht wurde (dann ist die Zaehlung unvollstaendig)."""
    result: dict[str, tuple[list[tuple[str, int]], bool]] = {}
    for name in metric_names:
        if not re.fullmatch(r"[a-zA-Z_:][a-zA-Z0-9_:]*", name):
            continue
        series = client.series(name, limit)
        values: dict[str, set[str]] = {}
        for labels in series:
            for label, value in labels.items():
                if label != "__name__":
                    values.setdefault(label, set()).add(value)
        ranked = sorted(((label, len(v)) for label, v in values.items()), key=lambda item: -item[1])
        result[name] = (ranked, len(series) >= limit)
    return result


def self_problems(values: dict[str, float | None]) -> dict[str, list[str]]:
    problems: dict[str, list[str]] = {"storage": [], "remote-write": [], "alertmanager": [], "limits": []}

    def positive(key: str) -> float | None:
        value = values.get(key)
        return value if value is not None and value > 0.001 else None

    used = values.get("storage_used_ratio")
    if used is not None and used >= STORAGE_WARN_RATIO:
        problems["storage"].append(f"Retention-Limit zu {used * 100:.0f} % belegt")
    for key, text in (("compactions_failed_1d", "Compactions"), ("reloads_failed_1d", "Block-Reloads")):
        if (value := positive(key)) is not None:
            problems["storage"].append(f"{value:.0f} fehlgeschlagene {text} in 24h")
    for key, text in (
        ("remote_write_failed_rate", "fehlgeschlagene"),
        ("remote_write_dropped_rate", "verworfene"),
    ):
        if (value := positive(key)) is not None:
            problems["remote-write"].append(f"{value:.2f} {text} Samples/s")
    lag = values.get("remote_write_lag_seconds")
    if lag is not None and lag > REMOTE_WRITE_LAG_WARN_SECONDS:
        problems["remote-write"].append(f"Rueckstand {format_duration(lag)}")
    if (value := positive("notifications_dropped_rate")) is not None:
        problems["alertmanager"].append(f"{value:.2f} verworfene Benachrichtigungen/s")
    if (value := positive("notifications_errors_1h")) is not None:
        problems["alertmanager"].append(f"{value:.0f} Sendefehler in 1h")
    for query in SELF_QUERIES:
        if query.key.startswith("limit_exceeded_") and (value := positive(query.key)) is not None:
            problems["limits"].append(f"{query.label}: {value:.0f}x")
    return problems


def format_self_value(value: float, kind: str) -> str:
    if kind == "bytes":
        return format_bytes(value)
    if kind == "ratio":
        return f"{value * 100:.1f} %"
    if kind == "rate":
        return f"{value:.2f}/s"
    if kind == "seconds":
        return format_duration(value)
    return f"{value:+.0f}" if abs(value) >= 0.5 else "0"


def print_target_checks(
    statuses: list[TargetStatus],
    dropped: dict[str, int] | None,
    jobs: dict[str, JobConfig] | None,
    factor: float = DEFAULT_CONSPICUOUS_FACTOR,
    key_labels: tuple[str, ...] = (),
    now: datetime | None = None,
) -> dict[str, list[str]]:
    """Gibt Scrape-Alter, Limits, verworfene Targets und fehlende metric_relabel_configs aus."""
    now = now or datetime.now(UTC)
    problems: dict[str, list[str]] = {"stale": [], "limits": []}

    stale = [s for s in statuses if s.is_stale(now)]
    for s in stale:
        age = s.scrape_age(now) or 0
        problems["stale"].append(f"{s.display_name(key_labels)}: letzter Scrape vor {format_duration(age)}")

    near_limit = []
    for s in statuses:
        usage = s.sample_limit_usage()
        if usage is not None and usage >= LIMIT_WARN_RATIO:
            near_limit.append(f"{s.display_name(key_labels)}: {usage * 100:.0f} % des sample_limit ({s.sample_limit})")
    problems["limits"].extend(near_limit)

    print()
    print("Scrape-Pruefungen:")
    if stale:
        print(f"  Veraltete Targets (letzter Scrape > {STALE_FACTOR:g}x Intervall) ({len(stale)}):")
        for line in problems["stale"]:
            print(f"    {line}")
    else:
        print("  Keine veralteten Targets.")
    if near_limit:
        print(f"  Targets nahe am sample_limit (>= {LIMIT_WARN_RATIO * 100:.0f} %) ({len(near_limit)}):")
        for line in near_limit:
            print(f"    {line}")
    elif jobs is None:
        print("  sample_limit nicht pruefbar (Konfiguration nicht abrufbar).")
    else:
        print("  Kein Target nahe am sample_limit.")

    if dropped is None:
        print("  Verworfene Targets nicht verfuegbar.")
    elif dropped:
        top = ", ".join(f"{job}: {count}" for job, count in sorted(dropped.items(), key=lambda i: -i[1])[:10])
        print(f"  Verworfene Targets (Relabeling): {sum(dropped.values())} ({top})")
        print("    Pruefen, ob die Regeln in relabel_configs nur gewollte Targets entfernen.")
    else:
        print("  Keine verworfenen Targets.")

    if jobs is not None:
        metric_counts = [s.metric_count for s in statuses if s.metric_count is not None]
        label_counts = [s.label_count for s in statuses if s.label_count is not None]
        metric_threshold = conspicuous_threshold(metric_counts, factor)
        label_threshold = conspicuous_threshold(label_counts, factor)
        hot_jobs = sorted(
            {
                s.scrape_pool or s.job
                for s in statuses
                if s.source == SOURCE_SCRAPE and s.conspicuous_flags(metric_threshold, label_threshold)
            }
        )
        unfiltered = [name for name in hot_jobs if name in jobs and not jobs[name].has_metric_relabel]
        if unfiltered:
            print(f"  Auffaellige Jobs ohne metric_relabel_configs: {', '.join(unfiltered)}")
            no_limit = [name for name in unfiltered if jobs[name].sample_limit is None]
            if no_limit:
                print(f"    Davon ohne sample_limit: {', '.join(no_limit)}")
    return problems


def print_alerts_report(alerts: AlertsStatus, rules: list[RuleGroupStatus] | None) -> dict[str, list[str]]:
    problems: dict[str, list[str]] = {"alerts": [], "alertmanager": []}
    print()
    print("Alerts:")
    if alerts.firing:
        print(f"  Feuernd ({len(alerts.firing)}): {', '.join(sorted(alerts.firing))}")
        problems["alerts"].extend(alerts.firing)
    else:
        print("  Keine feuernden Alerts (Watchdog ausgenommen).")
    print(f"  Pending: {alerts.pending}")
    if alerts.active_alertmanagers is not None:
        print(f"  Alertmanager: {alerts.active_alertmanagers} aktiv, {alerts.dropped_alertmanagers} verworfen")
        alerting_rules = sum(g.alerting_rule_count for g in rules or [])
        if alerts.active_alertmanagers == 0 and alerting_rules:
            problems["alertmanager"].append(f"{alerting_rules} Alert-Regeln, aber kein aktiver Alertmanager")
    return problems


def print_rules_report(groups: list[RuleGroupStatus]) -> dict[str, list[str]]:
    failing = [line for g in groups for line in g.failing]
    slow = [g for g in groups if g.is_slow]
    print()
    print("Regeln:")
    print(f"  Gruppen: {len(groups)}  Regeln: {sum(g.rule_count for g in groups)}")
    if failing:
        print(f"  Fehlgeschlagene Regeln ({len(failing)}):")
        for line in failing:
            print(f"    {line}")
    else:
        print("  Keine fehlgeschlagenen Regeln.")
    for g in slow:
        print(f"  Langsame Gruppe: {g.name} ({g.evaluation_time:.2f}s Auswertung bei {g.interval:g}s Intervall)")
    return {"rules": [*failing, *(f"Gruppe {g.name} zu langsam" for g in slow)]}


def print_build_report(build: BuildStatus) -> None:
    print()
    print("Prometheus-Server:")
    print(f"  Version: {build.version or 'n/a'}")
    print(f"  Retention: Zeit {build.retention_time or 'n/a'}, Groesse {build.retention_size or 'nicht begrenzt'}")
    if build.wal_replay_current is not None and build.wal_replay_max is not None:
        if build.wal_replay_current < build.wal_replay_max:
            print(f"  WAL-Replay laeuft: Segment {build.wal_replay_current} von {build.wal_replay_max}")
        else:
            print("  WAL-Replay abgeschlossen.")


def print_self_report(values: dict[str, float | None]) -> dict[str, list[str]]:
    print()
    print("Prometheus-Eigenmetriken (Wachstum, Speicher, Remote-Write, Alertmanager, Limits):")
    shown = False
    for query in SELF_QUERIES:
        value = values.get(query.key)
        if value is not None:
            shown = True
            print(f"  {query.label}: {format_self_value(value, query.kind)}")
    if not shown:
        print("  (keine Daten)")
    problems = self_problems(values)
    for condition, lines in problems.items():
        for line in lines:
            print(f"  Problem ({condition}): {line}")
    return problems


def print_label_cardinality(
    client: PrometheusClient, names: list[str], top_labels: int = 3
) -> None:
    print()
    print("Label-Cardinality der Top-Metriken (--deep):")
    try:
        result = collect_label_cardinality(client, names)
    except PrometheusError as exc:
        print(f"  nicht verfuegbar: {exc}")
        return
    for name, (ranked, truncated) in result.items():
        detail = ", ".join(f"{label}={count}" for label, count in ranked[:top_labels]) or "keine Labels"
        print(f"  {name}: {detail}{' (Serienlimit erreicht, unvollstaendig)' if truncated else ''}")


def str_to_bool(value: str) -> bool:
    return value.strip().lower() not in ("false", "0", "no", "off")


def load_config(env_file: str | None) -> PrometheusConfig:
    load_dotenv(dotenv_path=env_file or find_dotenv(usecwd=True))

    url = os.getenv("PROMETHEUS_URL")
    if not url:
        raise PrometheusError("PROMETHEUS_URL ist nicht gesetzt (Umgebungsvariable oder .env-Datei).")

    user = os.getenv("PROMETHEUS_USER")
    password = os.getenv("PROMETHEUS_PASSWORD")
    verify_ssl = str_to_bool(os.getenv("PROMETHEUS_VERIFY_SSL", "true"))
    ca_bundle = os.getenv("PROMETHEUS_CA_BUNDLE") or None
    token = os.getenv("PROMETHEUS_TOKEN") or None
    return PrometheusConfig(
        url=url, user=user, password=password, verify_ssl=verify_ssl, ca_bundle=ca_bundle, token=token
    )


def build_client(
    config: PrometheusConfig,
    insecure: bool = False,
    ca_file: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> PrometheusClient:
    verify_ssl = False if insecure else config.verify_ssl
    ca_bundle = ca_file or config.ca_bundle
    if verify_ssl and ca_bundle and not os.path.isfile(ca_bundle):
        raise PrometheusError(f"CA-Bundle {ca_bundle} existiert nicht.")
    return PrometheusClient(
        config.url,
        config.user,
        config.password,
        verify_ssl=verify_ssl,
        timeout=timeout,
        ca_bundle=ca_bundle,
        token=config.token,
    )


def exit_with_error(exc: PrometheusError) -> None:
    print(f"Fehler: {exc}", file=sys.stderr)
    sys.exit(1)


def add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--env-file", help="Pfad zu einer .env-Datei (Standard: .env im aktuellen Verzeichnis oder einem uebergeordneten)")
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="SSL-Zertifikatspruefung deaktivieren (z.B. bei selbstsignierten Zertifikaten)",
    )
    parser.add_argument(
        "--ca-file",
        help="Pfad zu einem CA-Bundle fuer die Zertifikatspruefung (ueberschreibt PROMETHEUS_CA_BUNDLE)",
    )
    parser.add_argument(
        "--timeout",
        type=positive_float,
        default=DEFAULT_TIMEOUT,
        help=f"Timeout je HTTP-Request an Prometheus in Sekunden (Standard: {DEFAULT_TIMEOUT:g})",
    )
    parser.add_argument(
        "--key-label",
        dest="key_labels",
        action="append",
        type=key_label,
        default=[],
        metavar="LABEL",
        help="Zusaetzliches Label, das Targets neben job/instance unterscheidet (z.B. cluster); mehrfach angebbar",
    )
    parser.add_argument(
        "--top-n",
        type=positive_int,
        default=DEFAULT_TOP_N,
        help=f"Anzahl der Top-Eintraege je TSDB-Rangliste (Standard: {DEFAULT_TOP_N})",
    )


_LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
# job/instance sind bereits Teil des Keys, source/name werden von server.py als Labels belegt
_RESERVED_KEY_LABELS = {"job", "instance", "source", "name", "section"}


def key_label(value: str) -> str:
    if not _LABEL_NAME_RE.match(value) or value.startswith("__"):
        raise argparse.ArgumentTypeError(f"ungueltiger Labelname: {value!r}")
    if value in _RESERVED_KEY_LABELS:
        raise argparse.ArgumentTypeError(f"Label {value!r} ist reserviert")
    return value


def positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"keine Zahl: {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError(f"muss groesser als 0 sein: {value!r}")
    return number


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"keine ganze Zahl: {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError(f"muss groesser als 0 sein: {value!r}")
    return number


def create_client_or_exit(args: argparse.Namespace) -> PrometheusClient:
    try:
        config = load_config(args.env_file)
        return build_client(config, insecure=args.insecure, ca_file=args.ca_file, timeout=args.timeout)
    except PrometheusError as exc:
        exit_with_error(exc)
        raise AssertionError("unreachable")


FAIL_ON_CONDITIONS = (
    "down",
    "conspicuous",
    "reload",
    "stale",
    "rules",
    "alerts",
    "alertmanager",
    "storage",
    "remote-write",
    "limits",
)
EXIT_FAIL_ON = 2


def fail_on_conditions(value: str) -> frozenset[str]:
    conditions = {c.strip() for c in value.split(",") if c.strip()}
    unknown = conditions - set(FAIL_ON_CONDITIONS)
    if unknown:
        raise argparse.ArgumentTypeError(
            f"unbekannte Bedingung(en): {', '.join(sorted(unknown))} (erlaubt: {', '.join(FAIL_ON_CONDITIONS)})"
        )
    return frozenset(conditions)


def triggered_conditions(
    fail_on: frozenset[str],
    failing_count: int,
    conspicuous_count: int,
    runtime: RuntimeStatus | None,
    problems: dict[str, list[str]] | None = None,
) -> list[str]:
    triggered = []
    if "down" in fail_on and failing_count:
        triggered.append(f"down ({failing_count} Target(s))")
    if "conspicuous" in fail_on and conspicuous_count:
        triggered.append(f"conspicuous ({conspicuous_count} Target(s))")
    # Ist die Runtime-Info nicht abrufbar, ist der Reload-Status unbekannt und zaehlt nicht als Fehlschlag
    if "reload" in fail_on and runtime is not None and runtime.reload_config_success is False:
        triggered.append("reload")
    for condition, lines in (problems or {}).items():
        if condition in fail_on and lines:
            triggered.append(f"{condition} ({len(lines)})")
    return triggered


def main() -> None:
    parser = argparse.ArgumentParser(description="Zeigt den Status eines Prometheus-Servers und dessen Scrape-Targets an.")
    add_common_args(parser)
    parser.add_argument(
        "--factor",
        type=positive_float,
        default=DEFAULT_CONSPICUOUS_FACTOR,
        help=f"Target gilt als auffaellig ab diesem Vielfachen des Medians (Standard: {DEFAULT_CONSPICUOUS_FACTOR:g})",
    )
    parser.add_argument(
        "--fail-on",
        type=fail_on_conditions,
        default=frozenset(),
        metavar="BEDINGUNGEN",
        help=(
            "Kommagetrennt aus " + ",".join(FAIL_ON_CONDITIONS) + f": Exit-Code {EXIT_FAIL_ON}, wenn eine "
            "Bedingung zutrifft (down = Target down oder mit Scrape-Fehler, conspicuous = auffaellige Targets, "
            "reload = letzter Config-Reload fehlgeschlagen, stale = veraltete Targets, rules = fehlgeschlagene oder "
            "zu langsame Regeln, alerts = feuernde Alerts, alertmanager = Alertmanager fehlt oder Sendefehler, "
            "storage = Retention-Limit fast voll oder Compaction-Fehler, remote-write = Remote-Write-Fehler oder "
            "Rueckstand, limits = Scrape-Limits erreicht)"
        ),
    )
    parser.add_argument(
        "--deep",
        action="store_true",
        help="Zaehlt je Top-Metrik die unterschiedlichen Label-Werte (fragt /api/v1/series ab, kann bei grossen Metriken dauern)",
    )
    args = parser.parse_args()
    key_labels = tuple(dict.fromkeys(args.key_labels))

    client = create_client_or_exit(args)
    query_errors: list[PrometheusError] = []
    problems: dict[str, list[str]] = {}

    def merge(found: dict[str, list[str]]) -> None:
        for condition, lines in found.items():
            problems.setdefault(condition, []).extend(lines)

    def optional(what: str, fetch, default=None):
        # Zusatzabfragen duerfen den Report nicht abbrechen; ein Fehler wird ausgegeben, zaehlt aber nicht als Exit 1
        try:
            return fetch()
        except PrometheusError as exc:
            print(f"Warnung: {what} nicht verfuegbar: {exc}", file=sys.stderr)
            return default

    try:
        statuses = collect_target_status(client, query_errors, key_labels=key_labels)
        conspicuous_count = print_report(statuses, factor=args.factor, key_labels=key_labels)
        jobs = optional("Scrape-Konfiguration", lambda: collect_scrape_config(client))
        if jobs is not None:
            apply_sample_limits(statuses, jobs)
        dropped = optional("Verworfene Targets", lambda: collect_dropped_targets(client))
        merge(print_target_checks(statuses, dropped, jobs, factor=args.factor, key_labels=key_labels))
        tsdb = print_tsdb_report(client, top_n=args.top_n)
        if args.deep and tsdb is not None:
            print_label_cardinality(client, [e.name for e in tsdb.top_series_by_metric])
        runtime = print_runtime_report(client)
        build = optional("Server-Info", lambda: collect_build_status(client))
        if build is not None:
            print_build_report(build)
        rules = optional("Regeln", lambda: collect_rules(client))
        if rules is not None:
            merge(print_rules_report(rules))
        alerts = optional("Alerts", lambda: collect_alerts(client))
        if alerts is not None:
            merge(print_alerts_report(alerts, rules))
        self_errors: list[PrometheusError] = []
        merge(print_self_report(collect_self_metrics(client, self_errors)))
        if self_errors:
            print(f"Warnung: {len(self_errors)} Eigenmetrik-Abfrage(n) fehlgeschlagen.", file=sys.stderr)
    except PrometheusError as exc:
        exit_with_error(exc)
        return

    triggered = triggered_conditions(
        args.fail_on,
        failing_count=len(failing_targets(statuses)),
        conspicuous_count=conspicuous_count,
        runtime=runtime,
        problems=problems,
    )
    if triggered:
        print(f"Fehlschlag wegen --fail-on: {', '.join(triggered)}", file=sys.stderr)
    # Ohne Query-Ergebnis fehlen Remote-Write-Targets und Metrikzahlen; ein gruener Lauf waere irrefuehrend
    if query_errors:
        print("Fehler: Metrikabfrage fehlgeschlagen, Auswertung unvollstaendig.", file=sys.stderr)
        sys.exit(1)
    if triggered:
        sys.exit(EXIT_FAIL_ON)


if __name__ == "__main__":
    main()
