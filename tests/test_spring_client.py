from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests

from client import ConnectionSettings

# spring-client.py ist wegen des Bindestrichs nicht per import ladbar
_PATH = Path(__file__).resolve().parent.parent / "spring-client.py"
_SPEC = importlib.util.spec_from_file_location("spring_client", _PATH)
assert _SPEC is not None and _SPEC.loader is not None
spring_client = importlib.util.module_from_spec(_SPEC)
sys.modules["spring_client"] = spring_client
_SPEC.loader.exec_module(spring_client)


def histogram(name: str, uri: str, buckets: int) -> str:
    lines = []
    for i in range(buckets):
        lines.append(f'{name}_bucket{{method="GET",uri="{uri}",le="{0.001 * (i + 1):.3f}"}} {i}')
    lines.append(f'{name}_bucket{{method="GET",uri="{uri}",le="+Inf"}} {buckets}')
    lines.append(f'{name}_count{{method="GET",uri="{uri}"}} {buckets}')
    lines.append(f'{name}_sum{{method="GET",uri="{uri}"}} 1.0')
    return "\n".join(lines)


def exposition(*blocks: str, name: str = "http_server_requests_seconds") -> str:
    header = f"# HELP {name} Duration\n# TYPE {name} histogram\n"
    return header + "\n".join(blocks) + "\n"


def kinds(analysis) -> list[str]:
    return [f.kind for f in analysis.findings]


def test_clean_endpoint_has_no_findings():
    text = exposition(histogram("http_server_requests_seconds", "/users/{id}", 10))
    analysis = spring_client.analyze(text)
    assert analysis.findings == []
    family = analysis.families[0]
    assert family.histogram_count == 1
    assert family.max_buckets == 11
    assert analysis.total_samples == 13


def test_bucket_bomb_is_reported():
    text = exposition(histogram("http_server_requests_seconds", "/users/{id}", 80))
    analysis = spring_client.analyze(text, spring_client.Thresholds(max_buckets=30))
    assert kinds(analysis) == ["BUCKETS"]
    assert "81 Buckets" in analysis.findings[0].message


def test_le_and_quantile_are_not_counted_as_labels():
    text = exposition(histogram("http_server_requests_seconds", "/a", 200))
    analysis = spring_client.analyze(text, spring_client.Thresholds(max_buckets=1000, max_label_values=5))
    assert "le" not in analysis.families[0].labels
    assert "LABEL" not in kinds(analysis)


def test_label_bomb_by_value_count():
    blocks = [histogram("http_server_requests_seconds", f"/p{i}", 3) for i in range(20)]
    analysis = spring_client.analyze(exposition(*blocks), spring_client.Thresholds(max_label_values=10))
    assert kinds(analysis) == ["LABEL"]
    assert "'uri' hat 20" in analysis.findings[0].message


def test_ids_in_uri_are_reported_with_examples():
    blocks = [
        histogram("http_server_requests_seconds", "/orders/4711", 3),
        histogram("http_server_requests_seconds", "/orders/3f2a6c1e-8b4d-4c2a-9e1f-0123456789ab/items", 3),
    ]
    analysis = spring_client.analyze(exposition(*blocks))
    messages = [f.message for f in analysis.findings if f.kind == "ID-WERT"]
    assert any("numerisches Pfadsegment" in m and "/orders/4711" in m for m in messages)
    assert any("UUID" in m for m in messages)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("/users/{id}", []),
        ("200", []),
        ("8080", []),
        ("/users/42", ["numerisches Pfadsegment"]),
        ("/api/v1/items", []),
        ("1234567", ["lange Zahl"]),
        ("max@example.com", ["E-Mail"]),
        ("deadbeefdeadbeef", ["Hex-ID"]),
        ("/search?q=x", ["Query-String"]),
    ],
)
def test_classify_value(value, expected):
    assert spring_client.classify_value(value) == expected


def test_long_values_are_reported():
    text = "# TYPE app_info gauge\n" + f'app_info{{detail="{"x" * 50}"}} 1\n'
    analysis = spring_client.analyze(text, spring_client.Thresholds(max_value_length=20))
    assert kinds(analysis) == ["LANGER-WERT"]


def test_family_with_too_many_series():
    lines = ["# TYPE jvm_threads gauge"] + [f'jvm_threads{{state="s{i}"}} 1' for i in range(30)]
    analysis = spring_client.analyze("\n".join(lines) + "\n", spring_client.Thresholds(max_family_series=10, max_label_values=100))
    assert kinds(analysis) == ["SERIEN"]


