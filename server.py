from __future__ import annotations

import argparse
import signal
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple, TypeVar
from wsgiref.simple_server import WSGIRequestHandler, make_server

from prometheus_client import make_wsgi_app
from prometheus_client.core import REGISTRY, GaugeMetricFamily
from prometheus_client.exposition import ThreadingWSGIServer
from prometheus_client.registry import Collector

from cli import add_common_args, create_client_or_exit, non_negative_float
from client import PrometheusClient, PrometheusError
from collect import (
    DEFAULT_TOP_N,
    apply_sample_limits,
    collect_alerts,
    collect_dropped_targets,
    collect_rules,
    collect_runtime_status,
    collect_scrape_config,
    collect_self_metrics,
    collect_server_status,
    collect_target_status,
    collect_tsdb_status,
)
from models import (
    AlertsStatus,
    RuntimeStatus,
    TargetStatus,
    TsdbStatus,
    TsdbTopEntry,
    parse_duration_to_seconds,
    parse_timestamp,
)
from queries import SELF_QUERIES

T = TypeVar("T")

SECTIONS = "targets, config, dropped_targets, tsdb, runtime, rules, alerts, self, build"


class TargetGauge(NamedTuple):
    name: str
    help: str
    value: Callable[[TargetStatus, datetime], float | None]


# Je Target-Metrik ein Eintrag. Deklaration, Befuellung und Ausgabe ergeben sich daraus
TARGET_GAUGES = (
    TargetGauge(
        "prometheus_helper_target_up",
        "Health-Status eines Scrape-Targets (1 = up, 0 = nicht up)",
        lambda s, _now: s.up_value,
    ),
    TargetGauge(
        "prometheus_helper_target_label_count",
        "Anzahl Labels eines Scrape-Targets nach dem Relabeling",
        lambda s, _now: s.label_count,
    ),
    TargetGauge(
        "prometheus_helper_target_discovered_label_count",
        "Anzahl Labels eines Scrape-Targets vor dem Relabeling (discoveredLabels)",
        lambda s, _now: s.discovered_label_count,
    ),
    TargetGauge(
        "prometheus_helper_target_relabel_dropped_labels",
        "Anzahl der durch Relabeling entfernten Labels (discoveredLabels - labels)",
        lambda s, _now: s.relabel_dropped_labels,
    ),
    TargetGauge(
        "prometheus_helper_target_metric_count",
        "Anzahl gescrapter Samples eines Targets (scrape_samples_scraped)",
        lambda s, _now: s.metric_count,
    ),
    TargetGauge(
        "prometheus_helper_target_metric_count_post_relabeling",
        "Anzahl gespeicherter Samples eines Targets nach metric_relabel_configs (scrape_samples_post_metric_relabeling)",
        lambda s, _now: s.metric_count_post_relabel,
    ),
    TargetGauge(
        "prometheus_helper_target_scrape_duration_seconds",
        "Dauer des letzten Scrapes eines Targets in Sekunden",
        lambda s, _now: s.scrape_duration,
    ),
    TargetGauge(
        "prometheus_helper_target_series_added",
        "Neue Serien beim letzten Scrape eines Targets (scrape_series_added)",
        lambda s, _now: s.series_added,
    ),
    TargetGauge(
        "prometheus_helper_target_last_scrape_error",
        "1 wenn beim letzten Scrape ein Fehler auftrat, sonst 0 (Fehlertext: main.py)",
        lambda s, _now: float(s.is_failing),
    ),
    TargetGauge(
        "prometheus_helper_target_last_scrape_age_seconds",
        "Sekunden seit dem letzten Scrape eines Targets (nur gescrapte Targets)",
        lambda s, now: s.scrape_age(now),
    ),
    TargetGauge(
        "prometheus_helper_target_scrape_interval_seconds",
        "Scrape-Intervall eines Targets in Sekunden",
        lambda s, _now: s.scrape_interval,
    ),
    TargetGauge(
        "prometheus_helper_target_sample_limit_ratio",
        "Gespeicherte Samples im Verhaeltnis zum sample_limit des Jobs (nur Jobs mit Limit)",
        lambda s, _now: s.sample_limit_usage(),
    ),
)


