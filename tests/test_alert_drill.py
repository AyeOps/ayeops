from __future__ import annotations

from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml

from ayeops.cli import main
from ayeops.drill import (
    ALERT,
    DEFAULTS,
    DELIVERY_FILE,
    DELIVERY_QUERY,
    LABEL,
    REQUESTED,
    RULE,
    RUNBOOK,
    TITLE,
    alert_drill_context,
    drill_alert,
    drill_expr,
    drill_lines,
    drill_problems,
    first_in_month,
    grafana_place,
    iso_weekday,
    listing_problems,
    metrics_exposed,
    next_drill,
    request_commands,
    request_line,
    run,
    schedule_expr,
    schedule_text,
    spec_of,
    stale_seconds,
    week_offset,
)
from ayeops.registry import Module
from ayeops.sentinel import default_checks
from tests.conftest import manifest_from, render_once, rules_hit

RULES = "central/grafana/provisioning/alerting/rules.yaml"
POINTS = "central/grafana/provisioning/alerting/contact-points.yaml"
MONTHLY = {"every": "month", "day": "mon", "at": "10:00", "severity": "warning"}
WEEKLY = {**MONTHLY, "every": "week"}


def grafana(data: dict[str, Any]) -> dict[str, Any]:
    settings: dict[str, Any] = data["hosts"]["central"]["modules"]["grafana"]
    return settings


def without_drill(data: dict[str, Any]) -> dict[str, Any]:
    grafana(data).pop("drill", None)
    return data


def drill_rules(data: dict[str, Any], modules: dict[str, Module]) -> list[dict[str, Any]]:
    tree = render_once(manifest_from(data), modules)
    groups = yaml.safe_load(tree[RULES])["groups"]
    return [rule for group in groups if group["name"] == "drill" for rule in group["rules"]]


def rule_by_uid(data: dict[str, Any], modules: dict[str, Module], uid: str) -> dict[str, Any]:
    tree = render_once(manifest_from(data), modules)
    rules = [r for g in yaml.safe_load(tree[RULES])["groups"] for r in g["rules"]]
    found = [rule for rule in rules if rule["uid"] == uid]
    assert len(found) <= 1
    return found[0] if found else {}


def test_the_names_of_the_drill() -> None:
    assert (ALERT, TITLE, RUNBOOK, RULE, LABEL) == (
        "alert-drill",
        "Alert drill, nothing is broken",
        "alert-drill.md",
        "alert-drill",
        "drill",
    )
    assert REQUESTED == "ayeops_alert_drill_requested"
    assert DEFAULTS == {"every": "month", "day": "mon", "severity": "warning"}
    assert DELIVERY_FILE == "/tmp/delivery.json"
    assert DELIVERY_QUERY == (
        "time() - max(ayeops_grafana_reader_delivery_last_success_timestamp_seconds)"
    )


def test_a_drill_takes_the_defaults_for_what_it_leaves_out() -> None:
    assert spec_of({"drill": {"at": "07:30"}}) == {
        "every": "month",
        "day": "mon",
        "severity": "warning",
        "at": "07:30",
    }
    own = {"at": "07:30", "every": "week", "day": "fri", "severity": "critical"}
    assert spec_of({"drill": own}) == own


@pytest.mark.parametrize("settings", [None, {}, {"drill": None}, {"drill": {}}])
def test_no_drill_without_a_declared_one(settings: dict[str, Any] | None) -> None:
    assert spec_of(settings) is None


def test_the_stale_period_is_the_longest_gap_between_drills_plus_a_day() -> None:
    assert stale_seconds(MONTHLY) == 36 * 86400
    assert stale_seconds(WEEKLY) == 8 * 86400


@pytest.mark.parametrize(
    ("day", "at", "offset"),
    [
        ("thu", "00:00", 0),
        ("thu", "00:01", 60),
        ("fri", "00:00", 86400),
        ("mon", "10:00", 4 * 86400 + 36000),
        ("wed", "23:59", 6 * 86400 + 86340),
        ("sun", "00:00", 3 * 86400),
    ],
)
def test_the_week_offset_counts_from_the_thursday_of_the_epoch(
    day: str, at: str, offset: int
) -> None:
    assert week_offset({"day": day, "at": at}) == offset


def test_a_weekly_drill_is_a_ten_minute_window_of_the_week() -> None:
    assert schedule_expr(WEEKLY) == "vector(time() - 381600) % 604800 < bool 600"


