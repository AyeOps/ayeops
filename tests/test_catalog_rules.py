from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest

from ayeops.registry import Module
from ayeops.render import service_owners
from ayeops.rules import (
    check_service,
    check_warnings,
    compose_includes,
    module_catalog_services,
    port_clashes,
)
from tests.conftest import ROOT, check_once, manifest_from, rules_hit


def web(data: dict[str, Any]) -> dict[str, Any]:
    service: dict[str, Any] = data["services"]["web"]
    return service


def test_example_manifest_passes_every_rule(data: dict[str, Any]) -> None:
    assert rules_hit(data) == set()


def test_service_without_description_is_rejected(data: dict[str, Any]) -> None:
    del web(data)["description"]
    assert "service-description" in rules_hit(data)


def test_blank_description_is_rejected(data: dict[str, Any]) -> None:
    web(data)["description"] = "   "
    assert "service-description" in rules_hit(data)


def test_service_without_metrics_is_rejected(data: dict[str, Any]) -> None:
    del web(data)["metrics"]
    assert "service-metrics" in rules_hit(data)


def test_empty_metric_list_is_rejected(data: dict[str, Any]) -> None:
    web(data)["metrics"] = []
    assert "service-metrics" in rules_hit(data)


def test_metrics_none_requires_a_reason(data: dict[str, Any]) -> None:
    web(data)["metrics"] = {"none": ""}
    assert "service-metrics" in rules_hit(data)


def test_metrics_none_with_a_reason_is_accepted(data: dict[str, Any]) -> None:
    web(data)["metrics"] = {"none": "static files, the probe is the only signal"}
    assert rules_hit(data) == set()


def test_service_without_alert_is_rejected(data: dict[str, Any]) -> None:
    web(data)["alerts"] = []
    assert "service-alerts" in rules_hit(data)


def test_alert_without_severity_is_rejected(data: dict[str, Any]) -> None:
    del web(data)["alerts"][0]["severity"]
    assert "alert-severity" in rules_hit(data)


def test_alert_without_runbook_is_rejected(data: dict[str, Any]) -> None:
    del web(data)["alerts"][0]["runbook"]
    assert "alert-runbook" in rules_hit(data)


def test_alerts_need_a_runbook_base_url(data: dict[str, Any]) -> None:
    del data["runbook_base_url"]
    assert "alert-runbook" in rules_hit(data)


def test_service_without_log_source_is_rejected(data: dict[str, Any]) -> None:
    del web(data)["logs"]
    assert "service-logs" in rules_hit(data)


def test_service_without_status_mark_is_rejected(data: dict[str, Any]) -> None:
    del web(data)["status"]
    assert "service-status" in rules_hit(data)


def test_internal_status_mark_is_accepted(data: dict[str, Any]) -> None:
    web(data)["status"] = {"internal": "only the team uses it"}
    assert rules_hit(data) == set()


def test_status_mark_cannot_be_both_public_and_internal(data: dict[str, Any]) -> None:
    web(data)["status"] = {"public": "Website", "internal": "both"}
    assert rules_hit(data) == {"schema"}


def test_service_nobody_provides_is_a_dead_entry(data: dict[str, Any]) -> None:
    ghost = dict(web(data), alerts=[dict(web(data)["alerts"][0], name="ghost-down")])
    data["services"]["ghost"] = ghost
    assert rules_hit(data) == {"service-provided"}


def test_service_on_the_wrong_host_is_a_dead_entry(data: dict[str, Any]) -> None:
    web(data)["host"] = "edge"
    assert rules_hit(data) == {"service-provided", "service-catalogued"}