def _gauge(name: str, help_text: str, value: float | None = None) -> GaugeMetricFamily:
    """Gauge ohne Labels. Ohne Wert bleibt die Familie leer."""
    family = GaugeMetricFamily(name, help_text)
    if value is not None:
        family.add_metric([], value)
    return family


def _top_entries_gauge(name: str, help_text: str, entries: list[TsdbTopEntry]) -> GaugeMetricFamily:
    family = GaugeMetricFamily(name, help_text, labels=["name"])
    for entry in entries:
        if entry.value is None:
            continue
        try:
            value = float(entry.value)
        except (TypeError, ValueError):
            continue
        family.add_metric([entry.name], value)
    return family


class SectionMetrics:
    """Erfasst je Abschnitt, ob die Abfrage erfolgreich war und wie lange sie gedauert hat."""

    def __init__(self):
        self.success = GaugeMetricFamily(
            "prometheus_helper_scrape_success",
            f"1 wenn die Abfrage des Abschnitts ({SECTIONS}) vollstaendig erfolgreich war, sonst 0",
            labels=["section"],
        )
        self.duration = GaugeMetricFamily(
            "prometheus_helper_scrape_duration_seconds",
            f"Dauer der Abfrage eines Abschnitts ({SECTIONS}) in Sekunden",
            labels=["section"],
        )

    def fetch(self, section: str, fetch: Callable[[list[PrometheusError]], T], default: T) -> T:
        """Fuehrt fetch aus und erfasst Dauer und Erfolg. fetch kann Teilfehler in die uebergebene Liste
        eintragen, ohne abzubrechen; auch dann gilt der Abschnitt als nicht erfolgreich."""
        errors: list[PrometheusError] = []
        start = time.perf_counter()
        try:
            result = fetch(errors)
        except PrometheusError as exc:
            print(f"Fehler beim Abfragen von '{section}': {exc}", file=sys.stderr)
            errors.append(exc)
            result = default
        except Exception as exc:  # noqa: BLE001 - bewusst breit, siehe Kommentar
            # Unerwartete Antwortstrukturen duerfen nicht den ganzen /metrics-Endpunkt mit 500 abbrechen,
            # sonst fehlt genau scrape_success=0
            print(f"Unerwarteter Fehler beim Abfragen von '{section}': {exc!r}", file=sys.stderr)
            errors.append(PrometheusError(repr(exc)))
            result = default
        self.duration.add_metric([section], time.perf_counter() - start)
        self.success.add_metric([section], 0.0 if errors else 1.0)
        return result


