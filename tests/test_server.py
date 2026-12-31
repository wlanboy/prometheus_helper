from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from urllib.request import urlopen

import pytest
from conftest import FakeClient, sample
from prometheus_client import CollectorRegistry, Gauge

from client import PrometheusError
from models import parse_duration_to_seconds
from server import (
    LLMS_TXT_PATH,
    CachingCollector,
    PrometheusHelperCollector,
    make_app,
    start_server,
)


@pytest.mark.parametrize(
    "value, expected",
    [
        ("15d", 15 * 86400),
        ("1w2d", 604800 + 2 * 86400),
        ("1h30m", 5400),
        ("500ms", 0.5),
        ("1y", 31536000),
        ("", None),
        (None, None),
        ("unbekannt", None),
    ],
)
def test_parse_duration_to_seconds(value, expected):
    assert parse_duration_to_seconds(value) == expected


def collect(client, key_labels=(), collector=None) -> dict[str, dict[tuple, float]]:
    """Liefert {metrikname: {labelwerte: wert}} aus einem Collector-Durchlauf."""
    result: dict[str, dict[tuple, float]] = {}
    collector = collector or PrometheusHelperCollector(client, top_n=2, key_labels=key_labels)
    for family in collector.collect():
        result[family.name] = {tuple(s.labels.values()): s.value for s in family.samples}
    return result


def target_queries(client: FakeClient) -> list[str]:
    """Die Sammelabfrage der Target-Metriken; die Eigenmetrik-Abfragen zaehlen nicht mit."""
    return [q for q in client.queries if q.startswith("{__name__")]


def core_sections(metrics: dict) -> dict:
    return {k: v for k, v in metrics["prometheus_helper_scrape_success"].items() if k[0] in ("targets", "tsdb", "runtime")}


def healthy_client() -> FakeClient:
    return FakeClient(
        targets=[
            {
                "labels": {"job": "node", "instance": "h1", "env": "prod"},
                "discoveredLabels": {"a": "1", "b": "2", "c": "3", "d": "4", "e": "5"},
                "health": "up",
                "lastError": "",
            },
            {
                "labels": {"job": "node", "instance": "h2"},
                "health": "down",
                "lastError": "connection refused",
            },
        ],
        query_result=[
            sample("up", "node", "h1", "1"),
            sample("scrape_samples_scraped", "node", "h1", "100"),
            sample("scrape_samples_post_metric_relabeling", "node", "h1", "80"),
            sample("scrape_duration_seconds", "node", "h1", "0.5"),
            sample("scrape_series_added", "node", "h1", "3"),
            sample("up", "alloy", "r1", "1"),
        ],
        tsdb={
            "headStats": {"numSeries": 1000, "numLabelPairs": 50, "chunkCount": 2000},
            "seriesCountByMetricName": [
                {"name": "m1", "value": 10},
                {"name": "m2", "value": "kein-wert"},
                {"name": "m3", "value": 5},
            ],
        },
        runtime={
            "startTime": "2026-01-01T00:00:00.123Z",
            "reloadConfigSuccess": False,
            "goroutineCount": 77,
            "corruptionCount": 1,
            "storageRetention": "15d",
        },
    )


