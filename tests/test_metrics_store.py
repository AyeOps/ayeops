from __future__ import annotations

import re
from typing import Any

import pytest
import yaml

from ayeops.metricstore import (
    DISK_LABEL,
    INFO,
    QUERY_BYTES,
    RETENTION_LABEL,
    SERIES_LABEL,
    Reader,
    Target,
    budget_problems,
    context,
    drop_entry,
    drop_problems,
    drop_relabel,
    drop_rule,
    entry_problem,
    expr_labels,
    host_target,
    info_relabel,
    ingest_agents,
    ingest_env,
    ingest_problems,
    ingest_settings,
    ingest_warnings,
    interval_problems,
    listed,
    loopback,
    matched,
    open_ingest,
    query_problems,
    regex_problem,
    reports_to,
    retention_seconds,
    scrape_seconds,
    secret_flag,
    selector,
    ship_env,
    ship_flags,
    ship_targets,
    size_bytes,
    store_labels,
    target_of,
    unnamed_targets,
    url_targets,
    writes_to,
)
from ayeops.registry import Module
from ayeops.render import FleetRender, host_compose
from ayeops.rules import alert_readers, board_readers, dashboard_readers, portal_readers
from tests.conftest import EXAMPLE_STAMP, check_once, manifest_from, render_once, rules_hit

RULES = "central/grafana/provisioning/alerting/rules.yaml"
SCRAPE = "central/vmagent/scrape.yaml"
RELABEL = "metrics/relabel.yaml"
STORE_INFO = 'ayeops_metrics_store_info{job="victoriametrics"}'
BUDGET = (
    'label_replace(sum by (host, project, group) (vm_data_size_bytes{job="victoriametrics"})'
    " > bool on (host, project, group) max by (host, project, group)"
    f' (label_value({STORE_INFO}, "budget_disk_bytes")), "budget", "disk", "", "")'
    " or label_replace(sum by (host, project, group)"
    ' (vm_cache_entries{job="victoriametrics", type="storage/hour_metric_ids"})'
    " > bool on (host, project, group) max by (host, project, group)"
    f' (label_value({STORE_INFO}, "budget_series")), "budget", "series", "", "")'
)
FORECAST = (
    'sum by (host, project, group) (vm_data_size_bytes{job="victoriametrics"})'
    ' / (sum by (host, project, group) (vm_rows{job="victoriametrics", type!~"indexdb.*"}) > 0)'
    " * sum by (host, project, group)"
    ' (rate(vm_rows_added_to_storage_total{job="victoriametrics"}[1d]))'
    " * on (host, project, group) max by (host, project, group)"
    f' (label_value({STORE_INFO}, "retention_seconds") + 2678400)'
    " > bool on (host, project, group)"
    f' (max by (host, project, group) (label_value({STORE_INFO}, "budget_disk_bytes"))'
    ' or sum by (host, project, group) (vm_data_size_bytes{job="victoriametrics"})'
    ' + sum by (host, project, group) (vm_free_disk_space_bytes{job="victoriametrics"}'
    ' - vm_free_disk_space_limit_bytes{job="victoriametrics"}))'
)


def metrics_of(data: dict[str, Any], host: str) -> dict[str, Any]:
    found: dict[str, Any] = data["hosts"][host]["modules"]["metrics"]
    return found


def plain(data: dict[str, Any]) -> dict[str, Any]:
    central = metrics_of(data, "central")
    central.pop("budget", None)
    central.pop("drop", None)
    return data


def rendered_rules(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, dict[str, Any]]:
    tree = render_once(manifest_from(data), modules, EXAMPLE_STAMP)
    groups = yaml.safe_load(tree[RULES])["groups"]
    return {rule["uid"]: rule for group in groups for rule in group["rules"]}


def scrape_job(data: dict[str, Any], modules: dict[str, Module], name: str) -> dict[str, Any]:
    tree = render_once(manifest_from(data), modules, EXAMPLE_STAMP)
    jobs = yaml.safe_load(tree[SCRAPE])["scrape_configs"]
    (job,) = [job for job in jobs if job["job_name"] == name]
    found: dict[str, Any] = job
    return found


@pytest.mark.parametrize(
    ("text", "size"),
    [("1KB", 1000), ("500MB", 500_000_000), ("40GB", 40_000_000_000), ("3TB", 3 * 10**12)],
)
def test_sizes_count_in_powers_of_ten_as_victoriametrics_reads_them(text: str, size: int) -> None:
    assert size_bytes(text) == size


@pytest.mark.parametrize("text", ["5 GB", "5gb", "GB", "1.5GB", "5GBx", "x5GB", "5GiB"])
def test_a_size_without_a_whole_number_and_a_unit_is_refused(text: str) -> None:
    message = f"{text!r} is not a size such as 500MB or 20GB"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        size_bytes(text)


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("2h", 7200), ("30d", 2_592_000), ("2w", 1_209_600), ("1y", 31_536_000), ("90d", 7_776_000)],
)
def test_retention_counts_a_year_as_365_days_like_victoriametrics(text: str, seconds: int) -> None:
    assert retention_seconds(text) == seconds


@pytest.mark.parametrize("text", ["30m", "d", "30dd", "x30d", "30 d", "1M"])
def test_a_retention_victoriametrics_would_read_otherwise_is_refused(text: str) -> None:
    message = f"{text!r} is not a retention such as 30d or 1y"
    with pytest.raises(ValueError, match=f"^{re.escape(message)}$"):
        retention_seconds(text)


