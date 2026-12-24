from __future__ import annotations

import re
from typing import Any

import pytest

from ayeops.downtime import FRESH
from ayeops.metricstore import QUERY_BYTES, SCRAPE_MAX
from ayeops.registry import Module
from ayeops.render import grafana_queries, host_compose
from tests.conftest import check_once, manifest_from, rules_hit

STORE_DEFAULT = 16384
HOSTS = 100
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri"]
NIGHTS = [
    {"days": ["sun"], "start": "23:00", "duration": "3h"},
    {"start": "04:00", "duration": "30m"},
]
LOOKBACK = re.compile(r"\[([0-9]+)([smhd])\]")
SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def with_workers(data: dict[str, Any], windows: list[list[dict[str, Any]]]) -> dict[str, Any]:
    for index in range(HOSTS - len(data["hosts"])):
        data["hosts"][f"worker-{index:03d}"] = {
            "arch": "amd64",
            "group": "workers",
            "address": f"10.9.0.{index + 1}",
            "modules": {
                "metrics": {"role": "agent", "remote_write": {"host": "central"}},
                "node": {},
            },
            "maintenance": windows[index % len(windows)],
        }
    assert len(data["hosts"]) == HOSTS
    return data


def lengths(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, int]:
    found = grafana_queries(manifest_from(data), modules)
    assert len(found) > 100
    return {uid: len(expr.encode()) for uid, expr in found.items()}


@pytest.mark.parametrize(
    "windows", [NIGHTS, [{"days": WEEKDAYS, "start": "02:00", "duration": "1h"}]]
)
def test_a_hundred_hosts_that_share_windows_stay_within_the_default_limit_of_the_store(
    data: dict[str, Any], modules: dict[str, Module], windows: list[dict[str, Any]]
) -> None:
    sizes = lengths(with_workers(data, [windows]), modules)
    assert max(sizes.values()) < STORE_DEFAULT


def test_a_hundred_hosts_with_a_window_each_fit_the_limit_the_store_is_given(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    windows = [
        [{"days": WEEKDAYS, "start": f"{index % 24:02d}:{index % 60:02d}", "duration": "1h"}]
        for index in range(HOSTS)
    ]
    sizes = lengths(with_workers(data, windows), modules)
    assert STORE_DEFAULT < max(sizes.values()) < QUERY_BYTES
    assert check_once(manifest_from(data), modules) == []


def test_the_store_reads_queries_of_the_length_the_check_allows(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    store = host_compose(manifest_from(data), "central", modules)["services"]["victoriametrics"]
    assert store["command"].count(f"-search.maxQueryLen={QUERY_BYTES}") == 1


def test_a_rule_longer_than_the_store_reads_fails_the_check(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    alert = data["services"]["web"]["alerts"][0]
    alert["expr"] = " or ".join(["(up == bool 0)"] * (QUERY_BYTES // 20))
    (finding,) = check_once(manifest_from(data), modules)
    assert (finding.path, finding.rule) == ("alerting", "alert-query-length")
    assert f"aye-{alert['name']}" in finding.message


def test_without_grafana_no_query_is_measured(data: dict[str, Any]) -> None:
    alert = data["services"]["web"]["alerts"][0]
    alert["expr"] = " or ".join(["(up == bool 0)"] * (QUERY_BYTES // 20))
    del data["hosts"]["central"]["modules"]["grafana"]
    assert "alert-query-length" not in rules_hit(data)


def test_a_dollar_in_a_query_is_measured_as_the_store_reads_it(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    query = grafana_queries(manifest_from(data), modules)["aye-host-down"]
    assert '"host", "$1", "peer"' in query


def test_a_scrape_interval_above_two_minutes_fails_the_check(data: dict[str, Any]) -> None:
    metrics = data["hosts"]["edge"]["modules"]["metrics"]
    metrics["scrape_interval"] = "2m"
    assert rules_hit(data) == set()
    metrics["scrape_interval"] = "3m"
    assert rules_hit(data) == {"scrape-interval"}


def test_every_built_in_alert_looks_back_over_two_of_the_longest_scrape_intervals(
    modules: dict[str, Module],
) -> None:
    windows = {
        f"{alert['name']} [{number}{unit}]": int(number) * SECONDS[unit]
        for module in modules.values()
        for alert in module.alerts
        for number, unit in LOOKBACK.findall(str(alert["expr"]))
    }
    assert len(windows) > 10
    assert {name for name, seconds in windows.items() if seconds < 2 * SCRAPE_MAX} == set()
    assert FRESH >= SCRAPE_MAX + 60


def test_a_host_that_never_reported_is_named_in_the_host_down_rule(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    with_workers(data, [[]])
    query = grafana_queries(manifest_from(data), modules)["aye-host-down"]
    body = 'label_set(label_set(1, "project", "acme", "group", "workers"), "host", x)'
    assert body in query
    named = set(re.findall(r'v[0-9]\("([a-z0-9-]+)"\)', query))
    assert named == set(data["hosts"])
