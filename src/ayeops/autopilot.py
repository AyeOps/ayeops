from __future__ import annotations

import json
import re
from collections.abc import Iterator
from typing import Any

from ayeops.downtime import rest_of
from ayeops.logs import loki_url
from ayeops.manifest import Manifest
from ayeops.registry import Module, load_modules

NAME = "autopilot"
ACT = "act"
RECONCILER = "reconciler"
ONCALL = "oncall"
SEVERITIES = "critical|page"
CAUSES = (
    "container-down",
    "bad-change",
    "disk-full",
    "host-down",
    "dependency-down",
    "cert-or-dns",
    "other",
)
EXECUTABLE = ("restart-container",)
PROPOSALS = ("redeploy-previous-render", "prune-build-cache", "needs-a-person")
OWN_SERVICES = frozenset({NAME, RECONCILER})
ACTIONS_ENV = "AYE_RECONCILER_ACTIONS"
CATALOG_FILE = "autopilot/catalog.json"
INCIDENTS_JOURNAL = "/incidents/incidents.jsonl"
DESCRIPTION_CHARS = 300
ENV_REFERENCE = re.compile(r"\$\{([A-Z][A-Z0-9_]*[A-Z0-9])")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")
OWN_ENV = re.compile(r"^AYE_AUTOPILOT_|^AYE_ONCALL_TELEGRAM_TOKEN$")
RECEIVER = {
    "uid": "aye-autopilot",
    "type": "webhook",
    "settings": {
        "url": "http://autopilot:8080/grafana",
        "httpMethod": "POST",
        "authorization_scheme": "Bearer",
        "authorization_credentials": "${AYE_AUTOPILOT_WEBHOOK_SECRET}",
    },
}
ROUTE = {
    "receiver": NAME,
    "object_matchers": [["severity", "=~", SEVERITIES], ["drill", "!=", "true"]],
    "continue": True,
    "group_wait": "0s",
}

Problem = tuple[str, str, str]