def test_the_store_labels_carry_the_retention_and_only_the_declared_budgets() -> None:
    assert store_labels({"retention": "30d", "budget": {}}) == {RETENTION_LABEL: "2592000"}
    assert store_labels({"retention": "30d", "budget": None}) == {RETENTION_LABEL: "2592000"}
    assert store_labels({"retention": "1w"}) == {RETENTION_LABEL: "604800"}
    assert store_labels({"retention": "2d", "budget": {"disk": "20GB", "series": 5000}}) == {
        RETENTION_LABEL: "172800",
        DISK_LABEL: "20000000000",
        SERIES_LABEL: "5000",
    }
    assert store_labels({"retention": "2d", "budget": {"series": 7}}) == {
        RETENTION_LABEL: "172800",
        SERIES_LABEL: "7",
    }
    assert store_labels({"retention": "2d", "budget": {"disk": "1MB"}}) == {
        RETENTION_LABEL: "172800",
        DISK_LABEL: "1000000",
    }


def test_the_version_series_of_the_store_becomes_the_info_series_with_its_labels() -> None:
    assert INFO == "ayeops_metrics_store_info"
    assert info_relabel({"b": "2", "a": "1"}) == [
        {
            "source_labels": ["__name__"],
            "regex": "vm_app_version",
            "target_label": "__name__",
            "replacement": "ayeops_metrics_store_info",
        },
        {
            "source_labels": ["__name__"],
            "regex": "ayeops_metrics_store_info",
            "target_label": "a",
            "replacement": "1",
        },
        {
            "source_labels": ["__name__"],
            "regex": "ayeops_metrics_store_info",
            "target_label": "b",
            "replacement": "2",
        },
    ]


def test_a_drop_entry_is_a_metric_pattern_labels_or_both() -> None:
    assert drop_entry("go_.*") == ("go_.*", ())
    assert drop_entry({"metric": "a_.*"}) == ("a_.*", ())
    assert drop_entry({"labels": ["path"]}) == (None, ("path",))
    assert drop_entry({"metric": "a", "labels": ["path", "uri"]}) == ("a", ("path", "uri"))


def test_the_selector_quotes_the_pattern_as_a_promql_string() -> None:
    assert selector("a.*") == '{__name__=~"a.*"}'
    assert selector('a"b\\d') == '{__name__=~"a\\"b\\\\d"}'


def test_drop_entries_become_drop_and_labeldrop_rules() -> None:
    assert drop_rule("go_.*") == {"action": "drop", "source_labels": ["__name__"], "regex": "go_.*"}
    assert drop_rule({"metric": "x_.*"}) == {
        "action": "drop",
        "source_labels": ["__name__"],
        "regex": "x_.*",
    }
    assert drop_rule({"labels": ["request_id"]}) == {"action": "labeldrop", "regex": "request_id"}
    assert drop_rule({"metric": "http_.*", "labels": ["path", "uri"]}) == {
        "action": "labeldrop",
        "regex": "path|uri",
        "if": '{__name__=~"http_.*"}',
    }
    assert drop_relabel(["a", {"labels": ["b"]}]) == [drop_rule("a"), drop_rule({"labels": ["b"]})]
    assert drop_relabel([]) == []


def test_the_render_context_is_empty_without_metrics_and_built_from_its_settings() -> None:
    assert context(None) == {"info": [], "drop": []}
    assert context({}) == {"info": [], "drop": []}
    settings = {"retention": "1d", "budget": {"series": 9}, "drop": ["x"]}
    assert context(settings) == {
        "info": info_relabel({RETENTION_LABEL: "86400", SERIES_LABEL: "9"}),
        "query_bytes": 262144,
        "drop": [drop_rule("x")],
    }
    assert context({"retention": "1d", "drop": None})["drop"] == []


@pytest.mark.parametrize(
    ("expr", "labels"),
    [
        ("sum by (host, project) (x)", {"host", "project"}),
        ("max without(a) (x) * on (b) group_left (c) y", {"a", "b", "c"}),
        ("x / ignoring(d) y", {"d"}),
        ('up{job="node"} == bool 0', {"job"}),
        ('x{path="a=b", mode!~"c"}', {"path", "mode"}),
        ('x{a = "b"} + y{c!="d"}', {"a", "c"}),
        ('label_replace(x, "dst", "r", "src", "")', {"dst", "r", "src"}),
        ('label_value(x, "budget")', {"budget"}),
        ("max_by (a) + x", set()),
        ("time() - 5", set()),
    ],
)
def test_expr_labels_are_groupings_matchers_and_quoted_label_arguments(
    expr: str, labels: set[str]
) -> None:
    assert expr_labels(expr) == labels


def test_a_reader_reads_the_metrics_of_its_expression_and_the_labels_of_its_summary() -> None:
    reader = Reader("alert a", 'sum by (host) (up{job="x"})', "{{ .Labels.instance }} down")
    assert reader.metrics == {"up"}
    assert reader.labels == {"host", "job", "instance"}
    assert Reader("panel", "x").labels == frozenset()


@pytest.mark.parametrize("pattern", ["go_.*", "a|b", "(?P<n>a)", r"a\d+", "x{2}"])
def test_a_plain_regular_expression_has_no_problem(pattern: str) -> None:
    assert regex_problem(pattern) is None


def test_a_broken_regular_expression_is_refused_with_the_reason() -> None:
    assert regex_problem("[") == (
        "'[' is not a regular expression: unterminated character set at position 0"
    )


@pytest.mark.parametrize("pattern", ["(?=a)b", "(?!a)b", "a(?<=a)", "a(?<!b)", "(?>a)", r"(a)\1"])
def test_python_only_syntax_is_refused_since_re2_reads_the_rules(pattern: str) -> None:
    assert regex_problem(pattern) == (
        f"{pattern!r} uses a lookaround, an atomic group or a backreference, which the RE2"
        " regular expressions of VictoriaMetrics and vmagent do not have"
    )


