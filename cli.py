"""Kommandozeilenargumente und Exit-Codes, gemeinsam fuer die Einstiegsskripte."""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Callable

from client import (
    DEFAULT_TIMEOUT,
    PrometheusClient,
    PrometheusError,
    build_client,
    load_config,
)
from collect import DEFAULT_TOP_N
from models import Condition, Problems, RuntimeStatus

EXIT_FAIL_ON = 2


_LABEL_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
# job/instance sind bereits Teil des Keys, source/name werden von server.py als Labels belegt
_RESERVED_KEY_LABELS = {"job", "instance", "source", "name", "section"}


def key_label(value: str) -> str:
    if not _LABEL_NAME_RE.match(value) or value.startswith("__"):
        raise argparse.ArgumentTypeError(f"ungueltiger Labelname: {value!r}")
    if value in _RESERVED_KEY_LABELS:
        raise argparse.ArgumentTypeError(f"Label {value!r} ist reserviert")
    return value


def _number[N: (int, float)](value: str, cast: Callable[[str], N], kind: str) -> N:
    try:
        return cast(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"keine {kind}: {value!r}") from exc


def _positive[N: (int, float)](number: N, value: str) -> N:
    if number <= 0:
        raise argparse.ArgumentTypeError(f"muss groesser als 0 sein: {value!r}")
    return number


def positive_float(value: str) -> float:
    return _positive(_number(value, float, "Zahl"), value)


def positive_int(value: str) -> int:
    return _positive(_number(value, int, "ganze Zahl"), value)


def non_negative_float(value: str) -> float:
    number = _number(value, float, "Zahl")
    if number < 0:
        raise argparse.ArgumentTypeError(f"darf nicht negativ sein: {value!r}")
    return number


def add_connection_args(parser: argparse.ArgumentParser, env_prefix: str) -> None:
    parser.add_argument(
        "--env-file",
        help="Pfad zu einer .env-Datei (Standard: .env im aktuellen Verzeichnis oder einem uebergeordneten)",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="SSL-Zertifikatspruefung deaktivieren (z.B. bei selbstsignierten Zertifikaten)",
    )
    parser.add_argument(
        "--ca-file",
        help=f"Pfad zu einem CA-Bundle fuer die Zertifikatspruefung (ueberschreibt {env_prefix}_CA_BUNDLE)",
    )
    parser.add_argument(
        "--timeout",
        type=positive_float,
        default=DEFAULT_TIMEOUT,
        help=f"Timeout je HTTP-Request in Sekunden (Standard: {DEFAULT_TIMEOUT:g})",
    )


def add_top_n_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--top-n",
        type=positive_int,
        default=DEFAULT_TOP_N,
        help=f"Anzahl der Eintraege je Rangliste (Standard: {DEFAULT_TOP_N})",
    )


def add_common_args(parser: argparse.ArgumentParser) -> None:
    """Argumente von main.py und server.py."""
    add_connection_args(parser, "PROMETHEUS")
    parser.add_argument(
        "--key-label",
        dest="key_labels",
        action="append",
        type=key_label,
        default=[],
        metavar="LABEL",
        help="Zusaetzliches Label, das Targets neben job/instance unterscheidet (z.B. cluster); mehrfach angebbar",
    )
    add_top_n_arg(parser)


def exit_with_error(exc: PrometheusError) -> None:
    print(f"Fehler: {exc}", file=sys.stderr)
    sys.exit(1)


def create_client_or_exit(args: argparse.Namespace) -> PrometheusClient:
    try:
        config = load_config(args.env_file)
        return build_client(config, insecure=args.insecure, ca_file=args.ca_file, timeout=args.timeout)
    except PrometheusError as exc:
        exit_with_error(exc)
        raise AssertionError("unreachable")


FAIL_ON_CONDITIONS = tuple(Condition)


def fail_on_conditions(value: str) -> frozenset[Condition]:
    conditions = {c.strip() for c in value.split(",") if c.strip()}
    unknown = conditions - set(FAIL_ON_CONDITIONS)
    if unknown:
        raise argparse.ArgumentTypeError(
            f"unbekannte Bedingung(en): {', '.join(sorted(unknown))} (erlaubt: {', '.join(FAIL_ON_CONDITIONS)})"
        )
    return frozenset(Condition(c) for c in conditions)


def triggered_conditions(
    fail_on: frozenset[Condition],
    failing_count: int,
    conspicuous_count: int,
    runtime: RuntimeStatus | None,
    problems: Problems | None = None,
) -> list[str]:
    triggered = []
    if Condition.DOWN in fail_on and failing_count:
        triggered.append(f"{Condition.DOWN} ({failing_count} Target(s))")
    if Condition.CONSPICUOUS in fail_on and conspicuous_count:
        triggered.append(f"{Condition.CONSPICUOUS} ({conspicuous_count} Target(s))")
    # Ist die Runtime-Info nicht abrufbar, ist der Reload-Status unbekannt und zaehlt nicht als Fehlschlag
    if Condition.RELOAD in fail_on and runtime is not None and runtime.reload_config_success is False:
        triggered.append(str(Condition.RELOAD))
    for condition, lines in (problems or {}).items():
        if condition in fail_on and lines:
            triggered.append(f"{condition} ({len(lines)})")
    return triggered
