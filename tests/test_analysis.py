from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from conftest import FakeClient

import main
from checks import self_problems
from cli import EXIT_FAIL_ON, triggered_conditions
from client import PrometheusError
from collect import (
    apply_sample_limits,
    collect_alerts,
    collect_dropped_targets,
    collect_label_cardinality,
    collect_rules,
    collect_scrape_config,
    collect_self_metrics,
    collect_server_status,
)
from models import Condition, RuleGroupStatus, TargetStatus, parse_duration_to_seconds
from queries import SELF_QUERIES
from report import print_target_checks

NOW = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


def make_target(**overrides) -> TargetStatus:
    values = {
        "job": "job",
        "instance": "i",
        "source": "scrape",
        "health": "up",
        "label_count": 5,
        "discovered_label_count": 8,
        "metric_count": 100,
        "metric_count_post_relabel": 100,
        "scrape_duration": 0.1,
        "series_added": 0,
        "last_error": "",
        "scrape_pool": "job",
        "scrape_interval": 30.0,
        "last_scrape": (NOW - timedelta(seconds=10)).isoformat(),
    }
    values.update(overrides)
    return TargetStatus(**values)


class TestStale:
    def test_fresh(self):
        assert not make_target().is_stale(NOW)

    def test_stale_after_three_intervals(self):
        old = (NOW - timedelta(seconds=100)).isoformat()
        assert make_target(last_scrape=old).is_stale(NOW)

    def test_unknown_interval_or_never_scraped(self):
        old = (NOW - timedelta(days=1)).isoformat()
        assert not make_target(last_scrape=old, scrape_interval=None).is_stale(NOW)
        assert not make_target(last_scrape="0001-01-01T00:00:00Z").is_stale(NOW)


class TestSampleLimit:
    def test_usage_uses_post_relabel_count(self):
        t = make_target(metric_count=1000, metric_count_post_relabel=90, sample_limit=100)
        assert t.sample_limit_usage() == pytest.approx(0.9)

    def test_no_limit(self):
        assert make_target().sample_limit_usage() is None


CONFIG = """
global:
  scrape_interval: 1m
scrape_configs:
- job_name: a
  sample_limit: 500
  metric_relabel_configs:
  - action: drop
- job_name: b
  sample_limit: 0
"""


class TestScrapeConfig:
    def test_parses_jobs(self):
        jobs = collect_scrape_config(FakeClient(config=CONFIG))
        assert jobs["a"].sample_limit == 500 and jobs["a"].has_metric_relabel
        assert jobs["b"].sample_limit is None and not jobs["b"].has_metric_relabel

    def test_invalid_yaml(self):
        with pytest.raises(PrometheusError):
            collect_scrape_config(FakeClient(config="a: [1"))

    def test_apply_limits(self):
        statuses = [make_target(scrape_pool="a"), make_target(scrape_pool="zz")]
        apply_sample_limits(statuses, collect_scrape_config(FakeClient(config=CONFIG)))
        assert [s.sample_limit for s in statuses] == [500, None]


def test_collect_dropped_targets_counts_by_job():
    client = FakeClient(dropped=[{"discoveredLabels": {"job": "x"}}, {"discoveredLabels": {"job": "x"}}, {}])
    assert collect_dropped_targets(client) == {"x": 2, "unknown": 1}


class TestRules:
    def test_failing_and_slow(self):
        client = FakeClient(
            rule_groups=[
                {
                    "name": "g",
                    "interval": 10,
                    "evaluationTime": 12,
                    "rules": [
                        {"name": "r1", "health": "ok", "type": "alerting"},
                        {"name": "r2", "health": "err", "lastError": "boom", "type": "recording"},
                    ],
                }
            ]
        )
        (group,) = collect_rules(client)
        assert group.failing == ["g/r2: boom"]
        assert group.is_slow and group.alerting_rule_count == 1 and group.rule_count == 2

    def test_not_slow_without_data(self):
        assert not RuleGroupStatus("g", None, None, 0, 0).is_slow


class TestAlerts:
    def test_ignores_watchdog_and_counts_states(self):
        client = FakeClient(
            alert_list=[
                {"labels": {"alertname": "Watchdog"}, "state": "firing"},
                {"labels": {"alertname": "Down", "severity": "critical"}, "state": "firing"},
                {"labels": {"alertname": "Soon"}, "state": "pending"},
            ],
            managers={"activeAlertmanagers": [{}], "droppedAlertmanagers": []},
        )
        alerts = collect_alerts(client)
        assert alerts.firing == ["Down (critical)"]
        assert alerts.pending == 1 and alerts.active_alertmanagers == 1

    def test_alertmanager_error_is_tolerated(self):
        client = FakeClient(managers=PrometheusError("x"))
        assert collect_alerts(client).active_alertmanagers is None


def test_collect_server_status_tolerates_missing_parts():
    client = FakeClient(
        build={"version": "3.0.0"},
        flag_values={"storage.tsdb.retention.size": "10GB", "storage.tsdb.retention.time": ""},
        replay=PrometheusError("503"),
    )
    build = collect_server_status(client)
    assert build.version == "3.0.0" and build.retention_size == "10GB" and build.retention_time is None
    assert build.wal_replay_current is None


