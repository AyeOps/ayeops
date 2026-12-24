from __future__ import annotations

import posixpath
import re
import shlex
from bisect import bisect_right
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import cache
from itertools import pairwise
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import jinja2

from ayeops.manifest import Manifest
from ayeops.registry import load_modules

MODULE = "backups"
METRICS = "metrics"
SERVER = "server"
GRAFANA = "grafana"
POSTGRES = "postgres"
DUMPS = "backup-dumps"
DUMP_SCRIPT = "/backups/db_dump.sh"
DUMP_ROOT = "/var/backups"
DUMP_STAMP = "$(date -u +%Y%m%dT%H%MZ)"
DEFAULT_KEEP_DAYS = 14
LOOPBACK = re.compile(r"^(localhost|127(\.[0-9]{1,3}){3})$")
BARE_NAME = re.compile(r"^[A-Za-z0-9-]+$")
FIELDS = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day of month", 1, 31),
    ("month", 1, 12),
    ("day of week", 0, 7),
)
NUMBER = re.compile(r"^[0-9]{1,2}$")
GRACE = re.compile(r"^([1-9][0-9]*)([mh])$")
GRACE_SECONDS = {"m": 60, "h": 3600}
DEFAULT_GRACE = "2h"
WINDOW_START = date(2027, 1, 1)
WINDOW_DAYS = 1461
HOST_ROOT = "/opt/ayeops"
UNITS = "backups/systemd"
SCRIPTS = "backups/jobs"
WEEKDAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")
WEEK = (1, 2, 3, 4, 5, 6, 0)
EVERY_WEEKDAY = frozenset(range(7))
PIPEFAIL = (
    'if (set -o pipefail) 2>/dev/null; then exec /bin/sh -o pipefail -c "$1"; fi;'
    ' exec bash -o pipefail -c "$1"'
)
TEMPLATES = jinja2.Environment(autoescape=False, undefined=jinja2.StrictUndefined)


class CronError(ValueError):
    pass


@dataclass(frozen=True)
class Cron:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    any_day: bool
    any_weekday: bool

    def matches(self, day: date) -> bool:
        if day.month not in self.months:
            return False
        on_day = day.day in self.days
        on_weekday = day.isoweekday() % 7 in self.weekdays
        if self.any_day or self.any_weekday:
            return on_day and on_weekday
        return on_day or on_weekday

    def times(self) -> list[int]:
        return sorted(hour * 60 + minute for hour in self.hours for minute in self.minutes)


def number(text: str, name: str) -> int:
    if not NUMBER.match(text):
        raise CronError(f"{name}: {text!r} is not a number")
    return int(text)


def parse_field(text: str, name: str, low: int, high: int) -> frozenset[int]:
    values: set[int] = set()
    for part in text.split(","):
        base, slash, step_text = part.partition("/")
        step = number(step_text, name) if slash else 1
        if step < 1:
            raise CronError(f"{name}: the step of {part!r} must be at least 1")
        if base == "*":
            start, end = low, high
        elif "-" in base:
            first, _, last = base.partition("-")
            start, end = number(first, name), number(last, name)
        else:
            start = number(base, name)
            end = high if slash else start
        if not low <= start <= end <= high:
            raise CronError(f"{name}: {part!r} is outside {low}-{high}")
        values.update(range(start, end + 1, step))
    return frozenset(values)


def parse_cron(text: str) -> Cron:
    fields = text.split()
    if len(fields) != len(FIELDS):
        raise CronError(f"{text!r} has {len(fields)} fields, a cron schedule has 5")
    parsed = [
        parse_field(field, name, low, high)
        for field, (name, low, high) in zip(fields, FIELDS, strict=True)
    ]
    weekdays = frozenset(day % 7 for day in parsed[4])
    return Cron(
        parsed[0],
        parsed[1],
        parsed[2],
        parsed[3],
        weekdays,
        fields[2].startswith("*"),
        fields[4].startswith("*"),
    )