def test_invalid_text_raises():
    with pytest.raises(spring_client.MetricsError):
        spring_client.analyze("<html><body>Login</body></html>\n")


def response(status=200, text="", content_type="text/plain"):
    mock = MagicMock()
    mock.status_code = status
    mock.ok = status < 400
    mock.text = text
    mock.headers = {"Content-Type": content_type}
    return mock


def test_fetch_uses_bearer_token_over_basic_auth(monkeypatch):
    get = MagicMock(return_value=response(text="x 1\n"))
    monkeypatch.setattr(spring_client.requests, "get", get)
    assert spring_client.fetch_metrics("http://app/m", ConnectionSettings("u", "p", token="t")) == "x 1\n"
    kwargs = get.call_args.kwargs
    assert kwargs["headers"]["Authorization"] == "Bearer t"
    assert kwargs["auth"] is None
    assert "version=0.0.4" in kwargs["headers"]["Accept"]


def test_fetch_basic_auth(monkeypatch):
    get = MagicMock(return_value=response(text="x 1\n"))
    monkeypatch.setattr(spring_client.requests, "get", get)
    spring_client.fetch_metrics("http://app/m", ConnectionSettings("u", "p"))
    assert get.call_args.kwargs["auth"] == ("u", "p")


@pytest.mark.parametrize(
    ("resp", "fragment"),
    [
        (response(status=401), "Zugriff verweigert"),
        (response(status=500, text="boom"), "HTTP 500"),
        (response(text="<html>", content_type="text/html"), "HTML"),
    ],
)
def test_fetch_errors(monkeypatch, resp, fragment):
    monkeypatch.setattr(spring_client.requests, "get", MagicMock(return_value=resp))
    with pytest.raises(spring_client.MetricsError, match=fragment):
        spring_client.fetch_metrics("http://app/m")


def test_fetch_connection_error(monkeypatch):
    monkeypatch.setattr(
        spring_client.requests, "get", MagicMock(side_effect=requests.exceptions.ConnectionError("down"))
    )
    with pytest.raises(spring_client.MetricsError, match="Verbindung"):
        spring_client.fetch_metrics("http://app/m")


def run_main(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["spring-client.py", *argv])
    with pytest.raises(SystemExit) as exc_info:
        spring_client.main()
        raise SystemExit(0)
    return exc_info.value.code


def test_main_reads_file_and_fails_on_findings(monkeypatch, tmp_path, capsys):
    path = tmp_path / "metrics.txt"
    path.write_text(
        exposition(
            histogram("http_server_requests_seconds", "/users/42", 3),
            histogram("http_server_requests_seconds", "/users/43", 3),
        )
    )
    assert run_main(monkeypatch, ["--file", str(path)]) == 0
    assert run_main(monkeypatch, ["--file", str(path), "--fail-on-findings"]) == spring_client.EXIT_FAIL_ON
    out = capsys.readouterr().out
    assert "[ID-WERT]" in out
    assert "Top 5 Histogramme" in out


@pytest.mark.parametrize("source", ["file", "-"])
def test_main_rejects_non_utf8_input(monkeypatch, tmp_path, capsys, source):
    path = tmp_path / "metrics.bin"
    path.write_bytes(b"\xff\xfe")
    if source == "-":
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(path.read_bytes()), encoding="utf-8"))
    else:
        source = str(path)
    assert run_main(monkeypatch, ["--file", source]) == 1
    assert "nicht lesbar" in capsys.readouterr().err


