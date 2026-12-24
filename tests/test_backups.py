from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from ayeops.backups import (
    HOST_ROOT,
    CronError,
    Job,
    backup_units,
    backups_context,
    backups_problems,
    builtin_jobs,
    copy_lag,
    database_problems,
    dumps_context,
    grace_seconds,
    job_ages,
    known_databases,
    longest_gap,
    manifest_jobs,
    max_age,
    metrics_backup_problems,
    metrics_backup_warnings,
    metrics_settings,
    on_calendar,
    parse_cron,
    shell_command,
    unit_files,
)
from ayeops.deploy import REMOTE_ROOT
from ayeops.permissions import credentials
from ayeops.registry import MODULES_DIR, Module, load_modules
from ayeops.render import grafana_rules, host_compose, render_tree
from tests.conftest import (
    WAIT,
    manifest_from,
    pinned,
    render_once,
    rules_hit,
    tag_of,
    warnings_hit,
)

RUN = MODULES_DIR / "backups" / "files" / "backup_run.sh"
JOBS = MODULES_DIR / "backups" / "files" / "backup_jobs.sh"
UTC = ZoneInfo("UTC")
BERLIN = ZoneInfo("Europe/Berlin")
HOUR = 3600
DAY = 86400


@pytest.fixture(autouse=True)
def fresh_copy_lag() -> None:
    copy_lag.cache_clear()


def backups(data: dict[str, Any]) -> dict[str, Any]:
    settings: dict[str, Any] = data["hosts"]["edge"]["modules"]["backups"]
    return settings


def job(data: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = backups(data)["jobs"]["acme-db"]
    return found


def gap(schedule: str, zone: ZoneInfo = UTC) -> int | None:
    return longest_gap(parse_cron(schedule), zone)


def test_a_field_takes_numbers_ranges_lists_and_steps() -> None:
    cron = parse_cron("0,30 */6 1-5 1-12/3 1,3-5")
    assert cron.minutes == {0, 30}
    assert cron.hours == {0, 6, 12, 18}
    assert cron.days == {1, 2, 3, 4, 5}
    assert cron.months == {1, 4, 7, 10}
    assert cron.weekdays == {1, 3, 4, 5}
    assert (cron.any_day, cron.any_weekday) == (False, False)


def test_a_number_with_a_step_runs_from_that_number_to_the_end_of_the_range() -> None:
    assert parse_cron("10/20 * * * *").minutes == {10, 30, 50}
    assert parse_cron("* * * * *").weekdays == set(range(7))


def test_sunday_is_both_zero_and_seven() -> None:
    assert parse_cron("0 0 * * 7").weekdays == {0}
    assert parse_cron("0 0 * * 5-7").weekdays == {5, 6, 0}


def test_a_step_on_a_star_still_counts_as_unrestricted_like_cron_does() -> None:
    cron = parse_cron("0 0 */2 * 1")
    assert cron.any_day
    assert not cron.any_weekday


@pytest.mark.parametrize(
    ("schedule", "where"),
    [
        ("0 4 * *", "has 4 fields"),
        ("0 4 * * * *", "has 6 fields"),
        ("60 4 * * *", "minute"),
        ("0 24 * * *", "hour"),
        ("0 4 0 * *", "day of month"),
        ("0 4 32 * *", "day of month"),
        ("0 4 * 13 *", "month"),
        ("0 4 * * 8", "day of week"),
        ("5-1 * * * *", "minute"),
        ("*/0 * * * *", "at least 1"),
        ("a * * * *", "not a number"),
        ("1- * * * *", "not a number"),
        ("100 * * * *", "not a number"),
        (", * * * *", "not a number"),
    ],
)
def test_a_schedule_outside_cron_is_refused_with_the_field(schedule: str, where: str) -> None:
    with pytest.raises(CronError, match=where):
        parse_cron(schedule)


@pytest.mark.parametrize(
    ("schedule", "seconds"),
    [
        ("30 4 * * *", DAY),
        ("0 */6 * * *", 6 * HOUR),
        ("*/5 * * * *", 300),
        ("0 1,23 * * *", 22 * HOUR),
        ("15 2 * * 1-5", 3 * DAY),
        ("0 0 * * 1", 7 * DAY),
        ("0 0 * * 0", 7 * DAY),
        ("0 3 1 * *", 31 * DAY),
        ("0 0 1 1 *", 366 * DAY),
        ("0 0 */2 * *", 2 * DAY),
        ("0 0 1 * 1", 7 * DAY),
    ],
)
def test_the_longest_gap_between_two_starts(schedule: str, seconds: int) -> None:
    assert gap(schedule) == seconds


def test_day_of_month_and_day_of_week_combine_with_or_when_both_are_restricted() -> None:
    cron = parse_cron("0 0 13 * 5")
    friday_the_twelfth = parse_cron("0 0 * * 5")
    assert gap("0 0 13 * 5") == gap("0 0 * * 5") == 7 * DAY
    assert cron.matches(date(2027, 1, 13))
    assert friday_the_twelfth.matches(date(2027, 2, 12))
    assert cron.matches(date(2027, 2, 12))


def test_the_night_the_clocks_go_back_makes_a_daily_job_wait_25_hours() -> None:
    assert gap("30 4 * * *", BERLIN) == 25 * HOUR
    assert gap("30 2 * * *", BERLIN) == 25 * HOUR


def test_an_hourly_job_waits_two_hours_across_the_hour_the_clocks_go_back() -> None:
    assert gap("0 * * * *", UTC) == HOUR
    assert gap("0 * * * *", BERLIN) == 2 * HOUR


def test_a_schedule_that_fires_less_than_twice_in_four_years_has_no_gap() -> None:
    assert gap("0 0 30 2 *") is None
    assert gap("0 0 29 2 *") is None
    assert gap("0,30 0 29 2 *") is None
    assert gap("0 0 31 12 *") == 366 * DAY


@pytest.mark.parametrize(
    ("schedule", "zone", "settle", "seconds"),
    [
        ("30 4 * * *", "UTC", 900, HOUR),
        ("0 6 * * *", "UTC", 900, 23 * HOUR + 1800),
        ("30 5 * * *", "UTC", 0, 0),
        ("30 5 * * *", "UTC", 60, DAY),
        ("0 */6 * * *", "UTC", 0, 5 * HOUR + 1800),
        ("0,20 5 * * *", "UTC", 900, 1800),
        ("0 5 * * 1-5", "UTC", 0, 2 * DAY + 1800),
        ("0 5 * * 0", "UTC", 0, 6 * DAY + 1800),
        ("0 5 1 * *", "UTC", 0, 30 * DAY + 1800),
        ("0 0 1 1 *", "UTC", 0, 365 * DAY + 5 * HOUR + 1800),
        ("30 4 * * *", "Asia/Tokyo", 0, 10 * HOUR),
        ("30 22 * * *", "America/New_York", 0, 3 * HOUR),
        ("30 4 * * *", "Europe/Berlin", 0, 3 * HOUR),
    ],
)
def test_the_oldest_a_dump_gets_until_its_daily_copy(
    schedule: str, zone: str, settle: int, seconds: int
) -> None:
    assert copy_lag(schedule, zone, 330, "UTC", settle) == seconds


def test_a_job_that_never_starts_has_no_age_at_its_copy() -> None:
    assert copy_lag("0 0 30 2 *", "UTC", 330, "UTC", 0) is None


def test_the_copy_follows_its_own_zone() -> None:
    assert copy_lag("0 0 * * *", "UTC", 330, "Asia/Tokyo", 0) == 20 * HOUR + 1800
    assert copy_lag("30 4 * * *", "Europe/Berlin", 330, "Europe/Berlin", 900) == HOUR


def test_the_age_is_the_longest_gap_plus_grace_two_hours_by_default() -> None:
    assert max_age({"schedule": "30 4 * * *"}, "UTC") == DAY + 2 * HOUR
    assert max_age({"schedule": "30 4 * * *", "grace": "1h"}, "Europe/Berlin") == 26 * HOUR
    assert max_age({"schedule": "*/5 * * * *", "grace": "10m"}, "UTC") == 900
    assert max_age({"schedule": "0 0 30 2 *"}, "UTC") is None


def test_grace_is_minutes_or_hours() -> None:
    assert grace_seconds("45m") == 2700
    assert grace_seconds("3h") == 3 * HOUR
    with pytest.raises(ValueError, match="minutes or hours"):
        grace_seconds("2d")


def test_jobs_whose_schedule_does_not_resolve_are_left_out_of_the_declaration() -> None:
    settings = {
        "timezone": "UTC",
        "jobs": {
            "b-files": {"schedule": "0 */6 * * *", "grace": "30m"},
            "a-db": {"schedule": "0 3 * * *"},
            "broken": {"schedule": "61 3 * * *"},
            "never": {"schedule": "0 0 30 2 *"},
        },
    }
    assert job_ages(manifest_jobs(settings)) == {
        "a-db": DAY + 2 * HOUR,
        "b-files": 6 * HOUR + 1800,
    }
    assert job_ages(manifest_jobs({**settings, "timezone": "Mars/Base"})) == {}
    context = backups_context({"backups": settings})
    assert context["jobs"] == f"a-db={DAY + 2 * HOUR} b-files={6 * HOUR + 1800}"
    assert context["ages"] == {"a-db": DAY + 2 * HOUR, "b-files": 6 * HOUR + 1800}
    assert context["rpo"] == ""
    assert backups_context({"node": {}}) == {}


def test_an_rpo_shorter_than_the_age_of_a_job_becomes_its_age() -> None:
    settings = {
        "jobs": {
            "a-db": {"schedule": "0 3 * * *"},
            "b-files": {"schedule": "0 */6 * * *"},
            "c-logs": {"schedule": "0 1 * * *"},
        }
    }
    rpos = {"a-db": HOUR, "b-files": DAY, "gone": 60}
    context = backups_context({"backups": settings}, rpos)
    assert context == {
        "ages": {"a-db": HOUR, "b-files": 8 * HOUR, "c-logs": DAY + 2 * HOUR},
        "jobs": f"a-db={HOUR} b-files={8 * HOUR} c-logs={DAY + 2 * HOUR}",
        "rpo": f"a-db={HOUR} b-files={DAY}",
    }
    assert manifest_jobs(settings)[0] == Job("a-db", "0 3 * * *", "UTC")
    assert {job.timezone for job in manifest_jobs({**settings, "timezone": ""})} == {"UTC"}


def test_the_example_declares_its_dump_and_passes_the_rules(data: dict[str, Any]) -> None:
    assert job(data)["schedule"] == "30 4 * * *"
    assert backups_problems(manifest_from(data)) == []
    assert rules_hit(data) == set()


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "min_bytes": 1000}}),
        (
            "jobs",
            {"a": {"schedule": "0 4 * * *", "command": "x", "output": "/a", "min_bytes": 0}},
        ),
        ("jobs", {}),
        ("jobs", {"Acme": {"schedule": "0 4 * * *"}}),
        ("jobs", {"9db": {"schedule": "0 4 * * *"}}),
        ("jobs", {"acme-db": {}}),
        ("jobs", {"acme-db": {"schedule": "@daily"}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * MON"}}),
        ("jobs", {"acme-db": {"schedule": "0  4 * * *"}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "grace": "2d"}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "grace": "0h"}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "command": "pg_dump"}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "output": "/var/backups/a.dump"}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "command": "x", "output": "a.dump"}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "command": "x", "output": '/a".dump'}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "command": "x", "output": "/a`id`"}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "command": "x", "output": "/a\\b"}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "command": "a\nb", "output": "/a"}}),
        ("jobs", {"acme-db": {"schedule": "0 4 * * *", "command": "", "output": "/a"}}),
        ("interval", 10),
        ("timezone", "Europe Berlin"),
        ("unknown", True),
    ],
)
def test_settings_outside_the_schema_are_rejected(
    data: dict[str, Any], setting: str, value: Any
) -> None:
    backups(data)[setting] = value
    assert rules_hit(data) == {"module-settings"}


