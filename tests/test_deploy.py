from __future__ import annotations

import argparse
import copy
import datetime
import getpass
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import yaml

from ayeops import deploy as deploy_module
from ayeops.cli import main
from ayeops.defaults import UsageError
from ayeops.deploy import (
    HELPER,
    HELPER_DIR,
    INDEX,
    REMOTE_ROOT,
    STAGED,
    STAGING,
    STEPS,
    TIMED_OUT,
    TIMEOUT,
    UNREACHABLE,
    Connection,
    Note,
    Result,
    add_connection,
    add_parser,
    bring_up,
    chosen_hosts,
    compose_script,
    connection,
    deploy,
    deployer,
    diff_script,
    finish,
    fleet,
    healthy,
    host_files,
    hostside,
    install_timers,
    installed_units,
    is_central,
    list_settled,
    log_in,
    login_input,
    login_problem,
    login_script,
    logins_of,
    names,
    one_line,
    parse_login,
    parse_ps,
    parse_pull,
    parse_record,
    parse_swap,
    plan_text,
    positive,
    prepare,
    pull_script,
    record,
    record_input,
    record_script,
    record_text,
    remote,
    remote_steps,
    rollout,
    seconds,
    service_sums,
    settle,
    ship,
    ssh_runner,
    starting,
    status_rows,
    summary,
    swap_script,
    table,
    tarball,
    timers_script,
    up_script,
    wave_name,
)
from ayeops.logins import Login
from ayeops.manifest import Manifest
from ayeops.mounts import (
    CONFIG_HASH_LABEL,
    bind_sources,
    config_hash,
    mounted_files,
    services_touching,
    stamp_config_hashes,
)
from ayeops.registry import load_modules
from ayeops.retire import RULES, read_script
from ayeops.rules import check_manifest
from ayeops.stamp import Stamp
from tests.conftest import (
    EXAMPLE,
    EXAMPLE_STAMP,
    RENDERED,
    WAIT,
    check_once,
    example_data,
    manifest_from,
    missing_host_tools,
    on_a_host,
    render_once,
)

TOOLS = all(shutil.which(tool) for tool in ("sh", "tar", "cmp", "grep"))
needs_shell = pytest.mark.skipif(not TOOLS, reason="needs sh, tar, cmp and grep")
LOCK = ".aye-lock"
GZIP = b"\x1f\x8b"
PULL_FLAGS = "pull --quiet --policy missing --ignore-buildable"
RECORD_OUT = "recorded 1767225600\nbaseline yes\nchanged grafana\nremoved \n"


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(seconds: float) -> None:
        raise AssertionError(f"a deploy slept {seconds}s, take the naps fixture")

    monkeypatch.setattr(deploy_module, "sleep", refuse)


def labels(data: dict[str, Any], stamp: Stamp | None = None) -> dict[str, str | None]:
    tree = render_once(manifest_from(data), load_modules(), stamp)
    compose = yaml.safe_load(tree["central/compose.yaml"])
    return {
        name: service["labels"].get(CONFIG_HASH_LABEL)
        for name, service in compose["services"].items()
    }


def test_bind_sources_reads_short_and_long_syntax_and_skips_volumes() -> None:
    service = {
        "volumes": [
            "grafana-data:/var/lib/grafana",
            "./grafana/provisioning:/etc/grafana/provisioning:ro",
            "./portal/:/usr/share/nginx/html",
            "./confX/:/x",
            {"type": "bind", "target": "/no-source"},
            {"type": "bind", "source": "./logs/loki.yaml", "target": "/etc/loki/loki.yaml"},
            {"type": "volume", "source": "./not-a-bind", "target": "/x"},
            "/etc/hosts:/etc/hosts:ro",
            "../outside:/x",
        ]
    }
    assert bind_sources(service) == ["grafana/provisioning", "portal", "confX", "logs/loki.yaml"]
    assert bind_sources({}) == []


def test_mounted_files_matches_whole_path_segments_only() -> None:
    service = {"volumes": ["./grafana/provisioning:/p", "./ingress/traefik.yml:/t"]}
    paths = [
        "grafana/provisioning/alerting/rules.yaml",
        "grafana/provisioning-old/x.yaml",
        "ingress/traefik.yml",
        "ingress/traefik.yml.bak",
        "compose.yaml",
    ]
    assert mounted_files(service, paths) == [
        "grafana/provisioning/alerting/rules.yaml",
        "ingress/traefik.yml",
    ]


def test_config_hash_follows_content_and_path_but_not_live_files() -> None:
    service = {"volumes": ["./conf:/conf"]}
    tree = {"conf/a.yml": "a: 1\n", "conf/live.yml": "x\n", "other": "o"}
    base = config_hash(service, tree, {"conf/live.yml"})
    assert base == "897485cf9d1538b2"
    assert config_hash(service, {**tree, "conf/live.yml": "y\n"}, {"conf/live.yml"}) == base
    assert config_hash(service, {**tree, "other": "p"}, {"conf/live.yml"}) == base
    assert config_hash(service, {**tree, "conf/a.yml": "a: 2\n"}, {"conf/live.yml"}) != base
    moved = {"conf/b.yml": "a: 1\n", "conf/live.yml": "x\n"}
    assert config_hash(service, moved, {"conf/live.yml"}) != base
    assert config_hash(service, {"conf/live.yml": "x\n"}, {"conf/live.yml"}) is None
    assert config_hash({"volumes": ["data:/d"]}, tree, set()) is None


def test_stamp_config_hashes_labels_only_services_with_mounted_config() -> None:
    compose: dict[str, Any] = {
        "name": "p",
        "services": {
            "a": {"labels": {"io.ayeops.service": "a"}, "volumes": ["./a.yml:/a.yml"]},
            "b": {"image": "b"},
        },
    }
    stamped = stamp_config_hashes(compose, {"a.yml": "x"}, set())
    assert stamped["name"] == "p"
    assert stamped["services"]["a"]["labels"]["io.ayeops.service"] == "a"
    assert len(stamped["services"]["a"]["labels"][CONFIG_HASH_LABEL]) == 16
    assert stamped["services"]["b"] == {"image": "b"}
    assert compose["services"]["a"]["labels"] == {"io.ayeops.service": "a"}


def test_a_changed_alert_rule_recreates_grafana_and_the_catalog_and_nothing_else(
    data: dict[str, Any],
) -> None:
    before = labels(data)
    data["services"]["web"]["alerts"][0]["for"] = "7m"
    after = labels(data)
    assert before["grafana"] is not None
    assert CONFIG_HASH_LABEL == "io.ayeops.config-hash"
    changed = {name for name in before if before[name] != after[name]}
    assert changed == {"grafana", "mcp-catalog"}


def test_routes_and_portal_pages_are_read_live_and_keep_their_containers(
    data: dict[str, Any],
) -> None:
    before = labels(data, Stamp("2026-01-01 00:00 UTC", "a"))
    data["hosts"]["central"]["modules"]["ingress"]["routes"]["extra"] = "grafana:3000"
    after = labels(data, Stamp("2026-02-02 00:00 UTC", "b"))
    assert before["traefik"] is not None
    assert after["traefik"] == before["traefik"]
    assert before["portal"] is not None
    assert after["portal"] == before["portal"]


def test_services_touching_names_each_service_with_its_changed_files() -> None:
    compose = {
        "services": {
            "grafana": {"volumes": ["./grafana/provisioning:/p"]},
            "vmagent": {"volumes": ["./vmagent/scrape.yaml:/s"]},
        }
    }
    changed = ["grafana/provisioning/alerting/rules.yaml", "compose.yaml"]
    assert services_touching(compose, changed) == {
        "grafana": ["grafana/provisioning/alerting/rules.yaml"]
    }
    assert services_touching({}, changed) == {}


def test_host_files_keeps_one_host_without_its_prefix() -> None:
    tree = {"central/compose.yaml": "c", "central-2/compose.yaml": "x", "edge/a": "e"}
    assert host_files(tree, "central") == {"compose.yaml": "c"}


def test_tarball_carries_every_file_and_the_index() -> None:
    blob = tarball({"b/run.sh": "echo\n", "a.yml": "a: 1\n", "c.py": ""})
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        members = {member.name: member for member in archive.getmembers()}
        index = archive.extractfile(INDEX)
        assert index is not None
        assert index.read().decode() == "a.yml\nb/run.sh\nc.py\n"
        script = archive.extractfile("b/run.sh")
        assert script is not None
        assert script.read() == b"echo\n"
    assert sorted(members) == [".aye-files", "a.yml", "b/run.sh", "c.py"]
    assert members["b/run.sh"].mode == 0o755
    assert members["c.py"].mode == 0o755
    assert members["a.yml"].mode == 0o644
    assert members["a.yml"].uid == 0


def test_tarball_gives_the_same_bytes_at_any_clock_time(monkeypatch: pytest.MonkeyPatch) -> None:
    files = {"compose.yaml": "services: {}\n", "b/run.sh": "echo\n", "café.yml": "x\n"}
    monkeypatch.setattr(time, "time", lambda: 1_700_000_127.9)
    first = tarball(files)
    monkeypatch.setattr(time, "time", lambda: 1_800_000_128.1)
    assert tarball(files) == first
    assert first[:10] == b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff"
    with tarfile.open(fileobj=io.BytesIO(first), mode="r:gz") as archive:
        members = archive.getmembers()
    assert [member.name for member in members] == [
        ".aye-files",
        "b/run.sh",
        "café.yml",
        "compose.yaml",
    ]
    assert {
        (member.mtime, member.uid, member.gid, member.uname, member.gname) for member in members
    } == {(0, 0, 0, "", "")}


def test_remote_wraps_the_script_for_ssh_and_optionally_sudo() -> None:
    assert remote("echo 'x'", False) == "sh -c 'echo '\"'\"'x'\"'\"''"
    assert remote("true", True) == "sudo sh -c true"
    assert compose_script("/opt/a b", "ps") == "cd '/opt/a b' && docker compose ps"


def test_remote_steps_carry_the_diff_step_for_every_mode() -> None:
    plain = remote_steps("/opt/ayeops/central", False, False)
    assert plain["diff"] == remote(diff_script("/opt/ayeops/central"), False)
    assert diff_script("/opt/a b") == f"set -- '/opt/a b'\n{hostside('diff.sh')}"
    assert remote_steps("/srv/x", True, False)["diff"].startswith("sudo sh -c 'set -- /srv/x\n")
    helper = remote_steps("/opt/ayeops/central", False, True)
    assert helper["diff"] == f"sudo -n {HELPER} /opt/ayeops/central diff"
    assert list(helper) == list(plain) == list(STEPS)
    assert plain["pull"] == remote(pull_script("/opt/ayeops/central"), False)
    assert pull_script("/opt/a b") == f"set -- '/opt/a b'\n{hostside('pull.sh')}"
    assert helper["pull"] == f"sudo -n {HELPER} /opt/ayeops/central pull"
    assert STEPS.index("pull") == STEPS.index("swap") - 1
    assert STEPS.index("rules") < STEPS.index("pull")


def test_remote_steps_run_every_script_and_compose_call_in_the_target() -> None:
    target = "/opt/ayeops/a b"
    assert remote_steps(target, True, False) == {
        "rules": remote(read_script(f"{target}/{RULES}"), True),
        "login": remote(login_script(target), True),
        "pull": remote(pull_script(target), True),
        "swap": remote(swap_script(target), True),
        "up": remote(up_script(target), True),
        "ps": remote(compose_script(target, "ps --all --format json"), True),
        "diff": remote(diff_script(target), True),
        "timers": remote(timers_script(target), True),
        "record": remote(record_script(target), True),
    }