def test_listed_names_three_in_order_and_counts_the_rest() -> None:
    assert listed(["b", "a", "a"]) == "a, b"
    assert listed(["c", "b", "a"]) == "a, b, c"
    assert listed(["e", "d", "c", "b", "a"]) == "a, b, c and 2 more"
    assert listed([]) == ""


def test_matched_names_are_full_matches_or_all_without_a_pattern() -> None:
    reader = Reader("alert a", "upx + up + node_load1")
    assert matched("up", reader) == ["up"]
    assert matched("node_.*", reader) == ["node_load1"]
    assert matched("p", reader) == []
    assert matched(None, reader) == ["node_load1", "up", "upx"]


READERS = [
    Reader("alert target-down", "up == bool 0", "{{ .Labels.job }} on {{ .Labels.host }}"),
    Reader("dashboard d panel 2", 'sum by (mountpoint) (node_filesystem_avail_bytes{fstype="x"})'),
    Reader("portal query up", 'up{host=~"a"}'),
]


def test_an_entry_dropping_read_series_names_them_and_their_readers() -> None:
    assert entry_problem("up", READERS) == (
        "drops series that alerts, dashboards or the portal read:"
        " up (alert target-down), up (portal query up)"
    )
    assert entry_problem("node_.*", READERS) == (
        "drops series that alerts, dashboards or the portal read:"
        " node_filesystem_avail_bytes (dashboard d panel 2)"
    )
    assert entry_problem("go_.*", READERS) is None
    assert entry_problem({"metric": "u"}, READERS) is None


def test_an_entry_dropping_read_labels_names_them_and_their_readers() -> None:
    assert entry_problem({"labels": ["host", "zone"]}, READERS) == (
        "drops labels that alerts, dashboards or the portal read:"
        " host (alert target-down), host (portal query up)"
    )
    assert entry_problem({"metric": "node_.*", "labels": ["host", "fstype"]}, READERS) == (
        "drops labels that alerts, dashboards or the portal read: fstype (dashboard d panel 2)"
    )
    assert entry_problem({"metric": "up", "labels": ["mountpoint"]}, READERS) is None
    assert entry_problem({"labels": ["path"]}, READERS) is None


def test_an_entry_with_a_broken_pattern_reports_only_the_pattern() -> None:
    assert entry_problem({"metric": "(", "labels": ["host"]}, READERS) == regex_problem("(")
    assert entry_problem("(?!x)", []) == regex_problem("(?!x)")


def test_drop_problems_point_at_the_entry() -> None:
    drop: list[Any] = ["go_.*", "up", {"labels": ["host"]}]
    assert drop_problems("hosts.a.modules.metrics.drop", drop, READERS) == [
        ("hosts.a.modules.metrics.drop.1", "metrics-drop", entry_problem("up", READERS)),
        (
            "hosts.a.modules.metrics.drop.2",
            "metrics-drop",
            entry_problem({"labels": ["host"]}, READERS),
        ),
    ]
    assert drop_problems("p", ["go_.*"], READERS) == []


def test_a_budget_counts_only_on_a_server(data: dict[str, Any]) -> None:
    metrics_of(data, "edge")["budget"] = {"disk": "1GB"}
    metrics_of(data, "central")["budget"] = {"series": 10}
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"node": {}}}
    assert budget_problems(manifest_from(data)) == [
        (
            "hosts.edge.modules.metrics.budget",
            "metrics-budget",
            "only role server keeps a store to measure; an agent ships its samples away",
        )
    ]
    metrics_of(data, "edge")["budget"] = {}
    assert budget_problems(manifest_from(data)) == []


