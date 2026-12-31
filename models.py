"""Datenklassen, Aufzaehlungen und die Umrechnung von Zeiten und Groessen."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import NamedTuple


class TargetKey(NamedTuple):
    job: str
    instance: str
    # Werte der per --key-label zusaetzlich unterschiedenen Labels, in Reihenfolge von key_labels
    extra: tuple[str, ...] = ()


SOURCE_SCRAPE = "scrape"
SOURCE_REMOTE_WRITE = "remote_write"


class Health(StrEnum):
    UP = "up"
    DOWN = "down"
    # Target noch nicht gescrapt (z.B. direkt nach einem Reload)
    UNKNOWN = "unknown"
    # Remote-Write-Target ohne up-Serie
    NOT_AVAILABLE = "n/a"

    @classmethod
    def _missing_(cls, value: object) -> Health:
        return cls.UNKNOWN


class Condition(StrEnum):
    """Bedingungen fuer --fail-on."""

    DOWN = "down"
    CONSPICUOUS = "conspicuous"
    RELOAD = "reload"
    STALE = "stale"
    RULES = "rules"
    ALERTS = "alerts"
    ALERTMANAGER = "alertmanager"
    STORAGE = "storage"
    REMOTE_WRITE = "remote-write"
    LIMITS = "limits"


# Je Bedingung die Meldungen, die sie ausloesen
Problems = dict[Condition, list[str]]


# Ein Target gilt als veraltet, wenn der letzte Scrape laenger als das 3-fache Intervall zurueckliegt
STALE_FACTOR = 3.0


_DURATION_RE = re.compile(r"(\d+)(ms|s|m|h|d|w|y)")
_DURATION_UNIT_SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}


def parse_duration_to_seconds(value: str) -> float | None:
    matches = _DURATION_RE.findall(value or "")
    if not matches:
        return None
    return sum(int(amount) * _DURATION_UNIT_SECONDS[unit] for amount, unit in matches)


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


@dataclass
class TargetStatus:
    job: str
    instance: str
    source: str
    health: Health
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
    def is_failing(self) -> bool:
        return bool(self.last_error) or self.health == Health.DOWN

    @property
    def up_value(self) -> float | None:
        """1 fuer up, 0 fuer down. Ohne bekannten Zustand None, ein Wert 0 wuerde faelschlich "down" melden."""
        if self.health in (Health.NOT_AVAILABLE, Health.UNKNOWN):
            return None
        return 1.0 if self.health == Health.UP else 0.0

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
class ServerStatus:
    """Version, Retention und WAL-Replay des Prometheus-Servers."""

    version: str | None
    retention_time: str | None
    retention_size: str | None
    wal_replay_current: int | None
    wal_replay_max: int | None


class ValueKind(StrEnum):
    """Bestimmt, wie der Wert einer Eigenmetrik ausgegeben wird."""

    COUNT = "count"
    RATE = "rate"
    BYTES = "bytes"
    SECONDS = "seconds"
    RATIO = "ratio"


@dataclass(frozen=True)
class SelfQuery:
    key: str
    label: str
    promql: str
    kind: ValueKind
