from __future__ import annotations

import argparse
import signal
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeVar
from wsgiref.simple_server import WSGIRequestHandler, make_server

from prometheus_client import make_wsgi_app
from prometheus_client.core import REGISTRY, GaugeMetricFamily
from prometheus_client.exposition import ThreadingWSGIServer
from prometheus_client.registry import Collector

from main import (
    DEFAULT_TOP_N,
    SELF_QUERIES,
    AlertsStatus,
    PrometheusClient,
    PrometheusError,
    RuntimeStatus,
    TsdbStatus,
    add_common_args,
    apply_sample_limits,
    collect_alerts,
    collect_build_status,
    collect_dropped_targets,
    collect_rules,
    collect_runtime_status,
    collect_scrape_config,
    collect_self_metrics,
    collect_target_status,
    collect_tsdb_status,
    create_client_or_exit,
    parse_duration_to_seconds,
    parse_timestamp,
)

T = TypeVar("T")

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

    @staticmethod
    def _fetch(
        section: str,
        fetch: Callable[[list[PrometheusError]], T],
        default: T,
        success: GaugeMetricFamily,
        duration: GaugeMetricFamily,
    ) -> T:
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
        duration.add_metric([section], time.perf_counter() - start)
        success.add_metric([section], 0.0 if errors else 1.0)
        return result

    def collect(self) -> Iterable:
        # Erst vollstaendig unter dem Lock abfragen, dann ausliefern, damit der Lock nicht ueber yield
        # gehalten wird
        with self._lock:
            families = list(self._collect())
        yield from families

    def _collect(self) -> Iterable:
        scrape_success = GaugeMetricFamily(
            "prometheus_helper_scrape_success",
            "1 wenn die Abfrage des Abschnitts (targets, config, dropped_targets, tsdb, runtime, rules, alerts, self, build) vollstaendig erfolgreich war, sonst 0",
            labels=["section"],
        )
        scrape_duration = GaugeMetricFamily(
            "prometheus_helper_scrape_duration_seconds",
            "Dauer der Abfrage eines Abschnitts (targets, tsdb, runtime) in Sekunden",
            labels=["section"],
        )

        target_labels_names = ["job", "instance", *self.key_labels]
        target_up = GaugeMetricFamily(
            "prometheus_helper_target_up",
            "Health-Status eines Scrape-Targets (1 = up, 0 = nicht up)",
            labels=target_labels_names,
        )
        target_info = GaugeMetricFamily(
            "prometheus_helper_target_info",
            "Herkunft eines Targets (source = scrape oder remote_write), Wert immer 1",
            labels=[*target_labels_names, "source"],
        )
        target_labels = GaugeMetricFamily(
            "prometheus_helper_target_label_count",
            "Anzahl Labels eines Scrape-Targets nach dem Relabeling",
            labels=target_labels_names,
        )
        target_discovered_labels = GaugeMetricFamily(
            "prometheus_helper_target_discovered_label_count",
            "Anzahl Labels eines Scrape-Targets vor dem Relabeling (discoveredLabels)",
            labels=target_labels_names,
        )
        target_relabel_dropped_labels = GaugeMetricFamily(
            "prometheus_helper_target_relabel_dropped_labels",
            "Anzahl der durch Relabeling entfernten Labels (discoveredLabels - labels)",
            labels=target_labels_names,
        )
        target_metrics = GaugeMetricFamily(
            "prometheus_helper_target_metric_count",
            "Anzahl gescrapter Samples eines Targets (scrape_samples_scraped)",
            labels=target_labels_names,
        )
        target_metrics_post_relabel = GaugeMetricFamily(
            "prometheus_helper_target_metric_count_post_relabeling",
            "Anzahl gespeicherter Samples eines Targets nach metric_relabel_configs (scrape_samples_post_metric_relabeling)",
            labels=target_labels_names,
        )
        target_duration = GaugeMetricFamily(
            "prometheus_helper_target_scrape_duration_seconds",
            "Dauer des letzten Scrapes eines Targets in Sekunden",
            labels=target_labels_names,
        )
        target_series_added = GaugeMetricFamily(
            "prometheus_helper_target_series_added",
            "Neue Serien beim letzten Scrape eines Targets (scrape_series_added)",
            labels=target_labels_names,
        )
        target_last_error = GaugeMetricFamily(
            "prometheus_helper_target_last_scrape_error",
            "1 wenn beim letzten Scrape ein Fehler auftrat, sonst 0 (Fehlertext: main.py)",
            labels=target_labels_names,
        )

        target_age = GaugeMetricFamily(
            "prometheus_helper_target_last_scrape_age_seconds",
            "Sekunden seit dem letzten Scrape eines Targets (nur gescrapte Targets)",
            labels=target_labels_names,
        )
        target_limit_ratio = GaugeMetricFamily(
            "prometheus_helper_target_sample_limit_ratio",
            "Gespeicherte Samples im Verhaeltnis zum sample_limit des Jobs (nur Jobs mit Limit)",
            labels=target_labels_names,
        )
        target_interval = GaugeMetricFamily(
            "prometheus_helper_target_scrape_interval_seconds",
            "Scrape-Intervall eines Targets in Sekunden",
            labels=target_labels_names,
        )

        statuses = self._fetch(
            "targets",
            lambda errors: collect_target_status(self.client, errors, self.key_labels),
            [],
            scrape_success,
            scrape_duration,
        )
        jobs = self._fetch(
            "config", lambda _errors: collect_scrape_config(self.client), None, scrape_success, scrape_duration
        )
        if jobs is not None:
            apply_sample_limits(statuses, jobs)
        now = datetime.now(UTC)

        seen: set[tuple[str, ...]] = set()
        for s in statuses:
            key = [s.job, s.instance, *s.key_values]
            # Gleiche Label-Sets doppelt auszugeben, verwirft Prometheus beim Scrape als Duplikat.
            # Die Warnung dazu kommt aus collect_target_status.
            if tuple(key) in seen:
                continue
            seen.add(tuple(key))
            target_info.add_metric([*key, s.source], 1.0)
            # n/a: Remote-Write-Target ohne up-Serie; unknown: Target noch nicht gescrapt (z.B. direkt nach
            # einem Reload). Ein Wert 0 wuerde hier faelschlich "down" melden
            if s.health not in ("n/a", "unknown"):
                target_up.add_metric(key, 1.0 if s.health == "up" else 0.0)
            if s.label_count is not None:
                target_labels.add_metric(key, s.label_count)
            if s.discovered_label_count is not None:
                target_discovered_labels.add_metric(key, s.discovered_label_count)
            if s.relabel_dropped_labels is not None:
                target_relabel_dropped_labels.add_metric(key, s.relabel_dropped_labels)
            if s.metric_count is not None:
                target_metrics.add_metric(key, s.metric_count)
            if s.metric_count_post_relabel is not None:
                target_metrics_post_relabel.add_metric(key, s.metric_count_post_relabel)
            if s.scrape_duration is not None:
                target_duration.add_metric(key, s.scrape_duration)
            if s.series_added is not None:
                target_series_added.add_metric(key, s.series_added)
            target_last_error.add_metric(
                key, 1.0 if s.last_error or s.health == "down" else 0.0
            )
            age = s.scrape_age(now)
            if age is not None:
                target_age.add_metric(key, age)
            if s.scrape_interval is not None:
                target_interval.add_metric(key, s.scrape_interval)
            usage = s.sample_limit_usage()
            if usage is not None:
                target_limit_ratio.add_metric(key, usage)

        yield target_info
        yield target_up
        yield target_labels
        yield target_discovered_labels
        yield target_relabel_dropped_labels
        yield target_metrics
        yield target_metrics_post_relabel
        yield target_duration
        yield target_series_added
        yield target_last_error
        yield target_age
        yield target_interval
        yield target_limit_ratio

        dropped = self._fetch(
            "dropped_targets", lambda _errors: collect_dropped_targets(self.client), {}, scrape_success, scrape_duration
        )
        dropped_family = GaugeMetricFamily(
            "prometheus_helper_dropped_targets",
            "Durch Relabeling verworfene Targets je Job",
            labels=["job"],
        )
        for job, count in dropped.items():
            dropped_family.add_metric([job], count)
        yield dropped_family

        tsdb = self._fetch(
            "tsdb",
            lambda _errors: collect_tsdb_status(self.client, top_n=self.top_n),
            TsdbStatus(None, None, None, [], [], []),
            scrape_success,
            scrape_duration,
        )

        head_series = GaugeMetricFamily(
            "prometheus_helper_tsdb_head_series", "Anzahl Serien im TSDB-Head"
        )
        head_label_pairs = GaugeMetricFamily(
            "prometheus_helper_tsdb_head_label_pairs", "Anzahl Label-Paare im TSDB-Head"
        )
        head_chunks = GaugeMetricFamily(
            "prometheus_helper_tsdb_head_chunks", "Anzahl Chunks im TSDB-Head"
        )
        if tsdb.num_series is not None:
            head_series.add_metric([], tsdb.num_series)
        if tsdb.num_label_pairs is not None:
            head_label_pairs.add_metric([], tsdb.num_label_pairs)
        if tsdb.chunk_count is not None:
            head_chunks.add_metric([], tsdb.chunk_count)
        yield head_series
        yield head_label_pairs
        yield head_chunks

        def top_metric_family(name: str, help_text: str, entries) -> GaugeMetricFamily:
            family = GaugeMetricFamily(name, help_text, labels=["name"])
            for entry in entries:
                try:
                    value = float(entry.value)
                except (TypeError, ValueError):
                    continue
                family.add_metric([entry.name], value)
            return family

        yield top_metric_family(
            "prometheus_helper_tsdb_series_count_by_metric_name",
            "Top-Metriken nach Serienanzahl",
            tsdb.top_series_by_metric,
        )
        yield top_metric_family(
            "prometheus_helper_tsdb_label_value_count_by_label_name",
            "Top-Labels nach Anzahl unterschiedlicher Werte (Cardinality)",
            tsdb.top_label_value_count,
        )
        yield top_metric_family(
            "prometheus_helper_tsdb_memory_bytes_by_label_name",
            "Top-Labels nach Speicherverbrauch in Bytes",
            tsdb.top_memory_by_label,
        )

        runtime = self._fetch(
            "runtime",
            lambda _errors: collect_runtime_status(self.client),
            RuntimeStatus(None, None, None, None, None, None),
            scrape_success,
            scrape_duration,
        )

        start_time = GaugeMetricFamily(
            "prometheus_helper_runtime_start_time_seconds",
            "Startzeitpunkt des Prometheus-Prozesses als Unix-Timestamp (Uptime: time() - Wert)",
        )
        start_time_value = parse_timestamp(runtime.start_time)
        if start_time_value is not None:
            start_time.add_metric([], start_time_value.timestamp())
        yield start_time

        reload_success = GaugeMetricFamily(
            "prometheus_helper_runtime_reload_config_success",
            "1 wenn der letzte Config-Reload erfolgreich war, sonst 0",
        )
        if runtime.reload_config_success is not None:
            reload_success.add_metric([], 1.0 if runtime.reload_config_success else 0.0)
        yield reload_success

        goroutines = GaugeMetricFamily(
            "prometheus_helper_runtime_goroutines",
            "Anzahl laufender Goroutinen im Prometheus-Prozess",
        )
        if runtime.goroutine_count is not None:
            goroutines.add_metric([], runtime.goroutine_count)
        yield goroutines

        corruptions = GaugeMetricFamily(
            # Kein _total-Suffix: der Wert ist ein Gauge, kein Counter
            "prometheus_helper_runtime_corruptions",
            "Anzahl erkannter WAL-/Storage-Korruptionen (corruptionCount)",
        )
        if runtime.corruption_count is not None:
            corruptions.add_metric([], runtime.corruption_count)
        yield corruptions

        retention_seconds = GaugeMetricFamily(
            "prometheus_helper_runtime_storage_retention_seconds",
            "Konfigurierte Storage-Retention in Sekunden",
        )
        retention_value = parse_duration_to_seconds(runtime.storage_retention or "")
        if retention_value is not None:
            retention_seconds.add_metric([], retention_value)
        yield retention_seconds

        yield from self._collect_server_state(scrape_success, scrape_duration)
        yield scrape_success
        yield scrape_duration

    def _collect_server_state(self, scrape_success: GaugeMetricFamily, scrape_duration: GaugeMetricFamily):
        rules = self._fetch(
            "rules", lambda _errors: collect_rules(self.client), [], scrape_success, scrape_duration
        )
        failing = GaugeMetricFamily("prometheus_helper_rules_failing", "Regeln mit health=err")
        slow = GaugeMetricFamily(
            "prometheus_helper_rule_groups_slow", "Regelgruppen, deren Auswertung laenger als das Intervall dauert"
        )
        failing.add_metric([], sum(len(g.failing) for g in rules))
        slow.add_metric([], sum(1 for g in rules if g.is_slow))
        yield failing
        yield slow

        alerts = self._fetch(
            "alerts",
            lambda _errors: collect_alerts(self.client),
            AlertsStatus([], 0, None, None),
            scrape_success,
            scrape_duration,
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

        values = self._fetch(
            "self",
            lambda errors: collect_self_metrics(self.client, errors),
            {},
            scrape_success,
            scrape_duration,
        )
        for query in SELF_QUERIES:
            family = GaugeMetricFamily(f"prometheus_helper_{query.key}", query.label)
            value = values.get(query.key)
            if value is not None:
                family.add_metric([], value)
            yield family

        build = self._fetch(
            "build", lambda _errors: collect_build_status(self.client), None, scrape_success, scrape_duration
        )
        server_info = GaugeMetricFamily(
            "prometheus_helper_server_info", "Version des Prometheus-Servers, Wert immer 1", labels=["version"]
        )
        replay = GaugeMetricFamily(
            "prometheus_helper_wal_replay_progress", "Fortschritt des WAL-Replays (1 = abgeschlossen)"
        )
        if build is not None:
            if build.version:
                server_info.add_metric([build.version], 1.0)
            if build.wal_replay_current is not None and build.wal_replay_max:
                replay.add_metric([], min(1.0, build.wal_replay_current / build.wal_replay_max))
        yield server_info
        yield replay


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


def non_negative_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"keine Zahl: {value!r}") from exc
    if number < 0:
        raise argparse.ArgumentTypeError(f"darf nicht negativ sein: {value!r}")
    return number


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