def test_the_example_fleet_passes_with_its_budget_and_drop_list(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    assert metrics_of(data, "central")["budget"] == {"disk": "40GB", "series": 300000}
    assert len(metrics_of(data, "central")["drop"]) == 2
    assert check_once(manifest_from(data), modules) == []


def test_a_budget_on_an_agent_is_refused(data: dict[str, Any]) -> None:
    metrics_of(data, "edge")["budget"] = {"series": 1000}
    assert rules_hit(data) == {"metrics-budget"}


@pytest.mark.parametrize(
    "entry",
    [
        "up",
        "vm_new_timeseries_created_total",
        "node_memory_Swap.*",
        {"labels": ["host"]},
        {"metric": "node_filesystem_.*", "labels": ["mountpoint"]},
        "(?=x)",
        "[",
    ],
)
def test_a_drop_that_breaks_a_reader_or_re2_is_refused(data: dict[str, Any], entry: Any) -> None:
    metrics_of(data, "central")["drop"] = [entry]
    assert rules_hit(data) == {"metrics-drop"}


def test_an_agent_drop_list_is_checked_too(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "edge")["drop"] = ["go_.*", "up"]
    findings = [f for f in check_once(manifest_from(data), modules) if f.rule == "metrics-drop"]
    assert [f.path for f in findings] == ["hosts.edge.modules.metrics.drop.1"]


@pytest.mark.parametrize(
    "drop",
    [
        [{}],
        [""],
        [{"labels": []}],
        [{"labels": ["__name__"]}],
        [{"labels": ["a-b"]}],
        [{"metric": "x", "label": ["a"]}],
        ["x", "x"],
    ],
)
def test_the_schema_refuses_empty_or_misnamed_drop_entries(data: dict[str, Any], drop: Any) -> None:
    metrics_of(data, "central")["drop"] = drop
    assert rules_hit(data) == {"module-settings"}


@pytest.mark.parametrize(
    "budget",
    [{"disk": "0GB"}, {"disk": "5GiB"}, {"disk": 5}, {"series": 0}, {"series": "5"}, {"rows": 1}],
)
def test_the_schema_refuses_a_budget_it_cannot_read(data: dict[str, Any], budget: Any) -> None:
    metrics_of(data, "central")["budget"] = budget
    assert rules_hit(data) == {"module-settings"}


def test_readers_cover_alerts_dashboards_and_the_portal(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    manifest = manifest_from(data)
    alerts = {reader.where for reader in alert_readers(manifest, modules)}
    assert {"alert target-down", "alert metrics-store-budget", "alert web-down"} <= alerts
    boards = {reader.where for reader in dashboard_readers(manifest, modules)}
    assert "dashboard ayeops-health panel 22" in boards
    renders = FleetRender(manifest, modules)
    portal = {reader.where for reader in portal_readers(manifest, modules, renders)}
    assert {"portal query up", "portal range host_cpu"} <= portal


def test_without_grafana_or_portal_there_are_no_such_readers(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    for host in data["hosts"].values():
        for name in ("grafana", "portal", "auth", "ingress", "oncall", "autopilot", "mcp"):
            host.get("modules", {}).pop(name, None)
    manifest = manifest_from(data)
    assert dashboard_readers(manifest, modules) == []
    assert portal_readers(manifest, modules, FleetRender(manifest, modules)) == []


def test_the_store_scrape_job_renames_the_version_series_with_retention_and_budget(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    job = scrape_job(data, modules, "victoriametrics")
    assert job["metric_relabel_configs"] == info_relabel(
        {RETENTION_LABEL: "7776000", DISK_LABEL: "40000000000", SERIES_LABEL: "300000"}
    )
    job = scrape_job(plain(data), modules, "victoriametrics")
    assert job["metric_relabel_configs"] == info_relabel({RETENTION_LABEL: "7776000"})


def test_the_store_applies_the_drop_list_to_everything_it_ingests(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = render_once(manifest_from(data), modules, EXAMPLE_STAMP)
    assert yaml.safe_load(tree[f"central/{RELABEL}"]) == [
        {"action": "drop", "regex": "go_.*", "source_labels": ["__name__"]},
        {
            "action": "labeldrop",
            "if": '{__name__=~"http_request_duration_seconds_bucket"}',
            "regex": "path",
        },
    ]
    services = host_compose(manifest_from(data), "central", modules)["services"]
    store = services["victoriametrics"]
    assert store["command"][-1] == "-relabelConfig=/etc/victoriametrics/relabel.yaml"
    assert store["volumes"][-1] == "./metrics/relabel.yaml:/etc/victoriametrics/relabel.yaml:ro"
    agent = services["vmagent"]
    assert not any("relabelConfig" in part for part in agent["command"])
    assert not any("relabel" in volume for volume in agent["volumes"])


def test_without_a_drop_list_nothing_relabels(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = render_once(manifest_from(plain(data)), modules, EXAMPLE_STAMP)
    assert not any(path.endswith(RELABEL) for path in tree)
    services = host_compose(manifest_from(data), "central", modules)["services"]
    assert services["victoriametrics"]["command"][-1] == "-httpListenAddr=:8428"
    assert services["victoriametrics"]["volumes"] == ["victoriametrics-data:/storage"]


def test_an_agent_drops_before_shipping(data: dict[str, Any], modules: dict[str, Module]) -> None:
    metrics_of(data, "edge")["drop"] = ["go_.*"]
    services = host_compose(manifest_from(data), "edge", modules)["services"]
    agent = services["vmagent"]
    assert agent["command"][-1] == "-remoteWrite.relabelConfig=/etc/vmagent/relabel.yaml"
    assert agent["volumes"][-1] == "./metrics/relabel.yaml:/etc/vmagent/relabel.yaml:ro"
    assert "victoriametrics" not in services
    tree = render_once(manifest_from(data), modules, EXAMPLE_STAMP)
    assert yaml.safe_load(tree[f"edge/{RELABEL}"]) == [drop_rule("go_.*")]


def test_the_budget_alert_reads_the_declared_budgets_of_the_info_series(
    modules: dict[str, Module],
) -> None:
    alerts = {alert["name"]: alert for alert in modules["metrics"].alerts}
    assert alerts["metrics-store-budget"] == {
        "name": "metrics-store-budget",
        "setting": "budget",
        "title": "Metrics store over its budget",
        "expr": BUDGET,
        "for": "30m",
        "severity": "warning",
        "summary": "The metrics store on {{ .Labels.host }} is over its declared"
        " {{ .Labels.budget }} budget",
        "runbook": "metrics-store-budget",
        "dashboard": {"uid": "ayeops-health", "panel": 20},
    }


def test_the_forecast_compares_the_peak_at_retention_with_the_budget_or_the_disk(
    modules: dict[str, Module],
) -> None:
    alerts = {alert["name"]: alert for alert in modules["metrics"].alerts}
    assert alerts["metrics-store-forecast"] == {
        "name": "metrics-store-forecast",
        "title": "Metrics store outgrows its room before samples age out",
        "expr": FORECAST,
        "for": "6h",
        "severity": "warning",
        "summary": "At its current ingest rate the metrics store on {{ .Labels.host }} needs more"
        " than its disk budget, or than its disk, to hold retention plus 31 days of samples",
        "runbook": "metrics-store-forecast",
        "dashboard": {"uid": "ayeops-health", "panel": 20},
    }


def test_the_store_alerts_render_held_back_and_linked_to_the_size_panel(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    rules = rendered_rules(data, modules)
    for uid, expr in (
        ("aye-metrics-store-budget", BUDGET),
        ("aye-metrics-store-forecast", FORECAST),
    ):
        rule = rules[uid]
        query = rule["data"][0]["model"]["expr"]
        assert query.startswith(f"({expr}) unless on (host) (")
        assert rule["labels"]["severity"] == "warning"
        assert rule["noDataState"] == "OK"
        assert rule["annotations"]["__dashboardUid__"] == "ayeops-health"
        assert rule["annotations"]["__panelId__"] == "20"


def test_without_a_budget_only_the_forecast_renders(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    rules = rendered_rules(plain(data), modules)
    assert "aye-metrics-store-budget" not in rules
    assert "aye-metrics-store-forecast" in rules


def test_the_store_catalog_entry_names_the_store_alerts(modules: dict[str, Module]) -> None:
    entry = modules["metrics"].catalog["victoriametrics"]
    assert entry["alerts"] == ["target-down", "metrics-store-budget", "metrics-store-forecast"]
    assert {"vm_data_size_bytes", "vm_cache_entries", "vm_new_timeseries_created_total"} <= set(
        entry["metrics"]
    )


def test_board_readers_take_the_metric_queries_of_every_panel_and_nested_row() -> None:
    sql = {"type": "grafana-postgresql-datasource", "uid": "pg"}
    board = {
        "panels": [
            {"id": 1, "targets": [{"expr": "up"}, {"expr": ""}, {"rawSql": "SELECT 1"}]},
            {"id": 2, "datasource": sql, "targets": [{"expr": "x"}]},
            {
                "id": 3,
                "type": "row",
                "panels": [
                    {
                        "id": 4,
                        "datasource": sql,
                        "targets": [{"expr": "y", "datasource": {"type": "prometheus"}}],
                    },
                    {"id": 5, "targets": [{"expr": "z", "datasource": {"type": "loki"}}]},
                    {"id": 6, "targets": [{"expr": "w", "datasource": "victoriametrics"}]},
                ],
            },
        ]
    }
    assert board_readers("dashboard b", board) == [
        Reader("dashboard b panel 1", "up"),
        Reader("dashboard b panel 4", "y"),
        Reader("dashboard b panel 6", "w"),
    ]
    assert board_readers("dashboard b", {}) == []
    junk = [1, {"id": 7, "targets": "up", "panels": {"a": 1}}, {"id": 8, "targets": [2]}]
    assert board_readers("dashboard j", {"panels": junk}) == []
    assert board_readers("dashboard j", {"panels": "x"}) == []


AGENTS_TOKEN = "%{AYE_METRICS_WRITE_TOKEN}"
CENTRAL_WRITE = "http://10.8.0.1:8428/api/v1/write"
PROXIED = {"url": "https://metrics.example.com/api/v1/write", "token_env": "AYE_CENTRAL_TOKEN"}


def test_a_host_target_writes_to_its_address_with_a_token_only_behind_ingest_auth(
    data: dict[str, Any],
) -> None:
    assert host_target(manifest_from(data), "central", "AYE_T") == Target(CENTRAL_WRITE, "AYE_T")
    metrics_of(data, "central")["ingest_auth"] = False
    assert host_target(manifest_from(data), "central", "AYE_T") == Target(CENTRAL_WRITE)
    del data["hosts"]["central"]["address"]
    assert host_target(manifest_from(data), "central", "AYE_T") == Target(
        "http://central:8428/api/v1/write"
    )
    assert host_target(manifest_from(data), "web", "AYE_T") == Target(
        "http://web:8428/api/v1/write"
    )
    data["hosts"]["attic"] = {"arch": "amd64", "address": "10.8.0.9", "modules": {"node": {}}}
    assert host_target(manifest_from(data), "attic", "AYE_T") == Target(
        "http://10.8.0.9:8428/api/v1/write"
    )


def test_a_url_target_carries_its_own_credential_names(data: dict[str, Any]) -> None:
    manifest = manifest_from(data)
    assert target_of(manifest, {"url": "https://m.example/api/v1/write"}, "AYE_T") == Target(
        "https://m.example/api/v1/write", "", "", ""
    )
    named = {"url": "https://m.example/w", "token_env": "AYE_M"}
    assert target_of(manifest, named, "AYE_T") == Target("https://m.example/w", "AYE_M", "", "")
    basic = {"url": "https://m.example/w", "user": "1234", "password_env": "AYE_P"}
    assert target_of(manifest, basic, "AYE_T") == Target("https://m.example/w", "", "1234", "AYE_P")
    assert target_of(manifest, {"host": "central"}, "AYE_T") == Target(CENTRAL_WRITE, "AYE_T")


def test_ship_targets_are_remote_write_or_the_local_store_then_the_mirror(
    data: dict[str, Any],
) -> None:
    manifest = manifest_from(data)
    local = Target("http://victoriametrics:8428/api/v1/write")
    mirror = {"url": "https://m.example/w", "token_env": "AYE_M"}
    assert ship_targets(manifest, {"role": "server"}) == [local]
    assert ship_targets(manifest, {"role": "server", "mirror": mirror}) == [
        local,
        Target("https://m.example/w", "AYE_M"),
    ]
    assert ship_targets(manifest, {"role": "agent", "remote_write": {"host": "central"}}) == [
        Target(CENTRAL_WRITE, "AYE_METRICS_WRITE_TOKEN")
    ]
    assert ship_targets(manifest, {"role": "server", "mirror": {"host": "central"}}) == [
        local,
        Target(CENTRAL_WRITE, "AYE_METRICS_MIRROR_TOKEN"),
    ]
    both = {"role": "agent", "remote_write": {"host": "central"}, "mirror": {"host": "central"}}
    assert ship_targets(manifest, both) == [
        Target(CENTRAL_WRITE, "AYE_METRICS_WRITE_TOKEN"),
        Target(CENTRAL_WRITE, "AYE_METRICS_MIRROR_TOKEN"),
    ]
    assert ship_targets(
        manifest, {"role": "server", "remote_write": {"url": "https://a.example/w"}}
    ) == [Target("https://a.example/w")]
    assert ship_targets(manifest, {"role": "agent", "mirror": mirror}) == []
    assert ship_targets(manifest, {}) == []


def test_a_secret_flag_names_its_variable_for_vmagent_and_an_empty_one_stays_plain() -> None:
    flag = secret_flag("-remoteWrite.bearerToken=", "AYE_T")
    assert flag == "-remoteWrite.bearerToken=%{AYE_T}"
    assert secret_flag("-remoteWrite.bearerToken=", "") == "-remoteWrite.bearerToken="


def test_ship_env_lists_each_credential_variable_of_the_targets_once() -> None:
    assert ship_env([]) == []
    assert ship_env([Target(CENTRAL_WRITE)]) == []
    basic = Target("https://m.example/w", "", "1234", "AYE_P")
    assert ship_env([basic, Target(CENTRAL_WRITE, "AYE_B")]) == ["AYE_B", "AYE_P"]
    assert ship_env([Target(CENTRAL_WRITE, "AYE_T"), Target("https://m.example/w", "AYE_T")]) == [
        "AYE_T"
    ]


def test_ship_flags_give_every_url_its_own_credential_or_an_empty_one() -> None:
    plain_target = Target("http://victoriametrics:8428/api/v1/write")
    assert ship_flags([]) == []
    assert ship_flags([plain_target]) == [
        "-remoteWrite.url=http://victoriametrics:8428/api/v1/write"
    ]
    token = Target(CENTRAL_WRITE, "AYE_METRICS_WRITE_TOKEN")
    assert ship_flags([token]) == [
        f"-remoteWrite.url={CENTRAL_WRITE}",
        f"-remoteWrite.bearerToken={AGENTS_TOKEN}",
    ]
    assert ship_flags([plain_target, token]) == [
        "-remoteWrite.url=http://victoriametrics:8428/api/v1/write",
        f"-remoteWrite.url={CENTRAL_WRITE}",
        "-remoteWrite.bearerToken=",
        f"-remoteWrite.bearerToken={AGENTS_TOKEN}",
    ]
    basic = Target("https://m.example/w", "", "1234", "AYE_P")
    assert ship_flags([token, basic]) == [
        f"-remoteWrite.url={CENTRAL_WRITE}",
        "-remoteWrite.url=https://m.example/w",
        f"-remoteWrite.bearerToken={AGENTS_TOKEN}",
        "-remoteWrite.bearerToken=",
        "-remoteWrite.basicAuth.username=",
        "-remoteWrite.basicAuth.username=1234",
        "-remoteWrite.basicAuth.password=",
        "-remoteWrite.basicAuth.password=%{AYE_P}",
    ]


@pytest.mark.parametrize(
    ("bind", "expected"),
    [
        ("127.0.0.1", True),
        ("127.0.0.2", True),
        ("::1", True),
        ("localhost", True),
        ("10.8.0.1", False),
        ("fd00::1", False),
        ("vpn.example", False),
    ],
)
def test_loopback_binds_are_the_loopback_addresses_and_localhost(bind: str, expected: bool) -> None:
    assert loopback(bind) is expected


def test_the_store_is_open_to_writes_when_it_exposes_8428_without_ingest_auth(
    data: dict[str, Any],
) -> None:
    assert open_ingest(manifest_from(data), "central") is False
    metrics_of(data, "central")["ingest_auth"] = False
    assert open_ingest(manifest_from(data), "central") is True
    assert open_ingest(manifest_from(data), "edge") is False
    data["hosts"]["central"]["public_bind"] = "127.0.0.1"
    assert open_ingest(manifest_from(data), "central") is False
    del data["hosts"]["central"]["public_bind"]
    assert open_ingest(manifest_from(data), "central") is False
    data["hosts"]["central"]["public_bind"] = "10.8.0.1"
    metrics_of(data, "central")["expose"] = []
    assert open_ingest(manifest_from(data), "central") is False
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"node": {}}}
    assert open_ingest(manifest_from(data), "attic") is False


def test_ingest_auth_counts_only_on_a_server(data: dict[str, Any]) -> None:
    metrics_of(data, "edge")["ingest_auth"] = True
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"node": {}}}
    assert ingest_problems(manifest_from(data)) == [
        (
            "hosts.edge.modules.metrics.ingest_auth",
            "metrics-ingest-auth",
            "only role server takes writes; an agent writes to its remote_write target",
        )
    ]
    metrics_of(data, "edge")["ingest_auth"] = False
    assert ingest_problems(manifest_from(data)) == []


def test_an_open_store_warns_unless_a_reason_waives_it(data: dict[str, Any]) -> None:
    assert ingest_warnings(manifest_from(data)) == []
    metrics_of(data, "central")["ingest_auth"] = False
    assert ingest_warnings(manifest_from(data)) == [
        (
            "hosts.central.modules.metrics",
            "metrics-ingest-auth",
            "anyone who reaches 10.8.0.1:8428 may write, delete and snapshot this store:"
            " set ingest_auth: true for a write token, or without_auth: <why>",
        )
    ]
    metrics_of(data, "central")["without_auth"] = "a lab fleet on one switch"
    assert ingest_warnings(manifest_from(data)) == []


@pytest.mark.parametrize(
    ("interval", "seconds"), [("1s", 1), ("90s", 90), ("2m", 120), ("10m", 600), ("0s", 0)]
)
def test_a_scrape_interval_reads_as_seconds(interval: str, seconds: int) -> None:
    assert scrape_seconds(interval) == seconds


@pytest.mark.parametrize("interval", ["1s", "15s", "1m", "119s", "120s", "2m"])
def test_a_scrape_interval_up_to_two_minutes_passes(data: dict[str, Any], interval: str) -> None:
    metrics_of(data, "edge")["scrape_interval"] = interval
    data["hosts"]["edge"]["modules"]["probes"] = {"internet_interval": interval}
    assert interval_problems(manifest_from(data)) == []


def interval_message(interval: str) -> str:
    return (
        f"{interval} is outside 1s to 2m: the alerts judge a host by a sample younger than 3"
        " minutes and rates over 5 minutes, so with a longer interval they never fire"
    )


@pytest.mark.parametrize("interval", ["0s", "0m", "121s", "3m", "10m"])
def test_a_scrape_interval_the_alerts_cannot_see_through_is_refused(
    data: dict[str, Any], interval: str
) -> None:
    probes = {"internet_interval": interval}
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"probes": probes}}
    data["hosts"]["central"]["modules"]["probes"] = probes
    data["hosts"]["edge"]["modules"]["probes"] = probes
    metrics_of(data, "edge")["scrape_interval"] = interval
    assert interval_problems(manifest_from(data)) == [
        *(
            (
                f"hosts.{host}.modules.probes.internet_interval",
                "scrape-interval",
                interval_message(interval),
            )
            for host in ("attic", "central")
        ),
        (
            "hosts.edge.modules.metrics.scrape_interval",
            "scrape-interval",
            interval_message(interval),
        ),
        (
            "hosts.edge.modules.probes.internet_interval",
            "scrape-interval",
            interval_message(interval),
        ),
    ]


def test_queries_up_to_the_length_the_store_reads_pass() -> None:
    assert QUERY_BYTES == 256 * 1024
    assert query_problems({}) == []
    assert query_problems({"a": "x" * QUERY_BYTES}) == []


def test_longer_queries_are_refused_by_name_with_the_longest_measured_in_bytes() -> None:
    queries = {
        "e": "x" * (QUERY_BYTES + 2),
        "d": "x" * QUERY_BYTES,
        "c": "\u00e9" * (QUERY_BYTES // 2 + 2),
        "b": "x" * (QUERY_BYTES + 1),
        "a": "x" * (QUERY_BYTES + 3),
    }
    assert query_problems(queries) == [
        (
            "alerting",
            "alert-query-length",
            "the rendered queries of a, b, c and 1 more are longer than the 262144 bytes the"
            " metrics store reads (c: 262148), so they would never fire: give hosts the same"
            " maintenance windows, in a profile, or fewer of them",
        )
    ]


def test_a_host_writes_to_the_stores_its_targets_name(data: dict[str, Any]) -> None:
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"node": {}}}
    manifest = manifest_from(data)
    assert writes_to(manifest, "central", "central") is True
    assert writes_to(manifest, "edge", "central") is True
    assert writes_to(manifest, "central", "edge") is False
    assert writes_to(manifest, "attic", "central") is False
    metrics_of(data, "central")["remote_write"] = {"url": "https://m.example/api/v1/write"}
    assert writes_to(manifest_from(data), "central", "central") is False
    metrics_of(data, "edge")["remote_write"] = {"url": "https://m.example/api/v1/write"}
    assert writes_to(manifest_from(data), "edge", "central") is False
    metrics_of(data, "edge")["mirror"] = {"host": "central"}
    assert writes_to(manifest_from(data), "edge", "central") is True
    metrics_of(data, "edge")["mirror"] = {"url": CENTRAL_WRITE, "token_env": "AYE_T"}
    assert writes_to(manifest_from(data), "edge", "central") is True


def test_the_ingest_token_of_a_host_is_named_after_it() -> None:
    assert ingest_env("edge") == "AYE_METRICS_INGEST_TOKEN_EDGE"
    assert ingest_env("web-1-eu") == "AYE_METRICS_INGEST_TOKEN_WEB_1_EU"


def test_every_host_that_writes_to_a_server_is_an_agent_with_its_own_forced_labels(
    data: dict[str, Any],
) -> None:
    agent = {"role": "agent", "remote_write": {"host": "central"}}
    data["hosts"]["web-1"] = {"arch": "amd64", "group": "web", "modules": {"metrics": agent}}
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"node": {}}}
    metrics_of(data, "central")["ingest_hosts"] = ["shop", "lab"]
    store = "http://victoriametrics:8428/?extra_label=host="
    assert ingest_agents(manifest_from(data), "central") == [
        {
            "host": "edge",
            "env": "AYE_METRICS_INGEST_TOKEN_EDGE",
            "url": f"{store}edge&extra_label=project=acme",
        },
        {
            "host": "web-1",
            "env": "AYE_METRICS_INGEST_TOKEN_WEB_1",
            "url": f"{store}web-1&extra_label=project=acme&extra_label=group=web",
        },
        {"host": "lab", "env": "AYE_METRICS_INGEST_TOKEN_LAB", "url": f"{store}lab"},
        {"host": "shop", "env": "AYE_METRICS_INGEST_TOKEN_SHOP", "url": f"{store}shop"},
    ]