class TestCollector:
    def test_target_metrics(self):
        metrics = collect(healthy_client())

        assert metrics["prometheus_helper_target_info"] == {
            ("node", "h1", "scrape"): 1.0,
            ("node", "h2", "scrape"): 1.0,
            ("alloy", "r1", "remote_write"): 1.0,
        }
        assert metrics["prometheus_helper_target_up"] == {
            ("node", "h1"): 1.0,
            ("node", "h2"): 0.0,
            ("alloy", "r1"): 1.0,
        }
        # Remote-Write-Targets haben keine Labelinformationen
        assert metrics["prometheus_helper_target_label_count"] == {("node", "h1"): 3, ("node", "h2"): 2}
        assert metrics["prometheus_helper_target_discovered_label_count"] == {("node", "h1"): 5, ("node", "h2"): 0}
        assert metrics["prometheus_helper_target_relabel_dropped_labels"] == {("node", "h1"): 2, ("node", "h2"): -2}
        assert metrics["prometheus_helper_target_metric_count"] == {("node", "h1"): 100}
        assert metrics["prometheus_helper_target_metric_count_post_relabeling"] == {("node", "h1"): 80}
        assert metrics["prometheus_helper_target_scrape_duration_seconds"] == {("node", "h1"): 0.5}
        assert metrics["prometheus_helper_target_series_added"] == {("node", "h1"): 3}
        assert metrics["prometheus_helper_target_last_scrape_error"] == {
            ("node", "h1"): 0.0,
            ("node", "h2"): 1.0,
            ("alloy", "r1"): 0.0,
        }

    def test_remote_write_target_without_up_has_no_up_metric(self):
        client = FakeClient(query_result=[sample("scrape_samples_scraped", "alloy", "r1", "5")])
        metrics = collect(client)
        assert metrics["prometheus_helper_target_info"] == {("alloy", "r1", "remote_write"): 1.0}
        assert metrics["prometheus_helper_target_up"] == {}

    def test_unknown_health_has_no_up_metric(self):
        client = FakeClient(targets=[{"labels": {"job": "node", "instance": "h3"}, "health": "unknown"}])
        metrics = collect(client)
        assert metrics["prometheus_helper_target_info"] == {("node", "h3", "scrape"): 1.0}
        assert metrics["prometheus_helper_target_up"] == {}
        assert metrics["prometheus_helper_target_last_scrape_error"] == {("node", "h3"): 0.0}

    def test_tsdb_metrics_skip_non_numeric_and_respect_top_n(self):
        metrics = collect(healthy_client())

        assert metrics["prometheus_helper_tsdb_head_series"] == {(): 1000}
        assert metrics["prometheus_helper_tsdb_head_label_pairs"] == {(): 50}
        assert metrics["prometheus_helper_tsdb_head_chunks"] == {(): 2000}
        # top_n=2 schneidet m3 ab, m2 ist nicht numerisch
        assert metrics["prometheus_helper_tsdb_series_count_by_metric_name"] == {("m1",): 10.0}
        assert metrics["prometheus_helper_tsdb_memory_bytes_by_label_name"] == {}

    def test_runtime_metrics(self):
        metrics = collect(healthy_client())

        assert metrics["prometheus_helper_runtime_start_time_seconds"] == {
            (): datetime(2026, 1, 1, 0, 0, 0, 123000, tzinfo=UTC).timestamp()
        }
        assert metrics["prometheus_helper_runtime_reload_config_success"] == {(): 0.0}
        assert metrics["prometheus_helper_runtime_goroutines"] == {(): 77}
        assert metrics["prometheus_helper_runtime_corruptions"] == {(): 1}
        assert metrics["prometheus_helper_runtime_storage_retention_seconds"] == {(): 15 * 86400}

    def test_all_sections_successful(self):
        metrics = collect(healthy_client())

        assert core_sections(metrics) == {("targets",): 1.0, ("tsdb",): 1.0, ("runtime",): 1.0}
        durations = metrics["prometheus_helper_scrape_duration_seconds"]
        assert set(durations) == set(metrics["prometheus_helper_scrape_success"])
        assert {("targets",), ("tsdb",), ("runtime",)} <= set(durations)
        assert all(v >= 0 for v in durations.values())

    def test_failed_sections_yield_empty_metrics(self, capsys):
        client = FakeClient(
            targets=PrometheusError("targets kaputt"),
            tsdb=PrometheusError("tsdb kaputt"),
            runtime=PrometheusError("runtime kaputt"),
        )

        metrics = collect(client)

        assert core_sections(metrics) == {("targets",): 0.0, ("tsdb",): 0.0, ("runtime",): 0.0}
        assert metrics["prometheus_helper_target_info"] == {}
        assert metrics["prometheus_helper_tsdb_head_series"] == {}
        assert metrics["prometheus_helper_runtime_goroutines"] == {}
        assert metrics["prometheus_helper_runtime_start_time_seconds"] == {}
        assert metrics["prometheus_helper_runtime_storage_retention_seconds"] == {}
        err = capsys.readouterr().err
        assert "'targets'" in err and "'tsdb'" in err and "'runtime'" in err

    def test_partial_query_error_marks_targets_failed_but_keeps_targets(self):
        client = healthy_client()
        client.query_result = PrometheusError("query kaputt")

        metrics = collect(client)

        assert metrics["prometheus_helper_scrape_success"][("targets",)] == 0.0
        assert metrics["prometheus_helper_scrape_success"][("tsdb",)] == 1.0
        assert set(metrics["prometheus_helper_target_info"]) == {("node", "h1", "scrape"), ("node", "h2", "scrape")}
        assert metrics["prometheus_helper_target_metric_count"] == {}

    def test_unexpected_exception_marks_section_failed_instead_of_aborting(self, capsys):
        client = healthy_client()
        # Ungueltige Struktur: targets ist keine Liste von Objekten
        client.targets = ["kein-objekt"]

        metrics = collect(client)

        assert core_sections(metrics) == {("targets",): 0.0, ("tsdb",): 1.0, ("runtime",): 1.0}
        assert metrics["prometheus_helper_target_info"] == {}
        assert "Unerwarteter Fehler" in capsys.readouterr().err

    def test_key_labels_become_metric_labels(self):
        client = FakeClient(
            targets=[{"labels": {"job": "node", "instance": "h1", "cluster": "c1"}, "health": "up"}],
            query_result=[
                {"metric": {"__name__": "up", "job": "node", "instance": "h1", "cluster": "c2"}, "value": [0, "0"]},
            ],
        )

        metrics = collect(client, key_labels=("cluster",))

        assert metrics["prometheus_helper_target_info"] == {
            ("node", "h1", "c1", "scrape"): 1.0,
            ("node", "h1", "c2", "remote_write"): 1.0,
        }
        assert metrics["prometheus_helper_target_up"] == {("node", "h1", "c1"): 1.0, ("node", "h1", "c2"): 0.0}

    def test_duplicate_scrape_targets_are_exported_once(self, capsys):
        client = FakeClient(
            targets=[
                {"labels": {"job": "pods", "instance": "pod-a", "port": "8080"}, "health": "up"},
                {"labels": {"job": "pods", "instance": "pod-a", "port": "9090"}, "health": "down"},
            ],
        )
        collector = PrometheusHelperCollector(client)

        families = {f.name: f.samples for f in collector.collect()}

        assert len(families["prometheus_helper_target_info"]) == 1
        assert len(families["prometheus_helper_target_up"]) == 1
        assert len(families["prometheus_helper_target_label_count"]) == 1
        assert "--key-label" in capsys.readouterr().err

    def test_describe_does_not_query(self):
        client = healthy_client()
        assert PrometheusHelperCollector(client).describe() == []
        assert target_queries(client) == []

    def test_concurrent_collects_are_serialized(self):
        client = healthy_client()
        active = 0
        max_active = 0
        counter_lock = threading.Lock()
        original = client.active_targets

        def slow_active_targets():
            nonlocal active, max_active
            with counter_lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.05)
            with counter_lock:
                active -= 1
            return original()

        client.active_targets = slow_active_targets
        collector = PrometheusHelperCollector(client)
        threads = [threading.Thread(target=lambda: list(collector.collect())) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)

        assert max_active == 1
        assert len(target_queries(client)) == 4


