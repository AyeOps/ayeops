from __future__ import annotations

import base64
import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

LOOP_SECONDS = 60
SIZE_SECONDS = 300
TIMEOUT = 10
RESTIC_TIMEOUT = 6 * 3600
PREFIX = "ayeops_reststore_"
METRICS_USER = "metrics"
DAY_SECONDS = 86400
WINDOW_DAYS = 7
SKEW_SECONDS = 3600
SPARE_SNAPSHOTS = 2


@dataclass(frozen=True)
class Repo:
    name: str
    daily: int
    weekly: int
    monthly: int
    password_env: str

    def flags(self) -> list[str]:
        flags = ["--keep-within", f"{self.window()}d"]
        for name, count in (
            ("--keep-daily", self.daily),
            ("--keep-weekly", self.weekly),
            ("--keep-monthly", self.monthly),
        ):
            if count > 0:
                flags += [name, str(count)]
        return flags

    def bound(self) -> int:
        return self.daily + self.weekly + self.monthly

    def window(self) -> int:
        return max(self.daily, WINDOW_DAYS)


@dataclass(frozen=True)
class Snapshot:
    id: str
    time: float


@dataclass(frozen=True)
class Plan:
    groups: int
    keep: tuple[Snapshot, ...]
    remove: tuple[Snapshot, ...]

    def snapshots(self) -> tuple[Snapshot, ...]:
        return self.keep + self.remove

    def newest(self) -> float:
        return max((snapshot.time for snapshot in self.snapshots()), default=0.0)

    def kept_before(self, moment: float) -> int:
        return sum(1 for snapshot in self.keep if snapshot.time <= moment)


@dataclass(frozen=True)
class Baseline:
    at: float
    newest: float
    ids: tuple[str, ...]


@dataclass(frozen=True)
class Done:
    code: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class Outcome:
    attempt: float
    ok: bool
    error: str = ""
    success: float | None = None
    snapshots: int | None = None
    retention_ok: bool | None = None
    suspects: int | None = None


@dataclass(frozen=True)
class Pass:
    outcome: Outcome
    baseline: Baseline | None = None
    suspects: tuple[str, ...] = ()
    note: str = "forget and prune passed"


@dataclass(frozen=True)
class Config:
    repos: tuple[Repo, ...]
    schedule: tuple[int, int]
    timezone: str
    retry_seconds: int
    data: Path
    state_path: Path
    restic: str
    server: str
    metrics_password: str
    quota_bytes: int | None
    port: int


class Restic(Protocol):
    def run(self, repo: str, password: str, args: Sequence[str]) -> Done: ...


def parse_schedule(text: str) -> tuple[int, int]:
    hours, _, minutes = text.strip().partition(":")
    hour, minute = int(hours), int(minutes)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"not a time of day: {text!r}")
    return hour, minute


def parse_repos(text: str) -> tuple[Repo, ...]:
    data = json.loads(text or "[]")
    if not isinstance(data, list):
        raise ValueError("AYE_RESTSTORE_REPOS is not a JSON list")
    return tuple(
        Repo(
            name=str(item["name"]),
            daily=int(item["keep_daily"]),
            weekly=int(item["keep_weekly"]),
            monthly=int(item["keep_monthly"]),
            password_env=str(item["password_env"]),
        )
        for item in data
    )


def parse_snapshots(items: Any) -> tuple[Snapshot, ...]:
    return tuple(
        Snapshot(str(item["id"]), dt.datetime.fromisoformat(str(item["time"])).timestamp())
        for item in items or []
    )


def parse_forget(text: str) -> tuple[int, tuple[Snapshot, ...]]:
    data = json.loads(text) if text.strip() else []
    if not isinstance(data, list):
        raise ValueError("restic forget --json did not return a list")
    parts = [group.get(part) for group in data for part in ("keep", "remove")]
    return len(data), tuple(snapshot for part in parts for snapshot in parse_snapshots(part))


def utc_date(snapshot: Snapshot) -> dt.date:
    return dt.datetime.fromtimestamp(snapshot.time, dt.UTC).date()


