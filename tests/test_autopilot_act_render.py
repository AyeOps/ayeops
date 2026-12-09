from __future__ import annotations

import json
from typing import Any

import yaml

from ayeops.registry import Module
from tests.conftest import manifest_from, render_once, rules_hit, warnings_hit

ALLOWED = {"container-down": {"restart-container": {"confirm": "degraded"}}}
EXECUTOR_SECRET = "${AYE_AUTOPILOT_EXECUTOR_SECRET:?set AYE_AUTOPILOT_EXECUTOR_SECRET}"
ACT_ENV = (
    "AYE_AUTOPILOT_MODE",
    "AYE_AUTOPILOT_HOST",
    "AYE_AUTOPILOT_ACTIONS",
    "AYE_AUTOPILOT_ACTIONS_PER_HOUR",
    "AYE_AUTOPILOT_ACTIONS_PER_DAY",
    "AYE_AUTOPILOT_HEALTH_WINDOW",
    "AYE_AUTOPILOT_CONFIRM_MINUTES",
    "AYE_AUTOPILOT_HIT_RATE_FLOOR",
    "AYE_AUTOPILOT_HIT_RATE_MIN_RUNS",
    "AYE_AUTOPILOT_EXECUTOR",
    "AYE_AUTOPILOT_EXECUTOR_SECRET",
    "AYE_AUTOPILOT_TELEGRAM_TOKEN",
    "AYE_AUTOPILOT_CONFIRM_USERS",
)


def central(data: dict[str, Any]) -> dict[str, Any]:
    modules: dict[str, Any] = data["hosts"]["central"]["modules"]
    return modules


def act(data: dict[str, Any], **extra: Any) -> dict[str, Any]:
    central(data)["autopilot"].update({"mode": "act", "actions": ALLOWED, **extra})
    return data


def tree(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, str]:
    return render_once(manifest_from(data), modules)


def compose(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, Any]:
    found: dict[str, Any] = yaml.safe_load(tree(data, modules)["central/compose.yaml"])
    return found


def catalog(data: dict[str, Any], modules: dict[str, Module]) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(tree(data, modules)["central/autopilot/catalog.json"])
    return found


def act_findings(data: dict[str, Any]) -> list[str]:
    from ayeops.registry import load_modules
    from tests.conftest import check_once

    found = check_once(manifest_from(data), load_modules())
    return sorted(f"{f.path}: {f.message}" for f in found if f.rule == "autopilot-act")