def test_a_monthly_drill_is_the_weekly_window_within_the_first_seven_days() -> None:
    assert schedule_expr(MONTHLY) == (
        "(vector(time() - 381600) % 604800 < bool 600) * (day_of_month(vector(time())) <= bool 7)"
    )


def test_the_drill_fires_on_schedule_or_for_fifteen_minutes_after_a_request() -> None:
    assert drill_expr(WEEKLY) == (
        'max(label_replace(vector(time() - 381600) % 604800 < bool 600, "trigger", "schedule",'
        ' "", "") or label_replace(last_over_time(ayeops_alert_drill_requested[15m]) > bool 0,'
        ' "trigger", "manual", "", ""))'
    )


@pytest.mark.parametrize(
    ("day", "name"),
    [
        ("sun", "Sunday"),
        ("mon", "Monday"),
        ("tue", "Tuesday"),
        ("wed", "Wednesday"),
        ("thu", "Thursday"),
        ("fri", "Friday"),
        ("sat", "Saturday"),
    ],
)
def test_the_schedule_reads_as_a_sentence(day: str, name: str) -> None:
    assert schedule_text({**WEEKLY, "day": day}) == f"every {name} at 10:00 UTC"
    assert schedule_text({**MONTHLY, "day": day}) == f"the first {name} of every month at 10:00 UTC"


def test_the_drill_alert_carries_its_severity_and_says_it_is_a_drill() -> None:
    alert = drill_alert({**MONTHLY, "severity": "critical"})
    assert alert == {
        "name": "alert-drill",
        "title": "Alert drill, nothing is broken",
        "expr": drill_expr(MONTHLY),
        "for": "1m",
        "severity": "critical",
        "summary": "A drill of the alert path, nothing is broken: this message shows that a rule"
        " in Grafana still reaches this channel. It runs the first Monday of every month at"
        " 10:00 UTC and when aye drill asks for one",
        "runbook": "alert-drill.md",
    }


def test_the_reader_context_names_the_contact_point_and_the_period() -> None:
    assert alert_drill_context({"drill": {"at": "10:00"}}, "slack") == {
        "receiver": "slack",
        "max_age": 36 * 86400,
        "file": "/tmp/delivery.json",
    }
    assert alert_drill_context({"drill": {"at": "10:00", "every": "week"}}, "telegram") == {
        "receiver": "telegram",
        "max_age": 8 * 86400,
        "file": "/tmp/delivery.json",
    }
    assert alert_drill_context({"drill": None}, "telegram") == {}
    assert alert_drill_context(None, "telegram") == {}


@pytest.mark.parametrize(
    ("day", "index"),
    [("mon", 0), ("tue", 1), ("wed", 2), ("thu", 3), ("fri", 4), ("sat", 5), ("sun", 6)],
)
def test_weekdays_count_as_python_does(day: str, index: int) -> None:
    assert iso_weekday(day) == index


def test_the_first_weekday_of_a_month() -> None:
    assert first_in_month(2027, 1, 0) == date(2027, 1, 4)
    assert first_in_month(2027, 2, 0) == date(2027, 2, 1)
    assert first_in_month(2027, 1, 4) == date(2027, 1, 1)
    assert first_in_month(2027, 1, 3) == date(2027, 1, 7)
    assert first_in_month(2026, 12, 6) == date(2026, 12, 6)


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        ("2026-12-09 12:00", "2026-12-14 10:00"),
        ("2026-12-14 09:59", "2026-12-14 10:00"),
        ("2026-12-14 10:00", "2026-12-14 10:00"),
        ("2026-12-14 10:01", "2026-12-21 10:00"),
        ("2026-12-13 23:00", "2026-12-14 10:00"),
        ("2026-12-28 11:00", "2027-01-04 10:00"),
    ],
)
def test_the_next_weekly_drill(now: str, expected: str) -> None:
    assert next_drill(WEEKLY, at(now)) == at(expected)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        ("2026-12-01 00:00", "2026-12-07 10:00"),
        ("2026-12-07 10:00", "2026-12-07 10:00"),
        ("2026-12-07 10:01", "2027-01-04 10:00"),
        ("2026-12-31 23:59", "2027-01-04 10:00"),
        ("2027-01-05 00:00", "2027-02-01 10:00"),
        ("2026-11-30 12:00", "2026-12-07 10:00"),
    ],
)
def test_the_next_monthly_drill(now: str, expected: str) -> None:
    assert next_drill(MONTHLY, at(now)) == at(expected)