def utc_week(snapshot: Snapshot) -> tuple[int, int]:
    return utc_date(snapshot).isocalendar()[:2]


def utc_month(snapshot: Snapshot) -> tuple[int, int]:
    day = utc_date(snapshot)
    return day.year, day.month


def newest_of_each(
    ordered: Sequence[Snapshot], period: Callable[[Snapshot], object], count: int
) -> list[Snapshot]:
    newest: dict[object, Snapshot] = {}
    for snapshot in ordered:
        newest.setdefault(period(snapshot), snapshot)
    return [*newest.values(), *ordered[-1:]][:count]


def make_plan(repo: Repo, groups: int, snapshots: Sequence[Snapshot], now: float) -> Plan:
    ordered = sorted(snapshots, key=lambda snapshot: snapshot.time, reverse=True)
    latest = max((snapshot.time for snapshot in ordered if snapshot.time <= now), default=now)
    since = latest - repo.window() * DAY_SECONDS
    kept = {
        *(snapshot for snapshot in ordered if snapshot.time > since),
        *newest_of_each(ordered, utc_date, repo.daily),
        *newest_of_each(ordered, utc_week, repo.weekly),
        *newest_of_each(ordered, utc_month, repo.monthly),
    }
    return Plan(
        groups,
        tuple(snapshot for snapshot in ordered if snapshot in kept),
        tuple(snapshot for snapshot in ordered if snapshot not in kept),
    )


def allowed_snapshots(elapsed: float) -> float:
    return elapsed / DAY_SECONDS + 1 + SPARE_SNAPSHOTS


def out_of_order(snapshot: Snapshot, baseline: Baseline | None, now: float) -> bool:
    if snapshot.time > now + SKEW_SECONDS:
        return True
    return baseline is not None and snapshot.time <= baseline.newest


def find_suspects(
    snapshots: Sequence[Snapshot],
    baseline: Baseline | None,
    accepted: frozenset[str],
    listed: frozenset[str],
    now: float,
) -> tuple[str, ...]:
    known = accepted.union(baseline.ids if baseline is not None else ())
    fresh = [snapshot for snapshot in snapshots if snapshot.id not in known]
    odd = tuple(
        snapshot.id
        for snapshot in fresh
        if snapshot.id in listed or out_of_order(snapshot, baseline, now)
    )
    if baseline is None or len(fresh) - len(odd) <= allowed_snapshots(now - baseline.at):
        return odd
    return tuple(snapshot.id for snapshot in fresh)