def test_only_a_server_with_ingest_auth_has_agents_with_tokens(data: dict[str, Any]) -> None:
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"node": {}}}
    assert ingest_agents(manifest_from(data), "attic") == []
    metrics_of(data, "edge")["ingest_auth"] = True
    metrics_of(data, "edge")["ingest_hosts"] = ["lab"]
    assert ingest_agents(manifest_from(data), "edge") == []
    metrics_of(data, "central")["ingest_auth"] = False
    assert ingest_agents(manifest_from(data), "central") == []


def test_ingest_hosts_have_no_token_through_a_target_and_need_ingest_auth(
    data: dict[str, Any],
) -> None:
    metrics_of(data, "central")["ingest_hosts"] = ["lab", "edge", "central"]
    path = "hosts.central.modules.metrics.ingest_hosts"
    rule = "metrics-ingest-auth"
    itself = (path, rule, "central is this server, which writes to its own store without a token")
    known = (path, rule, "edge already gets a token through its remote_write or mirror")
    assert ingest_problems(manifest_from(data)) == [known, itself]
    metrics_of(data, "edge")["remote_write"] = PROXIED
    assert ingest_problems(manifest_from(data)) == [itself]
    metrics_of(data, "edge")["mirror"] = {"host": "central"}
    assert ingest_problems(manifest_from(data)) == [known, itself]
    metrics_of(data, "central")["ingest_auth"] = False
    assert ingest_problems(manifest_from(data)) == [
        (path, rule, f"{name} gets a token only with ingest_auth: true")
        for name in ("lab", "edge", "central")
    ]


