from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ayeops import links
from ayeops.baseline import DAYS, minutes
from ayeops.manifest import Manifest
from ayeops.metricstore import reports_to
from ayeops.promql import labelled

Problem = tuple[str, str, str]
Guard = tuple[str, str]

MINUTE = 60
HOUR = 60 * MINUTE
DAY = 24 * HOUR
WEEK = 7 * DAY
UNITS = {"m": MINUTE, "h": HOUR, "d": DAY}
SPANS = (("d", DAY), ("h", HOUR), ("m", MINUTE))
DURATION = re.compile(r"([0-9]+)([mhd])")
FRESH = 180
NODE_JOB = 'job="node"'
NODE_WINDOW = "1d"
NODE_SERVICES = {"node-exporter", "vmagent"}
EPOCH_WEEKDAY = DAYS.index("thu")
GONE_AFTER = DAY
GONE_MIN = HOUR
GONE_MAX = WEEK
GONE_TAIL = WEEK
WINDOW_MAX = DAY
HOST_DOWN = "host-down"
HOST_GONE = "host-gone"
VOLATILE_RULE = "host-volatile"
WINDOW_RULE = "maintenance-window"


def node_up(selector: str, window: str) -> str:
    up = f"up{{{selector}}}"
    return f"last_over_time({up}[{window}]) * (lag({up}[{window}]) < bool {FRESH})"


def hosts_down(selector: str, window: str) -> str:
    return f"{host_up(selector, window)} == 0"


def host_up(selector: str, window: str) -> str:
    return f"max by (host) ({node_up(selector, window)})"


NODE_UP = node_up(NODE_JOB, NODE_WINDOW)
HOSTS_DOWN = hosts_down(NODE_JOB, NODE_WINDOW)


def seconds(duration: str) -> int:
    match = DURATION.fullmatch(duration)
    if match is None:
        raise ValueError(f"{duration!r} is not a duration such as 30m, 2h or 1d")
    return int(match.group(1)) * UNITS[match.group(2)]


def span(total: int) -> str:
    unit, size = next((unit, size) for unit, size in SPANS if total % size == 0)
    return f"{total // size}{unit}"


def gone_after(spec: dict[str, Any]) -> int | None:
    value = spec.get("volatile")
    if value is True:
        return GONE_AFTER
    if isinstance(value, str):
        return seconds(value)
    return None


def volatile_hosts(manifest: Manifest) -> dict[str, int]:
    found: dict[str, int] = {}
    for host, spec in sorted(manifest.hosts.items()):
        after = gone_after(spec)
        if after is not None:
            found[host] = after
    return found


def window_terms(window: dict[str, Any]) -> list[tuple[int, int, int]]:
    start = minutes(str(window["start"])) * MINUTE
    length = seconds(str(window["duration"]))
    days = window.get("days") or []
    if not days:
        return [(start, DAY, length)]
    return [
        ((DAYS.index(day) - EPOCH_WEEKDAY) % len(DAYS) * DAY + start, WEEK, length) for day in days
    ]


def term_expr(offset: int, period: int, length: int) -> str:
    return f"vector(time() - {offset}) % {period} < {length}"


def in_window(windows: list[dict[str, Any]]) -> str:
    terms = [term for window in windows for term in window_terms(window)]
    return " or ".join(f"({term_expr(*term)})" for term in terms)


def maintenance_hosts(manifest: Manifest) -> dict[str, str]:
    return {
        host: in_window(spec["maintenance"])
        for host, spec in sorted(manifest.hosts.items())
        if spec.get("maintenance")
    }


def host_set(hosts: list[str]) -> str:
    return labelled("host", dict.fromkeys(hosts, "1"))


def in_maintenance(windows: dict[str, str]) -> str:
    return labelled("host", windows)


def grafana_store(manifest: Manifest) -> str | None:
    hosts = sorted(manifest.hosts)
    return next((host for host in hosts if "grafana" in manifest.host_modules(host)), None)


def reports_node(manifest: Manifest, host: str, store: str) -> bool:
    if "node" not in manifest.host_modules(host) or NODE_SERVICES & manifest.reserved_on(host):
        return False
    return reports_to(manifest, host, store)


def declared_hosts(manifest: Manifest) -> dict[str, str]:
    store = grafana_store(manifest)
    if store is None:
        return {}
    return {
        host: host_series(manifest.project, manifest.host_group(host))
        for host in sorted(manifest.hosts)
        if reports_node(manifest, host, store)
    }


def host_series(project: str, group: str | None) -> str:
    grouped = f', "group", "{group}"' if group else ""
    return f'label_set(1, "project", "{project}"{grouped})'


def declared_down(declared: dict[str, str], up: str) -> str:
    return (
        f"WITH (declared = {labelled('host', declared)})"
        f" declared - on (host) group_left () ({up}) or declared"
    )


REST_OPEN = " or declared or ("
REST_CLOSE = ") unless on (host) (declared)"


def host_down_expr(plain: str, declared: dict[str, str]) -> str:
    if not declared:
        return plain
    down = declared_down(declared, host_up(NODE_JOB, NODE_WINDOW))
    return f"{down} or ({plain.strip()}{REST_CLOSE}"


def rest_of(expr: str) -> str:
    _, opened, rest = expr.partition(REST_OPEN)
    return rest.removesuffix(REST_CLOSE) if opened else expr


def gone_up(hosts: list[str], after: int) -> str:
    return f'max_over_time(up{{{NODE_JOB}, host=~"{"|".join(hosts)}"}}[{span(after)}])'