def exit_message(stderr: str) -> str:
    for line in reversed(stderr.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            if message.get("message_type") == "exit_error":
                return next(iter(str(message.get("message") or "").splitlines()), "")
        elif line:
            return line
    return ""


def latest_slot(now: float, schedule: tuple[int, int], zone: dt.tzinfo) -> float:
    local = dt.datetime.fromtimestamp(now, zone)
    slot_time = dt.time(schedule[0], schedule[1])
    slot = dt.datetime.combine(local.date(), slot_time, tzinfo=zone)
    if slot.timestamp() > now:
        slot = dt.datetime.combine(local.date() - dt.timedelta(days=1), slot_time, tzinfo=zone)
    return slot.timestamp()


def due(now: float, outcome: Outcome | None, slot: float, retry: int) -> bool:
    if outcome is None:
        return True
    if outcome.success is not None and outcome.success >= slot:
        return False
    return now - outcome.attempt >= retry


def tree_bytes(path: Path) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
    return total


def has_config(path: Path) -> bool:
    return (path / "config").is_file()


def label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def number(value: float | int) -> str:
    if isinstance(value, float) and not value.is_integer():
        return f"{value:.3f}"
    return str(int(value))


def metrics_text(
    repos: Sequence[Repo],
    outcomes: Mapping[str, Outcome],
    sizes: Mapping[str, int | None],
    data_bytes: int | None,
    quota: int | None,
    server_up: bool,
) -> str:
    lines = [f"{PREFIX}server_up {1 if server_up else 0}"]
    if data_bytes is not None:
        lines.append(f"{PREFIX}data_bytes {data_bytes}")
    if quota is not None:
        lines.append(f"{PREFIX}quota_bytes {quota}")
    for repo in repos:
        where = f'{{repo="{label(repo.name)}"}}'
        size = sizes.get(repo.name)
        lines.append(f"{PREFIX}repo_initialized{where} {0 if size is None else 1}")
        if size is not None:
            lines.append(f"{PREFIX}repo_bytes{where} {size}")
        outcome = outcomes.get(repo.name)
        if outcome is None:
            continue
        lines.append(f"{PREFIX}maintenance_ok{where} {1 if outcome.ok else 0}")
        success = number(outcome.success or 0)
        lines.append(f"{PREFIX}maintenance_last_success_timestamp_seconds{where} {success}")
        attempt = number(outcome.attempt)
        lines.append(f"{PREFIX}maintenance_last_attempt_timestamp_seconds{where} {attempt}")
        if outcome.snapshots is not None:
            lines.append(f"{PREFIX}snapshots{where} {outcome.snapshots}")
        if outcome.retention_ok is not None:
            lines.append(f"{PREFIX}retention_ok{where} {1 if outcome.retention_ok else 0}")
        if outcome.suspects is not None:
            lines.append(f"{PREFIX}suspect_snapshots{where} {outcome.suspects}")
    return "".join(f"{line}\n" for line in lines)


def failure(step: str, done: Done) -> str:
    return f"restic {step} failed ({done.code}): {exit_message(done.stderr)}"


def refused(started: float, repo: Repo, total: int, suspects: tuple[str, ...]) -> Pass:
    reason = (
        f"{len(suspects)} of {total} snapshots are older than the last seen one, in the future"
        f" or too many for the time passed: nothing was removed, see suspect-{repo.name}"
    )
    outcome = Outcome(started, False, reason, snapshots=total, suspects=len(suspects))
    return Pass(outcome, suspects=suspects)


def first_pass(started: float, finished: float, plan: Plan) -> Pass:
    found = plan.snapshots()
    ids = tuple(snapshot.id for snapshot in found)
    return Pass(
        Outcome(started, True, "", finished, len(found), suspects=0),
        Baseline(started, plan.newest(), ids) if ids else None,
        note=f"first pass, {len(found)} snapshots recorded and none removed",
    )


def maintain(
    restic: Restic,
    repo: Repo,
    data: Path,
    password: str,
    now: Callable[[], float],
    baseline: Baseline | None,
    accepted: frozenset[str],
    listed: frozenset[str],
) -> Pass:
    started = now()
    location = str(data / repo.name)
    restic.run(location, password, ["unlock"])
    policy = ["--host", repo.name, "--group-by", "host", *repo.flags()]
    done = restic.run(location, password, ["forget", "--dry-run", "--json", *policy])
    if done.code != 0:
        return Pass(Outcome(started, False, failure("forget", done)))
    groups, snapshots = parse_forget(done.stdout)
    suspects = find_suspects(snapshots, baseline, accepted, listed, started)
    if suspects:
        return refused(started, repo, len(snapshots), suspects)
    plan = make_plan(repo, groups, snapshots, started)
    if baseline is None:
        return first_pass(started, now(), plan)
    if plan.remove:
        ids = [snapshot.id for snapshot in plan.remove]
        done = restic.run(location, password, ["forget", *ids])
        if done.code != 0:
            return Pass(Outcome(started, False, failure("forget", done)))
    seen = Baseline(started, plan.newest(), tuple(snapshot.id for snapshot in plan.keep))
    old = plan.kept_before(plan.newest() - repo.window() * DAY_SECONDS)
    retention_ok = plan.groups <= 1 and old <= repo.bound()
    outcome = Outcome(started, True, "", None, len(plan.keep), retention_ok, 0)
    prune = restic.run(location, password, ["prune"])
    if prune.code != 0:
        return Pass(replace(outcome, ok=False, error=failure("prune", prune)), seen)
    if not retention_ok:
        error = (
            f"restic kept {old} snapshots older than {repo.window()} days in {plan.groups} groups,"
            f" the policy keeps {repo.bound()}"
        )
        return Pass(replace(outcome, ok=False, error=error), seen)
    return Pass(replace(outcome, success=now()), seen)


def carried(outcome: Outcome, previous: Outcome | None) -> Outcome:
    if outcome.ok or previous is None:
        return outcome
    suspects = previous.suspects if outcome.suspects is None else outcome.suspects
    return replace(outcome, success=previous.success, suspects=suspects)


def log(message: str) -> None:
    print(f"reststore-admin: {message}", file=sys.stderr, flush=True)


@dataclass
class Store:
    config: Config
    restic: Restic
    environ: Mapping[str, str]
    clock: Callable[[], float] = time.time
    initialized: Callable[[Path], bool] = has_config
    measure: Callable[[Path], int] = tree_bytes
    outcomes: dict[str, Outcome] = field(default_factory=dict)
    baselines: dict[str, Baseline] = field(default_factory=dict)
    sizes: dict[str, int | None] = field(default_factory=dict)
    data_bytes: int | None = None
    measured: float | None = None

    def tick(self) -> None:
        now = self.clock()
        slot = latest_slot(now, self.config.schedule, ZoneInfo(self.config.timezone))
        for repo in self.config.repos:
            if not self.initialized(self.config.data / repo.name):
                continue
            previous = self.outcomes.get(repo.name)
            if not due(now, previous, slot, self.config.retry_seconds):
                continue
            password = self.environ.get(repo.password_env)
            if not password:
                done = Pass(Outcome(now, False, f"{repo.password_env} is not set"))
            else:
                try:
                    done = self.attend(repo, password)
                except (OSError, ValueError, KeyError) as error:
                    done = Pass(Outcome(now, False, str(error)))
            self.outcomes[repo.name] = carried(done.outcome, previous)
            log(f"{repo.name}: {done.outcome.error or done.note}")
        if self.measured is None or now - self.measured >= SIZE_SECONDS:
            self.measure_sizes(now)

    def note_file(self, kind: str, repo: Repo) -> Path:
        return self.config.state_path.with_name(f"{kind}-{repo.name}")

    def attend(self, repo: Repo, password: str) -> Pass:
        done = maintain(
            self.restic,
            repo,
            self.config.data,
            password,
            self.clock,
            self.baselines.get(repo.name),
            read_ids(self.note_file("accepted", repo)),
            read_ids(self.note_file("suspect", repo)),
        )
        if done.baseline is not None:
            self.baselines[repo.name] = done.baseline
        if done.outcome.suspects is not None:
            write_ids(self.note_file("suspect", repo), done.suspects)
        return done

    def measure_sizes(self, now: float) -> None:
        for repo in self.config.repos:
            path = self.config.data / repo.name
            self.sizes[repo.name] = self.measure(path) if self.initialized(path) else None
        self.data_bytes = self.measure(self.config.data)
        self.measured = now


def load_baselines(path: Path) -> dict[str, Baseline]:
    try:
        data = json.loads(path.read_bytes())
        return {
            str(name): Baseline(item["at"], item["newest"], tuple(item["ids"]))
            for name, item in data.items()
        }
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return {}


def read_ids(path: Path) -> frozenset[str]:
    try:
        return frozenset(path.read_bytes().decode().split())
    except FileNotFoundError:
        return frozenset()


def replace_file(path: Path, content: bytes) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(content)
    temporary.replace(path)


def write_ids(path: Path, ids: Sequence[str]) -> None:
    if ids:
        replace_file(path, "".join(f"{name}\n" for name in ids).encode())
    else:
        path.unlink(missing_ok=True)


def load_outcomes(path: Path) -> dict[str, Outcome]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(name): Outcome(**fields) for name, fields in data.items()}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def save_state(path: Path, records: Mapping[str, Outcome] | Mapping[str, Baseline]) -> None:
    payload = {name: record.__dict__ for name, record in records.items()}
    replace_file(path, json.dumps(payload, sort_keys=True).encode())