def test_a_named_host_of_the_manifest_is_an_agent_with_all_its_labels_forced(
    data: dict[str, Any],
) -> None:
    metrics_of(data, "edge")["remote_write"] = PROXIED
    data["hosts"]["edge"]["group"] = "shops"
    metrics_of(data, "central")["ingest_hosts"] = ["lab", "edge"]
    store = "http://victoriametrics:8428/?extra_label=host="
    assert ingest_agents(manifest_from(data), "central") == [
        {
            "host": "edge",
            "env": "AYE_METRICS_INGEST_TOKEN_EDGE",
            "url": f"{store}edge&extra_label=project=acme&extra_label=group=shops",
        },
        {"host": "lab", "env": "AYE_METRICS_INGEST_TOKEN_LAB", "url": f"{store}lab"},
    ]


def test_only_the_settings_of_a_server_with_ingest_auth_give_tokens(data: dict[str, Any]) -> None:
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"node": {}}}
    metrics_of(data, "edge")["ingest_auth"] = True
    manifest = manifest_from(data)
    assert ingest_settings(manifest, "attic") is None
    assert ingest_settings(manifest, "edge") is None
    found = ingest_settings(manifest, "central")
    assert found is not None
    assert (found["role"], found["ingest_hosts"]) == ("server", [])
    metrics_of(data, "central")["ingest_auth"] = False
    assert ingest_settings(manifest_from(data), "central") is None