def normalized_actions(settings: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {
        str(cause): {
            str(action): str((options or {}).get("confirm") or "always")
            for action, options in sorted((actions or {}).items())
        }
        for cause, actions in sorted((settings.get("actions") or {}).items())
    }


def acts(all_settings: dict[str, Any]) -> bool:
    return (all_settings.get(NAME) or {}).get("mode") == ACT


def autopilot_context(
    manifest: Manifest, host: str, all_settings: dict[str, Any]
) -> dict[str, Any]:
    if NAME not in all_settings:
        return {}
    person = (all_settings.get("oncall") or {}).get("person") or {}
    return {
        "loki_url": loki_url(manifest, host) or "",
        "chat_id": str(person.get("telegram_chat_id") or ""),
        "incidents": INCIDENTS_JOURNAL if "incidents" in all_settings else "",
        "actions": normalized_actions(all_settings[NAME]),
        "executor": acts(all_settings) and RECONCILER in all_settings,
    }


def executor_targets(manifest: Manifest, host: str, desired: dict[str, list[str]]) -> list[str]:
    found = []
    for name, entry in sorted(manifest.active_services.items()):
        if entry.get("host") != host or name in OWN_SERVICES:
            continue
        projects = [project for project, services in sorted(desired.items()) if name in services]
        if len(projects) == 1:
            found.append(f"{projects[0]}/{name}")
    return found


def executor_policy(
    manifest: Manifest, host: str, desired: dict[str, list[str]], settings: dict[str, Any]
) -> str:
    actions = {action for found in normalized_actions(settings).values() for action in found}
    data = {
        "actions": sorted(actions),
        "targets": executor_targets(manifest, host, desired),
        "per_hour": settings["actions_per_hour"],
        "per_day": settings["actions_per_day"],
    }
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def rendered_targets(manifest: Manifest, modules: dict[str, Module], host: str) -> dict[str, Any]:
    from ayeops.render import FleetRender

    services = FleetRender(manifest, modules).compose(host)["services"]
    environment = (services.get(RECONCILER) or {}).get("environment") or {}
    policy = json.loads(environment.get(ACTIONS_ENV) or "{}")
    found: dict[str, Any] = {}
    for entry in policy.get("targets") or []:
        project, _, service = str(entry).partition("/")
        found[service] = {"project": project, "service": service}
    return found


def literal(text: str) -> str:
    return str(text).replace("$$", "$")


HELD_MARKER = ") unless on (host) ("


def unheld(expr: str) -> str:
    if not expr.startswith("("):
        return expr
    inners = (expr[1 : found.start()] for found in re.finditer(re.escape(HELD_MARKER), expr))
    return next((inner for inner in inners if expr.endswith(f" or 0 * ({inner})")), expr)


def rule_expr(rule: dict[str, Any]) -> str:
    for query in rule.get("data") or []:
        expr = (query.get("model") or {}).get("expr")
        if expr:
            return rest_of(unheld(str(expr)))
    return ""


def trigger_rules(rules: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for group in rules.get("groups") or []:
        for rule in group.get("rules") or []:
            labels = rule.get("labels") or {}
            if str(labels.get("severity")) not in SEVERITIES.split("|"):
                continue
            found[str(rule["uid"])] = {
                "title": literal(rule["title"]),
                "expr": literal(rule_expr(rule)),
                "severity": labels["severity"],
                "module": labels.get("module"),
                "service": labels.get("service"),
                "runbook_url": literal((rule.get("annotations") or {}).get("runbook_url") or ""),
            }
    return found


def service_entries(
    manifest: Manifest, modules: dict[str, Module], act_host: str = ""
) -> dict[str, dict[str, Any]]:
    from ayeops.portal.live import live_spec

    services = {
        name: entry
        for name, entry in manifest.active_services.items()
        if entry.get("host") in manifest.hosts
    }
    keys = [(str(entry["host"]), name) for name, entry in services.items()]
    live = live_spec(manifest, modules, keys, 0)["services"]
    found: dict[str, dict[str, Any]] = {}
    for name, entry in sorted(services.items()):
        host = str(entry["host"])
        description = str(entry.get("description") or "")
        found[name] = {
            "host": host,
            "container": (live.get(f"{host}/{name}") or {}).get("container"),
            "depends_on": [str(d) for d in entry.get("depends_on") or []],
            "description": description[:DESCRIPTION_CHARS],
        }
    if act_host:
        targets = rendered_targets(manifest, modules, act_host)
        for name, item in found.items():
            item["probes"] = list((live.get(f"{item['host']}/{name}") or {}).get("probe") or [])
            if item["host"] == act_host and name in targets:
                item["compose"] = targets[name]
    return found


def env_settings(value: Any, key: str = "") -> Iterator[str]:
    if isinstance(value, dict):
        for name, inner in value.items():
            yield from env_settings(inner, str(name))
    elif isinstance(value, list):
        for item in value:
            yield from env_settings(item, key)
    elif isinstance(value, str) and key.endswith("_env") and ENV_NAME.match(value):
        yield value


def secret_names(manifest: Manifest, modules: dict[str, Module]) -> list[str]:
    from ayeops.permissions import host_generated

    names: set[str] = set()
    used = {name for host in manifest.hosts for name in manifest.host_modules(host)}
    for name in sorted(used & set(modules)):
        module = modules[name]
        if (module.path / "compose.yaml.j2").exists():
            names.update(ENV_REFERENCE.findall(module.template("compose.yaml.j2")))
        for entry in [*module.permissions, *module.generated]:
            names.update(env for env in entry.get("env") or [] if ENV_NAME.match(str(env)))
    for host in manifest.hosts:
        names.update(env_settings(manifest.host_modules(host)))
        names.update(item.env for item in host_generated(manifest, modules, host))
    return sorted(names)


def act_host(manifest: Manifest, modules: dict[str, Module], host: str) -> str:
    if not host or NAME not in modules:
        return ""
    settings = manifest.host_modules(host).get(NAME)
    if settings is None:
        return ""
    return host if modules[NAME].settings(settings).get("mode") == ACT else ""


def autopilot_catalog(
    manifest: Manifest, modules: dict[str, Module], rules: dict[str, Any], host: str = ""
) -> str:
    data = {
        "rules": trigger_rules(rules),
        "services": service_entries(manifest, modules, act_host(manifest, modules, host)),
        "secret_names": secret_names(manifest, modules),
    }
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def autopilot_problems(manifest: Manifest) -> list[Problem]:
    known = load_modules()
    if NAME not in known:
        return []
    problems: list[Problem] = []
    for host in sorted(manifest.hosts):
        enabled = manifest.host_modules(host)
        if NAME not in enabled:
            continue
        settings = known[NAME].settings(enabled[NAME])
        path = f"hosts.{host}.modules.{NAME}"
        if manifest.contact == "none":
            problems.append(
                (
                    "alerting.contact",
                    "autopilot-contact",
                    "autopilot needs contact telegram, slack or email: its webhook is a route "
                    "of the notification policy, which needs a default contact",
                )
            )
        if settings["runner"] == "claude-code" and not settings.get("claude_binary"):
            problems.append(
                (
                    f"{path}.claude_binary",
                    "autopilot-runner",
                    "runner claude-code needs claude_binary, the host path of the claude binary",
                )
            )
        if settings["auth"] == "subscription" and settings["runner"] != "claude-code":
            problems.append(
                (f"{path}.auth", "autopilot-runner", "auth subscription needs runner claude-code")
            )
        if settings["post_verdict"] and "oncall" not in enabled:
            problems.append(
                (
                    f"{path}.post_verdict",
                    "autopilot-verdict",
                    "post_verdict posts to the on-call chat and needs oncall on the same host",
                )
            )
        for index, text in enumerate(settings.get("mask") or []):
            try:
                pattern = re.compile(text)
            except re.error as error:
                problems.append(
                    (
                        f"{path}.mask[{index}]",
                        "autopilot-mask",
                        f"mask {text!r} is not a regular expression: {error}",
                    )
                )
                continue
            if pattern.match("") is not None:
                problems.append(
                    (
                        f"{path}.mask[{index}]",
                        "autopilot-mask",
                        f"mask {text!r} matches the empty string",
                    )
                )
        for index, env in enumerate(settings.get("mask_env") or []):
            if OWN_ENV.match(env):
                problems.append(
                    (
                        f"{path}.mask_env[{index}]",
                        "autopilot-mask",
                        f"{env} is a variable of the autopilot itself and is masked already",
                    )
                )
        caps = [("day_usd", settings["day_usd"])]
        if settings.get("quiet_hours"):
            caps.append(("night_usd", settings["night_usd"]))
        for key, cap in caps:
            if float(settings["run_usd"]) > float(cap):
                problems.append(
                    (
                        f"{path}.{key}",
                        "autopilot-caps",
                        f"{key} {cap} is below run_usd {settings['run_usd']}, so no run starts",
                    )
                )
        problems += act_problems(settings, enabled, path, known)
    return problems


def act_problems(
    settings: dict[str, Any], enabled: dict[str, Any], path: str, known: dict[str, Module]
) -> list[Problem]:
    rule = "autopilot-act"
    problems: list[Problem] = []
    for cause, actions in sorted((settings.get("actions") or {}).items()):
        if cause not in CAUSES:
            problems.append(
                (
                    f"{path}.actions.{cause}",
                    rule,
                    f"{cause} is not a cause class; the classes are {', '.join(CAUSES)}",
                )
            )
        for action in sorted(actions or {}):
            where = f"{path}.actions.{cause}.{action}"
            if action in PROPOSALS:
                problems.append(
                    (
                        where,
                        rule,
                        f"{action} stays a proposal: only {', '.join(EXECUTABLE)} runs yet",
                    )
                )
            elif action not in EXECUTABLE:
                problems.append((where, rule, f"{action} is not an action of the autopilot"))
    if settings.get("confirm_bot") and not settings.get("confirm_users"):
        problems.append(
            (
                f"{path}.confirm_users",
                rule,
                "confirm_bot needs confirm_users, the Telegram user ids that may press Confirm",
            )
        )
    if settings.get("mode") != ACT:
        return problems
    if not settings.get("actions"):
        problems.append((f"{path}.actions", rule, "mode act needs at least one allowed action"))
    if RECONCILER not in enabled:
        problems.append(
            (
                f"{path}.mode",
                rule,
                "mode act runs its actions through the reconciler of the same host; enable"
                " reconciler there",
            )
        )
    elif known[RECONCILER].settings(enabled[RECONCILER]).get("dry_run"):
        problems.append(
            (
                f"{path}.mode",
                rule,
                "mode act runs its actions through the reconciler, which runs with dry_run",
            )
        )
    if ONCALL not in enabled:
        problems.append(
            (
                f"{path}.mode",
                rule,
                "mode act reports every action to the on-call chat and needs oncall on the same"
                " host",
            )
        )
    return problems


def autopilot_warnings(manifest: Manifest) -> list[Problem]:
    known = load_modules()
    if NAME not in known:
        return []
    problems: list[Problem] = []
    for host in sorted(manifest.hosts):
        enabled = manifest.host_modules(host)
        if NAME not in enabled:
            continue
        settings = known[NAME].settings(enabled[NAME])
        if settings.get("mode") != ACT:
            continue
        path = f"hosts.{host}.modules.{NAME}"
        rule = "autopilot-act"
        for cause, actions in normalized_actions(settings).items():
            for action, confirm in actions.items():
                problems.append(
                    (
                        f"{path}.actions.{cause}.{action}",
                        rule,
                        f"{cause} may run {action} with confirm {confirm}; the agent acts only"
                        f" while the rank-1 hit rate and precision of {cause} are at least"
                        f" {settings['hit_rate_floor']} over {settings['hit_rate_min_runs']}"
                        " labelled runs each, and journals why when they are not",
                    )
                )
                if confirm == "never":
                    problems.append(
                        (
                            f"{path}.actions.{cause}.{action}.confirm",
                            rule,
                            f"confirm never lets {action} run on a service that still answers"
                            " (degraded) without a person; the design asks a person there,"
                            " confirm degraded does",
                        )
                    )
        if RECONCILER in enabled and not rendered_targets(manifest, known, host):
            problems.append(
                (
                    f"{path}.mode",
                    rule,
                    f"no service of the manifest on {host} runs in a compose project the"
                    " reconciler declares, so no action can run",
                )
            )
        elsewhere = sorted(
            f"{name} on {entry.get('host')}"
            for name, entry in manifest.active_services.items()
            if entry.get("host") in manifest.hosts and entry.get("host") != host
        )
        if elsewhere:
            problems.append(
                (
                    f"{path}.mode",
                    rule,
                    f"mode act reaches the services of {host} only; {', '.join(elsewhere)} stay"
                    " proposals: no authenticated path to the reconciler of another host exists"
                    " yet",
                )
            )
    return problems