def basic_auth(user: str, password: str) -> str:
    token = base64.b64encode(f"{user}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


def server_metrics(server: str, password: str) -> str | None:
    request = urllib.request.Request(
        f"{server}/metrics", headers={"Authorization": basic_auth(METRICS_USER, password)}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            text: str = response.read().decode(errors="replace")
            return text
    except (OSError, HTTPException, ValueError):
        return None


@dataclass(frozen=True)
class Process:
    binary: str
    base: Mapping[str, str]
    timeout: int = RESTIC_TIMEOUT

    def run(self, repo: str, password: str, args: Sequence[str]) -> Done:
        env = {**self.base, "RESTIC_REPOSITORY": repo, "RESTIC_PASSWORD": password}
        try:
            done = subprocess.run(
                [self.binary, *args],
                capture_output=True,
                text=True,
                timeout=self.timeout,
                stdin=subprocess.DEVNULL,
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return Done(124, "", f"restic {args[0]} timed out after {self.timeout}s")
        except OSError as error:
            return Done(127, "", f"cannot run {self.binary}: {error}")
        return Done(done.returncode, done.stdout, done.stderr)


def restic_env(environ: Mapping[str, str]) -> dict[str, str]:
    keep = ("PATH", "HOME", "TZ", "TMPDIR", "RESTIC_CACHE_DIR")
    return {name: environ[name] for name in keep if name in environ}


def load_config(environ: Mapping[str, str]) -> Config:
    quota = environ.get("AYE_RESTSTORE_QUOTA_BYTES", "").strip()
    return Config(
        repos=parse_repos(environ.get("AYE_RESTSTORE_REPOS", "[]")),
        schedule=parse_schedule(environ.get("AYE_RESTSTORE_SCHEDULE", "11:00")),
        timezone=environ.get("AYE_RESTSTORE_TIMEZONE", "UTC"),
        retry_seconds=int(environ.get("AYE_RESTSTORE_RETRY_MINUTES", "60")) * 60,
        data=Path(environ.get("AYE_RESTSTORE_DATA", "/data")),
        state_path=Path(environ.get("AYE_RESTSTORE_STATE", "/state/state.json")),
        restic=environ.get("AYE_RESTIC", "/opt/restic/restic"),
        server=environ.get("AYE_RESTSTORE_SERVER", "http://rest-server:8000"),
        metrics_password=environ["AYE_RESTSTORE_METRICS_PASSWORD"],
        quota_bytes=int(quota) if quota else None,
        port=int(environ.get("AYE_RESTSTORE_ADMIN_PORT", "9133")),
    )


def exposition(store: Store) -> str:
    upstream = server_metrics(store.config.server, store.config.metrics_password)
    own = metrics_text(
        store.config.repos,
        store.outcomes,
        store.sizes,
        store.data_bytes,
        store.config.quota_bytes,
        upstream is not None,
    )
    return own + (upstream or "")


def handler(render: Callable[[], str]) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/health":
                body = b"ok\n"
            elif self.path == "/metrics":
                body = render().encode()
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return Handler


def work_once(store: Store, baselines: Path) -> None:
    try:
        store.tick()
        save_state(baselines, store.baselines)
        save_state(store.config.state_path, store.outcomes)
    except Exception as error:
        log(f"round failed: {error!r}")


def main(environ: Mapping[str, str] = os.environ) -> None:
    config = load_config(environ)
    store = Store(config, Process(config.restic, restic_env(environ)), environ)
    store.outcomes = load_outcomes(config.state_path)
    baselines = config.state_path.with_name("baselines.json")
    store.baselines = load_baselines(baselines)

    def work_forever() -> None:
        while True:
            work_once(store, baselines)
            time.sleep(LOOP_SECONDS)

    threading.Thread(target=work_forever, daemon=True).start()
    server = ThreadingHTTPServer(("", config.port), handler(lambda: exposition(store)))
    server.serve_forever()


if __name__ == "__main__":
    main()
