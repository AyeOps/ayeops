from __future__ import annotations

import ipaddress
import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ayeops import sopsfile
from ayeops.alert_links import board_from, dashboard_problems
from ayeops.autopilot import autopilot_problems, autopilot_warnings
from ayeops.backups import backups_problems, metrics_backup_problems, metrics_backup_warnings
from ayeops.baseline import DASHBOARD_UID as BASELINE_UID
from ayeops.baseline import dashboard as baseline_dashboard
from ayeops.baseline import (
    is_baseline,
    retention_problems,
    retention_warnings,
    rule_names,
    spec_problems,
)
from ayeops.checks import (
    Check,
    check_alerts,
    check_problems,
    service_alerts,
    service_checks,
    sql_baseline,
)
from ayeops.datastores import (
    datastore_problems,
    datastore_warnings,
    offsite_source_problems,
    offsite_source_warnings,
)
from ayeops.downtime import downtime_problems
from ayeops.drill import ALERT as DRILL_ALERT
from ayeops.drill import drill_problems, grafana_place, spec_of
from ayeops.duties import ALERT as DUTY_ALERT
from ayeops.duties import duty_problems
from ayeops.grafana_reader import SERVICE as READER_SERVICE
from ayeops.grafana_reader import consumer_problems, declared, mounts_volume
from ayeops.i18n import is_reserved
from ayeops.incidents import incidents_problems
from ayeops.links import link_problems
from ayeops.local_modules import load_local_modules, with_local_modules
from ayeops.logins import credential_keys, host_logins, registry_problems, registry_warnings
from ayeops.logs import (
    LOKI_DATASOURCE_UID,
    compose_project,
    logs_auth_problems,
    logs_auth_warnings,
    loki_url,
    push_problems,
)
from ayeops.manifest import (
    Manifest,
    schema_errors,
    unknown_profiles,
    unused_profiles,
    version_problems,
)
from ayeops.mcp import mcp_problems
from ayeops.metricstore import (
    RETENTION,
    Reader,
    budget_problems,
    drop_problems,
    ingest_problems,
    ingest_warnings,
    interval_problems,
    query_problems,
    retention_seconds,
)
from ayeops.offsite import objectstore_problems, offsite_problems, shared_key_warnings
from ayeops.portal.brand import brand_problems
from ayeops.portal.graph import reference_findings
from ayeops.portal.icons import known_icons, resolve
from ayeops.promql import filtering_comparisons, may_be_empty
from ayeops.registry import Module, all_alerts, load_modules
from ayeops.render import (
    AUTH_ROUTE,
    DATASOURCE_UID,
    METRICS_PORT,
    SERVICE_SILENCE,
    SLACK_WEBHOOK_ENV,
    SSO,
    FleetRender,
    all_baseline_sources,
    applied_alerts,
    built_dashboards,
    compose_entries,
    compose_file_services,
    grafana_host,
    grafana_queries,
    host_settings,
    host_units,
    ingress_name,
    ingress_names,
    module_rules,
    module_silence,
    project_dashboard_files,
    route_middlewares,
    route_service,
    service_owners,
)
from ayeops.replication import replication_alerts, replication_problems
from ayeops.sentinel import sentinel_problems
from ayeops.status import reporter_problems, status_problems
from ayeops.strict import StrictValidator, load_yaml
from ayeops.texthygiene import manifest_problems
from ayeops.unused import unused_problems
from ayeops.waivers import (
    CATALOGUED_RULE,
    reason_of,
    today_in,
    waiver_errors,
    waiver_warnings,
)
from ayeops.yamlkeys import StrictYAMLError, read_strict

SIZE = re.compile(r"^([0-9]+(?:\.[0-9]+)?)([kmg])$")
SIZE_FACTORS = {"k": 1024, "m": 1024**2, "g": 1024**3}
MEMORY_BUDGET_PCT = 85
TODO = re.compile(r"^todo\b", re.IGNORECASE)
MANIFEST_NAME = re.compile(r"[a-z][a-z0-9-]{0,39}")
GRAFANA_METRICS = "/metrics"
TWILIO_PATHS = ("/api/v2/twilio/call", "/api/v2/twilio/call/status")


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    rule: str
    message: str
    severity: str = "error"

    def __str__(self) -> str:
        return f"{self.severity} [{self.rule}] {self.path}: {self.message}"


def parse_size(value: str) -> int:
    match = SIZE.match(value.strip().lower())
    if match is None:
        raise ValueError(f"not a size: {value!r}")
    return int(float(match.group(1)) * SIZE_FACTORS[match.group(2)])


def filled(value: Any) -> bool:
    if isinstance(value, dict):
        return bool(value) and all(filled(text) for text in value.values())
    text = str(value or "").strip()
    return bool(text) and not TODO.match(text)


def check_alert(path: str, alert: dict[str, Any]) -> list[Finding]:
    findings = []
    if not alert.get("severity"):
        findings.append(Finding(path, "alert-severity", "alert has no severity"))
    if not filled(alert.get("runbook")):
        findings.append(Finding(path, "alert-runbook", "alert has no runbook"))
    return findings


def check_nodata(path: str, alert: dict[str, Any], no_data: str) -> list[Finding]:
    expr = str(alert.get("expr") or "")
    if no_data != "Alerting" or not may_be_empty(expr):
        return []
    operator = (filtering_comparisons(expr) or [">"])[-1]
    return [
        Finding(
            path,
            "alert-filter-nodata",
            f"{expr!r} filters with {operator!r} and returns no series while healthy, and no data "
            f"counts as firing here, so it fires when all is fine: write {operator} bool "
            "so a healthy target yields 0",
        )
    ]


def check_alert_traps(manifest: Manifest, modules: dict[str, Module]) -> list[Finding]:
    findings = [
        finding
        for name, service in sorted(manifest.active_services.items())
        for index, alert in enumerate(service.get("alerts") or [])
        for finding in check_nodata(f"services.{name}.alerts.{index}", alert, SERVICE_SILENCE[0])
    ]
    for name in sorted(manifest.enabled_modules() & set(modules)):
        findings.extend(module_alert_traps(modules[name]))
    return findings


def module_alert_traps(module: Module) -> list[Finding]:
    return [
        finding
        for alert in module.alerts
        for finding in check_nodata(
            f"modules.{module.name}.alerts.{alert['name']}", alert, module_silence(alert)[0]
        )
    ]


