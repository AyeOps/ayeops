from __future__ import annotations

import argparse
import getpass
import gzip
import hashlib
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tarfile
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from typing import Any, TextIO

import yaml

from ayeops.backups import unit_files
from ayeops.defaults import add_manifest, only_host
from ayeops.logins import Login, host_logins
from ayeops.manifest import Manifest, load_manifest
from ayeops.mounts import services_touching
from ayeops.registry import Module, load_modules
from ayeops.render import host_settings, render_tree
from ayeops.retire import RULES, read_script, retire_rules
from ayeops.rules import check_manifest
from ayeops.stamp import current_stamp

REMOTE_ROOT = "/opt/ayeops"
INDEX = ".aye-files"
STAGING = ".aye-staging"
EXECUTABLE = (".sh", ".py")
TIMEOUT = 1800
TIMED_OUT = 124
HEALTH_TIMEOUT = 600
HEALTH_POLL = 5
RECONNECTS = 3
RECONNECT_PAUSE = 10
HOSTSIDE = Path(__file__).parent / "hostside"
HELPER_DIR = "/usr/local/libexec/ayeops"
HELPER = f"{HELPER_DIR}/aye-host"
SUDO_RS = "sudo-rs "
STEPS = ("rules", "login", "pull", "swap", "up", "ps", "diff", "timers", "record")
HELPER_TARGET = re.compile(r"^/opt/ayeops/[A-Za-z0-9_-][A-Za-z0-9._-]*$")
CENTRAL = ("grafana", "objectstore")
SERVERS = ("metrics", "logs")
DEPLOYED = "deployed"
FAILED = "failed"
SKIPPED = "skipped"
TIMED_OUT_RESULT = "timed out"
UNREACHABLE = 255
STAGED = "staged"
DETACHED = "detached"
STARTING = "starting"
RECORDED = "recorded"
OK = "ok"
UNHEALTHY = "unhealthy"
UP_FAILED = "up-failed"
PS_FAILED = "ps-failed"
SUM_CHARS = 12
LOGGED_IN = "ok"
LOGIN_KEPT = "kept"
LOGIN_WORDS = (LOGGED_IN, LOGIN_KEPT, "missing", "failed", "refused")


@dataclass(frozen=True)
class Result:
    code: int
    out: str = ""
    err: str = ""


Runner = Callable[[list[str], bytes | None, float], Result]


@dataclass(frozen=True)
class Note:
    commit: str
    build_time: str
    by: str


@dataclass(frozen=True)
class Connection:
    alias: str
    sudo: bool
    helper: bool
    directory: str


def connection(
    manifest: Manifest,
    host: str,
    ssh: str | None = None,
    sudo: bool = False,
    helper: bool = False,
    directory: str | None = None,
) -> Connection:
    entry = manifest.hosts[host]
    spec = entry.get("connect") if isinstance(entry, dict) else None
    if not isinstance(spec, dict):
        spec = {}
    if not (sudo or helper):
        sudo, helper = spec.get("sudo") is True, spec.get("helper") is True
    alias = ssh or spec.get("ssh") or host
    target = directory or spec.get("dir") or f"{REMOTE_ROOT}/{host}"
    return Connection(str(alias), sudo, helper, str(target))


def refuse_helper_dirs(reach: Iterable[Connection]) -> bool:
    refused = sorted(
        {
            found.directory
            for found in reach
            if found.helper and not HELPER_TARGET.match(found.directory)
        }
    )
    for path in refused:
        print(f"--helper deploys only to {REMOTE_ROOT}/<name>, not {path}", file=sys.stderr)
    return bool(refused)