def test_the_url_targets_of_a_host_are_its_targets_that_name_no_host(data: dict[str, Any]) -> None:
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"node": {}}}
    assert url_targets(manifest_from(data), "attic") == {}
    assert url_targets(manifest_from(data), "edge") == {}
    metrics_of(data, "edge")["mirror"] = PROXIED
    assert url_targets(manifest_from(data), "edge") == {"mirror": PROXIED}
    other = {"url": "https://m.example/api/v1/write"}
    metrics_of(data, "edge")["remote_write"] = other
    assert url_targets(manifest_from(data), "edge") == {"remote_write": other, "mirror": PROXIED}


def test_a_host_reports_to_a_store_it_names_or_one_that_names_it_and_it_reaches_by_url(
    data: dict[str, Any],
) -> None:
    assert reports_to(manifest_from(data), "edge", "central") is True
    metrics_of(data, "edge")["remote_write"] = PROXIED
    assert reports_to(manifest_from(data), "edge", "central") is False
    metrics_of(data, "central")["ingest_hosts"] = ["edge"]
    assert reports_to(manifest_from(data), "edge", "central") is True
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"node": {}}}
    metrics_of(data, "central")["ingest_hosts"] = ["attic"]
    assert reports_to(manifest_from(data), "attic", "central") is False
    assert reports_to(manifest_from(data), "edge", "attic") is False


