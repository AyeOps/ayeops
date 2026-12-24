from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ayeops.alert_links import expr_metrics
from ayeops.manifest import Manifest
from ayeops.registry import load_modules

Problem = tuple[str, str, str]

METRICS = "metrics"
SERVER = "server"
DROP_RULE = "metrics-drop"
BUDGET_RULE = "metrics-budget"
INGEST_RULE = "metrics-ingest-auth"
INTERVAL_RULE = "scrape-interval"
QUERY_RULE = "alert-query-length"
QUERY_BYTES = 262144
SCRAPE_MAX = 120
SCRAPE_UNITS = {"s": 1, "m": 60}
SCRAPE_SETTINGS = ((METRICS, "scrape_interval"), ("probes", "internet_interval"))
STORE_PORT = 8428
WRITE_PATH = "/api/v1/write"
STORE_URL = f"http://victoriametrics:{STORE_PORT}"
LOCAL_WRITE = f"{STORE_URL}{WRITE_PATH}"
INGEST_TOKEN = "AYE_METRICS_INGEST_TOKEN"
WRITE_TOKEN = "AYE_METRICS_WRITE_TOKEN"
MIRROR_TOKEN = "AYE_METRICS_MIRROR_TOKEN"
LOOPBACK = "127.0.0.1"
INFO_SOURCE = "vm_app_version"
INFO = "ayeops_metrics_store_info"
RETENTION_LABEL = "retention_seconds"
DISK_LABEL = "budget_disk_bytes"
SERIES_LABEL = "budget_series"
SIZE = re.compile(r"([0-9]+)(KB|MB|GB|TB)")
SIZE_FACTORS = {"KB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12}
RETENTION = re.compile(r"([0-9]+)([hdwy])")
RETENTION_FACTORS = {"h": 3600, "d": 86400, "w": 7 * 86400, "y": 365 * 86400}
NOT_RE2 = re.compile(r"\(\?<?[=!]|\(\?>|\\[1-9]")
QUOTED = re.compile(r'"(?:\\.|[^"\\])*"')
BLANK = '""'
NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
QUOTED_NAME = re.compile(r'"([A-Za-z_][A-Za-z0-9_]*)"')
GROUPING = re.compile(
    r"(?<![A-Za-z0-9_:])(?:by|without|on|ignoring|group_left|group_right)\s*\(([^()]*)\)"
)
MATCHERS = re.compile(r"\{([^{}]*)\}")
MATCHER = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*(?:=~|!~|!=|=)")
SUMMARY_LABEL = re.compile(r"\.Labels\.([A-Za-z_][A-Za-z0-9_]*)")
SHOWN = 3


def size_bytes(text: str) -> int:
    match = SIZE.fullmatch(text)
    if match is None:
        raise ValueError(f"{text!r} is not a size such as 500MB or 20GB")
    return int(match.group(1)) * SIZE_FACTORS[match.group(2)]


def retention_seconds(text: str) -> int:
    match = RETENTION.fullmatch(text)
    if match is None:
        raise ValueError(f"{text!r} is not a retention such as 30d or 1y")
    return int(match.group(1)) * RETENTION_FACTORS[match.group(2)]


def store_labels(settings: dict[str, Any]) -> dict[str, str]:
    labels = {RETENTION_LABEL: str(retention_seconds(str(settings["retention"])))}
    budget = settings.get("budget") or {}
    if "disk" in budget:
        labels[DISK_LABEL] = str(size_bytes(str(budget["disk"])))
    if "series" in budget:
        labels[SERIES_LABEL] = str(int(budget["series"]))
    return labels


def info_relabel(labels: dict[str, str]) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = [
        {
            "source_labels": ["__name__"],
            "regex": INFO_SOURCE,
            "target_label": "__name__",
            "replacement": INFO,
        }
    ]
    rules += [
        {"source_labels": ["__name__"], "regex": INFO, "target_label": name, "replacement": value}
        for name, value in sorted(labels.items())
    ]
    return rules


def drop_entry(item: Any) -> tuple[str | None, tuple[str, ...]]:
    if isinstance(item, str):
        return item, ()
    metric = item.get("metric")
    return (str(metric) if metric is not None else None), tuple(item.get("labels") or ())


def selector(metric: str) -> str:
    return "{__name__=~" + json.dumps(metric) + "}"


def drop_rule(item: Any) -> dict[str, Any]:
    metric, labels = drop_entry(item)
    if not labels:
        return {"action": "drop", "source_labels": ["__name__"], "regex": metric}
    rule: dict[str, Any] = {"action": "labeldrop", "regex": "|".join(labels)}
    if metric is not None:
        rule["if"] = selector(metric)
    return rule


def drop_relabel(drop: Iterable[Any]) -> list[dict[str, Any]]:
    return [drop_rule(item) for item in drop]


def context(settings: dict[str, Any] | None) -> dict[str, Any]:
    if not settings:
        return {"info": [], "drop": []}
    return {
        "info": info_relabel(store_labels(settings)),
        "query_bytes": QUERY_BYTES,
        "drop": drop_relabel(settings.get("drop") or []),
    }


def expr_labels(expr: str) -> frozenset[str]:
    found: set[str] = set()
    for group in GROUPING.finditer(expr):
        found |= set(NAME.findall(group.group(1)))
    for block in MATCHERS.finditer(expr):
        found |= set(MATCHER.findall(QUOTED.sub(BLANK, block.group(1))))
    for match in QUOTED_NAME.finditer(expr):
        if not expr[: match.start()].rstrip().endswith(("=", "~")):
            found.add(match.group(1))
    return frozenset(found)


@dataclass(frozen=True)
class Reader:
    where: str
    expr: str
    summary: str = ""

    @property
    def metrics(self) -> frozenset[str]:
        return expr_metrics(self.expr)

    @property
    def labels(self) -> frozenset[str]:
        return expr_labels(self.expr) | frozenset(SUMMARY_LABEL.findall(self.summary))


def regex_problem(pattern: str) -> str | None:
    try:
        re.compile(pattern)
    except re.error as error:
        return f"{pattern!r} is not a regular expression: {error}"
    if NOT_RE2.search(pattern):
        return (
            f"{pattern!r} uses a lookaround, an atomic group or a backreference, which the RE2"
            " regular expressions of VictoriaMetrics and vmagent do not have"
        )
    return None


def listed(found: list[str]) -> str:
    unique = sorted(set(found))
    text = ", ".join(unique[:SHOWN])
    if len(unique) > SHOWN:
        text += f" and {len(unique) - SHOWN} more"
    return text


def matched(metric: str | None, reader: Reader) -> list[str]:
    if metric is None:
        return sorted(reader.metrics)
    return sorted(name for name in reader.metrics if re.fullmatch(metric, name))


def entry_problem(item: Any, readers: list[Reader]) -> str | None:
    metric, labels = drop_entry(item)
    if metric is not None:
        error = regex_problem(metric)
        if error is not None:
            return error
    found = []
    for reader in readers:
        names = matched(metric, reader)
        if not names:
            continue
        if labels:
            found += [f"{label} ({reader.where})" for label in labels if label in reader.labels]
        else:
            found += [f"{name} ({reader.where})" for name in names]
    if not found:
        return None
    what = "labels" if labels else "series"
    return f"drops {what} that alerts, dashboards or the portal read: {listed(found)}"


def drop_problems(path: str, drop: list[Any], readers: list[Reader]) -> list[Problem]:
    problems = []
    for index, item in enumerate(drop):
        problem = entry_problem(item, readers)
        if problem is not None:
            problems.append((f"{path}.{index}", DROP_RULE, problem))
    return problems


def budget_problems(manifest: Manifest) -> list[Problem]:
    module = load_modules()[METRICS]
    problems = []
    for host in sorted(manifest.hosts):
        modules = manifest.host_modules(host)
        if METRICS not in modules:
            continue
        settings = module.settings(modules[METRICS])
        if settings.get("budget") and settings["role"] != SERVER:
            problems.append(
                (
                    f"hosts.{host}.modules.{METRICS}.budget",
                    BUDGET_RULE,
                    "only role server keeps a store to measure; an agent ships its samples away",
                )
            )
    return problems


def scrape_seconds(interval: str) -> int:
    return int(interval[:-1]) * SCRAPE_UNITS[interval[-1]]


def interval_problems(manifest: Manifest) -> list[Problem]:
    known = load_modules()
    problems = []
    for host in sorted(manifest.hosts):
        modules = manifest.host_modules(host)
        for name, setting in SCRAPE_SETTINGS:
            if name not in modules:
                continue
            interval = str(known[name].settings(modules[name])[setting])
            if 0 < scrape_seconds(interval) <= SCRAPE_MAX:
                continue
            problems.append(
                (
                    f"hosts.{host}.modules.{name}.{setting}",
                    INTERVAL_RULE,
                    f"{interval} is outside 1s to 2m: the alerts judge a host by a sample"
                    " younger than 3 minutes and rates over 5 minutes, so with a longer interval"
                    " they never fire",
                )
            )
    return problems


def query_problems(queries: dict[str, str]) -> list[Problem]:
    sizes = {name: len(expr.encode()) for name, expr in queries.items()}
    over = sorted(name for name, size in sizes.items() if size > QUERY_BYTES)
    if not over:
        return []
    longest = max(over, key=lambda name: sizes[name])
    return [
        (
            "alerting",
            QUERY_RULE,
            f"the rendered queries of {listed(over)} are longer than the {QUERY_BYTES} bytes the"
            f" metrics store reads ({longest}: {sizes[longest]}), so they would never fire: give"
            " hosts the same maintenance windows, in a profile, or fewer of them",
        )
    ]


@dataclass(frozen=True)
class Target:
    url: str
    token_env: str = ""
    user: str = ""
    password_env: str = ""


def write_url(manifest: Manifest, name: str) -> str:
    address = manifest.hosts.get(name, {}).get("address", name)
    return f"http://{address}:{STORE_PORT}{WRITE_PATH}"


def host_target(manifest: Manifest, name: str, token_env: str) -> Target:
    url = write_url(manifest, name)
    if name not in manifest.hosts:
        return Target(url)
    if manifest.host_modules(name).get(METRICS, {}).get("ingest_auth"):
        return Target(url, token_env)
    return Target(url)


def target_of(manifest: Manifest, target: dict[str, Any], token_env: str) -> Target:
    if "host" in target:
        return host_target(manifest, str(target["host"]), token_env)
    return Target(
        str(target["url"]),
        str(target.get("token_env") or ""),
        str(target.get("user") or ""),
        str(target.get("password_env") or ""),
    )


def ship_targets(manifest: Manifest, settings: dict[str, Any]) -> list[Target]:
    primary = settings.get("remote_write")
    if primary:
        found = [target_of(manifest, primary, WRITE_TOKEN)]
    elif settings.get("role") == SERVER:
        found = [Target(LOCAL_WRITE)]
    else:
        return []
    mirror = settings.get("mirror")
    if mirror:
        found.append(target_of(manifest, mirror, MIRROR_TOKEN))
    return found


def metrics_settings(manifest: Manifest, host: str) -> dict[str, Any] | None:
    modules = manifest.host_modules(host)
    return load_modules()[METRICS].settings(modules[METRICS]) if METRICS in modules else None


def writes_to(manifest: Manifest, host: str, store: str) -> bool:
    urls = {target.url for target in ship_targets(manifest, metrics_settings(manifest, host) or {})}
    if host == store:
        return LOCAL_WRITE in urls
    return write_url(manifest, store) in urls


def ingest_env(host: str) -> str:
    return f"{INGEST_TOKEN}_{host.upper().replace('-', '_')}"


def ingest_agent(host: str, labels: dict[str, str]) -> dict[str, str]:
    forced = "&".join(f"extra_label={name}={value}" for name, value in labels.items())
    return {"host": host, "env": ingest_env(host), "url": f"{STORE_URL}/?{forced}"}


def host_labels(manifest: Manifest, host: str) -> dict[str, str]:
    group = manifest.host_group(host)
    labels = {"host": host, "project": manifest.project}
    return {**labels, "group": group} if group else labels


def ingest_settings(manifest: Manifest, server: str) -> dict[str, Any] | None:
    settings = metrics_settings(manifest, server)
    if settings is None or settings["role"] != SERVER or not settings["ingest_auth"]:
        return None
    return settings


def named_labels(manifest: Manifest, host: str) -> dict[str, str]:
    return host_labels(manifest, host) if host in manifest.hosts else {"host": host}


def ingest_agents(manifest: Manifest, server: str) -> list[dict[str, str]]:
    settings = ingest_settings(manifest, server)
    if settings is None:
        return []
    own = [
        ingest_agent(host, host_labels(manifest, host))
        for host in sorted(manifest.hosts)
        if host != server and writes_to(manifest, host, server)
    ]
    named = sorted(settings["ingest_hosts"])
    return own + [ingest_agent(host, named_labels(manifest, host)) for host in named]


def url_targets(manifest: Manifest, host: str) -> dict[str, dict[str, Any]]:
    settings = metrics_settings(manifest, host) or {}
    targets = {key: settings.get(key) or {} for key in ("remote_write", "mirror")}
    return {key: target for key, target in targets.items() if "url" in target}


def reports_to(manifest: Manifest, host: str, store: str) -> bool:
    if writes_to(manifest, host, store):
        return True
    settings = ingest_settings(manifest, store)
    if settings is None or host not in settings["ingest_hosts"]:
        return False
    return bool(url_targets(manifest, host))


def other_ingest_servers(manifest: Manifest, host: str) -> list[str]:
    return [
        server
        for server in sorted(manifest.hosts)
        if server != host and ingest_settings(manifest, server) is not None
    ]


def unnamed_targets(manifest: Manifest, host: str) -> list[str]:
    if not other_ingest_servers(manifest, host):
        return []
    if any(reports_to(manifest, host, store) for store in manifest.hosts):
        return []
    return [key for key, target in url_targets(manifest, host).items() if target.get("token_env")]


def secret_flag(flag: str, env: str) -> str:
    return flag + "%{" + env + "}" if env else flag


def ship_flags(targets: list[Target]) -> list[str]:
    flags = [f"-remoteWrite.url={target.url}" for target in targets]
    if any(target.token_env for target in targets):
        flags += [secret_flag("-remoteWrite.bearerToken=", t.token_env) for t in targets]
    if any(target.user for target in targets):
        flags += [f"-remoteWrite.basicAuth.username={t.user}" for t in targets]
        flags += [secret_flag("-remoteWrite.basicAuth.password=", t.password_env) for t in targets]
    return flags


def ship_env(targets: list[Target]) -> list[str]:
    return sorted({name for t in targets for name in (t.token_env, t.password_env) if name})


def loopback(bind: str) -> bool:
    try:
        return ipaddress.ip_address(bind).is_loopback
    except ValueError:
        return bind == "localhost"


def open_ingest(manifest: Manifest, host: str) -> bool:
    modules = manifest.host_modules(host)
    if METRICS not in modules:
        return False
    settings = load_modules()[METRICS].settings(modules[METRICS])
    if settings["role"] != SERVER or settings["ingest_auth"]:
        return False
    if STORE_PORT not in (settings.get("expose") or []):
        return False
    return not loopback(str(manifest.hosts[host].get("public_bind") or LOOPBACK))


def ingest_problems(manifest: Manifest) -> list[Problem]:
    module = load_modules()[METRICS]
    problems = []
    for host in sorted(manifest.hosts):
        modules = manifest.host_modules(host)
        if METRICS not in modules:
            continue
        settings = module.settings(modules[METRICS])
        if settings["ingest_auth"] and settings["role"] != SERVER:
            problems.append(
                (
                    f"hosts.{host}.modules.{METRICS}.ingest_auth",
                    INGEST_RULE,
                    "only role server takes writes; an agent writes to its remote_write target",
                )
            )
        for name in settings["ingest_hosts"]:
            problem = named_problem(manifest, name, host, settings["ingest_auth"])
            if problem is not None:
                problems.append(
                    (f"hosts.{host}.modules.{METRICS}.ingest_hosts", INGEST_RULE, problem)
                )
    return problems


def named_problem(manifest: Manifest, name: str, server: str, authenticated: bool) -> str | None:
    if not authenticated:
        return f"{name} gets a token only with ingest_auth: true"
    if name == server:
        return f"{name} is this server, which writes to its own store without a token"
    if name in manifest.hosts and writes_to(manifest, name, server):
        return f"{name} already gets a token through its remote_write or mirror"
    return None


def ingest_warnings(manifest: Manifest) -> list[Problem]:
    return open_warnings(manifest) + unnamed_warnings(manifest)


def unnamed_warnings(manifest: Manifest) -> list[Problem]:
    return [
        unnamed_warning(manifest, host, key)
        for host in sorted(manifest.hosts)
        for key in unnamed_targets(manifest, host)
        if not manifest.host_modules(host)[METRICS].get("without_auth")
    ]


def unnamed_warning(manifest: Manifest, host: str, key: str) -> Problem:
    servers = " or ".join(other_ingest_servers(manifest, host))
    variable = url_targets(manifest, host)[key]["token_env"]
    return (
        f"hosts.{host}.modules.{METRICS}.{key}",
        INGEST_RULE,
        f"if this url leads to {servers}, {host} gets 401 there: name it in the ingest_hosts of"
        f" that server and copy its {ingest_env(host)} into {variable}; if it leads to another"
        " store, say so with without_auth: <why>",
    )


def open_warnings(manifest: Manifest) -> list[Problem]:
    return [
        (
            f"hosts.{host}.modules.{METRICS}",
            INGEST_RULE,
            f"anyone who reaches {manifest.hosts[host]['public_bind']}:{STORE_PORT} may write,"
            " delete and snapshot this store: set ingest_auth: true for a write token,"
            " or without_auth: <why>",
        )
        for host in sorted(manifest.hosts)
        if open_ingest(manifest, host)
        and not manifest.host_modules(host)[METRICS].get("without_auth")
    ]
