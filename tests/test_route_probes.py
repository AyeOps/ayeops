from __future__ import annotations

import re
from typing import Any

import pytest
import yaml

from ayeops.registry import Module
from tests.conftest import check_once, manifest_from, render_once, rules_hit

DOMAIN = "ops.acme.example"
ANSWERS = [200, 204, 301, 302, 303, 307, 308, 401]


def modules_of(data: dict[str, Any], host: str = "central") -> dict[str, Any]:
    found: dict[str, Any] = data["hosts"][host]["modules"]
    return found


def jobs(data: dict[str, Any], modules: dict[str, Module], host: str) -> dict[str, dict[str, Any]]:
    tree = render_once(manifest_from(data), modules)
    scrape = yaml.safe_load(tree[f"{host}/vmagent/scrape.yaml"])["scrape_configs"]
    return {job["job_name"]: job for job in scrape}


def blackbox(data: dict[str, Any], modules: dict[str, Module], host: str) -> dict[str, Any]:
    tree = render_once(manifest_from(data), modules)
    found: dict[str, Any] = yaml.safe_load(tree[f"{host}/probes/blackbox.yml"])["modules"]
    return found


def module_used(job: dict[str, Any], url: str) -> str:
    used = str(job["params"]["module"][0])
    for rule in job["relabel_configs"]:
        if rule["target_label"] == "__param_module" and re.fullmatch(rule["regex"], url):
            assert rule["source_labels"] == ["__address__"]
            used = str(rule["replacement"])
    return used


def probed(
    data: dict[str, Any], modules: dict[str, Module], urls: list[str], host: str = "central"
) -> dict[str, str]:
    modules_of(data, host).setdefault("probes", {})["http"] = urls
    job = jobs(data, modules, host)["blackbox-http"]
    assert job["static_configs"] == [{"targets": urls}]
    return {url: module_used(job, url) for url in urls}