def test_a_host_without_jobs_of_its_own_needs_no_textfile_directory(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    data["hosts"]["edge"]["modules"]["backups"] = {}
    del data["hosts"]["edge"]["modules"]["node"]["textfile_dir"]
    del data["services"]["acme-db"]["data"]
    assert rules_hit(data) == set()
    assert services(data, modules)["backup-jobs"]["environment"]["AYE_BACKUP_JOBS"] == ""


@pytest.mark.parametrize("schedule", ["60 4 * * *", "0 4 31 2 *", "5-1 * * * *", "*/0 4 * * *"])
def test_a_schedule_that_is_not_cron_or_never_repeats_fails_backup_schedule(
    data: dict[str, Any], schedule: str
) -> None:
    job(data)["schedule"] = schedule
    assert rules_hit(data) == {"backup-schedule"}
    (problem,) = backups_problems(manifest_from(data))
    assert problem[0] == "hosts.edge.modules.backups.jobs.acme-db.schedule"


def test_an_unknown_zone_is_left_to_the_timezone_rule(data: dict[str, Any]) -> None:
    backups(data)["timezone"] = "Mars/Base"
    assert rules_hit(data) == {"timezone"}


def test_a_job_without_a_zone_is_checked_in_the_manifest_zone_unless_it_is_unknown(
    data: dict[str, Any],
) -> None:
    del backups(data)["timezone"]
    job(data)["schedule"] = "0 4 31 2 *"
    data["timezone"] = "Mars/Base"
    assert backups_problems(manifest_from(data)) == []
    data["timezone"] = "Asia/Tokyo"
    assert [problem[1] for problem in backups_problems(manifest_from(data))] == ["backup-schedule"]


def test_the_jobs_take_the_manifest_zone_without_their_own(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    del backups(data)["timezone"]
    data["timezone"] = "UTC"
    service = services(data, modules)["backup-jobs"]
    assert service["environment"]["AYE_BACKUP_JOBS"] == f"acme-db={DAY + HOUR}"


def test_the_dump_jobs_need_the_host_textfile_directory(data: dict[str, Any]) -> None:
    del data["hosts"]["edge"]["modules"]["node"]["textfile_dir"]
    assert rules_hit(data) == {"backup-textfile"}
    assert backups_problems(manifest_from(data)) == [
        (
            "hosts.edge.modules.backups",
            "backup-textfile",
            "the dump jobs of the manifest run on the host and write their metrics into the node"
            " textfile directory: set node.textfile_dir on this host",
        )
    ]
    data["hosts"]["edge"]["modules"]["node"] = {}
    assert rules_hit(data) == {"backup-textfile"}


def test_backups_needs_node(data: dict[str, Any]) -> None:
    del data["hosts"]["edge"]["modules"]["node"]
    assert "module-requires" in rules_hit(data)


def services(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, Any]:
    result: dict[str, Any] = host_compose(manifest_from(data), "edge", modules)["services"]
    return result


def test_the_declaration_service_writes_into_the_host_textfile_directory_without_privileges(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    service = services(data, modules)["backup-jobs"]
    assert tag_of(service["image"]) == pinned("backups", "busybox")
    assert service["command"] == ["sh", "/backups/backup_jobs.sh"]
    assert service["network_mode"] == "none"
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert "ports" not in service
    assert service["environment"] == {
        "AYE_TEXTFILE_DIR": "/textfile",
        "AYE_BACKUP_JOBS": f"acme-db={26 * HOUR}",
        "AYE_BACKUP_RPO": f"acme-db={27 * HOUR}",
        "AYE_BACKUP_INTERVAL": "300",
    }
    assert "/var/lib/ayeops/textfile:/textfile" in service["volumes"]
    assert "./backups/backup_jobs.sh:/backups/backup_jobs.sh:ro" in service["volumes"]
    assert "-mmin -16" in service["healthcheck"]["test"][1]


def test_the_wrapper_and_the_declaration_ship_next_to_the_compose_file(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = render_tree(manifest_from(data), modules)
    assert tree["edge/backups/backup_run.sh"] == RUN.read_text(encoding="utf-8")
    assert tree["edge/backups/backup_jobs.sh"] == JOBS.read_text(encoding="utf-8")
    assert "central/backups/backup_run.sh" not in tree


def backup_rules(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, Any]:
    groups = grafana_rules(manifest_from(data), modules)["groups"]
    return {r["uid"]: r for g in groups if g["name"] == "backups" for r in g["rules"]}


def test_a_failed_run_warns_and_a_missing_run_is_critical_also_on_silence(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    found = backup_rules(data, modules)
    assert set(found) == {"aye-backup-failed", "aye-backup-missing"}
    failed, missing = found["aye-backup-failed"], found["aye-backup-missing"]
    assert failed["labels"]["severity"] == "warning"
    assert failed["noDataState"] == "OK"
    assert missing["labels"]["severity"] == "critical"
    assert missing["noDataState"] == "Alerting"
    for rule in found.values():
        assert rule["annotations"]["runbook_url"].endswith(".md")
        assert "on (host, project, group, backup)" in rule["data"][0]["model"]["expr"]
        assert "ayeops_backup_max_age_seconds" in rule["data"][0]["model"]["expr"]


def test_the_missing_run_counts_from_the_last_success_or_else_from_the_declaration(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    expr = backup_rules(data, modules)["aye-backup-missing"]["data"][0]["model"]["expr"]
    success = expr.index("ayeops_backup_last_success_timestamp_seconds")
    fallback = expr.index(" or ")
    declared = expr.index("ayeops_backup_declared_timestamp_seconds")
    assert success < fallback < declared
    assert "time() - (" in expr
    assert "> bool on (host, project, group, backup)" in expr
    failed = backup_rules(data, modules)["aye-backup-failed"]["data"][0]["model"]["expr"]
    assert "ayeops_backup_last_run_success == bool 0" in failed
    assert ") and on (host, project, group, backup) ayeops_backup_max_age_seconds" in failed


def test_without_the_module_no_backup_rule_is_rendered(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    del data["hosts"]["edge"]["modules"]["backups"]
    assert backup_rules(data, modules) == {}


def test_both_alerts_have_a_runbook() -> None:
    root = Path(__file__).resolve().parents[1] / "docs" / "runbooks"
    assert (root / "backup-failed.md").is_file()
    assert (root / "backup-missing.md").is_file()


def shell() -> str:
    found = shutil.which("sh")
    if found is None:
        pytest.skip("no POSIX shell")
    return found


def metrics(path: Path) -> dict[str, str]:
    found = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, _, value = line.rpartition(" ")
        found[key] = value
    return found


def wrapped(
    tmp_path: Path, *command: str, output: Path | None = None, name: str = "acme-db"
) -> subprocess.CompletedProcess[str]:
    textfile = tmp_path / "textfile"
    textfile.mkdir(exist_ok=True)
    out = output or tmp_path / "acme.dump"
    argv = [shell(), str(RUN), "-d", textfile.as_posix(), "-o", out.as_posix(), name, *command]
    return subprocess.run(argv, capture_output=True, text=True, timeout=WAIT, check=False)


def job_file(tmp_path: Path, name: str = "acme-db") -> Path:
    return tmp_path / "textfile" / f"ayeops_backup_job_{name}.prom"


def key(metric: str, name: str = "acme-db") -> str:
    return f'ayeops_backup_{metric}{{backup="{name}"}}'


def writes(path: Path, text: str = "PGDMP-dump") -> list[str]:
    return [shell(), "-c", f'printf %s "{text}" > "$1"', "dump", path.as_posix()]


def test_a_successful_run_reports_start_end_success_size_and_duration(tmp_path: Path) -> None:
    before = int(time.time())
    out = tmp_path / "acme.dump"
    result = wrapped(tmp_path, *writes(out))
    after = int(time.time())
    assert result.returncode == 0, result.stderr
    found = metrics(job_file(tmp_path))
    start = int(found[key("last_start_timestamp_seconds")])
    end = int(found[key("last_end_timestamp_seconds")])
    assert before <= start <= end <= after
    assert found[key("last_duration_seconds")] == str(end - start)
    assert found[key("last_size_bytes")] == "10"
    assert found[key("last_exit_code")] == "0"
    assert found[key("last_run_success")] == "1"
    assert found[key("running")] == "0"
    assert found[key("last_success_timestamp_seconds")] == str(end)
    assert len(found) == 8
    assert not list((tmp_path / "textfile").glob("*.prom.*"))


def test_a_failed_run_keeps_the_last_success_and_passes_the_exit_code_on(tmp_path: Path) -> None:
    out = tmp_path / "acme.dump"
    assert wrapped(tmp_path, *writes(out)).returncode == 0
    first = metrics(job_file(tmp_path))[key("last_success_timestamp_seconds")]
    result = wrapped(tmp_path, shell(), "-c", "exit 3")
    assert result.returncode == 3
    assert "acme-db failed with exit code 3" in result.stderr
    found = metrics(job_file(tmp_path))
    assert found[key("last_run_success")] == "0"
    assert found[key("last_exit_code")] == "3"
    assert found[key("last_success_timestamp_seconds")] == first
    assert found[key("running")] == "0"


def test_a_job_that_never_succeeded_has_no_last_success(tmp_path: Path) -> None:
    result = wrapped(tmp_path, shell(), "-c", "exit 2")
    assert result.returncode == 2
    found = metrics(job_file(tmp_path))
    assert found[key("last_run_success")] == "0"
    assert key("last_success_timestamp_seconds") not in found
    assert found[key("last_size_bytes")] == "0"


def test_exit_zero_without_output_is_a_failed_run(tmp_path: Path) -> None:
    result = wrapped(tmp_path, shell(), "-c", "true")
    assert result.returncode == 1
    assert "left no fresh, non-empty" in result.stderr
    assert metrics(job_file(tmp_path))[key("last_run_success")] == "0"


def test_an_output_below_the_smallest_size_is_a_failed_run(tmp_path: Path) -> None:
    out = tmp_path / "acme.dump"
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    base = [shell(), str(RUN), "-d", textfile.as_posix(), "-o", out.as_posix()]

    def run(least: str, text: str) -> subprocess.CompletedProcess[str]:
        argv = [*base, "-m", least, "acme-db", *writes(out, text)]
        return subprocess.run(argv, capture_output=True, text=True, timeout=WAIT, check=False)

    small = run("11", "PGDMP-dump")
    assert small.returncode == 1
    assert f"left 10 bytes at {out.as_posix()}, less than 11" in small.stderr
    assert metrics(job_file(tmp_path))[key("last_run_success")] == "0"
    assert metrics(job_file(tmp_path))[key("last_size_bytes")] == "10"
    empty = run("11", "")
    assert empty.returncode == 1
    assert "left no fresh, non-empty" in empty.stderr
    assert not out.exists()
    assert (tmp_path / "acme-db.failed").is_file()
    enough = run("10", "PGDMP-dump")
    assert enough.returncode == 0, enough.stderr
    assert metrics(job_file(tmp_path))[key("last_run_success")] == "1"


@pytest.mark.parametrize("least", ["0", "-1", "1k", "", "010"])
def test_a_smallest_size_that_is_not_a_number_of_bytes_is_refused(
    tmp_path: Path, least: str
) -> None:
    argv = [shell(), str(RUN), "-m", least, "-o", (tmp_path / "a").as_posix(), "acme-db", "true"]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=WAIT, check=False)
    assert result.returncode == 64
    assert f"the smallest size {least} is not a number of bytes above 0" in result.stderr


def test_an_empty_output_is_a_failed_run(tmp_path: Path) -> None:
    out = tmp_path / "acme.dump"
    result = wrapped(tmp_path, shell(), "-c", ': > "$1"', "dump", out.as_posix())
    assert result.returncode == 1
    found = metrics(job_file(tmp_path))
    assert found[key("last_run_success")] == "0"
    assert found[key("last_size_bytes")] == "0"


def test_an_old_output_left_from_an_earlier_run_is_not_a_success(tmp_path: Path) -> None:
    out = tmp_path / "acme.dump"
    out.write_text("PGDMP-old", encoding="utf-8")
    past = time.time() - 3600
    os.utime(out, (past, past))
    result = wrapped(tmp_path, shell(), "-c", "true")
    assert result.returncode == 1
    found = metrics(job_file(tmp_path))
    assert found[key("last_run_success")] == "0"
    assert found[key("last_size_bytes")] == "9"


def failing(path: Path, text: str) -> list[str]:
    script = f'printf %s "{text}" > "$1"; exit 3'
    return [shell(), "-c", script, "dump", path.as_posix()]


def test_a_failed_run_sets_the_file_it_left_aside_and_keeps_only_the_last_one(
    tmp_path: Path,
) -> None:
    aside = tmp_path / "acme-db.failed"
    for name, text in (("acme-1.dump", "PGDMP-half"), ("acme-2.dump", "")):
        out = tmp_path / name
        result = wrapped(tmp_path, *failing(out, text), output=out)
        assert result.returncode == 3
        assert f"moved {out.as_posix()} of the failed run to {aside.as_posix()}" in result.stderr
        assert not out.exists()
        assert aside.read_text(encoding="utf-8") == text
    assert metrics(job_file(tmp_path))[key("last_run_success")] == "0"


def test_a_failed_run_that_wrote_nothing_leaves_the_last_dump_where_it_is(tmp_path: Path) -> None:
    out = tmp_path / "acme.dump"
    assert wrapped(tmp_path, *writes(out)).returncode == 0
    assert wrapped(tmp_path, shell(), "-c", "exit 3").returncode == 3
    past = time.time() - 3600
    os.utime(out, (past, past))
    assert wrapped(tmp_path, shell(), "-c", "exit 3").returncode == 3
    assert wrapped(tmp_path, shell(), "-c", "true").returncode == 1
    assert out.read_text(encoding="utf-8") == "PGDMP-dump"
    assert not (tmp_path / "acme-db.failed").exists()


def test_a_failed_run_sets_its_file_aside_when_another_run_wrote_a_different_one(
    tmp_path: Path,
) -> None:
    half, good = tmp_path / "acme-1.dump", tmp_path / "acme-2.dump"
    (tmp_path / "textfile").mkdir()
    inner = [shell(), str(RUN), "-d", (tmp_path / "textfile").as_posix(), "-o", good.as_posix()]
    inner += ["acme-db", *writes(good)]
    script = 'printf PGDMP-half > "$1"; shift; "$@" || exit 9; exit 3'
    result = wrapped(tmp_path, shell(), "-c", script, "outer", half.as_posix(), *inner, output=half)
    assert result.returncode == 3, result.stderr
    assert not half.exists()
    assert (tmp_path / "acme-db.failed").read_text(encoding="utf-8") == "PGDMP-half"
    assert good.read_text(encoding="utf-8") == "PGDMP-dump"


def test_a_failed_run_leaves_a_directory_output_where_it_is(tmp_path: Path) -> None:
    out = tmp_path / "base"
    out.mkdir()
    result = wrapped(tmp_path, *failing(out / "new.tar", "half"), output=out)
    assert result.returncode == 3
    assert (out / "new.tar").is_file()
    assert not (tmp_path / "acme-db.failed").exists()


def test_a_directory_output_counts_its_files_and_any_new_file_in_it(tmp_path: Path) -> None:
    out = tmp_path / "base"
    out.mkdir()
    old = out / "old.tar"
    old.write_bytes(b"x" * 5000)
    past = time.time() - 3600
    os.utime(old, (past, past))
    os.utime(out, (past, past))
    result = wrapped(tmp_path, *writes(out / "new.tar", "y" * 3000), output=out)
    assert result.returncode == 0, result.stderr
    found = metrics(job_file(tmp_path))
    assert found[key("last_run_success")] == "1"
    size = int(found[key("last_size_bytes")])
    assert size % 1024 == 0
    assert size >= 8000


def test_a_running_job_reports_running_and_keeps_the_previous_run(tmp_path: Path) -> None:
    out = tmp_path / "acme.dump"
    assert wrapped(tmp_path, *writes(out)).returncode == 0
    previous = metrics(job_file(tmp_path))
    seen = tmp_path / "seen.prom"
    peek = 'cat "$1" > "$2" && printf PGDMP > "$3"'
    command = [shell(), "-c", peek, "peek", job_file(tmp_path).as_posix(), seen.as_posix()]
    assert wrapped(tmp_path, *command, out.as_posix()).returncode == 0
    during = metrics(seen)
    assert during[key("running")] == "1"
    assert during[key("last_run_success")] == "1"
    assert (
        during[key("last_success_timestamp_seconds")]
        == previous[key("last_success_timestamp_seconds")]
    )
    assert int(during[key("last_start_timestamp_seconds")]) >= int(
        previous[key("last_start_timestamp_seconds")]
    )
    lines = seen.read_text(encoding="utf-8").splitlines()
    assert [line.rpartition(" ")[0] for line in lines].count(key("running")) == 1
    assert len(lines) == len(during) == 8


def test_the_dump_still_runs_when_the_metrics_cannot_be_written(tmp_path: Path) -> None:
    out = tmp_path / "acme.dump"
    gone = tmp_path / "missing"
    argv = [shell(), str(RUN), "-d", gone.as_posix(), "-o", out.as_posix(), "acme-db"]
    result = subprocess.run(
        [*argv, *writes(out)], capture_output=True, text=True, timeout=WAIT, check=False
    )
    assert result.returncode == 75
    assert "is not a writable directory" in result.stderr
    assert out.read_text(encoding="utf-8") == "PGDMP-dump"
    assert not gone.exists()


def test_the_textfile_directory_comes_from_the_environment_without_d(tmp_path: Path) -> None:
    textfile = tmp_path / "env-textfile"
    textfile.mkdir()
    out = tmp_path / "acme.dump"
    env = {**os.environ, "AYE_TEXTFILE_DIR": textfile.as_posix()}
    argv = [shell(), str(RUN), "-o", out.as_posix(), "acme-db", *writes(out)]
    result = subprocess.run(
        argv, capture_output=True, text=True, timeout=WAIT, check=False, env=env
    )
    assert result.returncode == 0, result.stderr
    assert (textfile / "ayeops_backup_job_acme-db.prom").is_file()


@pytest.mark.parametrize("name", ["Acme", "9db", "acme db", "a/b", "a.b", "-x"])
def test_a_name_that_cannot_be_a_label_and_a_file_is_refused(tmp_path: Path, name: str) -> None:
    result = wrapped(tmp_path, shell(), "-c", "true", name=name)
    assert result.returncode == 64
    assert not list((tmp_path / "textfile").iterdir())


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["acme-db"],
        ["-o", "/tmp/x", "acme-db"],
        ["acme-db", "true"],
        ["-x", "-o", "/tmp/x", "acme-db", "true"],
    ],
)
def test_without_an_output_a_name_and_a_command_the_wrapper_prints_its_usage(
    argv: list[str],
) -> None:
    result = subprocess.run(
        [shell(), str(RUN), *argv], capture_output=True, text=True, timeout=WAIT, check=False
    )
    assert result.returncode == 64
    assert "usage: backup_run.sh" in result.stderr


def declare(
    tmp_path: Path, jobs: str, existing: str | None = None, rpo: str = ""
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    textfile = tmp_path / "textfile"
    textfile.mkdir(exist_ok=True)
    target = textfile / "ayeops_backups.prom"
    if existing is not None:
        target.write_text(existing, encoding="utf-8", newline="\n")
    env = {
        **os.environ,
        "AYE_TEXTFILE_DIR": textfile.as_posix(),
        "AYE_BACKUP_JOBS": jobs,
        "AYE_BACKUP_RPO": rpo,
        "AYE_BACKUP_ONCE": "1",
    }
    result = subprocess.run(
        [shell(), str(JOBS)], capture_output=True, text=True, timeout=WAIT, check=False, env=env
    )
    return result, metrics(target)


def test_the_declaration_lists_every_job_with_its_age_and_when_it_was_declared(
    tmp_path: Path,
) -> None:
    before = int(time.time())
    result, found = declare(tmp_path, "acme-db=93600 web_files=23400")
    assert result.returncode == 0, result.stderr
    assert found[key("max_age_seconds")] == "93600"
    assert found[key("max_age_seconds", "web_files")] == "23400"
    assert int(found[key("declared_timestamp_seconds")]) >= before
    assert len(found) == 4
    assert not list((tmp_path / "textfile").glob("*.tmp"))


def test_the_declaration_keeps_the_first_declared_time_and_drops_removed_jobs(
    tmp_path: Path,
) -> None:
    existing = (
        'ayeops_backup_max_age_seconds{backup="acme-db"} 90000\n'
        'ayeops_backup_declared_timestamp_seconds{backup="acme-db"} 1000\n'
        'ayeops_backup_declared_timestamp_seconds{backup="acme"} 2000\n'
        'ayeops_backup_declared_timestamp_seconds{backup="gone"} 3000\n'
    )
    _, found = declare(tmp_path, "acme-db=93600 acme=7200", existing)
    assert found[key("max_age_seconds")] == "93600"
    assert found[key("declared_timestamp_seconds")] == "1000"
    assert found[key("declared_timestamp_seconds", "acme")] == "2000"
    assert key("declared_timestamp_seconds", "gone") not in found


def test_the_declaration_skips_entries_that_are_not_a_name_and_seconds(tmp_path: Path) -> None:
    result, found = declare(tmp_path, "Bad=10 ok=abc good=60 =5")
    assert set(found) == {key("max_age_seconds", "good"), key("declared_timestamp_seconds", "good")}
    assert result.stderr.count("skipped") == 3


def test_the_declaration_carries_the_rpo_a_service_declares_for_a_job(tmp_path: Path) -> None:
    result, found = declare(tmp_path, "acme-db=93600", rpo="acme-db=90000 Bad=5 web=x")
    assert found[key("rpo_seconds")] == "90000"
    assert len(found) == 3
    assert result.stderr.count("skipped") == 2
    assert "skipped web, its rpo x is not a number of seconds" in result.stderr


def test_the_scripts_write_the_metrics_the_alerts_read() -> None:
    alerts = (MODULES_DIR / "backups" / "module.yaml").read_text(encoding="utf-8")
    scripts = RUN.read_text(encoding="utf-8") + JOBS.read_text(encoding="utf-8")
    read = set(re.findall(r"ayeops_backup_[a-z_]+", alerts))
    assert read
    assert read <= set(re.findall(r"ayeops_backup_[a-z_]+", scripts))


def test_an_output_written_within_the_second_the_run_started_is_fresh(tmp_path: Path) -> None:
    out = tmp_path / "acme.dump"
    script = 'printf PGDMP > "$1" && touch -d "@$(date +%s)" "$1"'
    result = wrapped(tmp_path, shell(), "-c", script, "dump", out.as_posix())
    assert result.returncode == 0, result.stderr
    assert metrics(job_file(tmp_path))[key("last_run_success")] == "1"


@pytest.mark.parametrize(
    ("schedule", "zone", "lines"),
    [
        ("30 4 * * *", "Europe/Berlin", ["*-*-* 04:30:00 Europe/Berlin"]),
        ("0 */6 * * *", "UTC", ["*-*-* 00,06,12,18:00:00 UTC"]),
        ("*/15 * * * *", "UTC", ["*-*-* *:00,15,30,45:00 UTC"]),
        ("15 2 * * 1-5", "Asia/Tokyo", ["Mon,Tue,Wed,Thu,Fri *-*-* 02:15:00 Asia/Tokyo"]),
        ("0 0 * * 0", "UTC", ["Sun *-*-* 00:00:00 UTC"]),
        ("0 0 * * 6,7", "UTC", ["Sat,Sun *-*-* 00:00:00 UTC"]),
        ("0 4 * * 1-7", "UTC", ["*-*-* 04:00:00 UTC"]),
        ("0 3 1 * *", "UTC", ["*-*-01 03:00:00 UTC"]),
        ("5 0 1 1,7 *", "UTC", ["*-01,07-01 00:05:00 UTC"]),
        ("0 0 1,15 * 1", "UTC", ["*-*-01,15 00:00:00 UTC", "Mon *-*-* 00:00:00 UTC"]),
        ("0 0 1-31 * 1", "UTC", ["*-*-* 00:00:00 UTC", "Mon *-*-* 00:00:00 UTC"]),
        ("0 0 1-31 * 0-6", "UTC", ["*-*-* 00:00:00 UTC"]),
        ("0 0 */10 * 1", "UTC", ["Mon *-*-01,11,21,31 00:00:00 UTC"]),
        ("0 0 1 * */3", "UTC", ["Wed,Sat,Sun *-*-01 00:00:00 UTC"]),
    ],
)
def test_a_cron_schedule_becomes_on_calendar_lines_in_its_zone(
    schedule: str, zone: str, lines: list[str]
) -> None:
    assert on_calendar(parse_cron(schedule), zone) == lines


NAMES = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


def calendar_values(text: str) -> set[int] | None:
    return None if text == "*" else {int(value) for value in text.split(",")}


def calendar_fires(lines: list[str], day: date) -> set[int]:
    minutes: set[int] = set()
    for line in lines:
        words = line.split()
        weekdays = set(words[0].split(",")) if len(words) == 4 else None
        _, month_text, day_text = words[-3].split("-")
        hour_text, minute_text, second = words[-2].split(":")
        assert second == "00"
        months, days = calendar_values(month_text), calendar_values(day_text)
        if weekdays is not None and NAMES[day.isoweekday() % 7] not in weekdays:
            continue
        if (months is not None and day.month not in months) or (
            days is not None and day.day not in days
        ):
            continue
        hours = calendar_values(hour_text) or set(range(24))
        at = calendar_values(minute_text) or set(range(60))
        minutes |= {hour * 60 + minute for hour in hours for minute in at}
    return minutes


@pytest.mark.parametrize(
    "schedule",
    [
        "30 4 * * *",
        "0 */6 * * *",
        "15 2 * * 1-5",
        "0 0 1,15 * 1",
        "0 0 */2 * 1",
        "0 0 1-7 * */2",
        "10 1 13 * 5",
        "0 12 * 2-4 0",
        "0 0 29 2 *",
        "0 9 1-3,20 1,6,12 1-3",
    ],
)
def test_the_timer_fires_on_exactly_the_days_and_times_cron_does(schedule: str) -> None:
    cron = parse_cron(schedule)
    lines = on_calendar(cron, "UTC")
    for offset in range(800):
        day = date(2027, 1, 1) + timedelta(days=offset)
        expected = set(cron.times()) if cron.matches(day) else set()
        assert calendar_fires(lines, day) == expected, (schedule, day)


def units(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, str]:
    tree = render_tree(manifest_from(data), modules)
    return {
        path.removeprefix("edge/"): text
        for path, text in tree.items()
        if "/jobs/" in path or "/systemd/" in path
    }


def test_a_job_with_a_command_renders_a_timer_a_service_and_a_job_script(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    found = units(data, modules)
    unit = "backups/systemd/ayeops-edge-backup-acme-db"
    assert set(found) == {f"{unit}.service", f"{unit}.timer", "backups/jobs/acme-db.sh"}
    timer = found[f"{unit}.timer"].splitlines()
    assert "OnCalendar=*-*-* 04:30:00 Europe/Berlin" in timer
    assert "Persistent=true" in timer
    assert "Unit=ayeops-edge-backup-acme-db.service" in timer
    assert timer[-2:] == ["[Install]", "WantedBy=timers.target"]
    service = found[f"{unit}.service"].splitlines()
    assert "Type=oneshot" in service
    assert "ExecStart=/bin/sh /opt/ayeops/edge/backups/jobs/acme-db.sh" in service
    assert not [line for line in service if line.startswith(("User=", "Environment"))]
    script = found["backups/jobs/acme-db.sh"].splitlines()
    assert script[:2] == ["#!/bin/sh", "set -eu"]
    assert script[2] == 'AYE_BACKUP_OUTPUT="/var/backups/acme/acme-$(date -u +%Y%m%dT%H%MZ).dump"'
    assert script[3] == "export AYE_BACKUP_OUTPUT"
    assert script[4].startswith(
        "exec /bin/sh /opt/ayeops/edge/backups/backup_run.sh -d /var/lib/ayeops/textfile"
        ' -o "$AYE_BACKUP_OUTPUT" acme-db /bin/sh -c \'runuser -u postgres -- pg_dump'
    )
    assert len(script) == 5
    assert HOST_ROOT == REMOTE_ROOT


def test_the_example_renders_the_units_it_commits(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    rendered = Path(__file__).resolve().parents[1] / "examples" / "rendered" / "edge"
    for path, text in units(data, modules).items():
        assert (rendered / path).read_text(encoding="utf-8") == text


def test_a_job_without_a_command_and_a_host_without_jobs_render_no_unit(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    del job(data)["command"]
    del job(data)["output"]
    assert units(data, modules) == {}
    assert backup_units("edge", {"node": {}}) == {}
    assert (
        backup_units(
            "edge",
            {
                "backups": {
                    "jobs": {"x": {"schedule": "61 * * * *", "command": "c", "output": "/o"}}
                }
            },
        )
        == {}
    )


def test_a_job_that_renders_no_unit_leaves_the_jobs_after_it_their_units() -> None:
    jobs = {
        "a": {"schedule": "0 1 * * *", "command": "c"},
        "b": {"schedule": "61 1 * * *", "command": "c", "output": "/o"},
        "c": {"schedule": "0 2 * * *", "command": "c", "output": "/o"},
    }
    assert unit_files(backup_units("edge", {"backups": {"jobs": jobs}})) == [
        "backups/systemd/ayeops-edge-backup-c.service",
        "backups/systemd/ayeops-edge-backup-c.timer",
    ]


def test_the_timer_takes_the_manifest_zone_when_backups_names_none(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    del backups(data)["timezone"]
    data["timezone"] = "Asia/Tokyo"
    timer = units(data, modules)["backups/systemd/ayeops-edge-backup-acme-db.timer"]
    assert "OnCalendar=*-*-* 04:30:00 Asia/Tokyo\n" in timer
    assert services(data, modules)["backup-jobs"]["environment"]["AYE_BACKUP_JOBS"] == (
        f"acme-db={DAY + HOUR}"
    )


def test_every_job_on_the_host_gets_its_own_units_and_the_textfile_directory(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    data["hosts"]["edge"]["modules"]["node"]["textfile_dir"] = "/srv/text file"
    backups(data)["jobs"]["files"] = {
        "schedule": "0 1 1,15 * 1",
        "output": "/var/backups/files",
        "command": "tar -C /srv -cf /var/backups/files/srv.tar data",
    }
    found = units(data, modules)
    assert unit_files(found) == [
        "backups/systemd/ayeops-edge-backup-acme-db.service",
        "backups/systemd/ayeops-edge-backup-acme-db.timer",
        "backups/systemd/ayeops-edge-backup-files.service",
        "backups/systemd/ayeops-edge-backup-files.timer",
    ]
    timer = found["backups/systemd/ayeops-edge-backup-files.timer"]
    assert (
        "OnCalendar=*-*-01,15 01:00:00 Europe/Berlin\nOnCalendar=Mon *-*-* 01:00:00 Europe/Berlin\n"
        in timer
    )
    assert "-d '/srv/text file' -o" in found["backups/jobs/files.sh"]


def test_the_rendered_job_script_runs_the_command_through_the_wrapper(
    tmp_path: Path, data: dict[str, Any], modules: dict[str, Module]
) -> None:
    dumps = tmp_path / "dumps"
    dumps.mkdir()
    job(data)["output"] = f"{dumps.as_posix()}/acme-$(date -u +%Y%m%d).dump"
    job(data)["command"] = 'printf "%s %s" \'PG"DMP\' "$(echo "it\'s")" > "$AYE_BACKUP_OUTPUT"'
    data["hosts"]["edge"]["modules"]["node"]["textfile_dir"] = (tmp_path / "textfile").as_posix()
    (tmp_path / "textfile").mkdir()
    script = units(data, modules)["backups/jobs/acme-db.sh"]
    script = script.replace(f"{HOST_ROOT}/edge/backups/backup_run.sh", RUN.as_posix())
    path = tmp_path / "acme-db.sh"
    path.write_text(script, encoding="utf-8", newline="\n")
    result = subprocess.run(
        [shell(), path.as_posix()], capture_output=True, text=True, timeout=WAIT, check=False
    )
    assert result.returncode == 0, result.stderr
    (dump,) = dumps.iterdir()
    assert re.fullmatch(r"acme-[0-9]{8}\.dump", dump.name)
    assert dump.read_text(encoding="utf-8") == "PG\"DMP it's"
    found = metrics(job_file(tmp_path))
    assert found[key("last_run_success")] == "1"
    assert found[key("last_size_bytes")] == str(len("PG\"DMP it's"))


def run_job(
    tmp_path: Path, data: dict[str, Any], modules: dict[str, Module], probe: str = ""
) -> subprocess.CompletedProcess[str]:
    data["hosts"]["edge"]["modules"]["node"]["textfile_dir"] = (tmp_path / "textfile").as_posix()
    (tmp_path / "textfile").mkdir(exist_ok=True)
    script = units(data, modules)["backups/jobs/acme-db.sh"]
    script = script.replace(f"{HOST_ROOT}/edge/backups/backup_run.sh", RUN.as_posix())
    if probe:
        assert "(set -o pipefail) 2>/dev/null" in script
        script = script.replace("(set -o pipefail) 2>/dev/null", probe)
    path = tmp_path / "acme-db.sh"
    path.write_text(script, encoding="utf-8", newline="\n")
    return subprocess.run(
        [shell(), path.as_posix()], capture_output=True, text=True, timeout=WAIT, check=False
    )


@pytest.mark.parametrize("probe", ["", "false"])
def test_a_pipeline_whose_first_stage_fails_is_a_failed_run_and_deletes_nothing(
    tmp_path: Path, data: dict[str, Any], modules: dict[str, Module], probe: str
) -> None:
    if probe and shutil.which("bash") is None:
        pytest.skip("no bash")
    old = tmp_path / "old.gz"
    old.write_bytes(b"last good dump")
    job(data)["output"] = f"{tmp_path.as_posix()}/acme.gz"
    job(data)["command"] = f"(exit 3) | gzip > \"$AYE_BACKUP_OUTPUT\" && rm -f '{old.as_posix()}'"
    result = run_job(tmp_path, data, modules, probe)
    assert result.returncode == 3, result.stderr
    assert old.is_file()
    assert not (tmp_path / "acme.gz").exists()
    assert (tmp_path / "acme-db.failed").stat().st_size > 0
    found = metrics(job_file(tmp_path))
    assert found[key("last_run_success")] == "0"
    assert found[key("last_exit_code")] == "3"
    job(data)["command"] = 'printf "it\'s %s" dump | cat > "$AYE_BACKUP_OUTPUT"'
    result = run_job(tmp_path, data, modules, probe)
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "acme.gz").read_text(encoding="utf-8") == "it's dump"


def test_only_a_command_with_a_pipe_needs_a_shell_with_pipefail() -> None:
    plain = Job("a", "0 1 * * *", "UTC", command="dump > /o && true", output="/o")
    assert shell_command(plain) == ["/bin/sh", "-c", "'dump > /o && true'"]
    piped = Job("a", "0 1 * * *", "UTC", command="dump | gzip", output="/o")
    assert shell_command(piped) == [
        "/bin/sh",
        "-c",
        '\'if (set -o pipefail) 2>/dev/null; then exec /bin/sh -o pipefail -c "$1"; fi;'
        ' exec bash -o pipefail -c "$1"\'',
        "sh",
        "'dump | gzip'",
    ]


def test_the_smallest_size_of_a_job_reaches_the_wrapper(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    assert " -m " not in units(data, modules)["backups/jobs/acme-db.sh"]
    job(data)["min_bytes"] = 1048576
    assert rules_hit(data) == set()
    script = units(data, modules)["backups/jobs/acme-db.sh"]
    assert ' -d /var/lib/ayeops/textfile -m 1048576 -o "$AYE_BACKUP_OUTPUT" acme-db ' in script
    database = {"schedule": "0 1 * * *", "database": "orders", "version": 18, "min_bytes": 7}
    (dump,) = manifest_jobs({"jobs": {"a": database}})
    assert dump.min_bytes == 7


def test_a_failing_command_fails_the_unit_and_reports_the_run(
    tmp_path: Path, data: dict[str, Any], modules: dict[str, Module]
) -> None:
    job(data)["output"] = f"{tmp_path.as_posix()}/never.dump"
    job(data)["command"] = "exit 3"
    data["hosts"]["edge"]["modules"]["node"]["textfile_dir"] = (tmp_path / "textfile").as_posix()
    (tmp_path / "textfile").mkdir()
    script = units(data, modules)["backups/jobs/acme-db.sh"]
    path = tmp_path / "acme-db.sh"
    path.write_text(
        script.replace(f"{HOST_ROOT}/edge/backups/backup_run.sh", RUN.as_posix()),
        encoding="utf-8",
        newline="\n",
    )
    result = subprocess.run(
        [shell(), path.as_posix()], capture_output=True, text=True, timeout=WAIT, check=False
    )
    assert result.returncode == 3
    found = metrics(job_file(tmp_path))
    assert found[key("last_run_success")] == "0"
    assert found[key("last_exit_code")] == "3"


def test_the_built_in_dumps_are_declared_with_their_utc_hour(data: dict[str, Any]) -> None:
    settings = {
        "secrets": {"url": "https://secrets.acme.example", "backup_hour": 5},
        "errors": {"backup_hour": 4},
        "node": {},
    }
    found = builtin_jobs(settings)
    assert found == [
        Job("errors", "0 4 * * *", "UTC", "2h", module="errors", service="glitchtip-backup"),
        Job("secrets", "0 5 * * *", "UTC", "2h", module="secrets", service="infisical-backup"),
    ]
    assert job_ages(found) == {"errors": 26 * HOUR, "secrets": 26 * HOUR}
    context = backups_context(
        {
            **settings,
            "backups": {"timezone": "UTC", "jobs": {"a": {"schedule": "0 1 * * *", "grace": "1h"}}},
        }
    )
    assert context["jobs"] == f"a={DAY + HOUR} errors={26 * HOUR} secrets={26 * HOUR}"
    assert backups_context(settings) == {}


def test_a_job_named_like_a_built_in_dump_on_its_host_fails_backup_name(
    data: dict[str, Any],
) -> None:
    edge = data["hosts"]["edge"]["modules"]
    edge["secrets"] = {"url": "https://secrets.acme.example"}
    backups(data)["jobs"]["secrets"] = {"schedule": "0 2 * * *"}
    assert "backup-name" in rules_hit(data)
    problems = [p for p in backups_problems(manifest_from(data)) if p[1] == "backup-name"]
    assert problems == [
        (
            "hosts.edge.modules.backups.jobs.secrets",
            "backup-name",
            "secrets is the built-in dump of the secrets module (infisical-backup) on this host:"
            " pick another name",
        )
    ]
    del edge["secrets"]
    assert "backup-name" not in rules_hit(data)


def test_a_command_without_an_output_renders_no_unit() -> None:
    job = {"schedule": "0 1 * * *", "command": "pg_dump acme"}
    assert backup_units("edge", {"backups": {"jobs": {"a": job}}}) == {}
    with_output = {"backups": {"jobs": {"a": dict(job, output="/o")}}}
    assert unit_files(backup_units("edge", with_output)) == [
        "backups/systemd/ayeops-edge-backup-a.service",
        "backups/systemd/ayeops-edge-backup-a.timer",
    ]


METRICS_JOB = Job(
    "metrics", "0 3 * * *", "UTC", "2h", module="metrics", service="victoriametrics-backup"
)


def test_a_built_in_dump_with_when_exists_only_while_its_setting_is_true() -> None:
    assert builtin_jobs({"metrics": {"backup": False, "backup_hour": 3}}) == []
    assert builtin_jobs({"metrics": {"backup_hour": 3}}) == []
    assert builtin_jobs({"metrics": {"backup": True, "backup_hour": 3}}) == [METRICS_JOB]
    secrets = Job("secrets", "0 5 * * *", "UTC", "2h", module="secrets", service="infisical-backup")
    later = {
        "metrics": {"backup": False, "backup_hour": 3},
        "secrets": {"url": "https://secrets.acme.example", "backup_hour": 5},
    }
    assert builtin_jobs(later) == [secrets]
    both = {
        "metrics": {"backup": True, "backup_hour": 3},
        "secrets": {"url": "https://secrets.acme.example", "backup_hour": 5},
    }
    assert builtin_jobs(both) == [METRICS_JOB, secrets]
    assert job_ages([METRICS_JOB]) == {"metrics": 26 * HOUR}


FAKE_JOBS = [
    {
        "name": "fake-a",
        "service": "fake-dump",
        "schedule": "0 {{ settings.hour }} * * *",
        "timezone": "UTC",
        "grace": "30m",
        "when": "on",
    },
    {
        "name": "fake-b",
        "service": "fake-dump",
        "schedule": "0 1 * * *",
        "timezone": "Europe/Berlin",
    },
]


def test_each_built_in_job_keeps_its_own_grace_zone_and_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = Module("fake", MODULES_DIR / "fake", {"backup_jobs": FAKE_JOBS})
    monkeypatch.setattr("ayeops.backups.load_modules", lambda: {"fake": fake})
    second = Job("fake-b", "0 1 * * *", "Europe/Berlin", "2h", module="fake", service="fake-dump")
    first = Job("fake-a", "0 4 * * *", "UTC", "30m", module="fake", service="fake-dump")
    assert builtin_jobs({"aaa": {}, "fake": {"on": False, "hour": 4}}) == [second]
    assert builtin_jobs({"aaa": {}, "fake": {"on": True, "hour": 4}}) == [first, second]
    assert builtin_jobs({"zzz": {}}) == []


def modules_of(data: dict[str, Any], host: str) -> dict[str, Any]:
    modules: dict[str, Any] = data["hosts"][host]["modules"]
    return modules


def with_metrics_backup(data: dict[str, Any]) -> dict[str, Any]:
    modules_of(data, "central")["metrics"]["backup"] = True
    modules_of(data, "central")["backups"] = {}
    return data


AGENT_BACKUP = "only role server keeps a store to back up; an agent ships its samples away"
BACKUPS_NEEDED = (
    "the archive reports as the backup job metrics, declared and alerted on by the backups"
    " module: add backups: {} to this host"
)
NO_BACKUP = (
    "this host backs up its dumps but not its metrics store: set backup: true for a daily"
    " snapshot archive and a weekly restore test of it"
)


def test_the_example_has_no_metrics_backup_finding_with_or_without_the_backup(
    data: dict[str, Any],
) -> None:
    assert "backup" not in modules_of(data, "central")["metrics"]
    assert metrics_backup_problems(manifest_from(data)) == []
    assert metrics_backup_warnings(manifest_from(data)) == []
    with_metrics_backup(data)
    assert metrics_backup_problems(manifest_from(data)) == []
    assert metrics_backup_warnings(manifest_from(data)) == []
    assert "metrics-backup" not in rules_hit(data)
    assert "metrics-backup" not in warnings_hit(data)


def test_the_metrics_backup_needs_the_backups_module_on_its_host(data: dict[str, Any]) -> None:
    modules_of(data, "central")["metrics"]["backup"] = True
    assert metrics_backup_problems(manifest_from(data)) == [
        ("hosts.central.modules.metrics.backup", "metrics-backup", BACKUPS_NEEDED)
    ]
    assert "metrics-backup" in rules_hit(data)


def test_an_agent_has_no_store_to_back_up(data: dict[str, Any]) -> None:
    modules_of(data, "edge")["metrics"]["backup"] = True
    assert metrics_backup_problems(manifest_from(data)) == [
        ("hosts.edge.modules.metrics.backup", "metrics-backup", AGENT_BACKUP)
    ]
    with_metrics_backup(data)
    del modules_of(data, "edge")["backups"]
    del modules_of(data, "edge")["offsite"]
    assert metrics_backup_problems(manifest_from(data)) == [
        ("hosts.edge.modules.metrics.backup", "metrics-backup", AGENT_BACKUP),
        ("hosts.edge.modules.metrics.backup", "metrics-backup", BACKUPS_NEEDED),
    ]


def test_a_server_that_backs_up_its_dumps_but_not_its_store_warns(data: dict[str, Any]) -> None:
    modules_of(data, "central")["backups"] = {}
    assert metrics_backup_problems(manifest_from(data)) == []
    assert metrics_backup_warnings(manifest_from(data)) == [
        ("hosts.central.modules.metrics", "metrics-backup", NO_BACKUP)
    ]
    assert "metrics-backup" in warnings_hit(data)
    assert "metrics-backup" not in rules_hit(data)
    modules_of(data, "central")["metrics"]["backup"] = False
    assert len(metrics_backup_warnings(manifest_from(data))) == 1
    edge = modules_of(data, "edge")["metrics"]
    edge["role"] = "server"
    del edge["remote_write"]
    assert [path for path, _, _ in metrics_backup_warnings(manifest_from(data))] == [
        "hosts.central.modules.metrics",
        "hosts.edge.modules.metrics",
    ]
    del modules_of(data, "central")["backups"]
    assert [path for path, _, _ in metrics_backup_warnings(manifest_from(data))] == [
        "hosts.edge.modules.metrics"
    ]


def test_only_hosts_with_the_metrics_module_are_looked_at(data: dict[str, Any]) -> None:
    with_metrics_backup(data)
    data["hosts"]["bare"] = {"arch": "amd64", "modules": {"node": {}}}
    found = metrics_settings(manifest_from(data))
    assert [host for host, _, _ in found] == ["central", "edge"]
    _, modules, settings = found[0]
    assert "backups" in modules
    assert (settings["role"], settings["backup"], settings["backup_hour"]) == ("server", True, 2)
    assert found[1][2]["backup"] is False


DUMP = MODULES_DIR / "backups" / "files" / "db_dump.sh"
ORDERS_SCRIPT = "backups/jobs/acme-orders.sh"
ORDERS_UNIT = "backups/systemd/ayeops-edge-backup-acme-orders"
ORDERS_OUTPUT = "/var/backups/acme-orders/acme-orders-$(date -u +%Y%m%dT%H%MZ).dump"
EXEC = (
    "docker compose -f /opt/ayeops/edge/compose.yaml exec -T backup-dumps sh /backups/db_dump.sh"
    ' "$AYE_BACKUP_OUTPUT"'
)
SOURCE = {
    "name": "Acme orders",
    "uid": "acme-orders",
    "type": "postgres",
    "url": "10.8.0.1:5432",
    "database": "acme",
    "user": "grafana_ro",
    "password_env": "AYE_GRAFANA_PG_PASSWORD",
}
DATABASES = {"acme-orders": ("central", SOURCE)}


ORDERS = {
    "schedule": "0 3 * * *",
    "database": "acme-orders",
    "version": 18,
    "user": "acme_dump",
    "password_env": "AYE_ACME_DUMP_PASSWORD",
}


def with_orders(data: dict[str, Any]) -> dict[str, Any]:
    backups(data)["jobs"]["acme-orders"] = dict(ORDERS)
    return data


def orders(data: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = backups(data)["jobs"]["acme-orders"]
    return found


def datasource(data: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = data["hosts"]["central"]["modules"]["grafana"]["datasources"][0]
    return found


def edge_tree(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, str]:
    tree = render_once(manifest_from(data), modules)
    return {path.removeprefix("edge/"): text for path, text in tree.items()}


def dump_job(**fields: Any) -> dict[str, Any]:
    return {"schedule": "0 3 * * *", "database": "acme-orders", "version": 18, **fields}


def test_a_database_job_dumps_its_datasource_in_backup_dumps_through_the_wrapper(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    with_orders(data)
    tree = edge_tree(data, modules)
    script = tree[ORDERS_SCRIPT].splitlines()
    assert script == [
        "#!/bin/sh",
        "set -eu",
        f'AYE_BACKUP_OUTPUT="{ORDERS_OUTPUT}"',
        "export AYE_BACKUP_OUTPUT",
        "exec /bin/sh /opt/ayeops/edge/backups/backup_run.sh -d /var/lib/ayeops/textfile"
        f' -o "$AYE_BACKUP_OUTPUT" acme-orders {EXEC} 10.8.0.1 5432 acme acme_dump'
        " AYE_ACME_DUMP_PASSWORD prefer 14",
    ]
    assert "OnCalendar=*-*-* 03:00:00 Europe/Berlin\n" in tree[f"{ORDERS_UNIT}.timer"]
    assert (
        "ExecStart=/bin/sh /opt/ayeops/edge/backups/jobs/acme-orders.sh\n"
        in tree[f"{ORDERS_UNIT}.service"]
    )
    assert tree["backups/db_dump.sh"] == DUMP.read_text(encoding="utf-8")
    assert "central/backups/db_dump.sh" not in render_once(manifest_from(data), modules)
    assert "AYE_ACME_DUMP_PASSWORD=replace-me\n" in tree[".env.example"]


def test_backup_dumps_waits_with_the_passwords_and_the_dump_directories_mounted(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    with_orders(data)
    found = services(data, modules)
    service = found["backup-dumps"]
    assert tag_of(service["image"]) == pinned("backups", "postgres", r"^18\.")
    assert service["entrypoint"] == ["sleep", "2147483647"]
    assert service["init"] is True
    assert service["read_only"] is True
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["mem_limit"] == "256m"
    assert "ports" not in service
    assert "network_mode" not in service
    assert service["environment"] == {
        "AYE_ACME_DUMP_PASSWORD": "${AYE_ACME_DUMP_PASSWORD:?set AYE_ACME_DUMP_PASSWORD}",
        "PGAPPNAME": "ayeops-backup",
        "PGCONNECT_TIMEOUT": "30",
    }
    assert service["volumes"] == [
        "./backups/db_dump.sh:/backups/db_dump.sh:ro",
        "/var/backups/acme-orders:/var/backups/acme-orders",
    ]
    assert service["healthcheck"]["test"] == ["CMD", "pg_dump", "--version"]
    assert found["backup-jobs"]["environment"]["AYE_BACKUP_JOBS"] == (
        f"acme-db={26 * HOUR} acme-orders={27 * HOUR}"
    )


@pytest.mark.parametrize("version", [14, 15, 16, 17, 18, 19])
def test_the_version_picks_the_pg_dump_major(
    data: dict[str, Any], modules: dict[str, Module], version: int
) -> None:
    with_orders(data)
    orders(data)["version"] = version
    image = services(data, modules)["backup-dumps"]["image"]
    assert tag_of(image) == pinned("backups", "postgres", rf"^{version}\.")


def test_without_a_database_job_there_is_no_dump_container(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = edge_tree(data, modules)
    assert "backup-dumps" not in services(data, modules)
    assert "backups/db_dump.sh" not in tree
    assert ORDERS_SCRIPT not in tree
    assert "AYE_ACME_DUMP_PASSWORD" not in tree[".env.example"]


def test_a_database_job_is_a_job_with_its_dump_file_as_output() -> None:
    settings = {
        "timezone": "UTC",
        "jobs": {
            "a": dump_job(grace="1h", user="dump", password_env="AYE_DUMP", keep_days=3),
            "b": dump_job(directory="/srv/dumps/", version=17),
            "c": {"schedule": "0 1 * * *", "command": "x", "output": "/o"},
            "d": dump_job(directory="/srv/X"),
        },
    }
    assert manifest_jobs(settings)[3].output == "/srv/X/d-$(date -u +%Y%m%dT%H%MZ).dump"
    assert manifest_jobs(settings)[:3] == [
        Job(
            "a",
            "0 3 * * *",
            "UTC",
            "1h",
            output="/var/backups/a/a-$(date -u +%Y%m%dT%H%MZ).dump",
            database="acme-orders",
            version=18,
            user="dump",
            password_env="AYE_DUMP",
            keep_days=3,
        ),
        Job(
            "b",
            "0 3 * * *",
            "UTC",
            "2h",
            output="/srv/dumps/b-$(date -u +%Y%m%dT%H%MZ).dump",
            database="acme-orders",
            version=17,
        ),
        Job("c", "0 1 * * *", "UTC", "2h", "x", "/o"),
    ]
    assert manifest_jobs(settings)[1].keep_days == 14


def test_the_dump_logs_in_as_the_job_or_else_as_the_datasource() -> None:
    def line(job: dict[str, Any], source: dict[str, Any]) -> str:
        settings = {"node": {}, "backups": {"jobs": {"orders": job}}}
        units = backup_units("edge", settings, {"acme-orders": ("central", source)})
        script = units["backups/jobs/orders.sh"].splitlines()
        output = "/var/backups/orders/orders-$(date -u +%Y%m%dT%H%MZ).dump"
        assert script[2] == f'AYE_BACKUP_OUTPUT="{output}"'
        return script[4].split(f"{EXEC} ", 1)[1]

    assert line(dump_job(), SOURCE) == (
        "10.8.0.1 5432 acme grafana_ro AYE_GRAFANA_PG_PASSWORD prefer 14"
    )
    assert line(dump_job(user="dump"), SOURCE) == "10.8.0.1 5432 acme dump '' prefer 14"
    assert (
        line(dump_job(user="dump", password_env="AYE_DUMP", keep_days=30), SOURCE)
        == "10.8.0.1 5432 acme dump AYE_DUMP prefer 30"
    )
    bare = {"type": "postgres", "url": "db.internal:6432", "database": "my shop", "tls": True}
    assert line(dump_job(), bare) == "db.internal 6432 'my shop' '' '' require 14"


def test_a_database_job_without_its_datasource_renders_no_unit() -> None:
    settings = {"node": {}, "backups": {"jobs": {"orders": dump_job()}}}
    assert backup_units("edge", settings) == {}
    loki = {"acme-orders": ("central", {**SOURCE, "type": "loki"})}
    assert backup_units("edge", settings, loki) == {}
    assert unit_files(backup_units("edge", settings, DATABASES)) == [
        "backups/systemd/ayeops-edge-backup-orders.service",
        "backups/systemd/ayeops-edge-backup-orders.timer",
    ]


def test_the_dump_container_takes_the_version_the_passwords_and_the_directories() -> None:
    other = {**SOURCE, "uid": "shop", "user": "shop_ro", "password_env": "AYE_SHOP"}
    databases = {**DATABASES, "shop": ("central", other), "logs": ("central", {"type": "loki"})}
    jobs = manifest_jobs(
        {
            "jobs": {
                "a": dump_job(user="dump", password_env="AYE_DUMP"),
                "b": dump_job(database="shop", version=17, directory="/srv/b"),
                "c": dump_job(database="shop", user="nobody"),
                "d": dump_job(database="logs", directory="/srv/logs"),
                "e": dump_job(database="gone", directory="/srv/gone"),
                "f": {"schedule": "0 1 * * *", "command": "x", "output": "/srv/f/f.tar"},
            }
        }
    )
    assert dumps_context(jobs, databases) == {
        "version": 18,
        "env": ["AYE_DUMP", "AYE_SHOP"],
        "directories": ["/srv/b", "/var/backups/a", "/var/backups/c"],
    }
    assert dumps_context(jobs[3:], databases) == {}
    unversioned = [Job("x", "0 3 * * *", "UTC", output="/d/x.dump", database="acme-orders")]
    assert dumps_context(unversioned, DATABASES)["version"] == 0
    settings = {"backups": {"jobs": {"a": dump_job()}}}
    assert set(backups_context(settings)) == {"ages", "jobs", "rpo"}
    assert backups_context(settings, None, DATABASES)["dumps"] == {
        "version": 18,
        "env": ["AYE_GRAFANA_PG_PASSWORD"],
        "directories": ["/var/backups/a"],
    }


def test_the_databases_are_the_datasources_of_every_grafana(data: dict[str, Any]) -> None:
    assert known_databases(manifest_from(data)) == {"acme-orders": ("central", datasource(data))}
    loki = {"name": "Logs", "uid": "acme-orders", "type": "loki", "url": "http://loki:3100"}
    data["hosts"]["edge"]["modules"]["grafana"] = {"datasources": [loki]}
    assert known_databases(manifest_from(data)) == {"acme-orders": ("central", datasource(data))}
    del data["hosts"]["central"]["modules"]["grafana"]["datasources"]
    assert known_databases(manifest_from(data)) == {"acme-orders": ("edge", loki)}


def database_findings(data: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [p for p in backups_problems(manifest_from(data)) if p[1] == "backup-database"]


WHERE = "hosts.edge.modules.backups.jobs.acme-orders.database"


def test_a_database_no_grafana_declares_fails_backup_database(data: dict[str, Any]) -> None:
    with_orders(data)
    orders(data)["database"] = "shop"
    assert rules_hit(data) == {"backup-database"}
    assert database_findings(data) == [
        (
            WHERE,
            "backup-database",
            "no datasource with uid 'shop' under modules.grafana.datasources of any host;"
            " the postgres ones: acme-orders",
        )
    ]
    sources = data["hosts"]["central"]["modules"]["grafana"]["datasources"]
    sources.append({"name": "Logs", "uid": "logs", "type": "loki", "url": "http://loki:3100"})
    sources.append({**datasource(data), "name": "Billing", "uid": "billing"})
    assert database_findings(data)[0][2].endswith("the postgres ones: acme-orders, billing")
    del data["hosts"]["central"]["modules"]["grafana"]["datasources"]
    assert database_findings(data)[0][2].endswith("the postgres ones: none")


def test_a_datasource_that_is_not_postgres_fails_backup_database(data: dict[str, Any]) -> None:
    with_orders(data)
    datasource(data).update(type="loki", url="http://loki:3100")
    for field in ("database", "user", "password_env"):
        del datasource(data)[field]
    assert rules_hit(data) == {"backup-database"}
    assert database_findings(data) == [
        (
            WHERE,
            "backup-database",
            "the datasource acme-orders is of type loki; a dump job dumps postgres only",
        )
    ]


@pytest.mark.parametrize("address", ["localhost", "127.0.0.1", "127.1.2.3"])
def test_a_loopback_datasource_fails_backup_database(data: dict[str, Any], address: str) -> None:
    with_orders(data)
    datasource(data)["url"] = f"{address}:5432"
    assert database_findings(data) == [
        (
            WHERE,
            "backup-database",
            f"{address} is the container the dump runs in, not the database: give the"
            " datasource acme-orders an address the host reaches",
        )
    ]


def test_a_bare_name_reaches_the_database_only_from_the_grafana_host(
    data: dict[str, Any],
) -> None:
    with_orders(data)
    datasource(data)["url"] = "orders-db:5432"
    assert rules_hit(data) == {"backup-database"}
    assert database_findings(data) == [
        (
            WHERE,
            "backup-database",
            "orders-db is a name on the compose network of central, where Grafana reads the"
            " database, and edge cannot resolve it: run the job on central or give the"
            " datasource acme-orders an address",
        )
    ]
    job = manifest_jobs({"jobs": {"orders": dump_job()}})[0]
    bare = {"acme-orders": ("central", {**SOURCE, "url": "orders-db:5432"})}
    assert database_problems("p", "central", job, bare) == []
    dotted = {"acme-orders": ("central", {**SOURCE, "url": "orders-db.internal:5432"})}
    assert database_problems("p", "edge", job, dotted) == []
    plain = manifest_jobs({"jobs": {"x": {"schedule": "0 1 * * *"}}})[0]
    assert database_problems("p", "edge", plain, {}) == []


def test_the_database_jobs_of_a_host_share_one_version(data: dict[str, Any]) -> None:
    with_orders(data)
    backups(data)["jobs"]["billing"] = dump_job(version=17)
    assert rules_hit(data) == {"backup-database"}
    assert database_findings(data) == [
        (
            "hosts.edge.modules.backups.jobs",
            "backup-database",
            "the database jobs of a host dump in one backup-dumps container, with one pg_dump:"
            " give them one version (acme-orders 18, billing 17)",
        )
    ]
    backups(data)["jobs"]["billing"]["version"] = 18
    assert database_findings(data) == []


@pytest.mark.parametrize(
    "fields",
    [
        {"version": None},
        {"database": None},
        {"command": "pg_dump", "output": "/o"},
        {"version": 13},
        {"version": 20},
        {"database": "a b"},
        {"directory": "var/backups"},
        {"directory": "/var/$(id)"},
        {"directory": "/var/a:b"},
        {"directory": "/"},
        {"keep_days": 0},
        {"user": None, "password_env": "AYE_X"},
        {"password_env": "aye_x"},
        {"user": "a\nb"},
    ],
)
def test_database_job_settings_outside_the_schema_are_rejected(
    data: dict[str, Any], fields: dict[str, Any]
) -> None:
    with_orders(data)
    for name, value in fields.items():
        if value is None:
            orders(data).pop(name)
        else:
            orders(data)[name] = value
    assert "module-settings" in rules_hit(data)


@pytest.mark.parametrize(
    ("field", "value"), [("version", 18), ("directory", "/srv"), ("keep_days", 3), ("user", "u")]
)
def test_the_dump_fields_need_a_database(data: dict[str, Any], field: str, value: Any) -> None:
    job(data)[field] = value
    assert rules_hit(data) == {"module-settings"}


def test_the_dump_login_and_its_grant_are_in_the_permissions(data: dict[str, Any]) -> None:
    with_orders(data)

    def dumps(found: list[Any]) -> list[tuple[str, str, tuple[str, ...], tuple[str, ...]]]:
        return [(c.issuer, c.credential, c.env, c.grants) for c in found]

    grant = (
        "read every table, sequence and large object of acme for pg_dump: membership in"
        " pg_read_all_data on PostgreSQL 14 and later; no write, no superuser"
    )
    found = credentials(manifest_from(data), load_modules(), "edge", "backups")
    assert dumps(found) == [
        (
            "postgres at 10.8.0.1:5432",
            "database login acme_dump",
            ("AYE_ACME_DUMP_PASSWORD",),
            (grant,),
        )
    ]
    del orders(data)["user"]
    del orders(data)["password_env"]
    found = credentials(manifest_from(data), load_modules(), "edge", "backups")
    assert dumps(found)[0][1:3] == ("database login grafana_ro", ("AYE_GRAFANA_PG_PASSWORD",))
    orders(data)["user"] = "trusted"
    assert credentials(manifest_from(data), load_modules(), "edge", "backups") == []


def fake_pg_dump(bin_dir: Path) -> None:
    bin_dir.mkdir(exist_ok=True)
    path = bin_dir / "pg_dump"
    path.write_text(
        "#!/bin/sh\n"
        'for arg; do case "$arg" in --file=*) file=${arg#--file=} ;; esac; done\n'
        'printf \'PGDMP|%s|%s|%s|%s|%s|%s|%s\' "$*" "${PGHOST-unset}" "${PGPORT-unset}"'
        ' "${PGDATABASE-unset}" "${PGUSER-unset}" "${PGSSLMODE-unset}" "${PGPASSWORD-unset}"'
        ' > "$file"\n'
        'exit "${FAKE_PG_EXIT:-0}"\n',
        encoding="utf-8",
        newline="\n",
    )
    path.chmod(0o755)


def dumped(
    tmp_path: Path, *args: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    fake_pg_dump(tmp_path / "bin")
    environ = {**os.environ, "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}"}
    return subprocess.run(
        [shell(), DUMP.as_posix(), *args],
        capture_output=True,
        text=True,
        timeout=WAIT,
        check=False,
        env={**environ, **(env or {})},
    )


def aged(path: Path, days: int) -> Path:
    path.write_text("PGDMP-old", encoding="utf-8")
    moment = time.time() - days * DAY
    os.utime(path, (moment, moment))
    return path


def test_the_dump_script_runs_pg_dump_into_a_hidden_file_and_renames_it(tmp_path: Path) -> None:
    out = tmp_path / "acme-orders-20261209T0300Z.dump"
    args = [out.as_posix(), "10.8.0.1", "5432", "acme", "dump", "AYE_DUMP", "prefer", "14"]
    result = dumped(tmp_path, *args, env={"AYE_DUMP": "s3cr$t"})
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"db_dump.sh: wrote {out.as_posix()}\n"
    hidden = f"{tmp_path.as_posix()}/.acme-orders-20261209T0300Z.dump.tmp"
    assert out.read_text(encoding="utf-8") == (
        f"PGDMP|--format=custom --no-password --file={hidden}|10.8.0.1|5432|acme|dump|prefer|s3cr$t"
    )
    assert sorted(path.name for path in tmp_path.iterdir()) == [out.name, "bin"]
    if os.name != "nt":
        assert out.stat().st_mode & 0o777 == 0o600


def test_without_a_user_or_a_password_the_dump_leaves_libpq_its_defaults(tmp_path: Path) -> None:
    out = tmp_path / "a-20261209T0300Z.dump"
    result = dumped(tmp_path, out.as_posix(), "db", "5432", "acme", "", "", "require", "14")
    assert result.returncode == 0, result.stderr
    assert out.read_text(encoding="utf-8").endswith("|db|5432|acme|unset|require|unset")
    args = [out.as_posix(), "db", "5432", "acme", "u", "AYE_EMPTY", "prefer", "1"]
    result = dumped(tmp_path, *args, env={"AYE_EMPTY": ""})
    assert result.returncode == 0, result.stderr
    assert out.read_text(encoding="utf-8").endswith("|db|5432|acme|u|prefer|unset")


def test_after_a_dump_the_jobs_dumps_older_than_keep_days_are_deleted(tmp_path: Path) -> None:
    old = aged(tmp_path / "acme-orders-20261101T0300Z.dump", 20)
    recent = aged(tmp_path / "acme-orders-20261201T0300Z.dump", 8)
    other = aged(tmp_path / "acme-orders-2-20261101T0300Z.dump", 20)
    loose = aged(tmp_path / "acme-orders-manual.dump", 20)
    out = tmp_path / "acme-orders-20261209T0300Z.dump"
    result = dumped(tmp_path, out.as_posix(), "db", "5432", "acme", "u", "", "prefer", "14")
    assert result.returncode == 0, result.stderr
    assert not old.exists()
    assert recent.exists() and other.exists() and loose.exists() and out.exists()


def test_a_failed_dump_passes_its_code_on_and_keeps_every_older_dump(tmp_path: Path) -> None:
    old = aged(tmp_path / "acme-orders-20261101T0300Z.dump", 20)
    out = tmp_path / "acme-orders-20261209T0300Z.dump"
    args = [out.as_posix(), "db", "5432", "acme", "u", "", "prefer", "14"]
    result = dumped(tmp_path, *args, env={"FAKE_PG_EXIT": "3"})
    assert result.returncode == 3
    assert result.stderr == "db_dump.sh: pg_dump of acme at db:5432 exited 3\n"
    assert sorted(path.name for path in tmp_path.iterdir()) == [old.name, "bin"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["/d/a-1.dump", "db", "5432", "acme"], "usage: db_dump.sh output address port"),
        (["/d/a-1.dump", "db", "5432", "acme", "u", "lower", "prefer", "1"], "lower is not"),
        (["/d/a-1.dump", "db", "5432", "acme", "u", "9X", "prefer", "1"], "9X is not"),
        (["/d/a-1.dump", "db", "5432", "acme", "u", "A;B", "prefer", "1"], "A;B is not"),
        (["/d/a-1.dump", "db", "5432", "acme", "u", "", "prefer", "1d"], "keep_days 1d"),
        (["/d/a-1.dump", "db", "5432", "acme", "u", "", "prefer", ""], "keep_days  is"),
    ],
)
def test_the_dump_script_refuses_arguments_it_cannot_use(
    tmp_path: Path, args: list[str], message: str
) -> None:
    result = dumped(tmp_path, *args)
    assert result.returncode == 64
    assert message in result.stderr


def test_the_rendered_database_job_dumps_and_reports_through_the_wrapper(
    tmp_path: Path, data: dict[str, Any], modules: dict[str, Module]
) -> None:
    with_orders(data)
    textfile = tmp_path / "textfile"
    textfile.mkdir()
    data["hosts"]["edge"]["modules"]["node"]["textfile_dir"] = textfile.as_posix()
    script = edge_tree(data, modules)[ORDERS_SCRIPT]
    dumps = tmp_path / "dumps"
    dumps.mkdir()
    script = script.replace(f"{HOST_ROOT}/edge/backups/backup_run.sh", RUN.as_posix())
    script = script.replace("/var/backups/acme-orders", dumps.as_posix())
    path = tmp_path / "acme-orders.sh"
    path.write_text(script, encoding="utf-8", newline="\n")
    fake_pg_dump(tmp_path / "bin")
    docker = tmp_path / "bin" / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'expected="compose|-f|/opt/ayeops/edge/compose.yaml|exec|-T|backup-dumps|sh'
        '|/backups/db_dump.sh"\n'
        '[ "$1|$2|$3|$4|$5|$6|$7|$8" = "$expected" ] || exit 99\n'
        "shift 8\n"
        f'exec sh "{DUMP.as_posix()}" "$@"\n',
        encoding="utf-8",
        newline="\n",
    )
    docker.chmod(0o755)
    environ = {
        **os.environ,
        "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}",
        "AYE_ACME_DUMP_PASSWORD": "pw",
    }
    result = subprocess.run(
        [shell(), path.as_posix()],
        capture_output=True,
        text=True,
        timeout=WAIT,
        check=False,
        env=environ,
    )
    assert result.returncode == 0, result.stderr
    (dump,) = dumps.iterdir()
    assert re.fullmatch(r"acme-orders-[0-9]{8}T[0-9]{4}Z\.dump", dump.name)
    assert dump.read_text(encoding="utf-8").endswith("|10.8.0.1|5432|acme|acme_dump|prefer|pw")
    found = metrics(job_file(tmp_path, "acme-orders"))
    assert found[key("last_run_success", "acme-orders")] == "1"
    assert found[key("last_exit_code", "acme-orders")] == "0"


def test_a_hostile_database_name_stays_one_shell_word() -> None:
    hostile = "acme'\"\n`$(id)${HOME} #x"
    settings = {"node": {}, "backups": {"jobs": {"orders": dump_job()}}}
    source = {**SOURCE, "database": hostile}
    units = backup_units("edge", settings, {"acme-orders": ("central", source)})
    words = shlex.split(units["backups/jobs/orders.sh"])
    assert words[words.index("/backups/db_dump.sh") + 1 :] == [
        "$AYE_BACKUP_OUTPUT",
        "10.8.0.1",
        "5432",
        hostile,
        "grafana_ro",
        "AYE_GRAFANA_PG_PASSWORD",
        "prefer",
        "14",
    ]