class PrometheusHelperCollector:
    def __init__(self, client: PrometheusClient, top_n: int = DEFAULT_TOP_N, key_labels: tuple[str, ...] = ()):
        self.client = client
        self.top_n = top_n
        self.key_labels = key_labels
        # start_http_server bedient Scrapes in mehreren Threads, die sich die requests.Session des Clients
        # teilen. Der Lock serialisiert die Abrufe im Live-Modus (--refresh-interval 0)
        self._lock = threading.Lock()

    def describe(self):
        # Verhindert, dass REGISTRY.register() fuer die Namenspruefung einen kompletten Abruf ausloest
        return []

    def collect(self) -> Iterable:
        # Erst vollstaendig unter dem Lock abfragen, dann ausliefern, damit der Lock nicht ueber yield
        # gehalten wird
        with self._lock:
            families = list(self._collect())
        yield from families

    def _collect(self) -> Iterator[GaugeMetricFamily]:
        sections = SectionMetrics()
        for collect_section in (
            self._collect_targets,
            self._collect_dropped_targets,
            self._collect_tsdb,
            self._collect_runtime,
            self._collect_rules,
            self._collect_alerts,
            self._collect_self_metrics,
            self._collect_server_status,
        ):
            yield from collect_section(sections)
        yield sections.success
        yield sections.duration

    def _collect_targets(self, sections: SectionMetrics) -> Iterator[GaugeMetricFamily]:
        statuses = sections.fetch(
            "targets", lambda errors: collect_target_status(self.client, errors, self.key_labels), []
        )
        jobs = sections.fetch("config", lambda _errors: collect_scrape_config(self.client), None)
        if jobs is not None:
            apply_sample_limits(statuses, jobs)
        now = datetime.now(UTC)

        label_names = ["job", "instance", *self.key_labels]
        info = GaugeMetricFamily(
            "prometheus_helper_target_info",
            "Herkunft eines Targets (source = scrape oder remote_write), Wert immer 1",
            labels=[*label_names, "source"],
        )
        gauges = [(spec, GaugeMetricFamily(spec.name, spec.help, labels=label_names)) for spec in TARGET_GAUGES]
        seen: set[tuple[str, ...]] = set()
        for s in statuses:
            key = (s.job, s.instance, *s.key_values)
            # Gleiche Label-Sets doppelt auszugeben, verwirft Prometheus beim Scrape als Duplikat.
            # Die Warnung dazu kommt aus collect_target_status.
            if key in seen:
                continue
            seen.add(key)
            info.add_metric([*key, s.source], 1.0)
            for spec, family in gauges:
                value = spec.value(s, now)
                if value is not None:
                    family.add_metric(list(key), value)

        yield info
        for _, family in gauges:
            yield family

    def _collect_dropped_targets(self, sections: SectionMetrics) -> Iterator[GaugeMetricFamily]:
        dropped = sections.fetch("dropped_targets", lambda _errors: collect_dropped_targets(self.client), {})
        family = GaugeMetricFamily(
            "prometheus_helper_dropped_targets",
            "Durch Relabeling verworfene Targets je Job",
            labels=["job"],
        )
        for job, count in dropped.items():
            family.add_metric([job], count)
        yield family

    def _collect_tsdb(self, sections: SectionMetrics) -> Iterator[GaugeMetricFamily]:
        tsdb = sections.fetch(
            "tsdb",
            lambda _errors: collect_tsdb_status(self.client, top_n=self.top_n),
            TsdbStatus(None, None, None, [], [], []),
        )
        yield _gauge("prometheus_helper_tsdb_head_series", "Anzahl Serien im TSDB-Head", tsdb.num_series)
        yield _gauge(
            "prometheus_helper_tsdb_head_label_pairs", "Anzahl Label-Paare im TSDB-Head", tsdb.num_label_pairs
        )
        yield _gauge("prometheus_helper_tsdb_head_chunks", "Anzahl Chunks im TSDB-Head", tsdb.chunk_count)
        yield _top_entries_gauge(
            "prometheus_helper_tsdb_series_count_by_metric_name",
            "Top-Metriken nach Serienanzahl",
            tsdb.top_series_by_metric,
        )
        yield _top_entries_gauge(
            "prometheus_helper_tsdb_label_value_count_by_label_name",
            "Top-Labels nach Anzahl unterschiedlicher Werte (Cardinality)",
            tsdb.top_label_value_count,
        )
        yield _top_entries_gauge(
            "prometheus_helper_tsdb_memory_bytes_by_label_name",
            "Top-Labels nach Speicherverbrauch in Bytes",
            tsdb.top_memory_by_label,
        )

    def _collect_runtime(self, sections: SectionMetrics) -> Iterator[GaugeMetricFamily]:
        runtime = sections.fetch(
            "runtime",
            lambda _errors: collect_runtime_status(self.client),
            RuntimeStatus(None, None, None, None, None, None),
        )
        start_time = parse_timestamp(runtime.start_time)
        yield _gauge(
            "prometheus_helper_runtime_start_time_seconds",
            "Startzeitpunkt des Prometheus-Prozesses als Unix-Timestamp (Uptime: time() - Wert)",
            None if start_time is None else start_time.timestamp(),
        )
        reload_success = runtime.reload_config_success
        yield _gauge(
            "prometheus_helper_runtime_reload_config_success",
            "1 wenn der letzte Config-Reload erfolgreich war, sonst 0",
            None if reload_success is None else float(bool(reload_success)),
        )
        yield _gauge(
            "prometheus_helper_runtime_goroutines",
            "Anzahl laufender Goroutinen im Prometheus-Prozess",
            runtime.goroutine_count,
        )
        yield _gauge(
            # Kein _total-Suffix: der Wert ist ein Gauge, kein Counter
            "prometheus_helper_runtime_corruptions",
            "Anzahl erkannter WAL-/Storage-Korruptionen (corruptionCount)",
            runtime.corruption_count,
        )
        yield _gauge(
            "prometheus_helper_runtime_storage_retention_seconds",
            "Konfigurierte Storage-Retention in Sekunden",
            parse_duration_to_seconds(runtime.storage_retention or ""),
        )

    def _collect_rules(self, sections: SectionMetrics) -> Iterator[GaugeMetricFamily]:
        rules = sections.fetch("rules", lambda _errors: collect_rules(self.client), [])
        yield _gauge(
            "prometheus_helper_rules_failing", "Regeln mit health=err", sum(len(g.failing) for g in rules)
        )
        yield _gauge(
            "prometheus_helper_rule_groups_slow",
            "Regelgruppen, deren Auswertung laenger als das Intervall dauert",
            sum(1 for g in rules if g.is_slow),
        )

    def _collect_alerts(self, sections: SectionMetrics) -> Iterator[GaugeMetricFamily]:
        alerts = sections.fetch(
            "alerts", lambda _errors: collect_alerts(self.client), AlertsStatus([], 0, None, None)
        )
        alert_family = GaugeMetricFamily(
            "prometheus_helper_alerts", "Alerts nach Zustand (ohne Watchdog)", labels=["state"]
        )
        alert_family.add_metric(["firing"], len(alerts.firing))
        alert_family.add_metric(["pending"], alerts.pending)
        yield alert_family
        alertmanagers = GaugeMetricFamily(
            "prometheus_helper_alertmanagers", "Alertmanager nach Zustand", labels=["state"]
        )
        if alerts.active_alertmanagers is not None:
            alertmanagers.add_metric(["active"], alerts.active_alertmanagers)
            alertmanagers.add_metric(["dropped"], alerts.dropped_alertmanagers or 0)
        yield alertmanagers

    def _collect_self_metrics(self, sections: SectionMetrics) -> Iterator[GaugeMetricFamily]:
        values = sections.fetch("self", lambda errors: collect_self_metrics(self.client, errors), {})
        for query in SELF_QUERIES:
            yield _gauge(f"prometheus_helper_{query.key}", query.label, values.get(query.key))

    def _collect_server_status(self, sections: SectionMetrics) -> Iterator[GaugeMetricFamily]:
        server = sections.fetch("build", lambda _errors: collect_server_status(self.client), None)
        info = GaugeMetricFamily(
            "prometheus_helper_server_info", "Version des Prometheus-Servers, Wert immer 1", labels=["version"]
        )
        progress = None
        if server is not None:
            if server.version:
                info.add_metric([server.version], 1.0)
            if server.wal_replay_current is not None and server.wal_replay_max:
                progress = min(1.0, server.wal_replay_current / server.wal_replay_max)
        yield info
        yield _gauge(
            "prometheus_helper_wal_replay_progress", "Fortschritt des WAL-Replays (1 = abgeschlossen)", progress
        )