def check_service(path: str, service: dict[str, Any]) -> list[Finding]:
    findings = []
    if not filled(service.get("description")):
        findings.append(Finding(path, "service-description", "service has no description"))
    if is_reserved(service):
        return findings
    checks = service.get("checks") or {}
    metrics = service.get("metrics")
    if isinstance(metrics, dict):
        if not filled(reason_of(metrics.get("none"))):
            findings.append(
                Finding(path, "service-metrics", "metrics: none needs a reason, e.g. none: <why>")
            )
    elif not metrics and not checks:
        findings.append(
            Finding(path, "service-metrics", "service has no metric and no explicit metrics: none")
        )
    alerts = service.get("alerts") or []
    if not alerts and not checks and not service.get("replication"):
        findings.append(Finding(path, "service-alerts", "service has no alert"))
    for index, alert in enumerate(alerts):
        findings.extend(check_alert(f"{path}.alerts.{index}", alert))
    for name, check in sorted(checks.items()):
        where = f"{path}.checks.{name}.alert"
        alert = check.get("alert") or {}
        findings.extend(check_alert(where, alert))
        if not alert.get("for"):
            findings.append(Finding(where, "alert-for", "a check alert needs for: <duration>"))
    if not service.get("logs"):
        findings.append(Finding(path, "service-logs", "service has no log source"))
    status = service.get("status") or {}
    if not any(filled(reason_of(status.get(key))) for key in ("public", "internal")):
        findings.append(
            Finding(path, "service-status", "service needs public: <component> or internal: <why>")
        )
    for index, dependency in enumerate(service.get("cloud") or []):
        where = f"{path}.cloud.{index}"
        for field in ("limit", "on_exceed"):
            if not filled(dependency.get(field)):
                findings.append(Finding(where, "cloud-limit", f"cloud dependency has no {field}"))
    return findings


def module_catalog_services(modules: dict[str, Module]) -> dict[str, dict[str, Any]]:
    alerts = all_alerts(modules)
    services: dict[str, dict[str, Any]] = {}
    for module in modules.values():
        for name, entry in module.catalog.items():
            resolved = dict(entry)
            resolved["alerts"] = [
                alerts[alert][1] if alert in alerts else {"name": alert}
                for alert in entry.get("alerts") or []
            ]
            services[f"modules.{module.name}.services.{name}"] = resolved
    return services


def check_local_modules(manifest: Manifest, modules: dict[str, Module]) -> list[Finding]:
    local, problems = load_local_modules(manifest)
    findings = [Finding(*problem) for problem in problems]
    alerts = all_alerts({**modules, **local})
    roots = manifest.module_paths
    for name, module in sorted(local.items()):
        path = f"module_paths.{roots.index(module.path.parent)}.{name}"
        referenced: set[str] = set()
        for service, entry in sorted(module.catalog.items()):
            where = f"{path}.services.{service}"
            names = list(entry.get("alerts") or [])
            referenced.update(names)
            findings.extend(
                Finding(where, "alert-known", f"unknown alert {alert!r}")
                for alert in names
                if alert not in alerts
            )
            resolved = {**entry, "alerts": [alerts[a][1] for a in names if a in alerts]}
            findings.extend(check_service(where, resolved))
        for position, alert in enumerate(module.alerts):
            if alert["name"] not in referenced:
                findings.extend(check_alert(f"{path}.alerts.{position}", alert))
    return findings