class TestCachingCollector:
    def test_before_first_refresh_reports_start_time(self):
        client = healthy_client()
        before = time.time()
        cached = CachingCollector(PrometheusHelperCollector(client), interval=30)

        metrics = collect(None, collector=cached)

        # Startzeitpunkt statt fehlendem Wert, damit time() - Wert auch ohne ersten Refresh waechst
        assert list(metrics) == ["prometheus_helper_last_refresh_timestamp_seconds"]
        assert before <= metrics["prometheus_helper_last_refresh_timestamp_seconds"][()] <= time.time()
        assert target_queries(client) == []

    def test_serves_snapshot_without_new_queries(self):
        client = healthy_client()
        cached = CachingCollector(PrometheusHelperCollector(client), interval=30)
        cached.refresh()

        first = collect(None, collector=cached)
        second = collect(None, collector=cached)

        assert len(target_queries(client)) == 1
        assert first == second
        assert first["prometheus_helper_scrape_success"][("targets",)] == 1.0
        assert first["prometheus_helper_last_refresh_timestamp_seconds"][()] > 0

    def test_failed_refresh_keeps_previous_snapshot(self, capsys):
        cached = CachingCollector(PrometheusHelperCollector(healthy_client()), interval=30)
        cached.refresh()
        before = collect(None, collector=cached)

        def broken():
            raise RuntimeError("kaputt")

        cached.inner.collect = broken
        cached.refresh()

        assert collect(None, collector=cached) == before
        assert "kaputt" in capsys.readouterr().err

    def test_background_thread_refreshes_and_stops(self):
        client = healthy_client()
        cached = CachingCollector(PrometheusHelperCollector(client), interval=0.01)

        thread = cached.start()
        try:
            for _ in range(200):
                if len(target_queries(client)) >= 2:
                    break
                thread.join(0.01)
        finally:
            cached.stop()
            thread.join(1)

        assert len(target_queries(client)) >= 2
        assert not thread.is_alive()