class CachingCollector:
    """Fragt den inneren Collector in einem Hintergrund-Thread periodisch ab und liefert bei jedem Scrape
    den letzten Stand. Scrapes antworten dadurch sofort, auch wenn Prometheus haengt, und mehrere scrapende
    Prometheus-Instanzen vervielfachen die Abfragen nicht."""

    def __init__(self, inner: PrometheusHelperCollector, interval: float):
        self.inner = inner
        self.interval = interval
        self._families: list = []
        # Startet mit dem Startzeitpunkt, damit ein Stale-Alert auch greift, wenn der erste Refresh nie fertig wird
        self._last_refresh = time.time()
        self._stop = threading.Event()

    def describe(self):
        return []

    def refresh(self) -> None:
        try:
            families = list(self.inner.collect())
        except Exception as exc:  # noqa: BLE001 - der Refresh-Thread darf nicht sterben
            print(f"Aktualisierung fehlgeschlagen: {exc!r}", file=sys.stderr)
            return
        # Zuweisung einer neuen Liste ist atomar, collect() sieht immer einen vollstaendigen Stand
        self._families = families
        self._last_refresh = time.time()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.refresh()
            self._stop.wait(self.interval)

    def start(self) -> threading.Thread:
        thread = threading.Thread(target=self._run, name="prometheus-helper-refresh", daemon=True)
        thread.start()
        return thread

    def stop(self) -> None:
        self._stop.set()

    def collect(self) -> Iterable:
        yield from self._families
        last_refresh = GaugeMetricFamily(
            "prometheus_helper_last_refresh_timestamp_seconds",
            "Zeitpunkt der letzten abgeschlossenen Aktualisierung als Unix-Timestamp, vor der ersten der "
            "Startzeitpunkt (Alter: time() - Wert)",
        )
        last_refresh.add_metric([], self._last_refresh)
        yield last_refresh


