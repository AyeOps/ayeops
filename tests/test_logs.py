from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from ayeops.logs import (
    authenticated,
    compose_project,
    logs_auth_warnings,
    loki_server,
    open_logs,
    push_token_env,
    token_server,
)
from ayeops.manifest import Manifest
from ayeops.permissions import host_generated
from ayeops.registry import Module
from ayeops.render import host_compose
from tests.conftest import (
    check_once,
    manifest_from,
    pinned,
    render_once,
    rules_hit,
    tag_of,
    warnings_hit,
)

WAIVED = "the log store listens on a lab switch only"


def compose_of(data: dict[str, Any], host: str, modules: dict[str, Module]) -> dict[str, Any]:
    return host_compose(manifest_from(data), host, modules)


def tree_of(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, str]:
    return render_once(manifest_from(data), modules)


def edge_logs(data: dict[str, Any]) -> dict[str, Any]:
    settings: dict[str, Any] = data["hosts"]["edge"]["modules"]["logs"]
    return settings


def central_logs(data: dict[str, Any]) -> dict[str, Any]:
    settings: dict[str, Any] = data["hosts"]["central"]["modules"]["logs"]
    return settings


def logs_on_edge(data: dict[str, Any]) -> None:
    data["hosts"]["central"]["modules"]["logs"] = {"role": "agent", "push": {"host": "edge"}}
    data["hosts"]["edge"]["address"] = "10.8.0.2"
    data["hosts"]["edge"]["public_bind"] = "10.8.0.2"
    edge_logs(data).clear()
    edge_logs(data).update(expose=[3100], ingest_auth=True)