def test_service_provided_by_a_compose_file_is_alive(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    assert "web" not in service_owners(manifest_from(data), "central", modules)
    assert rules_hit(data) == set()


def test_service_provided_by_an_enabled_module_is_alive(data: dict[str, Any]) -> None:
    alert = dict(web(data)["alerts"][0], name="grafana-down")
    data["services"]["grafana"] = dict(web(data), alerts=[alert])
    assert rules_hit(data) == set()


def test_missing_compose_file_is_rejected(data: dict[str, Any]) -> None:
    data["hosts"]["central"]["compose"] = ["apps/missing.yaml"]
    assert rules_hit(data) == {"compose-file", "service-provided", "flow-endpoint"}


def test_cloud_dependency_without_limit_is_rejected(data: dict[str, Any]) -> None:
    del web(data)["cloud"][0]["limit"]
    assert rules_hit(data) == {"cloud-limit"}


def test_cloud_dependency_without_on_exceed_is_rejected(data: dict[str, Any]) -> None:
    del web(data)["cloud"][0]["on_exceed"]
    assert rules_hit(data) == {"cloud-limit"}


def test_alert_names_are_unique_across_modules_and_services(data: dict[str, Any]) -> None:
    web(data)["alerts"][0]["name"] = "host-down"
    assert rules_hit(data) == {"alert-unique"}


def test_unknown_module_is_rejected(data: dict[str, Any]) -> None:
    data["hosts"]["edge"]["modules"]["teleport"] = {}
    assert rules_hit(data) == {"module-known"}


def test_module_settings_are_validated_against_the_module_schema(data: dict[str, Any]) -> None:
    data["hosts"]["edge"]["modules"]["node"]["batery"] = True
    assert rules_hit(data) == {"module-settings"}


def test_grafana_needs_a_metrics_server_on_the_same_host(data: dict[str, Any]) -> None:
    data["hosts"]["edge"]["modules"]["grafana"] = {}
    del data["hosts"]["central"]["modules"]["grafana"]
    assert "module-requires" in rules_hit(data)


def test_exporters_need_the_metrics_module(data: dict[str, Any]) -> None:
    del data["hosts"]["edge"]["modules"]["metrics"]
    assert rules_hit(data) == {"module-requires"}


def test_grafana_runs_on_one_host_only(data: dict[str, Any]) -> None:
    data["hosts"]["edge"]["modules"]["metrics"] = {"role": "server"}
    data["hosts"]["edge"]["modules"]["grafana"] = {}
    assert rules_hit(data) == {"grafana-single"}


def test_agent_without_remote_write_is_rejected(data: dict[str, Any]) -> None:
    del data["hosts"]["edge"]["modules"]["metrics"]["remote_write"]
    assert rules_hit(data) == {"remote-write-target"}


def test_remote_write_target_must_expose_the_metrics_port(data: dict[str, Any]) -> None:
    data["hosts"]["central"]["modules"]["metrics"]["expose"] = []
    assert rules_hit(data) == {"remote-write-target", "sentinel-digest"}


def test_remote_write_target_must_have_an_address(data: dict[str, Any]) -> None:
    del data["hosts"]["central"]["modules"]["ingress"]
    del data["hosts"]["central"]["modules"]["auth"]
    del data["hosts"]["central"]["modules"]["portal"]
    del data["hosts"]["central"]["address"]
    del data["hosts"]["edge"]["modules"]["logs"]
    data["hosts"]["edge"]["modules"]["offsite"]["target"] = {
        "url": "s3:http://10.8.0.1:3900/acme-offsite/edge"
    }
    assert rules_hit(data) == {"remote-write-target"}


def test_remote_write_target_must_be_a_known_host(data: dict[str, Any]) -> None:
    data["hosts"]["edge"]["modules"]["metrics"]["remote_write"] = {"host": "nowhere"}
    assert rules_hit(data) == {"remote-write-target"}


def test_exposed_ports_need_an_explicit_bind_address(data: dict[str, Any]) -> None:
    del data["hosts"]["central"]["modules"]["ingress"]
    del data["hosts"]["central"]["modules"]["auth"]
    del data["hosts"]["central"]["modules"]["portal"]
    del data["hosts"]["central"]["public_bind"]
    assert rules_hit(data) == {"expose-bind"}


def test_memory_limits_must_fit_the_host_memory(data: dict[str, Any]) -> None:
    data["hosts"]["central"]["memory"] = "1g"
    assert rules_hit(data) == {"memory-budget"}


def test_memory_override_counts_towards_the_budget(data: dict[str, Any]) -> None:
    data["hosts"]["edge"]["memory"] = "5g"
    assert rules_hit(data) == set()
    data["hosts"]["edge"]["modules"]["containers"]["resources"] = {"cadvisor": {"memory": "2g"}}
    assert rules_hit(data) == {"memory-budget"}


def test_unknown_top_level_key_is_a_schema_error(data: dict[str, Any]) -> None:
    data["extra"] = True
    assert rules_hit(data) == {"schema"}


def test_findings_point_at_the_offending_path(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    del web(data)["logs"]
    paths = [finding.path for finding in check_once(manifest_from(data), modules)]
    assert paths == ["services.web"]


def test_every_builtin_module_service_passes_the_catalog_rules(
    modules: dict[str, Module],
) -> None:
    findings = [
        finding
        for path, service in module_catalog_services(modules).items()
        for finding in check_service(path, service)
    ]
    assert findings == []


def test_every_builtin_module_service_references_known_alerts(
    modules: dict[str, Module],
) -> None:
    known = {alert["name"] for module in modules.values() for alert in module.alerts}
    referenced = {
        alert
        for module in modules.values()
        for entry in module.catalog.values()
        for alert in entry["alerts"]
    }
    assert referenced - known == set()


def test_every_builtin_alert_has_a_runbook_page(modules: dict[str, Module]) -> None:
    runbooks = {alert["runbook"] for module in modules.values() for alert in module.alerts}
    pages = ROOT / "docs" / "runbooks"
    assert sorted(r for r in runbooks if not (pages / f"{r}.md").is_file()) == []


def test_two_services_on_one_host_port_and_address_clash() -> None:
    services = {
        "cadvisor": {"ports": ["127.0.0.1:8080:8080"]},
        "portal": {"ports": ["127.0.0.1:8080:8080"]},
        "grafana": {"ports": ["10.8.0.1:3000:3000"]},
    }
    assert [f.rule for f in port_clashes("hosts.box", services)] == ["port-clash"]


def test_the_same_port_on_different_addresses_does_not_clash() -> None:
    services = {
        "a": {"ports": ["127.0.0.1:8080:8080"]},
        "b": {"ports": ["10.8.0.1:8080:8080"]},
    }
    assert port_clashes("hosts.box", services) == []


def test_portal_and_cadvisor_share_a_host_without_clashing(data: dict[str, Any]) -> None:
    data["hosts"]["central"]["modules"]["containers"] = {}
    assert "port-clash" not in rules_hit(data)


def with_compose(data: dict[str, Any], path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    data["hosts"]["central"]["compose"].append(str(path))
    return str(path)


def compose_findings(
    data: dict[str, Any], modules: dict[str, Module], today: date | None = None
) -> list[tuple[str, str, str]]:
    return [
        (finding.path, finding.rule, finding.message)
        for finding in check_once(manifest_from(data), modules, today)
    ]


def test_a_compose_service_without_a_catalog_entry_is_rejected_with_its_fix(
    data: dict[str, Any], modules: dict[str, Module], tmp_path: Path
) -> None:
    text = "services: {payments: {image: acme/payments:1.0}, My_DB: null}"
    file = with_compose(data, tmp_path / "pay.yaml", text)
    assert compose_findings(data, modules) == [
        (
            "hosts.central.compose",
            "service-catalogued",
            f"My_DB of {file} runs on central without a catalog entry, so nothing watches it:"
            " rename it to lower case letters, digits and dashes and describe it under services"
            " with host: central, or say why it needs none in hosts.central.uncatalogued.My_DB",
        ),
        (
            "hosts.central.compose",
            "service-catalogued",
            f"payments of {file} runs on central without a catalog entry, so nothing watches it:"
            " describe it as services.payments with host: central, or say why it needs none in"
            " hosts.central.uncatalogued.payments",
        ),
    ]


def test_a_catalog_entry_of_another_host_does_not_cover_a_compose_service(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    data["hosts"]["edge"]["compose"] = ["apps/web.compose.yaml"]
    data["hosts"]["edge"]["uncatalogued"] = {"mcp": "a standby nobody calls"}
    data["flows"] = []
    assert compose_findings(data, modules) == [
        (
            "hosts.edge.compose",
            "service-catalogued",
            "web of apps/web.compose.yaml runs on edge without a catalog entry, so nothing"
            " watches it: services.web says host: central, so correct that or give this one"
            " its own name, or say why it needs none in hosts.edge.uncatalogued.web",
        )
    ]


@pytest.mark.parametrize(
    ("reason", "rules"),
    [
        ("runs once per deploy", set()),
        ({"en": "runs once per deploy"}, set()),
        ({"reason": "runs once per deploy", "until": "2027-03-31"}, set()),
        ({"reason": "runs once per deploy", "until": "2027-03-30"}, {"service-catalogued"}),
        ("", {"service-catalogued"}),
        ("TODO say why", {"service-catalogued"}),
        (None, {"schema"}),
    ],
)
def test_an_uncatalogued_service_needs_a_reason_that_has_not_ended(
    data: dict[str, Any],
    modules: dict[str, Module],
    tmp_path: Path,
    reason: Any,
    rules: set[str],
) -> None:
    with_compose(data, tmp_path / "jobs.yaml", "services: {db_migrate: {image: acme/web:1.0}}")
    data["hosts"]["central"]["uncatalogued"] = {"db_migrate": reason}
    found = compose_findings(data, modules, date(2027, 3, 31))
    assert {rule for _, rule, _ in found} == rules


def test_an_uncatalogued_entry_warns_before_its_end(data: dict[str, Any], tmp_path: Path) -> None:
    with_compose(data, tmp_path / "jobs.yaml", "services: {migrate: {image: acme/web:1.0}}")
    waiver = {"reason": "runs once per deploy", "until": "2027-03-31"}
    data["hosts"]["central"]["uncatalogued"] = {"migrate": waiver}
    found = check_warnings(manifest_from(data), date(2027, 3, 30))
    assert [(f.path, f.rule) for f in found if f.rule == "service-catalogued"] == [
        ("hosts.central.uncatalogued.migrate", "service-catalogued")
    ]


@pytest.mark.parametrize("name", ["web", "gone"])
def test_an_uncatalogued_entry_that_waives_nothing_is_rejected(
    data: dict[str, Any], modules: dict[str, Module], name: str
) -> None:
    data["hosts"]["central"]["uncatalogued"] = {name: "a sidecar"}
    assert compose_findings(data, modules) == [
        (
            f"hosts.central.uncatalogued.{name}",
            "service-catalogued",
            f"waives nothing: no compose file of central runs {name} without a catalog entry,"
            " remove it",
        )
    ]


TWIN_ADVICE = (
    " one catalog entry or reason covers one container only: {fix} so that each has its own name,"
    " such as <project>-<service>, and give that name its own entry or reason; a network alias"
    " keeps {name} reachable inside its stack"
)
RENAME = "rename the compose service"
ONE_PROJECT = (
    "if these files are one project (a base file and its override), list them with one project"
    " name, as {file: <override>, name: <project>}; otherwise rename the compose service"
)


@pytest.mark.parametrize("order", [("shop", "blog"), ("blog", "shop")])
@pytest.mark.parametrize("covered", ["entry", "reason", "nothing"])
def test_two_projects_of_a_host_cannot_share_a_service_name(
    data: dict[str, Any],
    modules: dict[str, Module],
    tmp_path: Path,
    order: tuple[str, str],
    covered: str,
) -> None:
    for project in order:
        text = f"name: {project}\nservices: {{db: {{image: acme/{project}:1.0}}}}"
        with_compose(data, tmp_path / f"{project}.yaml", text)
    if covered == "entry":
        alert = dict(web(data)["alerts"][0], name="db-down")
        data["services"]["db"] = dict(web(data), alerts=[alert], status={"internal": "a store"})
    if covered == "reason":
        data["hosts"]["central"]["uncatalogued"] = {"db": "the shop rebuilds it every night"}
    blog, shop = tmp_path / "blog.yaml", tmp_path / "shop.yaml"
    assert compose_findings(data, modules) == [
        (
            "hosts.central.compose",
            "service-catalogued",
            f"db runs on central as a service of {blog} (project blog) and of {shop}"
            " (project shop), but" + TWIN_ADVICE.format(name="db", fix=ONE_PROJECT),
        )
    ]


def test_a_base_file_and_its_override_describe_one_container(
    data: dict[str, Any], modules: dict[str, Module], tmp_path: Path
) -> None:
    text = "services: {db: {image: acme/db:1.0}}"
    with_compose(data, tmp_path / "compose.yaml", text)
    with_compose(data, tmp_path / "compose.override.yaml", "services: {db: {mem_limit: 1g}}")
    data["hosts"]["central"]["uncatalogued"] = {"db": "rebuilt every night"}
    assert compose_findings(data, modules) == []


@pytest.mark.parametrize("declared", [True, False])
def test_an_override_of_a_named_project_is_listed_with_its_name(
    data: dict[str, Any], modules: dict[str, Module], tmp_path: Path, declared: bool
) -> None:
    apps = tmp_path / "apps"
    apps.mkdir()
    text = "services: {db: {image: acme/db:1.0}}"
    base = with_compose(data, apps / "compose.yaml", text if declared else f"name: shop\n{text}")
    override = with_compose(data, apps / "compose.override.yaml", "services: {db: {mem_limit: 1g}}")
    listed = data["hosts"]["central"]["compose"]
    if declared:
        listed[-2] = {"file": listed[-2], "name": "shop"}
    data["hosts"]["central"]["uncatalogued"] = {"db": "rebuilt every night"}
    assert compose_findings(data, modules) == [
        (
            "hosts.central.compose",
            "service-catalogued",
            f"db runs on central as a service of {override} (project apps) and of {base}"
            " (project shop), but" + TWIN_ADVICE.format(name="db", fix=ONE_PROJECT),
        )
    ]
    listed[-1] = {"file": listed[-1], "name": "shop"}
    assert compose_findings(data, modules) == []


def test_a_file_two_projects_include_needs_a_copy_for_each(
    data: dict[str, Any], modules: dict[str, Module], tmp_path: Path
) -> None:
    fragment = tmp_path / "db.yaml"
    fragment.write_text("services: {db: {image: acme/db:1.0}}", encoding="utf-8")
    shop = with_compose(data, tmp_path / "shop.yaml", "name: shop\ninclude: [db.yaml]")
    blog = with_compose(data, tmp_path / "blog.yaml", "name: blog\ninclude: [db.yaml]")
    data["hosts"]["central"]["uncatalogued"] = {"db": "rebuilt every night"}
    listed = data["hosts"]["central"]["compose"]
    db = fragment.as_posix()

    def refused(compose: Any, project: str, other: str) -> tuple[str, str, str]:
        return (
            "hosts.central.compose",
            "compose-include",
            f"{compose} includes db.yaml, which the project {other} includes too, but one catalog"
            f" entry or reason covers one container only: give the project {project} its own copy"
            f" of {db} with its own service names, such as <project>-<service>, include that copy"
            f" instead and list it under compose, as {{file: <copy>, name: {project}}}",
        )

    listed.append({"file": db, "name": "shop"})
    assert compose_findings(data, modules) == [refused(blog, "blog", "shop")]
    listed[-1] = {"file": db, "name": "blog"}
    assert compose_findings(data, modules) == [refused(shop, "shop", "blog")]
    listed.append({"file": db, "name": "shop"})
    copies = f"give each project its own copy of {db} and rename the service in the copies"
    assert compose_findings(data, modules) == [
        (
            "hosts.central.compose",
            "service-catalogued",
            f"db runs on central as a service of {db} (project blog) and of {db} (project shop),"
            " but" + TWIN_ADVICE.format(name="db", fix=copies),
        )
    ]
    copy = tmp_path / "blog-db.yaml"
    copy.write_text("services: {blog-db: {image: acme/db:1.0}}", encoding="utf-8")
    (tmp_path / "blog.yaml").write_text("name: blog\ninclude: [blog-db.yaml]", encoding="utf-8")
    listed[-2] = {"file": copy.as_posix(), "name": "blog"}
    data["hosts"]["central"]["uncatalogued"]["blog-db"] = "rebuilt every night"
    assert compose_findings(data, modules) == []


def test_a_compose_service_cannot_take_the_name_of_a_module_service(
    data: dict[str, Any], modules: dict[str, Module], tmp_path: Path
) -> None:
    file = with_compose(data, tmp_path / "mon.yaml", "name: mon\nservices: {grafana: null}")
    expected = [
        (
            "hosts.central.compose",
            "service-catalogued",
            f"grafana runs on central as a service of {file} (project mon) and of the module"
            " grafana, but" + TWIN_ADVICE.format(name="grafana", fix=RENAME),
        )
    ]
    assert compose_findings(data, modules) == expected
    alert = dict(web(data)["alerts"][0], name="grafana-gone")
    entry = dict(web(data), alerts=[alert], status={"internal": "dashboards"})
    data["services"]["grafana"] = entry
    assert compose_findings(data, modules) == expected


def test_an_included_compose_file_must_be_listed_too(
    data: dict[str, Any], modules: dict[str, Module], tmp_path: Path
) -> None:
    nested = tmp_path / "parts"
    nested.mkdir()
    (nested / "db.yaml").write_text("services: {hidden: {image: a/b:1}}", encoding="utf-8")
    file = with_compose(data, tmp_path / "shop.yaml", "name: shop\ninclude: [parts/db.yaml]\n")
    listed = (tmp_path / "parts" / "db.yaml").as_posix()
    assert compose_findings(data, modules) == [
        (
            "hosts.central.compose",
            "compose-include",
            f"{file} includes parts/db.yaml, whose services aye does not see: list it under"
            f" compose too, as {{file: {listed}, name: shop}}",
        )
    ]
    data["hosts"]["central"]["compose"].append({"file": listed, "name": "shop"})
    assert [rule for _, rule, _ in compose_findings(data, modules)] == ["service-catalogued"]
    data["hosts"]["central"]["uncatalogued"] = {"hidden": "a cache the app rebuilds"}
    assert compose_findings(data, modules) == []


def test_an_included_compose_file_is_listed_with_the_project_that_runs_it(
    data: dict[str, Any], modules: dict[str, Module], tmp_path: Path
) -> None:
    nested = tmp_path / "parts"
    nested.mkdir()
    (nested / "db.yaml").write_text("services: {hidden: {image: a/b:1}}", encoding="utf-8")
    file = with_compose(data, tmp_path / "shop.yaml", "name: shop\ninclude: [parts/db.yaml]\n")
    listed = (nested / "db.yaml").as_posix()
    data["hosts"]["central"]["compose"].append(listed)
    data["hosts"]["central"]["uncatalogued"] = {"hidden": "a cache the app rebuilds"}
    assert compose_findings(data, modules) == [
        (
            "hosts.central.compose",
            "compose-include",
            f"{file} includes parts/db.yaml, whose services run in the project shop, but compose"
            f" lists it with the project parts: list it as {{file: {listed}, name: shop}}",
        )
    ]
    data["hosts"]["central"]["compose"][-1] = {"file": listed, "name": "shop"}
    assert compose_findings(data, modules) == []


def test_an_include_that_is_no_local_file_is_rejected(
    data: dict[str, Any], modules: dict[str, Module], tmp_path: Path
) -> None:
    text = "include: ['oci://registry.example/stack:1']"
    file = with_compose(data, tmp_path / "shop.yaml", text)
    assert compose_findings(data, modules) == [
        (
            "hosts.central.compose",
            "compose-include",
            f"{file} includes oci://registry.example/stack:1, which is no file aye can read, so"
            " its services stay unseen: include a local copy and list that under compose",
        )
    ]


@pytest.mark.parametrize(
    ("data", "paths"),
    [
        (None, []),
        ([], []),
        ({"services": {}}, []),
        ({"include": None}, []),
        ({"include": ["a.yaml", {"path": "b.yaml"}, {"path": ["c.yaml", "d.yaml"]}]}, list("abcd")),
    ],
)
def test_compose_includes_reads_every_form(data: Any, paths: list[str]) -> None:
    assert compose_includes(data) == [f"{name}.yaml" for name in paths]
