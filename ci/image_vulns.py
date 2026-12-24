#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

SEVERITIES = ("CRITICAL", "HIGH")
BLOCKING = "CRITICAL"
KERNEL_HEADERS = re.compile(r"linux-libc-dev|kernel(\d+\.\d+)?-headers")
LONGEST_WAIVER_DAYS = 90
ENTRY_KEYS = frozenset({"id", "image", "reason", "expires"})
VULNERABILITY_ID = re.compile(r"^[A-Z][A-Z0-9]*-[A-Za-z0-9][A-Za-z0-9:._-]*$")
SHARD = re.compile(r"^(?P<index>[1-9][0-9]*)/(?P<count>[1-9][0-9]*)$")
SHORTEST_REASON = 20
TRIES = 3
TIMEOUT = 1200
PLATFORM = "linux/amd64"

Outcome = tuple[int, str, str]
Run = Callable[[Sequence[str]], Outcome]
Sleep = Callable[[float], None]


@dataclass(frozen=True)
class Finding:
    id: str
    package: str
    installed: str
    fixed: str
    severity: str

    @property
    def fixable(self) -> bool:
        return bool(self.fixed)

    def describe(self) -> str:
        fix = f"fixed in {self.fixed}" if self.fixed else "no fix yet"
        return f"{self.severity} {self.id} in {self.package} {self.installed} ({fix})"


@dataclass(frozen=True)
class Waiver:
    id: str
    image: str
    reason: str
    expires: date


@dataclass(frozen=True)
class Verdict:
    image: str
    findings: tuple[Finding, ...]
    failing: tuple[Finding, ...]
    waived: tuple[tuple[Finding, Waiver], ...]
    headers: tuple[Finding, ...] = ()

    def count(self, severity: str) -> int:
        return sum(1 for finding in self.findings if finding.severity == severity)

    @property
    def fixable(self) -> int:
        return sum(1 for finding in self.findings if finding.fixable)


def image_name(reference: str) -> str:
    name = reference.partition("@")[0]
    head, slash, last = name.rpartition("/")
    return f"{head}{slash}{last.partition(':')[0]}"


def image_tagged(reference: str) -> str:
    return reference.partition("@")[0]


def findings_in(report: Mapping[str, Any]) -> tuple[Finding, ...]:
    found: dict[tuple[str, str, str], Finding] = {}
    for result in report.get("Results") or []:
        for vulnerability in result.get("Vulnerabilities") or []:
            severity = vulnerability.get("Severity", "")
            if severity not in SEVERITIES:
                continue
            finding = Finding(
                id=vulnerability["VulnerabilityID"],
                package=vulnerability.get("PkgName", ""),
                installed=vulnerability.get("InstalledVersion", ""),
                fixed=vulnerability.get("FixedVersion") or "",
                severity=severity,
            )
            found[(finding.id, finding.package, finding.installed)] = finding
    return tuple(
        sorted(
            found.values(),
            key=lambda f: (SEVERITIES.index(f.severity), f.id, f.package, f.installed),
        )
    )


def waiver_problems(entry: Any, today: date, pinned: Iterable[str]) -> list[str]:
    if not isinstance(entry, dict):
        return [f"{entry!r}: an entry is an object with {', '.join(sorted(ENTRY_KEYS))}"]
    label = f"{entry.get('id', '?')} in {entry.get('image', '?')}"
    if set(entry) != ENTRY_KEYS:
        return [f"{label}: an entry has exactly the keys {', '.join(sorted(ENTRY_KEYS))}"]
    if not all(isinstance(entry[key], str) for key in ENTRY_KEYS):
        return [f"{label}: every value is a string"]
    problems = []
    if not VULNERABILITY_ID.match(entry["id"]):
        problems.append(f"{label}: {entry['id']!r} is not a vulnerability id such as CVE-2026-1234")
    if entry["image"] not in set(pinned):
        problems.append(
            f"{label}: no built-in module pins {entry['image']!r}; name the image without "
            "tag and digest, or remove the entry"
        )
    if len(entry["reason"].strip()) < SHORTEST_REASON:
        problems.append(f"{label}: say why the finding is accepted and what it waits for")
    try:
        expires = date.fromisoformat(entry["expires"])
    except ValueError:
        return [*problems, f"{label}: expires {entry['expires']!r} is not a YYYY-MM-DD day"]
    if expires < today:
        problems.append(
            f"{label}: the waiver expired on {expires}; check the finding again, then bump the "
            "image, renew the entry with a new reason or remove it"
        )
    elif (expires - today).days > LONGEST_WAIVER_DAYS:
        problems.append(
            f"{label}: expires {expires} is more than {LONGEST_WAIVER_DAYS} days away; "
            "a waiver is looked at again at least that often"
        )
    return problems