def test_a_url_with_a_token_warns_while_no_store_of_the_manifest_knows_the_host(
    data: dict[str, Any],
) -> None:
    data["hosts"]["attic"] = {"arch": "amd64", "modules": {"node": {}}}
    metrics_of(data, "edge")["remote_write"] = {"url": "https://m.example/api/v1/write"}
    metrics_of(data, "edge")["mirror"] = PROXIED
    assert unnamed_targets(manifest_from(data), "edge") == ["mirror"]
    assert ingest_warnings(manifest_from(data)) == [
        (
            "hosts.edge.modules.metrics.mirror",
            "metrics-ingest-auth",
            "if this url leads to central, edge gets 401 there: name it in the ingest_hosts of"
            " that server and copy its AYE_METRICS_INGEST_TOKEN_EDGE into AYE_CENTRAL_TOKEN; if it"
            " leads to another store, say so with without_auth: <why>",
        )
    ]
    metrics_of(data, "edge")["without_auth"] = "the store of the customer"
    assert ingest_warnings(manifest_from(data)) == []
    del metrics_of(data, "edge")["without_auth"]
    metrics_of(data, "central")["ingest_hosts"] = ["edge"]
    assert unnamed_targets(manifest_from(data), "edge") == []


def test_a_url_with_a_token_passes_without_another_store_that_takes_tokens(
    data: dict[str, Any],
) -> None:
    metrics_of(data, "edge")["mirror"] = PROXIED
    assert unnamed_targets(manifest_from(data), "edge") == []
    metrics_of(data, "central")["remote_write"] = PROXIED
    assert unnamed_targets(manifest_from(data), "central") == []
    metrics_of(data, "edge")["remote_write"] = PROXIED
    assert unnamed_targets(manifest_from(data), "edge") == ["remote_write", "mirror"]
    metrics_of(data, "central")["ingest_auth"] = False
    assert unnamed_targets(manifest_from(data), "edge") == []


def test_the_warning_names_every_other_store_that_takes_tokens(data: dict[str, Any]) -> None:
    metrics_of(data, "edge")["remote_write"] = PROXIED
    data["hosts"]["attic"] = {
        "arch": "amd64",
        "modules": {"metrics": {"role": "server", "ingest_auth": True}},
    }
    ((_, _, message),) = ingest_warnings(manifest_from(data))
    assert message.startswith("if this url leads to attic or central, edge gets 401 there: ")
    metrics_of(data, "edge")["remote_write"] = {"host": "central"}
    metrics_of(data, "central")["remote_write"] = PROXIED
    ((path, _, message),) = ingest_warnings(manifest_from(data))
    assert path == "hosts.central.modules.metrics.remote_write"
    assert message.startswith("if this url leads to attic, central gets 401 there: ")
