"""Textausgabe der Ergebnisse auf der Kommandozeile."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from checks import (
    DEFAULT_CONSPICUOUS_FACTOR,
    LIMIT_WARN_RATIO,
    MedianThresholds,
    failing_targets,
    self_problems,
    stale_targets,
    targets_near_sample_limit,
    unfiltered_jobs,
)
from client import PrometheusClient, PrometheusError
from collect import (
    DEFAULT_TOP_N,
    collect_label_cardinality,
    collect_runtime_status,
    collect_tsdb_status,
)
from models import (
    SOURCE_REMOTE_WRITE,
    STALE_FACTOR,
    AlertsStatus,
    Condition,
    JobConfig,
    Problems,
    RuleGroupStatus,
    RuntimeStatus,
    ServerStatus,
    TargetStatus,
    TsdbStatus,
    TsdbTopEntry,
    ValueKind,
    format_bytes,
    format_duration,
)
from queries import SELF_QUERIES

# So viele Labels nennt --deep je Metrik
CARDINALITY_TOP_LABELS = 3


def or_na(value: object) -> str:
    return str(value) if value is not None else "n/a"


def _target_columns(
    key_labels: tuple[str, ...], thresholds: MedianThresholds
) -> tuple[tuple[str, Callable[[TargetStatus], str]], ...]:
    """Spalten der Target-Tabelle als (Ueberschrift, Zellwert)."""
    return (
        ("TARGET", lambda s: s.display_name(key_labels)),
        ("QUELLE", lambda s: s.source),
        ("HEALTH", lambda s: s.health),
        ("METRIKEN", lambda s: or_na(s.metric_count)),
        ("GESPEICHERT", lambda s: or_na(s.metric_count_post_relabel)),
        ("LABELS", lambda s: or_na(s.label_count)),
        ("LABELS_ROH", lambda s: or_na(s.discovered_label_count)),
        ("RELABEL_ENTF", lambda s: or_na(s.relabel_dropped_labels)),
        ("DAUER(s)", lambda s: f"{s.scrape_duration:.3f}" if s.scrape_duration is not None else "n/a"),
        ("NEUE_SERIEN", lambda s: or_na(s.series_added)),
        ("AUFFAELLIG", lambda s: ", ".join(thresholds.flags(s))),
    )


def _print_thresholds(thresholds: MedianThresholds, factor: float) -> None:
    if thresholds.metrics is not None:
        print(
            f"Metrikanzahl je Target: Median {thresholds.metric_median:.1f}, "
            f"auffaellig ab > {thresholds.metrics:.1f} ({factor:g}x Median)"
        )
    if thresholds.labels is not None:
        print(
            f"Labelanzahl je Target (nur gescrapte Targets): Median {thresholds.label_median:.1f}, "
            f"auffaellig ab > {thresholds.labels:.1f} ({factor:g}x Median)"
        )


def _print_table(statuses: list[TargetStatus], columns: tuple[tuple[str, Callable[[TargetStatus], str]], ...]) -> None:
    ordered = sorted(statuses, key=lambda s: -1 if s.metric_count is None else s.metric_count, reverse=True)
    headers = [header for header, _ in columns]
    rows = [[cell(s) for _, cell in columns] for s in ordered]
    widths = [max(len(header), *(len(row[i]) for row in rows)) for i, header in enumerate(headers)]
    header_line = "  ".join(h.ljust(w) for h, w in zip(headers, widths))
    print(header_line)
    print("-" * len(header_line))
    for row in rows:
        print("  ".join(c.ljust(w) for c, w in zip(row, widths)))


def _print_failing(failing: list[TargetStatus], key_labels: tuple[str, ...]) -> None:
    if not failing:
        return
    print()
    print(f"Targets mit Scrape-Fehler ({len(failing)}):")
    for s in failing:
        print(f"  {s.display_name(key_labels)}: {s.last_error or '(up == 0, kein Fehlertext verfuegbar)'}")


def print_report(
    statuses: list[TargetStatus],
    factor: float = DEFAULT_CONSPICUOUS_FACTOR,
    key_labels: tuple[str, ...] = (),
) -> int:
    """Gibt die Target-Tabelle aus und liefert die Anzahl auffaelliger Targets."""
    if not statuses:
        print("Keine aktiven Targets gefunden.")
        return 0

    thresholds = MedianThresholds.of(statuses, factor)
    remote_count = sum(1 for s in statuses if s.source == SOURCE_REMOTE_WRITE)
    print(f"Targets: {len(statuses)} (davon {remote_count} per Remote-Write)")
    _print_thresholds(thresholds, factor)
    print()
    _print_table(statuses, _target_columns(key_labels, thresholds))

    conspicuous = sum(1 for s in statuses if thresholds.flags(s))
    print()
    if conspicuous:
        print(f"{conspicuous} Target(s) auffaellig (Metriken und/oder Labels > {factor:g}x Median).")
    else:
        print("Keine auffaelligen Targets gefunden.")

    _print_failing(failing_targets(statuses), key_labels)
    return conspicuous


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
        print(
            f"  Serien: {or_na(tsdb.num_series)}  Label-Paare: {or_na(tsdb.num_label_pairs)}  "
            f"Chunks: {or_na(tsdb.chunk_count)}"
        )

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


def _print_stale(stale: list[str]) -> None:
    if not stale:
        print("  Keine veralteten Targets.")
        return
    print(f"  Veraltete Targets (letzter Scrape > {STALE_FACTOR:g}x Intervall) ({len(stale)}):")
    for line in stale:
        print(f"    {line}")


def _print_near_limit(near_limit: list[str], config_available: bool) -> None:
    if near_limit:
        print(f"  Targets nahe am sample_limit (>= {LIMIT_WARN_RATIO * 100:.0f} %) ({len(near_limit)}):")
        for line in near_limit:
            print(f"    {line}")
    elif not config_available:
        print("  sample_limit nicht pruefbar (Konfiguration nicht abrufbar).")
    else:
        print("  Kein Target nahe am sample_limit.")


def _print_dropped(dropped: dict[str, int] | None) -> None:
    if dropped is None:
        print("  Verworfene Targets nicht verfuegbar.")
    elif dropped:
        top = ", ".join(f"{job}: {count}" for job, count in sorted(dropped.items(), key=lambda i: -i[1])[:10])
        print(f"  Verworfene Targets (Relabeling): {sum(dropped.values())} ({top})")
        print("    Pruefen, ob die Regeln in relabel_configs nur gewollte Targets entfernen.")
    else:
        print("  Keine verworfenen Targets.")


def _print_unfiltered(unfiltered: list[str], jobs: dict[str, JobConfig]) -> None:
    if not unfiltered:
        return
    print(f"  Auffaellige Jobs ohne metric_relabel_configs: {', '.join(unfiltered)}")
    no_limit = [name for name in unfiltered if jobs[name].sample_limit is None]
    if no_limit:
        print(f"    Davon ohne sample_limit: {', '.join(no_limit)}")


def print_target_checks(
    statuses: list[TargetStatus],
    dropped: dict[str, int] | None,
    jobs: dict[str, JobConfig] | None,
    factor: float = DEFAULT_CONSPICUOUS_FACTOR,
    key_labels: tuple[str, ...] = (),
    now: datetime | None = None,
) -> Problems:
    """Gibt Scrape-Alter, Limits, verworfene Targets und fehlende metric_relabel_configs aus."""
    stale = stale_targets(statuses, now or datetime.now(UTC), key_labels)
    near_limit = targets_near_sample_limit(statuses, key_labels)

    print()
    print("Scrape-Pruefungen:")
    _print_stale(stale)
    _print_near_limit(near_limit, config_available=jobs is not None)
    _print_dropped(dropped)
    if jobs is not None:
        _print_unfiltered(unfiltered_jobs(statuses, jobs, factor), jobs)
    return {Condition.STALE: stale, Condition.LIMITS: near_limit}


def print_alerts_report(alerts: AlertsStatus, rules: list[RuleGroupStatus] | None) -> Problems:
    problems: Problems = {Condition.ALERTS: [], Condition.ALERTMANAGER: []}
    print()
    print("Alerts:")
    if alerts.firing:
        print(f"  Feuernd ({len(alerts.firing)}): {', '.join(sorted(alerts.firing))}")
        problems[Condition.ALERTS].extend(alerts.firing)
    else:
        print("  Keine feuernden Alerts (Watchdog ausgenommen).")
    print(f"  Pending: {alerts.pending}")
    if alerts.active_alertmanagers is not None:
        print(f"  Alertmanager: {alerts.active_alertmanagers} aktiv, {alerts.dropped_alertmanagers} verworfen")
        alerting_rules = sum(g.alerting_rule_count for g in rules or [])
        if alerts.active_alertmanagers == 0 and alerting_rules:
            problems[Condition.ALERTMANAGER].append(f"{alerting_rules} Alert-Regeln, aber kein aktiver Alertmanager")
    return problems


def print_rules_report(groups: list[RuleGroupStatus]) -> Problems:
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
    return {Condition.RULES: [*failing, *(f"Gruppe {g.name} zu langsam" for g in slow)]}


def print_server_report(server: ServerStatus) -> None:
    print()
    print("Prometheus-Server:")
    print(f"  Version: {server.version or 'n/a'}")
    print(f"  Retention: Zeit {server.retention_time or 'n/a'}, Groesse {server.retention_size or 'nicht begrenzt'}")
    if server.wal_replay_current is not None and server.wal_replay_max is not None:
        if server.wal_replay_current < server.wal_replay_max:
            print(f"  WAL-Replay laeuft: Segment {server.wal_replay_current} von {server.wal_replay_max}")
        else:
            print("  WAL-Replay abgeschlossen.")


def format_self_value(value: float, kind: ValueKind) -> str:
    if kind == ValueKind.BYTES:
        return format_bytes(value)
    if kind == ValueKind.RATIO:
        return f"{value * 100:.1f} %"
    if kind == ValueKind.RATE:
        return f"{value:.2f}/s"
    if kind == ValueKind.SECONDS:
        return format_duration(value)
    return f"{value:+.0f}" if abs(value) >= 0.5 else "0"


def print_self_report(values: dict[str, float | None]) -> Problems:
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


def print_label_cardinality(client: PrometheusClient, names: list[str]) -> None:
    print()
    print("Label-Cardinality der Top-Metriken (--deep):")
    try:
        result = collect_label_cardinality(client, names)
    except PrometheusError as exc:
        print(f"  nicht verfuegbar: {exc}")
        return
    for name, (ranked, truncated) in result.items():
        detail = ", ".join(f"{label}={count}" for label, count in ranked[:CARDINALITY_TOP_LABELS]) or "keine Labels"
        print(f"  {name}: {detail}{' (Serienlimit erreicht, unvollstaendig)' if truncated else ''}")