def test_main_without_url_exits_with_error(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("SPRING_METRICS_URL", raising=False)
    assert run_main(monkeypatch, ["--env-file", str(tmp_path / "missing.env")]) == 1
    assert "Keine URL" in capsys.readouterr().err


def bucket_lines(name: str, bounds: list[str], counts: list[int], total_sum: float) -> str:
    lines = [f"# TYPE {name} histogram"]
    lines += [f'{name}_bucket{{le="{b}"}} {c}' for b, c in zip(bounds, counts)]
    lines += [f"{name}_count {counts[-1]}", f"{name}_sum {total_sum}"]
    return "\n".join(lines) + "\n"


def test_buckets_far_above_values_are_hinted():
    text = bucket_lines("job_seconds", ["60", "300", "600", "+Inf"], [820, 820, 820, 820], 22.3)
    analysis = spring_client.analyze(text)
    assert kinds(analysis) == ["BUCKET-GRENZEN"]
    finding = analysis.findings[0]
    assert finding.category == spring_client.HINT
    assert "kleinsten Grenze 60" in finding.message
    assert "Mittelwert 0.0272" in finding.message


def test_buckets_below_values_are_hinted():
    text = bucket_lines("job_seconds", ["0.1", "0.5", "1", "+Inf"], [1, 2, 3, 100], 5000)
    assert "groessten Grenze 1" in spring_client.analyze(text).findings[0].message


def test_well_spread_or_small_histograms_are_fine():
    spread = bucket_lines("a_seconds", ["0.1", "0.5", "1", "+Inf"], [20, 60, 90, 100], 30)
    few = bucket_lines("b_seconds", ["60", "300", "+Inf"], [5, 5, 5], 0.1)
    assert spring_client.analyze(spread + few).findings == []


def test_mixed_case_and_empty_label_values():
    text = (
        "# TYPE req_total counter\n"
        'req_total{method="GET",tenant=""} 1\n'
        'req_total{method="get",tenant="t1"} 1\n'
    )
    analysis = spring_client.analyze(text)
    assert sorted(kinds(analysis)) == ["LEERER-WERT", "SCHREIBWEISE"]
    assert all(f.category == spring_client.HINT for f in analysis.findings)


def test_empty_label_counts_histogram_once():
    text = exposition(
        histogram("http_server_requests_seconds", "", 5),
        histogram("http_server_requests_seconds", "/a", 5),
    )
    findings = [f for f in spring_client.analyze(text).findings if f.kind == "LEERER-WERT"]
    assert len(findings) == 1
    assert "in 1 Serie(n) leer" in findings[0].message


def test_single_id_value_is_a_hint():
    text = '# TYPE build_info gauge\nbuild_info{commit="3f9a2c1d8e7b6a5f4e3d2c1b0a9f8e7d6c5b4a39"} 1\n'
    analysis = spring_client.analyze(text)
    assert kinds(analysis) == ["ID-WERT"]
    assert analysis.findings[0].category == spring_client.HINT


def test_several_id_values_are_cardinality():
    text = '# TYPE req_total counter\nreq_total{uri="/users/1"} 1\nreq_total{uri="/users/2"} 1\n'
    analysis = spring_client.analyze(text)
    assert kinds(analysis) == ["ID-WERT"]
    assert analysis.findings[0].category == spring_client.CARDINALITY


def test_id_label_name_with_few_values_is_a_hint():
    text = '# TYPE logins_total counter\nlogins_total{user_id="u1"} 1\n'
    analysis = spring_client.analyze(text)
    assert kinds(analysis) == ["ID-LABEL"]
    assert analysis.findings[0].category == spring_client.HINT


def test_id_label_name_with_many_values_is_cardinality():
    lines = ["# TYPE logins_total counter"] + [f'logins_total{{user_id="u{i}"}} 1' for i in range(10)]
    analysis = spring_client.analyze("\n".join(lines) + "\n")
    assert kinds(analysis) == ["ID-LABEL"]
    assert analysis.findings[0].category == spring_client.CARDINALITY


def test_kafka_client_id_is_not_an_id_label():
    text = (
        "# TYPE kafka_consumer_fetch_manager_records_lag_max gauge\n"
        'kafka_consumer_fetch_manager_records_lag_max{client_id="consumer-app-1",kafka_version="3.7.0"} 0\n'
    )
    assert spring_client.analyze(text).findings == []


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("app_latency", ["EINHEIT"]),
        ("jvm_compilation_time_ms", ["EINHEIT"]),
        ("app_latency_seconds", []),
        ("process_start_time_seconds", []),
        ("hikaricp_connections_timeout", []),
    ],
)
def test_unit_check(name, expected):
    text = f"# TYPE {name} gauge\n{name} 1\n"
    assert kinds(spring_client.analyze(text)) == expected


def test_unit_check_is_deterministic_with_several_units():
    text = "# TYPE copy_ms_ns gauge\ncopy_ms_ns 1\n"
    assert "Einheit 'ms'" in spring_client.analyze(text).findings[0].message