def test_server_runs_loki_and_alloy_and_agent_runs_only_alloy(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    central = compose_of(data, "central", modules)
    edge = compose_of(data, "edge", modules)
    assert {"loki", "alloy"} <= set(central["services"])
    assert "loki-data" in central["volumes"]
    assert "alloy" in edge["services"]
    assert "loki" not in edge["services"]
    assert "loki-data" not in edge["volumes"]


def test_loki_listens_on_the_private_address_and_alloy_on_localhost(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    central_logs(data)["ingest_auth"] = False
    central = compose_of(data, "central", modules)["services"]
    assert central["loki"]["ports"] == ["10.8.0.1:3100:3100"]
    assert "loki-auth" not in central
    assert central["alloy"]["ports"] == ["127.0.0.1:12345:12345"]


def test_loki_without_expose_stays_on_localhost(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    central_logs(data)["expose"] = []
    data["hosts"]["edge"]["modules"]["logs"]["push"] = {"url": "https://logs.example/push"}
    central = compose_of(data, "central", modules)["services"]
    assert central["loki-auth"]["ports"] == ["127.0.0.1:3100:3100"]
    central_logs(data)["ingest_auth"] = False
    central = compose_of(data, "central", modules)["services"]
    assert central["loki"]["ports"] == ["127.0.0.1:3100:3100"]


def test_retention_reaches_the_loki_compactor(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    data["hosts"]["central"]["modules"]["logs"]["retention"] = "14d"
    config = yaml.safe_load(tree_of(data, modules)["central/logs/loki.yaml"])
    assert config["limits_config"]["retention_period"] == "14d"
    assert config["compactor"]["retention_enabled"] is True
    assert config["server"]["log_level"] == "warn"


def test_loki_config_is_written_only_on_the_server(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = tree_of(data, modules)
    assert "central/logs/loki.yaml" in tree
    assert "edge/logs/loki.yaml" not in tree
    assert "edge/logs/config.alloy" in tree


def test_agent_pushes_to_the_central_address_with_its_host_label(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    config = tree_of(data, modules)["edge/logs/config.alloy"]
    assert 'url = "http://10.8.0.1:3100/loki/api/v1/push"' in config
    assert 'external_labels = {host = "edge", project = "acme"}' in config


def test_server_pushes_to_its_own_loki(data: dict[str, Any], modules: dict[str, Module]) -> None:
    config = tree_of(data, modules)["central/logs/config.alloy"]
    assert 'url = "http://loki:3100/loki/api/v1/push"' in config


def test_push_url_is_used_as_given(data: dict[str, Any], modules: dict[str, Module]) -> None:
    edge_logs(data)["push"] = {"url": "https://logs.example/loki/api/v1/push"}
    config = tree_of(data, modules)["edge/logs/config.alloy"]
    assert 'url = "https://logs.example/loki/api/v1/push"' in config


def test_alloy_ships_only_the_compose_projects_declared_for_the_host(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = tree_of(data, modules)
    assert 'regex         = "acme-apps|acme-central"' in tree["central/logs/config.alloy"]
    assert 'regex         = "acme-edge"' in tree["edge/logs/config.alloy"]


def test_declared_compose_name_overrides_the_file(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    data["hosts"]["central"]["compose"] = [{"file": "apps/web.compose.yaml", "name": "shop"}]
    config = tree_of(data, modules)["central/logs/config.alloy"]
    assert 'regex         = "acme-central|shop"' in config


def test_compose_file_without_name_ships_its_directory_project(tmp_path: Path) -> None:
    (tmp_path / "Shop.App").mkdir()
    (tmp_path / "Shop.App" / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (tmp_path / "named.yaml").write_text("name: billing\nservices: {}\n", encoding="utf-8")
    manifest = Manifest({"project": "acme", "hosts": {}}, tmp_path)
    assert compose_project(manifest, "Shop.App/compose.yaml", "") == "shopapp"
    assert compose_project(manifest, "named.yaml", "") == "billing"
    assert compose_project(manifest, "named.yaml", "declared") == "declared"


def test_projects_setting_replaces_the_declared_list_but_keeps_the_own_stack(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    data["hosts"]["central"]["modules"]["logs"]["projects"] = ["billing", "acme-apps"]
    config = tree_of(data, modules)["central/logs/config.alloy"]
    assert 'regex         = "acme-apps|acme-central|billing"' in config


def test_alloy_maps_docker_metadata_to_the_four_labels(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    config = tree_of(data, modules)["central/logs/config.alloy"]
    for label in ("compose_project", "compose_service", "container"):
        assert f'target_label  = "{label}"' in config
    assert 'values = ["running"]' in config
    assert "host = " in config


def test_journald_is_shipped_only_where_enabled_and_drops_container_lines(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = tree_of(data, modules)
    edge = tree["edge/logs/config.alloy"]
    assert 'loki.source.journal "system"' in edge
    assert '"__journal_container_id"' in edge
    assert 'loki.source.journal "system"' not in tree["central/logs/config.alloy"]
    volumes = compose_of(data, "edge", modules)["services"]["alloy"]["volumes"]
    assert "/var/log/journal:/var/log/journal:ro" in volumes
    central = compose_of(data, "central", modules)["services"]["alloy"]["volumes"]
    assert "/var/log/journal:/var/log/journal:ro" not in central


def test_alloy_reads_the_docker_socket_read_only(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    volumes = compose_of(data, "edge", modules)["services"]["alloy"]["volumes"]
    assert "/var/run/docker.sock:/var/run/docker.sock:ro" in volumes


def test_vmagent_scrapes_loki_on_the_server_and_alloy_everywhere(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = tree_of(data, modules)
    jobs = {
        host: {
            j["job_name"]
            for j in yaml.safe_load(tree[f"{host}/vmagent/scrape.yaml"])["scrape_configs"]
        }
        for host in ("central", "edge")
    }
    assert {"loki", "loki-auth", "alloy"} <= jobs["central"]
    assert "alloy" in jobs["edge"]
    assert "loki" not in jobs["edge"]


def test_grafana_gets_a_loki_datasource_next_to_loki(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = tree_of(data, modules)
    source = yaml.safe_load(tree["central/grafana/provisioning/datasources/loki.yaml"])
    assert source["datasources"] == [
        {
            "name": "Loki",
            "uid": "loki",
            "type": "loki",
            "access": "proxy",
            "url": "http://loki:3100",
            "isDefault": False,
            "editable": False,
            "jsonData": {"maxLines": 1000},
        }
    ]


def test_grafana_reaches_loki_on_another_host_by_its_address(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    logs_on_edge(data)
    edge_logs(data)["ingest_auth"] = False
    tree = tree_of(data, modules)
    source = yaml.safe_load(tree["central/grafana/provisioning/datasources/loki.yaml"])
    assert source["datasources"][0]["url"] == "http://10.8.0.2:3100"
    assert source["datasources"][0]["jsonData"] == {"maxLines": 1000}
    assert "secureJsonData" not in source["datasources"][0]
    assert "AYE_LOGS_" not in tree["central/.env.example"]
    assert rules_hit(data) == set()


def test_a_remote_reader_sends_the_query_token_of_the_log_server(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    logs_on_edge(data)
    manifest = manifest_from(data)
    assert (loki_server(manifest, "central"), token_server(manifest, "central")) == ("edge", "edge")
    assert (loki_server(manifest, "edge"), token_server(manifest, "edge")) == ("edge", "")
    tree = tree_of(data, modules)
    (source,) = yaml.safe_load(tree["central/grafana/provisioning/datasources/loki.yaml"])[
        "datasources"
    ]
    assert source["jsonData"] == {"maxLines": 1000, "httpHeaderName1": "Authorization"}
    assert source["secureJsonData"] == {"httpHeaderValue1": "Bearer ${AYE_LOGS_READ_TOKEN}"}
    read = "${AYE_LOGS_READ_TOKEN:?set AYE_LOGS_READ_TOKEN}"
    services = compose_of(data, "central", modules)["services"]
    assert services["grafana"]["environment"]["AYE_LOGS_READ_TOKEN"] == read
    assert services["autopilot"]["environment"]["AYE_AUTOPILOT_LOKI_TOKEN"] == read
    copies = {
        item.env: (item.format, item.source)
        for item in host_generated(manifest, modules, "central")
        if item.env.startswith("AYE_LOGS_")
    }
    assert copies == {
        "AYE_LOGS_READ_TOKEN": ("copy", "AYE_LOGS_QUERY_TOKEN on edge"),
        "AYE_LOGS_WRITE_TOKEN": ("copy", "AYE_LOGS_INGEST_TOKEN on edge"),
    }
    assert rules_hit(data) == set()


def test_a_reader_next_to_loki_needs_no_token(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    services = compose_of(data, "central", modules)["services"]
    assert "AYE_LOGS_READ_TOKEN" not in services["grafana"]["environment"]
    assert "AYE_AUTOPILOT_LOKI_TOKEN" not in services["autopilot"]["environment"]
    assert services["autopilot"]["environment"]["AYE_AUTOPILOT_LOKI_URL"] == "http://loki:3100"


def test_no_log_server_needs_no_token(data: dict[str, Any]) -> None:
    del data["hosts"]["central"]["modules"]["logs"]
    del data["hosts"]["edge"]["modules"]["logs"]
    manifest = manifest_from(data)
    assert (loki_server(manifest, "central"), token_server(manifest, "central")) == (None, "")


def test_vmauth_answers_the_loki_port_and_loki_publishes_nothing(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    central = compose_of(data, "central", modules)["services"]
    assert "ports" not in central["loki"]
    door = central["loki-auth"]
    assert tag_of(door["image"]) == pinned("logs", "victoriametrics/vmauth")
    assert door["image"] == central["vmauth"]["image"]
    assert door["command"] == [
        "-auth.config=/etc/vmauth/auth.yaml",
        "-httpListenAddr=:3100",
        "-httpInternalListenAddr=:8426",
        "-pprofAuthKey=file:///proc/sys/kernel/random/uuid",
    ]
    assert door["environment"] == {
        "AYE_LOGS_INGEST_TOKEN": "${AYE_LOGS_INGEST_TOKEN:?set AYE_LOGS_INGEST_TOKEN}",
        "AYE_LOGS_QUERY_TOKEN": "${AYE_LOGS_QUERY_TOKEN:?set AYE_LOGS_QUERY_TOKEN}",
    }
    assert door["ports"] == ["10.8.0.1:3100:3100"]
    assert door["volumes"] == ["./logs/loki-auth.yaml:/etc/vmauth/auth.yaml:ro"]
    assert (door["read_only"], door["cap_drop"]) == (True, ["ALL"])
    assert door["depends_on"] == {"loki": {"condition": "service_healthy"}}
    assert door["healthcheck"]["test"][-1] == "http://127.0.0.1:8426/health"


def routes_of(user: dict[str, Any]) -> list[str]:
    assert {entry["url_prefix"] for entry in user["url_map"]} == {"http://loki:3100"}
    return [path for entry in user["url_map"] for path in entry["src_paths"]]


def reaches(user: dict[str, Any], path: str) -> bool:
    return any(re.fullmatch(pattern, path) for pattern in routes_of(user))


def test_each_log_token_opens_its_own_paths_and_nothing_deletes_or_stops_loki(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    config = yaml.safe_load(tree_of(data, modules)["central/logs/loki-auth.yaml"])
    agents, readers = config["users"]
    assert (agents["name"], agents["bearer_token"]) == ("agents", "%{AYE_LOGS_INGEST_TOKEN}")
    assert (readers["name"], readers["bearer_token"]) == ("readers", "%{AYE_LOGS_QUERY_TOKEN}")
    assert routes_of(agents) == ["/loki/api/v1/push"]
    assert routes_of(config["unauthorized_user"]) == ["/ready"]
    for path in (
        "query",
        "query_range",
        "series",
        "labels",
        "label/host/values",
        "index/stats",
        "index/volume",
        "index/volume_range",
        "patterns",
        "detected_labels",
        "detected_fields",
        "detected_field/level/values",
        "status/buildinfo",
    ):
        assert reaches(readers, f"/loki/api/v1/{path}"), path
    for path in (
        "/loki/api/v1/push",
        "/loki/api/v1/delete",
        "/loki/api/v1/rules",
        "/ingester/shutdown",
        "/config",
        "/metrics",
    ):
        assert not reaches(readers, path), path


def test_loki_refuses_delete_requests(data: dict[str, Any], modules: dict[str, Module]) -> None:
    for ingest_auth in (True, False):
        central_logs(data)["ingest_auth"] = ingest_auth
        config = yaml.safe_load(tree_of(data, modules)["central/logs/loki.yaml"])
        assert config["limits_config"]["deletion_mode"] == "disabled"


def test_the_server_drops_what_loki_logs_about_refused_deletes_on_every_query(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = tree_of(data, modules)
    central, edge = tree["central/logs/config.alloy"], tree["edge/logs/config.alloy"]
    source = central.split('loki.source.docker "containers" {')[1].split("\n}\n")[0]
    assert "forward_to       = [loki.process.containers.receiver]" in source
    stage = central.split('loki.process "containers" {')[1].split("\n}\n")[0]
    assert "forward_to = [loki.write.central.receiver]" in stage
    assert 'selector = "{compose_service=\\"loki\\"}"' in stage
    assert 'expression = "deletion is not available for this tenant"' in stage
    assert "loki.process" not in edge
    assert "forward_to       = [loki.write.central.receiver]" in edge


def test_an_agent_pushes_with_the_token_of_its_log_server(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = tree_of(data, modules)
    assert 'bearer_token = sys.env("AYE_LOGS_WRITE_TOKEN")' in tree["edge/logs/config.alloy"]
    assert "bearer_token" not in tree["central/logs/config.alloy"]
    assert "AYE_LOGS_WRITE_TOKEN=replace-me\n" in tree["edge/.env.example"]
    assert "AYE_LOGS_INGEST_TOKEN=replace-me\n" in tree["central/.env.example"]
    alloy = compose_of(data, "edge", modules)["services"]["alloy"]
    assert alloy["environment"] == {
        "AYE_LOGS_WRITE_TOKEN": "${AYE_LOGS_WRITE_TOKEN:?set AYE_LOGS_WRITE_TOKEN}"
    }
    assert "environment" not in compose_of(data, "central", modules)["services"]["alloy"]
    manifest = manifest_from(data)
    found = {
        (host, item.env): (item.format, item.size, item.source)
        for host in ("central", "edge")
        for item in host_generated(manifest, modules, host)
        if item.env.startswith("AYE_LOGS_")
    }
    assert found == {
        ("central", "AYE_LOGS_INGEST_TOKEN"): ("hex", 32, ""),
        ("central", "AYE_LOGS_QUERY_TOKEN"): ("hex", 32, ""),
        ("edge", "AYE_LOGS_WRITE_TOKEN"): ("copy", None, "AYE_LOGS_INGEST_TOKEN on central"),
    }


def test_without_ingest_auth_nobody_carries_a_log_token(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    central_logs(data)["ingest_auth"] = False
    tree = tree_of(data, modules)
    assert "central/logs/loki-auth.yaml" not in tree
    for host in ("central", "edge"):
        assert "AYE_LOGS_" not in tree[f"{host}/.env.example"]
        assert "bearer_token" not in tree[f"{host}/logs/config.alloy"]
        assert "loki-auth" not in tree[f"{host}/vmagent/scrape.yaml"]
        items = host_generated(manifest_from(data), modules, host)
        assert not any(item.env.startswith("AYE_LOGS_") for item in items)


def test_a_push_url_names_the_variable_of_its_own_token(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    edge_logs(data)["push"] = {"url": "https://logs.example/push", "token_env": "AYE_FAR_TOKEN"}
    assert rules_hit(data) == set()
    config = tree_of(data, modules)["edge/logs/config.alloy"]
    assert 'bearer_token = sys.env("AYE_FAR_TOKEN")' in config
    alloy = compose_of(data, "edge", modules)["services"]["alloy"]
    assert alloy["environment"] == {"AYE_FAR_TOKEN": "${AYE_FAR_TOKEN:?set AYE_FAR_TOKEN}"}
    edge_logs(data)["push"]["token_env"] = "lower"
    assert rules_hit(data) == {"module-settings"}


def test_the_push_token_follows_the_target(data: dict[str, Any]) -> None:
    manifest = manifest_from(data)
    assert authenticated(manifest, "central") is True
    assert authenticated(manifest, "edge") is False
    assert authenticated(manifest, "nowhere") is False
    token = "AYE_LOGS_WRITE_TOKEN"
    assert push_token_env(manifest, "edge", {"push": {"host": "central"}}) == token
    assert push_token_env(manifest, "central", {"push": {"host": "central"}}) == ""
    assert push_token_env(manifest, "central", {"push": None}) == ""
    assert push_token_env(manifest, "edge", {"push": {"host": "nowhere"}}) == ""
    assert push_token_env(manifest, "edge", {"push": {"url": "https://logs.example/push"}}) == ""


def test_an_open_log_store_warns_and_a_reason_silences_it(data: dict[str, Any]) -> None:
    assert "logs-ingest-auth" not in warnings_hit(data)
    central_logs(data)["ingest_auth"] = False
    assert "logs-ingest-auth" in warnings_hit(data)
    assert rules_hit(data) == set()
    central_logs(data)["without_auth"] = WAIVED
    assert "logs-ingest-auth" not in warnings_hit(data)
    assert rules_hit(data) == set()


def test_only_an_exposed_server_on_a_reachable_address_is_open(data: dict[str, Any]) -> None:
    assert open_logs(manifest_from(data), "central") is False
    central_logs(data)["ingest_auth"] = False
    assert open_logs(manifest_from(data), "central") is True
    assert open_logs(manifest_from(data), "edge") is False
    data["hosts"]["central"]["public_bind"] = "127.0.0.1"
    assert open_logs(manifest_from(data), "central") is False
    del data["hosts"]["central"]["public_bind"]
    assert open_logs(manifest_from(data), "central") is False
    data["hosts"]["central"]["public_bind"] = "10.8.0.1"
    central_logs(data)["expose"] = []
    assert open_logs(manifest_from(data), "central") is False
    del data["hosts"]["central"]["modules"]["logs"]
    assert open_logs(manifest_from(data), "central") is False


def test_the_warning_names_the_address_and_what_it_opens(data: dict[str, Any]) -> None:
    central_logs(data)["ingest_auth"] = False
    assert logs_auth_warnings(manifest_from(data)) == [
        (
            "hosts.central.modules.logs",
            "logs-ingest-auth",
            "anyone who reaches 10.8.0.1:3100 may read every log line of the fleet and push"
            " lines as any host: set ingest_auth: true for a push and a query token,"
            " or without_auth: <why>",
        )
    ]


def test_ingest_auth_on_a_logs_agent_is_refused(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    edge_logs(data)["ingest_auth"] = True
    (finding,) = check_once(manifest_from(data), modules)
    assert (finding.path, finding.rule, finding.message) == (
        "hosts.edge.modules.logs.ingest_auth",
        "logs-ingest-auth",
        "only role server takes logs; an agent pushes to its push target",
    )


@pytest.mark.parametrize("ingest_auth", [True, False])
def test_the_log_waiver_ends_only_while_the_store_is_open(
    data: dict[str, Any], modules: dict[str, Module], ingest_auth: bool
) -> None:
    central_logs(data)["ingest_auth"] = ingest_auth
    central_logs(data)["without_auth"] = {"reason": WAIVED, "until": "2027-01-31"}
    manifest = manifest_from(data)
    assert check_once(manifest, modules, date(2027, 1, 31)) == []
    ended = [(f.path, f.rule) for f in check_once(manifest, modules, date(2027, 2, 1))]
    waived = ("hosts.central.modules.logs.without_auth", "logs-ingest-auth")
    assert ended == ([] if ingest_auth else [waived])


def test_no_loki_datasource_without_a_logs_server(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    del data["hosts"]["central"]["modules"]["logs"]
    del data["hosts"]["edge"]["modules"]["logs"]
    tree = tree_of(data, modules)
    assert "central/grafana/provisioning/datasources/loki.yaml" not in tree
    assert "central/grafana/provisioning/datasources/victoriametrics.yaml" in tree


def test_logs_alerts_are_provisioned(data: dict[str, Any], modules: dict[str, Module]) -> None:
    rules = yaml.safe_load(
        tree_of(data, modules)["central/grafana/provisioning/alerting/rules.yaml"]
    )
    group = next(g for g in rules["groups"] if g["name"] == "logs")
    assert {r["uid"] for r in group["rules"]} == {
        "aye-logs-ingestion-errors",
        "aye-logs-shipping-failing",
    }


def test_agent_without_push_is_rejected(data: dict[str, Any]) -> None:
    del edge_logs(data)["push"]
    assert rules_hit(data) == {"logs-push-target"}


def test_push_target_must_expose_the_loki_port(data: dict[str, Any]) -> None:
    data["hosts"]["central"]["modules"]["logs"]["expose"] = []
    assert rules_hit(data) == {"logs-push-target"}


def test_push_target_must_run_a_logs_server(data: dict[str, Any]) -> None:
    central_logs(data).update(role="agent", ingest_auth=False)
    central_logs(data)["push"] = {"url": "https://logs.example/push"}
    assert rules_hit(data) == {"logs-push-target"}


def test_push_target_must_be_a_known_host(data: dict[str, Any]) -> None:
    edge_logs(data)["push"] = {"host": "nowhere"}
    assert rules_hit(data) == {"logs-push-target"}


def test_push_target_must_have_an_address(data: dict[str, Any]) -> None:
    for name in ("ingress", "auth", "portal"):
        del data["hosts"]["central"]["modules"][name]
    del data["hosts"]["central"]["address"]
    data["hosts"]["edge"]["modules"]["metrics"]["remote_write"] = {"url": "http://vm.example"}
    data["hosts"]["edge"]["modules"]["offsite"]["target"] = {
        "url": "s3:http://10.8.0.1:3900/acme-offsite/edge"
    }
    assert rules_hit(data) == {"logs-push-target"}


def test_logs_need_metrics_on_the_same_host(data: dict[str, Any]) -> None:
    for name in ("metrics", "node", "containers", "smart", "gpu", "network", "disk-forecast"):
        del data["hosts"]["edge"]["modules"][name]
    assert rules_hit(data) == {"module-requires"}


def test_unknown_logs_setting_is_rejected(data: dict[str, Any]) -> None:
    edge_logs(data)["retention_days"] = 7
    assert rules_hit(data) == {"module-settings"}


def test_project_names_follow_compose_naming(data: dict[str, Any]) -> None:
    edge_logs(data)["projects"] = ["Bad Name"]
    assert rules_hit(data) == {"module-settings"}