def test_an_explicit_shadow_mode_renders_the_same_tree_as_the_default(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    default = tree(data, modules)
    central(data)["autopilot"]["mode"] = "shadow"
    assert tree(data, modules) == default


def test_shadow_mode_renders_no_executor(data: dict[str, Any], modules: dict[str, Module]) -> None:
    services = compose(data, modules)["services"]
    agent, reconciler = services["autopilot"], services["reconciler"]
    assert not set(ACT_ENV) & set(agent["environment"])
    assert "AYE_ONCALL_TELEGRAM_TOKEN" not in agent["environment"]
    assert not any("executor" in volume for volume in agent["volumes"])
    assert "AYE_RECONCILER_ACTIONS" not in reconciler["environment"]
    assert "AYE_RECONCILER_EXECUTOR_SOCKET" not in reconciler["environment"]
    assert "AYE_AUTOPILOT_EXECUTOR_SECRET" not in reconciler["environment"]
    assert not any("executor" in volume for volume in reconciler["volumes"])
    assert "autopilot-executor" not in compose(data, modules)["volumes"]
    rendered = tree(data, modules)
    assert "AYE_AUTOPILOT_EXECUTOR_SECRET" not in rendered["central/.env.example"]
    assert "AYE_AUTOPILOT_TELEGRAM_TOKEN" not in rendered["central/.env.example"]
    for entry in catalog(data, modules)["services"].values():
        assert "compose" not in entry and "probes" not in entry


def test_act_mode_hands_the_agent_its_policy_and_the_executor_socket_read_only(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    agent = compose(act(data), modules)["services"]["autopilot"]
    environment = agent["environment"]
    assert {name: environment.get(name) for name in ACT_ENV} == {
        "AYE_AUTOPILOT_MODE": "act",
        "AYE_AUTOPILOT_HOST": "central",
        "AYE_AUTOPILOT_ACTIONS": '{"container-down": {"restart-container": "degraded"}}',
        "AYE_AUTOPILOT_ACTIONS_PER_HOUR": "1",
        "AYE_AUTOPILOT_ACTIONS_PER_DAY": "3",
        "AYE_AUTOPILOT_HEALTH_WINDOW": "90",
        "AYE_AUTOPILOT_CONFIRM_MINUTES": "10",
        "AYE_AUTOPILOT_HIT_RATE_FLOOR": "0.8",
        "AYE_AUTOPILOT_HIT_RATE_MIN_RUNS": "10",
        "AYE_AUTOPILOT_EXECUTOR": "/executor/executor.sock",
        "AYE_AUTOPILOT_EXECUTOR_SECRET": EXECUTOR_SECRET,
        "AYE_AUTOPILOT_TELEGRAM_TOKEN": None,
        "AYE_AUTOPILOT_CONFIRM_USERS": None,
    }
    assert environment["AYE_ONCALL_TELEGRAM_TOKEN"] == (
        "${AYE_ONCALL_TELEGRAM_TOKEN:?set AYE_ONCALL_TELEGRAM_TOKEN}"
    )
    assert environment["AYE_AUTOPILOT_CHAT_ID"] == "100200300"
    assert environment["AYE_AUTOPILOT_POST_VERDICT"] == "false"
    assert "autopilot-executor:/executor:ro" in agent["volumes"]
    assert not any("docker.sock" in volume for volume in agent["volumes"])
    assert agent["user"] == "65534:65534"
    assert agent["read_only"] is True
    assert agent["cap_drop"] == ["ALL"]
    assert "ports" not in agent


def test_act_mode_opens_the_executor_of_the_reconciler_for_the_services_of_the_host(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    rendered = compose(act(data, actions_per_hour=2, actions_per_day=4), modules)
    reconciler = rendered["services"]["reconciler"]
    environment = reconciler["environment"]
    assert environment["AYE_RECONCILER_EXECUTOR_SOCKET"] == "/executor/executor.sock"
    assert environment["AYE_AUTOPILOT_EXECUTOR_SECRET"] == EXECUTOR_SECRET
    assert json.loads(environment["AYE_RECONCILER_ACTIONS"]) == {
        "actions": ["restart-container"],
        "targets": ["acme-apps/mcp", "acme-apps/web"],
        "per_hour": 2,
        "per_day": 4,
    }
    assert "autopilot-executor:/executor" in reconciler["volumes"]
    assert "autopilot-executor" in rendered["volumes"]
    assert "AYE_AUTOPILOT_EXECUTOR_SECRET=" in tree(data, modules)["central/.env.example"]


def test_act_mode_gives_the_catalog_probes_and_compose_names_of_the_host_only(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    services = catalog(act(data), modules)["services"]
    assert services["web"]["compose"] == {"project": "acme-apps", "service": "web"}
    assert services["web"]["probes"] == ["https://acme.example"]
    assert services["mcp"]["compose"] == {"project": "acme-apps", "service": "mcp"}
    assert services["acme-db"]["host"] == "edge"
    assert "compose" not in services["acme-db"]
    assert services["acme-db"]["probes"] == []


def test_the_confirm_bot_brings_its_token_and_the_users(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    act(data, confirm_bot=True, confirm_users=[42, 77])
    rendered = tree(data, modules)
    environment = yaml.safe_load(rendered["central/compose.yaml"])["services"]["autopilot"][
        "environment"
    ]
    assert environment["AYE_AUTOPILOT_TELEGRAM_TOKEN"] == (
        "${AYE_AUTOPILOT_TELEGRAM_TOKEN:?set AYE_AUTOPILOT_TELEGRAM_TOKEN}"
    )
    assert json.loads(environment["AYE_AUTOPILOT_CONFIRM_USERS"]) == ["42", "77"]
    assert "AYE_AUTOPILOT_TELEGRAM_TOKEN=" in rendered["central/.env.example"]


def test_act_mode_on_the_example_passes_the_check(data: dict[str, Any]) -> None:
    assert rules_hit(act(data)) == set()


def test_act_mode_warns_what_it_enables_and_what_stays_a_proposal(data: dict[str, Any]) -> None:
    from ayeops.registry import load_modules
    from ayeops.rules import check_warnings

    act(data)
    assert "autopilot-act" in warnings_hit(data)
    found = check_warnings(manifest_from(data), modules=load_modules())
    messages = sorted(f.message for f in found if f.rule == "autopilot-act")
    assert messages == [
        "container-down may run restart-container with confirm degraded; the agent acts only"
        " while the rank-1 hit rate and precision of container-down are at least 0.8 over 10"
        " labelled runs each, and journals why when they are not",
        "mode act reaches the services of central only; acme-db on edge stay proposals: no"
        " authenticated path to the reconciler of another host exists yet",
    ]
    central(data)["autopilot"]["actions"] = {
        "container-down": {"restart-container": {"confirm": "never"}}
    }
    found = check_warnings(manifest_from(data), modules=load_modules())
    assert any(
        f.path.endswith("restart-container.confirm") and "confirm never" in f.message for f in found
    )


def test_shadow_mode_warns_nothing(data: dict[str, Any]) -> None:
    assert "autopilot-act" not in warnings_hit(data)
    central(data)["autopilot"]["actions"] = ALLOWED
    assert "autopilot-act" not in warnings_hit(data)


def test_act_mode_refuses_unknown_classes_proposals_and_unknown_actions(
    data: dict[str, Any],
) -> None:
    act(
        data,
        actions={
            "container-down": {"restart-container": {}, "reboot-host": {}},
            "bad-change": {"redeploy-previous-render": {"confirm": "always"}},
            "flaky": {"restart-container": {}},
        },
    )
    path = "hosts.central.modules.autopilot.actions"
    assert act_findings(data) == [
        f"{path}.bad-change.redeploy-previous-render: redeploy-previous-render stays a"
        " proposal: only restart-container runs yet",
        f"{path}.container-down.reboot-host: reboot-host is not an action of the autopilot",
        f"{path}.flaky: flaky is not a cause class; the classes are container-down,"
        " bad-change, disk-full, host-down, dependency-down, cert-or-dns, other",
    ]


def test_act_mode_needs_actions_the_reconciler_and_oncall(data: dict[str, Any]) -> None:
    path = "hosts.central.modules.autopilot"
    act(data, actions={})
    assert act_findings(data) == [f"{path}.actions: mode act needs at least one allowed action"]
    act(data)
    central(data)["reconciler"]["dry_run"] = True
    assert act_findings(data) == [
        f"{path}.mode: mode act runs its actions through the reconciler, which runs with dry_run"
    ]
    del central(data)["reconciler"]
    del central(data)["oncall"]
    assert act_findings(data) == [
        f"{path}.mode: mode act reports every action to the on-call chat and needs oncall on"
        " the same host",
        f"{path}.mode: mode act runs its actions through the reconciler of the same host;"
        " enable reconciler there",
    ]


def test_a_confirm_bot_needs_its_users(data: dict[str, Any]) -> None:
    central(data)["autopilot"]["confirm_bot"] = True
    assert act_findings(data) == [
        "hosts.central.modules.autopilot.confirm_users: confirm_bot needs confirm_users, the"
        " Telegram user ids that may press Confirm"
    ]


def test_the_schema_refuses_a_bad_mode_and_confirm(data: dict[str, Any]) -> None:
    central(data)["autopilot"]["mode"] = "yolo"
    assert rules_hit(data)
    central(data)["autopilot"].update(
        {"mode": "act", "actions": {"container-down": {"restart-container": {"confirm": "x"}}}}
    )
    assert rules_hit(data)
