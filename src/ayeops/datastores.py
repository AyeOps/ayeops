from __future__ import annotations

import posixpath
import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

from ayeops.backups import Job, copy_lag, host_jobs, longest_gap, parse_cron
from ayeops.manifest import Manifest
from ayeops.offsite import (
    GLOB,
    REST_SERVER,
    Source,
    drill_settings,
    may_share_a_name,
    minute_of_day,
    objectstore_settings,
    output_files,
    source_dir,
    source_of,
    source_path,
    sources,
)
from ayeops.registry import load_modules
from ayeops.strict import StrictValidator

HOST = "host"
OFFSITE = "offsite"
CRITICAL = "critical"
DEFAULT_COPIES = (HOST,)
DURATION = re.compile(r"^([1-9][0-9]*)([mhd])$")
DURATION_SECONDS = {"m": 60, "h": 3600, "d": 86400}
OFFSITE_STALE_SECONDS = 93600
UNDECLARED_LAG = 86400
DATABASES = frozenset({"postgres", "postgresql", "mysql", "mariadb", "mongo", "mongodb", "mongod"})

Problem = tuple[str, str, str]
ComposeServices = Callable[[Manifest, str], dict[str, dict[str, Any]]]


@dataclass(frozen=True)
class Copy:
    place: str
    zone: str | None
    provider: str | None
    outside: bool = False
    append_only: bool = False
    drill_minutes: int | None = None


def duration_seconds(text: Any) -> int:
    found = DURATION.match(str(text))
    if found is None:
        raise ValueError(f"{text!r} is not a duration like 30m, 26h or 2d")
    return int(found.group(1)) * DURATION_SECONDS[found.group(2)]


def spoken(seconds: int) -> str:
    if seconds % 3600:
        return f"{seconds // 60}m"
    return f"{seconds // 3600}h"


def declarations(manifest: Manifest) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    return [
        (name, entry, entry["data"])
        for name, entry in sorted(manifest.active_services.items())
        if isinstance(entry.get("data"), dict) and entry.get("host") in manifest.hosts
    ]


def copies_of(data: dict[str, Any]) -> list[str]:
    return [str(copy) for copy in data.get("copies") or DEFAULT_COPIES]


def merged_modules(manifest: Manifest, host: str) -> dict[str, Any]:
    registry = load_modules()
    return {
        name: registry[name].settings(raw, manifest.timezone)
        for name, raw in manifest.host_modules(host).items()
        if name in registry
    }


def job_age(job: Job) -> int | None:
    try:
        return job.age()
    except (ValueError, ZoneInfoNotFoundError):
        return None


@cache
def daily_gap(schedule: str, timezone: str) -> int | None:
    hour, _, minute = schedule.partition(":")
    return longest_gap(parse_cron(f"{int(minute)} {int(hour)} * * *"), ZoneInfo(timezone))


def offsite_age(offsite: dict[str, Any]) -> int | None:
    try:
        gap = daily_gap(str(offsite["schedule"]), str(offsite["timezone"]))
    except (ValueError, ZoneInfoNotFoundError):
        return None
    if gap is None:
        return None
    return gap + int(offsite["retry_minutes"]) * 60


def offsite_lag(offsite: dict[str, Any], job: Job) -> int | None:
    try:
        return copy_lag(
            job.schedule,
            job.timezone,
            minute_of_day(str(offsite["schedule"])),
            str(offsite["timezone"]),
            int(offsite["settle_minutes"]) * 60,
        )
    except (ValueError, ZoneInfoNotFoundError):
        return None


def place_of(manifest: Manifest, host: str) -> tuple[str | None, str | None]:
    spec = manifest.hosts.get(host) or {}
    zone, provider = spec.get("zone"), spec.get("provider")
    return (str(zone) if zone else None, str(provider) if provider else None)


def offsite_copy(manifest: Manifest, offsite: dict[str, Any], backup: str) -> Copy:
    target = offsite.get("target") or {}
    if "url" in target:
        url = str(target["url"])
        return Copy(url, None, None, True, bool(target.get("append_only")))
    central = str(target.get("host") or "")
    zone, provider = place_of(manifest, central)
    store = objectstore_settings(manifest, central)
    if store is None or store["provider"] != REST_SERVER:
        return Copy(central, zone, provider)
    drill = drill_settings(offsite)
    drilled = drill is not None and drill.get("backup", backup) == backup
    minutes = int(drill["max_minutes"]) if drill and drilled else None
    return Copy(central, zone, provider, append_only=True, drill_minutes=minutes)


def resolve_copies(
    manifest: Manifest, host: str, data: dict[str, Any], modules: dict[str, Any]
) -> list[Copy]:
    found = []
    for name in copies_of(data):
        if name == HOST:
            found.append(Copy(host, *place_of(manifest, host)))
        elif OFFSITE in modules:
            found.append(offsite_copy(manifest, modules[OFFSITE], str(data["backup"])))
    return found