def stamp(day: date, minute: int, zone: ZoneInfo) -> int:
    moment = datetime(day.year, day.month, day.day, minute // 60, minute % 60, tzinfo=zone)
    return int(moment.timestamp())


def shifts(day: date, zone: ZoneInfo) -> bool:
    start = datetime(day.year, day.month, day.day, tzinfo=zone)
    following = day + timedelta(days=1)
    end = datetime(following.year, following.month, following.day, tzinfo=zone)
    return start.utcoffset() != end.utcoffset()


def longest_gap(cron: Cron, zone: ZoneInfo) -> int | None:
    times = cron.times()
    steady = max((b - a for a, b in pairwise(times)), default=0) * 60
    gap = 0
    last: int | None = None
    days = 0
    for offset in range(WINDOW_DAYS):
        day = WINDOW_START + timedelta(days=offset)
        if not cron.matches(day):
            continue
        days += 1
        if shifts(day, zone):
            stamps = [stamp(day, minute, zone) for minute in times]
            gap = max([gap, *(b - a for a, b in pairwise(stamps))])
        else:
            stamps = [stamp(day, times[0], zone), stamp(day, times[-1], zone)]
            gap = max(gap, steady)
        if last is not None:
            gap = max(gap, stamps[0] - last)
        last = stamps[-1]
    return gap if days >= 2 else None


def last_start(cron: Cron, times: list[int], zone: ZoneInfo, moment: int) -> int | None:
    local = datetime.fromtimestamp(moment, zone)
    count = bisect_right(times, local.hour * 60 + local.minute)
    for back in range(WINDOW_DAYS):
        day = local.date() - timedelta(days=back)
        if count and cron.matches(day):
            return stamp(day, times[count - 1], zone)
        count = len(times)
    return None


@cache
def copy_lag(
    schedule: str, timezone: str, slot: int, slot_timezone: str, settle: int
) -> int | None:
    cron = parse_cron(schedule)
    times = cron.times()
    zone, slot_zone = ZoneInfo(timezone), ZoneInfo(slot_timezone)
    lag = 0
    for offset in range(WINDOW_DAYS):
        moment = stamp(WINDOW_START + timedelta(days=offset), slot, slot_zone)
        start = last_start(cron, times, zone, moment - settle)
        if start is None:
            return None
        lag = max(lag, moment - start)
    return lag


def grace_seconds(text: str) -> int:
    found = GRACE.match(text)
    if found is None:
        raise ValueError(f"grace {text!r} is not minutes or hours like 30m or 2h")
    return int(found.group(1)) * GRACE_SECONDS[found.group(2)]


def max_age(job: dict[str, Any], timezone: str) -> int | None:
    gap = longest_gap(parse_cron(str(job["schedule"])), ZoneInfo(timezone))
    if gap is None:
        return None
    return gap + grace_seconds(str(job.get("grace") or DEFAULT_GRACE))


@dataclass(frozen=True)
class Job:
    name: str
    schedule: str
    timezone: str
    grace: str = DEFAULT_GRACE
    command: str | None = None
    output: str | None = None
    module: str = MODULE
    service: str | None = None
    database: str | None = None
    version: int | None = None
    user: str | None = None
    password_env: str | None = None
    keep_days: int = DEFAULT_KEEP_DAYS
    min_bytes: int | None = None

    def age(self) -> int | None:
        return max_age({"schedule": self.schedule, "grace": self.grace}, self.timezone)


def dump_output(name: str, job: dict[str, Any]) -> str:
    folder = str(job.get("directory") or f"{DUMP_ROOT}/{name}").rstrip("/")
    return f"{folder}/{name}-{DUMP_STAMP}.dump"


def manifest_job(name: str, job: dict[str, Any], zone: str) -> Job:
    grace = str(job.get("grace") or DEFAULT_GRACE)
    if not job.get("database"):
        return Job(
            name,
            str(job.get("schedule")),
            zone,
            grace,
            job.get("command"),
            job.get("output"),
            min_bytes=job.get("min_bytes"),
        )
    return Job(
        name,
        str(job.get("schedule")),
        zone,
        grace,
        output=dump_output(name, job),
        database=str(job["database"]),
        version=job.get("version"),
        user=job.get("user"),
        password_env=job.get("password_env"),
        keep_days=int(job.get("keep_days", DEFAULT_KEEP_DAYS)),
        min_bytes=job.get("min_bytes"),
    )


def manifest_jobs(settings: dict[str, Any]) -> list[Job]:
    zone = str(settings.get("timezone") or "UTC")
    return [
        manifest_job(str(name), job, zone)
        for name, job in sorted((settings.get("jobs") or {}).items())
    ]


Databases = dict[str, tuple[str, dict[str, Any]]]


def known_databases(manifest: Manifest) -> Databases:
    found: Databases = {}
    for host in manifest.hosts:
        grafana = manifest.host_modules(host).get(GRAFANA) or {}
        for source in grafana.get("datasources") or []:
            found.setdefault(str(source.get("uid")), (host, dict(source)))
    return found


def dump_source(job: Job, databases: Databases) -> dict[str, Any] | None:
    if not job.database:
        return None
    found = databases.get(job.database)
    if found is None or found[1].get("type") != POSTGRES:
        return None
    return found[1]


def dump_login(job: Job, source: dict[str, Any]) -> tuple[str, str]:
    if job.user:
        return job.user, job.password_env or ""
    return str(source.get("user") or ""), str(source.get("password_env") or "")


def dump_jobs(jobs: list[Job], databases: Databases) -> list[tuple[Job, dict[str, Any]]]:
    return [
        (job, source)
        for job in jobs
        for source in [dump_source(job, databases)]
        if source is not None
    ]


def dumps_context(jobs: list[Job], databases: Databases) -> dict[str, Any]:
    chosen = dump_jobs(jobs, databases)
    if not chosen:
        return {}
    return {
        "version": max(job.version or 0 for job, _ in chosen),
        "env": sorted({dump_login(job, source)[1] for job, source in chosen} - {""}),
        "directories": sorted({posixpath.dirname(str(job.output)) for job, _ in chosen}),
    }


def builtin_jobs(all_settings: dict[str, Any]) -> list[Job]:
    modules = load_modules()
    jobs: list[Job] = []
    for name, settings in sorted(all_settings.items()):
        module = modules.get(name)
        if module is None:
            continue
        for entry in module.backup_jobs:
            if "when" in entry and not settings.get(entry["when"]):
                continue
            schedule = TEMPLATES.from_string(entry["schedule"]).render(settings=settings)
            jobs.append(
                Job(
                    entry["name"],
                    schedule,
                    entry["timezone"],
                    entry.get("grace") or DEFAULT_GRACE,
                    module=name,
                    service=entry["service"],
                )
            )
    return jobs


def host_jobs(all_settings: dict[str, Any]) -> list[Job]:
    settings = all_settings.get(MODULE)
    if settings is None:
        return []
    return manifest_jobs(settings) + builtin_jobs(all_settings)


def job_ages(jobs: list[Job]) -> dict[str, int]:
    ages: dict[str, int] = {}
    for job in sorted(jobs, key=lambda job: job.name):
        try:
            age = job.age()
        except (ValueError, ZoneInfoNotFoundError):
            continue
        if age is not None:
            ages[job.name] = age
    return ages


def backups_context(
    all_settings: dict[str, Any],
    rpos: dict[str, int] | None = None,
    databases: Databases | None = None,
) -> dict[str, Any]:
    if MODULE not in all_settings:
        return {}
    limits = rpos or {}
    ages = {
        name: min(age, limits.get(name, age))
        for name, age in job_ages(host_jobs(all_settings)).items()
    }
    declared = {name: limits[name] for name in ages if name in limits}
    context = {
        "ages": ages,
        "jobs": " ".join(f"{name}={age}" for name, age in ages.items()),
        "rpo": " ".join(f"{name}={seconds}" for name, seconds in declared.items()),
    }
    dumps = dumps_context(manifest_jobs(all_settings[MODULE]), databases or {})
    return context | {"dumps": dumps} if dumps else context


def calendar_field(values: frozenset[int], low: int, high: int) -> str:
    if values >= frozenset(range(low, high + 1)):
        return "*"
    return ",".join(f"{value:02d}" for value in sorted(values))


def calendar_line(cron: Cron, weekdays: frozenset[int], days: str, zone: str) -> str:
    months = calendar_field(cron.months, 1, 12)
    hours = calendar_field(cron.hours, 0, 23)
    minutes = calendar_field(cron.minutes, 0, 59)
    moment = f"*-{months}-{days} {hours}:{minutes}:00 {zone}"
    if weekdays >= EVERY_WEEKDAY:
        return moment
    return ",".join(WEEKDAYS[day] for day in WEEK if day in weekdays) + " " + moment


def on_calendar(cron: Cron, zone: str) -> list[str]:
    days = calendar_field(cron.days, 1, 31)
    if cron.any_day or cron.any_weekday:
        return [calendar_line(cron, cron.weekdays, days, zone)]
    lines = [
        calendar_line(cron, EVERY_WEEKDAY, days, zone),
        calendar_line(cron, cron.weekdays, "*", zone),
    ]
    return list(dict.fromkeys(lines))


def unit_name(host: str, job: str) -> str:
    return f"ayeops-{host}-backup-{job}"


def shell_command(job: Job) -> list[str]:
    command = str(job.command)
    if "|" not in command:
        return ["/bin/sh", "-c", shlex.quote(command)]
    return ["/bin/sh", "-c", shlex.quote(PIPEFAIL), "sh", shlex.quote(command)]


def dump_command(host: str, job: Job, source: dict[str, Any]) -> list[str]:
    address, port = str(source["url"]).split(":")
    user, password_env = dump_login(job, source)
    words = [
        address,
        port,
        str(source["database"]),
        user,
        password_env,
        "require" if source.get("tls") else "prefer",
        str(job.keep_days),
    ]
    return [
        "docker",
        "compose",
        "-f",
        f"{HOST_ROOT}/{host}/compose.yaml",
        "exec",
        "-T",
        DUMPS,
        "sh",
        DUMP_SCRIPT,
        '"$AYE_BACKUP_OUTPUT"',
        *(shlex.quote(word) for word in words),
    ]


def job_script(host: str, job: Job, textfile: str | None, command: list[str]) -> str:
    words = ["exec", "/bin/sh", f"{HOST_ROOT}/{host}/backups/backup_run.sh"]
    if textfile:
        words += ["-d", shlex.quote(textfile)]
    if job.min_bytes:
        words += ["-m", str(job.min_bytes)]
    words += ["-o", '"$AYE_BACKUP_OUTPUT"', job.name, *command]
    return (
        "#!/bin/sh\nset -eu\n"
        f'AYE_BACKUP_OUTPUT="{job.output}"\n'
        "export AYE_BACKUP_OUTPUT\n" + " ".join(words) + "\n"
    )


def service_unit(host: str, job: Job) -> str:
    return (
        "[Unit]\n"
        f"Description=AyeOps backup job {job.name} of {host}\n"
        "After=docker.service network-online.target\n"
        "\n[Service]\n"
        "Type=oneshot\n"
        f"ExecStart=/bin/sh {HOST_ROOT}/{host}/{SCRIPTS}/{job.name}.sh\n"
        "Nice=10\n"
        "IOSchedulingClass=best-effort\n"
        "IOSchedulingPriority=7\n"
    )


def timer_unit(host: str, job: Job, calendar: list[str]) -> str:
    return (
        "[Unit]\n"
        f"Description=Schedule of the AyeOps backup job {job.name} of {host}\n"
        "\n[Timer]\n" + "".join(f"OnCalendar={line}\n" for line in calendar) + "Persistent=true\n"
        f"Unit={unit_name(host, job.name)}.service\n"
        "\n[Install]\n"
        "WantedBy=timers.target\n"
    )


def job_command(host: str, job: Job, databases: Databases) -> list[str] | None:
    if job.database:
        source = dump_source(job, databases)
        return None if source is None else dump_command(host, job, source)
    if not job.command or not job.output:
        return None
    return shell_command(job)


def backup_units(
    host: str, all_settings: dict[str, Any], databases: Databases | None = None
) -> dict[str, str]:
    settings = all_settings.get(MODULE)
    if settings is None:
        return {}
    textfile = (all_settings.get("node") or {}).get("textfile_dir")
    files: dict[str, str] = {}
    for job in manifest_jobs(settings):
        command = job_command(host, job, databases or {})
        if command is None:
            continue
        try:
            cron = parse_cron(job.schedule)
        except CronError:
            continue
        unit = unit_name(host, job.name)
        files[f"{SCRIPTS}/{job.name}.sh"] = job_script(host, job, textfile, command)
        files[f"{UNITS}/{unit}.service"] = service_unit(host, job)
        files[f"{UNITS}/{unit}.timer"] = timer_unit(host, job, on_calendar(cron, job.timezone))
    return dict(sorted(files.items()))


def unit_files(paths: Iterable[str]) -> list[str]:
    return sorted(path for path in paths if path.startswith(f"{UNITS}/"))


def job_problems(path: str, job: Job) -> list[tuple[str, str, str]]:
    try:
        cron = parse_cron(job.schedule)
    except CronError as error:
        return [(f"{path}.schedule", "backup-schedule", f"not a cron schedule: {error}")]
    try:
        zone = ZoneInfo(job.timezone)
    except (ValueError, ZoneInfoNotFoundError):
        return []
    if longest_gap(cron, zone) is None:
        return [
            (
                f"{path}.schedule",
                "backup-schedule",
                f"{job.schedule!r} fires less than twice in four years: nothing could tell a"
                " missing run from a late one",
            )
        ]
    return []


def backups_problems(manifest: Manifest) -> list[tuple[str, str, str]]:
    problems: list[tuple[str, str, str]] = []
    registry = load_modules()
    databases = known_databases(manifest)
    for host in sorted(manifest.hosts):
        modules = manifest.host_modules(host)
        if MODULE not in modules:
            continue
        path = f"hosts.{host}.modules.{MODULE}"
        all_settings = {
            name: registry[name].settings(settings, manifest.timezone)
            for name, settings in modules.items()
            if name in registry
        }
        jobs = manifest_jobs(all_settings[MODULE])
        node = all_settings.get("node")
        if jobs and not (isinstance(node, dict) and node.get("textfile_dir")):
            problems.append(
                (
                    path,
                    "backup-textfile",
                    "the dump jobs of the manifest run on the host and write their metrics into"
                    " the node textfile directory: set node.textfile_dir on this host",
                )
            )
        builtin = {job.name: job for job in builtin_jobs(all_settings)}
        for job in jobs:
            where = f"{path}.jobs.{job.name}"
            if job.name in builtin:
                owner = builtin[job.name]
                problems.append(
                    (
                        where,
                        "backup-name",
                        f"{job.name} is the built-in dump of the {owner.module} module"
                        f" ({owner.service}) on this host: pick another name",
                    )
                )
            problems += job_problems(where, job)
            problems += database_problems(where, host, job, databases)
        problems += version_problems(path, jobs)
    return problems


def database_problems(
    path: str, host: str, job: Job, databases: Databases
) -> list[tuple[str, str, str]]:
    if not job.database:
        return []
    where = f"{path}.database"
    found = databases.get(job.database)
    if found is None:
        known = sorted(
            uid for uid, (_, source) in databases.items() if source.get("type") == POSTGRES
        )
        return [
            (
                where,
                "backup-database",
                f"no datasource with uid {job.database!r} under modules.grafana.datasources of"
                f" any host; the postgres ones: {', '.join(known) or 'none'}",
            )
        ]
    home, source = found
    if source.get("type") != POSTGRES:
        return [
            (
                where,
                "backup-database",
                f"the datasource {job.database} is of type {source.get('type')}; a dump job dumps"
                " postgres only",
            )
        ]
    address = str(source.get("url")).split(":")[0]
    if LOOPBACK.match(address):
        return [
            (
                where,
                "backup-database",
                f"{address} is the container the dump runs in, not the database: give the"
                f" datasource {job.database} an address the host reaches",
            )
        ]
    if BARE_NAME.match(address) and home != host:
        return [
            (
                where,
                "backup-database",
                f"{address} is a name on the compose network of {home}, where Grafana reads the"
                f" database, and {host} cannot resolve it: run the job on {home} or give the"
                f" datasource {job.database} an address",
            )
        ]
    return []


def version_problems(path: str, jobs: list[Job]) -> list[tuple[str, str, str]]:
    chosen = [job for job in jobs if job.database]
    if len({job.version for job in chosen}) < 2:
        return []
    listed = ", ".join(f"{job.name} {job.version}" for job in chosen)
    return [
        (
            f"{path}.jobs",
            "backup-database",
            f"the database jobs of a host dump in one {DUMPS} container, with one pg_dump: give"
            f" them one version ({listed})",
        )
    ]


def metrics_settings(manifest: Manifest) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    module = load_modules()[METRICS]
    return [
        (host, modules, module.settings(modules[METRICS]))
        for host in sorted(manifest.hosts)
        for modules in [manifest.host_modules(host)]
        if METRICS in modules
    ]


def metrics_backup_problems(manifest: Manifest) -> list[tuple[str, str, str]]:
    problems: list[tuple[str, str, str]] = []
    for host, modules, settings in metrics_settings(manifest):
        if not settings["backup"]:
            continue
        path = f"hosts.{host}.modules.{METRICS}.backup"
        if settings["role"] != SERVER:
            problems.append(
                (
                    path,
                    "metrics-backup",
                    "only role server keeps a store to back up; an agent ships its samples away",
                )
            )
        if MODULE not in modules:
            problems.append(
                (
                    path,
                    "metrics-backup",
                    f"the archive reports as the backup job {METRICS}, declared and alerted on by"
                    " the backups module: add backups: {} to this host",
                )
            )
    return problems


def metrics_backup_warnings(manifest: Manifest) -> list[tuple[str, str, str]]:
    return [
        (
            f"hosts.{host}.modules.{METRICS}",
            "metrics-backup",
            "this host backs up its dumps but not its metrics store: set backup: true for a daily"
            " snapshot archive and a weekly restore test of it",
        )
        for host, modules, settings in metrics_settings(manifest)
        if settings["role"] == SERVER and not settings["backup"] and MODULE in modules
    ]