def test_a_probe_of_an_ingress_route_stops_before_the_identity_provider(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    routes = [
        f"https://{name}.{DOMAIN}{path}"
        for name in ("auth", "portal", "metrics", "grafana")
        for path in ("", "/", "/a?b=c&d=e")
    ]
    others = [
        "https://acme.example",
        f"https://nope.{DOMAIN}",
        f"https://acme.example/?next=https://portal.{DOMAIN}",
    ]
    used = probed(data, modules, [*routes, *others])
    assert {used[url] for url in routes} == {"http_route"}
    assert {used[url] for url in others} == {"http_2xx"}
    config = blackbox(data, modules, "central")
    assert config["http_route"] == {
        "prober": "http",
        "timeout": "10s",
        "http": {
            "preferred_ip_protocol": "ip4",
            "follow_redirects": False,
            "valid_status_codes": ANSWERS,
        },
    }
    assert config["http_2xx"]["http"]["follow_redirects"] is True


def test_a_route_is_known_to_a_probe_on_another_host(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    url = f"https://auth.{DOMAIN}"
    assert probed(data, modules, [url], "edge") == {url: "http_route"}
    assert "http_route" in blackbox(data, modules, "edge")
    assert "blackbox-route" not in jobs(data, modules, "edge")


def test_without_a_route_among_the_urls_there_is_no_route_module(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    url = "https://acme.example"
    assert probed(data, modules, [url], "edge") == {url: "http_2xx"}
    assert not {"http_route", "tcp"} & set(blackbox(data, modules, "edge"))
    relabel = jobs(data, modules, "edge")["blackbox-http"]["relabel_configs"]
    assert [rule["target_label"] for rule in relabel] == [
        "__param_target",
        "instance",
        "__address__",
    ]


def test_the_probe_the_ingress_rule_suggests_reads_the_ingress_certificate(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    url = f"https://auth.{DOMAIN}"
    assert probed(data, modules, [url]) == {url: "http_route"}
    assert rules_hit(data) == set()


def test_a_host_that_probes_one_url_still_renders_the_portal_diagram(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    modules_of(data)["probes"] = {"http": [f"https://auth.{DOMAIN}"]}
    page = render_once(manifest_from(data), modules)["central/portal/index.html"]
    assert ">probe</" in page
    assert ">перевірка</" in page


def test_every_service_behind_the_sign_in_is_asked_directly(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    modules_of(data)["auth"]["open"] = ["hub"]
    routes = modules_of(data)["ingress"]["routes"]
    gated = {name: target for name, target in routes.items() if name not in ("grafana", "hub")}
    assert gated["portal"] == "portal:8080"
    job = jobs(data, modules, "central")["blackbox-route"]
    assert job == {
        "job_name": "blackbox-route",
        "metrics_path": "/probe",
        "params": {"module": ["tcp"]},
        "static_configs": [
            {"targets": [target], "labels": {"route": name}}
            for name, target in sorted(gated.items())
        ],
        "relabel_configs": [
            {"source_labels": ["__address__"], "target_label": "__param_target"},
            {"source_labels": ["__param_target"], "target_label": "instance"},
            {"target_label": "__address__", "replacement": "blackbox:9115"},
        ],
    }
    assert blackbox(data, modules, "central")["tcp"] == {
        "prober": "tcp",
        "timeout": "5s",
        "tcp": {"preferred_ip_protocol": "ip4"},
    }


def asked_directly(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, str]:
    job = jobs(data, modules, "central").get("blackbox-route") or {"static_configs": []}
    return {
        group["labels"]["route"]: target
        for group in job["static_configs"]
        for target in group["targets"]
    }


def test_a_metrics_store_whose_root_traefik_redirects_is_asked_directly_without_a_sign_in(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    modules_of(data)["auth"]["open"] = ["metrics"]
    assert asked_directly(data, modules)["metrics"] == "victoriametrics:8428"
    del modules_of(data)["auth"]
    assert asked_directly(data, modules) == {"metrics": "victoriametrics:8428"}
    assert "tcp" in blackbox(data, modules, "central")


def test_without_a_blackbox_or_a_redirect_of_traefik_no_service_is_asked_directly(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    probes = modules_of(data)["probes"]
    modules_of(data)["probes"] = {"domains": ["acme.example"]}
    assert "blackbox-route" not in jobs(data, modules, "central")
    modules_of(data)["probes"] = probes
    del modules_of(data)["auth"]
    del modules_of(data)["ingress"]["routes"]["metrics"]
    assert "blackbox-route" not in jobs(data, modules, "central")
    assert "tcp" not in blackbox(data, modules, "central")


def test_a_url_on_another_port_of_an_ingress_name_is_not_answered_by_the_ingress(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    own = f"http://grafana.{DOMAIN}:3000/api/health"
    ingress = [f"https://grafana.{DOMAIN}:443/", f"https://Grafana.{DOMAIN}/login"]
    used = probed(data, modules, [own, *ingress])
    assert used == {own: "http_2xx"} | dict.fromkeys(ingress, "http_route")


@pytest.mark.parametrize("host", ["central", "edge"])
@pytest.mark.parametrize("name", ["grafana", "portal", "auth"])
def test_a_probe_of_an_ingress_name_over_plain_http_is_refused(
    data: dict[str, Any], modules: dict[str, Module], name: str, host: str
) -> None:
    probes = modules_of(data, host).setdefault("probes", {})
    urls = probes.setdefault("http", [])
    urls.append(f"http://{name}.{DOMAIN}:80/login")
    [finding] = check_once(manifest_from(data), modules)
    assert (finding.path, finding.rule) == (
        f"hosts.{host}.modules.probes.http",
        "ingress-probe",
    )
    assert f"https://{name}.{DOMAIN}/login" in finding.message
    urls[-1] = f"https://{name}.{DOMAIN}/login"
    assert rules_hit(data) == set()
    urls[-1] = f"http://{name}.{DOMAIN}:3000/login"
    assert rules_hit(data) == set()


def web_check(data: dict[str, Any], **spec: Any) -> None:
    modules_of(data)["checks"] = {}
    alert = {"for": "5m", "severity": "critical", "runbook": "web-down"}
    data["services"]["web"]["checks"] = {"route": {"type": "http", "alert": alert, **spec}}


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_an_http_check_of_a_route_behind_the_sign_in_is_refused(
    data: dict[str, Any], modules: dict[str, Module], scheme: str
) -> None:
    web_check(data, url=f"{scheme}://hub.{DOMAIN}/health")
    [finding] = check_once(manifest_from(data), modules)
    assert (finding.path, finding.rule) == ("services.web.checks.route", "check-route")
    assert "agentgateway:3000" in finding.message
    assert "from central" in finding.message


@pytest.mark.parametrize(
    "spec",
    [
        {"url": f"https://grafana.{DOMAIN}/api/health"},
        {"url": f"https://grafana.{DOMAIN}/api/metrics"},
        {"url": f"https://portal.{DOMAIN}/metrics"},
        {"url": f"https://auth.{DOMAIN}/ping"},
        {"url": f"https://portal.{DOMAIN}/"},
        {"url": f"http://hub.{DOMAIN}:3000/"},
        {"url": "http://agentgateway:3000/"},
        {"url": f"https://acme.example/?next=https://hub.{DOMAIN}/"},
    ],
)
def test_an_http_check_that_reaches_its_service_is_accepted(
    data: dict[str, Any], spec: dict[str, Any]
) -> None:
    modules_of(data)["auth"]["open"] = ["portal"]
    web_check(data, **spec)
    assert rules_hit(data) == set()


@pytest.mark.parametrize("path", ["/metrics", "/metrics/", "/metrics?name=x"])
def test_a_check_of_the_metrics_of_grafana_is_refused_only_with_a_sign_in(
    data: dict[str, Any], modules: dict[str, Module], path: str
) -> None:
    web_check(data, url=f"https://grafana.{DOMAIN}{path}")
    [finding] = check_once(manifest_from(data), modules)
    assert (finding.path, finding.rule) == ("services.web.checks.route", "check-route")
    assert finding.message.startswith(f"grafana.{DOMAIN}/metrics is behind the sign-in")
    assert "http://grafana:3000" in finding.message
    del modules_of(data)["auth"]
    assert "check-route" not in rules_hit(data)


def with_voice(data: dict[str, Any]) -> None:
    modules_of(data)["oncall"]["twilio"] = True
    modules_of(data)["oncall"]["person"]["phone"] = "+380501234567"
    data["hosts"]["central"]["address"] = "9.9.9.9"


def callback(route: str, path: str = "call", method: str = "POST") -> dict[str, Any]:
    return {
        "url": f"https://{route}.{DOMAIN}/api/v2/twilio/{path}",
        "method": method,
        "expect_status": 400,
    }


@pytest.mark.parametrize("path", ["call", "call/status"])
def test_a_check_of_a_twilio_callback_passes_only_with_voice_calls(
    data: dict[str, Any], path: str
) -> None:
    web_check(data, **callback("oncall", path))
    assert rules_hit(data) == {"check-route"}
    with_voice(data)
    assert rules_hit(data) == set()


@pytest.mark.parametrize(
    "spec",
    [
        callback("hub"),
        callback("oncall", method="GET"),
        callback("oncall", path="message"),
    ],
)
def test_a_check_that_no_callback_router_answers_is_refused_with_voice_calls_too(
    data: dict[str, Any], spec: dict[str, Any]
) -> None:
    with_voice(data)
    web_check(data, **spec)
    assert rules_hit(data) == {"check-route"}


def test_an_http_check_whose_url_cannot_be_split_is_no_check_of_a_route(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    web_check(data, url="https://[abc/")
    assert rules_hit(data) == set()
    job = jobs(data, modules, "central")["check-web-route"]
    assert job["params"]["target"] == ["https://[abc/"]


@pytest.mark.parametrize("url", [f"https://grafana.{DOMAIN}/login", f"https://auth.{DOMAIN}/ping"])
def test_a_probe_of_any_page_of_a_route_watches_the_certificate(
    data: dict[str, Any], url: str
) -> None:
    modules_of(data)["probes"]["http"] = [url]
    assert rules_hit(data) == set()


@pytest.mark.parametrize(
    "url",
    [
        f"https://nope.{DOMAIN}/login",
        f"https://grafana.{DOMAIN}:3000/login",
        f"https://grafana.{DOMAIN}:80/login",
        f"https://{DOMAIN}",
    ],
)
def test_a_probe_of_another_name_or_port_leaves_the_certificate_unwatched(
    data: dict[str, Any], modules: dict[str, Module], url: str
) -> None:
    modules_of(data)["probes"]["http"] = [url]
    [finding] = check_once(manifest_from(data), modules)
    assert (finding.path, finding.rule) == ("hosts.central.modules.ingress", "ingress-probe")
    assert f"probes.http: [https://auth.{DOMAIN}]" in finding.message


def test_a_plain_http_probe_alone_does_not_count_as_watching_the_certificate(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    modules_of(data)["probes"]["http"] = [f"http://grafana.{DOMAIN}/login"]
    findings = check_once(manifest_from(data), modules)
    assert sorted(finding.path for finding in findings) == [
        "hosts.central.modules.ingress",
        "hosts.central.modules.probes.http",
    ]


def test_a_dead_service_behind_a_redirect_of_traefik_has_an_alert(
    modules: dict[str, Module],
) -> None:
    alerts = {alert["name"]: alert for alert in modules["probes"].alerts}
    down = alerts["route-backend-down"]
    assert down["expr"] == 'probe_success{job="blackbox-route"} == bool 0'
    assert (down["for"], down["severity"]) == ("5m", "warning")
    assert "{{ .Labels.route }}" in down["summary"]
    assert "sign-in" not in down["title"] + down["summary"]
    assert modules["portal"].catalog["portal"]["alerts"] == ["route-backend-down", "probe-failing"]
