from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ayeops.manifest import Manifest
from ayeops.metricstore import LOOPBACK, loopback
from ayeops.registry import load_modules
from ayeops.strict import load_yaml

SERVER = "server"
LOKI_PORT = 3100
LOKI_DATASOURCE_UID = "loki"
LOKI_DATASOURCE_FILE = "grafana/provisioning/datasources/loki.yaml"
INGEST_RULE = "logs-ingest-auth"
WRITE_TOKEN = "AYE_LOGS_WRITE_TOKEN"
READ_TOKEN = "AYE_LOGS_READ_TOKEN"
PROJECT_CHARS = re.compile(r"[^a-z0-9_-]")
PROJECT_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

Problem = tuple[str, str, str]


def logs_settings(manifest: Manifest, host: str) -> dict[str, Any] | None:
    modules = manifest.host_modules(host)
    if "logs" not in modules:
        return None
    return load_modules()["logs"].settings(modules["logs"])


def push_url(manifest: Manifest, host: str, settings: dict[str, Any]) -> str:
    target = settings.get("push") or {}
    if "url" in target:
        return str(target["url"])
    if "host" in target and target["host"] != host:
        address = manifest.hosts.get(target["host"], {}).get("address", target["host"])
        return f"http://{address}:{LOKI_PORT}/loki/api/v1/push"
    return f"http://loki:{LOKI_PORT}/loki/api/v1/push"


def authenticated(manifest: Manifest, host: str) -> bool:
    if host not in manifest.hosts:
        return False
    return bool((logs_settings(manifest, host) or {}).get("ingest_auth"))


def push_token_env(manifest: Manifest, host: str, settings: dict[str, Any]) -> str:
    target = settings.get("push") or {}
    if "url" in target:
        return str(target.get("token_env") or "")
    server = str(target.get("host") or host)
    return WRITE_TOKEN if server != host and authenticated(manifest, server) else ""


def compose_project(manifest: Manifest, compose: str, declared: str) -> str:
    if declared:
        return declared
    path = manifest.base_dir / compose
    data: Any = None
    if path.is_file():
        data = load_yaml(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and data.get("name"):
        return str(data["name"])
    directory = Path(compose).parent.name or manifest.base_dir.resolve().name
    return PROJECT_CHARS.sub("", directory.lower())


def declared_projects(manifest: Manifest, host: str) -> list[str]:
    from ayeops.render import compose_entries

    names = [f"{manifest.project}-{host}"]
    for compose, declared in compose_entries(manifest.hosts[host]):
        names.append(compose_project(manifest, compose, declared))
    return names


def shipped_projects(manifest: Manifest, host: str, settings: dict[str, Any]) -> list[str]:
    projects = settings.get("projects")
    if projects is not None:
        return sorted({f"{manifest.project}-{host}", *map(str, projects)})
    return sorted(set(declared_projects(manifest, host)))


def logs_context(manifest: Manifest, host: str, settings: dict[str, Any] | None) -> dict[str, Any]:
    if settings is None:
        return {}
    projects = shipped_projects(manifest, host, settings)
    return {
        "server": settings.get("role") == "server",
        "push_url": push_url(manifest, host, settings),
        "push_token_env": push_token_env(manifest, host, settings),
        "projects": projects,
        "projects_regex": "|".join(
            name if PROJECT_NAME.match(name) else re.escape(name) for name in projects
        ),
    }


def loki_server(manifest: Manifest, reader: str) -> str | None:
    servers = [
        host
        for host in sorted(manifest.hosts)
        if (logs_settings(manifest, host) or {}).get("role") == "server"
    ]
    if reader in servers:
        return reader
    return servers[0] if servers else None


def loki_url(manifest: Manifest, reader: str) -> str | None:
    server = loki_server(manifest, reader)
    if server is None:
        return None
    if server == reader:
        return f"http://loki:{LOKI_PORT}"
    return f"http://{manifest.hosts[server].get('address', server)}:{LOKI_PORT}"


def token_server(manifest: Manifest, reader: str) -> str:
    server = loki_server(manifest, reader)
    if server is None or server == reader or not authenticated(manifest, server):
        return ""
    return server


def loki_datasource(manifest: Manifest, host: str) -> dict[str, str]:
    from ayeops.render import dump_yaml

    url = loki_url(manifest, host)
    if url is None:
        return {}
    source: dict[str, Any] = {
        "name": "Loki",
        "uid": LOKI_DATASOURCE_UID,
        "type": "loki",
        "access": "proxy",
        "url": url,
        "isDefault": False,
        "editable": False,
        "jsonData": {"maxLines": 1000},
    }
    if token_server(manifest, host):
        source["jsonData"]["httpHeaderName1"] = "Authorization"
        source["secureJsonData"] = {"httpHeaderValue1": "Bearer ${" + READ_TOKEN + "}"}
    return {LOKI_DATASOURCE_FILE: dump_yaml({"apiVersion": 1, "datasources": [source]})}


def open_logs(manifest: Manifest, host: str) -> bool:
    settings = logs_settings(manifest, host)
    if settings is None or settings["role"] != SERVER or settings["ingest_auth"]:
        return False
    if LOKI_PORT not in (settings.get("expose") or []):
        return False
    return not loopback(str(manifest.hosts[host].get("public_bind") or LOOPBACK))


def logs_auth_problems(manifest: Manifest) -> list[Problem]:
    return [
        (
            f"hosts.{host}.modules.logs.ingest_auth",
            INGEST_RULE,
            "only role server takes logs; an agent pushes to its push target",
        )
        for host in sorted(manifest.hosts)
        if authenticated(manifest, host)
        and (logs_settings(manifest, host) or {}).get("role") != SERVER
    ]


def logs_auth_warnings(manifest: Manifest) -> list[Problem]:
    return [
        (
            f"hosts.{host}.modules.logs",
            INGEST_RULE,
            f"anyone who reaches {manifest.hosts[host]['public_bind']}:{LOKI_PORT} may read every"
            " log line of the fleet and push lines as any host: set ingest_auth: true for a"
            " push and a query token, or without_auth: <why>",
        )
        for host in sorted(manifest.hosts)
        if open_logs(manifest, host) and not manifest.host_modules(host)["logs"].get("without_auth")
    ]


def push_problems(manifest: Manifest) -> list[Problem]:
    problems: list[Problem] = []
    for host in sorted(manifest.hosts):
        settings = logs_settings(manifest, host)
        if settings is None:
            continue
        path = f"hosts.{host}.modules.logs.push"
        target = settings.get("push") or {}
        if settings["role"] == "agent" and not target:
            problems.append((path, "logs-push-target", "an agent needs push"))
        central = target.get("host")
        if central is None or central == host:
            continue
        if central not in manifest.hosts:
            problems.append((path, "logs-push-target", f"unknown host {central!r}"))
            continue
        central_settings = logs_settings(manifest, central) or {}
        if central_settings.get("role") != "server":
            problems.append((path, "logs-push-target", f"{central} runs no logs server"))
        if LOKI_PORT not in (central_settings.get("expose") or []):
            problems.append((path, "logs-push-target", f"{central} does not expose {LOKI_PORT}"))
        if not manifest.hosts[central].get("address"):
            problems.append((path, "logs-push-target", f"{central} has no address"))
    return problems
