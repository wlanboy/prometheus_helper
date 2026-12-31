"""Fragt die Prometheus-API ab und uebersetzt die Antworten in Datenklassen."""

from __future__ import annotations

import math
import re
import sys
from typing import Any

import yaml

from client import PrometheusClient, PrometheusError
from models import (
    SOURCE_REMOTE_WRITE,
    SOURCE_SCRAPE,
    AlertsStatus,
    Health,
    JobConfig,
    RuleGroupStatus,
    RuntimeStatus,
    ServerStatus,
    TargetKey,
    TargetStatus,
    TsdbStatus,
    TsdbTopEntry,
    parse_duration_to_seconds,
)
from queries import SELF_QUERIES

DEFAULT_TOP_N = 5


IGNORED_ALERTS = frozenset({"Watchdog", "InfoInhibitor"})


def _describe_duplicates(keys: set[TargetKey], key_labels: tuple[str, ...]) -> tuple[str, str]:
    """Liefert die Bestandteile des Keys und ein Beispiel fuer die Warnung zu doppelten Keys."""
    example = min(keys)
    return "/".join(("job", "instance", *key_labels)), "/".join((example.job, example.instance, *example.extra))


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
        key_desc, example = _describe_duplicates(keys, key_labels)
        print(
            f"Warnung: {len(keys)} Target(s) mit mehreren Serien je {key_desc}, nur ein Wert wird verwendet "
            f"(z.B. {example} bei "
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
                health=Health(target.get("health", "unknown")),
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
        key_desc, example = _describe_duplicates(duplicates, key_labels)
        print(
            f"Warnung: {len(duplicates)} Target(s) aus /api/v1/targets mit gleichem {key_desc}, "
            f"die Scrape-Werte sind nicht eindeutig zuzuordnen "
            f"(z.B. {example}). "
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
                health=Health.NOT_AVAILABLE if up_value is None else (Health.UP if up_value == 1 else Health.DOWN),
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


def is_zero_size(value: str) -> bool:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*[A-Za-z]*\s*", value)
    return bool(match) and float(match.group(1)) == 0


def collect_server_status(client: PrometheusClient) -> ServerStatus:
    version = client.build_info().get("version")
    retention_time = retention_size = None
    try:
        flags = client.flags()
        retention_time = flags.get("storage.tsdb.retention.time") or None
        retention_size = flags.get("storage.tsdb.retention.size") or None
        # 0B heisst: kein Groessenlimit
        if retention_size and is_zero_size(retention_size):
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
    return ServerStatus(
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