def ssh_runner(argv: list[str], stdin: bytes | None, timeout: float) -> Result:
    try:
        done = subprocess.run(argv, input=stdin, capture_output=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return Result(TIMED_OUT, "", f"{argv[0]} timed out after {timeout:g}s")
    return Result(
        done.returncode,
        done.stdout.decode("utf-8", "replace"),
        done.stderr.decode("utf-8", "replace"),
    )


def hostside(name: str) -> str:
    return (HOSTSIDE / name).read_text(encoding="utf-8").replace("\r\n", "\n")


def host_files(tree: dict[str, str], host: str) -> dict[str, str]:
    prefix = f"{host}/"
    return {
        path.removeprefix(prefix): text for path, text in tree.items() if path.startswith(prefix)
    }


def tarball(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    entries = {**files, INDEX: "".join(f"{path}\n" for path in sorted(files))}
    with (
        gzip.GzipFile(fileobj=buffer, mode="wb", mtime=0) as packed,
        tarfile.open(fileobj=packed, mode="w") as archive,
    ):
        for path, text in sorted(entries.items()):
            data = text.encode()
            info = tarfile.TarInfo(path)
            info.size = len(data)
            info.mode = 0o755 if path.endswith(EXECUTABLE) else 0o644
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def swap_script(directory: str) -> str:
    return f"set -- {shlex.quote(directory)}\n{hostside('swap.sh')}"


def up_script(directory: str) -> str:
    return f"set -- {shlex.quote(directory)}\n{hostside('up.sh')}"


def diff_script(directory: str) -> str:
    return f"set -- {shlex.quote(directory)}\n{hostside('diff.sh')}"


def timers_script(directory: str) -> str:
    return f"set -- {shlex.quote(directory)}\n{hostside('timers.sh')}"


def pull_script(directory: str) -> str:
    return f"set -- {shlex.quote(directory)}\n{hostside('pull.sh')}"


def record_script(directory: str) -> str:
    return f"set -- {shlex.quote(directory)}\n{hostside('record.sh')}"


def login_script(directory: str) -> str:
    return f"set -- {shlex.quote(directory)}\n{hostside('login.sh')}"


def remote(script: str, sudo: bool) -> str:
    command = f"sh -c {shlex.quote(script)}"
    return f"sudo {command}" if sudo else command


def compose_script(directory: str, action: str) -> str:
    return f"cd {shlex.quote(directory)} && docker compose {action}"


def remote_steps(target: str, sudo: bool, helper: bool) -> dict[str, str]:
    if helper:
        return {step: f"sudo -n {HELPER} {target} {step}" for step in STEPS}
    return {
        "rules": remote(read_script(f"{target}/{RULES}"), sudo),
        "login": remote(login_script(target), sudo),
        "pull": remote(pull_script(target), sudo),
        "swap": remote(swap_script(target), sudo),
        "up": remote(up_script(target), sudo),
        "ps": remote(compose_script(target, "ps --all --format json"), sudo),
        "diff": remote(diff_script(target), sudo),
        "timers": remote(timers_script(target), sudo),
        "record": remote(record_script(target), sudo),
    }


def parse_swap(out: str) -> tuple[list[str], list[str]]:
    changed: list[str] = []
    removed: list[str] = []
    for line in out.splitlines():
        word, _, path = line.partition(" ")
        if word == "changed" and path:
            changed.append(path)
        elif word == "removed" and path:
            removed.append(path)
    return changed, removed


def installed_units(out: str) -> list[str]:
    found = []
    for line in out.splitlines():
        word, _, unit = line.partition(" ")
        if word == "installed" and unit:
            found.append(unit)
    return found


def parse_pull(out: str) -> tuple[bool, list[str]]:
    staged = False
    failed: list[str] = []
    for line in out.splitlines():
        word, _, service = line.partition(" ")
        if line == STAGED:
            staged = True
        elif word == "failed" and service:
            failed.append(service)
    return staged, failed


def failed_pull(compose: dict[str, Any], service: str) -> str:
    spec = (compose.get("services") or {}).get(service)
    image = spec.get("image") if isinstance(spec, dict) else None
    return f"image {image} of {service} did not pull" if image else f"{service} did not pull"


def pull_failed(
    pulled: Result, files: dict[str, str], alias: str, helper: bool, err: TextIO
) -> None:
    if pulled.err.strip():
        print(pulled.err.strip(), file=err)
    staged, failed = parse_pull(pulled.out)
    compose = yaml.safe_load(files["compose.yaml"]) or {}
    for service in failed:
        print(f"{alias}: {failed_pull(compose, service)}", file=err)
    if pulled.code == TIMED_OUT:
        print(f"{alias}: pull timed out, the running stack is untouched", file=err)
        return
    print(f"{alias}: images not pulled, the running stack is untouched", file=err)
    if helper and not staged and pulled.code != UNREACHABLE:
        print(
            f"{alias}: --helper needs the pull step of {HELPER}; "
            "run the aye host-init script of this host again if it predates the pull step",
            file=err,
        )


def parse_ps(out: str) -> list[dict[str, Any]]:
    text = out.strip()
    if not text:
        return []
    if text.startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    return [row for row in rows if isinstance(row, dict)]


def status_rows(
    containers: list[dict[str, Any]], touched: dict[str, list[str]]
) -> list[tuple[str, str, str, str]]:
    rows = []
    for container in containers:
        service = str(container.get("Service") or "")
        config = f"{len(touched[service])} file(s)" if service in touched else ""
        rows.append(
            (service, str(container.get("State") or ""), str(container.get("Health") or ""), config)
        )
    return sorted(rows)


def healthy(row: tuple[str, str, str, str]) -> bool:
    return row[1] == "running" and row[2] not in ("unhealthy", STARTING)


def starting(rows: Iterable[tuple[str, str, str, str]]) -> list[str]:
    return sorted({row[0] for row in rows if row[1] == "running" and row[2] == STARTING})


def reached(alias: str, step: str, runner: Runner, timeout: float, err: TextIO) -> Result:
    for _ in range(RECONNECTS):
        done = runner(["ssh", alias, step], None, timeout)
        if done.code != UNREACHABLE:
            return done
        print(f"{alias}: connection lost, trying again in {RECONNECT_PAUSE}s", file=err)
        sleep(RECONNECT_PAUSE)
    return runner(["ssh", alias, step], None, timeout)


def bring_up(
    alias: str, steps: dict[str, str], runner: Runner, timeout: float, err: TextIO
) -> bool:
    up = reached(alias, steps["up"], runner, timeout, err)
    if up.code != 0:
        print(up.err.strip(), file=err)
        print(f"{alias}: docker compose up failed", file=err)
    if up.code == TIMED_OUT:
        print(
            f"{alias}: docker compose may still be running on the host, "
            "deploy again to see how it ends",
            file=err,
        )
    elif (
        steps["up"].startswith(f"sudo -n {HELPER} ")
        and up.code != UNREACHABLE
        and DETACHED not in up.out.splitlines()
    ):
        print(
            f"{alias}: the up step of {HELPER} predates the detached docker compose up, "
            "a lost connection can stop it half way; "
            "run the aye host-init script of this host again",
            file=err,
        )
    return up.code == 0


def list_starting(
    alias: str, steps: dict[str, str], runner: Runner, timeout: float, err: TextIO
) -> tuple[Result, list[str]]:
    listed = reached(alias, steps["ps"], runner, timeout, err)
    if listed.code != 0:
        return listed, []
    return listed, starting(status_rows(parse_ps(listed.out), {}))


def list_settled(
    alias: str,
    steps: dict[str, str],
    runner: Runner,
    timeout: float,
    health: float,
    out: TextIO,
    err: TextIO,
) -> Result:
    deadline = monotonic() + health
    listed, waiting = list_starting(alias, steps, runner, timeout, err)
    if waiting and monotonic() < deadline:
        print(
            f"{alias}: waiting up to {health:g}s for the health of {', '.join(waiting)}",
            file=out,
            flush=True,
        )
    while waiting and monotonic() < deadline:
        sleep(HEALTH_POLL)
        listed, waiting = list_starting(alias, steps, runner, timeout, err)
    if waiting:
        print(f"{alias}: still {STARTING} after {health:g}s: {', '.join(waiting)}", file=err)
    return listed


def table(rows: list[tuple[str, str, str, str]]) -> str:
    header = ("SERVICE", "STATE", "HEALTH", "CONFIG CHANGED")
    lines = [header, *rows]
    columns = range(len(header))
    widths = [max(len(line[column]) for line in lines) for column in columns]
    return "\n".join(
        "  ".join(line[column].ljust(widths[column]) for column in columns).rstrip()
        for line in lines
    )


def misplaced(files: dict[str, str], host: str, target: str) -> str | None:
    home = f"{REMOTE_ROOT}/{host}"
    if not unit_files(files) or target == home:
        return None
    return (
        f"{host}: its backup timers run the jobs from {home}, deploy it there and not to {target}"
    )


def install_timers(
    files: dict[str, str],
    removed: list[str],
    installed: list[str],
    alias: str,
    steps: dict[str, str],
    runner: Runner,
    timeout: float,
    out: TextIO,
    err: TextIO,
) -> bool:
    units = unit_files(files)
    if not units and not unit_files(removed) and not installed:
        return True
    done = runner(["ssh", alias, steps["timers"]], None, timeout)
    if done.code != 0:
        print(done.err.strip(), file=err)
        print(f"{alias}: backup timers not installed", file=err)
        if steps["timers"].startswith(f"sudo -n {HELPER} ") and done.code != TIMED_OUT:
            print(
                f"{alias}: --helper needs the timers step of {HELPER}; "
                "run the aye host-init script of this host again if it predates backup timers",
                file=err,
            )
        return False
    changed, gone = parse_swap(done.out)
    timers = len([unit for unit in units if unit.endswith(".timer")])
    print(
        f"{alias}: {timers} backup timer(s), {len(changed)} unit file(s) changed,"
        f" {len(gone)} removed",
        file=out,
    )
    return True


def checked(manifest_path: Path) -> tuple[Manifest, dict[str, Module]] | None:
    manifest = load_manifest(manifest_path)
    modules = load_modules()
    findings = check_manifest(manifest, modules)
    if not findings:
        return manifest, modules
    for finding in findings:
        print(finding, file=sys.stderr)
    print(f"{manifest_path}: not deployed, fix the errors first", file=sys.stderr)
    return None


def login_input(logins: Iterable[Login]) -> bytes:
    lines = [f"login {login.registry} {login.user} {login.token}\n" for login in logins]
    return "".join(lines).encode()


def parse_login(out: str) -> dict[str, tuple[str, str]]:
    found: dict[str, tuple[str, str]] = {}
    for line in out.splitlines():
        word, _, rest = line.partition(" ")
        registry, _, detail = rest.partition(" ")
        if word in LOGIN_WORDS and registry:
            found.setdefault(registry, (word, detail.strip()))
    return found


def login_problem(registry: str, word: str, detail: str) -> str:
    if word == "missing":
        return f"{registry}: {detail} is not set in .env, not logged in"
    if word == "failed":
        return f"{registry}: login failed: {detail or 'docker login gave no reason'}"
    return f"{registry}: the host refused the login request"


def log_in(
    logins: Sequence[Login],
    alias: str,
    steps: dict[str, str],
    runner: Runner,
    timeout: float,
    out: TextIO,
    err: TextIO,
) -> bool:
    done = runner(["ssh", alias, steps["login"]], login_input(logins), timeout)
    answers = parse_login(done.out)
    fine = True
    for login in logins:
        answer = answers.get(login.registry)
        if answer is None:
            fine = False
        elif answer[0] == LOGGED_IN:
            print(f"{alias}: logged in to {login.registry}", file=out)
        elif answer[0] != LOGIN_KEPT:
            fine = False
            print(f"{alias}: {login_problem(login.registry, *answer)}", file=err)
    if fine:
        return True
    if done.err.strip():
        print(done.err.strip(), file=err)
    print(
        f"{alias}: not logged in to every registry; the pull goes on with the logins stored before",
        file=err,
    )
    if not answers and steps["login"].startswith(f"sudo -n {HELPER} ") and done.code != TIMED_OUT:
        print(
            f"{alias}: --helper needs the login step of {HELPER}; "
            "run the aye host-init script of this host again if it predates the login step",
            file=err,
        )
    return fine


def logins_of(manifest: Manifest, host: str, files: dict[str, str]) -> list[Login]:
    return host_logins(manifest, host, yaml.safe_load(files["compose.yaml"]) or {})


def prepare(
    files: dict[str, str],
    alias: str,
    steps: dict[str, str],
    runner: Runner,
    timeout: float,
    out: TextIO,
    err: TextIO,
    helper: bool = False,
    logins: Sequence[Login] = (),
) -> bool:
    if RULES in files:
        live = runner(["ssh", alias, steps["rules"]], None, timeout)
        try:
            if live.code != 0:
                raise ValueError(live.err.strip())
            files[RULES], retired = retire_rules(live.out, files[RULES])
        except (ValueError, yaml.YAMLError) as error:
            print(str(error), file=err)
            print(f"{alias}: live alert rules unreadable, the running stack is untouched", file=err)
            return False
        for uid in retired:
            print(
                f"{alias}: alert rule {uid} left the manifest, Grafana deletes it on start",
                file=out,
            )
    if logins:
        log_in(logins, alias, steps, runner, timeout, out, err)
    pulled = runner(["ssh", alias, steps["pull"]], files["compose.yaml"].encode(), timeout)
    if pulled.code != 0:
        pull_failed(pulled, files, alias, helper, err)
        return False
    return True


def deployer(environ: Mapping[str, str] = os.environ) -> str:
    named = environ.get("AYE_DEPLOY_BY", "").strip()
    if named:
        return named
    try:
        return getpass.getuser()
    except (OSError, KeyError):
        return ""


def one_line(value: str) -> str:
    return " ".join(value.split())


def service_sums(compose: dict[str, Any]) -> dict[str, str]:
    return {
        str(name): hashlib.sha256(
            json.dumps(spec, sort_keys=True, default=str).encode()
        ).hexdigest()[:SUM_CHARS]
        for name, spec in (compose.get("services") or {}).items()
    }


def record_input(
    note: Note, result: str, compose: dict[str, Any], touched: Iterable[str], ago: int
) -> bytes:
    lines = [
        f"result {result}",
        f"commit {one_line(note.commit)}",
        f"build_time {one_line(note.build_time)}",
        f"by {one_line(note.by)}",
        f"ago {ago}",
    ]
    lines += [f"service {name} {sum_}" for name, sum_ in sorted(service_sums(compose).items())]
    lines += [f"touched {name}" for name in sorted(touched)]
    return ("\n".join(lines) + "\n").encode()


def names(text: str) -> list[str]:
    return [name for name in text.split(",") if name]


def parse_record(out: str) -> tuple[bool, list[str], list[str]] | None:
    fields: dict[str, str] = {}
    for line in out.splitlines():
        word, _, rest = line.partition(" ")
        fields.setdefault(word, rest)
    if RECORDED not in fields:
        return None
    return (
        fields.get("baseline") == "yes",
        names(fields.get("changed", "")),
        names(fields.get("removed", "")),
    )


def record_text(baseline: bool, changed: list[str], removed: list[str]) -> str:
    if not baseline:
        return "deploy recorded, the first on this host: the services it changed are not known"
    text = f"deploy recorded: {len(changed)} service(s) changed"
    if changed:
        text += f" ({', '.join(changed)})"
    text += f", {len(removed)} removed"
    if removed:
        text += f" ({', '.join(removed)})"
    return text


def record(
    note: Note,
    result: str,
    compose: dict[str, Any],
    touched: Iterable[str],
    ago: int,
    alias: str,
    steps: dict[str, str],
    runner: Runner,
    timeout: float,
    out: TextIO,
    err: TextIO,
) -> bool:
    done = runner(
        ["ssh", alias, steps["record"]],
        record_input(note, result, compose, touched, ago),
        timeout,
    )
    found = parse_record(done.out) if done.code == 0 else None
    if found is None:
        if done.err.strip():
            print(done.err.strip(), file=err)
        print(
            f"{alias}: deploy not recorded on the host; the deploy itself is not affected", file=err
        )
        if steps["record"].startswith(f"sudo -n {HELPER} ") and done.code != TIMED_OUT:
            print(
                f"{alias}: --helper needs the record step of {HELPER}; "
                "run the aye host-init script of this host again if it predates the record step",
                file=err,
            )
        return False
    print(f"{alias}: {record_text(*found)}", file=out)
    return True


def settle(
    files: dict[str, str],
    compose: dict[str, Any],
    changed: list[str],
    shipped: Result,
    alias: str,
    steps: dict[str, str],
    runner: Runner,
    timeout: float,
    out: TextIO,
    err: TextIO,
    health: float = HEALTH_TIMEOUT,
) -> tuple[int, str]:
    removed = parse_swap(shipped.out)[1]
    installed = installed_units(shipped.out)
    timers = install_timers(files, removed, installed, alias, steps, runner, timeout, out, err)
    listed = list_settled(alias, steps, runner, timeout, health, out, err)
    if listed.code != 0:
        print(listed.err.strip(), file=err)
        return 1, PS_FAILED
    rows = status_rows(parse_ps(listed.out), services_touching(compose, changed))
    print(table(rows), file=out)
    expected = set(compose.get("services") or {})
    missing = sorted(expected - {row[0] for row in rows})
    for name in missing:
        print(f"{name}: declared but has no container", file=err)
    if timers and all(healthy(row) for row in rows) and not missing:
        return 0, OK
    return 1, UNHEALTHY


def finish(
    files: dict[str, str],
    alias: str,
    target: str,
    steps: dict[str, str],
    runner: Runner,
    timeout: float,
    out: TextIO,
    err: TextIO,
    note: Note | None = None,
    health: float = HEALTH_TIMEOUT,
) -> int:
    shipped = runner(["ssh", alias, steps["swap"]], tarball(files), timeout)
    if shipped.code == TIMED_OUT:
        print(shipped.err.strip(), file=err)
        print(
            f"{alias}: swap timed out, docker compose did not run, deploy again to finish",
            file=err,
        )
        return 1
    if shipped.code != 0:
        print(shipped.err.strip(), file=err)
        print(f"{alias}: files not swapped, the running stack is untouched", file=err)
        return 1
    changed, removed = parse_swap(shipped.out)
    print(f"{alias}:{target}: {len(changed)} file(s) changed, {len(removed)} removed", file=out)
    compose = yaml.safe_load(files["compose.yaml"]) or {}
    code, result = 1, UP_FAILED
    started = bring_up(alias, steps, runner, timeout, err)
    since = monotonic()
    if started:
        code, result = settle(
            files, compose, changed, shipped, alias, steps, runner, timeout, out, err, health
        )
    if note is not None:
        touched = services_touching(compose, changed)
        ago = int(monotonic() - since)
        record(note, result, compose, touched, ago, alias, steps, runner, timeout, out, err)
    return code


def ship(
    files: dict[str, str],
    alias: str,
    target: str,
    steps: dict[str, str],
    runner: Runner,
    timeout: float,
    out: TextIO,
    err: TextIO,
    helper: bool = False,
    note: Note | None = None,
    logins: Sequence[Login] = (),
    health: float = HEALTH_TIMEOUT,
) -> int:
    if not prepare(files, alias, steps, runner, timeout, out, err, helper, logins):
        return 1
    return finish(files, alias, target, steps, runner, timeout, out, err, note, health)


def deploy(
    manifest_path: Path,
    host: str,
    ssh: str | None = None,
    sudo: bool = False,
    directory: str | None = None,
    runner: Runner = ssh_runner,
    time: str | None = None,
    commit: str | None = None,
    timeout: float = TIMEOUT,
    helper: bool = False,
    health: float = HEALTH_TIMEOUT,
) -> int:
    if helper and sudo:
        print("--helper and --sudo exclude each other", file=sys.stderr)
        return 2
    loaded = checked(manifest_path)
    if loaded is None:
        return 1
    manifest, modules = loaded
    if host not in manifest.hosts:
        print(f"{manifest_path}: unknown host {host!r}", file=sys.stderr)
        return 2
    stamp = current_stamp(manifest_path, time, commit)
    files = host_files(render_tree(manifest, modules, stamp), host)
    reach = connection(manifest, host, ssh, sudo, helper, directory)
    target = reach.directory
    if refuse_helper_dirs([reach]):
        return 2
    problem = misplaced(files, host, target)
    if problem is not None:
        print(problem, file=sys.stderr)
        return 2
    steps = remote_steps(target, reach.sudo, reach.helper)
    note = Note(stamp.commit, stamp.time, deployer())
    return ship(
        files,
        reach.alias,
        target,
        steps,
        runner,
        timeout,
        sys.stdout,
        sys.stderr,
        reach.helper,
        note,
        logins_of(manifest, host, files),
        health,
    )


def is_central(manifest: Manifest, host: str, modules: dict[str, Module]) -> bool:
    settings = host_settings(manifest, host, modules)
    return any(name in settings for name in CENTRAL) or any(
        (settings.get(name) or {}).get("role") == "server" for name in SERVERS
    )


def rollout(hosts: list[str], central: set[str], explicit: bool, parallel: int) -> list[list[str]]:
    leaves = [host for host in hosts if host not in central]
    canary = hosts[0] if explicit or not leaves else leaves[0]
    rest = [host for host in hosts if host != canary]
    ordered = [host for host in rest if host not in central]
    ordered += [host for host in rest if host in central]
    return [[canary], *(ordered[i : i + parallel] for i in range(0, len(ordered), parallel))]


def wave_name(index: int) -> str:
    return "canary" if index == 0 else f"wave {index}"


def plan_text(waves: list[list[str]]) -> str:
    return "\n".join(f"{wave_name(index)}: {', '.join(wave)}" for index, wave in enumerate(waves))


def summary(results: dict[str, str]) -> str:
    rows = [("HOST", "RESULT"), *results.items()]
    width = max(len(host) for host, _ in rows)
    return "\n".join(f"{host.ljust(width)}  {result}" for host, result in rows)


def fleet(
    manifest_path: Path,
    hosts: list[str] | None,
    ssh: str | None = None,
    sudo: bool = False,
    directory: str | None = None,
    runner: Runner = ssh_runner,
    time: str | None = None,
    commit: str | None = None,
    timeout: float = TIMEOUT,
    helper: bool = False,
    parallel: int = 1,
    dry_run: bool = False,
    health: float = HEALTH_TIMEOUT,
) -> int:
    if helper and sudo:
        print("--helper and --sudo exclude each other", file=sys.stderr)
        return 2
    loaded = checked(manifest_path)
    if loaded is None:
        return 1
    manifest, modules = loaded
    selected = list(dict.fromkeys(hosts if hosts is not None else manifest.hosts))
    unknown = [host for host in selected if host not in manifest.hosts]
    for host in unknown:
        print(f"{manifest_path}: unknown host {host!r}", file=sys.stderr)
    if unknown or not selected:
        return 2
    if ssh and len(selected) > 1:
        print("--ssh names the destination of one host, not of a fleet", file=sys.stderr)
        return 2
    reach = {host: connection(manifest, host, ssh, sudo, helper, directory) for host in selected}
    if refuse_helper_dirs(reach.values()):
        return 2
    central = {host for host in selected if is_central(manifest, host, modules)}
    waves = rollout(selected, central, hosts is not None, parallel)
    if dry_run:
        print(plan_text(waves))
        return 0
    stamp = current_stamp(manifest_path, time, commit)
    tree = render_tree(manifest, modules, stamp)
    note = Note(stamp.commit, stamp.time, deployer())
    problems = [
        problem
        for host in selected
        if (problem := misplaced(host_files(tree, host), host, reach[host].directory)) is not None
    ]
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 2
    lock = threading.Lock()

    class Lane:
        def __init__(self, host: str, label: str, live: bool) -> None:
            self.host = host
            self.live = live
            self.header = f"== {host} ({label})"
            self.codes: list[int] = []
            self.captured, self.failures = io.StringIO(), io.StringIO()
            self.out: TextIO = sys.stdout if live else self.captured
            self.err: TextIO = sys.stderr if live else self.failures
            self.reach = reach[host]
            self.steps = remote_steps(self.reach.directory, self.reach.sudo, self.reach.helper)
            self.files = host_files(tree, host)
            self.logins = logins_of(manifest, host, self.files)

        def watched(self, argv: list[str], stdin: bytes | None, limit: float) -> Result:
            done = runner(argv, stdin, limit)
            self.codes.append(done.code)
            return done

        def pull(self) -> tuple[str, bool]:
            if self.live:
                print(self.header, flush=True)
            alias = self.reach.alias
            args = (self.files, alias, self.steps, self.watched, timeout, self.out, self.err)
            try:
                return self.host, prepare(*args, self.reach.helper, self.logins)
            except Exception as error:
                print(f"{self.host}: {error!r}", file=self.err)
                return self.host, False

        def swap(self) -> tuple[str, str]:
            alias, target = self.reach.alias, self.reach.directory
            try:
                code = finish(
                    self.files,
                    alias,
                    target,
                    self.steps,
                    self.watched,
                    timeout,
                    self.out,
                    self.err,
                    note,
                    health,
                )
            except Exception as error:
                print(f"{self.host}: {error!r}", file=self.err)
                return self.host, self.failed()
            finally:
                self.flush()
            return self.host, DEPLOYED if code == 0 else self.failed()

        def failed(self) -> str:
            return TIMED_OUT_RESULT if TIMED_OUT in self.codes else FAILED

        def flush(self) -> None:
            if self.live:
                return
            with lock:
                print(self.header)
                sys.stdout.write(self.captured.getvalue())
                sys.stdout.flush()
                sys.stderr.write(self.failures.getvalue())
                sys.stderr.flush()

    results = dict.fromkeys((host for wave in waves for host in wave), SKIPPED)
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        for index, wave in enumerate(waves):
            label = wave_name(index)
            lanes = [Lane(host, label, len(wave) == 1) for host in wave]
            pulled = dict(pool.map(Lane.pull, lanes))
            if all(pulled.values()):
                results.update(pool.map(Lane.swap, lanes))
            else:
                for lane in lanes:
                    if pulled[lane.host]:
                        print(
                            f"{lane.host}: pulled, not swapped: another host of {label} "
                            "failed before its swap",
                            file=lane.err,
                        )
                    else:
                        results[lane.host] = lane.failed()
                    lane.flush()
            if any(results[host] != DEPLOYED for host in wave):
                break
    print(summary(results))
    return 0 if all(result == DEPLOYED for result in results.values()) else 1


def seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        value = 0.0
    if not 0 < value < float("inf"):
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive number of seconds")
    return value


def positive(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive whole number")
    return value


def add_parser(commands: Any) -> None:
    parser = commands.add_parser(
        "deploy",
        help="render hosts, swap their files atomically over ssh, docker compose up, canary first",
    )
    add_manifest(parser)
    select = parser.add_mutually_exclusive_group()
    select.add_argument(
        "--host",
        action="append",
        help="a host to deploy, repeat for several; the first is canary;"
        " default the only host of the manifest",
    )
    select.add_argument("--all", action="store_true", help="every host of the manifest")
    add_connection(
        parser,
        "run the remote side under sudo sh",
        f"run each step through {HELPER} on a host prepared by aye host-init",
    )
    parser.add_argument("--build-time", help="footer build time, default now or SOURCE_DATE_EPOCH")
    parser.add_argument("--commit", help="footer manifest commit, default git rev-parse")
    parser.add_argument(
        "--timeout",
        type=seconds,
        default=TIMEOUT,
        help=f"seconds each ssh call may take, default {TIMEOUT}",
    )
    parser.add_argument(
        "--health-timeout",
        type=seconds,
        default=HEALTH_TIMEOUT,
        help="seconds the containers of a host may take to leave the health state starting,"
        f" default {HEALTH_TIMEOUT}",
    )
    parser.add_argument(
        "--parallel",
        type=positive,
        default=1,
        help="hosts deployed at once after the canary, default 1",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="print the canary and the waves, connect to nothing"
    )


def add_connection(parser: argparse.ArgumentParser, sudo: str, helper: str) -> None:
    parser.add_argument(
        "--ssh", help="ssh destination of a single host, default connect.ssh or the host name"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--sudo", action="store_true", help=f"{sudo}; default connect.sudo")
    mode.add_argument("--helper", action="store_true", help=f"{helper}; default connect.helper")
    parser.add_argument(
        "--dir", help=f"remote directory, default connect.dir or {REMOTE_ROOT}/<host>"
    )


def chosen_hosts(args: argparse.Namespace) -> list[str] | None:
    if args.all:
        return None
    return list(args.host or [only_host(args.manifest, fleet=True)])


def run(args: argparse.Namespace) -> int:
    hosts = chosen_hosts(args)
    if hosts is not None and len(hosts) == 1 and not args.dry_run:
        return deploy(
            args.manifest,
            hosts[0],
            args.ssh,
            args.sudo,
            args.dir,
            time=args.build_time,
            commit=args.commit,
            timeout=args.timeout,
            helper=args.helper,
            health=args.health_timeout,
        )
    return fleet(
        args.manifest,
        hosts,
        args.ssh,
        args.sudo,
        args.dir,
        time=args.build_time,
        commit=args.commit,
        timeout=args.timeout,
        helper=args.helper,
        parallel=args.parallel,
        dry_run=args.dry_run,
        health=args.health_timeout,
    )
