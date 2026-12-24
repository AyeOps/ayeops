from __future__ import annotations

import copy
import json
from typing import Any

import pytest
import yaml

from ayeops.backups import Job, backups_context
from ayeops.datastores import (
    Copy,
    apart,
    claimed_jobs,
    copies_of,
    datastore_problems,
    datastore_warnings,
    duration_seconds,
    is_database,
    job_rpos,
    merged_modules,
    offsite_age,
    offsite_copy,
    offsite_lag,
    offsite_max_age,
    offsite_source_problems,
    offsite_source_warnings,
    offsite_sources,
    resolve_copies,
    spoken,
)
from ayeops.manifest import Manifest
from ayeops.registry import MODULES_DIR, Module
from ayeops.render import compose_file_services, host_compose
from ayeops.rules import Finding, check_warnings
from tests.conftest import manifest_from, rules_hit, warnings_hit

URL = "s3:https://s3.eu-central-003.backblazeb2.com/acme-backups/edge"
HOUR = 3600
Problem = tuple[str, str, str]


def db(data: dict[str, Any]) -> dict[str, Any]:
    service: dict[str, Any] = data["services"]["acme-db"]
    return service


def declared(data: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = db(data)["data"]
    return found


def edge(data: dict[str, Any]) -> dict[str, Any]:
    modules: dict[str, Any] = data["hosts"]["edge"]["modules"]
    return modules


def problems(data: dict[str, Any]) -> list[Problem]:
    return datastore_problems(manifest_from(data))


def rules(data: dict[str, Any]) -> list[str]:
    return [rule for _, rule, _ in problems(data)]


def messages(data: dict[str, Any], rule: str) -> list[str]:
    return [message for _, found, message in problems(data) if found == rule]


def in_utc(data: dict[str, Any]) -> None:
    edge(data)["backups"]["timezone"] = "UTC"
    edge(data)["offsite"]["timezone"] = "UTC"


def append_only_store(data: dict[str, Any]) -> None:
    central = data["hosts"]["central"]["modules"]
    central["objectstore"] = {"provider": "rest-server", "expose": [8000]}


def services(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, Any]:
    result: dict[str, Any] = host_compose(manifest_from(data), "edge", modules)["services"]
    return result


def no_compose(manifest: Manifest, host: str) -> dict[str, dict[str, Any]]:
    return {}


@pytest.mark.parametrize(
    ("text", "seconds"), [("30m", 1800), ("26h", 26 * HOUR), ("2d", 48 * HOUR), ("90m", 5400)]
)
def test_a_duration_is_minutes_hours_or_days(text: str, seconds: int) -> None:
    assert duration_seconds(text) == seconds


@pytest.mark.parametrize("text", ["0h", "26", "1w", "h", " 2h", "2h "])
def test_anything_else_is_not_a_duration(text: str) -> None:
    with pytest.raises(ValueError, match="is not a duration"):
        duration_seconds(text)


def test_seconds_are_spoken_in_whole_hours_or_else_minutes() -> None:
    assert spoken(26 * HOUR) == "26h"
    assert spoken(5400) == "90m"
    assert spoken(HOUR + 60) == "61m"


def test_the_example_declares_its_database_and_passes(data: dict[str, Any]) -> None:
    assert declared(data) == {
        "engine": "postgres",
        "backup": "acme-db",
        "rpo": "27h",
        "rto": "4h",
        "copies": ["host", "offsite"],
    }
    assert problems(data) == []
    assert rules_hit(data) == set()
    assert check_warnings(manifest_from(data)) == []


@pytest.mark.parametrize(
    "value",
    [
        {"engine": "postgres"},
        {"backup": "acme-db"},
        {"engine": "oracle", "backup": "acme-db"},
        {"engine": "postgres", "backup": "Acme"},
        {"engine": "postgres", "backup": "acme-db", "rpo": "26"},
        {"engine": "postgres", "backup": "acme-db", "rto": "1w"},
        {"engine": "postgres", "backup": "acme-db", "copies": []},
        {"engine": "postgres", "backup": "acme-db", "copies": ["host", "host"]},
        {"engine": "postgres", "backup": "acme-db", "copies": ["cloud"]},
        {"engine": "postgres", "backup": "acme-db", "unknown": True},
    ],
)
def test_a_data_block_outside_the_schema_is_rejected(
    data: dict[str, Any], value: dict[str, Any]
) -> None:
    db(data)["data"] = value
    assert rules_hit(data) == {"schema"}


def test_the_backup_job_must_exist_on_the_service_host(data: dict[str, Any]) -> None:
    declared(data)["backup"] = "nightly"
    assert rules_hit(data) == {"data-backup"}
    assert problems(data) == [
        (
            "services.acme-db.data.backup",
            "data-backup",
            "no backups job nightly on edge; its jobs: acme-db",
        )
    ]


def test_a_host_without_the_backups_module_has_no_job_to_name(data: dict[str, Any]) -> None:
    del edge(data)["backups"]
    assert problems(data)[0] == (
        "services.acme-db.data.backup",
        "data-backup",
        "edge runs no backups module: declare the job acme-db in its backups jobs",
    )


def test_the_jobs_a_host_runs_are_listed_for_an_unknown_one(data: dict[str, Any]) -> None:
    second_job(data)
    declared(data)["backup"] = "nightly"
    assert messages(data, "data-backup") == [
        "no backups job nightly on edge; its jobs: acme-db, shop"
    ]


def test_a_built_in_dump_counts_as_a_job(data: dict[str, Any]) -> None:
    edge(data)["backups"] = {}
    declared(data)["backup"] = "secrets"
    assert messages(data, "data-backup") == ["no backups job secrets on edge; its jobs: none"]
    edge(data)["secrets"] = {"url": "https://secrets.acme.example"}
    assert messages(data, "data-backup") == []


def test_a_dump_older_than_the_rpo_before_it_counts_as_missing_fails(
    data: dict[str, Any],
) -> None:
    edge(data)["backups"]["jobs"]["acme-db"]["grace"] = "3h"
    assert rules_hit(data) == {"backup-rpo"}
    assert problems(data) == [
        (
            "services.acme-db.data.rpo",
            "backup-rpo",
            "the job acme-db counts as missing only after 28h (the longest gap between its"
            " runs plus grace), longer than the rpo 27h: run it more often or shorten its grace",
        )
    ]


def test_a_daily_off_site_copy_cannot_hold_an_rpo_under_a_day(data: dict[str, Any]) -> None:
    declared(data)["rpo"] = "25h"
    assert messages(data, "backup-rpo") == [
        "the job acme-db counts as missing only after 26h (the longest gap between its runs"
        " plus grace), longer than the rpo 25h: run it more often or shorten its grace",
        "the daily off-site copy of edge at 05:30 can be 27h old (the longest gap between two"
        " copies plus retry_minutes, and 1h from the start of the dump to its copy), longer than"
        " the rpo 25h",
    ]


def test_an_age_equal_to_the_rpo_passes(data: dict[str, Any]) -> None:
    in_utc(data)
    declared(data)["rpo"] = "26h"
    assert problems(data) == []
    declared(data)["rpo"] = "1559m"
    assert len(messages(data, "backup-rpo")) == 1
    declared(data)["rpo"] = "25h"
    assert len(messages(data, "backup-rpo")) == 1
    declared(data)["rpo"] = "1499m"
    assert len(messages(data, "backup-rpo")) == 2


def test_the_retry_after_a_failed_copy_counts_towards_the_off_site_age(
    data: dict[str, Any],
) -> None:
    in_utc(data)
    declared(data)["rpo"] = "26h"
    edge(data)["offsite"]["retry_minutes"] = 61
    assert messages(data, "backup-rpo") == [
        "the daily off-site copy of edge at 05:30 can be 1561m old (the longest gap between"
        " two copies plus retry_minutes, and 1h from the start of the dump to its copy), longer"
        " than the rpo 26h"
    ]


def test_without_offsite_in_copies_only_the_dump_is_held_to_the_rpo(
    data: dict[str, Any],
) -> None:
    edge(data)["backups"]["timezone"] = "UTC"
    declared(data)["rpo"] = "25h"
    declared(data)["copies"] = ["host"]
    assert problems(data) == []


def test_without_an_rpo_nothing_is_measured_against_it(data: dict[str, Any]) -> None:
    del declared(data)["rpo"]
    edge(data)["backups"]["jobs"]["acme-db"]["schedule"] = "30 4 * * 1"
    assert problems(data) == []


def test_a_schedule_that_does_not_parse_is_left_to_backup_schedule(data: dict[str, Any]) -> None:
    edge(data)["backups"]["jobs"]["acme-db"]["schedule"] = "60 4 * * *"
    assert rules_hit(data) == {"backup-schedule"}
    in_utc(data)
    declared(data)["rpo"] = "25h"
    assert problems(data) == []
    declared(data)["rpo"] = "24h"
    assert messages(data, "backup-rpo") == [
        "the daily off-site copy of edge at 05:30 can be 25h old (the longest gap between two"
        " copies plus retry_minutes, and 0h from the start of the dump to its copy), longer than"
        " the rpo 24h"
    ]


def test_the_off_site_age_is_the_longest_daily_gap_plus_one_retry() -> None:
    base = {"schedule": "05:30", "retry_minutes": 60}
    assert offsite_age({**base, "timezone": "UTC"}) == 25 * HOUR
    assert offsite_age({**base, "timezone": "Europe/Berlin"}) == 26 * HOUR
    assert offsite_age({**base, "timezone": "Mars/Base"}) is None
    assert offsite_age({**base, "schedule": "5:x", "timezone": "UTC"}) is None


def test_the_dump_must_land_where_offsite_copies_from(data: dict[str, Any]) -> None:
    edge(data)["offsite"]["source"] = "/var/backups/other/*.dump"
    assert rules_hit(data) == {"backup-placement"}
    assert problems(data) == [
        (
            "services.acme-db.data.copies",
            "backup-placement",
            "offsite on edge copies /var/backups/other/*.dump, the job acme-db writes"
            " /var/backups/acme/acme-$(date -u +%Y%m%dT%H%MZ).dump: the off-site copy holds"
            " another file",
        )
    ]


def test_a_pattern_that_never_matches_the_dump_holds_another_file(data: dict[str, Any]) -> None:
    edge(data)["offsite"]["source"] = "/var/backups/acme/shop-*.dump"
    assert messages(data, "backup-placement") == [
        "offsite on edge copies /var/backups/acme/shop-*.dump, the job acme-db writes"
        " /var/backups/acme/acme-$(date -u +%Y%m%dT%H%MZ).dump: the off-site copy holds another"
        " file"
    ]


SOURCE = "hosts.edge.modules.offsite.source"
FIRST = "/var/backups/acme/acme-*.dump"
SECOND = "/var/backups/acme/shop-*.gz"


def second_job(data: dict[str, Any], folder: str = "/var/backups/acme") -> None:
    edge(data)["backups"]["jobs"]["shop"] = {
        "schedule": "0 5 * * 0",
        "output": f"{folder}/shop-$(date -u +%Y%m%d).gz",
        "command": "shop-dump",
    }


def second_service(data: dict[str, Any]) -> None:
    twin = copy.deepcopy(db(data))
    twin["data"]["backup"] = "shop"
    del twin["data"]["rpo"]
    data["services"]["shop-db"] = twin


def sent(data: dict[str, Any]) -> list[dict[str, Any]]:
    manifest = manifest_from(data)
    return offsite_sources(manifest, "edge", merged_modules(manifest, "edge"))


def test_two_services_cannot_share_the_one_file_a_single_pattern_copies(
    data: dict[str, Any],
) -> None:
    second_job(data, "/var/backups/shop")
    second_service(data)
    edge(data)["offsite"]["source"] = "/var/backups/acme/*"
    shared = (
        "offsite on edge copies one file, the newest match of /var/backups/acme/*, for the jobs"
        " acme-db, shop together: give every job its own entry in source, with a pattern only"
        " its dumps match"
    )
    assert problems(data) == [
        ("services.acme-db.data.copies", "backup-placement", shared),
        (
            "services.shop-db.data.copies",
            "backup-placement",
            "offsite on edge copies /var/backups/acme/*, the job shop writes"
            " /var/backups/shop/shop-$(date -u +%Y%m%d).gz: the off-site copy holds another file",
        ),
    ]
    second_job(data)
    assert messages(data, "backup-placement") == [shared, shared]
    for name in ("acme-db", "shop"):
        job = edge(data)["backups"]["jobs"][name]
        del job["output"], job["command"]
    assert messages(data, "backup-placement") == [shared, shared]


def test_the_dumps_of_an_undeclared_neighbour_can_hide_the_declared_one(
    data: dict[str, Any],
) -> None:
    second_job(data)
    assert problems(data) == []
    edge(data)["offsite"]["source"] = "/var/backups/acme/*"
    assert messages(data, "backup-placement") == [
        "offsite on edge copies one file, the newest match of /var/backups/acme/*, for the jobs"
        " acme-db, shop together: give every job its own entry in source, with a pattern only"
        " its dumps match"
    ]
    edge(data)["offsite"]["source"] = {"acme-db": "/var/backups/acme/*"}
    assert len(messages(data, "backup-placement")) == 1
    edge(data)["offsite"]["source"] = {"acme-db": FIRST}
    assert problems(data) == []


def test_two_services_dumped_by_one_job_share_its_copy(data: dict[str, Any]) -> None:
    data["services"]["acme-db-twin"] = copy.deepcopy(db(data))
    assert problems(data) == []


def test_a_source_per_job_copies_the_dumps_of_both_services(data: dict[str, Any]) -> None:
    second_job(data)
    second_service(data)
    edge(data)["offsite"]["source"] = {
        "acme-db": FIRST,
        "shop": {"files": SECOND, "verify": "none"},
    }
    assert problems(data) == []
    assert offsite_source_problems(manifest_from(data)) == []
    assert "offsite-source" not in warnings_hit(data)
    assert sent(data) == [
        {
            "backup": "acme-db",
            "files": FIRST,
            "lag": HOUR,
            "min_bytes": 1,
            "verify": "pg_dump",
        },
        {
            "backup": "shop",
            "files": SECOND,
            "lag": 6 * 24 * HOUR + 1800,
            "min_bytes": 1,
            "verify": "none",
        },
    ]


def test_the_smallest_size_of_a_job_goes_with_its_source_but_not_the_one_of_a_directory(
    data: dict[str, Any],
) -> None:
    job = edge(data)["backups"]["jobs"]["acme-db"]
    job["min_bytes"] = 1000
    assert [item["min_bytes"] for item in sent(data)] == [1000]
    job["output"] = "/var/backups/acme"
    assert [item["min_bytes"] for item in sent(data)] == [1]


def test_a_service_whose_job_has_no_source_has_no_off_site_copy(data: dict[str, Any]) -> None:
    second_job(data)
    edge(data)["offsite"]["source"] = {"shop": SECOND}
    assert messages(data, "backup-placement") == [
        "offsite on edge copies the dumps of shop and none of the job acme-db: add acme-db to its"
        " source"
    ]
    edge(data)["offsite"]["source"] = {"shop": SECOND, "files": "/srv/*.tar"}
    assert messages(data, "backup-placement") == [
        "offsite on edge copies the dumps of files, shop and none of the job acme-db: add acme-db"
        " to its source"
    ]


def test_a_service_that_keeps_its_dump_on_the_host_claims_no_off_site_copy(
    data: dict[str, Any],
) -> None:
    second_job(data, "/var/backups/shop")
    second_service(data)
    data["services"]["shop-db"]["data"]["copies"] = ["host"]
    assert problems(data) == []
    manifest = manifest_from(data)
    assert claimed_jobs(manifest, "edge") == {"acme-db"}
    assert claimed_jobs(manifest, "central") == set()


def test_a_single_pattern_takes_the_schedule_of_the_one_job_behind_it(
    data: dict[str, Any],
) -> None:
    files = "/var/backups/acme/*.dump"
    known = {
        "backup": "acme-db",
        "files": files,
        "lag": HOUR,
        "min_bytes": 1,
        "verify": "pg_dump",
    }
    unknown = {**known, "backup": "", "lag": 24 * HOUR}
    assert sent(data) == [known]
    declaration = db(data).pop("data")
    assert sent(data) == [known]
    job = edge(data)["backups"]["jobs"]["acme-db"]
    del job["output"], job["command"]
    assert sent(data) == [unknown]
    db(data)["data"] = declaration
    assert sent(data) == [known]
    edge(data)["offsite"]["source"] = {"acme-db": files}
    assert sent(data) == [known]
    job["schedule"] = "61 4 * * *"
    assert sent(data) == [{**known, "lag": 24 * HOUR}]
    del edge(data)["offsite"]
    assert sent(data) == []


def test_a_single_pattern_over_the_dumps_of_two_jobs_warns_and_names_no_job(
    data: dict[str, Any],
) -> None:
    second_job(data)
    del db(data)["data"]
    edge(data)["offsite"]["source"] = "/var/backups/acme/*"
    expected = (
        SOURCE,
        "offsite-source",
        "the jobs acme-db, shop write dumps that match /var/backups/acme/*, and only the newest"
        " of them is copied: give every job its own entry in source, with a pattern only its"
        " dumps match",
    )
    assert offsite_source_warnings(manifest_from(data)) == [expected]
    assert "offsite-source" in warnings_hit(data)
    assert [item["backup"] for item in sent(data)] == [""]
    edge(data)["offsite"]["source"] = {"acme-db": "/var/backups/acme/*"}
    (found,) = offsite_source_warnings(manifest_from(data))
    assert found == (f"{SOURCE}.acme-db", "offsite-source", expected[2])
    edge(data)["offsite"]["source"] = {"acme-db": FIRST}
    assert offsite_source_warnings(manifest_from(data)) == []
    edge(data)["backups"]["jobs"]["files"] = {"schedule": "0 3 * * *"}
    edge(data)["offsite"]["source"] = {"files": "/srv/*.tar", "shop": "/var/backups/acme/*"}
    assert [path for path, _, _ in offsite_source_warnings(manifest_from(data))] == [
        f"{SOURCE}.shop"
    ]


def test_a_shared_pattern_a_service_relies_on_is_an_error_and_not_also_a_warning(
    data: dict[str, Any],
) -> None:
    second_job(data)
    edge(data)["offsite"]["source"] = "/var/backups/acme/*"
    assert rules_hit(data) == {"backup-placement"}
    assert offsite_source_warnings(manifest_from(data)) == []


def test_settings_outside_the_schema_are_left_to_module_settings(data: dict[str, Any]) -> None:
    edge(data)["offsite"]["source"] = 5
    assert rules_hit(data) == {"module-settings"}
    assert offsite_source_warnings(manifest_from(data)) == []
    edge(data)["offsite"]["source"] = FIRST
    edge(data)["backups"]["jobs"] = ["acme-db"]
    assert offsite_source_warnings(manifest_from(data)) == []


def test_a_source_names_a_job_of_its_host(data: dict[str, Any]) -> None:
    edge(data)["offsite"]["source"] = {"acme-db": FIRST, "nightly": "/var/backups/n/*.dump"}
    assert rules_hit(data) == {"offsite-source"}
    manifest = manifest_from(data)
    assert offsite_source_problems(manifest) == [
        (
            f"{SOURCE}.nightly",
            "offsite-source",
            "no backups job nightly on edge; its jobs: acme-db",
        )
    ]
    assert [item["lag"] for item in sent(data)] == [HOUR, 24 * HOUR]
    second_job(data)
    assert [message for _, _, message in offsite_source_problems(manifest_from(data))] == [
        "no backups job nightly on edge; its jobs: acme-db, shop"
    ]
    del edge(data)["backups"]
    assert [message for _, _, message in offsite_source_problems(manifest_from(data))] == [
        "no backups job acme-db on edge; its jobs: none",
        "no backups job nightly on edge; its jobs: none",
    ]


def test_the_patterns_of_two_jobs_must_not_match_one_file(data: dict[str, Any]) -> None:
    second_job(data)
    edge(data)["offsite"]["source"] = {"acme-db": FIRST, "shop": "/var/backups/acme/*-1.dump"}
    assert offsite_source_problems(manifest_from(data)) == [
        (
            f"{SOURCE}.shop",
            "offsite-source",
            "/var/backups/acme/*-1.dump can match the dumps of acme-db too, copied from"
            f" {FIRST}: give each job a pattern only its dumps match",
        )
    ]
    edge(data)["offsite"]["source"]["shop"] = "/var/backups/shop/*-1.dump"
    assert offsite_source_problems(manifest_from(data)) == []


def test_the_age_of_a_dump_at_its_copy_follows_both_schedules() -> None:
    offsite = {"schedule": "05:30", "timezone": "UTC", "settle_minutes": 15}
    assert offsite_lag(offsite, Job("a", "15 5 * * *", "UTC")) == 900
    assert offsite_lag(offsite, Job("a", "16 5 * * *", "UTC")) == 24 * HOUR + 840
    assert offsite_lag({**offsite, "settle_minutes": 14}, Job("a", "16 5 * * *", "UTC")) == 840
    assert offsite_lag(offsite, Job("a", "61 5 * * *", "UTC")) is None
    assert offsite_lag({**offsite, "timezone": "Mars/Base"}, Job("a", "1 5 * * *", "UTC")) is None


@pytest.mark.parametrize("output", ["/var/backups/other", "/var/backups/other/", "/srv/MAX/"])
def test_a_job_writing_a_directory_has_only_one_file_of_it_off_site(
    data: dict[str, Any], output: str
) -> None:
    folder = output.rstrip("/")
    files = f"{folder}/*.dump"
    edge(data)["backups"]["jobs"]["acme-db"]["output"] = output
    edge(data)["offsite"]["source"] = files
    message = (
        f"the job acme-db writes the directory {folder} and offsite on edge copies one file of"
        f" it, the newest match of {files}: write one file and set output to it, or declare one"
        " job per dump"
    )
    placed = ("services.acme-db.data.copies", "backup-placement", message)
    assert problems(data) == [placed]
    assert offsite_source_warnings(manifest_from(data)) == []
    edge(data)["offsite"]["source"] = {"acme-db": files}
    assert problems(data) == [placed]
    del db(data)["data"]
    assert offsite_source_warnings(manifest_from(data)) == [
        (f"{SOURCE}.acme-db", "offsite-source", message)
    ]
    edge(data)["offsite"]["source"] = files
    assert offsite_source_warnings(manifest_from(data)) == [(SOURCE, "offsite-source", message)]
    edge(data)["offsite"]["source"] = "/var/backups/elsewhere/*.dump"
    assert message not in [text for _, _, text in offsite_source_warnings(manifest_from(data))]


def test_a_file_of_another_job_in_a_written_directory_is_still_a_shared_pattern(
    data: dict[str, Any],
) -> None:
    second_job(data)
    edge(data)["backups"]["jobs"]["shop"]["output"] = "/var/backups/acme"
    assert messages(data, "backup-placement") == [
        "offsite on edge copies one file, the newest match of /var/backups/acme/*.dump, for the"
        " jobs acme-db, shop together: give every job its own entry in source, with a pattern"
        " only its dumps match"
    ]


def test_a_source_no_job_is_known_to_write_warns_that_a_dump_is_expected_every_day(
    data: dict[str, Any],
) -> None:
    files = "/var/backups/acme/*.dump"
    unknown = (
        SOURCE,
        "offsite-source",
        f"aye cannot tell which job writes {files}, so offsite-stale expects a new file every 24"
        " hours: for a rarer dump declare the job with its schedule in backups and name it in"
        " source",
    )
    assert offsite_source_warnings(manifest_from(data)) == []
    declaration = db(data).pop("data")
    assert offsite_source_warnings(manifest_from(data)) == []
    job = edge(data)["backups"]["jobs"]["acme-db"]
    del job["output"], job["command"]
    job["schedule"] = "0 3 * * 0"
    assert offsite_source_warnings(manifest_from(data)) == [unknown]
    assert "offsite-source" in warnings_hit(data)
    edge(data)["offsite"]["source"] = {"acme-db": files}
    assert offsite_source_warnings(manifest_from(data)) == []
    assert [item["lag"] for item in sent(data)] == [6 * 24 * HOUR + 9000]
    edge(data)["offsite"]["source"] = files
    del edge(data)["backups"]
    assert offsite_source_warnings(manifest_from(data)) == [unknown]
    db(data)["data"] = declaration
    assert offsite_source_warnings(manifest_from(data)) == []


@pytest.mark.parametrize("output", ["/var/backups/$(hostname)/acme.dump", None])
def test_an_output_folder_aye_cannot_know_is_not_compared(
    data: dict[str, Any], output: str | None
) -> None:
    job = edge(data)["backups"]["jobs"]["acme-db"]
    if output is None:
        del job["output"], job["command"]
    else:
        job["output"] = output
    edge(data)["offsite"]["source"] = "/var/backups/other/*.dump"
    assert problems(data) == []


@pytest.mark.parametrize("source", ["/var/backups/*/acme.dump", "/acme.dump"])
def test_a_source_offsite_source_refuses_is_left_to_that_rule(
    data: dict[str, Any], source: str
) -> None:
    edge(data)["offsite"]["source"] = source
    assert problems(data) == []


def test_without_offsite_in_copies_the_host_needs_no_offsite_module(
    data: dict[str, Any],
) -> None:
    del edge(data)["offsite"]
    declared(data)["copies"] = ["host"]
    assert problems(data) == []


def test_copies_default_to_the_dump_on_the_host() -> None:
    assert copies_of({}) == ["host"]
    assert copies_of({"copies": ["offsite"]}) == ["offsite"]


def test_a_service_on_an_unknown_host_is_left_to_service_provided(data: dict[str, Any]) -> None:
    db(data)["host"] = "nowhere"
    assert problems(data) == []
    assert job_rpos(manifest_from(data), "nowhere") == {}


def test_offsite_in_copies_needs_the_offsite_module(data: dict[str, Any]) -> None:
    del edge(data)["offsite"]
    assert problems(data) == [
        (
            "services.acme-db.data.copies",
            "backup-placement",
            "edge runs no offsite module, so no copy of the dump leaves the host",
        )
    ]


def test_a_critical_service_needs_an_append_only_copy(data: dict[str, Any]) -> None:
    db(data)["criticality"] = "critical"
    assert problems(data) == [
        (
            "services.acme-db.data.copies",
            "backup-placement",
            "no copy is append-only, so whoever takes over edge can delete them all: copy"
            " off-site to an objectstore with provider rest-server, or to a url target with"
            " append_only: true",
        )
    ]
    append_only_store(data)
    assert problems(data) == []


def test_a_critical_service_needs_two_copies_in_different_zones(data: dict[str, Any]) -> None:
    db(data)["criticality"] = "critical"
    append_only_store(data)
    declared(data)["copies"] = ["host"]
    assert messages(data, "backup-placement") == [
        "a critical service needs at least two copies of its dump in different zones,"
        " the host and offsite",
        "no copy is append-only, so whoever takes over edge can delete them all: copy off-site"
        " to an objectstore with provider rest-server, or to a url target with append_only:"
        " true",
    ]


def test_copies_in_one_zone_do_not_stand_apart(data: dict[str, Any]) -> None:
    db(data)["criticality"] = "critical"
    append_only_store(data)
    data["hosts"]["central"]["zone"] = "office"
    assert messages(data, "backup-placement") == ["every copy of the dump stands in zone 'office'"]


def test_a_copy_without_a_zone_cannot_be_told_apart(data: dict[str, Any]) -> None:
    db(data)["criticality"] = "critical"
    append_only_store(data)
    del data["hosts"]["edge"]["zone"]
    assert messages(data, "backup-placement") == [
        "name the zone of edge, so aye check can tell the copies stand apart"
    ]
    del data["hosts"]["central"]["zone"]
    assert messages(data, "backup-placement") == [
        "name the zone of central, edge, so aye check can tell the copies stand apart"
    ]


def test_copies_with_the_provider_of_the_service_host_share_its_fate(
    data: dict[str, Any],
) -> None:
    db(data)["criticality"] = "critical"
    append_only_store(data)
    data["hosts"]["edge"]["provider"] = "example-cloud"
    assert messages(data, "backup-placement") == [
        "every copy stands with provider 'example-cloud', like edge: one account or one outage"
        " takes them all; keep one with another provider"
    ]
    data["hosts"]["central"]["provider"] = "other-cloud"
    assert problems(data) == []
    del data["hosts"]["central"]["provider"]
    assert problems(data) == []


def test_a_url_target_stands_outside_the_fleet(data: dict[str, Any]) -> None:
    db(data)["criticality"] = "critical"
    data["hosts"]["edge"]["provider"] = "example-cloud"
    del data["hosts"]["edge"]["zone"]
    edge(data)["offsite"]["target"] = {"url": URL, "append_only": True}
    assert problems(data) == []
    edge(data)["offsite"]["target"] = {"url": URL}
    assert [message[:26] for message in messages(data, "backup-placement")] == [
        "no copy is append-only, so"
    ]


def test_placement_is_held_only_against_critical_services(data: dict[str, Any]) -> None:
    declared(data)["copies"] = ["host"]
    for level in ("high", "normal", "low"):
        db(data)["criticality"] = level
        assert problems(data) == []


def test_two_copies_stand_apart_by_zone_or_by_leaving_the_fleet() -> None:
    office = Copy("edge", "office", None)
    datacenter = Copy("central", "datacenter", None)
    unknown = Copy("central", None, None)
    outside = Copy(URL, None, None, True)
    assert apart(office, datacenter)
    assert not apart(office, office)
    assert not apart(office, unknown)
    assert not apart(unknown, office)
    assert apart(office, outside)
    assert apart(outside, office)
    assert not apart(outside, outside)


def copies(data: dict[str, Any]) -> list[Copy]:
    manifest = manifest_from(data)
    return resolve_copies(manifest, "edge", declared(data), merged_modules(manifest, "edge"))


def test_a_copy_carries_the_place_it_stands_in(data: dict[str, Any]) -> None:
    data["hosts"]["edge"]["provider"] = "example-cloud"
    data["hosts"]["central"]["provider"] = "other-cloud"
    here = Copy("edge", "office", "example-cloud")
    assert copies(data) == [here, Copy("central", "datacenter", "other-cloud")]
    drilled(data, 90)
    assert copies(data) == [
        here,
        Copy("central", "datacenter", "other-cloud", append_only=True, drill_minutes=90),
    ]
    edge(data)["offsite"]["target"] = {"url": URL, "append_only": True}
    assert copies(data) == [here, Copy(URL, None, None, outside=True, append_only=True)]
    edge(data)["offsite"]["target"] = {"url": URL}
    assert copies(data) == [here, Copy(URL, None, None, outside=True)]


def test_an_off_site_copy_without_a_target_has_no_place(data: dict[str, Any]) -> None:
    assert offsite_copy(manifest_from(data), {}, "acme-db") == Copy("", None, None)


def drilled(data: dict[str, Any], max_minutes: int) -> None:
    append_only_store(data)
    edge(data)["offsite"]["restore_drill"] = {
        "engine": "postgres",
        "version": 18,
        "max_minutes": max_minutes,
        "checks": [{"name": "orders", "query": "select count(*) as value from orders"}],
    }


def test_a_drill_allowed_to_run_longer_than_the_rto_fails_backup_rto(
    data: dict[str, Any],
) -> None:
    drilled(data, 300)
    assert problems(data) == [
        (
            "services.acme-db.data.rto",
            "backup-rto",
            "the restore drill on central may run 300 minutes before it fails, longer than the"
            " rto 4h: set its max_minutes to at most 240, so a restore slower than the rto"
            " fails the drill",
        )
    ]
    edge(data)["offsite"]["restore_drill"]["max_minutes"] = 240
    assert problems(data) == []
    edge(data)["offsite"]["restore_drill"].update(max_minutes=300, backup="acme-db")
    assert len(messages(data, "backup-rto")) == 1
    edge(data)["offsite"]["restore_drill"]["backup"] = "shop"
    assert messages(data, "backup-rto") == []


def test_without_a_drill_or_an_rto_the_rto_is_documentation(data: dict[str, Any]) -> None:
    declared(data)["rto"] = "5m"
    assert problems(data) == []
    drilled(data, 300)
    del declared(data)["rto"]
    assert problems(data) == []


def test_a_garage_store_runs_no_drill_to_hold_against_the_rto(data: dict[str, Any]) -> None:
    drilled(data, 300)
    data["hosts"]["central"]["modules"]["objectstore"] = {"expose": [3900]}
    assert messages(data, "backup-rto") == []


def test_reserved_services_and_services_without_data_are_not_checked(
    data: dict[str, Any],
) -> None:
    declared(data)["backup"] = "nightly"
    db(data)["state"] = "planned"
    assert problems(data) == []
    db(data)["state"] = "live"
    del db(data)["data"]
    assert problems(data) == []


def test_the_rpo_of_a_job_is_the_tightest_its_services_declare(data: dict[str, Any]) -> None:
    manifest = manifest_from(data)
    assert job_rpos(manifest, "edge") == {"acme-db": 27 * HOUR}
    assert job_rpos(manifest, "central") == {}
    twin = copy.deepcopy(db(data))
    twin["data"]["rpo"] = "30h"
    data["services"]["acme-db-twin"] = twin
    declared(data)["rpo"] = "1d"
    assert job_rpos(manifest_from(data), "edge") == {"acme-db": 24 * HOUR}
    del declared(data)["rpo"]
    assert job_rpos(manifest_from(data), "edge") == {"acme-db": 30 * HOUR}


def test_the_off_site_threshold_drops_to_a_shorter_rpo(data: dict[str, Any]) -> None:
    assert offsite_max_age(manifest_from(data), "edge") == 26 * HOUR
    assert offsite_max_age(manifest_from(data), "central") == 26 * HOUR
    declared(data)["rpo"] = "26h"
    assert offsite_max_age(manifest_from(data), "edge") == 25 * HOUR
    declared(data)["rpo"] = "28h"
    assert offsite_max_age(manifest_from(data), "edge") == 26 * HOUR
    twin = copy.deepcopy(db(data))
    twin["data"]["rpo"] = "20h"
    data["services"]["acme-db-twin"] = twin
    assert offsite_max_age(manifest_from(data), "edge") == 19 * HOUR
    del data["services"]["acme-db-twin"]
    edge(data)["backups"]["jobs"]["acme-db"]["schedule"] = "61 4 * * *"
    declared(data)["rpo"] = "25h"
    assert offsite_max_age(manifest_from(data), "edge") == 25 * HOUR
    declared(data)["backup"] = "nightly"
    assert offsite_max_age(manifest_from(data), "edge") == 25 * HOUR
    declared(data)["copies"] = ["host"]
    assert offsite_max_age(manifest_from(data), "edge") == 26 * HOUR


def test_the_missing_threshold_of_a_job_drops_to_a_shorter_rpo() -> None:
    settings = {"backups": {"jobs": {"a-db": {"schedule": "0 4 * * *", "grace": "2h"}}}}
    assert backups_context(settings, {"a-db": 20 * HOUR}) == {
        "ages": {"a-db": 20 * HOUR},
        "jobs": f"a-db={20 * HOUR}",
        "rpo": f"a-db={20 * HOUR}",
    }
    assert backups_context(settings, {"a-db": 30 * HOUR, "gone": 60})["jobs"] == f"a-db={26 * HOUR}"
    assert backups_context(settings, {"a-db": 30 * HOUR, "gone": 60})["rpo"] == f"a-db={30 * HOUR}"
    assert backups_context(settings)["rpo"] == ""


def test_the_rendered_agents_carry_the_thresholds(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    declared(data)["rpo"] = "25h"
    found = services(data, modules)
    assert found["offsite"]["environment"]["AYE_OFFSITE_MAX_AGE_SECONDS"] == str(24 * HOUR)
    assert found["backup-jobs"]["environment"]["AYE_BACKUP_JOBS"] == f"acme-db={25 * HOUR}"
    assert found["backup-jobs"]["environment"]["AYE_BACKUP_RPO"] == f"acme-db={25 * HOUR}"


def test_offsite_stale_reads_the_threshold_and_falls_back_to_26_hours() -> None:
    spec = yaml.safe_load((MODULES_DIR / "offsite" / "module.yaml").read_text(encoding="utf-8"))
    (alert,) = [alert for alert in spec["alerts"] if alert["name"] == "offsite-stale"]
    assert "> bool on (host, project, group)" in alert["expr"]
    assert "max by (host, project, group) (ayeops_offsite_max_age_seconds) or " in alert["expr"]
    assert alert["expr"].endswith("* 0 + 93600)")


def test_the_reliability_board_shows_the_rpo_next_to_the_dump_age() -> None:
    board = json.loads(
        (MODULES_DIR / "grafana" / "dashboards" / "reliability.json").read_text(encoding="utf-8")
    )
    (panel,) = [panel for panel in board["panels"] if panel["id"] == 17]
    assert panel["ayeopsRequires"] == ["backups"]
    exprs = [target["expr"] for target in panel["targets"]]
    assert all("ayeops_backup_rpo_seconds" in expr for expr in exprs)
    assert "ayeops_backup_last_success_timestamp_seconds" in exprs[0]


@pytest.mark.parametrize(
    "reference",
    [
        "postgres:18.1-alpine",
        "docker.io/library/mariadb:11.4",
        "bitnami/postgresql:16@sha256:0123",
        "mongo:8",
        "MySQL:8",
        "registry.example:5000/team/postgres",
        "postgresql@16-main.service",
        "mysql.service",
        "mongod.service",
    ],
)
def test_a_database_is_told_by_its_image_or_unit(reference: str) -> None:
    assert is_database(reference)


@pytest.mark.parametrize(
    "reference",
    [
        "nginx:1.29",
        "postgrest/postgrest:12",
        "prometheuscommunity/postgres-exporter:0.17",
        "",
        None,
    ],
)
def test_other_images_are_no_database(reference: str | None) -> None:
    assert not is_database(reference)


def test_a_critical_database_without_data_warns(data: dict[str, Any]) -> None:
    del db(data)["data"]
    db(data)["criticality"] = "critical"
    manifest = manifest_from(data)
    expected = (
        "services.acme-db",
        "data-declared",
        "a critical service on the unit postgresql.service keeps data, and has no data: declare"
        " its engine, backup job, rpo and copies so aye check can hold the backups to them",
    )
    assert datastore_warnings(manifest, no_compose) == [expected]
    assert check_warnings(manifest) == [Finding(*expected, severity="warning")]
    assert rules_hit(data) == set()


def test_a_critical_service_on_a_database_image_warns(data: dict[str, Any]) -> None:
    def images(manifest: Manifest, host: str) -> dict[str, dict[str, Any]]:
        return {"web": {"image": "postgres:18.1"}} if host == "central" else {}

    assert datastore_warnings(manifest_from(data), images) == [
        (
            "services.web",
            "data-declared",
            "a critical service on the image postgres:18.1 keeps data, and has no data: declare"
            " its engine, backup job, rpo and copies so aye check can hold the backups to them",
        )
    ]
    data["services"]["web"]["criticality"] = "high"
    assert datastore_warnings(manifest_from(data), images) == []


def test_the_example_web_service_runs_nginx_and_does_not_warn(data: dict[str, Any]) -> None:
    assert datastore_warnings(manifest_from(data), compose_file_services) == []


def test_a_compose_file_that_does_not_parse_warns_nothing(data: dict[str, Any]) -> None:
    def broken(manifest: Manifest, host: str) -> dict[str, dict[str, Any]]:
        raise yaml.YAMLError("bad")

    assert datastore_warnings(manifest_from(data), broken) == []


def test_a_declared_or_reserved_database_does_not_warn(data: dict[str, Any]) -> None:
    db(data)["criticality"] = "critical"
    assert datastore_warnings(manifest_from(data), no_compose) == []
    del db(data)["data"]
    db(data)["state"] = "disabled"
    assert datastore_warnings(manifest_from(data), no_compose) == []