def job_problems(
    path: str, host: str, data: dict[str, Any], modules: dict[str, Any]
) -> list[Problem]:
    name = str(data["backup"])
    if "backups" not in modules:
        return [
            (
                f"{path}.backup",
                "data-backup",
                f"{host} runs no backups module: declare the job {name} in its backups jobs",
            )
        ]
    jobs = sorted(job.name for job in host_jobs(modules))
    if name in jobs:
        return []
    known = ", ".join(jobs) or "none"
    return [
        (f"{path}.backup", "data-backup", f"no backups job {name} on {host}; its jobs: {known}")
    ]


def rpo_problems(
    path: str, host: str, data: dict[str, Any], job: Job | None, modules: dict[str, Any]
) -> list[Problem]:
    if not data.get("rpo"):
        return []
    rpo = duration_seconds(data["rpo"])
    problems = []
    age = job_age(job) if job is not None else None
    if job is not None and age is not None and age > rpo:
        problems.append(
            (
                f"{path}.rpo",
                "backup-rpo",
                f"the job {job.name} counts as missing only after {spoken(age)} (the longest gap"
                f" between its runs plus grace), longer than the rpo {data['rpo']}: run it more"
                " often or shorten its grace",
            )
        )
    offsite = modules.get(OFFSITE)
    if offsite is None or OFFSITE not in copies_of(data):
        return problems
    copy_age = offsite_age(offsite)
    lag = offsite_lag(offsite, job) if job is not None else None
    if copy_age is not None and copy_age + (lag or 0) > rpo:
        problems.append(
            (
                f"{path}.rpo",
                "backup-rpo",
                f"the daily off-site copy of {host} at {offsite['schedule']} can be"
                f" {spoken(copy_age + (lag or 0))} old (the longest gap between two copies plus"
                f" retry_minutes, and {spoken(lag or 0)} from the start of the dump to its copy),"
                f" longer than the rpo {data['rpo']}",
            )
        )
    return problems


def rto_problems(path: str, data: dict[str, Any], copies: list[Copy]) -> list[Problem]:
    if not data.get("rto"):
        return []
    rto = duration_seconds(data["rto"])
    return [
        (
            f"{path}.rto",
            "backup-rto",
            f"the restore drill on {copy.place} may run {copy.drill_minutes} minutes before it"
            f" fails, longer than the rto {data['rto']}: set its max_minutes to at most"
            f" {rto // 60}, so a restore slower than the rto fails the drill",
        )
        for copy in copies
        if copy.drill_minutes is not None and copy.drill_minutes * 60 > rto
    ]


def claimed_jobs(manifest: Manifest, host: str) -> set[str]:
    return {
        str(data["backup"])
        for _, entry, data in declarations(manifest)
        if entry["host"] == host and OFFSITE in copies_of(data)
    }


def known_output(job: Job) -> bool:
    return bool(job.output) and "$" not in posixpath.dirname(str(job.output))


def writes_directory(job: Job, files: str) -> bool:
    return str(job.output).rstrip("/") == source_dir(files)


def directory_problem(host: str, job: Job, files: str) -> str:
    if not writes_directory(job, files):
        return ""
    return (
        f"the job {job.name} writes the directory {source_dir(files)} and offsite on {host} copies"
        f" one file of it, the newest match of {files}: write one file and set output to it, or"
        " declare one job per dump"
    )


def writes_into(job: Job, files: str) -> bool:
    if not known_output(job):
        return False
    output, directory = str(job.output), source_dir(files)
    if writes_directory(job, files):
        return True
    return posixpath.dirname(output) == directory and may_share_a_name(
        output_files(output), posixpath.basename(files)
    )


def writers(files: str, jobs: list[Job]) -> set[str]:
    return {job.name for job in jobs if writes_into(job, files)}


def source_problems(
    path: str,
    host: str,
    data: dict[str, Any],
    job: Job | None,
    modules: dict[str, Any],
    claimed: set[str],
) -> list[Problem]:
    if OFFSITE not in copies_of(data):
        return []
    offsite = modules.get(OFFSITE)
    if offsite is None:
        message = f"{host} runs no offsite module, so no copy of the dump leaves the host"
    elif job is None:
        return []
    else:
        message = source_problem(host, job, host_jobs(modules), offsite, claimed)
    return [(f"{path}.copies", "backup-placement", message)] if message else []