def test_counter_never_incremented_needs_several_series():
    single = "# TYPE a_total counter\na_total 0\n"
    several = '# TYPE b_total counter\nb_total{s="x"} 0\nb_total{s="y"} 0\n'
    assert kinds(spring_client.analyze(single)) == []
    assert kinds(spring_client.analyze(several)) == ["COUNTER-NULL"]


def test_series_finding_lists_label_values():
    lines = ["# TYPE g gauge"] + [f'g{{pod="p{i % 4}",uri="/u{i}"}} 1' for i in range(12)]
    analysis = spring_client.analyze("\n".join(lines) + "\n", spring_client.Thresholds(max_family_series=10))
    assert "Werte je Label: uri=12, pod=4" in analysis.findings[0].message


def test_fail_on_findings_ignores_hints(monkeypatch, tmp_path):
    path = tmp_path / "metrics.txt"
    path.write_text("# TYPE app_latency gauge\napp_latency 1\n")
    assert run_main(monkeypatch, ["--file", str(path), "--fail-on-findings"]) == 0


def test_max_gauge_of_timer_is_not_reported_twice():
    timer = exposition(histogram("http_server_requests_seconds", "/orders/4711", 3))
    gauge = (
        "# TYPE http_server_requests_seconds_max gauge\n"
        'http_server_requests_seconds_max{method="GET",uri="/orders/4711"} 0.1\n'
    )
    analysis = spring_client.analyze(timer + gauge)
    assert {f.family for f in analysis.findings} == {"http_server_requests_seconds"}
    assert len(analysis.families) == 2


def test_max_gauge_without_timer_is_checked():
    gauge = '# TYPE queue_size_max gauge\nqueue_size_max{user_id="u1"} 1\n'
    assert kinds(spring_client.analyze(gauge)) == ["ID-LABEL"]


def test_max_gauge_next_to_counter_is_checked():
    text = (
        "# TYPE queue_size_total counter\nqueue_size_total 1\n"
        '# TYPE queue_size_max gauge\nqueue_size_max{user_id="u1"} 1\n'
    )
    analysis = spring_client.analyze(text)
    assert [(f.kind, f.family) for f in analysis.findings] == [("ID-LABEL", "queue_size_max")]


def test_max_gauge_of_summary_is_skipped():
    text = (
        "# TYPE task_seconds summary\n"
        'task_seconds_count{user_id="u1"} 1\ntask_seconds_sum{user_id="u1"} 0.1\n'
        '# TYPE task_seconds_max gauge\ntask_seconds_max{user_id="u1"} 0.1\n'
    )
    assert {f.family for f in spring_client.analyze(text).findings} == {"task_seconds"}


def test_total_series_limit():
    lines = ["# TYPE g gauge"] + [f'g{{s="v{i}"}} 1' for i in range(30)]
    text = "\n".join(lines) + "\n"
    assert kinds(spring_client.analyze(text, spring_client.Thresholds(max_total_series=30))) == []
    analysis = spring_client.analyze(text, spring_client.Thresholds(max_total_series=29))
    assert kinds(analysis) == ["GESAMT"]
    assert analysis.findings[0].category == spring_client.CARDINALITY


def test_openmetrics_file_is_parsed_with_openmetrics_parser():
    text = (
        "# TYPE req counter\n"
        'req_total{s="x"} 0\n'
        'req_total{s="y"} 0\n'
        "# TYPE http_seconds histogram\n"
        'http_seconds_bucket{le="0.1"} 3 # {trace_id="abc"} 0.05 1700000000.0\n'
        'http_seconds_bucket{le="+Inf"} 3\n'
        "http_seconds_count 3\n"
        "http_seconds_sum 0.1\n"
        "# EOF\n"
    )
    analysis = spring_client.analyze(text)
    assert [(f.name, f.type) for f in analysis.families] == [("req", "counter"), ("http_seconds", "histogram")]
    assert kinds(analysis) == ["COUNTER-NULL"]


def test_invalid_openmetrics_raises():
    with pytest.raises(spring_client.MetricsError):
        spring_client.analyze("kaputt{ 1\n# EOF\n")


def test_url_and_file_are_mutually_exclusive(monkeypatch, capsys):
    assert run_main(monkeypatch, ["http://app/m", "--file", "x.txt"]) == 2
    assert "not allowed with" in capsys.readouterr().err


def write_env(tmp_path, **values) -> str:
    path = tmp_path / "test.env"
    path.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    return str(path)


