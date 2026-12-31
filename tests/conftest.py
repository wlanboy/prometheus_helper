from __future__ import annotations

import pytest

import main
from client import PrometheusClient, PrometheusError


class FakeClient(PrometheusClient):
    """Ersetzt PrometheusClient ohne HTTP; Antworten oder Exceptions werden je Endpunkt vorgegeben."""

    def __init__(
        self,
        targets=None,
        query_result=None,
        tsdb=None,
        runtime=None,
        dropped=None,
        rule_groups=None,
        alert_list=None,
        managers=None,
        build=None,
        flag_values=None,
        replay=None,
        config=None,
        series_list=None,
    ):
        self.targets = targets if targets is not None else []
        self.query_result = query_result if query_result is not None else []
        self.tsdb = tsdb if tsdb is not None else {}
        self.runtime = runtime if runtime is not None else {}
        self.dropped = dropped if dropped is not None else []
        self.rule_groups = rule_groups if rule_groups is not None else []
        self.alert_list = alert_list if alert_list is not None else []
        self.managers = managers if managers is not None else {}
        self.build = build if build is not None else {}
        self.flag_values = flag_values if flag_values is not None else {}
        self.replay = replay if replay is not None else {}
        self.config = config if config is not None else ""
        self.series_list = series_list if series_list is not None else []
        self.queries: list[str] = []
        self.tsdb_limits: list[int | None] = []

    @staticmethod
    def _answer(value):
        if isinstance(value, PrometheusError):
            raise value
        return value

    def active_targets(self):
        return self._answer(self.targets)

    def instant_query(self, promql):
        self.queries.append(promql)
        return self._answer(self.query_result)

    def tsdb_status(self, limit=None):
        self.tsdb_limits.append(limit)
        return self._answer(self.tsdb)

    def runtime_info(self):
        return self._answer(self.runtime)

    def dropped_targets(self):
        return self._answer(self.dropped)

    def rules(self):
        return self._answer(self.rule_groups)

    def alerts(self):
        return self._answer(self.alert_list)

    def alertmanagers(self):
        return self._answer(self.managers)

    def build_info(self):
        return self._answer(self.build)

    def flags(self):
        return self._answer(self.flag_values)

    def wal_replay(self):
        return self._answer(self.replay)

    def config_yaml(self):
        return self._answer(self.config)

    def series(self, match, limit):
        return self._answer(self.series_list)


def sample(name: str, job: str, instance: str, value: str) -> dict:
    return {"metric": {"__name__": name, "job": job, "instance": instance}, "value": [0, value]}


@pytest.fixture
def use_main(monkeypatch):
    """Bereitet main.main() mit einem vorgegebenen Client und Argumenten vor."""

    def prepare(client: PrometheusClient, argv: list[str]) -> None:
        monkeypatch.setattr(main, "create_client_or_exit", lambda args: client)
        monkeypatch.setattr("sys.argv", argv)

    return prepare