def source_problem(
    host: str, job: Job, jobs: list[Job], offsite: dict[str, Any], claimed: set[str]
) -> str:
    source = source_of(offsite, job.name)
    if source is None:
        listed = ", ".join(item.backup for item in sources(offsite))
        return (
            f"offsite on {host} copies the dumps of {listed} and none of the job {job.name}:"
            f" add {job.name} to its source"
        )
    directory = source_dir(source.files)
    if GLOB.search(directory) or directory == "/":
        return ""
    if known_output(job) and not writes_into(job, source.files):
        return (
            f"offsite on {host} copies {source.files}, the job {job.name} writes"
            f" {job.output}: the off-site copy holds another file"
        )
    others = writers(source.files, jobs) | (set() if source.backup else claimed)
    others -= {job.name}
    if not others:
        return directory_problem(host, job, source.files)
    return (
        f"offsite on {host} copies one file, the newest match of {source.files}, for the jobs"
        f" {', '.join(sorted(others | {job.name}))} together: give every job its own entry in"
        " source, with a pattern only its dumps match"
    )


def apart(first: Copy, second: Copy) -> bool:
    if first.outside or second.outside:
        return first.place != second.place
    return first.zone is not None and second.zone is not None and first.zone != second.zone


def zone_problem(path: str, copies: list[Copy]) -> Problem | None:
    if any(apart(a, b) for index, a in enumerate(copies) for b in copies[index + 1 :]):
        return None
    unnamed = sorted({copy.place for copy in copies if copy.zone is None})
    if len(copies) < 2:
        message = (
            "a critical service needs at least two copies of its dump in different zones,"
            " the host and offsite"
        )
    elif unnamed:
        message = (
            f"name the zone of {', '.join(unnamed)}, so aye check can tell the copies stand apart"
        )
    else:
        message = f"every copy of the dump stands in zone {copies[0].zone!r}"
    return (f"{path}.copies", "backup-placement", message)


def provider_problem(path: str, host: str, home: str | None, copies: list[Copy]) -> Problem | None:
    if home is None or any(copy.provider != home for copy in copies):
        return None
    return (
        f"{path}.copies",
        "backup-placement",
        f"every copy stands with provider {home!r}, like {host}: one account or one outage"
        " takes them all; keep one with another provider",
    )


def append_problem(path: str, host: str, copies: list[Copy]) -> Problem | None:
    if any(copy.append_only for copy in copies):
        return None
    return (
        f"{path}.copies",
        "backup-placement",
        f"no copy is append-only, so whoever takes over {host} can delete them all: copy off-site"
        " to an objectstore with provider rest-server, or to a url target with append_only: true",
    )


def placement_problems(
    manifest: Manifest, path: str, host: str, entry: dict[str, Any], copies: list[Copy]
) -> list[Problem]:
    if entry.get("criticality") != CRITICAL:
        return []
    found = [
        zone_problem(path, copies),
        provider_problem(path, host, place_of(manifest, host)[1], copies),
        append_problem(path, host, copies),
    ]
    return [problem for problem in found if problem is not None]


def datastore_problems(manifest: Manifest) -> list[Problem]:
    problems: list[Problem] = []
    for name, entry, data in declarations(manifest):
        host = str(entry["host"])
        path = f"services.{name}.data"
        modules = merged_modules(manifest, host)
        job = next((job for job in host_jobs(modules) if job.name == str(data["backup"])), None)
        copies = resolve_copies(manifest, host, data, modules)
        problems += job_problems(path, host, data, modules)
        problems += rpo_problems(path, host, data, job, modules)
        problems += rto_problems(path, data, copies)
        problems += source_problems(path, host, data, job, modules, claimed_jobs(manifest, host))
        problems += placement_problems(manifest, path, host, entry, copies)
    return problems


