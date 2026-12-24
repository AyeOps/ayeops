from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from ayeops.autopilot import secret_names
from ayeops.cli import main
from ayeops.permissions import generated, host_generated
from ayeops.portal.graph import build_graph
from ayeops.portal.layout import Edge
from ayeops.registry import Module
from ayeops.render import host_compose
from tests.conftest import (
    EXAMPLE_STAMP,
    check_once,
    manifest_from,
    pinned,
    render_once,
    rules_hit,
    tag_of,
    warnings_hit,
)

VMAUTH = "central/metrics/vmauth.yaml"
SCRAPE = "central/vmagent/scrape.yaml"
TOKEN = "%{AYE_METRICS_WRITE_TOKEN}"
INGEST_EDGE = "AYE_METRICS_INGEST_TOKEN_EDGE"
STORE = "http://victoriametrics:8428"
PPROF_CLOSED = "-pprofAuthKey=file:///proc/sys/kernel/random/uuid"
MIRROR = {"url": "https://metrics.example.net/api/v1/write", "token_env": "AYE_MIRROR_TOKEN"}
MIRROR_TOKEN = "%{AYE_MIRROR_TOKEN}"
PROXIED = {"url": "https://metrics.example.com/api/v1/write", "token_env": "AYE_CENTRAL_TOKEN"}


def metrics_of(data: dict[str, Any], host: str) -> dict[str, Any]:
    found: dict[str, Any] = data["hosts"][host]["modules"]["metrics"]
    return found


def services(data: dict[str, Any], host: str, modules: dict[str, Module]) -> dict[str, Any]:
    found: dict[str, Any] = host_compose(manifest_from(data), host, modules)["services"]
    return found


def tree(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, str]:
    return render_once(manifest_from(data), modules, EXAMPLE_STAMP)


def scrape_jobs(data: dict[str, Any], modules: dict[str, Module]) -> list[str]:
    jobs = yaml.safe_load(tree(data, modules)[SCRAPE])["scrape_configs"]
    return [job["job_name"] for job in jobs]


