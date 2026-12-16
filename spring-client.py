"""Analysiert den Prometheus-Endpunkt einer Spring-Boot-Anwendung (/actuator/prometheus) auf Cardinality-Probleme.

Gesucht wird nach zwei typischen Ursachen fuer explodierende Serienzahlen:

- Bucket-Bomben: Histogramme mit sehr vielen Buckets, z.B. durch
  management.metrics.distribution.percentiles-histogram (Micrometer erzeugt dann bis zu 276 Buckets je Serie).
- Label-Bomben: Labels mit vielen oder unbeschraenkten Werten, z.B. uri-Labels mit IDs im Pfad statt
  URI-Template, Session-IDs, UUIDs oder Benutzernamen als Labelwert.
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import requests
import urllib3
from dotenv import find_dotenv, load_dotenv
from prometheus_client.openmetrics.parser import (
    text_string_to_metric_families as parse_openmetrics,
)
from prometheus_client.parser import text_string_to_metric_families

from main import (
    DEFAULT_TIMEOUT,
    DEFAULT_TOP_N,
    EXIT_FAIL_ON,
    positive_float,
    positive_int,
    str_to_bool,
)

DEFAULT_MAX_BUCKETS = 30
DEFAULT_MAX_LABEL_VALUES = 100
DEFAULT_MAX_FAMILY_SERIES = 1000
DEFAULT_MAX_VALUE_LENGTH = 100
DEFAULT_MAX_TOTAL_SERIES = 10000
# Ab so vielen Werten zaehlt ein ID-Label als Cardinality-Problem, darunter nur als Hinweis
ID_LABEL_MIN_VALUES = 10
EXAMPLE_COUNT = 3
# Unter so vielen Beobachtungen sagt die Verteilung auf die Buckets noch nichts aus
MIN_OBSERVATIONS = 20

# Cardinality-Funde treiben die Serienzahl, Hinweise betreffen die Qualitaet der Metriken
CARDINALITY = "cardinality"
HINT = "hint"

# Diese Labels gehoeren zur Struktur von Histogrammen/Summaries und sind keine fachliche Dimension
STRUCTURAL_LABELS = {"le", "quantile"}

# Text-Format 0.0.4 erzwingen: Spring liefert sonst je nach Accept-Header OpenMetrics
ACCEPT_HEADER = "text/plain;version=0.0.4;q=1.0,*/*;q=0.1"
OPENMETRICS_EOF = "# EOF"

# Micrometer legt zu jedem Timer und DistributionSummary eine Gauge <name>_max mit denselben Labels an
MAX_SUFFIX = "_max"
# Micrometer exportiert Timer und DistributionSummary je nach Histogramm-Einstellung als einen dieser Typen
TIMER_TYPES = {"histogram", "summary"}

_ID_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("UUID", re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")),
    ("E-Mail", re.compile(r"[^@\s/]+@[^@\s/]+\.[a-zA-Z]{2,}")),
    ("Hex-ID", re.compile(r"(?<![0-9a-zA-Z])[0-9a-fA-F]{16,}(?![0-9a-zA-Z])")),
    # Zahl als Pfadsegment, z.B. /users/4711 statt /users/{id}
    ("numerisches Pfadsegment", re.compile(r"/\d+(?=/|$|\?)")),
    ("Query-String", re.compile(r"/[^?\s]*\?.+=")),
    # Reine Zahlen ab 6 Stellen sind eher IDs als Statuscodes oder Ports
    ("lange Zahl", re.compile(r"^\d{6,}$")),
)

# Labelnamen, deren Werte pro Benutzer, Anfrage oder Vorgang neu entstehen. client_id fehlt bewusst:
# Kafka-Metriken tragen es immer, mit einem fest konfigurierten Namen wie consumer-app-1
_ID_LABEL_NAME = re.compile(
    r"(^|_)((user|session|request|trace|span|customer|order|account|transaction|correlation)_?id"
    r"|email|e_mail|username|user_name|ip|ip_address|remote_addr)$",
    re.IGNORECASE,
)

BASE_UNITS = {"seconds", "bytes", "ratio", "celsius", "meters", "volts", "amperes", "joules", "grams"}
# Prometheus empfiehlt Basiseinheiten, Micrometer rechnet Timer schon in Sekunden um
NON_BASE_UNITS = {
    "ms": "seconds",
    "millis": "seconds",
    "milliseconds": "seconds",
    "microseconds": "seconds",
    "nanoseconds": "seconds",
    "ns": "seconds",
    "minutes": "seconds",
    "hours": "seconds",
    "kilobytes": "bytes",
    "megabytes": "bytes",
    "gigabytes": "bytes",
    "percent": "ratio",
}
TIME_WORDS = {"latency", "duration", "delay", "elapsed", "time", "pause", "uptime"}


class MetricsError(Exception):
    pass


SeriesKey = tuple[tuple[str, str], ...]


@dataclass
class LabelStats:
    name: str
    values: set[str] = field(default_factory=set)
    # Kategorie -> Beispielwerte, z.B. "UUID" -> ["/orders/3f2a..."]
    suspicious: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    suspicious_counts: Counter[str] = field(default_factory=Counter)
    long_values: int = 0
    # Serien ohne le/quantile, damit ein Histogramm mit Buckets, _count und _sum nur einmal zaehlt
    empty_series: set[SeriesKey] = field(default_factory=set)


@dataclass
class FamilyStats:
    name: str
    type: str
    sample_count: int = 0
    labels: dict[str, LabelStats] = field(default_factory=dict)
    # Kumulierte Bucket-Zaehler je Histogramm-Serie (Labelsatz ohne le): Grenze -> Anzahl
    buckets: dict[SeriesKey, dict[float, float]] = field(default_factory=lambda: defaultdict(dict))
    sums: dict[SeriesKey, float] = field(default_factory=dict)
    counter_series: int = 0
    counter_nonzero: int = 0

    @property
    def histogram_count(self) -> int:
        return len(self.buckets)

    @property
    def max_buckets(self) -> int:
        return max((len(b) for b in self.buckets.values()), default=0)

    @property
    def bucket_samples(self) -> int:
        return sum(len(b) for b in self.buckets.values())


@dataclass
class Finding:
    kind: str
    family: str
    message: str
    category: str = CARDINALITY


@dataclass
class Analysis:
    families: list[FamilyStats]
    findings: list[Finding]

    @property
    def total_samples(self) -> int:
        return sum(f.sample_count for f in self.families)

    def by_category(self, category: str) -> list[Finding]:
        return [f for f in self.findings if f.category == category]


def classify_value(value: str) -> list[str]:
    return [name for name, pattern in _ID_PATTERNS if pattern.search(value)]


def series_key(labels: dict[str, str]) -> SeriesKey:
    return tuple(sorted((k, v) for k, v in labels.items() if k not in STRUCTURAL_LABELS))


def is_openmetrics(text: str) -> bool:
    return text.rstrip().endswith(OPENMETRICS_EOF)


def parse_families(text: str, max_value_length: int = DEFAULT_MAX_VALUE_LENGTH) -> list[FamilyStats]:
    # Gespeicherte Dateien koennen OpenMetrics sein, dort zerlegt der 0.0.4-Parser Counter in zwei Metriken
    parser = parse_openmetrics if is_openmetrics(text) else text_string_to_metric_families
    try:
        parsed = list(parser(text))
    except (ValueError, TypeError, IndexError) as exc:
        raise MetricsError(f"Antwort ist kein gueltiges Prometheus-Textformat: {exc}") from exc

    families: list[FamilyStats] = []
    for family in parsed:
        stats = FamilyStats(name=family.name, type=family.type)
        for sample in family.samples:
            stats.sample_count += 1
            if sample.name.endswith("_bucket") and "le" in sample.labels:
                try:
                    bound = float(sample.labels["le"])
                except ValueError:
                    bound = None
                if bound is not None:
                    stats.buckets[series_key(sample.labels)][bound] = sample.value
            elif sample.name.endswith("_sum") and family.type == "histogram":
                stats.sums[series_key(sample.labels)] = sample.value
            elif family.type == "counter" and not sample.name.endswith("_created"):
                stats.counter_series += 1
                if sample.value != 0:
                    stats.counter_nonzero += 1
            for label, value in sample.labels.items():
                if label in STRUCTURAL_LABELS:
                    continue
                label_stats = stats.labels.setdefault(label, LabelStats(name=label))
                if value == "":
                    label_stats.empty_series.add(series_key(sample.labels))
                if value in label_stats.values:
                    continue
                label_stats.values.add(value)
                if len(value) > max_value_length:
                    label_stats.long_values += 1
                for category in classify_value(value):
                    label_stats.suspicious_counts[category] += 1
                    if len(label_stats.suspicious[category]) < EXAMPLE_COUNT:
                        label_stats.suspicious[category].append(value)
        families.append(stats)
    return families


def label_breakdown(family: FamilyStats) -> str:
    labels = sorted(family.labels.values(), key=lambda label: len(label.values), reverse=True)
    return ", ".join(f"{label.name}={len(label.values)}" for label in labels)


def check_cardinality(
    family: FamilyStats, max_buckets: int, max_label_values: int, max_family_series: int
) -> list[Finding]:
    findings: list[Finding] = []
    if family.max_buckets > max_buckets:
        findings.append(
            Finding(
                "BUCKETS",
                family.name,
                f"{family.max_buckets} Buckets je Histogramm, {family.histogram_count} Histogramm(e) "
                f"= {family.bucket_samples} Bucket-Serien (Grenze {max_buckets}). "
                "percentiles-histogram abschalten oder service-level-objectives/"
                "minimum-/maximum-expected-value setzen",
            )
        )
    if family.sample_count > max_family_series:
        # Die Zahl der Werte je Label zeigt, welche Labels die Serienzahl vervielfachen
        breakdown = label_breakdown(family)
        findings.append(
            Finding(
                "SERIEN",
                family.name,
                f"{family.sample_count} Serien in einer Metrik (Grenze {max_family_series})"
                + (f", Werte je Label: {breakdown}" if breakdown else ""),
            )
        )
    for label in family.labels.values():
        if len(label.values) > max_label_values:
            findings.append(
                Finding(
                    "LABEL",
                    family.name,
                    f"Label '{label.name}' hat {len(label.values)} verschiedene Werte (Grenze {max_label_values})",
                )
            )
        if _ID_LABEL_NAME.search(label.name):
            # Mit wenigen Werten kann das Label auch fest konfiguriert sein, erst viele Werte belegen das Wachstum
            findings.append(
                Finding(
                    "ID-LABEL",
                    family.name,
                    f"Label '{label.name}' enthaelt dem Namen nach IDs ({len(label.values)} Werte bisher), "
                    "die Zahl der Werte waechst mit jedem neuen Nutzer bzw. Vorgang",
                    CARDINALITY if len(label.values) >= ID_LABEL_MIN_VALUES else HINT,
                )
            )
        # Ein einziger Wert ist meist fest konfiguriert (Git-SHA in build_info, Instanz-UUID), erst ein
        # zweiter Wert deutet darauf hin, dass das Label mit jeder Anfrage bzw. jedem Vorgang waechst
        id_category = CARDINALITY if len(label.values) > 1 else HINT
        for category, count in label.suspicious_counts.most_common():
            examples = ", ".join(repr(v) for v in label.suspicious[category])
            findings.append(
                Finding(
                    "ID-WERT",
                    family.name,
                    f"Label '{label.name}': {count} Wert(e) mit {category}, z.B. {examples}",
                    id_category,
                )
            )
        if label.long_values:
            findings.append(
                Finding(
                    "LANGER-WERT",
                    family.name,
                    f"Label '{label.name}': {label.long_values} Wert(e) laenger als die Grenze",
                )
            )
    return findings


def bucket_range_problem(buckets: dict[float, float]) -> str | None:
    """Liefert 'unten' oder 'oben', wenn die Beobachtungen ausserhalb der Bucket-Grenzen liegen."""
    count = buckets.get(math.inf)
    finite = sorted(bound for bound in buckets if bound != math.inf)
    if count is None or count < MIN_OBSERVATIONS or len(finite) < 2:
        return None
    # Mindestens 99 % im kleinsten Bucket: alle hoeheren Grenzen bleiben ungenutzt
    if buckets[finite[0]] >= 0.99 * count:
        return "unten"
    # Mindestens die Haelfte ueber der groessten Grenze: Quantile sind nicht mehr berechenbar
    if count - buckets[finite[-1]] >= 0.5 * count:
        return "oben"
    return None


def check_bucket_ranges(family: FamilyStats) -> list[Finding]:
    evaluated = 0
    affected: dict[str, list[SeriesKey]] = defaultdict(list)
    for key, buckets in family.buckets.items():
        if buckets.get(math.inf, 0) < MIN_OBSERVATIONS:
            continue
        evaluated += 1
        problem = bucket_range_problem(buckets)
        if problem:
            affected[problem].append(key)

    findings: list[Finding] = []
    for problem, keys in affected.items():
        # Einzelne Ausreisser-Serien sind normal, erst die Mehrheit deutet auf falsche Grenzen
        if len(keys) * 2 <= evaluated:
            continue
        buckets = family.buckets[keys[0]]
        finite = sorted(bound for bound in buckets if bound != math.inf)
        count = buckets[math.inf]
        mean = family.sums.get(keys[0])
        mean_text = f", Mittelwert {mean / count:.4g}" if mean is not None else ""
        if problem == "unten":
            detail = f"liegen fast alle Werte unter der kleinsten Grenze {finite[0]:g}{mean_text}"
        else:
            detail = f"liegt mindestens die Haelfte der Werte ueber der groessten Grenze {finite[-1]:g}{mean_text}"
        findings.append(
            Finding(
                "BUCKET-GRENZEN",
                family.name,
                f"Bei {len(keys)} von {evaluated} Histogramm(en) {detail}. "
                "Grenzen passen nicht zum Wertebereich, Einheit pruefen",
                HINT,
            )
        )
    return findings


def check_label_quality(family: FamilyStats) -> list[Finding]:
    findings: list[Finding] = []
    for label in family.labels.values():
        variants: dict[str, set[str]] = defaultdict(set)
        for value in label.values:
            variants[value.lower()].add(value)
        mixed = [sorted(group) for group in variants.values() if len(group) > 1]
        if mixed:
            examples = "; ".join("/".join(group) for group in mixed[:EXAMPLE_COUNT])
            findings.append(
                Finding(
                    "SCHREIBWEISE",
                    family.name,
                    f"Label '{label.name}' hat Werte, die sich nur in Gross-/Kleinschreibung unterscheiden: "
                    f"{examples}. Jede Variante ist eine eigene Serie",
                    HINT,
                )
            )
        if label.empty_series and len(label.values) > 1:
            findings.append(
                Finding(
                    "LEERER-WERT",
                    family.name,
                    f"Label '{label.name}' ist in {len(label.empty_series)} Serie(n) leer, in anderen gesetzt. "
                    "Prometheus behandelt ein leeres Label wie ein fehlendes",
                    HINT,
                )
            )
    return findings


def check_unit(family: FamilyStats) -> list[Finding]:
    parts = set(family.name.lower().split("_"))
    # sorted, damit bei mehreren Einheiten im Namen immer dieselbe gemeldet wird
    for part in sorted(parts & NON_BASE_UNITS.keys()):
        return [
            Finding(
                "EINHEIT",
                family.name,
                f"Einheit '{part}' statt Basiseinheit '{NON_BASE_UNITS[part]}'",
                HINT,
            )
        ]
    if family.type != "info" and parts & TIME_WORDS and not parts & BASE_UNITS:
        return [Finding("EINHEIT", family.name, "Zeitwert ohne Einheit im Namen (z.B. _seconds)", HINT)]
    return []


def check_counter_zero(family: FamilyStats) -> list[Finding]:
    # Einzelne Counter auf 0 sind normal (z.B. tomcat_sessions_rejected), auffaellig ist ein Counter,
    # der fuer mehrere Labelwerte angelegt, aber in keinem erhoeht wird
    if family.counter_series >= 2 and not family.counter_nonzero:
        return [
            Finding(
                "COUNTER-NULL",
                family.name,
                f"Alle {family.counter_series} Serie(n) stehen auf 0. Entweder wird der Counter nie erhoeht "
                "oder die Anwendung laeuft erst kurz",
                HINT,
            )
        ]
    return []


def companion_max_families(families: list[FamilyStats]) -> set[str]:
    """Namen der <name>_max-Gauges, deren Timer bzw. Summary <name> ebenfalls vorhanden ist."""
    # Nur Histogramme und Summaries: der Parser kuerzt Counter um _total, sonst fiele eine eigene Gauge
    # foo_max neben einem Counter foo_total faelschlich unter die Ausnahme
    timers = {family.name for family in families if family.type in TIMER_TYPES}
    return {
        family.name
        for family in families
        if family.name.endswith(MAX_SUFFIX) and family.name.removesuffix(MAX_SUFFIX) in timers
    }


def check_total_series(families: list[FamilyStats], max_total_series: int) -> list[Finding]:
    total = sum(family.sample_count for family in families)
    if total <= max_total_series:
        return []
    return [
        Finding(
            "GESAMT",
            "(alle Metriken)",
            f"{total} Serien am Endpunkt (Grenze {max_total_series}). Die Ranglisten zeigen, "
            "welche Metriken den groessten Anteil haben",
        )
    ]


def find_problems(
    families: list[FamilyStats],
    max_buckets: int = DEFAULT_MAX_BUCKETS,
    max_label_values: int = DEFAULT_MAX_LABEL_VALUES,
    max_family_series: int = DEFAULT_MAX_FAMILY_SERIES,
    max_total_series: int = DEFAULT_MAX_TOTAL_SERIES,
) -> list[Finding]:
    findings = check_total_series(families, max_total_series)
    # Die _max-Gauge hat dieselben Labels wie ihr Timer, jeder Fund stuende sonst doppelt im Bericht
    companions = companion_max_families(families)
    for family in families:
        if family.name in companions:
            continue
        findings += check_cardinality(family, max_buckets, max_label_values, max_family_series)
        findings += check_bucket_ranges(family)
        findings += check_label_quality(family)
        findings += check_unit(family)
        findings += check_counter_zero(family)
    return findings


def analyze(
    text: str,
    max_buckets: int = DEFAULT_MAX_BUCKETS,
    max_label_values: int = DEFAULT_MAX_LABEL_VALUES,
    max_family_series: int = DEFAULT_MAX_FAMILY_SERIES,
    max_value_length: int = DEFAULT_MAX_VALUE_LENGTH,
    max_total_series: int = DEFAULT_MAX_TOTAL_SERIES,
) -> Analysis:
    families = parse_families(text, max_value_length=max_value_length)
    findings = find_problems(
        families,
        max_buckets=max_buckets,
        max_label_values=max_label_values,
        max_family_series=max_family_series,
        max_total_series=max_total_series,
    )
    return Analysis(families=families, findings=findings)


def fetch_metrics(
    url: str,
    user: str | None = None,
    password: str | None = None,
    token: str | None = None,
    verify: bool | str = True,
    timeout: float = DEFAULT_TIMEOUT,
) -> str:
    headers = {"Accept": ACCEPT_HEADER}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    auth = (user, password) if user and password and not token else None
    if verify is False:
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    try:
        response = requests.get(url, headers=headers, auth=auth, verify=verify, timeout=timeout)
    except requests.exceptions.RequestException as exc:
        raise MetricsError(f"Verbindung zu {url} fehlgeschlagen: {exc}") from exc
    if response.status_code in (401, 403):
        raise MetricsError(f"Zugriff verweigert (HTTP {response.status_code}) - Zugangsdaten bzw. Token pruefen")
    if not response.ok:
        raise MetricsError(f"{url} antwortete mit HTTP {response.status_code}: {response.text[:200]}")
    content_type = response.headers.get("Content-Type", "")
    # Login-Seiten von SSO-Proxies kommen oft als HTML mit Status 200
    if "html" in content_type.lower():
        raise MetricsError(f"{url} lieferte HTML statt Metriken (Content-Type: {content_type})")
    return response.text


def read_source(args: argparse.Namespace) -> str:
    if args.file:
        try:
            if args.file == "-":
                return sys.stdin.read()
            with open(args.file, encoding="utf-8") as handle:
                return handle.read()
        except OSError as exc:
            raise MetricsError(f"Datei {args.file} nicht lesbar: {exc}") from exc

    load_dotenv(dotenv_path=args.env_file or find_dotenv(usecwd=True))
    url = args.url or os.getenv("SPRING_METRICS_URL")
    if not url:
        raise MetricsError("Keine URL angegeben (Argument, SPRING_METRICS_URL oder --file).")
    user = os.getenv("SPRING_METRICS_USER") or None
    password = os.getenv("SPRING_METRICS_PASSWORD") or None
    token = os.getenv("SPRING_METRICS_TOKEN") or None
    # Ohne diese Pruefung liefe der Abruf ohne Auth und endete in einem irrefuehrenden HTTP 401
    if not token and bool(user) != bool(password):
        raise MetricsError("SPRING_METRICS_USER und SPRING_METRICS_PASSWORD muessen beide gesetzt sein.")
    verify_ssl = False if args.insecure else str_to_bool(os.getenv("SPRING_METRICS_VERIFY_SSL", "true"))
    ca_bundle = args.ca_file or os.getenv("SPRING_METRICS_CA_BUNDLE") or None
    if verify_ssl and ca_bundle and not os.path.isfile(ca_bundle):
        raise MetricsError(f"CA-Bundle {ca_bundle} existiert nicht.")
    return fetch_metrics(
        url,
        user=user,
        password=password,
        token=token,
        verify=ca_bundle if verify_ssl and ca_bundle else verify_ssl,
        timeout=args.timeout,
    )


def print_report(analysis: Analysis, top_n: int = DEFAULT_TOP_N) -> None:
    families = analysis.families
    print(f"Metriken: {len(families)}, Serien gesamt: {analysis.total_samples}")

    print(f"\nTop {top_n} Metriken nach Serien:")
    for family in sorted(families, key=lambda f: f.sample_count, reverse=True)[:top_n]:
        print(f"  {family.sample_count:>7}  {family.name} ({family.type})")

    histograms = [f for f in families if f.histogram_count]
    if histograms:
        print(f"\nTop {top_n} Histogramme nach Bucket-Serien:")
        print(f"  {'Serien':>7}  {'Buckets':>7}  {'Hist.':>5}  Metrik")
        for family in sorted(histograms, key=lambda f: f.bucket_samples, reverse=True)[:top_n]:
            print(f"  {family.bucket_samples:>7}  {family.max_buckets:>7}  {family.histogram_count:>5}  {family.name}")

    labels = [(family, label) for family in families for label in family.labels.values()]
    if labels:
        print(f"\nTop {top_n} Labels nach Anzahl verschiedener Werte:")
        for family, label in sorted(labels, key=lambda fl: len(fl[1].values), reverse=True)[:top_n]:
            print(f"  {len(label.values):>7}  {family.name}{{{label.name}}}")

    sections = (
        (CARDINALITY, "Cardinality-Probleme", "Keine Cardinality-Probleme gefunden."),
        (HINT, "Hinweise zur Metrik-Qualitaet", "Keine Hinweise zur Metrik-Qualitaet."),
    )
    for category, title, empty in sections:
        findings = analysis.by_category(category)
        if not findings:
            print(f"\n{empty}")
            continue
        print(f"\n{title} ({len(findings)}):")
        # Gleiche Fundart zusammen, damit z.B. alle BUCKETS-Funde untereinander stehen
        for finding in sorted(findings, key=lambda f: f.kind):
            print(f"  [{finding.kind}] {finding.family}: {finding.message}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Analysiert den Prometheus-Endpunkt einer Spring-Boot-Anwendung auf Bucket- und Label-Bomben."
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "url", nargs="?", help="URL des Endpunkts, z.B. http://app:8080/actuator/prometheus (Standard: SPRING_METRICS_URL)"
    )
    source.add_argument(
        "--file", help="Metriken aus einer Datei lesen statt per HTTP ('-' fuer stdin, 0.0.4 oder OpenMetrics)"
    )
    parser.add_argument(
        "--env-file",
        help="Pfad zu einer .env-Datei (Standard: .env im aktuellen Verzeichnis oder einem uebergeordneten)",
    )
    parser.add_argument("--insecure", action="store_true", help="SSL-Zertifikatspruefung deaktivieren")
    parser.add_argument("--ca-file", help="CA-Bundle fuer die Zertifikatspruefung (ueberschreibt SPRING_METRICS_CA_BUNDLE)")
    parser.add_argument(
        "--timeout",
        type=positive_float,
        default=DEFAULT_TIMEOUT,
        help=f"Timeout des HTTP-Requests in Sekunden (Standard: {DEFAULT_TIMEOUT:g})",
    )
    parser.add_argument(
        "--max-buckets",
        type=positive_int,
        default=DEFAULT_MAX_BUCKETS,
        help=f"Auffaellig ab so vielen Buckets je Histogramm (Standard: {DEFAULT_MAX_BUCKETS})",
    )
    parser.add_argument(
        "--max-label-values",
        type=positive_int,
        default=DEFAULT_MAX_LABEL_VALUES,
        help=f"Auffaellig ab so vielen Werten je Label und Metrik (Standard: {DEFAULT_MAX_LABEL_VALUES})",
    )
    parser.add_argument(
        "--max-series",
        type=positive_int,
        default=DEFAULT_MAX_FAMILY_SERIES,
        help=f"Auffaellig ab so vielen Serien je Metrik (Standard: {DEFAULT_MAX_FAMILY_SERIES})",
    )
    parser.add_argument(
        "--max-value-length",
        type=positive_int,
        default=DEFAULT_MAX_VALUE_LENGTH,
        help=f"Auffaellig ab dieser Laenge eines Labelwerts (Standard: {DEFAULT_MAX_VALUE_LENGTH})",
    )
    parser.add_argument(
        "--max-total-series",
        type=positive_int,
        default=DEFAULT_MAX_TOTAL_SERIES,
        help=f"Auffaellig ab so vielen Serien am gesamten Endpunkt (Standard: {DEFAULT_MAX_TOTAL_SERIES})",
    )
    parser.add_argument(
        "--top-n",
        type=positive_int,
        default=DEFAULT_TOP_N,
        help=f"Anzahl der Eintraege je Rangliste (Standard: {DEFAULT_TOP_N})",
    )
    parser.add_argument(
        "--fail-on-findings",
        action="store_true",
        help=f"Exit-Code {EXIT_FAIL_ON}, wenn Cardinality-Probleme gefunden wurden (Hinweise zaehlen nicht)",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        analysis = analyze(
            read_source(args),
            max_buckets=args.max_buckets,
            max_label_values=args.max_label_values,
            max_family_series=args.max_series,
            max_value_length=args.max_value_length,
            max_total_series=args.max_total_series,
        )
    except MetricsError as exc:
        print(f"Fehler: {exc}", file=sys.stderr)
        sys.exit(1)
    print_report(analysis, top_n=args.top_n)
    if args.fail_on_findings and analysis.by_category(CARDINALITY):
        sys.exit(EXIT_FAIL_ON)


if __name__ == "__main__":
    main()