def job_rpos(manifest: Manifest, host: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for _, entry, data in declarations(manifest):
        if entry["host"] == host and data.get("rpo"):
            job, rpo = str(data["backup"]), duration_seconds(data["rpo"])
            found[job] = min(found.get(job, rpo), rpo)
    return found


def offsite_max_age(manifest: Manifest, host: str) -> int:
    rpos = [
        (str(data["backup"]), duration_seconds(data["rpo"]))
        for _, entry, data in declarations(manifest)
        if entry["host"] == host and data.get("rpo") and OFFSITE in copies_of(data)
    ]
    modules = merged_modules(manifest, host)
    offsite = modules.get(OFFSITE)
    if offsite is None:
        return OFFSITE_STALE_SECONDS
    lags = {job.name: offsite_lag(offsite, job) or 0 for job in host_jobs(modules)}
    return min([OFFSITE_STALE_SECONDS, *(rpo - lags.get(name, 0) for name, rpo in rpos)])


def bound_job(source: Source, jobs: list[Job], claimed: set[str]) -> Job | None:
    names = {source.backup} if source.backup else claimed | writers(source.files, jobs)
    found = [job for job in jobs if job.name in names]
    return found[0] if len(names) == 1 and found else None


def smallest_file(job: Job, files: str) -> int:
    return 1 if writes_directory(job, files) else job.min_bytes or 1


def offsite_sources(manifest: Manifest, host: str, modules: dict[str, Any]) -> list[dict[str, Any]]:
    offsite = modules.get(OFFSITE)
    if offsite is None:
        return []
    jobs, claimed = host_jobs(modules), claimed_jobs(manifest, host)
    found = []
    for source in sources(offsite):
        job = bound_job(source, jobs, claimed)
        lag = offsite_lag(offsite, job) if job else None
        found.append(
            {
                "backup": job.name if job else source.backup,
                "files": source.files,
                "lag": UNDECLARED_LAG if lag is None else lag,
                "min_bytes": smallest_file(job, source.files) if job else 1,
                "verify": source.verify,
            }
        )
    return found


def named_source_problems(path: str, host: str, source: Source, jobs: list[Job]) -> list[Problem]:
    names = sorted(job.name for job in jobs)
    if not source.backup or source.backup in names:
        return []
    return [
        (
            source_path(path, source),
            "offsite-source",
            f"no backups job {source.backup} on {host}; its jobs: {', '.join(names) or 'none'}",
        )
    ]


def shared_source_problems(path: str, found: list[Source]) -> list[Problem]:
    return [
        (
            source_path(path, second),
            "offsite-source",
            f"{second.files} can match the dumps of {first.backup} too, copied from"
            f" {first.files}: give each job a pattern only its dumps match",
        )
        for index, first in enumerate(found)
        for second in found[index + 1 :]
        if source_dir(first.files) == source_dir(second.files)
        and may_share_a_name(posixpath.basename(first.files), posixpath.basename(second.files))
    ]


def offsite_source_problems(manifest: Manifest) -> list[Problem]:
    problems = []
    for host in sorted(manifest.hosts):
        modules = merged_modules(manifest, host)
        if OFFSITE not in modules:
            continue
        path = f"hosts.{host}.modules.{OFFSITE}"
        found = sources(modules[OFFSITE])
        for source in found:
            problems += named_source_problems(path, host, source, host_jobs(modules))
        problems += shared_source_problems(path, found)
    return problems


def valid_settings(manifest: Manifest, host: str) -> bool:
    registry = load_modules()
    return all(
        StrictValidator(registry[name].settings_schema).is_valid(raw)
        for name, raw in manifest.host_modules(host).items()
        if name in registry
    )


def source_warning(host: str, source: Source, jobs: list[Job], claimed: set[str]) -> str:
    names = writers(source.files, jobs) | ({source.backup} - {""})
    if names & claimed:
        return ""
    if len(names) > 1:
        return (
            f"the jobs {', '.join(sorted(names))} write dumps that match {source.files},"
            " and only the newest of them is copied: give every job its own entry in"
            " source, with a pattern only its dumps match"
        )
    if names or claimed:
        found = [text for job in jobs if (text := directory_problem(host, job, source.files))]
        return found[0] if found else ""
    return (
        f"aye cannot tell which job writes {source.files}, so offsite-stale expects a new file"
        " every 24 hours: for a rarer dump declare the job with its schedule in backups and name it"
        " in source"
    )


def offsite_source_warnings(manifest: Manifest) -> list[Problem]:
    warnings = []
    for host in sorted(manifest.hosts):
        if OFFSITE not in manifest.host_modules(host) or not valid_settings(manifest, host):
            continue
        modules = merged_modules(manifest, host)
        claimed = claimed_jobs(manifest, host)
        for source in sources(modules[OFFSITE]):
            message = source_warning(host, source, host_jobs(modules), claimed)
            if message:
                path = source_path(f"hosts.{host}.modules.{OFFSITE}", source)
                warnings.append((path, "offsite-source", message))
    return warnings


def is_database(reference: Any) -> bool:
    base = str(reference or "").split("@")[0].rsplit("/", 1)[-1]
    return base.split(":")[0].split(".")[0].lower() in DATABASES


def database_of(manifest: Manifest, name: str, host: str, compose: ComposeServices) -> str | None:
    unit = (manifest.hosts[host].get("units") or {}).get(name)
    if is_database(unit):
        return f"the unit {unit}"
    try:
        image = (compose(manifest, host).get(name) or {}).get("image")
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return None
    return f"the image {image}" if is_database(image) else None


def datastore_warnings(manifest: Manifest, compose: ComposeServices) -> list[Problem]:
    warnings = []
    for name, entry in sorted(manifest.active_services.items()):
        host = entry.get("host")
        if entry.get("criticality") != CRITICAL or "data" in entry or host not in manifest.hosts:
            continue
        found = database_of(manifest, name, str(host), compose)
        if found:
            warnings.append(
                (
                    f"services.{name}",
                    "data-declared",
                    f"a critical service on {found} keeps data, and has no data: declare its"
                    " engine, backup job, rpo and copies so aye check can hold the backups to them",
                )
            )
    return warnings