LLMS_TXT_PATH = Path(__file__).with_name("llms.txt")


def make_app(llms_txt: bytes, registry: Collector = REGISTRY):
    """WSGI-App: /llms.txt liefert die Projektbeschreibung, alle anderen Pfade gehen wie bei
    start_http_server an die Metrik-App von prometheus_client."""
    metrics_app = make_wsgi_app(registry)

    def app(environ, start_response):
        if environ.get("PATH_INFO") == "/llms.txt" and environ.get("REQUEST_METHOD") in ("GET", "HEAD"):
            start_response(
                "200 OK",
                [("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(llms_txt)))],
            )
            return [b""] if environ["REQUEST_METHOD"] == "HEAD" else [llms_txt]
        return metrics_app(environ, start_response)

    return app


class _SilentHandler(WSGIRequestHandler):
    """Kein Access-Log je Scrape, wie beim Handler von start_http_server."""

    def log_message(self, format, *args):
        pass


def start_server(port: int, addr: str, app) -> ThreadingWSGIServer:
    """Wie prometheus_client.start_http_server, aber mit eigener WSGI-App, Server-Thread als Daemon."""
    # Adressfamilie passend zu --bind waehlen, damit auch IPv6-Adressen wie :: funktionieren
    family, _, _, _, sockaddr = socket.getaddrinfo(addr, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)[0]

    class Server(ThreadingWSGIServer):
        address_family = family

    httpd = make_server(str(sockaddr[0]), port, app, Server, handler_class=_SilentHandler)
    threading.Thread(target=httpd.serve_forever, name="prometheus-helper-http", daemon=True).start()
    return httpd


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Stellt den Status eines Prometheus-Servers und dessen Scrape-Targets als Prometheus-Metriken bereit."
    )
    add_common_args(parser)
    parser.add_argument("--port", type=int, default=9877, help="Port fuer den Metrik-Endpunkt (Standard: 9877)")
    parser.add_argument(
        "--bind", default="0.0.0.0", help="Adresse, auf der der Metrik-Endpunkt lauscht (Standard: 0.0.0.0)"
    )
    parser.add_argument(
        "--refresh-interval",
        type=non_negative_float,
        default=30.0,
        help=(
            "Abstand der Hintergrund-Aktualisierung in Sekunden; 0 fragt bei jedem Scrape live ab "
            "(Standard: 30)"
        ),
    )
    args = parser.parse_args()

    client = create_client_or_exit(args)

    # Als PID 1 im Container ignoriert der Kernel SIGTERM ohne eigenen Handler. Kubernetes schickt SIGTERM
    # unabhaengig von STOPSIGNAL und wuerde sonst bis zum SIGKILL nach der Grace-Period warten
    signal.signal(signal.SIGTERM, lambda _signum, _frame: sys.exit(0))

    collector = PrometheusHelperCollector(client, top_n=args.top_n, key_labels=tuple(dict.fromkeys(args.key_labels)))
    if args.refresh_interval > 0:
        cached = CachingCollector(collector, args.refresh_interval)
        cached.start()
        REGISTRY.register(cached)
    else:
        REGISTRY.register(collector)
    start_server(args.port, args.bind, make_app(LLMS_TXT_PATH.read_bytes()))
    print(f"Metrik-Endpunkt laeuft auf http://{args.bind}:{args.port}/metrics, Beschreibung unter /llms.txt")

    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
