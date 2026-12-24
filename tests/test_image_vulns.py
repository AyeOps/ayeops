from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections.abc import Sequence
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from tests.conftest import ROOT

SCRIPT = ROOT / "ci" / "image_vulns.py"
WAIVERS = ROOT / "ci" / "image_vulns_waivers.json"
WORKFLOW = ROOT / ".github" / "workflows" / "vulns.yml"
AGENT = ROOT / "src" / "ayeops" / "modules" / "vulns" / "files" / "vulns_agent.py"
FIXTURES = ROOT / "tests" / "fixtures" / "vulns"
ALPINE = json.loads((FIXTURES / "trivy-alpine-39.json").read_text(encoding="utf-8"))
DEBIAN = json.loads((FIXTURES / "trivy-debian-buster.json").read_text(encoding="utf-8"))
TODAY = date(2026, 12, 4)
DIGEST = "sha256:" + "a" * 64
VALKEY = f"valkey/valkey:9.1.3-alpine3.24@{DIGEST}"
POSTGRES_14 = f"postgres:14.24-alpine3.24@{DIGEST}"
POSTGRES_18 = f"postgres:18.6-alpine3.24@{DIGEST}"
QUAY = f"quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine@{DIGEST}"
TRIVY = f"aquasec/trivy:0.76.1@{DIGEST}"
REASON = "musl 1.1.20-r5 is not in an upstream release yet; bump when it is"


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("image_vulns", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


vulns = load_script()


def no_sleep(seconds: float) -> None:
    pass


def waiver(**changes: str) -> dict[str, str]:
    entry = {"id": "CVE-2019-14697", "image": "valkey/valkey", "reason": REASON}
    entry["expires"] = "2027-01-31"
    entry.update(changes)
    return entry


def waiver_file(*entries: Any) -> str:
    return json.dumps({"waivers": list(entries)})


class Docker:
    def __init__(self, reports: dict[str, Any], failures: int = 0) -> None:
        self.reports = reports
        self.failures = failures
        self.commands: list[list[str]] = []

    def __call__(self, command: Sequence[str]) -> tuple[int, str, str]:
        self.commands.append(list(command))
        if "--download-db-only" in command:
            return 0, "", ""
        if self.failures:
            self.failures -= 1
            return 1, "", "INFO pulling\nFATAL TOOMANYREQUESTS: rate limit\n"
        report = self.reports[command[-1]]
        return 0, report if isinstance(report, str) else json.dumps(report), ""

    def scanned(self) -> list[str]:
        return [c[-1] for c in self.commands if "--download-db-only" not in c]


def test_findings_keep_high_and_critical_once_each_with_their_fix() -> None:
    found = vulns.findings_in(ALPINE)
    assert [(f.id, f.package, f.fixed, f.severity) for f in found] == [
        ("CVE-2019-14697", "musl", "1.1.20-r5", "CRITICAL"),
        ("CVE-2019-14697", "musl-utils", "1.1.20-r5", "CRITICAL"),
    ]
    assert all(f.fixable for f in found)


def test_a_finding_without_a_fixed_version_is_not_fixable() -> None:
    report = {
        "Results": [
            {
                "Vulnerabilities": [
                    {
                        "VulnerabilityID": "CVE-2026-0001",
                        "PkgName": "stdlib",
                        "InstalledVersion": "1.25.1",
                        "Severity": "HIGH",
                    },
                    {
                        "VulnerabilityID": "CVE-2026-0001",
                        "PkgName": "stdlib",
                        "InstalledVersion": "1.25.1",
                        "FixedVersion": "",
                        "Severity": "HIGH",
                    },
                ]
            },
            {"Target": "no findings", "Vulnerabilities": None},
        ]
    }
    (finding,) = vulns.findings_in(report)
    assert not finding.fixable
    assert finding.describe() == "HIGH CVE-2026-0001 in stdlib 1.25.1 (no fix yet)"
    assert vulns.findings_in({"Results": None}) == ()


@pytest.mark.parametrize(
    ("reference", "name"),
    [
        (VALKEY, "valkey/valkey"),
        (POSTGRES_18, "postgres"),
        (QUAY, "quay.io/oauth2-proxy/oauth2-proxy"),
        (f"localhost:5000/team/app:1.0@{DIGEST}", "localhost:5000/team/app"),
        ("busybox:1.38.0", "busybox"),
    ],
)
def test_a_waiver_names_the_image_without_tag_and_digest(reference: str, name: str) -> None:
    assert vulns.image_name(reference) == name


def test_only_a_fixable_critical_fails_and_a_waiver_covers_its_image_only() -> None:
    findings = vulns.findings_in(ALPINE) + vulns.findings_in(DEBIAN)
    entry = vulns.Waiver("CVE-2019-14697", "valkey/valkey", REASON, date(2027, 1, 31))
    verdict = vulns.judge(VALKEY, findings, [entry])
    assert [f.id for f in verdict.failing] == ["CVE-2019-18224"]
    assert [(f.package, w) for f, w in verdict.waived] == [("musl", entry), ("musl-utils", entry)]
    other = vulns.judge(POSTGRES_18, findings, [entry])
    assert [f.id for f in other.failing] == ["CVE-2019-14697", "CVE-2019-14697", "CVE-2019-18224"]
    assert other.waived == ()


def test_a_high_finding_with_a_fix_is_reported_but_does_not_fail() -> None:
    high = vulns.Finding("CVE-2026-0002", "openssl", "3.5.0", "3.5.1", "HIGH")
    verdict = vulns.judge(VALKEY, (high,), [])
    assert verdict.failing == ()
    assert (verdict.count("HIGH"), verdict.count("CRITICAL"), verdict.fixable) == (1, 0, 1)


def test_kernel_headers_do_not_fail_and_use_no_waiver() -> None:
    headers = tuple(
        vulns.Finding("CVE-2026-0001", package, "6.8.0-151", "6.8.0-163", "CRITICAL")
        for package in ("linux-libc-dev", "kernel-headers", "kernel6.12-headers")
    )
    image = vulns.Finding("CVE-2026-0002", "linux-image-6.8.0", "151", "163", "CRITICAL")
    entry = vulns.Waiver("CVE-2026-0001", "valkey/valkey", REASON, date(2027, 1, 31))
    verdict = vulns.judge(VALKEY, (*headers, image), [entry])
    assert (verdict.failing, verdict.waived, verdict.headers) == ((image,), (), headers)
    assert (verdict.count("CRITICAL"), verdict.fixable) == (4, 4)
    assert vulns.unused([verdict], [entry]) == [entry]


def test_the_image_scan_and_the_vulns_module_leave_out_the_same_packages() -> None:
    named = [
        re.findall(r"^KERNEL_HEADERS = .+$", path.read_text(encoding="utf-8"), re.M)
        for path in (SCRIPT, AGENT)
    ]
    assert named[0] == named[1] and len(named[0]) == 1


def test_a_valid_waiver_file_loads() -> None:
    waivers, problems = vulns.load_waivers(waiver_file(waiver()), TODAY, ["valkey/valkey"])
    assert problems == []
    assert waivers == [vulns.Waiver("CVE-2019-14697", "valkey/valkey", REASON, date(2027, 1, 31))]


def test_the_committed_waiver_file_is_valid_for_the_pinned_images() -> None:
    templates = sorted((ROOT / "src" / "ayeops" / "modules").glob("*/compose.yaml.j2"))
    names = {
        vulns.image_name(line.split("image:", 1)[1].strip())
        for path in templates
        for line in path.read_text(encoding="utf-8").splitlines()
        if re.match(r"\s*image:\s*[^{\s]", line)
    }
    text = WAIVERS.read_text(encoding="utf-8")
    waivers, problems = vulns.load_waivers(text, TODAY, names)
    assert [p for p in problems if "expire" not in p] == []
    assert len(waivers) + len(problems) == len(json.loads(text)["waivers"])
    for entry in json.loads(text)["waivers"]:
        on_its_last_day = date.fromisoformat(entry["expires"])
        assert vulns.waiver_problems(entry, on_its_last_day, names) == []


@pytest.mark.parametrize(
    ("entry", "problem"),
    [
        (waiver(expires="2026-12-03"), "the waiver expired on 2026-12-03"),
        (waiver(expires="2027-03-05"), "more than 90 days away"),
        (waiver(expires="soon"), "is not a YYYY-MM-DD day"),
        (waiver(image="valkey/valkey:9.1.3"), "no built-in module pins"),
        (waiver(id="critical one"), "is not a vulnerability id"),
        (waiver(reason="upstream"), "say why the finding is accepted"),
        ({**waiver(), "until": "x"}, "exactly the keys"),
        ({**waiver(), "reason": 1}, "every value is a string"),
        ("CVE-2019-14697", "an entry is an object"),
    ],
)
def test_a_waiver_without_an_id_image_reason_or_a_near_expiry_is_refused(
    entry: Any, problem: str
) -> None:
    waivers, problems = vulns.load_waivers(waiver_file(entry), TODAY, ["valkey/valkey"])
    assert waivers == []
    assert len(problems) == 1 and problem in problems[0], problems


def test_a_waiver_may_run_exactly_ninety_days_and_expires_after_its_day() -> None:
    for expires in ("2026-12-04", "2027-03-04"):
        waivers, problems = vulns.load_waivers(
            waiver_file(waiver(expires=expires)), TODAY, ["valkey/valkey"]
        )
        assert problems == [] and len(waivers) == 1


@pytest.mark.parametrize(
    "text", ["[]", '{"ignore": []}', '{"waivers": {}}', "not json", '{"waivers": [], "x": 1}']
)
def test_the_waiver_file_has_one_shape(text: str) -> None:
    waivers, problems = vulns.load_waivers(text, TODAY, ["valkey/valkey"])
    assert waivers == [] and len(problems) == 1


def test_a_waiver_listed_twice_is_refused() -> None:
    waivers, problems = vulns.load_waivers(
        waiver_file(waiver(), waiver()), TODAY, ["valkey/valkey"]
    )
    assert len(waivers) == 1
    assert problems == ["CVE-2019-14697 in valkey/valkey: listed twice"]


def test_a_waiver_no_scanned_tag_needs_is_named_for_removal() -> None:
    entry = vulns.Waiver("CVE-2019-14697", "postgres", REASON, date(2027, 1, 31))
    clean = vulns.judge(POSTGRES_18, (), [entry])
    hit = vulns.judge(POSTGRES_14, vulns.findings_in(ALPINE), [entry])
    assert vulns.unused([clean, hit], [entry]) == []
    assert vulns.unused([clean], [entry]) == [entry]
    assert vulns.unused([vulns.judge(VALKEY, (), [])], [entry]) == []


def test_shards_split_the_sorted_images_without_overlap() -> None:
    images = [VALKEY, POSTGRES_18, POSTGRES_14, QUAY, TRIVY, VALKEY]
    parts = [vulns.shard(images, f"{index}/2") for index in (1, 2)]
    assert parts == [[TRIVY, POSTGRES_18, VALKEY], [POSTGRES_14, QUAY]]
    assert vulns.shard(images, "1/1") == sorted(set(images))
    for spec in ("0/4", "5/4", "1", "a/b", "1/0"):
        with pytest.raises(ValueError, match="is not a slice"):
            vulns.shard(images, spec)


def test_trivy_scans_the_remote_image_for_amd64_with_a_shared_database() -> None:
    command = vulns.scan_command(TRIVY, "/runner/trivy", VALKEY)
    assert command[:3] == ["docker", "run", "--rm"]
    assert command[command.index("--volume") + 1] == "/runner/trivy:/cache"
    start = command.index(TRIVY)
    assert command[start + 1] == "image"
    assert command[-1] == VALKEY
    assert command[command.index("--image-src") + 1] == "remote"
    assert command[command.index("--platform") + 1] == "linux/amd64"
    assert command[command.index("--scanners") + 1] == "vuln"
    assert command[command.index("--severity") + 1] == "CRITICAL,HIGH"
    assert command[command.index("--format") + 1] == "json"
    assert command[command.index("--cache-dir") + 1] == "/cache"
    assert "--skip-db-update" in command and "--ignore-unfixed" not in command
    for flag in ("--privileged", "--network", "/var/run/docker.sock"):
        assert not any(flag in part for part in command)
    database = vulns.database_command(TRIVY, "/runner/trivy")
    assert database[-1] == "--download-db-only" and "--skip-db-update" not in database


def test_main_downloads_the_database_once_and_scans_its_shard(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    waivers = tmp_path / "waivers.json"
    waivers.write_text(waiver_file(waiver()), encoding="utf-8")
    summary = tmp_path / "summary.md"
    summary.write_text("before\n", encoding="utf-8")
    docker = Docker({VALKEY: ALPINE, POSTGRES_18: {"Results": []}})
    argv = [
        *("--trivy", TRIVY, "--waivers", str(waivers), "--cache", "/c"),
        *("--shard", "1/1", "--summary", str(summary), "--today", "2026-12-04"),
        *(VALKEY, POSTGRES_18, VALKEY),
    ]
    assert vulns.main(argv, docker, no_sleep) == 0
    assert ["--download-db-only" in c for c in docker.commands] == [True, False, False]
    assert docker.scanned() == [POSTGRES_18, VALKEY]
    out = capsys.readouterr().out
    assert "| `valkey/valkey:9.1.3-alpine3.24` | 2 | 0 | 2 | 0 |" in out
    assert "| `postgres:18.6-alpine3.24` | 0 | 0 | 0 | 0 |" in out
    assert "#### Waived" in out and "waived until 2027-01-31" in out
    assert "#### Failing" not in out
    assert summary.read_text(encoding="utf-8") == "before\n" + out


def test_main_fails_on_a_fixable_critical_and_names_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    waivers = tmp_path / "waivers.json"
    waivers.write_text(waiver_file(), encoding="utf-8")
    argv = ["--trivy", TRIVY, "--waivers", str(waivers), "--cache", "/c", VALKEY]
    assert vulns.main(argv, Docker({VALKEY: DEBIAN}), no_sleep) == 1
    out = capsys.readouterr().out
    assert "| `valkey/valkey:9.1.3-alpine3.24` | 1 | 0 | 1 | 1 |" in out
    assert (
        "- `valkey/valkey:9.1.3-alpine3.24`: CRITICAL CVE-2019-18224 in libidn2-0 2.0.5-1 "
        "(fixed in 2.0.5-1+deb10u1)"
    ) in out


def test_main_passes_on_kernel_headers_and_counts_them_per_image(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    waivers = tmp_path / "waivers.json"
    waivers.write_text(waiver_file(), encoding="utf-8")
    entries = [
        {
            "VulnerabilityID": f"CVE-2026-000{number}",
            "PkgName": "linux-libc-dev",
            "InstalledVersion": "6.8.0-151.151",
            "FixedVersion": fixed,
            "Severity": "CRITICAL",
        }
        for number, fixed in enumerate(["6.8.0-163.163", "6.8.0-163.163", ""])
    ]
    docker = Docker({VALKEY: {"Results": [{"Vulnerabilities": entries}]}, QUAY: {}})
    argv = ["--trivy", TRIVY, "--waivers", str(waivers), "--cache", "/c", VALKEY, QUAY]
    assert vulns.main(argv, docker, no_sleep) == 0
    out = capsys.readouterr().out
    assert "| `valkey/valkey:9.1.3-alpine3.24` | 3 | 0 | 2 | 0 |" in out
    title = "#### Critical findings with a fix in kernel headers, which do not fail"
    line = "- `valkey/valkey:9.1.3-alpine3.24`: 2 in linux-libc-dev 6.8.0-151.151"
    assert out.endswith(f"{title}\n\n{line}\n\n")
    assert "#### Failing" not in out


def test_main_fails_on_an_expired_waiver_even_when_nothing_is_found(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    waivers = tmp_path / "waivers.json"
    waivers.write_text(waiver_file(waiver(expires="2026-12-01")), encoding="utf-8")
    argv = [
        *("--trivy", TRIVY, "--waivers", str(waivers), "--cache", "/c"),
        *("--today", "2026-12-04", VALKEY),
    ]
    assert vulns.main(argv, Docker({VALKEY: {"Results": []}}), no_sleep) == 1
    assert "the waiver expired on 2026-12-01" in capsys.readouterr().out


def test_main_retries_a_failed_scan_and_reports_an_image_it_cannot_scan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    waivers = tmp_path / "waivers.json"
    waivers.write_text(waiver_file(), encoding="utf-8")
    sleeps: list[float] = []
    argv = ["--trivy", TRIVY, "--waivers", str(waivers), "--cache", "/c", VALKEY]
    assert vulns.main(argv, Docker({VALKEY: ALPINE}, failures=2), sleeps.append) == 1
    assert sleeps == [15, 30]
    assert "#### Failing" in capsys.readouterr().out
    sleeps.clear()
    assert vulns.main(argv, Docker({VALKEY: ALPINE}, failures=3), sleeps.append) == 1
    captured = capsys.readouterr()
    assert sleeps == [15, 30]
    assert "valkey/valkey:9.1.3-alpine3.24: trivy exited 1: FATAL TOOMANYREQUESTS" in captured.out
    assert captured.err.count("attempt") == 3


def test_main_reports_output_that_is_not_a_report(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    waivers = tmp_path / "waivers.json"
    waivers.write_text(waiver_file(), encoding="utf-8")
    argv = ["--trivy", TRIVY, "--waivers", str(waivers), "--cache", "/c", VALKEY, QUAY]
    assert vulns.main(argv, Docker({VALKEY: "progress", QUAY: "[]"}), no_sleep) == 1
    out = capsys.readouterr().out
    assert "valkey/valkey:9.1.3-alpine3.24: trivy printed no JSON report" in out
    assert "quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine: the trivy report is not" in out


def test_main_scans_nothing_when_the_database_cannot_be_downloaded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    waivers = tmp_path / "waivers.json"
    waivers.write_text(waiver_file(), encoding="utf-8")

    def broken(command: Sequence[str]) -> tuple[int, str, str]:
        return 1, "", "FATAL db download failed"

    argv = ["--trivy", TRIVY, "--waivers", str(waivers), "--cache", "/c", VALKEY]
    assert vulns.main(argv, broken, no_sleep) == 1
    assert "vulnerability database: trivy exited 1: FATAL db download failed" in (
        capsys.readouterr().out
    )


@pytest.mark.parametrize("shard", ["0/4", "5/4", "x"])
def test_main_refuses_a_shard_outside_the_slices(tmp_path: Path, shard: str) -> None:
    argv = ["--trivy", TRIVY, "--waivers", "w", "--cache", "/c", "--shard", shard, VALKEY]
    with pytest.raises(SystemExit):
        vulns.main(argv, Docker({}), no_sleep)


def workflow() -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return data


def step_with(job: str, needle: str) -> dict[str, Any]:
    (step,) = [s for s in workflow()["jobs"][job]["steps"] if needle in s.get("run", "")]
    found: dict[str, Any] = step
    return found


def test_the_watch_runs_daily_by_hand_and_on_changes_to_what_it_audits() -> None:
    triggers = workflow()[True]
    assert re.fullmatch(r"\d+ \d+ \* \* \*", triggers["schedule"][0]["cron"])
    assert "workflow_dispatch" in triggers
    watched = {
        "uv.lock",
        "cloud/status/package-lock.json",
        "src/ayeops/modules/*/compose.yaml.j2",
        "ci/image_vulns.py",
        "ci/image_vulns_waivers.json",
        ".github/workflows/vulns.yml",
    }
    assert watched <= set(triggers["pull_request"]["paths"])
    assert triggers["push"]["paths"] == triggers["pull_request"]["paths"]
    assert workflow()["permissions"] == {"contents": "read"}
    assert not any("permissions" in job for job in workflow()["jobs"].values())


def test_pip_audit_is_pinned_and_reads_every_hashed_package_of_the_lock() -> None:
    run = step_with("python", "pip-audit")["run"]
    assert "uv export --frozen --no-emit-project --all-groups" in run
    assert re.search(r"\buvx pip-audit==\d+\.\d+\.\d+ ", run)
    assert "--require-hashes" in run


def test_npm_audit_fails_on_high_and_keeps_the_dev_dependencies() -> None:
    job = workflow()["jobs"]["npm"]
    assert job["defaults"]["run"]["working-directory"] == "cloud/status"
    run = step_with("npm", "npm audit")["run"]
    assert "--audit-level=high" in run
    assert "--omit" not in run and "--production" not in run


def test_the_image_scan_runs_the_trivy_pin_of_the_vulns_module() -> None:
    step = step_with("images", "image_vulns.py")
    template = (ROOT / "src" / "ayeops" / "modules" / "vulns" / "compose.yaml.j2").read_text(
        encoding="utf-8"
    )
    pin = re.search(r"image:\s*(aquasec/trivy:\S+)", template)
    assert pin is not None
    assert step["env"]["TRIVY"] == pin.group(1)
    assert "python -I ci/image_digest.py --list" in step["run"]
    assert "src/ayeops/modules/*/compose.yaml.j2" in step["run"]
    assert "--waivers ci/image_vulns_waivers.json" in step["run"]
    assert '--summary "$GITHUB_STEP_SUMMARY"' in step["run"]


def test_the_image_shards_cover_every_slice_and_do_not_stop_each_other() -> None:
    job = workflow()["jobs"]["images"]
    shards = job["strategy"]["matrix"]["shard"]
    assert job["strategy"]["fail-fast"] is False
    assert shards == list(range(1, len(shards) + 1))
    step = step_with("images", "image_vulns.py")
    assert step["env"]["SHARD"] == "${{ matrix.shard }}"
    assert f'--shard "$SHARD/{len(shards)}"' in step["run"]