def test_every_script_step_reads_its_own_file_of_the_host_side(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(deploy_module, "hostside", lambda name: f"<{name}>")
    scripts = {
        "swap.sh": swap_script,
        "up.sh": up_script,
        "diff.sh": diff_script,
        "timers.sh": timers_script,
        "pull.sh": pull_script,
        "record.sh": record_script,
        "login.sh": login_script,
    }
    for name, script in scripts.items():
        assert script("/opt/a b") == f"set -- '/opt/a b'\n<{name}>"


def test_parse_swap_reads_changed_and_removed_lines() -> None:
    out = "changed a/b.yml\nremoved old.yml\nnoise\nnoise here\nchanged \nremoved \nchanged c d\n"
    assert parse_swap(out) == (["a/b.yml", "c d"], ["old.yml"])


def test_parse_ps_reads_a_json_array_and_json_lines() -> None:
    rows = [{"Service": "a", "State": "running"}, {"Service": "b", "State": "exited"}]
    assert parse_ps(json.dumps(rows)) == rows
    assert parse_ps("\n".join(json.dumps(row) for row in rows) + "\n\n") == rows
    assert parse_ps("  ") == []
    assert parse_ps('[1, {"Service": "a"}]') == [{"Service": "a"}]


def test_status_rows_and_table() -> None:
    containers = [
        {"Service": "vmagent", "State": "running", "Health": ""},
        {"Service": "grafana", "State": "running", "Health": "healthy"},
        {"Service": "loki", "State": "exited"},
    ]
    rows = status_rows(containers, {"grafana": ["a", "b"]})
    assert rows == [
        ("grafana", "running", "healthy", "2 file(s)"),
        ("loki", "exited", "", ""),
        ("vmagent", "running", "", ""),
    ]
    assert status_rows([{"Service": "W"}, {}], {}) == [("", "", "", ""), ("W", "", "", "")]
    assert [healthy(row) for row in rows] == [True, False, True]
    assert not healthy(("x", "running", "unhealthy", ""))
    assert not healthy(("x", "running", "starting", ""))
    assert table(rows).splitlines() == [
        "SERVICE  STATE    HEALTH   CONFIG CHANGED",
        "grafana  running  healthy  2 file(s)",
        "loki     exited",
        "vmagent  running",
    ]


class FakeSsh:
    def __init__(
        self,
        swap: Result,
        up: Result,
        states: dict[str, str] | None = None,
        ps: Result | None = None,
        drop: set[str] | None = None,
        live: Result | None = None,
        timers: Result | None = None,
        pull: Result | None = None,
        record: Result | None = None,
        login: Result | None = None,
    ) -> None:
        self.calls: list[tuple[list[str], bytes | None]] = []
        self.timeouts: list[float] = []
        self.swap = swap
        self.up = up
        self.states = states or {}
        self.ps = ps
        self.drop = drop or set()
        self.live = live or Result(0)
        self.timers = timers or Result(0, "changed a.service\nchanged a.timer\n")
        self.pull = pull or Result(0, f"{STAGED}\n")
        self.record = record or Result(0, RECORD_OUT)
        self.login = login or Result(0, "ok ghcr.io\n")

    def __call__(self, argv: list[str], stdin: bytes | None, timeout: float) -> Result:
        self.calls.append((argv, stdin))
        self.timeouts.append(timeout)
        command = argv[-1]
        if command.endswith(" record") or "\nR=$D/.aye-deploys\n" in command:
            return self.record
        if command.endswith(" login") or "\nK=$C/logins\n" in command:
            return self.login
        if command.endswith(" timers") or "\nU=/etc/systemd/system\n" in command:
            return self.timers
        if "then cat " in command or command.endswith(" rules"):
            return self.live
        if "--policy missing" in command or command.endswith(" pull"):
            return self.pull
        if "docker compose up" in command or command.endswith(" up"):
            return self.up
        if "docker compose ps" in command or command.endswith(" ps"):
            if self.ps is not None:
                return self.ps
            return Result(0, "\n".join(json.dumps(row) for row in self.rows()))
        return self.swap

    def rows(self) -> list[dict[str, str]]:
        compose = yaml.safe_load(
            (EXAMPLE.parent / "rendered" / "central" / "compose.yaml").read_text("utf-8")
        )
        return [
            {"Service": name, "State": self.states.get(name, "running"), "Health": ""}
            for name in compose["services"]
            if name not in self.drop
        ]


def test_deploy_ships_swaps_starts_and_reports(capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeSsh(Result(0, "changed grafana/provisioning/alerting/rules.yaml\n"), Result(0))
    code = deploy(EXAMPLE, "central", "ops-arm", True, None, runner, "2026-01-01 00:00 UTC", "x")
    assert code == 0
    assert [argv[:2] for argv, _ in runner.calls] == [["ssh", "ops-arm"]] * 6
    read, pull, swap, up, ps, noted = (argv[-1] for argv, _ in runner.calls)
    assert read.startswith("sudo sh -c ")
    assert "cat /opt/ayeops/central/grafana/provisioning/alerting/rules.yaml" in read
    assert pull == remote(pull_script("/opt/ayeops/central"), True)
    assert runner.calls[1][1] == (RENDERED / "central" / "compose.yaml").read_bytes()
    assert swap.startswith("sudo sh -c ")
    assert swap.startswith("sudo sh -c 'set -- /opt/ayeops/central\nset -eu\nD=$1\n")
    assert "\nS=$D/.aye-staging\n" in swap
    assert up == remote(up_script("/opt/ayeops/central"), True)
    assert "ps --all --format json" in ps
    assert noted == remote(record_script("/opt/ayeops/central"), True)
    assert runner.calls[0][1] is None
    blob = runner.calls[2][1]
    assert blob is not None
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        names = archive.getnames()
    assert "compose.yaml" in names
    assert "grafana/provisioning/alerting/rules.yaml" in names
    assert not any(name.startswith(("central/", "edge/")) for name in names)
    assert runner.calls[3][1] is None
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "ops-arm:/opt/ayeops/central: 1 file(s) changed, 0 removed"
    assert any(
        line.split()[:4] == ["grafana", "running", "1", "file(s)"] for line in out.splitlines()
    )
    assert (
        out.splitlines()[-1]
        == "ops-arm: deploy recorded: 1 service(s) changed (grafana), 0 removed"
    )
    sent = (runner.calls[5][1] or b"").decode().splitlines()
    assert sent[:3] == ["result ok", "commit x", "build_time 2026-01-01 00:00 UTC"]
    assert sent[3].startswith("by ")
    assert "touched grafana" in sent
    assert sum(line.startswith("service ") for line in sent) == len(
        yaml.safe_load((RENDERED / "central" / "compose.yaml").read_text("utf-8"))["services"]
    )


def test_deploy_stops_before_compose_when_the_swap_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = FakeSsh(Result(2, "", "tar: unexpected end"), Result(0))
    assert deploy(EXAMPLE, "central", runner=runner) == 1
    assert len(runner.calls) == 3
    assert runner.calls[1][0][1] == "central"
    assert not runner.calls[1][0][-1].startswith("sudo")
    assert capsys.readouterr().err.splitlines() == [
        "tar: unexpected end",
        "central: files not swapped, the running stack is untouched",
    ]


def test_deploy_gives_every_ssh_call_the_timeout() -> None:
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", runner=runner, timeout=42) == 0
    assert runner.timeouts == [42] * 6
    default = FakeSsh(Result(0), Result(0))
    deploy(EXAMPLE, "central", runner=default)
    assert default.timeouts == [TIMEOUT] * 6
    assert TIMEOUT >= 1800


def test_a_swap_that_times_out_stops_before_compose_and_asks_for_another_deploy(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = FakeSsh(Result(TIMED_OUT, "", "ssh timed out after 5s"), Result(0))
    assert deploy(EXAMPLE, "central", runner=runner, timeout=5) == 1
    assert len(runner.calls) == 3
    assert capsys.readouterr().err.splitlines() == [
        "ssh timed out after 5s",
        "central: swap timed out, docker compose did not run, deploy again to finish",
    ]


def test_a_compose_up_that_times_out_fails_the_deploy(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = FakeSsh(Result(0), Result(TIMED_OUT, "", "ssh timed out after 5s"))
    assert deploy(EXAMPLE, "central", runner=runner, timeout=5) == 1
    assert len(runner.calls) == 5
    assert (runner.calls[4][1] or b"").startswith(b"result up-failed\n")
    assert capsys.readouterr().err.splitlines() == [
        "ssh timed out after 5s",
        "central: docker compose up failed",
        "central: docker compose may still be running on the host, deploy again to see how it ends",
    ]


def test_deploy_fails_when_compose_up_fails(capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeSsh(Result(0), Result(1, "", "boom"))
    assert deploy(EXAMPLE, "central", runner=runner) == 1
    assert len(runner.calls) == 5
    assert capsys.readouterr().err.splitlines() == ["boom", "central: docker compose up failed"]


def test_deploy_fails_when_compose_ps_fails(capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeSsh(Result(0), Result(0), ps=Result(1, "", "no ps"))
    assert deploy(EXAMPLE, "central", runner=runner) == 1
    assert capsys.readouterr().err.splitlines() == ["no ps"]
    assert (runner.calls[-1][1] or b"").startswith(b"result ps-failed\n")


def test_deploy_fails_when_a_declared_service_has_no_container(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = FakeSsh(Result(0), Result(0), drop={"grafana"})
    assert deploy(EXAMPLE, "central", runner=runner) == 1
    assert capsys.readouterr().err.splitlines() == ["grafana: declared but has no container"]
    assert (runner.calls[-1][1] or b"").startswith(b"result unhealthy\n")


def test_deploy_refuses_a_manifest_that_fails_the_check(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = yaml.safe_load(EXAMPLE.read_text("utf-8"))
    del data["services"]["web"]["description"]
    broken = tmp_path / "broken.yaml"
    broken.write_text(yaml.safe_dump(data), encoding="utf-8")
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(broken, "central", runner=runner) == 1
    assert runner.calls == []
    err = capsys.readouterr().err.splitlines()
    assert any("[service-description] services.web" in line for line in err)
    assert err[-1] == f"{broken}: not deployed, fix the errors first"


def test_deploy_fails_when_a_service_is_not_running(capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeSsh(Result(0), Result(0), {"grafana": "restarting"})
    assert deploy(EXAMPLE, "central", runner=runner) == 1
    lines = capsys.readouterr().out.splitlines()
    assert ["grafana", "restarting"] in [line.split()[:2] for line in lines]


def test_deploy_refuses_an_unknown_host(capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "nowhere", runner=runner) == 2
    assert runner.calls == []
    assert capsys.readouterr().err.splitlines() == [f"{EXAMPLE}: unknown host 'nowhere'"]


def test_result_defaults_to_empty_output_and_is_hashable() -> None:
    assert Result(3) == Result(3, "", "")
    assert hash(Result(3)) == hash(Result(3, "", ""))


def test_ssh_runner_feeds_stdin_and_decodes_both_streams_leniently() -> None:
    code = "import sys; b = sys.stdin.buffer.read(); sys.stdout.buffer.write(b); "
    code += "sys.stderr.buffer.write(b'e\\xff'); sys.exit(3)"
    done = ssh_runner([sys.executable, "-c", code], b"hi\xff", WAIT)
    assert done == Result(3, "hi\ufffd", "e\ufffd")


def test_ssh_runner_kills_a_hung_ssh_and_reports_the_timeout(tmp_path: Path) -> None:
    finished = tmp_path / "finished"
    hung = f"import pathlib, time; time.sleep({WAIT}); pathlib.Path({str(finished)!r}).touch()"
    done = ssh_runner([sys.executable, "-c", hung], None, 1)
    assert not finished.exists()
    assert done.code == TIMED_OUT
    assert done.err == f"{sys.executable} timed out after 1s"


def test_the_cli_takes_a_positive_timeout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[Any] = []

    def fake(*args: Any, **kwargs: Any) -> int:
        seen.append(kwargs["timeout"])
        return 0

    monkeypatch.setattr(deploy_module, "deploy", fake)
    assert main(["deploy", "m.yaml", "--host", "h", "--timeout", "90.5"]) == 0
    assert seen == [90.5]
    for bad in ("0", "-5", "soon", "inf", "nan"):
        with pytest.raises(SystemExit):
            main(["deploy", "m.yaml", "--host", "h", "--timeout", bad])
        assert "is not a positive number of seconds" in capsys.readouterr().err


def test_the_cli_passes_every_deploy_option_through(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[Any, ...]] = []

    def fake(*args: Any, **kwargs: Any) -> int:
        seen.append((*args, kwargs))
        return 7

    monkeypatch.setattr(deploy_module, "deploy", fake)
    argv = ["deploy", "m.yaml", "--host", "h", "--ssh", "a", "--sudo", "--dir", "/x"]
    assert main([*argv, "--build-time", "t", "--commit", "c", "--timeout", "60"]) == 7
    options = {"time": "t", "commit": "c", "timeout": 60.0, "helper": False, "health": 600}
    assert seen == [(Path("m.yaml"), "h", "a", True, "/x", options)]
    assert main(["deploy", "m.yaml", "--host", "h"]) == 7
    defaults = {"time": None, "commit": None, "timeout": TIMEOUT, "helper": False, "health": 600}
    assert seen[-1] == (Path("m.yaml"), "h", None, False, None, defaults)
    assert main(["deploy", "m.yaml", "--host", "h", "--helper"]) == 7
    assert seen[-1][3] is False
    assert seen[-1][5]["helper"] is True


def test_the_cli_refuses_sudo_and_helper_together(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["deploy", "m.yaml", "--host", "h", "--sudo", "--helper"])
    assert "not allowed with argument" in capsys.readouterr().err


def sh(script: str, stdin: bytes) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["sh", "-c", on_a_host(script)], input=stdin, capture_output=True, check=False
    )


@needs_shell
def test_swap_replaces_changed_files_by_rename_and_keeps_the_rest(tmp_path: Path) -> None:
    target = tmp_path / "central"
    first = {"ingress/dynamic/routes.yml": "a: 1\n", "same.yml": "s\n", "gone.yml": "g\n"}
    done = sh(swap_script(target.as_posix()), tarball(first))
    assert done.returncode == 0, done.stderr
    assert sorted(parse_swap(done.stdout.decode())[0]) == sorted(first)
    (target / ".env").write_text("SECRET=1\n", encoding="utf-8")
    same_inode = (target / "same.yml").stat().st_ino
    second = {"ingress/dynamic/routes.yml": "a: 2\n", "same.yml": "s\n", "new.yml": "n\n"}
    done = sh(swap_script(target.as_posix()), tarball(second))
    assert done.returncode == 0, done.stderr
    changed, removed = parse_swap(done.stdout.decode())
    assert sorted(changed) == ["ingress/dynamic/routes.yml", "new.yml"]
    assert removed == ["gone.yml"]
    assert (target / "ingress/dynamic/routes.yml").read_text(encoding="utf-8") == "a: 2\n"
    assert (target / "same.yml").stat().st_ino == same_inode
    assert not (target / "gone.yml").exists()
    assert (target / ".env").read_text(encoding="utf-8") == "SECRET=1\n"
    assert not (target / ".aye-staging").exists()
    assert (target / ".aye-files").read_text(encoding="utf-8").split() == sorted(second)


@needs_shell
def test_a_truncated_upload_leaves_the_live_files_untouched(tmp_path: Path) -> None:
    target = tmp_path / "central"
    sh(swap_script(target.as_posix()), tarball({"ingress/dynamic/routes.yml": "a: 1\n"}))
    big = {"ingress/dynamic/routes.yml": "b: 2\n" * 50000, "z.yml": "z\n" * 50000}
    blob = tarball(big)
    done = sh(swap_script(target.as_posix()), blob[: len(blob) // 2])
    assert done.returncode != 0
    assert (target / "ingress/dynamic/routes.yml").read_text(encoding="utf-8") == "a: 1\n"
    assert not (target / "z.yml").exists()


def test_the_cli_needs_a_host_to_deploy_a_fleet(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["deploy", str(EXAMPLE)]) == 2
    assert "name one with --host <name> or --all: central, edge" in capsys.readouterr().err


def live_rules_with(uid: str) -> str:
    rendered = yaml.safe_load((EXAMPLE.parent / "rendered" / "central" / RULES).read_text("utf-8"))
    rendered["groups"][0]["rules"].append({"uid": uid, "title": uid})
    return yaml.safe_dump(rendered)


def shipped_rules(runner: FakeSsh) -> dict[str, Any]:
    blob = next(stdin for _, stdin in runner.calls if stdin and stdin.startswith(GZIP))
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as archive:
        member = archive.extractfile(RULES)
        assert member is not None
        return dict(yaml.safe_load(member.read()))


def test_deploy_ships_a_deletion_for_a_rule_that_left_the_manifest(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = FakeSsh(Result(0), Result(0), live=Result(0, live_rules_with("aye-retired")))
    assert deploy(EXAMPLE, "central", runner=runner) == 0
    assert shipped_rules(runner)["deleteRules"] == [{"orgId": 1, "uid": "aye-retired"}]
    assert (
        "central: alert rule aye-retired left the manifest, Grafana deletes it on start"
        in capsys.readouterr().out.splitlines()
    )


def test_deploy_without_retired_rules_ships_the_render_unchanged() -> None:
    unchanged = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", runner=unchanged) == 0
    assert "deleteRules" not in shipped_rules(unchanged)


@pytest.mark.parametrize(
    ("live", "reason"),
    [
        (Result(255, "", "ssh: connect to host ops-arm port 22: timed out"), "ssh: connect"),
        (Result(TIMED_OUT, "", "ssh timed out after 1800s"), "ssh timed out after 1800s"),
        (Result(0, "- not\n- a mapping\n"), "alert rules file is not a mapping"),
        (Result(0, "groups: [unclosed\n"), "while parsing"),
    ],
)
def test_deploy_stops_before_the_swap_when_the_live_rules_are_unreadable(
    live: Result, reason: str, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeSsh(Result(0), Result(0), live=live)
    assert deploy(EXAMPLE, "central", runner=runner) == 1
    assert len(runner.calls) == 1
    err = capsys.readouterr().err
    assert reason in err
    assert err.splitlines()[-1] == (
        "central: live alert rules unreadable, the running stack is untouched"
    )


def test_a_host_without_grafana_is_not_asked_for_alert_rules() -> None:
    runner = FakeSsh(Result(0), Result(0))
    deploy(EXAMPLE, "edge", runner=runner)
    assert not any("then cat " in argv[-1] for argv, _ in runner.calls)
    assert runner.calls[0][1] is not None


def test_deploy_with_the_helper_runs_each_step_through_sudo_and_the_helper(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = FakeSsh(Result(0, "changed compose.yaml\n"), Result(0))
    code = deploy(EXAMPLE, "central", "aye@ops", runner=runner, helper=True)
    assert code == 0
    helper = "sudo -n /usr/local/libexec/ayeops/aye-host /opt/ayeops/central"
    assert [argv for argv, _ in runner.calls] == [
        ["ssh", "aye@ops", f"{helper} {step}"]
        for step in ("rules", "pull", "swap", "up", "ps", "record")
    ]
    assert [stdin is None for _, stdin in runner.calls] == [True, False, False, True, True, False]
    assert capsys.readouterr().out.splitlines()[0] == (
        "aye@ops:/opt/ayeops/central: 1 file(s) changed, 0 removed"
    )


def test_deploy_with_the_helper_stops_before_compose_when_the_swap_fails(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = FakeSsh(Result(64, "", "aye-host: refused"), Result(0))
    assert deploy(EXAMPLE, "central", runner=runner, helper=True) == 1
    assert len(runner.calls) == 3
    assert capsys.readouterr().err.splitlines() == [
        "aye-host: refused",
        "central: files not swapped, the running stack is untouched",
    ]


@pytest.mark.parametrize("target", ["/srv/central", "/opt/ayeops/a/b", "/opt/ayeops/.x"])
def test_deploy_with_the_helper_refuses_a_directory_the_helper_refuses(
    target: str, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", directory=target, runner=runner, helper=True) == 2
    assert runner.calls == []
    assert capsys.readouterr().err.strip() == (
        f"--helper deploys only to /opt/ayeops/<name>, not {target}"
    )


def test_deploy_refuses_sudo_and_helper_together(capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", sudo=True, runner=runner, helper=True) == 2
    assert runner.calls == []
    assert capsys.readouterr() == ("", "--helper and --sudo exclude each other\n")


def test_the_helper_and_the_swap_name_the_paths_deploy_uses() -> None:
    helper = hostside("aye-host.sh")
    assert f"\nRULES={RULES}\n" in helper
    assert f"\nBASE={REMOTE_ROOT}\n" in helper
    assert f"\nLIB={HELPER_DIR}\n" in helper
    assert f"{HELPER_DIR}/aye-host" == HELPER
    assert all(f"\n    {step})" in helper for step in STEPS)
    swap = hostside("swap.sh")
    assert f"\nS=$D/{STAGING}\n" in swap
    assert f"\nK=$D/{LOCK}\n" in swap
    assert f'\nexec 9>> "$D/{LOCK}"\n' in hostside("up.sh")
    assert f"< {INDEX}\n" in swap


def bad_archive(members: list[tuple[str, bytes | None, str | None]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz", format=tarfile.PAX_FORMAT) as archive:
        for name, data, link in members:
            info = tarfile.TarInfo(name)
            if link is not None:
                info.type = tarfile.SYMTYPE
                info.linkname = link
                archive.addfile(info)
            else:
                info.size = len(data or b"")
                archive.addfile(info, io.BytesIO(data or b""))
    return buffer.getvalue()


@needs_shell
@pytest.mark.parametrize("line", ["../escape.yml", "/etc/passwd", "a/./b", "a//b", ".aye-x", ""])
def test_the_swap_refuses_an_index_line_outside_the_directory(line: str, tmp_path: Path) -> None:
    target = tmp_path / "central"
    sh(swap_script(target.as_posix()), tarball({"keep.yml": "k\n"}))
    index = f"keep.yml\n{line}\n".encode()
    blob = bad_archive([("keep.yml", b"new\n", None), (INDEX, index, None)])
    done = sh(swap_script(target.as_posix()), blob)
    assert done.returncode == 1
    assert b"refused: unsafe path" in done.stderr
    assert (target / "keep.yml").read_text(encoding="utf-8") == "k\n"


@needs_shell
@pytest.mark.skipif(sys.platform == "win32", reason="MSYS tar extracts a link as a copy")
def test_the_swap_refuses_an_archive_with_a_link(tmp_path: Path) -> None:
    target = tmp_path / "central"
    sh(swap_script(target.as_posix()), tarball({"keep.yml": "k\n"}))
    blob = bad_archive(
        [("keep.yml", b"new\n", None), ("etc", None, "/etc"), (INDEX, b"keep.yml\netc\n", None)]
    )
    done = sh(swap_script(target.as_posix()), blob)
    assert done.returncode == 1
    assert b"refused: the archive holds links" in done.stderr
    assert (target / "keep.yml").read_text(encoding="utf-8") == "k\n"
    assert not (target / "etc").exists()


@needs_shell
def test_the_swap_ignores_an_unsafe_line_left_in_the_old_index(tmp_path: Path) -> None:
    target = tmp_path / "central"
    sh(swap_script(target.as_posix()), tarball({"keep.yml": "k\n"}))
    outside = tmp_path / "outside.yml"
    outside.write_text("o\n", encoding="utf-8")
    (target / INDEX).write_text("keep.yml\n../outside.yml\n", encoding="utf-8")
    done = sh(swap_script(target.as_posix()), tarball({"keep.yml": "k\n"}))
    assert done.returncode == 0, done.stderr
    assert outside.read_text(encoding="utf-8") == "o\n"


def edge_ps() -> Result:
    compose = yaml.safe_load(
        (EXAMPLE.parent / "rendered" / "edge" / "compose.yaml").read_text("utf-8")
    )
    rows = [{"Service": name, "State": "running"} for name in compose["services"]]
    return Result(0, json.dumps(rows))


def test_deploy_installs_the_backup_timers_after_compose_up(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = FakeSsh(Result(0, "changed compose.yaml\n"), Result(0), ps=edge_ps())
    assert deploy(EXAMPLE, "edge", "ops-edge", True, runner=runner) == 0
    _, _, up, timers, ps, _ = (argv[-1] for argv, _ in runner.calls)
    assert "docker compose up" in up and "docker compose ps" in ps
    assert timers.startswith("sudo sh -c 'set -- /opt/ayeops/edge\nset -eu\nD=$1\n")
    assert "\nU=/etc/systemd/system\n" in timers
    assert runner.calls[3][1] is None
    with tarfile.open(fileobj=io.BytesIO(runner.calls[1][1] or b""), mode="r:gz") as archive:
        names = archive.getnames()
    assert "backups/systemd/ayeops-edge-backup-acme-db.timer" in names
    assert "backups/jobs/acme-db.sh" in names
    out = capsys.readouterr().out.splitlines()
    assert out[1] == "ops-edge: 1 backup timer(s), 2 unit file(s) changed, 0 removed"


def test_deploy_with_the_helper_runs_the_timers_step_of_the_helper() -> None:
    runner = FakeSsh(Result(0), Result(0), ps=edge_ps(), timers=Result(0))
    assert deploy(EXAMPLE, "edge", "aye@edge", runner=runner, helper=True) == 0
    helper = f"sudo -n {HELPER} /opt/ayeops/edge"
    assert [argv[-1] for argv, _ in runner.calls] == [
        f"{helper} {step}" for step in ("pull", "swap", "up", "timers", "ps", "record")
    ]


def test_a_host_without_backup_units_never_runs_the_timers_step() -> None:
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", runner=runner) == 0
    assert not any(argv[-1].endswith(" timers") or "U=/etc" in argv[-1] for argv, _ in runner.calls)


def test_units_the_swap_removed_are_taken_off_the_host_too(
    capsys: pytest.CaptureFixture[str],
) -> None:
    removed = "removed backups/systemd/ayeops-central-backup-old.timer\n"
    runner = FakeSsh(
        Result(0, removed), Result(0), timers=Result(0, "removed ayeops-central-backup-old.timer\n")
    )
    assert deploy(EXAMPLE, "central", runner=runner, helper=True) == 0
    assert [argv[-1].split()[-1] for argv, _ in runner.calls] == [
        "rules",
        "pull",
        "swap",
        "up",
        "timers",
        "ps",
        "record",
    ]
    assert "central: 0 backup timer(s), 0 unit file(s) changed, 1 removed" in (
        capsys.readouterr().out.splitlines()
    )


def test_the_deploy_after_a_failed_removal_of_the_last_timer_takes_the_units_off(
    capsys: pytest.CaptureFixture[str],
) -> None:
    removed = "removed backups/systemd/ayeops-central-backup-old.timer\n"
    first = FakeSsh(Result(0, removed), Result(0), timers=Result(1, "", "refused: x"))
    assert deploy(EXAMPLE, "central", runner=first, helper=True) == 1
    capsys.readouterr()
    installed = (
        "installed ayeops-central-backup-old.service\ninstalled ayeops-central-backup-old.timer\n"
    )
    gone = "removed ayeops-central-backup-old.service\nremoved ayeops-central-backup-old.timer\n"
    second = FakeSsh(Result(0, installed), Result(0), timers=Result(0, gone))
    assert deploy(EXAMPLE, "central", runner=second, helper=True) == 0
    assert [argv[-1].split()[-1] for argv, _ in second.calls] == [
        "rules",
        "pull",
        "swap",
        "up",
        "timers",
        "ps",
        "record",
    ]
    out = capsys.readouterr().out.splitlines()
    assert "central: 0 backup timer(s), 0 unit file(s) changed, 2 removed" in out
    assert out[0] == "central:/opt/ayeops/central: 0 file(s) changed, 0 removed"


def test_installed_units_reads_only_the_installed_lines_of_the_swap() -> None:
    out = "changed a.yml\ninstalled ayeops-edge-backup-db.timer\nremoved b.yml\ninstalled \n"
    assert installed_units(out) == ["ayeops-edge-backup-db.timer"]
    assert parse_swap(out) == (["a.yml"], ["b.yml"])


@needs_shell
def test_the_swap_names_the_backup_units_of_its_host_still_installed(tmp_path: Path) -> None:
    units = tmp_path / "etc-systemd"
    units.mkdir()
    for name in (
        "ayeops-edge-backup-db.timer",
        "ayeops-edge-backup-db.service",
        "ayeops-central-backup-db.timer",
        "ayeops-edge-other.timer",
    ):
        (units / name).write_text("[Unit]\n", encoding="utf-8")
    script = swap_script((tmp_path / "edge").as_posix())
    assert script.count("/etc/systemd/system/") == 1
    done = sh(script.replace("/etc/systemd/system/", f"{units.as_posix()}/"), tarball({}))
    assert done.returncode == 0, done.stderr
    assert installed_units(done.stdout.decode()) == [
        "ayeops-edge-backup-db.service",
        "ayeops-edge-backup-db.timer",
    ]
    empty = tmp_path / "empty"
    empty.mkdir()
    again = sh(script.replace("/etc/systemd/system/", f"{empty.as_posix()}/"), tarball({}))
    assert again.returncode == 0, again.stderr
    assert again.stdout.decode() == ""


def test_a_failed_timers_step_fails_the_deploy_after_the_stack_is_up(
    capsys: pytest.CaptureFixture[str],
) -> None:
    refused = Result(64, "", "aye-host: usage: aye-host </opt/ayeops/name> rules|swap|up|ps|diff")
    up = Result(0, "detached\n")
    runner = FakeSsh(Result(0), up, ps=edge_ps(), timers=refused)
    assert deploy(EXAMPLE, "edge", runner=runner, helper=True) == 1
    assert runner.calls[-2][0][-1].endswith(" ps")
    assert (runner.calls[-1][1] or b"").startswith(b"result unhealthy\n")
    err = capsys.readouterr().err.splitlines()
    assert err[:2] == [refused.err, "edge: backup timers not installed"]
    assert "run the aye host-init script of this host again" in err[2]
    plain = FakeSsh(Result(0), Result(0), ps=edge_ps(), timers=Result(1, "", "refused: x"))
    assert deploy(EXAMPLE, "edge", runner=plain, sudo=True) == 1
    assert capsys.readouterr().err.splitlines() == [
        "refused: x",
        "edge: backup timers not installed",
    ]
    timed = FakeSsh(Result(0), up, ps=edge_ps(), timers=Result(TIMED_OUT, "", "ssh timed out"))
    assert deploy(EXAMPLE, "edge", runner=timed, helper=True) == 1
    assert "host-init" not in capsys.readouterr().err


def test_a_host_with_backup_timers_deploys_only_to_its_own_directory(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = FakeSsh(Result(0), Result(0), ps=edge_ps())
    assert deploy(EXAMPLE, "edge", directory="/srv/edge", runner=runner) == 2
    assert runner.calls == []
    assert capsys.readouterr().err.strip() == (
        "edge: its backup timers run the jobs from /opt/ayeops/edge,"
        " deploy it there and not to /srv/edge"
    )
    assert deploy(EXAMPLE, "edge", directory="/opt/ayeops/edge", runner=runner) == 0
    central = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", directory="/srv/central", runner=central) == 0
    many = FakeSsh(Result(0), Result(0))
    assert fleet(EXAMPLE, ["central", "edge"], directory="/srv/x", runner=many) == 2
    assert many.calls == []
    assert "edge: its backup timers run the jobs from /opt/ayeops/edge" in capsys.readouterr().err


TIMER = "[Timer]\nOnCalendar=*-*-* 04:30:00 UTC\n"


def timers_env(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    units = tmp_path / "etc-systemd"
    units.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "systemctl"
    fake.write_text('#!/bin/sh\necho "$*" >> "$LOG"\n', encoding="utf-8", newline="\n")
    fake.chmod(0o755)
    log = tmp_path / "systemctl.log"
    path = f"{bin_dir.as_posix()}{os.pathsep}{os.environ.get('PATH', '')}"
    return units, log, {"PATH": path, "LOG": log.as_posix()}


def run_timers(
    target: Path, units: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[bytes]:
    script = timers_script(target.as_posix()).replace(
        "U=/etc/systemd/system\n", f"U={units.as_posix()}\n"
    )
    return subprocess.run(
        [shutil.which("sh") or "sh", "-c", script],
        capture_output=True,
        check=False,
        env={**os.environ, **env},
    )


def rendered_units(target: Path, files: dict[str, str]) -> None:
    folder = target / "backups" / "systemd"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")


def systemctl_calls(log: Path) -> list[str]:
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    log.unlink(missing_ok=True)
    return calls


@needs_shell
def test_the_timers_step_installs_enables_and_starts_the_units_once(tmp_path: Path) -> None:
    units, log, env = timers_env(tmp_path)
    target = tmp_path / "edge"
    unit = "ayeops-edge-backup-acme-db"
    rendered_units(target, {f"{unit}.service": "[Service]\n", f"{unit}.timer": TIMER})
    done = run_timers(target, units, env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.decode().splitlines() == [
        f"changed {unit}.service",
        f"changed {unit}.timer",
    ]
    assert (units / f"{unit}.timer").read_text(encoding="utf-8") == TIMER
    assert sorted(path.name for path in units.iterdir()) == [f"{unit}.service", f"{unit}.timer"]
    assert systemctl_calls(log) == [
        "daemon-reload",
        f"--quiet enable {unit}.timer",
        f"restart {unit}.timer",
    ]
    again = run_timers(target, units, env)
    assert (again.returncode, again.stdout) == (0, b"")
    assert systemctl_calls(log) == [f"--quiet enable {unit}.timer", f"start {unit}.timer"]
    rendered_units(target, {f"{unit}.service": "[Service]\n", f"{unit}.timer": TIMER + "#\n"})
    changed = run_timers(target, units, env)
    assert changed.stdout.decode().splitlines() == [f"changed {unit}.timer"]
    assert systemctl_calls(log) == [
        "daemon-reload",
        f"--quiet enable {unit}.timer",
        f"restart {unit}.timer",
    ]


@needs_shell
def test_the_timers_step_removes_the_units_of_its_host_that_left_the_render(
    tmp_path: Path,
) -> None:
    units, log, env = timers_env(tmp_path)
    target = tmp_path / "edge"
    for name in ("ayeops-edge-backup-old.timer", "ayeops-edge-backup-old.service"):
        (units / name).write_text("x\n", encoding="utf-8")
    for name in ("ayeops-central-backup-db.timer", "ssh.service", "ayeops-edge-other.timer"):
        (units / name).write_text("keep\n", encoding="utf-8")
    target.mkdir()
    done = run_timers(target, units, env)
    assert done.returncode == 0, done.stderr
    assert sorted(done.stdout.decode().splitlines()) == [
        "removed ayeops-edge-backup-old.service",
        "removed ayeops-edge-backup-old.timer",
    ]
    assert sorted(path.name for path in units.iterdir()) == [
        "ayeops-central-backup-db.timer",
        "ayeops-edge-other.timer",
        "ssh.service",
    ]
    assert systemctl_calls(log) == [
        "--quiet disable --now ayeops-edge-backup-old.timer",
        "daemon-reload",
    ]
    nothing = run_timers(target, units, env)
    assert (nothing.returncode, nothing.stdout) == (0, b"")
    assert systemctl_calls(log) == []


@needs_shell
@pytest.mark.parametrize(
    "name",
    [
        "ssh.service",
        "ayeops-central-backup-db.timer",
        "ayeops-edge-backup-db.path",
        "ayeops-edge-backup-db.timer.d",
        "ayeops-edge-backup-a b.timer",
    ],
)
def test_the_timers_step_refuses_any_file_but_a_backup_unit_of_its_host(
    tmp_path: Path, name: str
) -> None:
    units, log, env = timers_env(tmp_path)
    target = tmp_path / "edge"
    rendered_units(target, {"ayeops-edge-backup-db.timer": TIMER, name: "[Service]\n"})
    done = run_timers(target, units, env)
    assert done.returncode == 1
    assert done.stderr.startswith(b"refused: ")
    assert list(units.iterdir()) == []
    assert systemctl_calls(log) == []


@needs_shell
def test_the_timers_step_refuses_a_directory_in_place_of_a_unit(tmp_path: Path) -> None:
    units, _, env = timers_env(tmp_path)
    target = tmp_path / "edge"
    rendered_units(target, {"ayeops-edge-backup-db.timer": TIMER})
    (target / "backups" / "systemd" / "ayeops-edge-backup-db.service").mkdir()
    done = run_timers(target, units, env)
    assert done.returncode == 1
    assert b"is not a regular file" in done.stderr
    assert list(units.iterdir()) == []


@needs_shell
def test_the_timers_step_needs_systemctl(tmp_path: Path) -> None:
    units = tmp_path / "units"
    units.mkdir()
    target = tmp_path / "edge"
    rendered_units(target, {"ayeops-edge-backup-db.timer": TIMER})
    empty = tmp_path / "empty"
    empty.mkdir()
    done = run_timers(target, units, {"PATH": empty.as_posix()})
    assert done.returncode == 1
    assert b"systemctl is missing" in done.stderr
    assert list(units.iterdir()) == []


def test_the_timers_step_names_the_unit_directory_and_the_render_folder() -> None:
    script = hostside("timers.sh")
    assert "\nU=/etc/systemd/system\n" in script
    assert "\nS=$D/backups/systemd\n" in script
    assert "\nP=ayeops-$N-backup-\n" in script
    assert timers_script("/opt/ayeops/edge").startswith("set -- /opt/ayeops/edge\nset -eu\n")


def test_parse_pull_reads_the_staged_mark_and_the_failed_services() -> None:
    out = "staged\nfailed vmagent\nfailed \nfailed loki\nstaged later\nnoise\n"
    assert parse_pull(out) == (True, ["vmagent", "loki"])
    assert parse_pull("failed a\n") == (False, ["a"])
    assert parse_pull("staged later\nstaged:\n") == (False, [])
    assert parse_pull("") == (False, [])
    assert STAGED == "staged"


def test_deploy_pulls_on_the_staged_compose_before_it_swaps() -> None:
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", runner=runner, helper=True) == 0
    steps = [argv[-1].split()[-1] for argv, _ in runner.calls]
    assert steps == ["rules", "pull", "swap", "up", "ps", "record"]
    assert runner.calls[1][1] == (RENDERED / "central" / "compose.yaml").read_bytes()
    blob = runner.calls[2][1]
    assert blob is not None
    assert blob.startswith(GZIP)


def central_image(service: str) -> str:
    compose = yaml.safe_load((RENDERED / "central" / "compose.yaml").read_text("utf-8"))
    return str(compose["services"][service]["image"])


def test_a_failed_pull_stops_before_the_swap_and_names_each_image(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pulled = Result(1, "staged\nfailed vmagent\nfailed ghost\n", "manifest unknown\n")
    runner = FakeSsh(Result(0), Result(0), pull=pulled)
    assert deploy(EXAMPLE, "central", runner=runner) == 1
    assert len(runner.calls) == 2
    assert "--policy missing" in runner.calls[1][0][-1]
    assert not any(stdin and stdin.startswith(GZIP) for _, stdin in runner.calls)
    assert capsys.readouterr().err.splitlines() == [
        "manifest unknown",
        f"central: image {central_image('vmagent')} of vmagent did not pull",
        "central: ghost did not pull",
        "central: images not pulled, the running stack is untouched",
    ]


def test_a_pull_that_times_out_stops_before_the_swap(capsys: pytest.CaptureFixture[str]) -> None:
    runner = FakeSsh(Result(0), Result(0), pull=Result(TIMED_OUT, "", "ssh timed out after 5s"))
    assert deploy(EXAMPLE, "edge", runner=runner, timeout=5, helper=True) == 1
    assert len(runner.calls) == 1
    assert capsys.readouterr().err.splitlines() == [
        "ssh timed out after 5s",
        "edge: pull timed out, the running stack is untouched",
    ]


@pytest.mark.parametrize(
    ("pulled", "hint"),
    [
        (Result(1, "", "sudo: a password is required"), True),
        (Result(64, "", "aye-host: usage: aye-host <dir> rules|swap|up|ps|diff"), True),
        (Result(1, "staged\n", "required variable AYE_X is missing a value"), False),
        (Result(255, "", "ssh: connect to host edge port 22: No route to host"), False),
    ],
)
def test_a_helper_without_the_pull_step_is_told_to_run_host_init_again(
    pulled: Result, hint: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    runner = FakeSsh(Result(0), Result(0), pull=pulled)
    assert deploy(EXAMPLE, "edge", runner=runner, helper=True) == 1
    assert len(runner.calls) == 1
    err = capsys.readouterr().err.splitlines()
    assert err[:2] == [pulled.err, "edge: images not pulled, the running stack is untouched"]
    assert (len(err) == 3) is hint
    if hint:
        assert err[2] == (
            f"edge: --helper needs the pull step of {HELPER}; "
            "run the aye host-init script of this host again if it predates the pull step"
        )


def test_without_the_helper_a_pull_that_never_staged_gets_no_host_init_hint(
    capsys: pytest.CaptureFixture[str],
) -> None:
    runner = FakeSsh(Result(0), Result(0), pull=Result(1, "", "mkdir: Permission denied"))
    assert deploy(EXAMPLE, "edge", runner=runner) == 1
    assert capsys.readouterr().err.splitlines() == [
        "mkdir: Permission denied",
        "edge: images not pulled, the running stack is untouched",
    ]


FAKE_COMPOSE = """#!/bin/sh
echo "$*" >> "$STATE/docker.log"
echo "${DOCKER_CONFIG:-none}" >> "$STATE/config.log"
if [ "$1" = login ]; then
  token=$(cat)
  printf '%s|' "$token" >> "$STATE/tokens"
  case " $* " in
    *" baduser "*) echo "Error response from daemon: unauthorized: wrong password" >&2; exit 1 ;;
    *" leaky "*) echo "denied for $token" >&2; exit 1 ;;
  esac
  echo '{"auths": {}}' > "$DOCKER_CONFIG/config.json"
  echo "Login Succeeded"
  exit 0
fi
prev=
for a in "$@"; do
  if [ "$prev" = -f ]; then cp "$a" "$STATE/seen.yaml"; fi
  prev=$a
done
case " $* " in
  *" config --services "*) echo good; echo bad; exit 0 ;;
  *" ps "*) cat "$STATE/ps.json" 2>/dev/null; exit 0 ;;
  *" pull "*) ;;
  *) exit 0 ;;
esac
if [ -f "$STATE/fail" ]; then
  case $prev in
    --ignore-buildable) echo "Error response from daemon: manifest unknown" >&2; exit 1 ;;
    bad) echo "no matching manifest for linux/arm64 in the manifest list entries" >&2; exit 1 ;;
  esac
fi
exit 0
"""
SHELL_TOOLS = ("sh", "tar", "cmp", "grep", "cat", "cp", "mkdir", "rm", "mv", "find", "dirname")


def compose_env(tmp_path: Path) -> tuple[dict[str, str], Path]:
    state = tmp_path / "state"
    bin_dir = tmp_path / "bin"
    state.mkdir()
    bin_dir.mkdir()
    for name, body in {"docker": FAKE_COMPOSE, **host_tools()}.items():
        (bin_dir / name).write_text(body, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    found = {str(Path(found).parent) for tool in SHELL_TOOLS if (found := shutil.which(tool))}
    names = ("docker", "docker.exe", "docker.cmd", "docker.bat")
    if os.name == "posix":
        for folder in sorted(found):
            for entry in Path(folder).iterdir():
                link = bin_dir / entry.name
                if entry.name not in names and not link.is_symlink() and not link.exists():
                    link.symlink_to(entry)
        return {**os.environ, "PATH": str(bin_dir), "STATE": state.as_posix()}, state
    assert not [name for folder in found for name in names if (Path(folder) / name).exists()]
    path = os.pathsep.join([str(bin_dir), *sorted(found)])
    return {**os.environ, "PATH": path, "STATE": state.as_posix()}, state


def sh_env(script: str, stdin: bytes, env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["sh", "-c", script], input=stdin, capture_output=True, check=False, env=env
    )


def local_runner(env: dict[str, str]) -> Any:
    def local(argv: list[str], stdin: bytes | None, timeout: float) -> Result:
        done = sh_env(argv[-1], stdin or b"", env)
        return Result(done.returncode, done.stdout.decode(), done.stderr.decode())

    return local


@needs_shell
def test_the_pull_runs_on_a_staged_copy_and_leaves_the_live_directory_alone(
    tmp_path: Path,
) -> None:
    env, state = compose_env(tmp_path)
    target = tmp_path / "central"
    target.mkdir()
    (target / "compose.yaml").write_text("old\n", encoding="utf-8", newline="\n")
    done = sh_env(pull_script(target.as_posix()), b"services: {}\n", env)
    assert done.returncode == 0, done.stderr
    assert done.stdout == b"staged\n"
    assert (state / "seen.yaml").read_bytes() == b"services: {}\n"
    staged = f"{target.as_posix()}/{STAGING}/compose.yaml"
    log = (state / "docker.log").read_text("utf-8").splitlines()
    assert log == [f"compose --project-directory {target.as_posix()} -f {staged} {PULL_FLAGS}"]
    assert (target / "compose.yaml").read_text("utf-8") == "old\n"
    assert sorted(path.name for path in target.iterdir()) == ["compose.yaml"]


@needs_shell
def test_a_failed_pull_names_the_services_that_did_not_pull_and_cleans_up(
    tmp_path: Path,
) -> None:
    env, state = compose_env(tmp_path)
    (state / "fail").write_text("", encoding="utf-8")
    target = tmp_path / "central"
    done = sh_env(pull_script(target.as_posix()), b"services: {}\n", env)
    assert done.returncode == 1
    assert done.stdout == b"staged\nfailed bad\n"
    assert b"manifest unknown" in done.stderr
    assert b"no matching manifest for linux/arm64" in done.stderr
    log = (state / "docker.log").read_text("utf-8").splitlines()
    assert [line.split(" -f ")[-1].split(" ", 1)[-1] for line in log] == [
        PULL_FLAGS,
        "config --services",
        f"{PULL_FLAGS} good",
        f"{PULL_FLAGS} bad",
    ]
    assert list(target.iterdir()) == []


@needs_shell
def test_a_deploy_whose_pull_fails_keeps_the_live_files_and_never_runs_up(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env, state = compose_env(tmp_path)
    target = tmp_path / "central"
    first = {"compose.yaml": "old\n", "kept.yml": "k\n"}
    assert sh_env(swap_script(target.as_posix()), tarball(first), env).returncode == 0
    before = {path.name: path.read_bytes() for path in target.iterdir() if path.is_file()}
    assert sorted(path.name for path in target.iterdir() if path.is_dir()) == [".aye-deploys"]
    (state / "fail").write_text("", encoding="utf-8")
    assert deploy(EXAMPLE, "central", directory=target.as_posix(), runner=local_runner(env)) == 1
    assert {path.name: path.read_bytes() for path in target.iterdir() if path.is_file()} == before
    assert list((target / ".aye-deploys").iterdir()) == []
    log = (state / "docker.log").read_text("utf-8").splitlines()
    assert log
    assert all(" pull " in line or line.endswith(" config --services") for line in log)
    err = capsys.readouterr().err.splitlines()
    assert err[-1] == "central: images not pulled, the running stack is untouched"


@needs_shell
def test_a_deploy_whose_pull_passes_swaps_then_starts_compose(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    env, state = compose_env(tmp_path)
    target = tmp_path / "central"
    compose = yaml.safe_load((RENDERED / "central" / "compose.yaml").read_text("utf-8"))
    rows = [{"Service": name, "State": "running"} for name in compose["services"]]
    (state / "ps.json").write_text(json.dumps(rows), encoding="utf-8")
    code = deploy(EXAMPLE, "central", directory=target.as_posix(), runner=local_runner(env))
    assert code == 0, capsys.readouterr().err
    log = (state / "docker.log").read_text("utf-8").splitlines()
    assert [line.split()[-1] for line in log] == ["--ignore-buildable", "--remove-orphans", "json"]
    assert (state / "seen.yaml").read_bytes() == (target / "compose.yaml").read_bytes()
    assert not (target / STAGING).exists()
    journal = (target / ".aye-deploys" / "ayeops_deploy.prom").read_text("utf-8").splitlines()
    assert journal[1] == "# TYPE ayeops_deploy_timestamp_seconds gauge"
    assert 'result="ok"' in journal[2]
    assert 'baseline="no"' in journal[2]


def connected(**hosts: Any) -> Manifest:
    data = example_data()
    for host, connect in hosts.items():
        data["hosts"][host]["connect"] = connect
    return manifest_from(data)


def test_a_host_without_connect_is_reached_by_its_name_as_the_ssh_user() -> None:
    assert connection(connected(), "central") == Connection(
        "central", False, False, "/opt/ayeops/central"
    )


def test_connect_gives_a_host_its_alias_mode_and_directory() -> None:
    manifest = connected(
        central={"ssh": "ops-central", "sudo": True, "dir": "/opt/ayeops/hub"},
        edge={"helper": True},
    )
    assert connection(manifest, "central") == Connection(
        "ops-central", True, False, "/opt/ayeops/hub"
    )
    assert connection(manifest, "edge") == Connection("edge", False, True, "/opt/ayeops/edge")


def test_flags_win_over_connect_and_a_mode_flag_replaces_the_whole_mode() -> None:
    manifest = connected(central={"ssh": "ops-central", "sudo": True, "dir": "/srv/a"})
    assert connection(manifest, "central", "other", directory="/srv/b") == Connection(
        "other", True, False, "/srv/b"
    )
    assert connection(manifest, "central", helper=True) == Connection(
        "ops-central", False, True, "/srv/a"
    )
    helped = connected(edge={"helper": True})
    assert connection(helped, "edge", sudo=True) == Connection(
        "edge", True, False, "/opt/ayeops/edge"
    )


def test_a_connect_of_the_wrong_shape_waits_for_the_check_instead_of_crashing() -> None:
    manifest = connected(central="ops-central")
    assert connection(manifest, "central") == Connection(
        "central", False, False, "/opt/ayeops/central"
    )
    data = example_data()
    data["hosts"]["central"] = None
    assert connection(manifest_from(data), "central", "a") == Connection(
        "a", False, False, "/opt/ayeops/central"
    )


def test_connect_false_flags_and_an_empty_connect_mean_a_plain_ssh_login() -> None:
    manifest = connected(central={"sudo": False, "helper": False}, edge={})
    assert connection(manifest, "central") == Connection(
        "central", False, False, "/opt/ayeops/central"
    )
    assert connection(manifest, "edge") == Connection("edge", False, False, "/opt/ayeops/edge")


@pytest.mark.parametrize(
    ("connect", "rule"),
    [
        ({"ssh": "-oProxyCommand=x"}, "schema"),
        ({"ssh": "two words"}, "schema"),
        ({"ssh": ""}, "schema"),
        ({"dir": "relative/dir"}, "schema"),
        ({"sudo": True, "helper": True}, "schema"),
        ({"sudo": "yes"}, "schema"),
        ({"port": 22}, "schema"),
    ],
)
def test_the_schema_refuses_a_bad_connect(connect: dict[str, Any], rule: str) -> None:
    findings = check_manifest(connected(central=connect), load_modules())
    assert any(f.rule == rule and f.path.startswith("hosts.central") for f in findings)


def test_the_schema_takes_a_good_connect_on_a_host_and_on_a_profile() -> None:
    manifest = connected(
        central={"ssh": "aye@10.8.0.1", "helper": True, "dir": "/opt/ayeops/central"},
        edge={"ssh": "ops-edge", "sudo": True, "helper": False},
    )
    assert check_manifest(manifest, load_modules()) == []
    data = example_data()
    data["profiles"] = {"fleet": {"connect": {"sudo": True}}}
    data["hosts"]["edge"]["profile"] = "fleet"
    data["hosts"]["edge"]["connect"] = {"ssh": "ops-edge"}
    merged = manifest_from(data)
    assert check_manifest(merged, load_modules()) == []
    assert connection(merged, "edge") == Connection("ops-edge", True, False, "/opt/ayeops/edge")


def loaded(monkeypatch: pytest.MonkeyPatch, manifest: Manifest) -> None:
    monkeypatch.setattr(deploy_module, "load_manifest", lambda path: manifest)


def test_deploy_uses_the_connect_of_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded(monkeypatch, connected(central={"ssh": "ops-central", "sudo": True}))
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", runner=runner) == 0
    assert {argv[1] for argv, _ in runner.calls} == {"ops-central"}
    assert all(argv[-1].startswith("sudo sh -c ") for argv, _ in runner.calls)


def test_deploy_with_connect_helper_runs_the_helper_and_checks_its_directory(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    loaded(monkeypatch, connected(central={"helper": True}))
    runner = FakeSsh(Result(0), Result(0, "detached\n"))
    assert deploy(EXAMPLE, "central", runner=runner) == 0
    assert runner.calls[0][0][-1] == f"sudo -n {HELPER} /opt/ayeops/central rules"
    loaded(monkeypatch, connected(central={"helper": True, "dir": "/srv/central"}))
    refused = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", runner=refused) == 2
    assert refused.calls == []
    assert capsys.readouterr().err.strip() == (
        "--helper deploys only to /opt/ayeops/<name>, not /srv/central"
    )


def test_a_fleet_reaches_each_host_by_its_own_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = connected(
        central={"ssh": "ops-central", "sudo": True}, edge={"ssh": "ops-edge", "helper": True}
    )
    loaded(monkeypatch, manifest)
    runner = FakeSsh(Result(0), Result(0))
    fleet(EXAMPLE, ["central", "edge"], runner=runner)
    aliases = [argv[1] for argv, _ in runner.calls]
    assert aliases[0] == "ops-central"
    assert aliases[-1] == "ops-edge"
    assert set(aliases) == {"ops-central", "ops-edge"}
    commands = {argv[1]: argv[-1] for argv, _ in runner.calls}
    assert commands["ops-edge"].startswith(f"sudo -n {HELPER} /opt/ayeops/edge ")


def test_a_fleet_refuses_a_connect_helper_outside_the_helper_root(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    loaded(monkeypatch, connected(edge={"helper": True, "dir": "/srv/edge"}))
    runner = FakeSsh(Result(0), Result(0))
    assert fleet(EXAMPLE, ["central", "edge"], runner=runner, dry_run=True) == 2
    assert runner.calls == []
    assert capsys.readouterr().err.strip() == (
        "--helper deploys only to /opt/ayeops/<name>, not /srv/edge"
    )


def test_a_fleet_takes_a_connect_dir_into_the_backup_timer_rule(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    loaded(monkeypatch, connected(edge={"dir": "/srv/edge"}))
    runner = FakeSsh(Result(0), Result(0))
    assert fleet(EXAMPLE, ["central", "edge"], runner=runner) == 2
    assert runner.calls == []
    assert "edge: its backup timers run the jobs from /opt/ayeops/edge" in capsys.readouterr().err


def namespace(**values: Any) -> argparse.Namespace:
    return argparse.Namespace(**{"all": False, "host": None, "manifest": EXAMPLE, **values})


def test_chosen_hosts_reads_all_the_named_hosts_or_the_only_host() -> None:
    assert chosen_hosts(namespace(all=True)) is None
    named = ["edge", "central"]
    assert chosen_hosts(namespace(host=named)) == named
    quickstart = EXAMPLE.parent / "quickstart.yaml"
    assert chosen_hosts(namespace(manifest=quickstart)) == ["local"]
    with pytest.raises(UsageError):
        chosen_hosts(namespace())


def test_the_cli_deploys_the_only_host_without_host(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[Any, ...]] = []

    def fake(*args: Any, **kwargs: Any) -> int:
        seen.append(args)
        return 0

    monkeypatch.setattr(deploy_module, "deploy", fake)
    quickstart = EXAMPLE.parent / "quickstart.yaml"
    assert main(["deploy", str(quickstart)]) == 0
    assert seen == [(quickstart, "local", None, False, None)]


def test_the_connection_flags_say_their_manifest_defaults() -> None:
    parser = argparse.ArgumentParser()
    add_connection(parser, "sudo text", "helper text")
    text = " ".join(parser.format_help().split())
    assert "default connect.ssh or the host name" in text
    assert "sudo text; default connect.sudo" in text
    assert "helper text; default connect.helper" in text
    assert "default connect.dir or /opt/ayeops/<host>" in text
    with pytest.raises(SystemExit):
        parser.parse_args(["--sudo", "--helper"])


def test_the_first_wave_is_the_canary_and_the_rest_are_numbered_from_one() -> None:
    assert [wave_name(index) for index in range(4)] == ["canary", "wave 1", "wave 2", "wave 3"]


def test_the_plan_names_each_wave_and_lists_its_hosts_with_commas() -> None:
    assert plan_text([["a"], ["b", "c"], ["d"]]) == "canary: a\nwave 1: b, c\nwave 2: d"
    assert plan_text([["only"]]) == "canary: only"
    assert plan_text([]) == ""


def test_the_summary_pads_every_host_to_the_longest_name_and_two_spaces() -> None:
    assert summary({"edge-01": "deployed", "c": "timed out"}) == (
        "HOST     RESULT\nedge-01  deployed\nc        timed out"
    )
    assert summary({"a": "failed", "bb": "skipped"}) == "HOST  RESULT\na     failed\nbb    skipped"
    assert summary({}) == "HOST  RESULT"


@pytest.mark.parametrize(("text", "value"), [("1", 1), ("2", 2), ("40", 40), (" 3 ", 3)])
def test_positive_reads_a_whole_number_from_one_up(text: str, value: int) -> None:
    assert positive(text) == value


@pytest.mark.parametrize("text", ["0", "-1", "two", "1.5", ""])
def test_positive_refuses_zero_a_negative_and_anything_but_a_whole_number(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError) as refused:
        positive(text)
    assert str(refused.value) == f"{text!r} is not a positive whole number"


@pytest.mark.parametrize(("text", "value"), [("0.5", 0.5), ("1", 1.0), ("1e-3", 0.001), ("90", 90)])
def test_seconds_reads_any_positive_finite_number(text: str, value: float) -> None:
    assert seconds(text) == value


@pytest.mark.parametrize("text", ["0", "-0.5", "soon", "inf", "-inf", "nan", ""])
def test_seconds_refuses_zero_a_negative_and_what_is_not_a_finite_number(text: str) -> None:
    with pytest.raises(argparse.ArgumentTypeError) as refused:
        seconds(text)
    assert str(refused.value) == f"{text!r} is not a positive number of seconds"


def test_rollout_takes_the_first_leaf_as_canary_then_leaves_then_central_hosts() -> None:
    hosts = ["central", "a", "b", "hub", "c"]
    assert rollout(hosts, {"central", "hub"}, False, 2) == [["a"], ["b", "c"], ["central", "hub"]]
    assert rollout(hosts, {"central", "hub"}, False, 1) == [
        ["a"],
        ["b"],
        ["c"],
        ["central"],
        ["hub"],
    ]
    assert rollout(hosts, {"central", "hub"}, False, 3) == [["a"], ["b", "c", "central"], ["hub"]]
    assert rollout(hosts, {"central", "hub"}, False, 4) == [["a"], ["b", "c", "central", "hub"]]
    assert rollout(["a", "b", "c"], set(), False, 1) == [["a"], ["b"], ["c"]]
    assert rollout(["a", "b", "c"], {"a"}, False, 2) == [["b"], ["c", "a"]]


def test_rollout_keeps_the_first_named_host_as_canary_even_when_it_is_central() -> None:
    hosts = ["central", "a", "b", "hub", "c"]
    assert rollout(hosts, {"central", "hub"}, True, 1) == [
        ["central"],
        ["a"],
        ["b"],
        ["c"],
        ["hub"],
    ]
    assert rollout(hosts, {"central", "hub"}, True, 2) == [["central"], ["a", "b"], ["c", "hub"]]
    assert rollout(["hub", "central", "a"], {"central", "hub"}, True, 5) == [
        ["hub"],
        ["a", "central"],
    ]


def test_rollout_of_central_hosts_only_or_of_one_host_starts_with_the_first() -> None:
    assert rollout(["x", "y"], {"x", "y"}, False, 5) == [["x"], ["y"]]
    assert rollout(["x", "y", "z"], {"x", "y", "z"}, False, 1) == [["x"], ["y"], ["z"]]
    assert rollout(["only"], set(), False, 3) == [["only"]]
    assert rollout(["only"], {"only"}, True, 1) == [["only"]]


@pytest.mark.parametrize(
    ("settings", "central"),
    [
        ({"grafana": {}}, True),
        ({"objectstore": {}}, True),
        ({"metrics": {"role": "server"}}, True),
        ({"logs": {"role": "server"}}, True),
        ({"metrics": {"role": "agent"}, "logs": {"role": "server"}}, True),
        ({"metrics": {"role": "agent"}, "logs": {"role": "agent"}}, False),
        ({"metrics": {}, "logs": None}, False),
        ({"metrics": None, "logs": {}}, False),
        ({"edge": {"role": "server"}, "sentinel": {}}, False),
        ({"metrics": {"mode": "server"}, "logs": {"role": "Server"}}, False),
        ({}, False),
    ],
)
def test_a_host_is_central_with_grafana_the_object_store_or_a_metrics_or_logs_server(
    settings: dict[str, Any], central: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[Any, ...]] = []

    def fake(*args: Any) -> dict[str, Any]:
        asked.append(args)
        return settings

    monkeypatch.setattr(deploy_module, "host_settings", fake)
    manifest, modules = manifest_from(example_data()), load_modules()
    assert is_central(manifest, "edge", modules) is central
    assert asked == [(manifest, "edge", modules)]


def test_the_example_has_a_central_host_and_a_leaf() -> None:
    manifest, modules = manifest_from(example_data()), load_modules()
    assert is_central(manifest, "central", modules) is True
    assert is_central(manifest, "edge", modules) is False


def recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, tuple[Any, ...], dict[str, Any]]]:
    seen: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def fake(name: str, code: int) -> Any:
        def call(*args: Any, **kwargs: Any) -> int:
            seen.append((name, args, kwargs))
            return code

        return call

    monkeypatch.setattr(deploy_module, "deploy", fake("deploy", 3))
    monkeypatch.setattr(deploy_module, "fleet", fake("fleet", 4))
    return seen


def test_the_cli_passes_every_option_of_several_hosts_to_the_fleet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = recorded(monkeypatch)
    argv = ["deploy", "m.yaml", "--host", "a", "--host", "b", "--sudo", "--dir", "/x"]
    argv += ["--build-time", "t", "--commit", "c", "--timeout", "60", "--parallel", "4"]
    argv += ["--health-timeout", "2.5"]
    assert main(argv) == 4
    options = {
        "time": "t",
        "commit": "c",
        "timeout": 60.0,
        "helper": False,
        "parallel": 4,
        "dry_run": False,
        "health": 2.5,
    }
    assert seen == [("fleet", (Path("m.yaml"), ["a", "b"], None, True, "/x"), options)]
    assert main(["deploy", "m.yaml", "--all", "--helper", "--ssh", "s", "--dry-run"]) == 4
    plain = {
        "time": None,
        "commit": None,
        "timeout": TIMEOUT,
        "helper": True,
        "parallel": 1,
        "dry_run": True,
        "health": 600,
    }
    assert seen[-1] == ("fleet", (Path("m.yaml"), None, "s", False, None), plain)


def test_the_cli_sends_only_one_host_without_a_dry_run_to_the_single_deploy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = recorded(monkeypatch)
    assert main(["deploy", "m.yaml", "--host", "h", "--parallel", "2"]) == 3
    defaults = {"time": None, "commit": None, "timeout": TIMEOUT, "helper": False, "health": 600}
    assert seen == [("deploy", (Path("m.yaml"), "h", None, False, None), defaults)]
    assert main(["deploy", "m.yaml", "--host", "h", "--dry-run"]) == 4
    assert seen[-1][0] == "fleet"
    assert seen[-1][1][1] == ["h"]
    assert seen[-1][2]["dry_run"] is True
    assert main(["deploy", "m.yaml", "--host", "a", "--host", "b"]) == 4
    assert seen[-1][0] == "fleet"
    assert main(["deploy", "m.yaml", "--all"]) == 4
    assert seen[-1][0] == "fleet"
    assert seen[-1][1][1] is None
    assert [name for name, _, _ in seen] == ["deploy", "fleet", "fleet", "fleet"]


def deploy_parser(monkeypatch: pytest.MonkeyPatch) -> tuple[argparse.ArgumentParser, Any]:
    monkeypatch.setenv("COLUMNS", "400")
    parser = argparse.ArgumentParser(prog="aye")
    commands = parser.add_subparsers(dest="command")
    add_parser(commands)
    return parser, commands.choices["deploy"]


def test_the_deploy_command_documents_every_option(monkeypatch: pytest.MonkeyPatch) -> None:
    parser, command = deploy_parser(monkeypatch)
    listed = " ".join(parser.format_help().split())
    assert (
        " deploy render hosts, swap their files atomically over ssh, docker compose up,"
        " canary first options: "
    ) in listed
    text = " ".join(command.format_help().split())
    documented = (
        "--host HOST a host to deploy, repeat for several; the first is canary;"
        " default the only host of the manifest",
        "--all every host of the manifest",
        "--ssh SSH ssh destination of a single host, default connect.ssh or the host name",
        "--sudo run the remote side under sudo sh; default connect.sudo",
        f"--helper run each step through {HELPER} on a host prepared by aye host-init;"
        " default connect.helper",
        "--dir DIR remote directory, default connect.dir or /opt/ayeops/<host>",
        "--build-time BUILD_TIME footer build time, default now or SOURCE_DATE_EPOCH",
        "--commit COMMIT footer manifest commit, default git rev-parse",
        "--timeout TIMEOUT seconds each ssh call may take, default 1800",
        "--health-timeout HEALTH_TIMEOUT seconds the containers of a host may take to leave the"
        " health state starting, default 600",
        "--parallel PARALLEL hosts deployed at once after the canary, default 1",
        "--dry-run print the canary and the waves, connect to nothing",
    )
    assert text.endswith(" -h, --help show this help message and exit " + " ".join(documented))


def test_the_deploy_command_parses_its_options_and_their_defaults(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    parser, _ = deploy_parser(monkeypatch)
    assert vars(parser.parse_args(["deploy"])) == {
        "command": "deploy",
        "manifest": None,
        "host": None,
        "all": False,
        "ssh": None,
        "sudo": False,
        "helper": False,
        "dir": None,
        "build_time": None,
        "commit": None,
        "timeout": 1800,
        "health_timeout": 600,
        "parallel": 1,
        "dry_run": False,
    }
    argv = ["deploy", "m.yaml", "--host", "a", "--host", "b", "--ssh", "s", "--helper"]
    argv += ["--dir", "/d", "--build-time", "t", "--commit", "c", "--timeout", "2.5"]
    argv += ["--health-timeout", "4.5"]
    argv += ["--parallel", "3", "--dry-run"]
    assert vars(parser.parse_args(argv)) == {
        "command": "deploy",
        "manifest": Path("m.yaml"),
        "host": ["a", "b"],
        "all": False,
        "ssh": "s",
        "sudo": False,
        "helper": True,
        "dir": "/d",
        "build_time": "t",
        "commit": "c",
        "timeout": 2.5,
        "health_timeout": 4.5,
        "parallel": 3,
        "dry_run": True,
    }
    assert parser.parse_args(["deploy", "--all"]).all is True
    assert parser.parse_args(["deploy", "--all"]).host is None
    for bad in (
        ["--all", "--host", "a"],
        ["--parallel", "0"],
        ["--timeout", "0"],
        ["--health-timeout", "0"],
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(["deploy", *bad])
    err = capsys.readouterr().err
    assert "argument --host: not allowed with argument --all" in err
    assert "argument --parallel: '0' is not a positive whole number" in err
    assert "argument --timeout: '0' is not a positive number of seconds" in err


class Scripted:
    def __init__(self, **results: Result) -> None:
        self.results = results
        self.calls: list[tuple[list[str], bytes | None, float]] = []

    def __call__(self, argv: list[str], stdin: bytes | None, timeout: float) -> Result:
        self.calls.append((argv, stdin, timeout))
        return self.results.get(argv[-1], Result(0))


NAMED = {step: step for step in STEPS}
WEB = "services:\n  web:\n    image: x\n"
UNIT = "backups/systemd/ayeops-box-backup-db"
WEB_UP = Result(0, json.dumps([{"Service": "web", "State": "running", "Health": "healthy"}]))
WEB_TABLE = "SERVICE  STATE    HEALTH   CONFIG CHANGED\nweb      running  healthy\n"
TIMERS_HINT = (
    f"box: --helper needs the timers step of {HELPER}; "
    "run the aye host-init script of this host again if it predates backup timers\n"
)
PULL_HINT = (
    f"box: --helper needs the pull step of {HELPER}; "
    "run the aye host-init script of this host again if it predates the pull step\n"
)


def test_finish_swaps_starts_installs_timers_lists_and_reports_to_its_own_streams() -> None:
    files = {"compose.yaml": WEB, f"{UNIT}.timer": "t", f"{UNIT}.service": "s"}
    runner = Scripted(
        swap=Result(0, "changed compose.yaml\nremoved old.yml\n"),
        timers=Result(0, "changed a.timer\nremoved b.timer\nremoved b.service\n"),
        ps=WEB_UP,
    )
    out, err = io.StringIO(), io.StringIO()
    assert finish(files, "box", "/srv/x", NAMED, runner, 9.5, out, err) == 0
    assert runner.calls == [
        (["ssh", "box", "swap"], tarball(files), 9.5),
        (["ssh", "box", "up"], None, 9.5),
        (["ssh", "box", "timers"], None, 9.5),
        (["ssh", "box", "ps"], None, 9.5),
    ]
    assert out.getvalue() == (
        "box:/srv/x: 1 file(s) changed, 1 removed\n"
        "box: 1 backup timer(s), 1 unit file(s) changed, 2 removed\n"
        f"{WEB_TABLE}"
    )
    assert err.getvalue() == ""


@pytest.mark.parametrize(
    ("results", "code", "calls", "out", "err"),
    [
        (
            {"swap": Result(TIMED_OUT, "changed a\n", " late \n")},
            1,
            1,
            "",
            "late\nbox: swap timed out, docker compose did not run, deploy again to finish\n",
        ),
        (
            {"swap": Result(3, "changed a\n", " bad \n")},
            1,
            1,
            "",
            "bad\nbox: files not swapped, the running stack is untouched\n",
        ),
        (
            {"swap": Result(0, "changed a\nchanged b\n"), "up": Result(1, "", " boom \n")},
            1,
            2,
            "box:/srv/x: 2 file(s) changed, 0 removed\n",
            "boom\nbox: docker compose up failed\n",
        ),
        (
            {"ps": Result(1, "", " no ps \n")},
            1,
            3,
            "box:/srv/x: 0 file(s) changed, 0 removed\n",
            "no ps\n",
        ),
        (
            {"ps": Result(0, "")},
            1,
            3,
            "box:/srv/x: 0 file(s) changed, 0 removed\nSERVICE  STATE  HEALTH  CONFIG CHANGED\n",
            "web: declared but has no container\n",
        ),
        (
            {"ps": Result(0, json.dumps([{"Service": "web", "State": "exited"}]))},
            1,
            3,
            "box:/srv/x: 0 file(s) changed, 0 removed\n"
            "SERVICE  STATE   HEALTH  CONFIG CHANGED\nweb      exited\n",
            "",
        ),
        (
            {"ps": WEB_UP},
            0,
            3,
            f"box:/srv/x: 0 file(s) changed, 0 removed\n{WEB_TABLE}",
            "",
        ),
    ],
)
def test_finish_stops_at_the_first_failed_step_and_says_which_on_its_error_stream(
    results: dict[str, Result], code: int, calls: int, out: str, err: str
) -> None:
    runner = Scripted(**results)
    said, failed = io.StringIO(), io.StringIO()
    assert finish({"compose.yaml": WEB}, "box", "/srv/x", NAMED, runner, 5, said, failed) == code
    assert [argv[-1] for argv, _, _ in runner.calls] == ["swap", "up", "ps"][:calls]
    assert said.getvalue() == out
    assert failed.getvalue() == err


def test_finish_fails_when_the_timers_step_fails_though_every_container_runs() -> None:
    files = {"compose.yaml": WEB, f"{UNIT}.timer": "t"}
    runner = Scripted(timers=Result(1, "", "refused\n"), ps=WEB_UP)
    out, err = io.StringIO(), io.StringIO()
    assert finish(files, "box", "/srv/x", NAMED, runner, 5, out, err) == 1
    assert [argv[-1] for argv, _, _ in runner.calls] == ["swap", "up", "timers", "ps"]
    assert out.getvalue() == f"box:/srv/x: 0 file(s) changed, 0 removed\n{WEB_TABLE}"
    assert err.getvalue() == "refused\nbox: backup timers not installed\n"


def test_finish_runs_the_timers_step_for_units_the_swap_removed_or_found_installed() -> None:
    gone = Scripted(swap=Result(0, f"removed {UNIT}.timer\n"), ps=WEB_UP)
    out, err = io.StringIO(), io.StringIO()
    assert finish({"compose.yaml": WEB}, "box", "/srv/x", NAMED, gone, 5, out, err) == 0
    assert [argv[-1] for argv, _, _ in gone.calls] == ["swap", "up", "timers", "ps"]
    left = Scripted(swap=Result(0, "installed ayeops-box-backup-db.timer\n"), ps=WEB_UP)
    assert finish({"compose.yaml": WEB}, "box", "/srv/x", NAMED, left, 5, out, err) == 0
    assert [argv[-1] for argv, _, _ in left.calls] == ["swap", "up", "timers", "ps"]
    assert err.getvalue() == ""


@pytest.mark.parametrize(
    ("files", "removed", "installed"),
    [
        ([f"{UNIT}.timer"], [], []),
        ([], [f"{UNIT}.service"], []),
        ([], [], ["ayeops-box-backup-db.timer"]),
    ],
)
def test_the_timers_step_runs_for_a_rendered_a_removed_or_an_installed_unit(
    files: list[str], removed: list[str], installed: list[str]
) -> None:
    runner = Scripted(timers=Result(0, "changed x\nchanged y\nremoved z\n"))
    out, err = io.StringIO(), io.StringIO()
    rendered = dict.fromkeys(["compose.yaml", *files], "")
    done = install_timers(rendered, removed, installed, "box", NAMED, runner, 7, out, err)
    assert done is True
    assert runner.calls == [(["ssh", "box", "timers"], None, 7)]
    timers = len(files)
    assert out.getvalue() == f"box: {timers} backup timer(s), 2 unit file(s) changed, 1 removed\n"
    assert err.getvalue() == ""


def test_the_timers_step_is_skipped_without_units_and_counts_only_timer_units() -> None:
    out, err = io.StringIO(), io.StringIO()
    idle = Scripted()
    files = {"compose.yaml": "", "backups/jobs/db.sh": "", "other/systemd/x.timer": ""}
    assert install_timers(files, ["old.yml"], [], "box", NAMED, idle, 7, out, err) is True
    assert idle.calls == []
    assert out.getvalue() == ""
    units = {f"{UNIT}.timer": "", f"{UNIT}.service": "", f"{UNIT}-2.timer": "", "a.timer": ""}
    assert install_timers(units, [], [], "box", NAMED, Scripted(), 7, out, err) is True
    assert out.getvalue() == "box: 2 backup timer(s), 0 unit file(s) changed, 0 removed\n"
    assert err.getvalue() == ""


@pytest.mark.parametrize(
    ("step", "code", "hint"),
    [
        (f"sudo -n {HELPER} /opt/ayeops/box timers", 64, TIMERS_HINT),
        (f"sudo -n {HELPER} /opt/ayeops/box timers", 1, TIMERS_HINT),
        (f"sudo -n {HELPER} /opt/ayeops/box timers", TIMED_OUT, ""),
        (f"sudo sh -c 'sudo -n {HELPER} x'", 64, ""),
        ("timers", 64, ""),
    ],
)
def test_a_failed_timers_step_hints_at_host_init_only_for_a_helper_that_did_not_time_out(
    step: str, code: int, hint: str
) -> None:
    runner = Scripted(**{step: Result(code, "changed x\n", " refused \n")})
    out, err = io.StringIO(), io.StringIO()
    files = {f"{UNIT}.timer": ""}
    steps = {**NAMED, "timers": step}
    assert install_timers(files, [], [], "box", steps, runner, 7, out, err) is False
    assert runner.calls == [(["ssh", "box", step], None, 7)]
    assert out.getvalue() == ""
    assert err.getvalue() == f"refused\nbox: backup timers not installed\n{hint}"


def test_prepare_pulls_on_the_rendered_compose_and_reads_rules_only_when_rendered() -> None:
    runner = Scripted()
    out, err = io.StringIO(), io.StringIO()
    assert prepare({"compose.yaml": WEB}, "box", NAMED, runner, 8, out, err) is True
    assert runner.calls == [(["ssh", "box", "pull"], WEB.encode(), 8)]
    assert out.getvalue() == err.getvalue() == ""
    unreadable = Scripted(rules=Result(1, "", " no access \n"))
    files = {"compose.yaml": WEB, RULES: "apiVersion: 1\ngroups: []\n"}
    assert prepare(files, "box", NAMED, unreadable, 8, out, err) is False
    assert unreadable.calls == [(["ssh", "box", "rules"], None, 8)]
    assert out.getvalue() == ""
    assert err.getvalue() == (
        "no access\nbox: live alert rules unreadable, the running stack is untouched\n"
    )


def test_prepare_tells_of_a_retired_rule_on_its_output_stream() -> None:
    live = "groups:\n  - rules:\n      - uid: kept\n      - uid: gone-rule\n"
    runner = Scripted(rules=Result(0, live))
    out, err = io.StringIO(), io.StringIO()
    files = {"compose.yaml": WEB, RULES: "groups:\n  - rules:\n      - uid: kept\n"}
    assert prepare(files, "box", NAMED, runner, 8, out, err) is True
    assert [argv[-1] for argv, _, _ in runner.calls] == ["rules", "pull"]
    assert out.getvalue() == (
        "box: alert rule gone-rule left the manifest, Grafana deletes it on start\n"
    )
    assert err.getvalue() == ""
    assert yaml.safe_load(files[RULES])["deleteRules"] == [{"orgId": 1, "uid": "gone-rule"}]


def test_prepare_and_ship_hint_at_host_init_only_when_told_the_helper_is_in_use() -> None:
    untouched = "box: images not pulled, the running stack is untouched\n"
    for helper, hint in ((None, ""), (False, ""), (True, PULL_HINT)):
        mode = () if helper is None else (helper,)
        runner = Scripted(pull=Result(1, "", " denied \n"))
        out, err = io.StringIO(), io.StringIO()
        assert prepare({"compose.yaml": WEB}, "box", NAMED, runner, 8, out, err, *mode) is False
        assert err.getvalue() == f"denied\n{untouched}{hint}"
        shipped = Scripted(pull=Result(1, "", " denied \n"))
        out, err = io.StringIO(), io.StringIO()
        assert ship({"compose.yaml": WEB}, "box", "/srv/x", NAMED, shipped, 8, out, err, *mode) == 1
        assert [argv[-1] for argv, _, _ in shipped.calls] == ["pull"]
        assert out.getvalue() == ""
        assert err.getvalue() == f"denied\n{untouched}{hint}"


def test_ship_pulls_then_finishes_with_the_same_host_directory_timeout_and_streams() -> None:
    runner = Scripted(ps=WEB_UP)
    out, err = io.StringIO(), io.StringIO()
    files = {"compose.yaml": WEB}
    assert ship(files, "box", "/srv/x", NAMED, runner, 8, out, err) == 0
    assert runner.calls == [
        (["ssh", "box", "pull"], WEB.encode(), 8),
        (["ssh", "box", "swap"], tarball(files), 8),
        (["ssh", "box", "up"], None, 8),
        (["ssh", "box", "ps"], None, 8),
    ]
    assert out.getvalue() == f"box:/srv/x: 0 file(s) changed, 0 removed\n{WEB_TABLE}"
    assert err.getvalue() == ""
    down = Scripted(ps=Result(0, json.dumps([{"Service": "web", "State": "exited"}])))
    assert ship(files, "box", "/srv/x", NAMED, down, 8, out, err) == 1


def test_deploy_stamps_the_render_with_the_given_build_time_and_commit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[tuple[Any, ...]] = []
    rendered: list[Stamp | None] = []

    def stamp(*args: Any) -> Stamp:
        asked.append(args)
        return EXAMPLE_STAMP

    def render(manifest: Manifest, modules: Any, given: Stamp | None = None) -> dict[str, str]:
        rendered.append(given)
        return render_once(manifest, modules, given)

    monkeypatch.setattr(deploy_module, "current_stamp", stamp)
    monkeypatch.setattr(deploy_module, "render_tree", render)
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", runner=runner, time="T", commit="C") == 0
    assert asked == [(EXAMPLE, "T", "C")]
    assert rendered == [EXAMPLE_STAMP]
    assert runner.calls[1][1] == (RENDERED / "central" / "compose.yaml").read_bytes()


def test_deploy_records_the_stamp_and_who_ran_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AYE_DEPLOY_BY", "ci on main")
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", runner=runner, time="T 1", commit="abc1234+") == 0
    sent = (runner.calls[-1][1] or b"").decode().splitlines()
    assert sent[:4] == ["result ok", "commit abc1234+", "build_time T 1", "by ci on main"]


def test_a_fleet_records_each_host_with_the_stamp(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AYE_DEPLOY_BY", "ops")
    runner = FakeSsh(Result(0), Result(0), ps=edge_ps())
    assert fleet(EXAMPLE, ["edge"], runner=runner, time="T", commit="c1") == 0
    sent = (runner.calls[-1][1] or b"").decode().splitlines()
    assert sent[:4] == ["result ok", "commit c1", "build_time T", "by ops"]
    assert "edge: deploy recorded: 1 service(s) changed (grafana), 0 removed" in (
        capsys.readouterr().out.splitlines()
    )


def test_deployer_takes_aye_deploy_by_then_the_login(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(getpass, "getuser", lambda: "mykola")
    assert deployer({"AYE_DEPLOY_BY": " release bot "}) == "release bot"
    assert deployer({"AYE_DEPLOY_BY": "  "}) == "mykola"
    assert deployer({}) == "mykola"

    def nobody() -> str:
        raise OSError("no user")

    monkeypatch.setattr(getpass, "getuser", nobody)
    assert deployer({}) == ""

    def unknown() -> str:
        raise KeyError("uid")

    monkeypatch.setattr(getpass, "getuser", unknown)
    assert deployer({}) == ""


def test_service_sums_hash_each_compose_definition_with_its_keys_sorted() -> None:
    when = datetime.date(2026, 1, 2)
    compose = {"services": {"web": {"image": "x", "labels": {"b": 1, "a": when}}, "db": {}}}
    web = '{"image": "x", "labels": {"a": "2026-01-02", "b": 1}}'
    assert service_sums(compose) == {
        "web": hashlib.sha256(web.encode()).hexdigest()[:12],
        "db": hashlib.sha256(b"{}").hexdigest()[:12],
    }
    assert service_sums({"services": None}) == {}
    assert service_sums({}) == {}


def test_record_input_is_one_line_per_field_service_and_touched_service() -> None:
    note = Note("abc\n1", "2026-01-01 00:00 UTC", "ci\tbot ")
    compose = {"services": {"web": {"image": "x"}, "db": {}}}
    sums = service_sums(compose)
    assert (
        record_input(note, "ok", compose, ["web", "api"], 63)
        == (
            "result ok\ncommit abc 1\nbuild_time 2026-01-01 00:00 UTC\nby ci bot\nago 63\n"
            f"service db {sums['db']}\nservice web {sums['web']}\n"
            "touched api\ntouched web\n"
        ).encode()
    )
    assert one_line(" a \n b\r\nc ") == "a b c"


def test_parse_record_reads_the_baseline_and_the_service_lists() -> None:
    out = "recorded 5\nbaseline yes\nchanged a,b\nremoved c\nchanged z\n"
    assert parse_record(out) == (True, ["a", "b"], ["c"])
    assert parse_record("recorded 5\nbaseline no\nchanged \nremoved \n") == (False, [], [])
    assert parse_record("recorded 5\n") == (False, [], [])
    assert parse_record("recorded 5 at noon\nbaseline yes\nchanged a\n") == (True, ["a"], [])
    assert parse_record("baseline yes\nchanged a\n") is None
    assert parse_record("") is None
    assert names(",a,,b,") == ["a", "b"]


def test_record_text_says_what_the_deploy_changed() -> None:
    assert record_text(False, ["x"], []) == (
        "deploy recorded, the first on this host: the services it changed are not known"
    )
    assert record_text(True, [], []) == "deploy recorded: 0 service(s) changed, 0 removed"
    assert record_text(True, ["a", "b"], ["c"]) == (
        "deploy recorded: 2 service(s) changed (a, b), 1 removed (c)"
    )
    assert record_text(True, ["a"], ["c", "d"]) == (
        "deploy recorded: 1 service(s) changed (a), 2 removed (c, d)"
    )


RECORD_HINT = (
    f"box: --helper needs the record step of {HELPER}; "
    "run the aye host-init script of this host again if it predates the record step\n"
)
NOT_RECORDED = "box: deploy not recorded on the host; the deploy itself is not affected\n"
HELPER_STEPS = remote_steps("/opt/ayeops/box", False, True)


@pytest.mark.parametrize(
    ("steps", "answer", "recorded", "out", "err"),
    [
        (
            NAMED,
            Result(0, RECORD_OUT),
            True,
            "box: deploy recorded: 1 service(s) changed (grafana), 0 removed\n",
            "",
        ),
        (NAMED, Result(1, "recorded 1\n", " refused \n"), False, "", f"refused\n{NOT_RECORDED}"),
        (NAMED, Result(0, "nothing\n"), False, "", NOT_RECORDED),
        (HELPER_STEPS, Result(64, "", "usage"), False, "", f"usage\n{NOT_RECORDED}{RECORD_HINT}"),
        (HELPER_STEPS, Result(TIMED_OUT, "", "late"), False, "", f"late\n{NOT_RECORDED}"),
    ],
)
def test_record_sends_the_record_and_never_fails_the_deploy(
    steps: dict[str, str], answer: Result, recorded: bool, out: str, err: str
) -> None:
    note = Note("c", "t", "me")
    compose = {"services": {"web": {"image": "x"}}}
    runner = Scripted(**{steps["record"]: answer})
    streams = io.StringIO(), io.StringIO()
    assert record(note, "ok", compose, ["web"], 7, "box", steps, runner, 7, *streams) is recorded
    assert runner.calls == [
        (["ssh", "box", steps["record"]], record_input(note, "ok", compose, ["web"], 7), 7)
    ]
    assert (streams[0].getvalue(), streams[1].getvalue()) == (out, err)


@pytest.mark.parametrize(
    ("results", "code", "result"),
    [
        ({"ps": WEB_UP}, 0, "ok"),
        ({"ps": Result(0, json.dumps([{"Service": "web", "State": "exited"}]))}, 1, "unhealthy"),
        ({"ps": Result(0, "[]")}, 1, "unhealthy"),
        ({"up": Result(1, "", "boom")}, 1, "up-failed"),
        ({"ps": Result(1, "", "no ps")}, 1, "ps-failed"),
    ],
)
def test_finish_with_a_note_records_the_result_after_the_swap(
    results: dict[str, Result], code: int, result: str, naps: list[float]
) -> None:
    files = {"compose.yaml": "services:\n  web:\n    image: x\n    volumes: [./web:/w]\n"}
    files["web/a.conf"] = "a"
    runner = Scripted(
        swap=Result(0, "changed web/a.conf\n"), record=Result(0, RECORD_OUT), **results
    )
    note = Note("c", "t", "me")
    out, err = io.StringIO(), io.StringIO()
    assert finish(files, "box", "/srv/x", NAMED, runner, 3, out, err, note) == code
    argv, stdin, limit = runner.calls[-1]
    assert argv == ["ssh", "box", "record"]
    assert limit == 3
    compose = yaml.safe_load(files["compose.yaml"])
    assert stdin == record_input(note, result, compose, ["web"], 0)
    assert out.getvalue().endswith(
        "box: deploy recorded: 1 service(s) changed (grafana), 0 removed\n"
    )


def test_finish_tells_of_a_record_it_could_not_make_on_its_error_stream() -> None:
    runner = Scripted(ps=WEB_UP, record=Result(1, "", " full \n"))
    out, err = io.StringIO(), io.StringIO()
    note = Note("c", "t", "me")
    assert finish({"compose.yaml": WEB}, "box", "/srv/x", NAMED, runner, 3, out, err, note) == 0
    assert out.getvalue() == f"box:/srv/x: 0 file(s) changed, 0 removed\n{WEB_TABLE}"
    assert err.getvalue() == f"full\n{NOT_RECORDED}"


def test_finish_records_nothing_when_the_swap_fails() -> None:
    runner = Scripted(swap=Result(2, "", "tar"))
    out, err = io.StringIO(), io.StringIO()
    note = Note("", "", "")
    assert finish({"compose.yaml": WEB}, "box", "/x", NAMED, runner, 3, out, err, note) == 1
    assert [argv[-1] for argv, _, _ in runner.calls] == ["swap"]


def test_the_record_step_runs_record_sh_in_the_target() -> None:
    script = record_script("/opt/ayeops/edge")
    assert script == f"set -- /opt/ayeops/edge\n{hostside('record.sh')}"
    assert remote_steps("/opt/ayeops/edge", True, False)["record"] == remote(script, True)
    assert remote_steps("/opt/ayeops/edge", False, True)["record"] == (
        f"sudo -n {HELPER} /opt/ayeops/edge record"
    )
    assert STEPS[-1] == "record"


def run_record(target: Path, stdin: str) -> subprocess.CompletedProcess[bytes]:
    return sh(record_script(target.as_posix()), stdin.encode())


def journal(target: Path) -> list[str]:
    return (target / ".aye-deploys" / "ayeops_deploy.prom").read_text("utf-8").splitlines()


SAMPLE = re.compile(
    r'^ayeops_deploy_timestamp_seconds\{at="(\d+)",baseline="(yes|no)",build_time="([^"]*)",'
    r'by="([^"]*)",changed="([^"]*)",commit="([^"]*)",removed="([^"]*)",result="([^"]*)"\} (\d+)$'
)


@needs_shell
def test_record_sh_keeps_a_textfile_of_the_deploys_and_the_service_sums(tmp_path: Path) -> None:
    target = tmp_path / "edge"
    first = run_record(
        target,
        'result ok\ncommit ab1+\nbuild_time 2026-01-01 00:00 UTC\nby a "b"\\c\n'
        "service db 0123456789ab\nservice web aaaaaaaaaaaa\nservice bad name\n"
        "service x$y 000000000000\ntouched web\nnoise here\n",
    )
    assert first.returncode == 0, first.stderr
    lines = first.stdout.decode().splitlines()
    assert lines[1:] == ["baseline no", "changed ", "removed "]
    assert re.fullmatch(r"recorded \d+", lines[0])
    text = journal(target)
    assert text[:2] == [
        "# HELP ayeops_deploy_timestamp_seconds Unix time of each aye deploy of this host,"
        " newest last.",
        "# TYPE ayeops_deploy_timestamp_seconds gauge",
    ]
    found = SAMPLE.match(text[2])
    assert found is not None
    at, *labels, value = found.groups()
    assert at == value == lines[0].split()[1]
    assert labels == ["no", "2026-01-01 00:00 UTC", "a bc", "", "ab1+", "", "ok"]
    services = target / ".aye-deploys" / "services"
    assert services.read_text("utf-8") == "db 0123456789ab\nweb aaaaaaaaaaaa\n"
    second = run_record(
        target,
        "result unhealthy\ncommit c2\nservice api 111111111111\nservice db 0123456789ab\n"
        "service web bbbbbbbbbbbb\n",
    )
    assert second.returncode == 0, second.stderr
    assert second.stdout.decode().splitlines()[1:] == [
        "baseline yes",
        "changed api,web",
        "removed ",
    ]
    third = run_record(target, "result ok\nservice db 0123456789ab\ntouched db\n")
    assert third.stdout.decode().splitlines()[1:] == [
        "baseline yes",
        "changed db",
        "removed api,web",
    ]
    samples = [found for line in journal(target)[2:] if (found := SAMPLE.match(line))]
    assert len(samples) == len(journal(target)) - 2
    assert samples[-1].group(8) == "ok"
    assert len({found.group(1) for found in samples}) == len(samples)
    assert services.read_text("utf-8") == "db 0123456789ab\n"
    assert sorted(path.name for path in (target / ".aye-deploys").iterdir()) == [
        "ayeops_deploy.prom",
        "services",
    ]


@needs_shell
def test_record_sh_stamps_the_moment_the_containers_changed(tmp_path: Path) -> None:
    clock = "date() { echo 1800000000; }\n"
    for number, (ago, at) in enumerate(
        [
            ("ago 302", 1_799_999_698),
            ("ago 0", 1_800_000_000),
            ("ago 999999", 1_799_000_001),
            ("ago", 1_800_000_000),
            ("ago -5", 1_800_000_000),
            ("ago 08", 1_800_000_000),
            ("ago 5 6", 1_800_000_000),
            ("ago 1000000", 1_800_000_000),
            ("by me", 1_800_000_000),
        ]
    ):
        target = tmp_path / f"box{number}"
        script = clock + record_script(target.as_posix())
        done = sh(script, f"result ok\n{ago}\nservice web 0123456789ab\n".encode())
        assert done.returncode == 0, done.stderr
        assert done.stdout.startswith(f"recorded {at}\n".encode()), ago
        found = SAMPLE.match(journal(target)[2])
        assert found is not None
        assert (found.group(1), found.group(9)) == (str(at), str(at))


@needs_shell
def test_record_sh_keeps_the_last_twenty_deploys(tmp_path: Path) -> None:
    target = tmp_path / "edge"
    (target / ".aye-deploys").mkdir(parents=True)
    old = [
        f'ayeops_deploy_timestamp_seconds{{at="{1000 + i}",result="ok"}} {1000 + i}'
        for i in range(25)
    ]
    (target / ".aye-deploys" / "ayeops_deploy.prom").write_text(
        "# HELP x\n# TYPE x gauge\n" + "\n".join(old) + "\nother 1\n", encoding="utf-8"
    )
    done = run_record(target, "result ok\n")
    assert done.returncode == 0, done.stderr
    lines = journal(target)
    assert len(lines) == 22
    assert lines[2:21] == old[6:]
    assert lines[21].startswith('ayeops_deploy_timestamp_seconds{at="')


@needs_shell
@pytest.mark.skipif(sys.platform == "win32", reason="MSYS makes a link a copy")
def test_record_sh_refuses_a_linked_record_directory(tmp_path: Path) -> None:
    target = tmp_path / "edge"
    target.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (target / ".aye-deploys").symlink_to(elsewhere)
    done = run_record(target, "result ok\n")
    assert done.returncode == 1
    assert b"is a symbolic link" in done.stderr
    assert list(elsewhere.iterdir()) == []
    (target / ".aye-deploys").unlink()
    (target / ".aye-deploys").mkdir()
    (target / ".aye-deploys" / "services").symlink_to(elsewhere / "x")
    assert run_record(target, "result ok\n").returncode == 1
    assert list(elsewhere.iterdir()) == []


@needs_shell
def test_the_swap_creates_the_record_directory_for_the_node_exporter_mount(
    tmp_path: Path,
) -> None:
    target = tmp_path / "edge"
    done = sh(swap_script(target.as_posix()), tarball({"compose.yaml": "x\n"}))
    assert done.returncode == 0, done.stderr
    assert (target / ".aye-deploys").is_dir()
    assert ".aye-deploys" not in (target / INDEX).read_text("utf-8")


GHCR = Login("ghcr.io", "AYE_REGISTRY_GHCR_USER", "AYE_REGISTRY_GHCR_TOKEN")
HUB = Login("docker.io", "AYE_REGISTRY_HUB_USER", "AYE_REGISTRY_HUB_TOKEN")
NOT_LOGGED = (
    "box: not logged in to every registry; the pull goes on with the logins stored before\n"
)
LOGIN_HINT = (
    f"box: --helper needs the login step of {HELPER}; "
    "run the aye host-init script of this host again if it predates the login step\n"
)


def with_registries(**declared: Any) -> Manifest:
    data = example_data()
    data["registries"] = declared
    return manifest_from(data)


def test_the_login_step_runs_login_sh_in_the_target_before_the_pull() -> None:
    script = login_script("/opt/ayeops/edge")
    assert script == f"set -- /opt/ayeops/edge\n{hostside('login.sh')}"
    assert remote_steps("/opt/ayeops/edge", True, False)["login"] == remote(script, True)
    assert remote_steps("/opt/ayeops/edge", False, False)["login"] == remote(script, False)
    assert remote_steps("/opt/ayeops/edge", False, True)["login"] == (
        f"sudo -n {HELPER} /opt/ayeops/edge login"
    )
    assert STEPS[:3] == ("rules", "login", "pull")


def test_login_input_names_the_keys_and_never_a_value() -> None:
    assert login_input([GHCR, HUB]) == (
        b"login ghcr.io AYE_REGISTRY_GHCR_USER AYE_REGISTRY_GHCR_TOKEN\n"
        b"login docker.io AYE_REGISTRY_HUB_USER AYE_REGISTRY_HUB_TOKEN\n"
    )
    assert login_input([]) == b""


def test_parse_login_keeps_the_first_answer_of_each_registry() -> None:
    out = (
        "ok ghcr.io\nfailed quay.io  bad  creds \nkept ghcr.io\nmissing x.io AYE_REGISTRY_T\n"
        "refused \nrefused y.io\nstaged z.io\nkept docker.io\n"
    )
    assert parse_login(out) == {
        "ghcr.io": ("ok", ""),
        "quay.io": ("failed", "bad  creds"),
        "x.io": ("missing", "AYE_REGISTRY_T"),
        "y.io": ("refused", ""),
        "docker.io": ("kept", ""),
    }
    assert parse_login("") == {}


def test_login_problem_says_what_kept_the_host_from_logging_in() -> None:
    assert login_problem("x.io", "missing", "AYE_REGISTRY_T") == (
        "x.io: AYE_REGISTRY_T is not set in .env, not logged in"
    )
    assert login_problem("x.io", "failed", "denied") == "x.io: login failed: denied"
    assert login_problem("x.io", "failed", "") == "x.io: login failed: docker login gave no reason"
    assert login_problem("x.io", "refused", "") == "x.io: the host refused the login request"


@pytest.mark.parametrize(
    ("steps", "answer", "fine", "out", "err"),
    [
        (NAMED, Result(0, "ok ghcr.io\nkept docker.io\n"), True, "box: logged in to ghcr.io\n", ""),
        (NAMED, Result(0, "kept ghcr.io\nkept docker.io\n", " noise \n"), True, "", ""),
        (
            NAMED,
            Result(1, "ok ghcr.io\nmissing docker.io AYE_REGISTRY_HUB_TOKEN\n", " x \n"),
            False,
            "box: logged in to ghcr.io\n",
            "box: docker.io: AYE_REGISTRY_HUB_TOKEN is not set in .env, not logged in\nx\n"
            + NOT_LOGGED,
        ),
        (
            NAMED,
            Result(1, "failed ghcr.io denied\nrefused docker.io\n"),
            False,
            "",
            "box: ghcr.io: login failed: denied\nbox: docker.io: the host refused the login"
            " request\n" + NOT_LOGGED,
        ),
        (NAMED, Result(0, "ok ghcr.io\n"), False, "box: logged in to ghcr.io\n", NOT_LOGGED),
        (NAMED, Result(64, "", "usage"), False, "", f"usage\n{NOT_LOGGED}"),
        (HELPER_STEPS, Result(64, "", "usage"), False, "", f"usage\n{NOT_LOGGED}{LOGIN_HINT}"),
        (HELPER_STEPS, Result(TIMED_OUT, "", "late"), False, "", f"late\n{NOT_LOGGED}"),
        (
            HELPER_STEPS,
            Result(1, "failed ghcr.io no\nkept docker.io\n"),
            False,
            "",
            f"box: ghcr.io: login failed: no\n{NOT_LOGGED}",
        ),
    ],
)
def test_log_in_reports_each_registry_and_never_stops_the_deploy(
    steps: dict[str, str], answer: Result, fine: bool, out: str, err: str
) -> None:
    runner = Scripted(**{steps["login"]: answer})
    streams = io.StringIO(), io.StringIO()
    assert log_in([GHCR, HUB], "box", steps, runner, 9, *streams) is fine
    assert runner.calls == [(["ssh", "box", steps["login"]], login_input([GHCR, HUB]), 9)]
    assert (streams[0].getvalue(), streams[1].getvalue()) == (out, err)


def test_prepare_logs_in_after_the_rules_and_pulls_even_when_the_login_fails() -> None:
    runner = Scripted(login=Result(0, "ok ghcr.io\n"))
    out, err = io.StringIO(), io.StringIO()
    files = {"compose.yaml": WEB, RULES: "apiVersion: 1\ngroups: []\n"}
    assert prepare(files, "box", NAMED, runner, 8, out, err, False, [GHCR]) is True
    assert runner.calls == [
        (["ssh", "box", "rules"], None, 8),
        (["ssh", "box", "login"], login_input([GHCR]), 8),
        (["ssh", "box", "pull"], WEB.encode(), 8),
    ]
    assert out.getvalue() == "box: logged in to ghcr.io\n"
    failing = Scripted(login=Result(1, "failed ghcr.io denied\n"))
    out, err = io.StringIO(), io.StringIO()
    assert prepare({"compose.yaml": WEB}, "box", NAMED, failing, 8, out, err, True, [GHCR])
    assert [argv[-1] for argv, _, _ in failing.calls] == ["login", "pull"]
    assert err.getvalue() == f"box: ghcr.io: login failed: denied\n{NOT_LOGGED}"


def test_ship_hands_the_logins_to_the_pull() -> None:
    runner = Scripted(ps=WEB_UP, login=Result(0, "ok ghcr.io\n"))
    out, err = io.StringIO(), io.StringIO()
    files = {"compose.yaml": WEB}
    assert ship(files, "box", "/srv/x", NAMED, runner, 8, out, err, False, None, [GHCR]) == 0
    assert [argv[-1] for argv, _, _ in runner.calls] == ["login", "pull", "swap", "up", "ps"]
    assert runner.calls[0][1] == login_input([GHCR])
    assert out.getvalue() == (
        f"box: logged in to ghcr.io\nbox:/srv/x: 0 file(s) changed, 0 removed\n{WEB_TABLE}"
    )
    assert err.getvalue() == ""


def test_logins_of_takes_the_declared_registries_the_render_pulls_from() -> None:
    manifest = with_registries(
        **{
            "ghcr.io": {"user": GHCR.user, "token": GHCR.token},
            "registry.gitlab.com": {"user": "AYE_REGISTRY_GL_USER", "token": "AYE_REGISTRY_GL"},
        }
    )
    edge = {"compose.yaml": (RENDERED / "edge" / "compose.yaml").read_text("utf-8")}
    assert logins_of(manifest, "edge", edge) == [GHCR]
    assert logins_of(manifest, "edge", {"compose.yaml": ""}) == []
    assert logins_of(connected(), "edge", edge) == []


def test_deploy_logs_the_host_in_before_the_pull(monkeypatch: pytest.MonkeyPatch) -> None:
    loaded(monkeypatch, with_registries(**{"ghcr.io": {"user": GHCR.user, "token": GHCR.token}}))
    runner = FakeSsh(Result(0), Result(0))
    assert deploy(EXAMPLE, "central", runner=runner) == 0
    assert len(runner.calls) == 7
    assert runner.calls[1][0][-1] == remote(login_script("/opt/ayeops/central"), False)
    assert runner.calls[1][1] == login_input([GHCR])
    assert "--policy missing" in runner.calls[2][0][-1]


def test_a_fleet_logs_each_host_in_before_its_pull(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    loaded(monkeypatch, with_registries(**{"ghcr.io": {"user": GHCR.user, "token": GHCR.token}}))
    runner = FakeSsh(Result(0), Result(0), ps=edge_ps())
    assert fleet(EXAMPLE, ["edge"], runner=runner, helper=True) == 0
    commands = [argv[-1] for argv, _ in runner.calls]
    assert commands[:2] == [f"sudo -n {HELPER} /opt/ayeops/edge {step}" for step in STEPS[1:3]]
    assert runner.calls[0][1] == login_input([GHCR])
    assert "edge: logged in to ghcr.io" in capsys.readouterr().out.splitlines()


ENV_FILE = (
    "# keys of the host\n"
    "export AYE_REGISTRY_GHCR_USER = acme-bot\n"
    'AYE_REGISTRY_GHCR_TOKEN="ghp secret one"\n'
    "AYE_REGISTRY_HUB_USER=hubber # the Docker ID\n"
    "AYE_REGISTRY_HUB_TOKEN='dckr#two'\n"
    "AYE_REGISTRY_BAD_USER=baduser\n"
    "AYE_REGISTRY_BAD_TOKEN=bad-three\n"
    "AYE_REGISTRY_LEAK_USER=leaky\n"
    "AYE_REGISTRY_LEAK_TOKEN=leak-four\n"
    "AYE_REGISTRY_EMPTY_TOKEN=\n"
    "AYE_REGISTRY_GHCR_USERX=wrong\n"
    "AYE_SMTP_PASSWORD=smtp-five\n"
)
VALUES = ("ghp secret one", "dckr#two", "bad-three", "leak-four", "smtp-five")


def run_login(target: Path, env: dict[str, str], lines: str) -> subprocess.CompletedProcess[bytes]:
    return sh_env(login_script(target.as_posix()), lines.encode(), env)


@needs_shell
def test_login_sh_logs_in_with_the_env_values_passing_the_token_on_stdin(tmp_path: Path) -> None:
    env, state = compose_env(tmp_path)
    target = tmp_path / "edge"
    target.mkdir()
    (target / ".env").write_text(ENV_FILE, encoding="utf-8", newline="\n")
    asked = (
        "login ghcr.io AYE_REGISTRY_GHCR_USER AYE_REGISTRY_GHCR_TOKEN\n"
        "login docker.io AYE_REGISTRY_HUB_USER AYE_REGISTRY_HUB_TOKEN\n"
        "login quay.io AYE_REGISTRY_BAD_USER AYE_REGISTRY_BAD_TOKEN\n"
        "login leak.io AYE_REGISTRY_LEAK_USER AYE_REGISTRY_LEAK_TOKEN\n"
        "login x.io AYE_REGISTRY_GHCR_USER AYE_REGISTRY_EMPTY_TOKEN\n"
        "login z.io AYE_REGISTRY_NONE AYE_REGISTRY_GHCR_TOKEN\n"
        "login y.io AYE_REGISTRY_GHCR_USER AYE_SMTP_PASSWORD\n"
        "login -x.io AYE_REGISTRY_GHCR_USER AYE_REGISTRY_GHCR_TOKEN\n"
        "login a$b AYE_REGISTRY_GHCR_USER AYE_REGISTRY_GHCR_TOKEN\n"
        "noise ghcr.io\n"
        "login w.io AYE_REGISTRY_GHCR_USER AYE_registry_lower"
    )
    done = run_login(target, env, asked)
    assert done.returncode == 1
    assert done.stdout.decode().splitlines() == [
        "ok ghcr.io",
        "ok docker.io",
        "failed quay.io Error response from daemon: unauthorized: wrong password",
        "failed leak.io docker login failed, its message held the token and is withheld",
        "missing x.io AYE_REGISTRY_EMPTY_TOKEN",
        "missing z.io AYE_REGISTRY_NONE",
        "refused y.io",
        "refused -x.io",
        "refused a$b",
        "refused w.io",
    ]
    logged = (state / "docker.log").read_text("utf-8").splitlines()
    assert logged == [
        "login --username acme-bot --password-stdin ghcr.io",
        "login --username hubber --password-stdin",
        "login --username baduser --password-stdin quay.io",
        "login --username leaky --password-stdin leak.io",
    ]
    assert (state / "tokens").read_text("utf-8") == "ghp secret one|dckr#two|bad-three|leak-four|"
    config = (target / ".aye-docker").as_posix()
    assert set((state / "config.log").read_text("utf-8").split()) == {config}
    output = done.stdout + done.stderr
    assert not [value for value in VALUES if value.encode() in output]
    kept = (target / ".aye-docker" / "logins").read_text("utf-8").splitlines()
    assert [line.split()[0] for line in kept] == ["ghcr.io", "docker.io"]
    assert all(re.fullmatch(r"[0-9a-f]{64}", line.split()[1]) for line in kept)
    assert not [value for value in VALUES if value in "".join(kept)]
    if os.name == "posix":
        assert (target / ".aye-docker").stat().st_mode & 0o777 == 0o700
        assert (target / ".aye-docker" / "logins").stat().st_mode & 0o777 == 0o600


@needs_shell
def test_login_sh_keeps_an_unchanged_login_and_logs_in_again_after_a_change(
    tmp_path: Path,
) -> None:
    env, state = compose_env(tmp_path)
    target = tmp_path / "edge"
    target.mkdir()
    (target / ".env").write_text(ENV_FILE, encoding="utf-8", newline="\n")
    both = (
        "login ghcr.io AYE_REGISTRY_GHCR_USER AYE_REGISTRY_GHCR_TOKEN\n"
        "login docker.io AYE_REGISTRY_HUB_USER AYE_REGISTRY_HUB_TOKEN\n"
    )
    assert run_login(target, env, both).stdout == b"ok ghcr.io\nok docker.io\n"
    again = run_login(target, env, both)
    assert again.returncode == 0
    assert again.stdout == b"kept ghcr.io\nkept docker.io\n"
    assert len((state / "docker.log").read_text("utf-8").splitlines()) == 2
    changed = ENV_FILE.replace("ghp secret one", "ghp secret six")
    (target / ".env").write_text(changed, encoding="utf-8", newline="\n")
    assert run_login(target, env, both).stdout == b"ok ghcr.io\nkept docker.io\n"
    kept = (target / ".aye-docker" / "logins").read_text("utf-8").splitlines()
    assert [line.split()[0] for line in kept] == ["docker.io", "ghcr.io"]
    (target / ".aye-docker" / "config.json").unlink()
    assert run_login(target, env, both).stdout == b"ok ghcr.io\nok docker.io\n"


@needs_shell
def test_login_sh_without_an_env_file_logs_in_nowhere(tmp_path: Path) -> None:
    env, state = compose_env(tmp_path)
    target = tmp_path / "edge"
    target.mkdir()
    done = run_login(target, env, "login ghcr.io AYE_REGISTRY_GHCR_USER AYE_REGISTRY_GHCR_TOKEN")
    assert done.returncode == 1
    assert done.stdout == b"missing ghcr.io AYE_REGISTRY_GHCR_USER\n"
    assert not (state / "docker.log").exists()
    assert run_login(target, env, "").returncode == 0


@needs_shell
@pytest.mark.skipif(sys.platform == "win32", reason="MSYS makes a link a copy")
def test_login_sh_refuses_a_linked_env_or_docker_config(tmp_path: Path) -> None:
    env, state = compose_env(tmp_path)
    target = tmp_path / "edge"
    target.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / ".env").write_text(ENV_FILE, encoding="utf-8")
    line = "login ghcr.io AYE_REGISTRY_GHCR_USER AYE_REGISTRY_GHCR_TOKEN\n"
    (target / ".env").symlink_to(elsewhere / ".env")
    done = run_login(target, env, line)
    assert done.returncode == 1
    assert b"is a symbolic link" in done.stderr
    (target / ".env").unlink()
    (target / ".env").write_text(ENV_FILE, encoding="utf-8")
    (target / ".aye-docker").symlink_to(elsewhere)
    assert run_login(target, env, line).returncode == 1
    assert sorted(path.name for path in elsewhere.iterdir()) == [".env"]
    assert not (state / "docker.log").exists()


@needs_shell
def test_the_pull_uses_the_deploy_login_once_there_is_one(tmp_path: Path) -> None:
    env, state = compose_env(tmp_path)
    target = tmp_path / "central"
    target.mkdir()
    assert sh_env(pull_script(target.as_posix()), b"services: {}\n", env).returncode == 0
    (target / ".aye-docker").mkdir()
    assert sh_env(pull_script(target.as_posix()), b"services: {}\n", env).returncode == 0
    (target / ".aye-docker" / "config.json").write_text("{}", encoding="utf-8")
    assert sh_env(pull_script(target.as_posix()), b"services: {}\n", env).returncode == 0
    used = (state / "config.log").read_text("utf-8").split()
    assert used == ["none", "none", (target / ".aye-docker").as_posix()]


LEAVES = ("leaf1", "leaf2")
SWAPPED = "{0}:/opt/ayeops/{0}: 0 file(s) changed, 0 removed"
FIRST_RECORD = "{0}: deploy recorded, the first on this host: the services it changed are not known"


def with_leaves() -> Manifest:
    data = example_data()
    for leaf in LEAVES:
        data["hosts"][leaf] = copy.deepcopy(data["hosts"]["edge"])
    return manifest_from(data)


def quick(monkeypatch: pytest.MonkeyPatch, manifest: Manifest) -> list[Stamp | None]:
    stamps: list[Stamp | None] = []

    def render(manifest: Manifest, modules: Any, stamp: Stamp | None = None) -> dict[str, str]:
        stamps.append(stamp)
        return render_once(manifest, modules, stamp)

    loaded(monkeypatch, manifest)
    monkeypatch.setattr(deploy_module, "check_manifest", check_once)
    monkeypatch.setattr(deploy_module, "render_tree", render)
    return stamps


class Terminal(io.StringIO):
    def __init__(self) -> None:
        super().__init__()
        self.shown = ""

    def flush(self) -> None:
        self.shown = self.getvalue()


def on_terminal(monkeypatch: pytest.MonkeyPatch) -> Terminal:
    terminal = Terminal()
    monkeypatch.setattr(sys, "stdout", terminal)
    monkeypatch.setattr(sys, "stderr", terminal)
    return terminal


class Lanes:
    def __init__(
        self,
        answers: dict[tuple[str, str], Result | Exception] | None = None,
        sudo: bool = False,
        helper: bool = False,
    ) -> None:
        self.answers = answers or {}
        self.steps = {
            command: (host, step)
            for host in ("central", "edge", *LEAVES)
            for step, command in remote_steps(f"{REMOTE_ROOT}/{host}", sudo, helper).items()
        }
        self.lock = threading.Lock()
        self.calls: list[tuple[str, str, str, float]] = []
        self.shown: dict[str, str] = {}
        self.services: dict[str, list[str]] = {}

    def __call__(self, argv: list[str], stdin: bytes | None, timeout: float) -> Result:
        alias = argv[1]
        host, step = self.steps[argv[-1]]
        with self.lock:
            self.calls.append((alias, host, step, timeout))
            self.shown.setdefault(alias, getattr(sys.stdout, "shown", ""))
        answer = self.answers.get((alias, step))
        if isinstance(answer, Exception):
            raise answer
        if answer is not None:
            return answer
        if step == "swap":
            assert stdin is not None
            with tarfile.open(fileobj=io.BytesIO(stdin), mode="r:gz") as archive:
                member = archive.extractfile("compose.yaml")
                assert member is not None
                self.services[alias] = list(yaml.safe_load(member.read())["services"])
        if step == "pull":
            return Result(0, f"{STAGED}\n")
        if step == "record":
            return Result(0, "recorded 1767225600\nbaseline no\n")
        if step == "ps":
            rows = [{"Service": name, "State": "running"} for name in self.services[alias]]
            return Result(0, json.dumps(rows))
        return Result(0)


def lanes_of(text: str, tail: str) -> dict[str, list[str]]:
    assert text.endswith(tail)
    lines = text.removesuffix(tail).splitlines()
    assert lines[0].startswith("== ")
    found: dict[str, list[str]] = {}
    current: list[str] = []
    for line in lines:
        if line.startswith("== "):
            current = found.setdefault(line, [])
        else:
            current.append(line)
    return found


@pytest.mark.parametrize(
    ("hosts", "ssh", "sudo", "helper", "directory", "err"),
    [
        (["edge"], None, True, True, None, "--helper and --sudo exclude each other\n"),
        (
            ["edge", "nope", "gone"],
            None,
            False,
            False,
            None,
            f"{EXAMPLE}: unknown host 'nope'\n{EXAMPLE}: unknown host 'gone'\n",
        ),
        ([], None, False, False, None, ""),
        (
            ["edge", "central"],
            "ops",
            False,
            False,
            None,
            "--ssh names the destination of one host, not of a fleet\n",
        ),
        (
            ["edge"],
            None,
            False,
            False,
            "/srv/x",
            "edge: its backup timers run the jobs from /opt/ayeops/edge,"
            " deploy it there and not to /srv/x\n",
        ),
    ],
)
def test_a_fleet_refuses_its_options_and_hosts_before_any_call(
    hosts: list[str],
    ssh: str | None,
    sudo: bool,
    helper: bool,
    directory: str | None,
    err: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    quick(monkeypatch, connected())
    runner = Lanes()
    assert fleet(EXAMPLE, hosts, ssh, sudo, directory, runner=runner, helper=helper) == 2
    assert runner.calls == []
    assert capsys.readouterr() == ("", err)


def test_a_fleet_deploys_nothing_of_a_manifest_that_fails_the_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    quick(monkeypatch, connected(central={"port": 22}))
    runner = Lanes()
    assert fleet(EXAMPLE, ["edge"], runner=runner) == 1
    assert runner.calls == []
    said = capsys.readouterr()
    assert said.out == ""
    assert said.err.endswith(f"\n{EXAMPLE}: not deployed, fix the errors first\n")


def test_a_dry_run_takes_every_host_one_per_wave_by_default_and_one_host_with_its_ssh(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    quick(monkeypatch, with_leaves())
    runner = Lanes()
    assert fleet(EXAMPLE, None, runner=runner, dry_run=True) == 0
    assert capsys.readouterr() == (
        "canary: edge\nwave 1: leaf1\nwave 2: leaf2\nwave 3: central\n",
        "",
    )
    assert fleet(EXAMPLE, ["leaf2"], "ops", runner=runner, dry_run=True) == 0
    assert capsys.readouterr() == ("canary: leaf2\n", "")
    assert runner.calls == []


def test_a_fleet_runs_waves_under_sudo_with_its_stamp_timeout_and_one_block_per_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stamps = quick(monkeypatch, with_leaves())
    sizes: list[int | None] = []

    class Pool(ThreadPoolExecutor):
        def __init__(self, max_workers: int | None = None) -> None:
            sizes.append(max_workers)
            super().__init__(max_workers)

    monkeypatch.setattr(deploy_module, "ThreadPoolExecutor", Pool)
    terminal = on_terminal(monkeypatch)
    runner = Lanes({("leaf2", "record"): Result(1, "", " disk full \n")}, sudo=True)
    hosts = ["leaf1", "leaf2", "edge", "central"]
    code = fleet(
        EXAMPLE,
        hosts,
        sudo=True,
        runner=runner,
        time="T",
        commit="c1",
        timeout=7.5,
        parallel=2,
    )
    assert code == 0
    assert stamps == [Stamp("T", "c1")]
    assert sizes == [2]
    assert {timeout for *_, timeout in runner.calls} == {7.5}
    assert {alias for alias, host, _, _ in runner.calls if alias != host} == set()
    assert runner.shown["leaf1"] == "== leaf1 (canary)\n"
    assert "== leaf2" not in runner.shown["leaf2"]
    blocks = lanes_of(terminal.getvalue(), summary(dict.fromkeys(hosts, "deployed")) + "\n")
    headers = list(blocks)
    assert headers in (
        ["== leaf1 (canary)", "== leaf2 (wave 1)", "== edge (wave 1)", "== central (wave 2)"],
        ["== leaf1 (canary)", "== edge (wave 1)", "== leaf2 (wave 1)", "== central (wave 2)"],
    )
    for header, lines in blocks.items():
        host = header.split()[1]
        assert lines[0] == SWAPPED.format(host)
        assert sum(line.split()[:2] == ["SERVICE", "STATE"] for line in lines) == 1
        if host != "leaf2":
            assert lines[-1] == FIRST_RECORD.format(host)
    assert blocks["== leaf2 (wave 1)"][-2:] == [
        "disk full",
        "leaf2: deploy not recorded on the host; the deploy itself is not affected",
    ]


def test_a_failed_pull_in_a_wave_holds_back_the_pulled_host_and_skips_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    quick(monkeypatch, with_leaves())
    terminal = on_terminal(monkeypatch)
    runner = Lanes({("leaf2", "pull"): Result(1, "", " denied \n")})
    hosts = ["leaf1", "leaf2", "edge", "central"]
    assert fleet(EXAMPLE, hosts, runner=runner, parallel=2) == 1
    results = {"leaf1": "deployed", "leaf2": "failed", "edge": "skipped", "central": "skipped"}
    blocks = lanes_of(terminal.getvalue(), summary(results) + "\n")
    assert list(blocks) == ["== leaf1 (canary)", "== leaf2 (wave 1)", "== edge (wave 1)"]
    assert blocks["== leaf2 (wave 1)"] == [
        "denied",
        "leaf2: images not pulled, the running stack is untouched",
    ]
    assert blocks["== edge (wave 1)"] == [
        "edge: pulled, not swapped: another host of wave 1 failed before its swap"
    ]
    later = sorted((alias, step) for alias, _, step, _ in runner.calls if alias != "leaf1")
    assert later == [("edge", "pull"), ("leaf2", "pull")]


@pytest.mark.parametrize(
    ("answers", "result", "out", "err"),
    [
        (
            {("edge", "swap"): Result(2, "", " tar: bad \n")},
            "failed",
            "",
            "tar: bad\nedge: files not swapped, the running stack is untouched\n",
        ),
        (
            {("edge", "pull"): Result(TIMED_OUT, "", "ssh timed out after 9s")},
            "timed out",
            "",
            "ssh timed out after 9s\nedge: pull timed out, the running stack is untouched\n",
        ),
        (
            {("edge", "up"): Result(TIMED_OUT, "", "late")},
            "timed out",
            f"{SWAPPED.format('edge')}\n{FIRST_RECORD.format('edge')}\n",
            "late\nedge: docker compose up failed\nedge: docker compose may still be running"
            " on the host, deploy again to see how it ends\n",
        ),
        ({("edge", "pull"): OSError("no ssh")}, "failed", "", "edge: OSError('no ssh')\n"),
        (
            {("edge", "up"): OSError("gone")},
            "failed",
            f"{SWAPPED.format('edge')}\n",
            "edge: OSError('gone')\n",
        ),
    ],
)
def test_a_failed_canary_says_why_as_it_runs_and_skips_every_other_host(
    answers: dict[tuple[str, str], Result | Exception],
    result: str,
    out: str,
    err: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    quick(monkeypatch, connected())
    runner = Lanes(answers)
    assert fleet(EXAMPLE, ["edge", "central"], runner=runner) == 1
    table = summary({"edge": result, "central": "skipped"})
    assert capsys.readouterr() == (f"== edge (canary)\n{out}{table}\n", err)
    assert {alias for alias, *_ in runner.calls} == {"edge"}


def test_a_fleet_of_one_reaches_it_by_its_ssh_alias_and_hints_at_the_helper_pull_step(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    quick(monkeypatch, connected())
    runner = Lanes({("ops-edge", "pull"): Result(1)}, helper=True)
    assert fleet(EXAMPLE, ["edge"], "ops-edge", runner=runner, helper=True) == 1
    assert runner.calls == [("ops-edge", "edge", "pull", TIMEOUT)]
    hint = PULL_HINT.replace("box:", "ops-edge:")
    assert capsys.readouterr() == (
        f"== edge (canary)\n{summary({'edge': 'failed'})}\n",
        f"ops-edge: images not pulled, the running stack is untouched\n{hint}",
    )


def test_deploy_hands_ship_the_connection_the_stamp_and_the_process_streams(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manifest = connected(edge={"ssh": "ops-edge"})
    quick(monkeypatch, manifest)
    monkeypatch.setenv("AYE_DEPLOY_BY", "ops")
    seen: list[tuple[Any, ...]] = []

    def shipped(*args: Any) -> int:
        seen.append(args)
        return 5

    monkeypatch.setattr(deploy_module, "ship", shipped)
    runner = Lanes()
    assert deploy(EXAMPLE, "edge", runner=runner, time="T", commit="c1", timeout=4.0) == 5
    [(files, alias, target, steps, used, timeout, out, err, helper, note, logins, health)] = seen
    assert health == 600
    stamp = Stamp("T", "c1")
    assert files == host_files(render_once(manifest, load_modules(), stamp), "edge")
    assert (alias, target, used, timeout) == ("ops-edge", "/opt/ayeops/edge", runner, 4.0)
    assert steps == remote_steps("/opt/ayeops/edge", False, False)
    assert out is sys.stdout
    assert err is sys.stderr
    assert (helper, note, logins) == (False, Note("c1", "T", "ops"), [])


def web(state: str = "running", health: str = "starting", name: str = "web") -> dict[str, str]:
    return {"Service": name, "State": state, "Health": health}


class Fading:
    def __init__(self, **answers: list[Result]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, float]] = []

    def __call__(self, argv: list[str], stdin: bytes | None, timeout: float) -> Result:
        assert argv[:2] == ["ssh", "box"]
        assert stdin is None or argv[2] in ("pull", "swap", "record")
        self.calls.append((argv[2], timeout))
        left = self.answers.get(argv[2], [Result(0)])
        return left.pop(0) if len(left) > 1 else left[0]

    def steps(self) -> list[str]:
        return [step for step, _ in self.calls]


@pytest.fixture
def naps(no_real_sleep: None, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []

    def nap(seconds: float) -> None:
        assert len(slept) < 100, "the wait does not end"
        slept.append(seconds)

    monkeypatch.setattr(deploy_module, "sleep", nap)
    monkeypatch.setattr(deploy_module, "monotonic", lambda: 1000.0 + sum(slept))
    return slept


def listed(*rows: dict[str, str]) -> Result:
    return Result(0, json.dumps(list(rows)))


class Flushed(io.StringIO):
    flushes = 0

    def flush(self) -> None:
        self.flushes += 1


def test_starting_names_the_running_services_without_a_health_verdict_once() -> None:
    rows = [
        ("b", "running", "starting", ""),
        ("a", "running", "starting", ""),
        ("a", "running", "starting", ""),
        ("c", "running", "healthy", ""),
        ("d", "exited", "starting", ""),
        ("e", "running", "", ""),
    ]
    assert starting(rows) == ["a", "b"]


def test_a_deploy_waits_until_no_container_is_starting_and_then_judges(
    naps: list[float],
) -> None:
    waiting = listed(web(), web(name="api"))
    for last, code in (("healthy", 0), ("unhealthy", 1)):
        naps.clear()
        runner = Fading(ps=[waiting, waiting, listed(web(health=last))])
        out, err = Flushed(), io.StringIO()
        assert finish({"compose.yaml": WEB}, "box", "/srv/x", NAMED, runner, 9, out, err) == code
        assert runner.calls == [(step, 9) for step in ("swap", "up", "ps", "ps", "ps")]
        assert naps == [5, 5]
        lines = out.getvalue().splitlines()
        assert lines[1] == "box: waiting up to 600s for the health of api, web"
        assert lines[-1].split() == ["web", "running", last]
        assert out.getvalue().count("waiting") == 1
        assert out.flushes == 1
        assert err.getvalue() == ""


def test_a_container_that_never_leaves_starting_fails_the_deploy_at_the_deadline(
    naps: list[float],
) -> None:
    runner = Fading(ps=[listed(web())], record=[Result(0, RECORD_OUT)])
    out, err = io.StringIO(), io.StringIO()
    note = Note("c", "t", "me")
    args = ({"compose.yaml": WEB}, "box", "/srv/x", NAMED, runner, 9, out, err)
    assert finish(*args, note, 10) == 1
    assert runner.steps() == ["swap", "up", "ps", "ps", "ps", "record"]
    assert naps == [5, 5]
    assert err.getvalue() == "box: still starting after 10s: web\n"
    assert "SERVICE  STATE    HEALTH    CONFIG CHANGED\nweb      running  starting\n" in (
        out.getvalue()
    )
    compose = yaml.safe_load(WEB)
    changed: list[str] = []
    judged = settle(
        {"compose.yaml": WEB}, compose, changed, Result(0), "box", NAMED, runner, 9, out, err, 5
    )
    assert judged == (1, "unhealthy")


def test_the_record_says_how_long_ago_the_containers_changed(naps: list[float]) -> None:
    lost = Result(UNREACHABLE)
    waiting = listed(web())
    sent: list[bytes] = []
    answers = Fading(up=[lost, Result(0)], ps=[waiting, waiting, WEB_UP], record=[Result(0)])

    def runner(argv: list[str], stdin: bytes | None, timeout: float) -> Result:
        if argv[2] == "record":
            sent.append(stdin or b"")
        return answers(argv, stdin, timeout)

    out, err = io.StringIO(), io.StringIO()
    note = Note("c", "t", "me")
    assert finish({"compose.yaml": WEB}, "box", "/srv/x", NAMED, runner, 9, out, err, note) == 0
    assert naps == [10, 5, 5]
    assert sent == [record_input(note, "ok", yaml.safe_load(WEB), [], 10)]


def test_containers_still_starting_past_the_deadline_are_named_without_a_wait(
    naps: list[float],
) -> None:
    waiting = listed(web(), web(name="api"))
    runner = Fading(ps=[waiting])
    out, err = io.StringIO(), io.StringIO()
    assert list_settled("box", NAMED, runner, 9, 0, out, err) == waiting
    assert runner.calls == [("ps", 9)]
    assert naps == []
    assert out.getvalue() == ""
    assert err.getvalue() == "box: still starting after 0s: api, web\n"


def test_a_lost_connection_during_the_wait_is_told_and_a_failed_list_ends_it(
    naps: list[float],
) -> None:
    broken = Result(1, "no json", "no ps")
    runner = Fading(ps=[listed(web()), Result(UNREACHABLE), broken])
    out, err = io.StringIO(), io.StringIO()
    assert list_settled("box", NAMED, runner, 9, 60, out, err) == broken
    assert runner.calls == [("ps", 9)] * 3
    assert naps == [5, 10]
    assert out.getvalue() == "box: waiting up to 60s for the health of web\n"
    assert err.getvalue() == "box: connection lost, trying again in 10s\n"


def test_a_container_that_restarts_ends_the_wait_and_fails_the_deploy(naps: list[float]) -> None:
    runner = Fading(ps=[listed(web()), listed(web("restarting"))])
    out, err = io.StringIO(), io.StringIO()
    assert finish({"compose.yaml": WEB}, "box", "/srv/x", NAMED, runner, 9, out, err) == 1
    assert naps == [5]


def test_ship_deploy_and_fleet_hand_the_health_timeout_down(
    naps: list[float], capsys: pytest.CaptureFixture[str]
) -> None:
    out, err = io.StringIO(), io.StringIO()
    runner = Fading(ps=[listed(web())])
    files = {"compose.yaml": WEB}
    assert ship(files, "box", "/srv/x", NAMED, runner, 8, out, err, health=5) == 1
    assert err.getvalue() == "box: still starting after 5s: web\n"
    compose = yaml.safe_load((EXAMPLE.parent / "rendered/edge/compose.yaml").read_text("utf-8"))
    slow = listed(*(web(name=name) for name in compose["services"]))
    assert deploy(EXAMPLE, "edge", runner=FakeSsh(Result(0), Result(0), ps=slow), health=15) == 1
    assert "edge: still starting after 15s: " in capsys.readouterr().err
    shared = FakeSsh(Result(0), Result(0), ps=slow)
    assert fleet(EXAMPLE, None, runner=shared, health=20) == 1
    said = capsys.readouterr()
    assert "edge: still starting after 20s: " in said.err
    assert [line.split() for line in said.out.splitlines()[-2:]] == [
        ["edge", "failed"],
        ["central", "skipped"],
    ]


def test_a_lost_connection_during_up_and_ps_is_made_again(naps: list[float]) -> None:
    lost = Result(UNREACHABLE, "", "closed")
    runner = Fading(up=[lost, Result(0)], ps=[lost, lost, lost, WEB_UP])
    out, err = io.StringIO(), io.StringIO()
    assert finish({"compose.yaml": WEB}, "box", "/srv/x", NAMED, runner, 9, out, err) == 0
    assert runner.calls == [(step, 9) for step in ("swap", "up", "up", "ps", "ps", "ps", "ps")]
    assert naps == [10, 10, 10, 10]
    assert err.getvalue() == "box: connection lost, trying again in 10s\n" * 4


def test_a_connection_that_stays_lost_fails_the_deploy(naps: list[float]) -> None:
    lost = Result(UNREACHABLE, "", " closed \n")
    again = "box: connection lost, trying again in 10s\n" * 3
    out, err = io.StringIO(), io.StringIO()
    runner = Fading(up=[lost])
    assert finish({"compose.yaml": WEB}, "box", "/srv/x", NAMED, runner, 9, out, err) == 1
    assert runner.steps() == ["swap", "up", "up", "up", "up"]
    assert err.getvalue() == f"{again}closed\nbox: docker compose up failed\n"
    out, err = io.StringIO(), io.StringIO()
    runner = Fading(ps=[lost])
    assert finish({"compose.yaml": WEB}, "box", "/srv/x", NAMED, runner, 9, out, err) == 1
    assert runner.steps() == ["swap", "up", "ps", "ps", "ps", "ps"]
    assert err.getvalue() == f"{again}closed\n"


UP_HINT = (
    f"box: the up step of {HELPER} predates the detached docker compose up, "
    "a lost connection can stop it half way; "
    "run the aye host-init script of this host again\n"
)
GOES_ON = "box: docker compose may still be running on the host, deploy again to see how it ends\n"
UP_BROKE = "box: docker compose up failed\n"


@pytest.mark.parametrize(
    ("steps", "answer", "said"),
    [
        (HELPER_STEPS, Result(0, "detached\n"), ""),
        (HELPER_STEPS, Result(0), UP_HINT),
        (HELPER_STEPS, Result(0, "not detached\n"), UP_HINT),
        (HELPER_STEPS, Result(1, "", " boom \n"), f"boom\n{UP_BROKE}{UP_HINT}"),
        (HELPER_STEPS, Result(1, "detached\n", "boom"), f"boom\n{UP_BROKE}"),
        (HELPER_STEPS, Result(TIMED_OUT, "", "late"), f"late\n{UP_BROKE}{GOES_ON}"),
        (NAMED, Result(TIMED_OUT, "", "late"), f"late\n{UP_BROKE}{GOES_ON}"),
        (NAMED, Result(0), ""),
        ({"up": f"sudo sh -c 'sudo -n {HELPER} x'"}, Result(0), ""),
    ],
)
def test_up_says_when_the_helper_is_too_old_to_outlive_the_connection(
    steps: dict[str, str], answer: Result, said: str
) -> None:
    runner = Scripted(**{steps["up"]: answer})
    err = io.StringIO()
    assert bring_up("box", steps, runner, 7, err) is (answer.code == 0)
    assert runner.calls == [(["ssh", "box", steps["up"]], None, 7)]
    assert err.getvalue() == said


def test_an_unreachable_host_gets_no_hint_about_its_helper(naps: list[float]) -> None:
    err = io.StringIO()
    runner = Scripted(**{HELPER_STEPS["up"]: Result(UNREACHABLE)})
    assert bring_up("box", HELPER_STEPS, runner, 7, err) is False
    assert UP_HINT not in err.getvalue()


def stubs(directory: Path, **bodies: str) -> dict[str, str]:
    directory.mkdir()
    for name, body in bodies.items():
        path = directory / name
        path.write_text(
            body if body[:2] == "#!" else f"#!/bin/sh\n{body}", encoding="utf-8", newline="\n"
        )
        path.chmod(0o755)
    path_value = f"{directory.as_posix()}{os.pathsep}{os.environ.get('PATH', '')}"
    return {**os.environ, "PATH": path_value}


def host_tools() -> dict[str, str]:
    return {name: f"#!/bin/sh\n{body}" for name, body in missing_host_tools().items()}


def swapped(target: Path) -> Path:
    target.mkdir()
    (target / LOCK).touch()
    return target


def eventually(path: Path) -> bool:
    deadline = time.monotonic() + WAIT
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.05)
    return False


SLOW_DOCKER = """echo "$*" > called
echo removed the old containers >&2
touch started
while [ ! -f release ]; do sleep 0.1; done
echo started the new containers
echo and their dependents >&2
touch finished
"""


@needs_shell
def test_compose_up_finishes_after_its_ssh_session_ended(tmp_path: Path) -> None:
    target = swapped(tmp_path / "box")
    env = stubs(tmp_path / "bin", docker=SLOW_DOCKER, **host_tools())
    session = subprocess.Popen(
        ["sh", "-c", up_script(target.as_posix())],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert session.stdout is not None and session.stderr is not None
    try:
        assert eventually(target / "started")
        assert session.stdout.readline() == b"detached\n"
        session.stdout.close()
        session.stderr.close()
        session.kill()
        session.wait(WAIT)
    finally:
        (target / "release").touch()
    assert eventually(target / "finished")
    assert (target / "called").read_text("utf-8") == "compose up -d --remove-orphans\n"


@needs_shell
def test_up_hands_back_the_output_and_the_exit_code_of_compose(tmp_path: Path) -> None:
    target = swapped(tmp_path / "box")
    env = stubs(tmp_path / "bin", docker="echo one\necho two >&2\nexit 17\n", **host_tools())
    script = up_script(target.as_posix())
    done = subprocess.run(["sh", "-c", script], env=env, capture_output=True, check=False)
    assert (done.returncode, done.stdout, done.stderr) == (17, b"detached\n", b"one\ntwo\n")
    assert list(target.iterdir()) == [target / LOCK]


@needs_shell
def test_up_starts_nothing_on_a_host_without_the_tools_to_detach(tmp_path: Path) -> None:
    env = stubs(tmp_path / "bin", docker="touch ran\n")
    script = "command() { return 1; }\n" + up_script(tmp_path.as_posix())
    done = subprocess.run(["sh", "-c", script], env=env, capture_output=True, check=False)
    assert (done.returncode, done.stdout) == (1, b"detached\n")
    assert done.stderr == b"setsid is not installed, docker compose up did not run\n"
    assert not (tmp_path / "ran").exists()


@needs_shell
@pytest.mark.parametrize("tool", ["setsid", "flock"])
def test_the_swap_moves_no_file_on_a_host_that_could_not_start_the_containers(
    tmp_path: Path, tool: str
) -> None:
    target = tmp_path / "box"
    assert sh(swap_script(target.as_posix()), tarball({"a.yml": "old"})).returncode == 0
    before = {path.name for path in target.iterdir()}
    script = f'command() {{ [ "$2" != {tool} ]; }}\n{swap_script(target.as_posix())}'
    done = sh(script, tarball({"a.yml": "new", "b.yml": "b"}))
    assert (done.returncode, done.stdout) == (1, b"")
    refused = f"refused: {tool} is not installed, the containers could not be started\n"
    assert done.stderr.decode() == refused
    assert (target / "a.yml").read_text("utf-8") == "old"
    assert {path.name for path in target.iterdir()} == before


@needs_shell
@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX file modes")
def test_the_deploy_lock_is_a_file_only_the_deploying_user_can_open(tmp_path: Path) -> None:
    target = tmp_path / "box"
    script = f"umask 022\n{swap_script(target.as_posix())}"
    assert sh(script, tarball({"a.yml": "a"})).returncode == 0
    lock = target / LOCK
    assert stat.S_IMODE(lock.stat().st_mode) == 0o600
    first = lock.stat().st_ino
    assert sh(script, tarball({"a.yml": "b"})).returncode == 0
    assert lock.stat().st_ino == first
    lock.unlink()
    elsewhere = tmp_path / "elsewhere"
    lock.symlink_to(elsewhere)
    done = sh(script, tarball({"a.yml": "c"}))
    assert (done.returncode, done.stdout) == (1, b"")
    assert done.stderr.decode() == f"refused: {lock.as_posix()} is a symbolic link\n"
    assert not elsewhere.exists()
    assert (target / "a.yml").read_text("utf-8") == "b"


@needs_shell
@pytest.mark.skipif(
    sys.platform == "win32" or os.access("/etc/shadow", os.R_OK), reason="needs a plain POSIX user"
)
def test_the_swap_replaces_a_lock_that_another_account_left(tmp_path: Path) -> None:
    target = swapped(tmp_path / "box")
    (target / LOCK).chmod(0)
    done = sh(swap_script(target.as_posix()), tarball({"a.yml": "a"}))
    assert done.returncode == 0, done.stderr
    assert stat.S_IMODE((target / LOCK).stat().st_mode) == 0o600


@needs_shell
@pytest.mark.skipif(shutil.which("flock") is None, reason="needs flock")
def test_a_lock_on_the_deploy_directory_itself_blocks_no_deploy(tmp_path: Path) -> None:
    target = swapped(tmp_path / "box")
    env = stubs(tmp_path / "bin", docker="exit 0\n", **host_tools())
    holder = subprocess.Popen(
        ["flock", str(target), "sh", "-c", "echo held; read -r _"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert holder.stdin is not None and holder.stdout is not None
    try:
        assert holder.stdout.readline() == b"held\n"
        moved = sh(swap_script(target.as_posix()), tarball({"a.yml": "a"}))
        assert (moved.returncode, moved.stdout) == (0, b"changed a.yml\n")
        up = sh_env(up_script(target.as_posix()), b"", env)
        assert (up.returncode, up.stdout) == (0, b"detached\n")
    finally:
        holder.communicate(b"\n", timeout=WAIT)


BUSY_FLOCK = """[ "$*" = "-n 9" ] || exit 3
echo x >> "$TRIES"
[ "$(grep -c x "$TRIES")" -gt "$BUSY" ]
"""


@needs_shell
@pytest.mark.parametrize(("busy", "waited", "code"), [(0, 0, 0), (2, 2, 0), (3, 3, 0), (4, 3, 1)])
def test_the_swap_waits_for_a_running_compose_up_and_gives_up_in_the_end(
    tmp_path: Path, busy: int, waited: int, code: int
) -> None:
    target = tmp_path / "box"
    env = stubs(tmp_path / "bin", **{**host_tools(), "flock": BUSY_FLOCK, "sleep": "exit 0\n"})
    env |= {"TRIES": (tmp_path / "tries").as_posix(), "BUSY": str(busy)}
    script = swap_script(target.as_posix())
    assert "-ge 600 ]" in script
    script = script.replace("-ge 600 ]", "-ge 3 ]")
    blob = tarball({"a.yml": "a"})
    done = subprocess.run(
        ["sh", "-c", script], env=env, input=blob, capture_output=True, check=False
    )
    assert done.returncode == code, done.stderr
    assert done.stdout.count(b"waiting\n") == waited
    assert (target / "a.yml").exists() is (code == 0)
    refused = f"refused: an earlier deploy still starts containers in {target.as_posix()}\n"
    assert done.stderr.decode() == ("" if code == 0 else refused)


@needs_shell
@pytest.mark.parametrize(("busy", "waited", "code"), [(0, 0, 0), (3, 3, 0), (4, 3, 1)])
def test_up_waits_for_an_earlier_compose_up_and_starts_nothing_when_it_gives_up(
    tmp_path: Path, busy: int, waited: int, code: int
) -> None:
    target = swapped(tmp_path / "box")
    fakes = {"docker": "touch ran\n", "flock": BUSY_FLOCK, "sleep": "exit 0\n"}
    env = stubs(tmp_path / "bin", **{**host_tools(), **fakes})
    env |= {"TRIES": (tmp_path / "tries").as_posix(), "BUSY": str(busy)}
    script = up_script(target.as_posix())
    assert "-ge 600 ]" in script
    done = sh_env(script.replace("-ge 600 ]", "-ge 3 ]"), b"", env)
    assert done.returncode == code, done.stderr
    assert done.stdout == b"detached\n" + b"waiting\n" * waited
    assert (target / "ran").exists() is (code == 0)
    refused = (
        f"refused: an earlier deploy still starts containers in {target.as_posix()},"
        " docker compose up did not run\n"
    )
    assert done.stderr.decode() == ("" if code == 0 else refused)


NFS_FLOCK = """[ "$*" = "-n 9" ] || exit 3
echo locked >&9
"""


@needs_shell
def test_the_lock_is_open_for_writing_as_an_exclusive_lock_on_nfs_asks(tmp_path: Path) -> None:
    target = tmp_path / "box"
    env = stubs(tmp_path / "bin", **{**host_tools(), "docker": "touch ran\n", "flock": NFS_FLOCK})
    swap = swap_script(target.as_posix()).replace("-ge 600 ]", "-ge 0 ]")
    blob = tarball({"a.yml": "a"})
    done = subprocess.run(["sh", "-c", swap], env=env, input=blob, capture_output=True, check=False)
    assert (done.returncode, done.stderr) == (0, b"")
    up = up_script(target.as_posix()).replace("-ge 600 ]", "-ge 0 ]")
    done = subprocess.run(["sh", "-c", up], env=env, capture_output=True, check=False)
    assert (done.returncode, done.stderr) == (0, b"")
    assert (target / "ran").exists()
    assert (target / LOCK).read_text("utf-8") == "locked\nlocked\n"


@needs_shell
@pytest.mark.skipif(shutil.which("flock") is None, reason="needs flock")
def test_a_swap_moves_no_file_while_an_earlier_compose_up_still_runs(tmp_path: Path) -> None:
    target = swapped(tmp_path / "box")
    env = stubs(tmp_path / "bin", docker=SLOW_DOCKER, **host_tools())
    up = subprocess.Popen(
        ["sh", "-c", up_script(target.as_posix())],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert eventually(target / "started")
        swap = subprocess.Popen(
            ["sh", "-c", swap_script(target.as_posix())],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert swap.stdin is not None and swap.stdout is not None
        swap.stdin.write(tarball({"a.yml": "a"}))
        swap.stdin.close()
        swap.stdin = None
        assert swap.stdout.readline() == b"waiting\n"
        assert not (target / "a.yml").exists()
    finally:
        (target / "release").touch()
    assert up.wait(WAIT) == 0
    swap.communicate(timeout=WAIT)
    assert swap.returncode == 0
    assert (target / "a.yml").exists()