def gone_term(hosts: list[str], after: int) -> str:
    up = f'up{{{NODE_JOB}, host=~"{"|".join(hosts)}"}}'
    seen = f"last_over_time({up}[{span(after + GONE_TAIL)}])"
    return (
        f"(max by (host) (max_over_time({up}[{span(after)}]))"
        f" + on (host) group_right () (0 * {seen})) or 0 * {seen}"
    )


def by_duration(volatile: dict[str, int]) -> list[tuple[int, list[str]]]:
    groups: dict[int, list[str]] = {}
    for host, after in volatile.items():
        groups.setdefault(after, []).append(host)
    return sorted(groups.items())


def gone_expr(volatile: dict[str, int]) -> str:
    terms = " or ".join(f"({gone_term(hosts, after)})" for after, hosts in by_duration(volatile))
    return f"1 - ({terms})"


def declared_gone_expr(volatile: dict[str, int], declared: dict[str, str]) -> str:
    seen = " or ".join(gone_up(hosts, after) for after, hosts in by_duration(volatile))
    return declared_down(declared, f"max by (host) ({seen})")


def host_gone_expr(volatile: dict[str, int], declared: dict[str, str]) -> str:
    known = {host: after for host, after in volatile.items() if host in declared}
    rest = {host: after for host, after in volatile.items() if host not in declared}
    terms = [declared_gone_expr(known, {host: declared[host] for host in known})] if known else []
    if rest:
        terms.append(gone_expr(rest))
    return " or ".join(terms)


def volatile_down(host: str, after: int) -> str:
    return hosts_down(f'{NODE_JOB}, host="{host}"', span(after + GONE_TAIL))


@dataclass(frozen=True)
class Downtime:
    volatile: dict[str, int]
    windows: dict[str, str]
    probers: tuple[str, ...] = ()
    declared: dict[str, str] = field(default_factory=dict)

    @property
    def steady(self) -> dict[str, str]:
        return {host: series for host, series in self.declared.items() if host not in self.volatile}


def downtime_of(manifest: Manifest) -> Downtime:
    return Downtime(
        volatile_hosts(manifest),
        maintenance_hosts(manifest),
        links.link_probers(manifest),
        declared_hosts(manifest),
    )


def guarded(alert: dict[str, Any], guards: list[Guard]) -> dict[str, Any]:
    if not guards:
        return alert
    expr = str(alert["expr"]).strip()
    held = "".join(f" unless on ({labels}) ({vector})" for labels, vector in guards)
    return {**alert, "expr": f"({expr}){held} or 0 * ({expr})"}


def fleet_guards(hold: bool) -> list[Guard]:
    return [("host", HOSTS_DOWN)] if hold else []


def window_guards(down: Downtime) -> list[Guard]:
    return [("host", in_maintenance(down.windows))] if down.windows else []


def alert_guards(name: str, hold: bool, down: Downtime) -> list[Guard]:
    if name == HOST_DOWN:
        first = [("host", host_set(list(down.volatile)))] if down.volatile else []
        if down.probers:
            first.append(("host", links.unreachable(down.probers)))
    elif name == HOST_GONE:
        first = []
    else:
        first = fleet_guards(hold)
    return first + window_guards(down)


def module_alert(alert: dict[str, Any], hold: bool, down: Downtime) -> dict[str, Any]:
    name = str(alert["name"])
    if name == HOST_DOWN:
        alert = {**alert, "expr": host_down_expr(str(alert["expr"]), down.steady)}
    if name == HOST_GONE:
        alert = {**alert, "expr": host_gone_expr(down.volatile, down.declared)}
    if name == links.LINK_DOWN and down.windows:
        alert = {**alert, "expr": links.link_down_expr(down.windows)}
    return guarded(alert, alert_guards(name, hold, down))


def hostless_alert(alert: dict[str, Any]) -> dict[str, Any]:
    return alert


def service_guards(host: str, hold: bool, down: Downtime) -> list[Guard]:
    guards = fleet_guards(hold) + window_guards(down)
    after = down.volatile.get(host)
    if hold and after is not None:
        guards.append(("", volatile_down(host, after)))
    if host in down.windows:
        guards.append(("", down.windows[host]))
    return guards


def service_alert(alert: dict[str, Any], host: str, hold: bool, down: Downtime) -> dict[str, Any]:
    return guarded(alert, service_guards(host, hold, down))


def volatile_problems(manifest: Manifest, host: str, spec: dict[str, Any]) -> list[Problem]:
    after = gone_after(spec)
    if after is None:
        return []
    path = f"hosts.{host}.volatile"
    if "node" not in manifest.host_modules(host):
        message = "volatile softens host-down, which needs the node module on the host"
        return [(path, VOLATILE_RULE, message)]
    if not GONE_MIN <= after <= GONE_MAX:
        message = f"volatile: {spec['volatile']} is outside 1h to 7d, the time a host may be gone"
        return [(path, VOLATILE_RULE, message)]
    return []


def window_problems(path: str, window: dict[str, Any]) -> list[Problem]:
    duration = str(window["duration"])
    length = seconds(duration)
    where = f"{path}.duration"
    if length == 0:
        return [(where, WINDOW_RULE, "a window of 0 never opens")]
    if length > WINDOW_MAX:
        message = f"{duration} is longer than 24h: split it into windows on consecutive days"
        return [(where, WINDOW_RULE, message)]
    days = window.get("days") or DAYS
    if length == WINDOW_MAX and len(days) == len(DAYS):
        return [(where, WINDOW_RULE, "a window of 24h on every day never closes")]
    return []


def downtime_problems(manifest: Manifest) -> list[Problem]:
    problems: list[Problem] = []
    for host, spec in sorted(manifest.hosts.items()):
        problems += volatile_problems(manifest, host, spec)
        for index, window in enumerate(spec.get("maintenance") or []):
            problems += window_problems(f"hosts.{host}.maintenance.{index}", window)
    return problems
