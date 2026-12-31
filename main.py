from __future__ import annotations

import argparse
import sys

from checks import DEFAULT_CONSPICUOUS_FACTOR, failing_targets
from cli import (
    EXIT_FAIL_ON,
    FAIL_ON_CONDITIONS,
    add_common_args,
    create_client_or_exit,
    exit_with_error,
    fail_on_conditions,
    positive_float,
    triggered_conditions,
)
from client import PrometheusError
from collect import (
    apply_sample_limits,
    collect_alerts,
    collect_dropped_targets,
    collect_rules,
    collect_scrape_config,
    collect_self_metrics,
    collect_server_status,
    collect_target_status,
)
from models import Problems
from report import (
    print_alerts_report,
    print_label_cardinality,
    print_report,
    print_rules_report,
    print_runtime_report,
    print_self_report,
    print_server_report,
    print_target_checks,
    print_tsdb_report,
)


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
    problems: Problems = {}

    def merge(found: Problems) -> None:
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
        server = optional("Server-Info", lambda: collect_server_status(client))
        if server is not None:
            print_server_report(server)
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