class TestExtendedMetrics:
    def test_new_sections_and_metrics(self):
        client = healthy_client()
        client.rule_groups = [
            {"name": "g", "interval": 10, "evaluationTime": 20, "rules": [{"name": "r", "health": "err"}]}
        ]
        client.alert_list = [{"labels": {"alertname": "A"}, "state": "firing"}]
        client.managers = {"activeAlertmanagers": [{}], "droppedAlertmanagers": []}
        client.build = {"version": "3.0.0"}
        client.replay = {"current": 5, "max": 10}
        client.dropped = [{"discoveredLabels": {"job": "x"}}]
        client.config = "scrape_configs:\n- job_name: node\n  sample_limit: 100\n"
        client.targets[0]["scrapePool"] = "node"
        client.targets[0]["scrapeInterval"] = "30s"
        client.targets[0]["lastScrape"] = "2026-01-01T00:00:00Z"

        metrics = collect(client)

        sections = {k[0] for k in metrics["prometheus_helper_scrape_success"]}
        assert {"config", "dropped_targets", "rules", "alerts", "self", "build"} <= sections
        assert metrics["prometheus_helper_rules_failing"] == {(): 1}
        assert metrics["prometheus_helper_rule_groups_slow"] == {(): 1}
        assert metrics["prometheus_helper_alerts"] == {("firing",): 1, ("pending",): 0}
        assert metrics["prometheus_helper_alertmanagers"] == {("active",): 1, ("dropped",): 0}
        assert metrics["prometheus_helper_dropped_targets"] == {("x",): 1}
        assert metrics["prometheus_helper_server_info"] == {("3.0.0",): 1}
        assert metrics["prometheus_helper_wal_replay_progress"] == {(): 0.5}
        assert metrics["prometheus_helper_target_sample_limit_ratio"][("node", "h1")] == pytest.approx(0.8)
        assert metrics["prometheus_helper_target_scrape_interval_seconds"][("node", "h1")] == 30
        assert metrics["prometheus_helper_target_last_scrape_age_seconds"][("node", "h1")] > 0

    def test_failed_new_sections_do_not_abort(self, capsys):
        client = healthy_client()
        client.rule_groups = PrometheusError("rules kaputt")
        client.config = PrometheusError("config kaputt")

        metrics = collect(client)

        success = metrics["prometheus_helper_scrape_success"]
        assert success[("rules",)] == 0.0 and success[("config",)] == 0.0
        assert metrics["prometheus_helper_rules_failing"] == {(): 0}
        assert "prometheus_helper_target_sample_limit_ratio" not in metrics or not metrics[
            "prometheus_helper_target_sample_limit_ratio"
        ]


def test_http_server_serves_llms_txt_and_metrics():
    registry = CollectorRegistry()
    Gauge("prometheus_helper_test", "Testwert", registry=registry).set(1)
    llms_txt = LLMS_TXT_PATH.read_bytes()
    httpd = start_server(0, "127.0.0.1", make_app(llms_txt, registry))
    base = f"http://127.0.0.1:{httpd.server_port}"
    try:
        with urlopen(f"{base}/llms.txt", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers["Content-Type"] == "text/plain; charset=utf-8"
            body = resp.read()
        assert body == llms_txt
        assert body.startswith(b"# Prometheus Helper\n")

        with urlopen(f"{base}/metrics", timeout=5) as resp:
            assert resp.status == 200
            assert b"prometheus_helper_test 1.0" in resp.read()
    finally:
        httpd.shutdown()
        httpd.server_close()