def test_vmauth_answers_the_store_port_and_victoriametrics_publishes_nothing(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    central = services(data, "central", modules)
    assert "ports" not in central["victoriametrics"]
    vmauth = central["vmauth"]
    assert tag_of(vmauth["image"]) == pinned("metrics", "victoriametrics/vmauth")
    assert tag_of(vmauth["image"]) == "victoriametrics/vmauth:v1.157.0"
    assert vmauth["command"] == [
        "-auth.config=/etc/vmauth/auth.yaml",
        "-httpListenAddr=:8428",
        "-httpInternalListenAddr=:8426",
        PPROF_CLOSED,
    ]
    assert vmauth["environment"] == {
        INGEST_EDGE: "${" + INGEST_EDGE + ":?set " + INGEST_EDGE + "}",
        "AYE_METRICS_REPORT_TOKEN": "${AYE_METRICS_REPORT_TOKEN:?set AYE_METRICS_REPORT_TOKEN}",
    }
    assert vmauth["ports"] == ["10.8.0.1:8428:8428"]
    assert vmauth["volumes"] == ["./metrics/vmauth.yaml:/etc/vmauth/auth.yaml:ro"]
    assert vmauth["read_only"] is True
    assert vmauth["cap_drop"] == ["ALL"]
    assert vmauth["depends_on"] == {"victoriametrics": {"condition": "service_healthy"}}
    assert vmauth["healthcheck"]["test"][-1] == "http://127.0.0.1:8426/health"
    assert (vmauth["mem_limit"], vmauth["cpus"]) == ("128m", 0.5)


def test_writes_need_the_token_of_their_host_or_role_and_only_reads_pass_without_one(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    config = yaml.safe_load(tree(data, modules)[VMAUTH])
    assert config["users"] == [
        {
            "name": "agent-edge",
            "bearer_token": "%{AYE_METRICS_INGEST_TOKEN_EDGE}",
            "url_map": [
                {
                    "src_paths": ["/api/v1/write"],
                    "url_prefix": f"{STORE}/?extra_label=host=edge&extra_label=project=acme",
                }
            ],
        },
        {
            "name": "reports",
            "bearer_token": "%{AYE_METRICS_REPORT_TOKEN}",
            "url_map": [{"src_paths": ["/api/v1/import/prometheus"], "url_prefix": STORE}],
        },
    ]
    (reads,) = config["unauthorized_user"]["url_map"]
    assert reads["url_prefix"] == STORE
    paths = reads["src_paths"]
    assert "/health" in paths
    assert not any("write" in path or "import" in path or "admin" in path for path in paths)
    assert not any("snapshot" in path or "delete" in path for path in paths)


def test_every_agent_host_has_a_token_of_its_own_that_forces_its_labels(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    agent = {"role": "agent", "remote_write": {"host": "central"}}
    data["hosts"]["web-1"] = {
        "arch": "amd64",
        "address": "10.8.0.5",
        "group": "web",
        "modules": {"metrics": agent},
    }
    metrics_of(data, "central")["ingest_hosts"] = ["shop"]
    assert rules_hit(data) == set()
    users = yaml.safe_load(tree(data, modules)[VMAUTH])["users"]
    assert {user["name"]: (user["bearer_token"], user["url_map"]) for user in users[:-1]} == {
        f"agent-{host}": (
            "%{AYE_METRICS_INGEST_TOKEN_" + env + "}",
            [{"src_paths": ["/api/v1/write"], "url_prefix": f"{STORE}/?extra_label=host={labels}"}],
        )
        for host, env, labels in (
            ("edge", "EDGE", "edge&extra_label=project=acme"),
            ("web-1", "WEB_1", "web-1&extra_label=project=acme&extra_label=group=web"),
            ("shop", "SHOP", "shop"),
        )
    }
    tokens = [f"AYE_METRICS_INGEST_TOKEN_{env}" for env in ("EDGE", "SHOP", "WEB_1")]
    manifest = manifest_from(data)
    central = host_generated(manifest, modules, "central")
    made = [item for item in central if item.env.startswith("AYE_METRICS_INGEST_TOKEN")]
    assert [(item.env, item.format, item.size) for item in made] == [
        (token, "hex", 32) for token in tokens
    ]
    environment = services(data, "central", modules)["vmauth"]["environment"]
    assert sorted(environment) == [*tokens, "AYE_METRICS_REPORT_TOKEN"]
    (copied,) = [i for i in host_generated(manifest, modules, "web-1") if i.module == "metrics"]
    assert copied.source == "AYE_METRICS_INGEST_TOKEN_WEB_1 on central"
    assert set(tokens) <= set(secret_names(manifest, modules))


def test_a_server_no_host_writes_to_takes_reports_only(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "edge")["remote_write"] = {"url": "https://m.example/api/v1/write"}
    users = yaml.safe_load(tree(data, modules)[VMAUTH])["users"]
    assert [user["name"] for user in users] == ["reports"]


@pytest.mark.parametrize("name", ["Lab", "lab_1", "1lab", "", 'lab"'])
def test_an_ingest_host_is_named_like_a_host(data: dict[str, Any], name: str) -> None:
    metrics_of(data, "central")["ingest_hosts"] = [name]
    assert rules_hit(data) == {"module-settings"}


def test_an_ingest_host_that_has_a_token_through_its_target_is_refused(
    data: dict[str, Any],
) -> None:
    metrics_of(data, "central")["ingest_hosts"] = ["edge"]
    assert rules_hit(data) == {"metrics-ingest-auth"}


def test_a_host_of_the_manifest_that_ships_through_a_url_gets_its_token_by_name(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "edge")["remote_write"] = PROXIED
    assert "metrics-ingest-auth" in warnings_hit(data)
    metrics_of(data, "central")["ingest_hosts"] = ["edge"]
    assert rules_hit(data) == set()
    assert "metrics-ingest-auth" not in warnings_hit(data)
    rendered = tree(data, modules)
    agent = yaml.safe_load(rendered[VMAUTH])["users"][0]
    assert (agent["name"], agent["bearer_token"]) == ("agent-edge", "%{" + INGEST_EDGE + "}")
    assert agent["url_map"][0]["url_prefix"] == (
        f"{STORE}/?extra_label=host=edge&extra_label=project=acme"
    )
    manifest = manifest_from(data)
    assert INGEST_EDGE in [item.env for item in host_generated(manifest, modules, "central")]
    rules = yaml.safe_load(rendered["central/grafana/provisioning/alerting/rules.yaml"])
    (down,) = [r for g in rules["groups"] for r in g["rules"] if r["uid"] == "aye-host-down"]
    declared = down["data"][0]["model"]["expr"].partition("declared - on (host)")[0]
    assert '"edge"' in declared


def test_a_reason_for_a_token_of_another_store_ends_like_the_others(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "edge")["remote_write"] = PROXIED
    metrics_of(data, "edge")["without_auth"] = {
        "reason": "the store of the customer",
        "until": "2027-01-31",
    }
    assert "metrics-ingest-auth" not in warnings_hit(data)
    manifest = manifest_from(data)
    assert check_once(manifest, modules, date(2027, 1, 31)) == []
    (finding,) = check_once(manifest, modules, date(2027, 2, 1))
    assert (finding.path, finding.rule) == (
        "hosts.edge.modules.metrics.without_auth",
        "metrics-ingest-auth",
    )


def test_the_store_tokens_are_generated_on_the_server_and_scraped_through_vmauth(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    manifest = manifest_from(data)
    central = {item.env: item for item in host_generated(manifest, modules, "central")}
    for env in (INGEST_EDGE, "AYE_METRICS_REPORT_TOKEN"):
        assert (central[env].format, central[env].size, central[env].module) == (
            "hex",
            32,
            "metrics",
        )
    edge = [item for item in host_generated(manifest, modules, "edge") if item.module == "metrics"]
    assert [(item.env, item.copied) for item in edge] == [("AYE_METRICS_WRITE_TOKEN", True)]
    assert "vmauth" in scrape_jobs(data, modules)
    rendered = tree(data, modules)
    assert f"{INGEST_EDGE}=replace-me\n" in rendered["central/.env.example"]
    assert "AYE_METRICS_WRITE_TOKEN=replace-me\n" in rendered["edge/.env.example"]


def test_an_agent_copies_the_ingest_token_of_each_store_behind_ingest_auth(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "central")["mirror"] = {"host": "edge"}
    metrics_of(data, "edge")["mirror"] = {"host": "central"}
    metrics_of(data, "edge")["remote_write"] = {"host": "central"}
    manifest = manifest_from(data)
    copies = {
        item.env: (item.format, item.source)
        for item in host_generated(manifest, modules, "edge")
        if item.module == "metrics"
    }
    assert copies == {
        "AYE_METRICS_WRITE_TOKEN": ("copy", f"{INGEST_EDGE} on central"),
        "AYE_METRICS_MIRROR_TOKEN": ("copy", f"{INGEST_EDGE} on central"),
    }
    assert "AYE_METRICS_MIRROR_TOKEN" not in generated(manifest, modules, "central", "metrics")
    command = services(data, "edge", modules)["vmagent"]["command"]
    assert "-remoteWrite.bearerToken=%{AYE_METRICS_MIRROR_TOKEN}" in command
    metrics_of(data, "central")["ingest_auth"] = False
    assert generated(manifest_from(data), modules, "edge", "metrics") == []
    metrics_of(data, "edge")["remote_write"] = {"url": "https://m.example/api/v1/write"}
    metrics_of(data, "edge")["mirror"] = {"host": "web"}
    metrics_of(data, "central")["ingest_auth"] = True
    assert generated(manifest_from(data), modules, "edge", "metrics") == []
    metrics_of(data, "edge")["mirror"] = None
    metrics_of(data, "edge")["remote_write"] = {"host": "central"}
    assert generated(manifest_from(data), modules, "edge", "metrics") == ["AYE_METRICS_WRITE_TOKEN"]


def test_an_agent_sends_the_token_named_after_its_store(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    command = services(data, "edge", modules)["vmagent"]["command"]
    assert command[1:3] == [
        "-remoteWrite.url=http://10.8.0.1:8428/api/v1/write",
        f"-remoteWrite.bearerToken={TOKEN}",
    ]
    assert not any(
        "bearerToken" in part for part in services(data, "central", modules)["vmagent"]["command"]
    )


def test_vmagent_takes_its_credentials_from_the_environment_not_the_command_line(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "edge")["mirror"] = {
        "url": "https://prom.example.net/api/prom/push",
        "user": "123456",
        "password_env": "AYE_PROM_PASSWORD",
    }
    agent = services(data, "edge", modules)["vmagent"]
    assert not any("${" in part for part in agent["command"])
    assert agent["environment"] == {
        "AYE_METRICS_WRITE_TOKEN": "${AYE_METRICS_WRITE_TOKEN:?set AYE_METRICS_WRITE_TOKEN}",
        "AYE_PROM_PASSWORD": "${AYE_PROM_PASSWORD:?set AYE_PROM_PASSWORD}",
    }
    assert "environment" not in services(data, "central", modules)["vmagent"]


def test_every_victoriametrics_process_refuses_its_profiler_to_everyone(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    servers = {
        f"{host}/{name}": service["command"].count(PPROF_CLOSED)
        for host in ("central", "edge")
        for name, service in services(data, host, modules).items()
        if service["image"].startswith("victoriametrics/") and "entrypoint" not in service
    }
    assert servers == {
        "central/victoriametrics": 1,
        "central/vmauth": 1,
        "central/loki-auth": 1,
        "central/vmagent": 1,
        "central/vmalert": 1,
        "edge/vmagent": 1,
    }


def test_without_ingest_auth_the_store_renders_as_before(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "central").pop("ingest_auth")
    central = services(data, "central", modules)
    assert "vmauth" not in central
    assert central["victoriametrics"]["ports"] == ["10.8.0.1:8428:8428"]
    rendered = tree(data, modules)
    assert VMAUTH not in rendered
    assert "AYE_METRICS_" not in rendered["central/.env.example"]
    assert "AYE_METRICS_" not in rendered["edge/.env.example"]
    assert "vmauth" not in scrape_jobs(data, modules)
    command = services(data, "edge", modules)["vmagent"]["command"]
    assert command[1:3] == [
        "-remoteWrite.url=http://10.8.0.1:8428/api/v1/write",
        "-remoteWrite.label=host=edge",
    ]
    generated = [item.env for item in host_generated(manifest_from(data), modules, "central")]
    assert not any(env.startswith("AYE_METRICS_") for env in generated)


def test_an_open_store_warns_and_a_reason_silences_it(data: dict[str, Any]) -> None:
    assert "metrics-ingest-auth" not in warnings_hit(data)
    metrics_of(data, "central")["ingest_auth"] = False
    assert "metrics-ingest-auth" in warnings_hit(data)
    assert "metrics-ingest-auth" not in rules_hit(data)
    metrics_of(data, "central")["without_auth"] = "the store listens on a lab switch only"
    assert "metrics-ingest-auth" not in warnings_hit(data)
    assert rules_hit(data) == set()


def test_the_without_auth_waiver_ends_like_the_others(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "central")["ingest_auth"] = False
    metrics_of(data, "central")["without_auth"] = {
        "reason": "agents move to tokens this month",
        "until": "2027-01-31",
    }
    manifest = manifest_from(data)
    assert check_once(manifest, modules, date(2027, 1, 31)) == []
    (finding,) = check_once(manifest, modules, date(2027, 2, 1))
    assert (finding.path, finding.rule) == (
        "hosts.central.modules.metrics.without_auth",
        "metrics-ingest-auth",
    )
    assert "ended on 2027-01-31, 1 day ago" in finding.message


def test_a_waiver_on_a_store_behind_vmauth_waives_nothing(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "central")["without_auth"] = {"reason": "old", "until": "2020-01-01"}
    assert check_once(manifest_from(data), modules, date(2027, 1, 1)) == []


def test_ingest_auth_on_an_agent_is_refused(data: dict[str, Any]) -> None:
    metrics_of(data, "edge")["ingest_auth"] = True
    assert rules_hit(data) == {"metrics-ingest-auth"}


def test_a_mirror_gets_its_own_url_queue_and_credential(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "edge")["mirror"] = MIRROR
    assert rules_hit(data) == set()
    command = services(data, "edge", modules)["vmagent"]["command"]
    assert command[1:5] == [
        "-remoteWrite.url=http://10.8.0.1:8428/api/v1/write",
        "-remoteWrite.url=https://metrics.example.net/api/v1/write",
        f"-remoteWrite.bearerToken={TOKEN}",
        f"-remoteWrite.bearerToken={MIRROR_TOKEN}",
    ]
    assert "-remoteWrite.maxDiskUsagePerURL=1GB" in command
    assert "AYE_MIRROR_TOKEN=replace-me\n" in tree(data, modules)["edge/.env.example"]


def test_a_basic_auth_mirror_leaves_the_first_target_without_credentials(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "central")["mirror"] = {
        "url": "https://prom.example.net/api/prom/push",
        "user": "123456",
        "password_env": "AYE_PROM_PASSWORD",
    }
    assert rules_hit(data) == set()
    command = services(data, "central", modules)["vmagent"]["command"]
    assert command[1:7] == [
        "-remoteWrite.url=http://victoriametrics:8428/api/v1/write",
        "-remoteWrite.url=https://prom.example.net/api/prom/push",
        "-remoteWrite.basicAuth.username=",
        "-remoteWrite.basicAuth.username=123456",
        "-remoteWrite.basicAuth.password=",
        "-remoteWrite.basicAuth.password=%{AYE_PROM_PASSWORD}",
    ]


def test_the_drop_list_applies_to_both_targets_of_a_server(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    agent = services(data, "central", modules)["vmagent"]
    assert not any("relabel" in part for part in agent["command"])
    metrics_of(data, "central")["mirror"] = MIRROR
    central = services(data, "central", modules)
    agent = central["vmagent"]
    assert agent["command"][-1] == "-remoteWrite.relabelConfig=/etc/vmagent/relabel.yaml"
    assert agent["volumes"][-1] == "./metrics/relabel.yaml:/etc/vmagent/relabel.yaml:ro"
    assert (
        "-relabelConfig=/etc/victoriametrics/relabel.yaml" in central["victoriametrics"]["command"]
    )


def test_an_agent_drop_list_covers_its_mirror(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "edge")["drop"] = ["go_.*"]
    metrics_of(data, "edge")["mirror"] = MIRROR
    command = services(data, "edge", modules)["vmagent"]["command"]
    assert command.count("-remoteWrite.relabelConfig=/etc/vmagent/relabel.yaml") == 1
    assert sum(part.startswith("-remoteWrite.url=") for part in command) == 2


@pytest.mark.parametrize(
    ("mirror", "message"),
    [
        ({"host": "edge"}, "edge is this host"),
        ({"host": "central"}, "the mirror repeats remote_write: name another store"),
        ({"host": "attic"}, "unknown host 'attic'"),
        ({"host": "web-1"}, "web-1 runs no metrics server"),
    ],
)
def test_a_mirror_names_another_reachable_store(
    data: dict[str, Any], modules: dict[str, Module], mirror: dict[str, Any], message: str
) -> None:
    agent = {"role": "agent", "remote_write": {"host": "central"}}
    data["hosts"]["web-1"] = {"arch": "amd64", "address": "10.8.0.5", "modules": {"metrics": agent}}
    metrics_of(data, "edge")["mirror"] = mirror
    findings = check_once(manifest_from(data), modules)
    assert {(f.path, f.rule) for f in findings} == {
        ("hosts.edge.modules.metrics.mirror", "remote-write-target")
    }
    assert message in [f.message for f in findings]


def test_a_mirror_repeating_a_remote_write_url_is_refused(data: dict[str, Any]) -> None:
    metrics_of(data, "edge")["remote_write"] = {"url": "https://a.example/w"}
    metrics_of(data, "edge")["mirror"] = {"url": "https://a.example/w", "token_env": "AYE_A"}
    assert rules_hit(data) == {"remote-write-target"}
    metrics_of(data, "edge")["mirror"] = {"url": "https://b.example/w"}
    assert rules_hit(data) == set()


def test_a_server_mirroring_to_its_own_store_is_refused(data: dict[str, Any]) -> None:
    metrics_of(data, "central")["mirror"] = {"host": "central"}
    assert rules_hit(data) == {"remote-write-target"}


@pytest.mark.parametrize(
    "mirror",
    [
        {"url": "https://a.example/w", "token_env": "AYE_A", "user": "u", "password_env": "AYE_P"},
        {"url": "https://a.example/w", "user": "u"},
        {"url": "https://a.example/w", "password_env": "AYE_P"},
        {"url": "https://a.example/w,https://b.example/w"},
        {"url": "https://a.example/w", "token_env": "lower"},
        {"url": "https://a.example/w", "user": "a,b", "password_env": "AYE_P"},
        {"host": "central", "token_env": "AYE_A"},
        {"url": "ftp://a.example/w"},
    ],
)
def test_the_schema_refuses_a_target_vmagent_would_misread(
    data: dict[str, Any], mirror: dict[str, Any]
) -> None:
    metrics_of(data, "edge")["mirror"] = mirror
    assert rules_hit(data) == {"module-settings"}


def test_the_portal_draws_the_mirror_as_a_second_write(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    metrics_of(data, "edge")["mirror"] = MIRROR
    graph = build_graph(manifest_from(data), modules)
    writes = [edge for edge in graph.system if edge.src == "edge/vmagent" and edge.kind == "write"]
    assert writes == [
        Edge("edge/vmagent", "central/victoriametrics", "remote_write", kind="write"),
        Edge("edge/vmagent", f"url:{MIRROR['url']}", "mirror", kind="write"),
    ]
    assert graph.nodes[f"url:{MIRROR['url']}"].sub == "mirror target"


@pytest.mark.parametrize("waived", [False, True])
@pytest.mark.parametrize(
    ("host", "key", "value"),
    [
        ("edge", "remote_write", "central"),
        ("edge", "remote_write", "https://metrics.example.com/api/v1/write"),
        ("edge", "remote_write", ["central"]),
        ("edge", "remote_write", {"token_env": "AYE_CENTRAL_TOKEN"}),
        ("edge", "remote_write", {"hosts": "central"}),
        ("edge", "mirror", "https://metrics.example.com/api/v1/write"),
        ("central", "ingest_hosts", None),
    ],
)
def test_aye_check_names_a_malformed_target_next_to_a_server_with_ingest_auth(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    host: str,
    key: str,
    value: Any,
    waived: bool,
) -> None:
    server = {"role": "server", "expose": [8428], "ingest_auth": True}
    agent = {"role": "agent", "remote_write": PROXIED}
    fleet: dict[str, Any] = {"central": {"metrics": server}, "edge": {"metrics": agent}}
    if waived:
        fleet["edge"]["metrics"]["without_auth"] = "ships to another store"
    fleet[host]["metrics"][key] = value
    fleet["central"]["node"] = {"no_such_setting": 1}
    hosts = {
        name: {"arch": "amd64", "address": f"10.0.0.{n}", "modules": {"node": {}, **modules}}
        for n, (name, modules) in enumerate(sorted(fleet.items()), start=1)
    }
    manifest = tmp_path / "fleet.yaml"
    manifest.write_text(yaml.safe_dump({"version": 1, "project": "demo", "hosts": hosts}))
    assert main(["check", str(manifest)]) == 1
    *found, summary = capsys.readouterr().err.splitlines()
    assert {line.partition(": ")[0] for line in found} == {
        f"error [module-settings] hosts.{host}.modules.metrics.{key}",
        "error [module-settings] hosts.central.modules.node",
    }
    assert summary == f"{manifest}: {len(found)} error(s)"
