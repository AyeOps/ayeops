from __future__ import annotations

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


def context(settings: dict[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    if not settings:
        return {"info": [], "drop": []}
    return {
        "info": info_relabel(store_labels(settings)),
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