@pytest.mark.parametrize(
    ("every", "now", "expected"),
    [
        ("week", "2026-12-14 10:44", "2026-12-14 10:45"),
        ("week", "2026-12-14 10:46", "2026-12-21 10:45"),
        ("month", "2026-12-07 10:30", "2026-12-07 10:45"),
        ("month", "2026-12-07 10:46", "2027-01-04 10:45"),
    ],
)
def test_the_next_drill_keeps_the_minute_of_its_time(every: str, now: str, expected: str) -> None:
    spec = {**MONTHLY, "every": every, "at": "10:45"}
    assert next_drill(spec, at(now)) == at(expected)


def test_the_next_drill_is_counted_in_utc() -> None:
    kyiv = timezone(timedelta(hours=2))
    now = datetime(2026, 12, 7, 11, 30, tzinfo=kyiv)
    assert next_drill(MONTHLY, now) == at("2026-12-07 10:00")
    assert next_drill(MONTHLY, now).tzinfo is UTC
    late = datetime(2026, 12, 7, 12, 1, tzinfo=kyiv)
    assert next_drill(MONTHLY, late) == at("2027-01-04 10:00")


def test_the_drill_is_found_on_the_grafana_host(data: dict[str, Any]) -> None:
    place = grafana_place(manifest_from(data))
    assert place is not None
    host, settings = place
    assert host == "central"
    assert settings["drill"] == {"at": "10:00"}
    assert settings["root_url"] == "https://grafana.ops.acme.example"


def test_grafana_on_a_later_host_is_found_too(data: dict[str, Any]) -> None:
    data["hosts"]["edge"]["modules"]["grafana"] = data["hosts"]["central"]["modules"].pop("grafana")
    place = grafana_place(manifest_from(data))
    assert place is not None
    assert place[0] == "edge"


def test_no_place_without_grafana(data: dict[str, Any]) -> None:
    del data["hosts"]["central"]["modules"]["grafana"]
    assert grafana_place(manifest_from(data)) is None


def test_the_store_port_counts_only_when_exposed(data: dict[str, Any]) -> None:
    assert metrics_exposed(manifest_from(data), "central") is True
    assert metrics_exposed(manifest_from(data), "edge") is False
    data["hosts"]["central"]["modules"]["metrics"]["expose"] = []
    assert metrics_exposed(manifest_from(data), "central") is False


def test_the_request_is_one_sample_pushed_to_the_store() -> None:
    assert request_line("http://10.0.0.1:8428") == (
        "curl -fsS --data-binary 'ayeops_alert_drill_requested 1'"
        " http://10.0.0.1:8428/api/v1/import/prometheus"
    )


def test_the_request_runs_on_the_host_and_from_the_network_when_exposed(
    data: dict[str, Any],
) -> None:
    assert request_commands(manifest_from(data), "central") == [
        "on central:",
        "  " + request_line("http://127.0.0.1:8428"),
        "or from the private network:",
        "  " + request_line("http://10.8.0.1:8428"),
    ]
    data["hosts"]["central"]["modules"]["metrics"]["expose"] = []
    assert request_commands(manifest_from(data), "central") == [
        "on central:",
        "  " + request_line("http://127.0.0.1:8428"),
    ]


def test_a_host_without_an_address_is_reached_by_its_name(data: dict[str, Any]) -> None:
    del data["hosts"]["central"]["address"]
    lines = request_commands(manifest_from(data), "central")
    assert lines[3] == "  " + request_line("http://central:8428")


def test_a_drill_needs_a_contact_point(data: dict[str, Any]) -> None:
    assert drill_problems(manifest_from(data)) == []
    data["alerting"] = {"contact": "none"}
    assert drill_problems(manifest_from(data)) == [
        (
            "hosts.central.modules.grafana.drill",
            "alert-drill",
            "a drill proves that alerts reach the contact point, and alerting.contact is none:"
            " set a contact or remove drill",
        )
    ]
    assert drill_problems(manifest_from(without_drill(data))) == []
    del data["hosts"]["central"]["modules"]["grafana"]
    assert drill_problems(manifest_from(data)) == []


def test_the_check_refuses_a_drill_without_a_contact_point(data: dict[str, Any]) -> None:
    assert "alert-drill" not in rules_hit(data)
    data["alerting"] = {"contact": "none"}
    assert "alert-drill" in rules_hit(data)
    assert "alert-drill" not in rules_hit(without_drill(data))


