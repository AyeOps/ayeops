from __future__ import annotations

import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from ayeops.baseline import DAYS, minutes
from ayeops.duties import zone_of
from ayeops.manifest import Manifest, load_manifest, schema_errors, version_problems
from ayeops.registry import load_modules

ALERT = "alert-drill"
TITLE = "Alert drill, nothing is broken"
RUNBOOK = "alert-drill.md"
RULE = "alert-drill"
LABEL = "drill"
REQUESTED = "ayeops_alert_drill_requested"
MINUTE = 60
DAY = 24 * 60 * MINUTE
WEEK = 7 * DAY
WINDOW = 10 * MINUTE
MANUAL = "15m"
FIRST_WEEK = 7
STALE = {"week": 8 * DAY, "month": 36 * DAY}
EPOCH_WEEKDAY = DAYS.index("thu")
DEFAULTS = {"every": "month", "day": "mon", "severity": "warning"}
NAMES = {
    "sun": "Sunday",
    "mon": "Monday",
    "tue": "Tuesday",
    "wed": "Wednesday",
    "thu": "Thursday",
    "fri": "Friday",
    "sat": "Saturday",
}
METRICS_PORT = 8428
IMPORT_PATH = "/api/v1/import/prometheus"
DELIVERY_QUERY = "time() - max(ayeops_grafana_reader_delivery_last_success_timestamp_seconds)"
DELIVERY_FILE = "/tmp/delivery.json"

Problem = tuple[str, str, str]


def spec_of(settings: dict[str, Any] | None) -> dict[str, Any] | None:
    drill = (settings or {}).get("drill")
    if not drill:
        return None
    return {**DEFAULTS, **drill}


def stale_seconds(spec: dict[str, Any]) -> int:
    return STALE[str(spec["every"])]


def week_offset(spec: dict[str, Any]) -> int:
    day = (DAYS.index(str(spec["day"])) - EPOCH_WEEKDAY) % len(DAYS)
    return day * DAY + minutes(str(spec["at"])) * MINUTE


def schedule_expr(spec: dict[str, Any]) -> str:
    weekly = f"vector(time() - {week_offset(spec)}) % {WEEK} < bool {WINDOW}"
    if spec["every"] == "week":
        return weekly
    return f"({weekly}) * (day_of_month(vector(time())) <= bool {FIRST_WEEK})"


def drill_expr(spec: dict[str, Any]) -> str:
    scheduled = f'label_replace({schedule_expr(spec)}, "trigger", "schedule", "", "")'
    asked = f"last_over_time({REQUESTED}[{MANUAL}]) > bool 0"
    manual = f'label_replace({asked}, "trigger", "manual", "", "")'
    return f"max({scheduled} or {manual})"


def schedule_text(spec: dict[str, Any]) -> str:
    day = NAMES[str(spec["day"])]
    if spec["every"] == "week":
        return f"every {day} at {spec['at']} UTC"
    return f"the first {day} of every month at {spec['at']} UTC"


def drill_alert(spec: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": ALERT,
        "title": TITLE,
        "expr": drill_expr(spec),
        "for": "1m",
        "severity": str(spec["severity"]),
        "summary": (
            "A drill of the alert path, nothing is broken: this message shows that a rule in"
            f" Grafana still reaches this channel. It runs {schedule_text(spec)} and when aye"
            " drill asks for one"
        ),
        "runbook": RUNBOOK,
    }


def alert_drill_context(settings: dict[str, Any] | None, contact: str) -> dict[str, Any]:
    spec = spec_of(settings)
    if spec is None:
        return {}
    return {"receiver": contact, "max_age": stale_seconds(spec), "file": DELIVERY_FILE}


def iso_weekday(day: str) -> int:
    return (DAYS.index(day) - 1) % len(DAYS)


def first_in_month(year: int, month: int, weekday: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % len(DAYS))