class TestSelfMetrics:
    def test_values_missing_and_errors(self):
        client = FakeClient(query_result=[{"metric": {}, "value": [0, "42"]}])
        values = collect_self_metrics(client)
        assert set(values.values()) == {42.0}

    def test_nan_and_empty_are_none(self):
        assert set(collect_self_metrics(FakeClient(query_result=[{"metric": {}, "value": [0, "NaN"]}])).values()) == {None}
        assert set(collect_self_metrics(FakeClient(query_result=[])).values()) == {None}

    def test_errors_collected_and_continue(self):
        errors: list[PrometheusError] = []
        collect_self_metrics(FakeClient(query_result=PrometheusError("x")), errors)
        assert len(errors) == len(SELF_QUERIES)

    def test_problems(self):
        problems = self_problems(
            {
                "storage_used_ratio": 0.95,
                "compactions_failed_1d": 1.0,
                "remote_write_failed_rate": 0.5,
                "remote_write_lag_seconds": 600.0,
                "notifications_errors_1h": 2.0,
                "limit_exceeded_sample_1h": 3.0,
            }
        )
        assert len(problems[Condition.STORAGE]) == 2
        assert len(problems[Condition.REMOTE_WRITE]) == 2
        assert len(problems[Condition.ALERTMANAGER]) == 1
        assert problems[Condition.LIMITS] == ["sample_limit ueberschritten (1h): 3x"]

    def test_no_problems_without_data(self):
        assert not any(self_problems({}).values())


def test_label_cardinality_ranks_labels():
    client = FakeClient(
        series_list=[{"__name__": "m", "a": str(i), "b": "x"} for i in range(5)]
    )
    ((ranked, truncated),) = collect_label_cardinality(client, ["m"], limit=100).values()
    assert ranked == [("a", 5), ("b", 1)] and not truncated
    assert collect_label_cardinality(client, ["m"], limit=5)["m"][1]
    assert collect_label_cardinality(client, ["bad name{"]) == {}


def test_parse_duration():
    assert parse_duration_to_seconds("1h30m") == 5400


class TestPrintTargetChecks:
    def test_reports_problems(self, capsys):
        old = (NOW - timedelta(hours=1)).isoformat()
        statuses = [make_target(instance="old", last_scrape=old), make_target(instance="full", sample_limit=100)]
        problems = print_target_checks(statuses, {"j": 3}, {}, now=NOW)
        out = capsys.readouterr().out
        assert len(problems[Condition.STALE]) == 1 and len(problems[Condition.LIMITS]) == 1
        assert "Verworfene Targets (Relabeling): 3" in out

    def test_hot_job_without_metric_relabel(self, capsys):
        statuses = [make_target(instance=str(i), metric_count=10) for i in range(4)]
        statuses.append(make_target(instance="big", metric_count=1000))
        jobs = collect_scrape_config(FakeClient(config=CONFIG))
        jobs["job"] = jobs["b"]
        print_target_checks(statuses, {}, jobs, now=NOW)
        out = capsys.readouterr().out
        assert "ohne metric_relabel_configs: job" in out and "ohne sample_limit: job" in out

    def test_unavailable_sources(self, capsys):
        print_target_checks([make_target()], None, None, now=NOW)
        out = capsys.readouterr().out
        assert "nicht pruefbar" in out and "Verworfene Targets nicht verfuegbar" in out


def test_triggered_with_new_conditions():
    fail_on = frozenset({Condition.RULES, Condition.STORAGE})
    problems = {Condition.RULES: ["a", "b"], Condition.STORAGE: [], Condition.ALERTS: ["x"]}
    assert triggered_conditions(fail_on, 0, 0, None, problems) == ["rules (2)"]


def test_main_full_run_with_extended_sections(use_main, capsys):
    client = FakeClient(
        targets=[{"labels": {"job": "j", "instance": "i"}, "health": "up", "scrapePool": "j"}],
        query_result=[{"metric": {}, "value": [0, "1"]}],
        rule_groups=[{"name": "g", "rules": [{"name": "r", "health": "err", "lastError": "boom"}]}],
        alert_list=[{"labels": {"alertname": "A"}, "state": "firing"}],
        build={"version": "3.0.0"},
        config=CONFIG,
        series_list=[{"__name__": "m", "a": "1"}],
        tsdb={"seriesCountByMetricName": [{"name": "m", "value": 1}]},
    )
    use_main(client, ["main.py", "--deep", "--fail-on", "rules,alerts"])

    with pytest.raises(SystemExit) as excinfo:
        main.main()

    assert excinfo.value.code == EXIT_FAIL_ON
    captured = capsys.readouterr()
    assert "Fehlgeschlagene Regeln (1)" in captured.out
    assert "Feuernd (1): A" in captured.out
    assert "Label-Cardinality" in captured.out
    assert "rules (1), alerts (1)" in captured.err


def test_zero_retention_size_means_unlimited():
    client = FakeClient(build={"version": "3"}, flag_values={"storage.tsdb.retention.size": "0B"})
    assert collect_server_status(client).retention_size is None