def test_the_drill_takes_its_name_from_the_alerts_of_the_fleet(data: dict[str, Any]) -> None:
    grafana(data)["drill"] = {"at": "10:00"}
    data["services"]["web"]["alerts"] = [
        *data["services"]["web"].get("alerts", []),
        {
            "name": "alert-drill",
            "expr": "up == bool 0",
            "severity": "warning",
            "runbook": "web",
        },
    ]
    assert "alert-unique" in rules_hit(data)
    assert "alert-unique" not in rules_hit(without_drill(data))


def test_the_drill_lines_say_when_where_and_how(data: dict[str, Any]) -> None:
    manifest = manifest_from(data)
    lines = drill_lines(manifest, "central", MONTHLY, at("2026-12-09 12:00"))
    assert lines == [
        "alert drill the first Monday of every month at 10:00 UTC, severity warning,"
        " to the telegram contact point",
        "next drill: 2027-01-04 10:00 UTC (2027-01-04 12:00 Europe/Kyiv)",
        "no delivery to telegram for 36d fires alert-delivery-stale",
        "start a drill now, it fires for about 15 minutes:",
        *request_commands(manifest, "central"),
    ]


def test_the_listing_reports_the_schema_before_the_drill(data: dict[str, Any]) -> None:
    data["alerting"] = {"contact": "none"}
    assert [p[1] for p in listing_problems(manifest_from(data))] == ["alert-drill"]
    data["bogus"] = 1
    assert {p[1] for p in listing_problems(manifest_from(data))} == {"schema"}
    data["ayeops"] = ">=99"
    assert {p[1] for p in listing_problems(manifest_from(data))} == {"ayeops-version"}


def write(tmp_path: Path, data: dict[str, Any]) -> Path:
    path = tmp_path / "ayeops.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def minimal(**grafana_settings: Any) -> dict[str, Any]:
    return {
        "version": 1,
        "project": "shop",
        "runbook_base_url": "https://runbooks.example",
        "hosts": {
            "box": {
                "arch": "amd64",
                "modules": {"metrics": {"role": "server"}, "grafana": grafana_settings},
            }
        },
    }


def test_run_prints_the_drill(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path, minimal(drill={"at": "06:00", "every": "week", "day": "tue"}))
    assert run(path, at("2026-12-09 12:00")) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [
        "alert drill every Tuesday at 06:00 UTC, severity warning, to the telegram contact point",
        "next drill: 2026-12-15 06:00 UTC (2026-12-15 06:00 UTC)",
        "no delivery to telegram for 8d fires alert-delivery-stale",
        "start a drill now, it fires for about 15 minutes:",
        "on box:",
        "  " + request_line("http://127.0.0.1:8428"),
    ]


def test_run_without_a_time_reads_the_clock_in_utc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[Any] = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            asked.append(tz)
            return at("2026-12-09 12:00")

    monkeypatch.setattr("ayeops.drill.datetime", Clock)
    path = write(tmp_path, minimal(drill={"at": "06:00", "every": "week", "day": "tue"}))
    assert run(path) == 0
    assert asked == [UTC]
    assert "next drill: 2026-12-15 06:00 UTC (2026-12-15 06:00 UTC)" in capsys.readouterr().out


def test_run_without_a_drill_says_how_to_add_one(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path, minimal())
    assert run(path, at("2026-12-09 12:00")) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"{path}: no alert drill, set drill of the grafana module\n"