def load_waivers(text: str, today: date, pinned: Iterable[str]) -> tuple[list[Waiver], list[str]]:
    try:
        data = json.loads(text)
    except ValueError as error:
        return [], [f"the waiver file is not JSON: {error}"]
    if (
        not isinstance(data, dict)
        or set(data) != {"waivers"}
        or not isinstance(data["waivers"], list)
    ):
        return [], ['the waiver file is one object, {"waivers": [entries]}']
    names = sorted(set(pinned))
    waivers: list[Waiver] = []
    problems: list[str] = []
    seen: set[tuple[str, str]] = set()
    for entry in data["waivers"]:
        found = waiver_problems(entry, today, names)
        if found:
            problems += found
            continue
        key = (entry["id"], entry["image"])
        if key in seen:
            problems.append(f"{key[0]} in {key[1]}: listed twice")
            continue
        seen.add(key)
        waivers.append(
            Waiver(
                entry["id"], entry["image"], entry["reason"], date.fromisoformat(entry["expires"])
            )
        )
    return waivers, problems


def judge(image: str, findings: tuple[Finding, ...], waivers: Iterable[Waiver]) -> Verdict:
    by_id = {waiver.id: waiver for waiver in waivers if waiver.image == image_name(image)}
    failing: list[Finding] = []
    waived: list[tuple[Finding, Waiver]] = []
    headers: list[Finding] = []
    for finding in findings:
        if finding.severity != BLOCKING or not finding.fixable:
            continue
        if KERNEL_HEADERS.fullmatch(finding.package):
            headers.append(finding)
        elif finding.id in by_id:
            waived.append((finding, by_id[finding.id]))
        else:
            failing.append(finding)
    return Verdict(image, findings, tuple(failing), tuple(waived), tuple(headers))


def unused(verdicts: Sequence[Verdict], waivers: Iterable[Waiver]) -> list[Waiver]:
    scanned = {image_name(verdict.image) for verdict in verdicts}
    used = {waiver for verdict in verdicts for _, waiver in verdict.waived}
    return [waiver for waiver in waivers if waiver.image in scanned and waiver not in used]


def shard(images: Sequence[str], spec: str) -> list[str]:
    match = SHARD.match(spec)
    if not match or int(match["index"]) > int(match["count"]):
        raise ValueError(f"{spec!r} is not a slice such as 1/4")
    ordered = sorted(set(images))
    return ordered[int(match["index"]) - 1 :: int(match["count"])]


def docker_user() -> list[str]:
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if getuid is None or getgid is None:
        return []
    return ["--user", f"{getuid()}:{getgid()}"]


def trivy(trivy_image: str, cache: str, arguments: Sequence[str]) -> list[str]:
    return [
        "docker",
        "run",
        "--rm",
        *docker_user(),
        "--env",
        "HOME=/tmp",
        "--volume",
        f"{cache}:/cache",
        trivy_image,
        "image",
        "--cache-dir",
        "/cache",
        "--quiet",
        *arguments,
    ]


def database_command(trivy_image: str, cache: str) -> list[str]:
    return trivy(trivy_image, cache, ["--download-db-only"])


def scan_command(trivy_image: str, cache: str, image: str, platform: str = PLATFORM) -> list[str]:
    return trivy(
        trivy_image,
        cache,
        [
            "--image-src",
            "remote",
            "--platform",
            platform,
            "--scanners",
            "vuln",
            "--severity",
            ",".join(SEVERITIES),
            "--skip-db-update",
            "--format",
            "json",
            image,
        ],
    )


def subprocess_run(command: Sequence[str]) -> Outcome:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return 124, "", f"no answer within {TIMEOUT} seconds"
    except OSError as error:
        return 127, "", str(error)
    return done.returncode, done.stdout, done.stderr


def last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "no output"


def attempt(command: Sequence[str], run: Run, sleep: Sleep, what: str) -> str:
    error = ""
    for number in range(1, TRIES + 1):
        code, out, err = run(command)
        if code == 0:
            return out
        error = f"{what}: trivy exited {code}: {last_line(err)}"
        print(f"{error}, attempt {number}", file=sys.stderr)
        if number < TRIES:
            sleep(number * 15)
    raise RuntimeError(error)


