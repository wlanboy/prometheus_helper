"""Bewertet die abgefragten Werte, ohne selbst etwas auszugeben."""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from datetime import datetime

from models import (
    SOURCE_SCRAPE,
    Condition,
    JobConfig,
    Problems,
    TargetStatus,
    format_duration,
)
from queries import SELF_QUERIES

DEFAULT_CONSPICUOUS_FACTOR = 2.0
# Ab diesem Anteil des sample_limit warnt das Tool
LIMIT_WARN_RATIO = 0.9
STORAGE_WARN_RATIO = 0.9
REMOTE_WRITE_LAG_WARN_SECONDS = 300.0


def conspicuous_threshold(values: list[int], factor: float) -> float | None:
    # Median statt Mittelwert: einzelne Ausreisser verschieben die Schwelle nicht
    return statistics.median(values) * factor if values else None


@dataclass(frozen=True)
class MedianThresholds:
    """Ab diesen Werten gilt ein Target als auffaellig, samt der zugrunde liegenden Mediane."""

    metric_median: float | None
    label_median: float | None
    metrics: float | None
    labels: float | None

    @classmethod
    def of(cls, statuses: list[TargetStatus], factor: float) -> MedianThresholds:
        metric_counts = [s.metric_count for s in statuses if s.metric_count is not None]
        label_counts = [s.label_count for s in statuses if s.label_count is not None]
        return cls(
            metric_median=statistics.median(metric_counts) if metric_counts else None,
            label_median=statistics.median(label_counts) if label_counts else None,
            metrics=conspicuous_threshold(metric_counts, factor),
            labels=conspicuous_threshold(label_counts, factor),
        )

    def flags(self, status: TargetStatus) -> list[str]:
        return status.conspicuous_flags(self.metrics, self.labels)


def failing_targets(statuses: list[TargetStatus]) -> list[TargetStatus]:
    return [s for s in statuses if s.is_failing]


def stale_targets(statuses: list[TargetStatus], now: datetime, key_labels: tuple[str, ...] = ()) -> list[str]:
    return [
        f"{s.display_name(key_labels)}: letzter Scrape vor {format_duration(s.scrape_age(now) or 0)}"
        for s in statuses
        if s.is_stale(now)
    ]


def targets_near_sample_limit(statuses: list[TargetStatus], key_labels: tuple[str, ...] = ()) -> list[str]:
    near_limit = []
    for s in statuses:
        usage = s.sample_limit_usage()
        if usage is not None and usage >= LIMIT_WARN_RATIO:
            near_limit.append(f"{s.display_name(key_labels)}: {usage * 100:.0f} % des sample_limit ({s.sample_limit})")
    return near_limit


def unfiltered_jobs(statuses: list[TargetStatus], jobs: dict[str, JobConfig], factor: float) -> list[str]:
    """Jobs mit auffaelligen Targets, die keine metric_relabel_configs haben."""
    thresholds = MedianThresholds.of(statuses, factor)
    hot_jobs = {s.scrape_pool or s.job for s in statuses if s.source == SOURCE_SCRAPE and thresholds.flags(s)}
    return sorted(name for name in hot_jobs if name in jobs and not jobs[name].has_metric_relabel)


def self_problems(values: dict[str, float | None]) -> Problems:
    problems: Problems = {
        Condition.STORAGE: [],
        Condition.REMOTE_WRITE: [],
        Condition.ALERTMANAGER: [],
        Condition.LIMITS: [],
    }

    def positive(key: str) -> float | None:
        value = values.get(key)
        return value if value is not None and value > 0.001 else None

    used = values.get("storage_used_ratio")
    if used is not None and used >= STORAGE_WARN_RATIO:
        problems[Condition.STORAGE].append(f"Retention-Limit zu {used * 100:.0f} % belegt")
    for key, text in (("compactions_failed_1d", "Compactions"), ("reloads_failed_1d", "Block-Reloads")):
        if (value := positive(key)) is not None:
            problems[Condition.STORAGE].append(f"{value:.0f} fehlgeschlagene {text} in 24h")
    for key, text in (
        ("remote_write_failed_rate", "fehlgeschlagene"),
        ("remote_write_dropped_rate", "verworfene"),
    ):
        if (value := positive(key)) is not None:
            problems[Condition.REMOTE_WRITE].append(f"{value:.2f} {text} Samples/s")
    lag = values.get("remote_write_lag_seconds")
    if lag is not None and lag > REMOTE_WRITE_LAG_WARN_SECONDS:
        problems[Condition.REMOTE_WRITE].append(f"Rueckstand {format_duration(lag)}")
    if (value := positive("notifications_dropped_rate")) is not None:
        problems[Condition.ALERTMANAGER].append(f"{value:.2f} verworfene Benachrichtigungen/s")
    if (value := positive("notifications_errors_1h")) is not None:
        problems[Condition.ALERTMANAGER].append(f"{value:.0f} Sendefehler in 1h")
    for query in SELF_QUERIES:
        if query.key.startswith("limit_exceeded_") and (value := positive(query.key)) is not None:
            problems[Condition.LIMITS].append(f"{query.label}: {value:.0f}x")
    return problems