def check_modules(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    findings = []
    for host in sorted(manifest.hosts):
        for name in sorted(manifest.dropped_modules(host) - set(modules)):
            path = f"hosts.{host}.modules.{name}"
            findings.append(Finding(path, "module-known", f"unknown module {name!r}"))
        enabled = manifest.host_modules(host)
        for name, overrides in sorted(enabled.items()):
            path = f"hosts.{host}.modules.{name}"
            if name not in modules:
                findings.append(Finding(path, "module-known", f"unknown module {name!r}"))
                continue
            validator = StrictValidator(modules[name].settings_schema)
            for error in sorted(validator.iter_errors(overrides), key=str):
                where = ".".join([path, *map(str, error.absolute_path)])
                findings.append(Finding(where, "module-settings", error.message))
        settings = renders.settings(host)
        for name in sorted(settings):
            for required, match in sorted(modules[name].required(settings[name]).items()):
                actual = settings.get(required)
                if actual is None or any(actual.get(k) != v for k, v in match.items()):
                    wanted = f"{required} {match}" if match else required
                    findings.append(
                        Finding(
                            f"hosts.{host}.modules.{name}",
                            "module-requires",
                            f"{name} needs {wanted} on the same host",
                        )
                    )
    return findings


def check_hosts(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    findings = []
    grafana_hosts = [h for h in manifest.hosts if "grafana" in manifest.host_modules(h)]
    if len(grafana_hosts) > 1:
        findings.append(
            Finding("hosts", "grafana-single", f"grafana is enabled on {len(grafana_hosts)} hosts")
        )
    delivery_hosts = [h for h in manifest.hosts if "delivery" in manifest.host_modules(h)]
    if len(delivery_hosts) > 1:
        findings.append(
            Finding(
                "hosts", "delivery-single", f"delivery is enabled on {len(delivery_hosts)} hosts"
            )
        )
    for host in sorted(manifest.hosts):
        spec = manifest.hosts[host]
        settings = renders.settings(host)
        if any(s.get("expose") for s in settings.values()) and not spec.get("public_bind"):
            findings.append(
                Finding(
                    f"hosts.{host}",
                    "expose-bind",
                    "exposed ports need an explicit public_bind address",
                )
            )
        metrics = settings.get("metrics")
        if metrics is not None:
            findings.extend(check_remote_write(manifest, host, metrics, modules, renders))
        if spec.get("memory"):
            findings.extend(check_memory_budget(manifest, host, modules, renders))
        findings.extend(port_clashes(f"hosts.{host}", renders.compose(host)["services"]))
        for compose, _ in compose_entries(spec):
            if not (manifest.base_dir / compose).is_file():
                findings.append(
                    Finding(f"hosts.{host}.compose", "compose-file", f"{compose} does not exist")
                )
    return findings


def check_compose_yaml(manifest: Manifest) -> list[Finding]:
    findings = []
    for host in sorted(manifest.hosts):
        for compose, _ in compose_entries(manifest.hosts[host]):
            path = manifest.base_dir / compose
            if not path.is_file():
                continue
            try:
                read_strict(path.read_text(encoding="utf-8"), compose, key_types=False)
            except StrictYAMLError as error:
                findings += [
                    Finding(f"hosts.{host}.compose", rule, message)
                    for _, rule, message in error.problems
                ]
    return findings


def port_clashes(path: str, services: dict[str, dict[str, Any]]) -> list[Finding]:
    owners: dict[int, list[tuple[str, str]]] = {}
    for name, service in services.items():
        for spec in service.get("ports") or []:
            parts = str(spec).split(":")
            bind = parts[0] if len(parts) == 3 else "0.0.0.0"
            port = int(parts[-2] if len(parts) > 1 else parts[0])
            owners.setdefault(port, []).append((name, bind))
    findings = []
    for port, users in sorted(owners.items()):
        binds = [bind for _, bind in users]
        if len(users) > 1 and (len(set(binds)) < len(binds) or "0.0.0.0" in binds):
            names = ", ".join(sorted(name for name, _ in users))
            findings.append(
                Finding(path, "port-clash", f"host port {port} is published by {names}")
            )
    return findings


def check_memory_budget(
    manifest: Manifest,
    host: str,
    modules: dict[str, Module],
    renders: FleetRender | None = None,
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    spec = manifest.hosts[host]
    pct = int(spec.get("memory_budget_pct", MEMORY_BUDGET_PCT))
    budget = parse_size(spec["memory"]) * pct // 100
    services = renders.compose(host)["services"]
    containers = sum(parse_size(str(s["mem_limit"])) for s in services.values())
    reserved = sum(parse_size(size) for size in (spec.get("reserved") or {}).values())
    if containers + reserved <= budget:
        return []
    mib = 1024**2
    return [
        Finding(
            f"hosts.{host}",
            "memory-budget",
            f"mem_limit total {containers // mib}m plus reserved {reserved // mib}m"
            f" exceeds {pct} % of memory {spec['memory']} ({budget // mib}m)",
        )
    ]


def check_remote_write(
    manifest: Manifest,
    host: str,
    metrics: dict[str, Any],
    modules: dict[str, Module],
    renders: FleetRender | None = None,
) -> list[Finding]:
    base = f"hosts.{host}.modules.metrics"
    target = metrics.get("remote_write") or {}
    if metrics.get("role") == "agent" and not target:
        return [
            Finding(f"{base}.remote_write", "remote-write-target", "an agent needs remote_write")
        ]
    renders = renders or FleetRender(manifest, modules)
    findings = store_target(manifest, f"{base}.remote_write", target, renders)
    mirror = metrics.get("mirror") or {}
    if not mirror:
        return findings
    path = f"{base}.mirror"
    if mirror.get("host") == host:
        return [*findings, Finding(path, "remote-write-target", f"{host} is this host")]
    if target and target_key(mirror) == target_key(target):
        return [
            *findings,
            Finding(
                path, "remote-write-target", "the mirror repeats remote_write: name another store"
            ),
        ]
    return findings + store_target(manifest, path, mirror, renders)


def target_key(target: dict[str, Any]) -> tuple[str, str]:
    if "host" in target:
        return "host", str(target["host"])
    return "url", str(target.get("url"))


def store_target(
    manifest: Manifest, path: str, target: dict[str, Any], renders: FleetRender
) -> list[Finding]:
    if "host" not in target:
        return []
    central = target["host"]
    if central not in manifest.hosts:
        return [Finding(path, "remote-write-target", f"unknown host {central!r}")]
    central_metrics = renders.settings(central).get("metrics") or {}
    problems = []
    if central_metrics.get("role") != "server":
        problems.append(f"{central} runs no metrics server")
    if METRICS_PORT not in (central_metrics.get("expose") or []):
        problems.append(f"{central} does not expose {METRICS_PORT}")
    if not manifest.hosts[central].get("address"):
        problems.append(f"{central} has no address")
    return [Finding(path, "remote-write-target", problem) for problem in problems]


def alert_readers(manifest: Manifest, modules: dict[str, Module]) -> list[Reader]:
    readers = [
        Reader(f"alert {rule['name']}", str(rule["expr"]), str(rule.get("summary") or ""))
        for name in sorted(manifest.enabled_modules() & set(modules))
        for alert in applied_alerts(manifest, modules, modules[name])
        for rule in module_rules(alert)
    ]
    readers += [
        Reader(f"alert {alert['name']}", str(alert["expr"]), str(alert.get("summary") or ""))
        for service_name, service in sorted(manifest.active_services.items())
        for alert in service_alerts(manifest, service_name, service)
    ]
    return readers


def reads_metrics(panel: dict[str, Any], target: dict[str, Any]) -> bool:
    source = target.get("datasource") or panel.get("datasource") or {}
    kind = source.get("type", "prometheus") if isinstance(source, dict) else "prometheus"
    return bool(target.get("expr")) and kind == "prometheus"


def dicts(items: Any) -> list[dict[str, Any]]:
    return [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []


def board_panels(panels: Any) -> list[dict[str, Any]]:
    found = []
    for panel in dicts(panels):
        found.append(panel)
        found += board_panels(panel.get("panels"))
    return found


def board_readers(where: str, board: dict[str, Any]) -> list[Reader]:
    return [
        Reader(f"{where} panel {panel.get('id')}", str(target["expr"]))
        for panel in board_panels(board.get("panels"))
        for target in dicts(panel.get("targets"))
        if reads_metrics(panel, target)
    ]


def dashboard_readers(manifest: Manifest, modules: dict[str, Module]) -> list[Reader]:
    settings = grafana_host(manifest, modules)
    if settings is None:
        return []
    grafana = settings["grafana"]
    readers = []
    for _, _, board in built_dashboards(manifest, modules, grafana):
        readers += board_readers(f"dashboard {board['uid']}", board)
    for path in project_dashboard_files(manifest, grafana):
        try:
            board = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(board, dict):
            readers += board_readers(f"dashboard {path.name}", board)
    return readers


def portal_readers(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender
) -> list[Reader]:
    if not any("portal" in renders.settings(host) for host in manifest.hosts):
        return []
    from ayeops.portal.live import live_spec

    spec = live_spec(manifest, modules, [], 0, renders)
    readers = [Reader(f"portal query {key}", query) for key, query in spec["queries"].items()]
    ranges = spec["ranges"].items()
    readers += [Reader(f"portal range {key}", item["query"]) for key, item in ranges]
    return readers


def check_metrics_store(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender
) -> list[Finding]:
    findings = [Finding(*problem) for problem in budget_problems(manifest)]
    findings += [Finding(*problem) for problem in ingest_problems(manifest)]
    findings += [Finding(*problem) for problem in interval_problems(manifest)]
    drops = [
        (host, list(settings["metrics"]["drop"]))
        for host in sorted(manifest.hosts)
        for settings in [renders.settings(host)]
        if (settings.get("metrics") or {}).get("drop")
    ]
    if not drops:
        return findings
    readers = alert_readers(manifest, modules)
    readers += dashboard_readers(manifest, modules)
    readers += portal_readers(manifest, modules, renders)
    for host, drop in drops:
        path = f"hosts.{host}.modules.metrics.drop"
        findings += [Finding(*problem) for problem in drop_problems(path, drop, readers)]
    return findings


def compose_services(manifest: Manifest, host: str) -> set[str]:
    return set(compose_file_services(manifest, host))


def alert_names(alert: dict[str, Any]) -> list[str]:
    name = str(alert["name"])
    return rule_names(name, name, alert["baseline"]) if is_baseline(alert) else [name]


def compose_includes(data: Any) -> list[str]:
    entries = data.get("include") if isinstance(data, dict) else None
    paths: list[str] = []
    for entry in entries or []:
        path = entry.get("path") if isinstance(entry, dict) else entry
        paths += [str(item) for item in (path if isinstance(path, list) else [path])]
    return paths


def include_problem(
    manifest: Manifest,
    compose: str,
    project: str,
    included: str,
    listed: set[str],
    others: set[str],
) -> str:
    target = (manifest.base_dir / compose).parent / included
    if not target.is_file():
        return (
            f"{compose} includes {included}, which is no file aye can read, so its services stay"
            " unseen: include a local copy and list that under compose"
        )
    file = Path(os.path.normpath(Path(compose).parent / included)).as_posix()
    if others:
        return (
            f"{compose} includes {included}, which the project {', '.join(sorted(others))} includes"
            " too, but one catalog entry or reason covers one container only: give the project"
            f" {project} its own copy of {file} with its own service names, such as"
            " <project>-<service>, include that copy instead and list it under compose, as"
            f" {{file: <copy>, name: {project}}}"
        )
    if listed:
        return (
            f"{compose} includes {included}, whose services run in the project {project}, but"
            f" compose lists it with the project {', '.join(sorted(listed))}: list it as"
            f" {{file: {file}, name: {project}}}"
        )
    return (
        f"{compose} includes {included}, whose services aye does not see: list it under compose"
        f" too, as {{file: {file}, name: {project}}}"
    )


def check_includes(manifest: Manifest) -> list[Finding]:
    findings = []
    for host in sorted(manifest.hosts):
        entries = compose_entries(manifest.hosts[host])
        listed: dict[Path, set[str]] = {}
        for compose, project_name in entries:
            projects = listed.setdefault((manifest.base_dir / compose).resolve(), set())
            projects.add(compose_project(manifest, compose, project_name))
        includes = []
        includers: dict[Path, set[str]] = {}
        for compose, project_name in entries:
            path = manifest.base_dir / compose
            if not path.is_file():
                continue
            project = compose_project(manifest, compose, project_name)
            for included in compose_includes(load_yaml(path.read_text(encoding="utf-8"))):
                target = (path.parent / included).resolve()
                includes.append((compose, project, included, target))
                includers.setdefault(target, set()).add(project)
        for compose, project, included, target in includes:
            found = listed.get(target, set())
            if project in found:
                continue
            others = includers[target] - {project}
            message = include_problem(manifest, compose, project, included, found, others)
            findings.append(Finding(f"hosts.{host}.compose", "compose-include", message))
    return findings


def catalogue_fix(manifest: Manifest, host: str, name: str) -> str:
    if name in manifest.services:
        other = manifest.services[name].get("host")
        return f"services.{name} says host: {other}, so correct that or give this one its own name"
    if not MANIFEST_NAME.fullmatch(name):
        return (
            "rename it to lower case letters, digits and dashes and describe it under services"
            f" with host: {host}"
        )
    return f"describe it as services.{name} with host: {host}"


def twin_fix(manifest: Manifest, files: list[str]) -> str:
    if len(files) == 1:
        return "rename the compose service"
    if len({(manifest.base_dir / file).resolve() for file in files}) == 1:
        return f"give each project its own copy of {files[0]} and rename the service in the copies"
    return (
        "if these files are one project (a base file and its override), list them with one project"
        " name, as {file: <override>, name: <project>}; otherwise rename the compose service"
    )


def shared_names(
    manifest: Manifest, host: str, modules: dict[str, Module], renders: FleetRender
) -> dict[str, tuple[list[str], str]]:
    projects: dict[str, dict[str, str]] = {}
    for compose, project_name in compose_entries(manifest.hosts[host]):
        path = manifest.base_dir / compose
        if path.is_file():
            data = load_yaml(path.read_text(encoding="utf-8")) or {}
            project = compose_project(manifest, compose, project_name)
            for name in data.get("services") or {}:
                projects.setdefault(name, {})[project] = compose
    owners = service_owners(manifest, host, modules, renders)
    shared = {}
    for name, files in projects.items():
        places = [f"{file} (project {project})" for project, file in sorted(files.items())]
        if name in owners:
            places.append(f"the module {owners[name]}")
        if len(places) > 1:
            shared[name] = (places, twin_fix(manifest, list(files.values())))
    return shared


def check_catalogued(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender
) -> list[Finding]:
    findings = []
    for host in sorted(manifest.hosts):
        waived = manifest.hosts[host].get("uncatalogued") or {}
        shared = shared_names(manifest, host, modules, renders)
        for name, (places, fix) in sorted(shared.items()):
            message = (
                f"{name} runs on {host} as a service of {' and of '.join(places)}, but one catalog"
                f" entry or reason covers one container only: {fix} so that each has its own name,"
                " such as <project>-<service>, and give that name its own entry or reason; a"
                f" network alias keeps {name} reachable inside its stack"
            )
            findings.append(Finding(f"hosts.{host}.compose", CATALOGUED_RULE, message))
        missing = {
            name: service["x-aye-compose"]
            for name, service in compose_file_services(manifest, host).items()
            if name not in shared and manifest.services.get(name, {}).get("host") != host
        }
        for name, compose in sorted(missing.items()):
            if filled(reason_of(waived.get(name))):
                continue
            message = (
                f"{name} of {compose} runs on {host} without a catalog entry, so nothing watches"
                f" it: {catalogue_fix(manifest, host, name)}, or say why it needs none in"
                f" hosts.{host}.uncatalogued.{name}"
            )
            findings.append(Finding(f"hosts.{host}.compose", CATALOGUED_RULE, message))
        for name in sorted(set(waived) - set(missing) - set(shared)):
            message = (
                f"waives nothing: no compose file of {host} runs {name} without a catalog entry,"
                " remove it"
            )
            findings.append(Finding(f"hosts.{host}.uncatalogued.{name}", CATALOGUED_RULE, message))
    return findings


def baseline_specs(
    manifest: Manifest, modules: dict[str, Module]
) -> list[tuple[str, dict[str, Any]]]:
    entries = [
        (f"modules.{name}.alerts.{index}.baseline", alert["baseline"])
        for name in sorted(manifest.enabled_modules() & set(modules))
        for index, alert in enumerate(modules[name].alerts)
        if is_baseline(alert)
    ]
    entries += [
        (f"services.{name}.alerts.{index}.baseline", alert["baseline"])
        for name, service in sorted(manifest.services.items())
        for index, alert in enumerate(service.get("alerts") or [])
        if is_baseline(alert)
    ]
    for check in service_checks(manifest):
        spec = sql_baseline(check)
        if spec is not None:
            entries.append((f"{check.path}.alert.baseline", spec))
    return entries


def baseline_store(manifest: Manifest) -> tuple[str, int] | None:
    place = grafana_place(manifest)
    if place is None:
        return None
    host = place[0]
    metrics = host_settings(manifest, host, load_modules()).get("metrics") or {}
    retention = str(metrics.get("retention"))
    if metrics.get("role") != "server" or not RETENTION.fullmatch(retention):
        return None
    store = f"hosts.{host}.modules.metrics.retention ({retention})"
    return store, retention_seconds(retention)


def check_baselines(manifest: Manifest, modules: dict[str, Module]) -> list[Finding]:
    specs = baseline_specs(manifest, modules)
    problems = [problem for path, spec in specs for problem in spec_problems(path, spec)]
    store = baseline_store(manifest) if specs else None
    if store is not None:
        for path, spec in specs:
            problems += retention_problems(path, spec, *store)
    return [Finding(*problem) for problem in problems]


def baseline_warnings(manifest: Manifest, modules: dict[str, Module]) -> list[tuple[str, str, str]]:
    specs = baseline_specs(manifest, modules)
    store = baseline_store(manifest) if specs else None
    if store is None:
        return []
    return [problem for path, spec in specs for problem in retention_warnings(path, spec, *store)]


def check_services(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    findings = []
    for name, service in sorted(manifest.services.items()):
        path = f"services.{name}"
        findings.extend(check_service(path, service))
        host = service.get("host", "")
        if host not in manifest.hosts:
            findings.append(Finding(path, "service-provided", f"unknown host {host!r}"))
            continue
        provided = (
            set(service_owners(manifest, host, modules, renders))
            | compose_services(manifest, host)
            | set(host_units(manifest, host))
        )
        if name not in provided and not is_reserved(service):
            findings.append(
                Finding(
                    path,
                    "service-provided",
                    f"dead entry: no module, compose file or unit on {host} provides {name}",
                )
            )
    module_alerts = [
        name
        for module in modules.values()
        for alert in module.alerts
        for name in alert_names(alert)
    ]
    service_alerts = [
        name
        for service in manifest.services.values()
        for alert in service.get("alerts") or []
        for name in alert_names(alert)
    ] + [alert["name"] for check in service_checks(manifest) for alert in check_alerts(check)]
    service_alerts += [
        alert["name"]
        for name, service in sorted(manifest.services.items())
        for alert in replication_alerts(manifest, name, service)
    ]
    duty_alerts = [DUTY_ALERT] if manifest.data.get("duties") else []
    place = grafana_place(manifest)
    if place is not None and spec_of(place[1]) is not None:
        duty_alerts.append(DRILL_ALERT)
    for alert, count in sorted(Counter(module_alerts + service_alerts + duty_alerts).items()):
        if count > 1:
            findings.append(
                Finding("services", "alert-unique", f"alert {alert!r} is defined {count} times")
            )
    return findings


def container_ports(service: dict[str, Any]) -> set[int]:
    return {int(str(port).rsplit(":", 1)[-1]) for port in service.get("ports") or []}


def route_url(name: str, domain: str) -> str:
    return f"https://{name}.{domain}"


def check_ingress(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    findings = []
    names: dict[str, list[str]] = {}
    for host in sorted(manifest.hosts):
        settings = renders.settings(host)
        ingress = settings.get("ingress")
        if ingress is None:
            continue
        spec = manifest.hosts[host]
        path = f"hosts.{host}.modules.ingress"
        domain = str(ingress["domain"])
        address = str(spec.get("address") or "")
        if not address:
            findings.append(
                Finding(
                    f"hosts.{host}", "ingress-host", "ingress needs address for its DNS records"
                )
            )
        elif not is_ipv4(address):
            findings.append(
                Finding(
                    f"hosts.{host}",
                    "ingress-host",
                    f"address {address!r} is not an IPv4 address, ingress publishes A records",
                )
            )
        if not spec.get("public_bind"):
            findings.append(
                Finding(f"hosts.{host}", "ingress-host", "ingress needs public_bind for port 443")
            )
        services = renders.compose(host)["services"]
        for route, target in sorted(ingress["routes"].items()):
            names.setdefault(f"{route}.{domain}", []).append(host)
            service, port = str(target).rsplit(":", 1)
            where = f"{path}.routes.{route}"
            if service not in services:
                findings.append(
                    Finding(where, "ingress-route", f"{service} is not rendered on {host}")
                )
                continue
            ports = container_ports(services[service])
            if ports and int(port) not in ports:
                findings.append(
                    Finding(where, "ingress-route", f"{service} does not listen on {port}")
                )
        probed = {
            ingress_name(url)
            for url in (settings.get("probes") or {}).get("http") or []
            if url.startswith("https://")
        }
        routes = sorted(ingress["routes"])
        if not probed & {f"{route}.{domain}" for route in routes}:
            findings.append(
                Finding(
                    path,
                    "ingress-probe",
                    f"probe a route from {host} so tls-expiring watches the certificate,"
                    f" e.g. probes.http: [{route_url(routes[0], domain)}]",
                )
            )
    for name, hosts in sorted(names.items()):
        if len(hosts) > 1:
            findings.append(
                Finding("hosts", "ingress-unique", f"{name} is routed on {', '.join(hosts)}")
            )
    return findings


def check_plain_probes(manifest: Manifest, renders: FleetRender) -> list[Finding]:
    names = ingress_names(manifest)
    return [
        Finding(
            f"hosts.{host}.modules.probes.http",
            "ingress-probe",
            f"{url} gets the redirect of the ingress to HTTPS and never reaches the service,"
            f" probe https://{ingress_name(url)}{urlsplit(url).path}",
        )
        for host in sorted(manifest.hosts)
        for url in (renders.settings(host).get("probes") or {}).get("http") or []
        if urlsplit(url).scheme == "http" and ingress_name(url) in names
    ]


def gated_routes(manifest: Manifest, renders: FleetRender) -> dict[str, tuple[str, str, bool]]:
    found = {}
    for host in sorted(manifest.hosts):
        settings = renders.settings(host)
        ingress = settings.get("ingress") or {}
        twilio = bool((settings.get("oncall") or {}).get("twilio"))
        for route, used in route_middlewares(settings).items():
            target = str(ingress["routes"][route])
            if SSO in used or ("auth" in settings and route_service(target) == "grafana"):
                found[f"{route}.{ingress['domain']}"] = (host, target, twilio)
    return found


def signed_in_part(check: Check, service: str, twilio: bool) -> str | None:
    path = urlsplit(check.target).path
    if service == "grafana":
        return GRAFANA_METRICS if path.startswith(GRAFANA_METRICS) else None
    posted = check.spec.get("method") == "POST"
    callback = twilio and service == "goalert" and posted and path in TWILIO_PATHS
    return None if callback else ""


def check_gated_checks(manifest: Manifest, renders: FleetRender) -> list[Finding]:
    gated = gated_routes(manifest, renders)
    findings = []
    for check in service_checks(manifest):
        name = ingress_name(check.target) if check.type == "http" else ""
        if name not in gated:
            continue
        host, target, twilio = gated[name]
        part = signed_in_part(check, route_service(target), twilio)
        if part is None:
            continue
        findings.append(
            Finding(
                check.path,
                "check-route",
                f"{name}{part} is behind the sign-in, which answers in place of the service: check"
                f" {target} from {host}, with type tcp or as http://{target}{part}",
            )
        )
    return findings


def check_portal(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    findings = []
    for host in sorted(manifest.hosts):
        settings = renders.settings(host)
        if "portal" not in settings:
            continue
        routes = (settings.get("ingress") or {}).get("routes") or {}
        if not any(str(target).rsplit(":", 1)[0] == "portal" for target in routes.values()):
            findings.append(
                Finding(
                    f"hosts.{host}.modules.portal",
                    "portal-route",
                    "route the portal through ingress on the same host, e.g. routes:"
                    " {portal: portal:8080}",
                )
            )
        if (settings.get("metrics") or {}).get("role") != "server":
            findings.append(
                Finding(
                    f"hosts.{host}.modules.portal",
                    "portal-metrics",
                    "the portal proxies live queries to VictoriaMetrics on its own host:"
                    " enable metrics with role: server there",
                )
            )
    return findings


BUILTIN_DATASOURCES = {"grafana", "-- Grafana --", "-- Mixed --", "-- Dashboard --", "__expr__"}


def datasource_refs(node: Any) -> list[str]:
    refs: list[str] = []
    if isinstance(node, dict):
        value = node.get("datasource")
        if isinstance(value, dict) and isinstance(value.get("uid"), str):
            refs.append(value["uid"])
        elif isinstance(value, str):
            refs.append(value)
        for child in node.values():
            refs.extend(datasource_refs(child))
    elif isinstance(node, list):
        for child in node:
            refs.extend(datasource_refs(child))
    return refs


def module_dashboard_uids(manifest: Manifest, modules: dict[str, Module]) -> set[str]:
    uids = set()
    for name in sorted(manifest.enabled_modules() & set(modules)):
        for dashboard in modules[name].dashboards:
            uids.add(str(json.loads(dashboard.read_text(encoding="utf-8")).get("uid")))
    return uids


def check_datasources(path: str, sources: list[dict[str, Any]]) -> list[Finding]:
    findings = []
    for key in ("uid", "name"):
        taken = Counter(str(source[key]) for source in sources)
        taken[DATASOURCE_UID if key == "uid" else "VictoriaMetrics"] += 1
        findings += [
            Finding(f"{path}.datasources", "grafana-datasource-unique", f"{key} {value!r} is taken")
            for value, count in sorted(taken.items())
            if count > 1
        ]
    return findings


def check_dashboards(path: str, directory: Path, known: set[str], taken: set[str]) -> list[Finding]:
    files = sorted(directory.glob("*.json")) if directory.is_dir() else []
    if not files:
        return [Finding(f"{path}.dashboards", "grafana-dashboards", f"no *.json in {directory}")]
    findings = []
    for file in files:
        where = f"{path}.dashboards.{file.name}"
        try:
            data = json.loads(file.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            findings.append(Finding(where, "grafana-dashboards", f"not JSON: {error}"))
            continue
        uid = data.get("uid") if isinstance(data, dict) else None
        if not isinstance(uid, str) or not uid:
            findings.append(Finding(where, "grafana-dashboards", "a dashboard needs a uid"))
        elif uid in taken:
            findings.append(Finding(where, "grafana-dashboard-uid", f"uid {uid!r} is taken"))
        else:
            taken.add(uid)
        for ref in sorted(set(datasource_refs(data))):
            if ref.startswith("$") or ref in BUILTIN_DATASOURCES or ref in known:
                continue
            findings.append(
                Finding(
                    where,
                    "grafana-datasource",
                    f"datasource {ref!r} is not declared: add it under datasources"
                    " or point the panels at a declared uid",
                )
            )
    return findings


def check_grafana(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    findings = []
    for host in sorted(manifest.hosts):
        settings = renders.settings(host).get("grafana")
        if settings is None:
            continue
        path = f"hosts.{host}.modules.grafana"
        sources = list(settings.get("datasources") or [])
        findings += check_datasources(path, sources)
        if settings.get("dashboards"):
            known = {DATASOURCE_UID, "VictoriaMetrics"}
            known |= {str(source["uid"]) for source in sources}
            known |= {str(source["name"]) for source in sources}
            if loki_url(manifest, host):
                known |= {LOKI_DATASOURCE_UID, "Loki"}
            directory = manifest.base_dir / str(settings["dashboards"])
            taken = module_dashboard_uids(manifest, modules)
            findings += check_dashboards(path, directory, known, taken)
    return findings


def check_grafana_reader(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    findings = []
    for host in sorted(manifest.hosts):
        grafana_here = "grafana" in renders.settings(host)
        services = renders.compose(host)["services"]
        for name, service in sorted(services.items()):
            owner = service["labels"]["io.ayeops.module"]
            path = f"hosts.{host}.modules.{owner}"
            if declared(modules[owner].catalog.get(name) or {}):
                problems = consumer_problems(name, service, grafana_here)
                findings += [Finding(path, "grafana-reader-mount", text) for text in problems]
            elif name != READER_SERVICE and mounts_volume(service):
                findings.append(
                    Finding(
                        path,
                        "grafana-reader-mount",
                        f"{name} mounts the reader token without grafana_reader: true"
                        " in its catalog entry",
                    )
                )
    return findings


def known_dashboards(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> dict[str, frozenset[int]]:
    renders = renders or FleetRender(manifest, modules)
    known = {}
    for module in modules.values():
        for dashboard in module.dashboards:
            if dashboard.is_file():
                board = board_from(module.name, json.loads(dashboard.read_text(encoding="utf-8")))
                known[board.uid] = frozenset(panel.id for panel in board.panels)
    for host in sorted(manifest.hosts):
        settings = renders.settings(host).get("grafana")
        for dashboard in project_dashboard_files(manifest, settings or {}):
            try:
                data = json.loads(dashboard.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if isinstance(data, dict) and data.get("uid"):
                board = board_from("", data)
                known[board.uid] = frozenset(panel.id for panel in board.panels)
    return known


def check_alert_dashboards(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    entries = [
        (f"modules.{name}.alerts.{index}", alert)
        for name in sorted(manifest.enabled_modules() & set(modules))
        for index, alert in enumerate(modules[name].alerts)
    ]
    entries += [
        (f"services.{name}.alerts.{index}", alert)
        for name, service in sorted(manifest.services.items())
        for index, alert in enumerate(service.get("alerts") or [])
    ]
    entries += [
        (f"services.{check.service}.checks.{check.name}.alert", dict(check.spec.get("alert") or {}))
        for check in service_checks(manifest)
    ]
    known = known_dashboards(manifest, modules, renders)
    sources = all_baseline_sources(manifest, modules)
    if sources:
        board = board_from("", baseline_dashboard(sources))
        known[BASELINE_UID] = frozenset(panel.id for panel in board.panels)
    return [Finding(*problem) for problem in dashboard_problems(entries, known)]


def check_auth(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    findings = []
    for host in sorted(manifest.hosts):
        settings = renders.settings(host)
        ingress = settings.get("ingress")
        auth = settings.get("auth")
        if ingress is None:
            continue
        path = f"hosts.{host}.modules"
        if auth is None:
            if not ingress.get("without_auth"):
                findings.append(
                    Finding(
                        f"{path}.ingress",
                        "ingress-auth",
                        "ingress publishes UIs without a sign-in: enable auth on the same host,"
                        " or set without_auth: <why>",
                    )
                )
            continue
        own_routes = (manifest.host_modules(host).get("ingress") or {}).get("routes") or {}
        if AUTH_ROUTE in own_routes:
            findings.append(
                Finding(
                    f"{path}.ingress.routes.{AUTH_ROUTE}",
                    "auth-route",
                    f"the name {AUTH_ROUTE} is the sign-in callback of the auth module",
                )
            )
        for name in auth.get("open") or []:
            if name not in own_routes:
                findings.append(
                    Finding(f"{path}.auth.open", "auth-open", f"{name} is not an ingress route")
                )
        for email in sorted(set(auth.get("admins") or []) - set(auth.get("emails") or [])):
            findings.append(
                Finding(f"{path}.auth.admins", "auth-admins", f"{email} is not in emails")
            )
        if auth.get("provider") == "oidc" and "grafana" in settings and not auth.get("endpoints"):
            findings.append(
                Finding(
                    f"{path}.auth",
                    "auth-endpoints",
                    "Grafana's generic OAuth needs endpoints: {authorize, token, userinfo}"
                    " from the issuer's /.well-known/openid-configuration",
                )
            )
    return findings


def check_icons(manifest: Manifest) -> list[Finding]:
    declared = [
        *((f"hosts.{name}", spec.get("icon")) for name, spec in manifest.hosts.items()),
        *((f"services.{name}", spec.get("icon")) for name, spec in manifest.services.items()),
        *((f"externals.{name}", spec.get("icon")) for name, spec in manifest.externals.items()),
    ]
    known = ", ".join(sorted(known_icons()))
    return [
        Finding(f"{path}.icon", "icon-known", f"unknown icon {icon!r}; known: {known}, mcp")
        for path, icon in declared
        if icon and resolve(str(icon)) is None
    ]


MAIL_DOMAIN = re.compile(r"^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?[.])+[a-z]{2,63}$", re.IGNORECASE)
IMPLICIT_TLS_PORT = 465


def check_mail(manifest: Manifest) -> list[Finding]:
    findings = []
    mail = manifest.mail
    if mail is not None:
        domain = mail["from"].rpartition("@")[2]
        if not MAIL_DOMAIN.match(domain):
            findings.append(Finding("mail.from", "mail-from", f"{domain!r} is not a domain"))
        if (mail["tls"] == "tls") != (mail["port"] == IMPLICIT_TLS_PORT):
            findings.append(
                Finding("mail.tls", "mail-tls", "tls: tls means port 465, the others another port")
            )
    if manifest.contact == "email":
        if mail is None:
            findings.append(Finding("alerting.contact", "mail-contact", "contact email needs mail"))
        if not manifest.alert_emails:
            findings.append(
                Finding("alerting.emails", "mail-contact", "contact email needs emails")
            )
    elif manifest.alert_emails:
        findings.append(
            Finding("alerting.emails", "mail-contact", "emails are read only with contact email")
        )
    return findings


SLACK_WEBHOOK = re.compile(r"hooks\.slack(-gov)?\.com/", re.IGNORECASE)


def text_values(value: Any, path: str) -> list[tuple[str, str]]:
    if isinstance(value, dict):
        return [
            found
            for key, item in value.items()
            for found in text_values(item, f"{path}.{key}" if path else str(key))
        ]
    if isinstance(value, list):
        return [
            found
            for index, item in enumerate(value)
            for found in text_values(item, f"{path}[{index}]")
        ]
    return [(path, value)] if isinstance(value, str) else []


def check_slack(manifest: Manifest) -> list[Finding]:
    return [
        Finding(
            path,
            "slack-webhook",
            f"a Slack webhook URL is a secret: put it into {SLACK_WEBHOOK_ENV} in the .env of "
            "the host, not into the manifest",
        )
        for path, text in text_values(manifest.raw, "")
        if SLACK_WEBHOOK.search(text)
    ]


def check_references(
    manifest: Manifest, modules: dict[str, Module], renders: FleetRender | None = None
) -> list[Finding]:
    renders = renders or FleetRender(manifest, modules)
    return [
        Finding(path, rule, message)
        for path, rule, message in reference_findings(manifest, modules, renders)
    ]


def is_ipv4(address: str) -> bool:
    try:
        ipaddress.IPv4Address(address)
    except ValueError:
        return False
    return True


def check_oncall(manifest: Manifest) -> list[Finding]:
    findings = []
    for host in sorted(manifest.hosts):
        settings = manifest.host_modules(host).get("oncall")
        if settings is None:
            continue
        path = f"hosts.{host}.modules.oncall"
        if manifest.contact == "none":
            findings.append(
                Finding(
                    "alerting.contact",
                    "oncall-fallback",
                    "oncall needs contact telegram, slack or email: critical alerts go there too, "
                    "so a stopped on-call path never means silence",
                )
            )
        steps = settings.get("escalation")
        if steps and not any("notify" in step for step in steps):
            findings.append(
                Finding(
                    f"{path}.escalation",
                    "oncall-person",
                    "no step has notify: person, so GoAlert would page nobody",
                )
            )
        if not settings.get("twilio"):
            continue
        if not (settings.get("person") or {}).get("phone"):
            findings.append(Finding(f"{path}.person", "oncall-phone", "twilio needs person.phone"))
            continue
        address = private_route(manifest, host, str(settings["url"]))
        if address is not None:
            findings.append(
                Finding(
                    f"{path}.twilio",
                    "oncall-twilio",
                    f"Twilio fetches every call from {settings['url']}, and the ingress address "
                    f"{address} is not reachable from the internet: the voice call could never "
                    "be verified or delivered",
                )
            )
    return findings


def private_route(manifest: Manifest, host: str, url: str) -> str | None:
    ingress = manifest.host_modules(host).get("ingress") or {}
    names = {f"{name}.{ingress.get('domain')}" for name in ingress.get("routes") or {}}
    address = str(manifest.hosts[host].get("address", ""))
    if urlsplit(url).hostname not in names or not is_ipv4(address):
        return None
    return None if ipaddress.IPv4Address(address).is_global else address


def known_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def zone_settings(manifest: Manifest) -> list[tuple[str, Any]]:
    found: list[tuple[str, Any]] = []
    if "timezone" in manifest.data:
        found.append(("timezone", manifest.data["timezone"]))
    for host in sorted(manifest.hosts):
        for name, settings in sorted(manifest.host_modules(host).items()):
            path = f"hosts.{host}.modules.{name}"
            if "timezone" in settings:
                found.append((f"{path}.timezone", settings["timezone"]))
            for key, value in sorted(settings.items()):
                if isinstance(value, dict) and "timezone" in value:
                    found.append((f"{path}.{key}.timezone", value["timezone"]))
    return found


def check_timezones(manifest: Manifest) -> list[Finding]:
    return [
        Finding(path, "timezone", f"unknown time zone {zone!r}; use an IANA name like Europe/Kyiv")
        for path, zone in zone_settings(manifest)
        if not known_zone(str(zone))
    ]


def check_waivers(manifest: Manifest, today: date | None = None) -> list[Finding]:
    day = today or today_in(manifest.timezone)
    return [Finding(*problem) for problem in waiver_errors(manifest, day)]


def check_duties(manifest: Manifest, today: date | None = None) -> list[Finding]:
    day = today or today_in(manifest.timezone)
    return [Finding(*problem) for problem in duty_problems(manifest, day)]


def sops_hosts(manifest: Manifest, renders: FleetRender) -> list[str]:
    return [
        host
        for host in sorted(manifest.hosts)
        if sopsfile.uses_sops(renders.settings(host).get("secrets"))
    ]


def sops_logins(manifest: Manifest, renders: FleetRender, host: str) -> list[str]:
    return credential_keys(host_logins(manifest, host, renders.compose(host)))


def sops_keys(manifest: Manifest, host: str) -> tuple[list[str], list[str]]:
    path = sopsfile.host_file(manifest.base_dir, host)
    if not path.is_file():
        return [], [
            f"{sopsfile.shown(host)} does not exist next to the manifest; aye secrets gen"
            f" --provider sops --host {host} creates it"
        ]
    try:
        text = path.read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:
        return [], [f"{sopsfile.shown(host)} is not UTF-8"]
    problems = sopsfile.file_problems(text)
    if problems:
        return [], [f"{sopsfile.shown(host)}: {problem}" for problem in problems]
    return sopsfile.encrypted_keys(text), []


def check_sops(manifest: Manifest, renders: FleetRender) -> list[Finding]:
    findings = []
    for host in sorted(manifest.hosts):
        path = f"hosts.{host}.modules.secrets"
        overrides = manifest.host_modules(host).get("secrets") or {}
        for message in sopsfile.provider_problems(overrides):
            findings.append(Finding(path, "secrets-provider", message))
    for host in sops_hosts(manifest, renders):
        path = f"hosts.{host}.modules.secrets"
        keys, problems = sops_keys(manifest, host)
        findings += [Finding(path, "secrets-sops-file", message) for message in problems]
        if problems:
            continue
        compose = json.dumps(renders.compose(host))
        missing, _ = sopsfile.key_problems(
            keys, compose, sopsfile.shown(host), sops_logins(manifest, renders, host)
        )
        findings += [Finding(path, "secrets-sops-keys", message) for message in missing]
    return findings


def sops_warnings(manifest: Manifest, modules: dict[str, Module]) -> list[tuple[str, str, str]]:
    renders = FleetRender(manifest, modules)
    problems = []
    for host in sops_hosts(manifest, renders):
        keys, broken = sops_keys(manifest, host)
        if broken:
            continue
        compose = json.dumps(renders.compose(host))
        _, unused = sopsfile.key_problems(
            keys, compose, sopsfile.shown(host), sops_logins(manifest, renders, host)
        )
        problems += [
            (f"hosts.{host}.modules.secrets", "secrets-sops-unused", message) for message in unused
        ]
    return problems


def unused_warnings(manifest: Manifest, modules: dict[str, Module]) -> list[tuple[str, str, str]]:
    problems = unused_profiles(manifest.raw)
    if unknown_profiles(manifest.raw) or check_local_modules(manifest, modules):
        return problems
    known = with_local_modules(manifest, modules)
    problems += registry_warnings(manifest, FleetRender(manifest, known).compose)
    problems += unused_problems(manifest, known) + sops_warnings(manifest, known)
    return problems + baseline_warnings(manifest, known)


def check_warnings(
    manifest: Manifest, today: date | None = None, modules: dict[str, Module] | None = None
) -> list[Finding]:
    if blocking_findings(manifest, modules or load_modules()):
        return []
    day = today or today_in(manifest.timezone)
    problems = waiver_warnings(manifest, day) + datastore_warnings(manifest, compose_file_services)
    problems += metrics_backup_warnings(manifest) + ingest_warnings(manifest)
    problems += logs_auth_warnings(manifest) + autopilot_warnings(manifest)
    problems += shared_key_warnings(manifest) + offsite_source_warnings(manifest)
    if modules is not None:
        problems += unused_warnings(manifest, modules)
    return sorted(Finding(*problem, severity="warning") for problem in problems)


def blocking_findings(manifest: Manifest, modules: dict[str, Module]) -> list[Finding]:
    pinned = [Finding(*problem) for problem in version_problems(manifest.raw)]
    if pinned:
        return pinned
    errors = [Finding(path, "schema", message) for path, message in schema_errors(manifest.raw)]
    errors += [Finding(*problem) for problem in unknown_profiles(manifest.raw)]
    if errors:
        return sorted(errors)
    findings = check_local_modules(manifest, modules)
    findings += check_compose_yaml(manifest)
    if findings:
        return sorted(findings)
    return sorted(check_modules(manifest, with_local_modules(manifest, modules)))


def check_manifest(
    manifest: Manifest, modules: dict[str, Module], today: date | None = None
) -> list[Finding]:
    findings = blocking_findings(manifest, modules)
    if findings:
        return findings
    modules = with_local_modules(manifest, modules)
    renders = FleetRender(manifest, modules)
    findings += check_hosts(manifest, modules, renders)
    findings += check_services(manifest, modules, renders)
    findings += check_catalogued(manifest, modules, renders)
    findings += check_includes(manifest)
    findings += check_ingress(manifest, modules, renders)
    findings += check_plain_probes(manifest, renders)
    findings += check_gated_checks(manifest, renders)
    findings += check_portal(manifest, modules, renders)
    findings += check_grafana(manifest, modules, renders)
    findings += check_grafana_reader(manifest, modules, renders)
    findings += check_alert_dashboards(manifest, modules, renders)
    findings += check_metrics_store(manifest, modules, renders)
    findings += check_baselines(manifest, modules)
    findings += check_auth(manifest, modules, renders)
    findings += check_icons(manifest)
    findings += check_mail(manifest)
    findings += check_slack(manifest)
    findings += check_sops(manifest, renders)
    findings += check_oncall(manifest)
    findings += check_timezones(manifest)
    findings += [Finding(*problem) for problem in incidents_problems(manifest)]
    findings += [Finding(*problem) for problem in brand_problems(manifest)]
    findings += [Finding(*problem) for problem in push_problems(manifest)]
    findings += [Finding(*problem) for problem in logs_auth_problems(manifest)]
    findings += [Finding(*problem) for problem in check_problems(manifest)]
    findings += [Finding(*problem) for problem in downtime_problems(manifest)]
    findings += [Finding(*problem) for problem in offsite_problems(manifest)]
    findings += [Finding(*problem) for problem in backups_problems(manifest)]
    findings += [Finding(*problem) for problem in metrics_backup_problems(manifest)]
    findings += [Finding(*problem) for problem in objectstore_problems(manifest)]
    findings += [Finding(*problem) for problem in datastore_problems(manifest)]
    findings += [Finding(*problem) for problem in offsite_source_problems(manifest)]
    findings += [Finding(*problem) for problem in replication_problems(manifest)]
    findings += [Finding(*problem) for problem in mcp_problems(manifest)]
    findings += [Finding(*problem) for problem in registry_problems(manifest, renders.compose)]
    findings += check_references(manifest, modules, renders)
    findings += check_alert_traps(manifest, modules)
    findings += [Finding(*problem) for problem in status_problems(manifest)]
    findings += [Finding(*problem) for problem in reporter_problems(manifest)]
    findings += [Finding(*problem) for problem in sentinel_problems(manifest)]
    findings += [Finding(*problem) for problem in drill_problems(manifest)]
    findings += [Finding(*problem) for problem in link_problems(manifest)]
    findings += [Finding(*problem) for problem in autopilot_problems(manifest)]
    findings += [Finding(*problem) for problem in manifest_problems(manifest.raw)]
    findings += check_waivers(manifest, today)
    findings += check_duties(manifest, today)
    if not manifest.runbook_base_url and (manifest.services or manifest.enabled_modules()):
        findings.append(Finding("runbook_base_url", "alert-runbook", "runbook_base_url is not set"))
    if not findings and grafana_host(manifest, modules) is not None:
        queries = grafana_queries(manifest, modules)
        findings += [Finding(*problem) for problem in query_problems(queries)]
    return sorted(findings)