@pytest.fixture
def clean_env(monkeypatch):
    for name in (
        "SPRING_METRICS_URL",
        "SPRING_METRICS_USER",
        "SPRING_METRICS_PASSWORD",
        "SPRING_METRICS_TOKEN",
        "SPRING_METRICS_VERIFY_SSL",
        "SPRING_METRICS_CA_BUNDLE",
    ):
        # Erst setzen, damit monkeypatch die Variable kennt und Werte aus load_dotenv nach dem Test entfernt
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)


def source_args(env_file: str, *argv: str):
    return spring_client.build_parser().parse_args(["--env-file", env_file, *argv])


def test_read_source_uses_env_file(monkeypatch, tmp_path, clean_env):
    env = write_env(
        tmp_path,
        SPRING_METRICS_URL="http://app/m",
        SPRING_METRICS_USER="u",
        SPRING_METRICS_PASSWORD="p",
        SPRING_METRICS_VERIFY_SSL="false",
    )
    fetch = MagicMock(return_value="x 1\n")
    monkeypatch.setattr(spring_client, "fetch_metrics", fetch)
    assert spring_client.read_source(source_args(env, "--timeout", "3")) == "x 1\n"
    assert fetch.call_args.args == ("http://app/m", ConnectionSettings("u", "p", verify_ssl=False, timeout=3.0))


def test_read_source_url_argument_wins_and_ca_file_is_used(monkeypatch, tmp_path, clean_env):
    ca = tmp_path / "ca.pem"
    ca.write_text("ca")
    env = write_env(tmp_path, SPRING_METRICS_URL="http://env/m", SPRING_METRICS_TOKEN="t")
    fetch = MagicMock(return_value="")
    monkeypatch.setattr(spring_client, "fetch_metrics", fetch)
    spring_client.read_source(source_args(env, "http://arg/m", "--ca-file", str(ca)))
    url, settings = fetch.call_args.args
    assert url == "http://arg/m"
    assert settings.verify == str(ca)
    assert settings.token == "t"


def test_read_source_insecure_overrides_ca_file(monkeypatch, tmp_path, clean_env):
    env = write_env(tmp_path, SPRING_METRICS_URL="http://app/m", SPRING_METRICS_CA_BUNDLE="/nicht/da.pem")
    fetch = MagicMock(return_value="")
    monkeypatch.setattr(spring_client, "fetch_metrics", fetch)
    spring_client.read_source(source_args(env, "--insecure"))
    assert fetch.call_args.args[1].verify is False


def test_read_source_missing_ca_bundle(tmp_path, clean_env):
    env = write_env(tmp_path, SPRING_METRICS_URL="http://app/m", SPRING_METRICS_CA_BUNDLE="/nicht/da.pem")
    with pytest.raises(spring_client.MetricsError, match="CA-Bundle"):
        spring_client.read_source(source_args(env))


@pytest.mark.parametrize("variable", ["SPRING_METRICS_USER", "SPRING_METRICS_PASSWORD"])
def test_read_source_requires_user_and_password_together(tmp_path, clean_env, variable):
    env = write_env(tmp_path, SPRING_METRICS_URL="http://app/m", **{variable: "x"})
    with pytest.raises(spring_client.MetricsError, match="beide gesetzt"):
        spring_client.read_source(source_args(env))


def test_read_source_token_without_password_is_fine(monkeypatch, tmp_path, clean_env):
    env = write_env(tmp_path, SPRING_METRICS_URL="http://app/m", SPRING_METRICS_USER="u", SPRING_METRICS_TOKEN="t")
    fetch = MagicMock(return_value="")
    monkeypatch.setattr(spring_client, "fetch_metrics", fetch)
    spring_client.read_source(source_args(env))
    assert fetch.call_args.args[1].token == "t"


def test_default_env_file_is_searched_from_cwd(monkeypatch, tmp_path, clean_env):
    (tmp_path / ".env").write_text("SPRING_METRICS_URL=http://cwd/m\n")
    sub = tmp_path / "sub"
    sub.mkdir()
    monkeypatch.chdir(sub)
    fetch = MagicMock(return_value="")
    monkeypatch.setattr(spring_client, "fetch_metrics", fetch)
    spring_client.read_source(spring_client.build_parser().parse_args([]))
    assert fetch.call_args.args[0] == "http://cwd/m"