def drill_at(day: date, spec: dict[str, Any]) -> datetime:
    at = minutes(str(spec["at"]))
    return datetime.combine(day, time(at // 60, at % 60), tzinfo=UTC)


def next_drill(spec: dict[str, Any], now: datetime) -> datetime:
    now = datetime.fromtimestamp(now.timestamp(), UTC)
    weekday = iso_weekday(str(spec["day"]))
    if spec["every"] == "week":
        day = now.date() + timedelta(days=(weekday - now.weekday()) % len(DAYS))
        moment = drill_at(day, spec)
        return moment if moment >= now else moment + timedelta(days=len(DAYS))
    moment = drill_at(first_in_month(now.year, now.month, weekday), spec)
    if moment >= now:
        return moment
    year, month = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
    return drill_at(first_in_month(year, month, weekday), spec)


def grafana_place(manifest: Manifest) -> tuple[str, dict[str, Any]] | None:
    known = load_modules()
    for host in sorted(manifest.hosts):
        overrides = manifest.host_modules(host).get("grafana")
        if overrides is not None and "grafana" in known:
            return host, known["grafana"].settings(overrides)
    return None


def metrics_exposed(manifest: Manifest, host: str) -> bool:
    overrides = manifest.host_modules(host).get("metrics") or {}
    return METRICS_PORT in (overrides.get("expose") or [])


def request_line(base: str) -> str:
    return f"curl -fsS --data-binary '{REQUESTED} 1' {base}{IMPORT_PATH}"


def request_commands(manifest: Manifest, host: str) -> list[str]:
    lines = [f"on {host}:", f"  {request_line(f'http://127.0.0.1:{METRICS_PORT}')}"]
    if metrics_exposed(manifest, host):
        address = str(manifest.hosts[host].get("address") or host)
        lines += [
            "or from the private network:",
            f"  {request_line(f'http://{address}:{METRICS_PORT}')}",
        ]
    return lines


def drill_problems(manifest: Manifest) -> list[Problem]:
    place = grafana_place(manifest)
    if place is None or spec_of(place[1]) is None or manifest.contact != "none":
        return []
    return [
        (
            f"hosts.{place[0]}.modules.grafana.drill",
            RULE,
            "a drill proves that alerts reach the contact point, and alerting.contact is none:"
            " set a contact or remove drill",
        )
    ]


def local_time(moment: datetime, zone: str) -> str:
    return moment.astimezone(zone_of(zone)).strftime("%Y-%m-%d %H:%M")


def drill_lines(manifest: Manifest, host: str, spec: dict[str, Any], now: datetime) -> list[str]:
    upcoming = next_drill(spec, now)
    days = stale_seconds(spec) // DAY
    return [
        f"alert drill {schedule_text(spec)}, severity {spec['severity']},"
        f" to the {manifest.contact} contact point",
        f"next drill: {upcoming.strftime('%Y-%m-%d %H:%M')} UTC"
        f" ({local_time(upcoming, manifest.timezone)} {manifest.timezone})",
        f"no delivery to {manifest.contact} for {days}d fires alert-delivery-stale",
        "start a drill now, it fires for about 15 minutes:",
        *request_commands(manifest, host),
    ]


def listing_problems(manifest: Manifest) -> list[Problem]:
    pinned = version_problems(manifest.raw)
    if pinned:
        return pinned
    errors = [(path, "schema", message) for path, message in schema_errors(manifest.raw)]
    return errors or drill_problems(manifest)


def run(manifest_path: Path, now: datetime | None = None) -> int:
    manifest = load_manifest(manifest_path)
    problems = listing_problems(manifest)
    for path, rule, message in problems:
        print(f"error [{rule}] {path}: {message}", file=sys.stderr)
    if problems:
        print(f"{manifest_path}: no drill shown, fix the errors first", file=sys.stderr)
        return 1
    place = grafana_place(manifest)
    spec = spec_of(place[1]) if place else None
    if place is None or spec is None:
        print(f"{manifest_path}: no alert drill, set drill of the grafana module", file=sys.stderr)
        return 1
    for line in drill_lines(manifest, place[0], spec, now or datetime.now(UTC)):
        print(line)
    return 0