def scan(image: str, trivy_image: str, cache: str, run: Run, sleep: Sleep) -> tuple[Finding, ...]:
    out = attempt(scan_command(trivy_image, cache, image), run, sleep, image_tagged(image))
    try:
        report = json.loads(out)
    except ValueError as error:
        raise RuntimeError(f"{image_tagged(image)}: trivy printed no JSON report") from error
    if not isinstance(report, dict):
        raise RuntimeError(f"{image_tagged(image)}: the trivy report is not an object")
    return findings_in(report)


def table(verdicts: Sequence[Verdict]) -> list[str]:
    lines = [
        "| image | critical | high | fixable | failing |",
        "|---|---:|---:|---:|---:|",
    ]
    for verdict in verdicts:
        lines.append(
            f"| `{image_tagged(verdict.image)}` | {verdict.count('CRITICAL')} | "
            f"{verdict.count('HIGH')} | {verdict.fixable} | {len(verdict.failing)} |"
        )
    return lines


def summary(
    title: str,
    verdicts: Sequence[Verdict],
    left: Sequence[Waiver],
    problems: Sequence[str],
) -> str:
    lines = [f"### {title}", "", *table(verdicts), ""]
    failing = [
        f"- `{image_tagged(v.image)}`: {finding.describe()}"
        for v in verdicts
        for finding in v.failing
    ]
    if failing:
        lines += ["#### Failing: a critical finding with a fix and no waiver", "", *failing, ""]
    waived = [
        f"- `{image_tagged(v.image)}`: {finding.describe()}; waived until {waiver.expires}: "
        f"{waiver.reason}"
        for v in verdicts
        for finding, waiver in v.waived
    ]
    if waived:
        lines += ["#### Waived", "", *waived, ""]
    headers = [
        f"- `{image_tagged(v.image)}`: {count} in {package} {installed}"
        for v in verdicts
        for (package, installed), count in sorted(
            Counter((f.package, f.installed) for f in v.headers).items()
        )
    ]
    if headers:
        lines += [
            "#### Critical findings with a fix in kernel headers, which do not fail",
            "",
            *headers,
            "",
        ]
    if left:
        lines += [
            "#### Waivers that match no finding any more (remove them)",
            "",
            *[f"- {waiver.id} in `{waiver.image}`" for waiver in left],
            "",
        ]
    if problems:
        lines += ["#### Problems", "", *[f"- {problem}" for problem in problems], ""]
    return "\n".join(lines)


def run_scans(args: argparse.Namespace, run: Run, sleep: Sleep, today: date) -> int:
    images = sorted(set(args.images))
    names = [image_name(image) for image in images]
    waivers, problems = load_waivers(Path(args.waivers).read_text(encoding="utf-8"), today, names)
    picked = shard(images, args.shard)
    verdicts: list[Verdict] = []
    if picked:
        try:
            attempt(database_command(args.trivy, args.cache), run, sleep, "vulnerability database")
        except RuntimeError as error:
            problems.append(str(error))
            picked = []
    for image in picked:
        try:
            verdicts.append(judge(image, scan(image, args.trivy, args.cache, run, sleep), waivers))
        except RuntimeError as error:
            problems.append(str(error))
    left = unused(verdicts, waivers)
    text = summary(
        f"Vulnerabilities in the pinned images, shard {args.shard}", verdicts, left, problems
    )
    print(text)
    if args.summary:
        with Path(args.summary).open("a", encoding="utf-8") as handle:
            handle.write(text + "\n")
    failed = any(verdict.failing for verdict in verdicts) or bool(problems)
    return 1 if failed else 0


def arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Scan pinned images with Trivy, print a table of high and critical findings, fail on "
            "a critical one with a fix that no waiver covers, kernel headers aside"
        )
    )
    parser.add_argument("images", nargs="+", help="every pinned image, name:tag@sha256:digest")
    parser.add_argument("--trivy", required=True, help="the Trivy image to run, pinned")
    parser.add_argument("--waivers", required=True, help="the waiver file, JSON")
    parser.add_argument("--cache", required=True, help="a directory for the Trivy database")
    parser.add_argument("--shard", default="1/1", help="scan the Nth of M slices, 1/1 for all")
    parser.add_argument("--summary", help="append the Markdown summary to this file too")
    parser.add_argument("--today", type=date.fromisoformat, help="the day for waiver expiry")
    args = parser.parse_args(argv)
    try:
        shard([], args.shard)
    except ValueError as error:
        parser.error(f"--shard {error}")
    return args


def main(
    argv: Sequence[str] | None = None,
    run: Run = subprocess_run,
    sleep: Sleep = time.sleep,
) -> int:
    args = arguments(argv)
    today = args.today or datetime.now(UTC).date()
    return run_scans(args, run, sleep, today)


if __name__ == "__main__":
    sys.exit(main())