def test_run_without_grafana_says_so_too(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = minimal()
    del data["hosts"]["box"]["modules"]["grafana"]
    path = write(tmp_path, data)
    assert run(path) == 1
    assert capsys.readouterr().err == f"{path}: no alert drill, set drill of the grafana module\n"


def test_run_stops_on_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    data = minimal(drill={"at": "06:00"})
    data["alerting"] = {"contact": "none"}
    path = write(tmp_path, data)
    assert run(path) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.splitlines() == [
        "error [alert-drill] hosts.box.modules.grafana.drill: a drill proves that alerts reach"
        " the contact point, and alerting.contact is none: set a contact or remove drill",
        f"{path}: no drill shown, fix the errors first",
    ]


def test_the_cli_runs_the_drill(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = write(tmp_path, minimal(drill={"at": "06:00"}))
    assert main(["drill", str(path)]) == 0
    assert capsys.readouterr().out.startswith("alert drill the first Monday of every month")


def test_the_rule_renders_in_its_own_group_with_the_drill_label(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    rules = drill_rules(data, modules)
    assert len(rules) == 1
    rule = rules[0]
    assert rule["uid"] == "aye-alert-drill"
    assert rule["title"] == "Alert drill, nothing is broken"
    assert rule["labels"]["drill"] == "true"
    assert rule["labels"]["severity"] == "warning"
    assert "service" not in rule["labels"]
    assert rule["for"] == "1m"
    assert (rule["noDataState"], rule["execErrState"]) == ("OK", "Error")
    assert rule["data"][0]["model"]["expr"] == drill_expr({**DEFAULTS, "at": "10:00"})
    assert rule["annotations"]["runbook_url"] == (
        "https://github.com/AyeOps/ayeops/blob/main/docs/runbooks/alert-drill.md"
    )


def test_no_drill_rule_without_a_drill(data: dict[str, Any], modules: dict[str, Module]) -> None:
    assert drill_rules(without_drill(data), modules) == []


def test_the_delivery_alerts_come_with_the_drill(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    stale = rule_by_uid(data, modules, "aye-alert-delivery-stale")
    failing = rule_by_uid(data, modules, "aye-alert-delivery-failing")
    assert stale["labels"]["severity"] == "warning"
    assert stale["for"] == "1h"
    assert failing["labels"]["severity"] == "critical"
    assert failing["for"] == "10m"
    plain = without_drill(data)
    assert rule_by_uid(plain, modules, "aye-alert-delivery-stale") == {}
    assert rule_by_uid(plain, modules, "aye-alert-delivery-failing") == {}


def test_the_autopilot_never_receives_a_drill(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    points = yaml.safe_load(render_once(manifest_from(data), modules)[POINTS])
    routes = {route["receiver"]: route for route in points["policies"][0]["routes"]}
    assert ["drill", "!=", "true"] in routes["autopilot"]["object_matchers"]
    assert routes["oncall"]["object_matchers"] == [["severity", "=~", "critical|page"]]


def test_the_reader_runs_for_the_drill_alone(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    central = data["hosts"]["central"]["modules"]
    for name in ("incidents", "status", "autopilot", "mcp"):
        central.pop(name, None)
    central["ingress"]["routes"].pop("hub", None)
    tree = render_once(manifest_from(data), modules)
    services = yaml.safe_load(tree["central/compose.yaml"])["services"]
    environment = services["grafana-reader"]["environment"]
    assert environment["AYE_GRAFANA_READER_DELIVERY_RECEIVER"] == "telegram"
    assert environment["AYE_GRAFANA_READER_DELIVERY_MAX_AGE"] == "3110400"
    assert environment["AYE_GRAFANA_READER_DELIVERY_FILE"] == "/tmp/delivery.json"
    jobs = yaml.safe_load(tree["central/vmagent/scrape.yaml"])["scrape_configs"]
    assert "grafana-reader" in [job["job_name"] for job in jobs]
    alone = render_once(manifest_from(without_drill(data)), modules)
    assert "grafana-reader" not in yaml.safe_load(alone["central/compose.yaml"])["services"]


def test_the_reader_of_a_consumer_has_no_delivery_settings_without_a_drill(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = render_once(manifest_from(without_drill(data)), modules)
    environment = yaml.safe_load(tree["central/compose.yaml"])["services"]["grafana-reader"][
        "environment"
    ]
    assert not [key for key in environment if "DELIVERY" in key]


def test_the_sentinel_watches_the_delivery_record(data: dict[str, Any]) -> None:
    checks = {c["name"]: c for c in default_checks(manifest_from(data), "central")}
    assert checks["delivery"] == {
        "name": "delivery",
        "kind": "fresh",
        "url": "http://10.8.0.1:8428/api/v1/query",
        "query": DELIVERY_QUERY,
        "max_age_seconds": 36 * 86400,
    }
    grafana(data)["drill"] = {"at": "10:00", "every": "week"}
    checks = {c["name"]: c for c in default_checks(manifest_from(data), "central")}
    assert checks["delivery"]["max_age_seconds"] == 8 * 86400
    names = [c["name"] for c in default_checks(manifest_from(without_drill(data)), "central")]
    assert names == ["grafana", "victoriametrics", "samples"]
