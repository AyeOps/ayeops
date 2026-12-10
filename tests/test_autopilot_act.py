from __future__ import annotations

import hashlib
import hmac
import io
import json
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from email.message import Message
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import WAIT
from tests.test_autopilot_agent import (
    API_KEY,
    CATALOG,
    NOON,
    SECRET,
    Clock,
    FakeHttp,
    api_answer,
    autopilot,
    grafana_alert,
    payload,
    sample,
    vm,
)
from tests.test_reconciler import agent as reconciler

RULE_EXPR = str(CATALOG.rules["aye-web-down"]["expr"])
PROBE_QUERY = 'max(probe_success{job="blackbox-http",instance="https://acme.example"})'
SERVICES: dict[str, dict[str, Any]] = {
    "web": {
        "host": "central",
        "container": "acme-apps[-_]web[-_][0-9]+",
        "description": "Public website",
        "probes": ["https://acme.example"],
        "compose": {"project": "acme-apps", "service": "web"},
    },
    "api": {
        "host": "central",
        "container": "acme-apps[-_]api[-_][0-9]+",
        "compose": {"project": "acme-apps", "service": "api"},
    },
    "edge": {"host": "edge", "compose": {"project": "acme-edge", "service": "edge"}},
    "cdn": {"host": "central"},
}
ACT_CATALOG = autopilot.Catalog(rules=CATALOG.rules, services=SERVICES)
ALLOWED = {"container-down": {"restart-container": "always"}}
POLICY = autopilot.Policy(
    actions=ALLOWED,
    host="central",
    floor=0.0,
    min_runs=0,
    users=frozenset({"42"}),
    chat_id="-100",
)
FIRST = {
    "cause": "the web container exited after an out-of-memory kill",
    "cause_class": "container-down",
    "confidence": "high",
    "evidence": ["exit code 137"],
    "action": "restart-container",
    "target": "web",
}
DONE = {
    "ok": True,
    "reason": "",
    "errors": [],
    "before": {"acme-apps-web-1": {"state": "exited"}},
    "after": {"acme-apps-web-1": {"state": "running"}},
    "restarted": ["acme-apps-web-1"],
    "running": True,
    "seconds": 12.0,
}


class ActHttp(FakeHttp):
    def __init__(self, clock: Clock) -> None:
        super().__init__(clock)
        self.probe: list[float] = []
        self.rule: list[float] = []
        self.queries: list[str] = []

    def take(self, values: list[float]) -> float | None:
        if not values:
            return None
        return values.pop(0) if len(values) > 1 else values[0]

    def __call__(
        self, url: str, body: bytes | None, headers: Mapping[str, str], timeout: float
    ) -> bytes:
        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query).get("query", [""])[0]
        if parsed.path == "/api/v1/query" and query in (PROBE_QUERY, RULE_EXPR):
            self.queries.append(query)
            value = self.take(self.probe if query == PROBE_QUERY else self.rule)
            if value is None:
                return vm([])
            return vm([sample(value, instance="https://acme.example")])
        return super().__call__(url, body, headers, timeout)


def the_alert(**labels: Any) -> Any:
    found = autopilot.alerts_from(payload(grafana_alert(**labels)))
    return found[0][1]


class Rig:
    def __init__(
        self,
        tmp_path: Path,
        policy: Any = POLICY,
        records: Sequence[Mapping[str, Any]] = (),
        ask: bool = True,
        reply: Mapping[str, Any] = DONE,
    ) -> None:
        self.clock = Clock(NOON)
        self.http = ActHttp(self.clock)
        self.journal = autopilot.Journal(tmp_path)
        for record in records:
            self.journal.append(record)
        self.counters = autopilot.Counters()
        self.collector = autopilot.Collector(
            self.http, "http://victoriametrics:8428", "http://loki:3100", ACT_CATALOG, self.clock
        )
        self.reply: Mapping[str, Any] = reply
        self.fail: Exception | None = None
        self.after: list[float] = [1.0]
        self.took = 12.0
        self.requests: list[dict[str, Any]] = []
        self.asked: list[tuple[str, str]] = []
        self.reports: list[str] = []
        self.queue: list[Callable[[], None]] = []
        self.sleeps: list[float] = []
        self.actor = autopilot.Actor(
            policy,
            self.collector,
            self.journal,
            self.counters,
            self.clock,
            self.queue.append,
            self.execute,
            self.sleep,
            self.reports.append,
            self.ask if ask else None,
        )

    def execute(self, request: Mapping[str, Any]) -> Mapping[str, Any]:
        self.requests.append(dict(request))
        if self.fail is not None:
            raise self.fail
        self.clock.now += self.took
        self.http.probe = list(self.after)
        return self.reply

    def ask(self, text: str, token: str) -> None:
        self.asked.append((text, token))

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.clock.now += seconds

    def drain(self) -> None:
        while self.queue:
            self.queue.pop(0)()

    def run(self, run_id: str = "run-1", kept: bool = True, **labels: str) -> Any:
        return autopilot.Run(run_id, the_alert(**labels), NOON - 40, NOON, kept=kept)

    def verdict(self, *hypotheses: Mapping[str, Any]) -> dict[str, Any]:
        return {"hypotheses": list(hypotheses) if hypotheses else [FIRST]}

    def actions(self, status: str | None = None) -> list[dict[str, Any]]:
        found = [r for r in self.journal.records() if r.get("kind") == "action"]
        return [r for r in found if status is None or r.get("status") == status]

    def consider(self, *hypotheses: Mapping[str, Any], run_id: str = "run-1") -> Any:
        return self.actor.consider(self.run(run_id), self.verdict(*hypotheses))

    def token(self) -> str:
        return self.asked[-1][1]

    def metric(self, name: str, **labels: str) -> float:
        return float(self.counters.get(name, **labels))


def policy(**changes: Any) -> Any:
    fields = {
        "actions": ALLOWED,
        "host": "central",
        "floor": 0.0,
        "min_runs": 0,
        "users": frozenset({"42"}),
        "chat_id": "-100",
        **changes,
    }
    return autopilot.Policy(**fields)


def hypothesis(**changes: Any) -> dict[str, Any]:
    return {**FIRST, **changes}


def test_parse_actions_reads_the_allowlist() -> None:
    text = json.dumps({"container-down": {"restart-container": "degraded"}})
    assert autopilot.parse_actions(text) == {"container-down": {"restart-container": "degraded"}}
    assert autopilot.parse_actions("") == {}
    assert autopilot.parse_actions("{}") == {}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[]", "AYE_AUTOPILOT_ACTIONS is not a JSON object"),
        ('{"flaky": {"restart-container": "always"}}', "'flaky' is not a cause class"),
        ('{"container-down": ["restart-container"]}', "the actions of container-down are not"),
        (
            '{"bad-change": {"redeploy-previous-render": "always"}}',
            "'redeploy-previous-render' cannot run, it stays a proposal",
        ),
        (
            '{"container-down": {"restart-container": "sometimes"}}',
            "confirm 'sometimes' is not one of always, degraded, never",
        ),
    ],
)
def test_parse_actions_refuses_what_cannot_run(text: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        autopilot.parse_actions(text)


@pytest.mark.parametrize(
    ("mode", "down", "needed"),
    [
        ("never", True, False),
        ("never", False, False),
        ("never", None, False),
        ("degraded", True, False),
        ("degraded", False, True),
        ("degraded", None, True),
        ("always", True, True),
        ("always", False, True),
        ("always", None, True),
    ],
)
def test_confirm_needed_by_mode_and_state(mode: str, down: bool | None, needed: bool) -> None:
    assert autopilot.confirm_needed(mode, down) is needed


def test_rate_reason_counts_the_last_hour_and_day_with_exact_edges() -> None:
    now = NOON
    hour, day = autopilot.HOUR, autopilot.DAY
    assert autopilot.rate_reason([], now, 1, 3) is None
    assert autopilot.rate_reason([now - hour + 0.1], now, 1, 3) == "rate-limit-hour"
    assert autopilot.rate_reason([now - hour], now, 1, 3) is None
    assert autopilot.rate_reason([now - 10], now, 2, 3) is None
    assert autopilot.rate_reason([now - 10, now - 20], now, 2, 3) == "rate-limit-hour"
    spread = [now - 2 * hour, now - 3 * hour, now - day + 0.1]
    assert autopilot.rate_reason(spread, now, 1, 3) == "rate-limit-day"
    assert autopilot.rate_reason([*spread[:2], now - day], now, 1, 3) is None
    assert autopilot.rate_reason(iter(spread), now, 1, 4) is None


@pytest.mark.parametrize(
    ("target", "alert_service", "reason", "name"),
    [
        ("web", "web", "", "web"),
        (" web ", "web", "", "web"),
        ("acme-apps-web-1", "web", "", "web"),
        ("acme-apps_web_2", "", "", "web"),
        ("", "web", "no-target", ""),
        ("   ", "web", "no-target", ""),
        ("postgres", "web", "no-target", ""),
        ("api", "web", "not-the-alert-service", ""),
        ("edge", "", "other-host", ""),
        ("cdn", "", "not-a-target", ""),
    ],
)
def test_resolve_target(target: str, alert_service: str, reason: str, name: str) -> None:
    assert autopilot.resolve_target(target, alert_service, SERVICES, "central") == (reason, name)


def test_resolve_target_refuses_a_name_that_matches_two_services() -> None:
    services = {
        "web": {"host": "central", "compose": {"project": "p", "service": "web"}},
        "admin": {"host": "central", "compose": {"project": "p", "service": "admin"}},
    }
    assert autopilot.resolve_target("web-admin", "", services, "central") == (
        "ambiguous-target",
        "",
    )
    assert autopilot.resolve_target("web", "", services, "central") == ("", "web")


def test_an_exact_service_name_wins_over_a_container_pattern() -> None:
    services = {
        "web": {"host": "central", "compose": {"project": "p", "service": "web"}},
        "proxy": {
            "host": "central",
            "container": "web",
            "compose": {"project": "p", "service": "proxy"},
        },
    }
    assert autopilot.resolve_target("web", "", services, "central") == ("", "web")


def test_series_match_compares_only_shared_labels() -> None:
    assert autopilot.series_match({"instance": "a"}, {"host": "central"})
    assert autopilot.series_match({"host": "central"}, {"host": "central"})
    assert not autopilot.series_match({"host": "edge"}, {"host": "central"})


def labelled(run_id: str, first: str, rank: int, cause: str) -> list[dict[str, Any]]:
    action = {"container-down": "restart-container", "bad-change": "redeploy-previous-render"}
    return [
        {
            "kind": "run",
            "run": run_id,
            "status": "ok",
            "hypotheses": [hypothesis(cause_class=first, action=action[first])],
        },
        {
            "kind": "outcome",
            "run": run_id,
            "recorded_at": "2026-10-14T12:00:00+03:00",
            "matched_rank": rank,
            "cause_class": cause,
        },
    ]


def test_gates_count_hits_by_the_fixed_cause_and_precision_by_the_named_one() -> None:
    records = [
        *labelled("a", "container-down", 1, "container-down"),
        *labelled("b", "container-down", 1, "container-down"),
        *labelled("c", "container-down", 0, "bad-change"),
        *labelled("d", "bad-change", 1, "bad-change"),
        {"kind": "run", "run": "e", "status": "ok", "hypotheses": [FIRST]},
    ]
    found = autopilot.gates(autopilot.index_of(records))
    assert found == {
        "bad-change": autopilot.Gate(labelled=2, hits=1, named=1, right=1),
        "container-down": autopilot.Gate(labelled=2, hits=2, named=3, right=2),
    }
    assert found["container-down"].hit_rate == 1.0
    assert found["container-down"].precision == pytest.approx(2 / 3)
    assert autopilot.Gate().hit_rate == 0.0
    assert autopilot.Gate().precision == 0.0


@pytest.mark.parametrize(
    ("gate", "reason"),
    [
        (autopilot.Gate(labelled=10, hits=8, named=10, right=8), None),
        (autopilot.Gate(labelled=9, hits=9, named=10, right=10), "too-few-labelled-runs"),
        (autopilot.Gate(labelled=10, hits=10, named=9, right=9), "too-few-labelled-runs"),
        (autopilot.Gate(labelled=10, hits=7, named=10, right=10), "hit-rate-below-floor"),
        (autopilot.Gate(labelled=10, hits=10, named=10, right=7), "precision-below-floor"),
    ],
)
def test_gate_reason_edges(gate: Any, reason: str | None) -> None:
    assert autopilot.gate_reason(gate, 0.8, 10) == reason


def test_autopilot_fix_only_for_a_healthy_action() -> None:
    action = {
        "action": "restart-container",
        "service": "web",
        "restarted": ["acme-apps-web-1"],
        "healthy": True,
        "healthy_after_seconds": 20.0,
    }
    fix = autopilot.autopilot_fix(action)
    assert fix == autopilot.Fix(
        "autopilot",
        "container-down",
        ("web", "acme-apps-web-1"),
        True,
        "the autopilot ran restart-container on web, healthy after 20.0 s",
    )
    assert autopilot.autopilot_fix({**action, "healthy": False}) is None
    assert autopilot.autopilot_fix({**action, "healthy": "yes"}) is None
    assert autopilot.autopilot_fix(None) is None


def test_the_signature_matches_the_reconciler_and_its_request_is_admitted() -> None:
    sent: list[bytes] = []

    class Connection:
        def sendall(self, data: bytes) -> None:
            sent.append(data)

        def recv(self, size: int) -> bytes:
            return b'{"ok": true, "reason": ""}\n' if len(sent) == 1 and not received else b""

        def close(self) -> None:
            closed.append(True)

    received: list[bytes] = []
    closed: list[bool] = []
    connects: list[tuple[str, float]] = []

    def connect(path: str, timeout: float) -> Any:
        connects.append((path, timeout))
        return Connection()

    call = autopilot.executor_client("/executor/executor.sock", "s3cret", connect)
    request = {
        "id": "run-1-abcd",
        "action": "restart-container",
        "project": "acme-apps",
        "service": "web",
        "run": "run-1",
        "at": NOON,
    }
    assert call(request) == {"ok": True, "reason": ""}
    assert connects == [("/executor/executor.sock", autopilot.EXECUTOR_TIMEOUT)]
    assert closed == [True]
    assert sent[0].endswith(b"\n")
    envelope = json.loads(sent[0])
    expected = hmac.new(b"s3cret", envelope["body"].encode(), hashlib.sha256).hexdigest()
    assert envelope["signature"] == expected == autopilot.sign("s3cret", envelope["body"])
    assert reconciler.signature("s3cret", envelope["body"]) == expected
    rules = reconciler.Policy(
        frozenset({"restart-container"}), frozenset({("acme-apps", "web")}), 1, 3
    )
    book = reconciler.ActionBook()
    admitted, reason = reconciler.admit(
        sent[0].strip(), "s3cret", rules, {"acme-apps": ["web"]}, book, NOON + 1
    )
    assert reason == ""
    assert admitted is not None and admitted.target == "acme-apps/web"
    _, again = reconciler.admit(
        sent[0].strip(), "s3cret", rules, {"acme-apps": ["web"]}, book, NOON + 2
    )
    assert again == "replay"
    _, forged = reconciler.admit(
        sent[0].strip(), "other", rules, {"acme-apps": ["web"]}, reconciler.ActionBook(), NOON
    )
    assert forged == "bad-signature"


class Scripted:
    def __init__(self, chunks: Sequence[bytes], fail: bool = False) -> None:
        self.chunks = list(chunks)
        self.fail = fail
        self.closed = False
        self.sizes: list[int] = []

    def sendall(self, data: bytes) -> None:
        if self.fail:
            raise BrokenPipeError("gone")

    def recv(self, size: int) -> bytes:
        self.sizes.append(size)
        return self.chunks.pop(0) if self.chunks else b""

    def close(self) -> None:
        self.closed = True


def test_executor_client_reads_one_line_across_chunks_and_ignores_the_rest() -> None:
    connection = Scripted([b'{"ok": tr', b'ue}\n{"extra": 1}\n', b"never read"])
    call = autopilot.executor_client("/x.sock", "k", lambda path, timeout: connection, 3.0)
    assert call({"id": "1"}) == {"ok": True}
    assert connection.closed
    assert connection.sizes == [65536, 65536]


def test_executor_client_closes_the_connection_when_sending_fails() -> None:
    connection = Scripted([], fail=True)
    call = autopilot.executor_client("/x.sock", "k", lambda path, timeout: connection)
    with pytest.raises(BrokenPipeError):
        call({"id": "1"})
    assert connection.closed


def test_executor_client_refuses_an_answer_that_is_not_an_object() -> None:
    call = autopilot.executor_client("/x.sock", "k", lambda path, timeout: Scripted([b"[1]\n"]))
    with pytest.raises(ValueError, match="not an object"):
        call({"id": "1"})
    empty = autopilot.executor_client("/x.sock", "k", lambda path, timeout: Scripted([]))
    with pytest.raises(ValueError):
        empty({"id": "1"})


def test_unix_connect_needs_a_unix_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(autopilot.sys, "platform", "win32")
    with pytest.raises(OSError, match="needs a unix host"):
        autopilot.unix_connect("/executor/executor.sock", 1.0)


@pytest.mark.skipif(sys.platform == "win32", reason="AF_UNIX sockets need a unix host")
def test_unix_connect_raises_when_nothing_listens(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        autopilot.unix_connect(str(tmp_path / "missing.sock"), 1.0)


def plan(**changes: Any) -> Any:
    fields = {
        "run_id": "run-1",
        "alert": the_alert(),
        "cause": "container-down",
        "action": "restart-container",
        "target": "web",
        "cause_text": "the web <container> exited",
        "service": "web",
        "project": "acme-apps",
        "compose_service": "web",
        "confirm": "always",
        **changes,
    }
    return autopilot.Plan(**fields)


def test_texts_for_the_person() -> None:
    assert autopilot.state_word(None) == "not probed from outside, so treated as degraded"
    assert autopilot.state_word(True) == "down (its external probe fails)"
    assert autopilot.state_word(False) == "degraded (its external probe answers)"
    assert autopilot.confirm_command("run-1") == (
        "docker compose exec autopilot python -I /app/autopilot.py confirm run-1"
    )
    asked = autopilot.ask_text(plan(down=True), 10.0, True)
    assert asked.splitlines() == [
        "<b>Autopilot asks: restart-container on web?</b>",
        "Alert Website down, run run-1.",
        "First hypothesis (container-down): the web &lt;container&gt; exited",
        "The service is down (its external probe fails).",
        "Tap Confirm, or run within 10 min: <code>docker compose exec autopilot python -I"
        " /app/autopilot.py confirm run-1</code>",
    ]
    assert "Run on the host within 5 min" in autopilot.ask_text(plan(), 5.0, False)


def test_result_texts() -> None:
    head = "Autopilot ran restart-container on web (run run-1)"
    failed = {"status": "failed", "reason": "executor rate-limit-hour"}
    assert autopilot.result_text(plan(), failed) == (
        f"{head}: it failed, executor rate-limit-hour. A person is needed."
    )
    healthy = {"status": "done", "healthy": True, "healthy_after_seconds": 20.0}
    assert autopilot.result_text(plan(), healthy) == f"{head}: healthy after 20.0 s."
    sick = {"status": "done", "healthy": False, "window_seconds": 90.0}
    assert autopilot.result_text(plan(), sick) == (
        f"{head}: not healthy after 90 s. The autopilot stops here and tries nothing else:"
        " a person is needed."
    )


def test_the_actor_starts_every_counter_at_zero(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    for result in ("healthy", "unhealthy", "failed"):
        labels = {"cause": "container-down", "action": "restart-container", "result": result}
        assert ("actions_total", tuple(sorted(labels.items()))) in rig.counters.values
    text = rig.counters.render()
    assert 'ayeops_autopilot_executor_failures_total{reason="unreachable"} 0' in text
    assert 'ayeops_autopilot_executor_failures_total{reason="refused"} 0' in text
    for result in ("confirmed", "denied", "expired", "cancelled"):
        assert f'ayeops_autopilot_confirmations_total{{result="{result}"}} 0' in text
    assert "ayeops_autopilot_confirmations_pending 0" in text
    assert "ayeops_autopilot_paused 0" in text


@pytest.mark.parametrize(
    ("first", "reason"),
    [
        (None, "no-hypothesis"),
        (hypothesis(action="needs-a-person"), "needs-a-person"),
        (hypothesis(action="redeploy-previous-render"), "proposal-only"),
        (hypothesis(cause_class="disk-full"), "not-allowed"),
        (hypothesis(target="postgres"), "no-target"),
        (hypothesis(target="api"), "not-the-alert-service"),
    ],
)
def test_consider_refuses_and_journals_the_reason(
    tmp_path: Path, first: dict[str, Any] | None, reason: str
) -> None:
    rig = Rig(tmp_path)
    verdict = {"hypotheses": [first] if first else []}
    assert rig.actor.consider(rig.run(), verdict) is None
    cause = autopilot.cause_of(first) if first else "other"
    [line] = rig.actions()
    assert line == {
        "kind": "action",
        "run": "run-1",
        "status": "refused",
        "cause_class": cause,
        "action": first["action"] if first else None,
        "target": first["target"] if first else "",
        "reason": reason,
        "at": autopilot.iso(NOON),
    }
    assert rig.metric("actions_refused_total", cause=cause, reason=reason) == 1
    assert rig.requests == [] and rig.asked == [] and rig.queue == []


def test_only_the_first_hypothesis_counts(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    second = hypothesis(cause_class="container-down", target="web")
    assert rig.consider(hypothesis(action="needs-a-person"), second) is None
    assert rig.actions()[0]["reason"] == "needs-a-person"


def test_another_host_and_a_service_without_compose_are_refused(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    run = rig.run("run-2", service="edge")
    rig.actor.consider(run, rig.verdict(hypothesis(target="edge")))
    run = rig.run("run-3", service="cdn")
    rig.actor.consider(run, rig.verdict(hypothesis(target="cdn")))
    assert [line["reason"] for line in rig.actions()] == ["other-host", "not-a-target"]


def test_a_run_without_its_saved_dossier_is_refused(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    assert rig.actor.consider(rig.run(kept=False), rig.verdict()) is None
    assert rig.actions()[0]["reason"] == "no-evidence"
    assert rig.actor.busy == set()


def test_a_paused_autopilot_refuses_and_resumes(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.actor.pause(True, "maintenance tonight", "cli")
    assert rig.metric("paused") == 1
    assert rig.consider() is None
    assert rig.actions()[0]["reason"] == "paused"
    rig.actor.pause(False, "", "cli")
    assert rig.metric("paused") == 0
    assert rig.consider(run_id="run-2") is not None
    controls = [r for r in rig.journal.records() if r.get("kind") == "control"]
    assert controls == [
        {
            "kind": "control",
            "paused": True,
            "reason": "maintenance tonight",
            "by": "cli",
            "at": autopilot.iso(NOON),
        },
        {"kind": "control", "paused": False, "reason": "", "by": "cli", "at": autopilot.iso(NOON)},
    ]


def test_pause_trims_long_reasons(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.actor.pause(True, "r" * 400, "b" * 100)
    [line] = [r for r in rig.journal.records() if r.get("kind") == "control"]
    assert len(line["reason"]) == 300 and len(line["by"]) == 80


def test_the_hit_rate_gate_holds_until_enough_runs_are_labelled(tmp_path: Path) -> None:
    one = labelled("a", "container-down", 1, "container-down")
    rig = Rig(tmp_path, policy(floor=0.8, min_runs=2), records=one)
    assert rig.consider() is None
    assert rig.actions()[0]["reason"] == "too-few-labelled-runs"
    rig.journal.append(labelled("b", "container-down", 1, "container-down")[0])
    rig.journal.append(labelled("b", "container-down", 1, "container-down")[1])
    assert rig.consider(run_id="run-2") is not None


def test_the_gate_refuses_a_cause_the_model_names_too_often(tmp_path: Path) -> None:
    records = [
        *labelled("a", "container-down", 1, "container-down"),
        *labelled("b", "container-down", 1, "container-down"),
        *labelled("c", "container-down", 0, "bad-change"),
        *labelled("d", "container-down", 0, "bad-change"),
    ]
    rig = Rig(tmp_path, policy(floor=0.8, min_runs=2), records=records)
    assert rig.consider() is None
    assert rig.actions()[0]["reason"] == "precision-below-floor"


def test_confirm_always_asks_and_keeps_the_service_busy(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.http.probe = [0.0]
    found = rig.consider()
    assert found is not None and found.down is True
    [(text, token)] = rig.asked
    assert "restart-container on web" in text and "Tap Confirm" in text
    assert len(token) == 24
    [line] = rig.actions()
    assert line == {
        "kind": "action",
        "run": "run-1",
        "status": "pending",
        "cause_class": "container-down",
        "action": "restart-container",
        "target": "web",
        "service": "web",
        "down": True,
        "confirm": "always",
        "expires_at": autopilot.iso(NOON + 600),
        "via": "telegram",
    }
    assert rig.metric("confirmations_pending") == 1
    assert rig.queue == []
    assert rig.consider(run_id="run-2") is None
    assert rig.actions()[-1]["reason"] == "busy"


def test_without_a_confirm_bot_the_question_goes_to_the_report_chat(tmp_path: Path) -> None:
    rig = Rig(tmp_path, ask=False)
    rig.consider()
    assert rig.actions()[0]["via"] == "cli"
    assert "Run on the host within 10 min" in rig.reports[0]


def test_a_failing_question_is_counted_and_the_confirmation_still_waits(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    def broken(text: str, token: str) -> None:
        raise RuntimeError("telegram is down")

    rig.actor.ask = broken
    rig.consider()
    assert rig.metric("failures_total", stage="post") == 1
    assert len(rig.actor.pending) == 1


@pytest.mark.parametrize(
    ("confirm", "probe", "asked", "by"),
    [
        ("degraded", [0.0], False, "not needed: down"),
        ("degraded", [1.0], True, ""),
        ("degraded", [], True, ""),
        ("never", [1.0], False, "not needed: confirm never"),
    ],
)
def test_confirm_modes(
    tmp_path: Path, confirm: str, probe: list[float], asked: bool, by: str
) -> None:
    rig = Rig(tmp_path, policy(actions={"container-down": {"restart-container": confirm}}))
    rig.http.probe = probe
    found = rig.consider()
    assert found is not None
    assert bool(rig.asked) is asked
    assert len(rig.queue) == (0 if asked else 1)
    assert found.confirmed_by == by


def test_down_needs_every_probe_at_zero(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.http.probe = [0.0]
    assert rig.actor.down("web") is True
    rig.http.probe = [0.5]
    assert rig.actor.down("web") is False
    assert rig.actor.probe_ok("web") is False
    rig.http.probe = [1.0]
    assert rig.actor.probe_ok("web") is True
    rig.http.probe = []
    assert rig.actor.down("web") is None
    assert rig.actor.probe_ok("web") is None
    assert rig.actor.down("api") is None
    assert PROBE_QUERY in rig.http.queries


def test_a_failing_probe_query_counts_as_unknown(tmp_path: Path) -> None:
    rig = Rig(tmp_path)

    def broken(url: str, body: Any, headers: Any, timeout: float) -> bytes:
        raise urllib.error.URLError("victoriametrics is down")

    rig.collector.http = broken
    assert rig.actor.down("web") is None
    assert rig.actor.rule_clear(the_alert()) is None


def test_rule_clear_reads_the_alert_rule(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    alert = the_alert()
    assert rig.actor.rule_clear(alert) is None
    rig.http.rule = [0.0]
    assert rig.actor.rule_clear(alert) is True
    rig.http.rule = [1.0]
    assert rig.actor.rule_clear(alert) is False
    other = the_alert(rule="aye-unknown", name="Unknown")
    assert rig.actor.rule_clear(other) is None


def confirmed_rig(tmp_path: Path, **kw: Any) -> tuple[Rig, str]:
    rig = Rig(tmp_path, **kw)
    rig.consider()
    return rig, rig.token()


@pytest.mark.parametrize(
    ("user", "chat"),
    [("7", "-100"), ("42", "-200"), ("", "-100")],
)
def test_a_telegram_confirmation_needs_a_listed_user_in_the_chat(
    tmp_path: Path, user: str, chat: str
) -> None:
    rig, token = confirmed_rig(tmp_path)
    assert rig.actor.confirm(token=token, user=user, chat=chat, via="telegram") == (
        False,
        "you may not confirm this",
    )
    assert token in rig.actor.pending
    assert rig.metric("confirmations_total", result="denied") == 1
    assert rig.queue == []


def test_a_confirmation_is_single_use(tmp_path: Path) -> None:
    rig, token = confirmed_rig(tmp_path)
    assert rig.actor.confirm(token=token, user="42", chat="-100", via="telegram") == (
        True,
        "confirmed: restart-container on web",
    )
    assert rig.actor.confirm(token=token, user="42", chat="-100", via="telegram") == (
        False,
        "nothing to confirm",
    )
    assert len(rig.queue) == 1
    assert rig.metric("confirmations_total", result="confirmed") == 1
    assert rig.metric("confirmations_total", result="denied") == 1
    assert rig.metric("confirmations_pending") == 0
    assert rig.actions("confirmed") == [
        {
            "kind": "action",
            "run": "run-1",
            "status": "confirmed",
            "at": autopilot.iso(NOON),
            "by": "telegram:42",
        }
    ]
    rig.drain()
    assert rig.actions("done")[0]["confirmed_by"] == "telegram:42"


def test_a_confirmation_expires_after_ten_minutes(tmp_path: Path) -> None:
    rig, token = confirmed_rig(tmp_path)
    rig.clock.now = NOON + 599.9
    assert token in rig.actor.pending
    rig.clock.now = NOON + 600
    assert rig.actor.confirm(token=token, user="42", chat="-100", via="telegram") == (
        False,
        "the confirmation expired",
    )
    assert rig.actor.pending == {} and rig.actor.busy == set()
    assert rig.actions("expired") == [
        {"kind": "action", "run": "run-1", "status": "expired", "at": autopilot.iso(NOON + 600)}
    ]
    assert rig.metric("confirmations_total", result="expired") == 1
    assert rig.queue == []


def test_a_confirmation_is_bound_to_its_run_and_action(tmp_path: Path) -> None:
    rig, _ = confirmed_rig(tmp_path)
    assert rig.actor.confirm(run="run-9") == (False, "nothing to confirm")
    assert rig.actor.confirm(run="run-1", action="prune-build-cache") == (
        False,
        "the pending action is restart-container",
    )
    assert rig.actor.confirm(token="forged", user="42", chat="-100", via="telegram") == (
        False,
        "nothing to confirm",
    )
    assert rig.actor.confirm() == (False, "nothing to confirm")
    assert rig.actor.confirm(run="run-1", action="restart-container") == (
        True,
        "confirmed: restart-container on web",
    )
    assert rig.actions("confirmed")[0]["by"] == "cli"


def test_a_pause_blocks_a_waiting_confirmation(tmp_path: Path) -> None:
    rig, token = confirmed_rig(tmp_path)
    rig.actor.pause(True, "", "cli")
    assert rig.actor.confirm(token=token, user="42", chat="-100", via="telegram") == (
        False,
        "the autopilot is paused",
    )
    assert token in rig.actor.pending


def test_expire_drops_old_confirmations_only(tmp_path: Path) -> None:
    rig, token = confirmed_rig(tmp_path)
    assert rig.actor.expire(NOON + 599) == 0
    assert token in rig.actor.pending
    assert rig.actor.expire(NOON + 600) == 1
    assert rig.actor.pending == {} and rig.actor.busy == set()
    assert rig.actions("expired")[0]["at"] == autopilot.iso(NOON + 600)
    assert rig.metric("confirmations_total", result="expired") == 1
    assert rig.metric("confirmations_pending") == 0


def test_a_resolved_alert_cancels_its_confirmation(tmp_path: Path) -> None:
    rig, token = confirmed_rig(tmp_path)
    rig.actor.resolved("run-2")
    assert token in rig.actor.pending
    rig.actor.resolved("run-1")
    assert rig.actor.pending == {} and rig.actor.busy == set()
    assert rig.actions("cancelled") == [
        {
            "kind": "action",
            "run": "run-1",
            "status": "cancelled",
            "reason": "the alert resolved",
            "at": autopilot.iso(NOON),
        }
    ]
    assert rig.metric("confirmations_total", result="cancelled") == 1
    rig.actor.resolved("run-1")
    assert rig.metric("confirmations_total", result="cancelled") == 1


def acted(tmp_path: Path, **kw: Any) -> Rig:
    rig = Rig(tmp_path, policy(actions={"container-down": {"restart-container": "never"}}), **kw)
    rig.http.probe = [0.0]
    rig.consider()
    return rig


def test_act_restarts_watches_and_reports_healthy(tmp_path: Path) -> None:
    rig = acted(tmp_path)
    rig.after = [0.0, 0.0, 1.0]
    rig.drain()
    [request] = rig.requests
    assert request["id"].startswith("run-1-") and len(request["id"]) == len("run-1-") + 8
    assert {k: v for k, v in request.items() if k != "id"} == {
        "action": "restart-container",
        "project": "acme-apps",
        "service": "web",
        "run": "run-1",
        "at": NOON,
    }
    assert rig.sleeps == [10.0, 10.0]
    [line] = rig.actions("done")
    assert line == {
        "kind": "action",
        "run": "run-1",
        "cause_class": "container-down",
        "action": "restart-container",
        "target": "web",
        "service": "web",
        "project": "acme-apps",
        "compose_service": "web",
        "down": True,
        "confirmed_by": "not needed: confirm never",
        "evidence": "dossiers/run-1.json",
        "sent": True,
        "sent_at": autopilot.iso(NOON),
        "sent_epoch": NOON,
        "before": DONE["before"],
        "after": DONE["after"],
        "restarted": ["acme-apps-web-1"],
        "errors": [],
        "status": "done",
        "executor_seconds": 12.0,
        "healthy": True,
        "healthy_after_seconds": 20.0,
        "window_seconds": 90.0,
        "finished_at": autopilot.iso(NOON + 32),
    }
    labels = {"cause": "container-down", "action": "restart-container"}
    assert rig.metric("actions_total", result="healthy", **labels) == 1
    assert rig.reports == [
        "Autopilot ran restart-container on web (run run-1): healthy after 20.0 s."
    ]
    assert rig.actor.busy == set()
    assert rig.actor.history == {"web": [NOON]}


def test_act_gives_up_after_the_window_and_tries_nothing_else(tmp_path: Path) -> None:
    rig = acted(tmp_path)
    rig.after = [0.0]
    rig.drain()
    assert rig.sleeps == [10.0] * 9
    [line] = rig.actions("done")
    assert line["healthy"] is False and line["healthy_after_seconds"] is None
    labels = {"cause": "container-down", "action": "restart-container"}
    assert rig.metric("actions_total", result="unhealthy", **labels) == 1
    assert "a person is needed" in rig.reports[0]
    assert len(rig.requests) == 1


def test_the_watch_sleeps_only_what_is_left_of_the_window(tmp_path: Path) -> None:
    rig = Rig(tmp_path, policy(window=25.0))
    rig.http.probe = [0.0]
    assert rig.actor.watch(plan(), NOON) is None
    assert rig.sleeps == [10.0, 10.0, 5.0]


def test_a_resolved_alert_counts_as_healthy_during_the_watch(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.actor.resolved("run-1")
    assert rig.actor.healthy(plan()) is True
    assert rig.actor.healthy(plan(run_id="run-2")) is False


def test_healthy_needs_every_known_signal(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    rig.http.probe, rig.http.rule = [1.0], [1.0]
    assert rig.actor.healthy(plan()) is False
    rig.http.rule = [0.0]
    assert rig.actor.healthy(plan()) is True
    rig.http.probe = []
    assert rig.actor.healthy(plan()) is True
    rig.http.rule = []
    assert rig.actor.healthy(plan()) is False


def test_a_refused_request_fails_without_a_watch(tmp_path: Path) -> None:
    rig = acted(tmp_path, reply={"ok": False, "reason": "rate-limit-hour"})
    rig.drain()
    assert rig.sleeps == []
    [line] = rig.actions("failed")
    assert line["reason"] == "executor rate-limit-hour"
    assert "healthy" not in line and "before" not in line
    assert rig.metric("executor_failures_total", reason="refused") == 1
    labels = {"cause": "container-down", "action": "restart-container"}
    assert rig.metric("actions_total", result="failed", **labels) == 1
    assert rig.reports[0].endswith("it failed, executor rate-limit-hour. A person is needed.")
    assert rig.actor.busy == set()


def test_a_failed_restart_keeps_the_executors_errors_and_states(tmp_path: Path) -> None:
    reply = {**DONE, "ok": False, "reason": "restart-failed", "errors": ["web-1: boom"]}
    rig = acted(tmp_path, reply=reply)
    rig.drain()
    [line] = rig.actions("failed")
    assert line["reason"] == "executor restart-failed"
    assert line["errors"] == ["web-1: boom"]
    assert line["before"] == DONE["before"] and line["after"] == DONE["after"]
    assert rig.sleeps == []


def test_an_unreachable_executor_fails_and_still_counts_against_the_rate(tmp_path: Path) -> None:
    rig = acted(tmp_path)
    rig.fail = ConnectionRefusedError("no socket")
    rig.drain()
    [line] = rig.actions("failed")
    assert line["reason"] == "executor unreachable: ConnectionRefusedError"
    assert rig.metric("executor_failures_total", reason="unreachable") == 1
    assert rig.actor.history == {"web": [NOON]}
    rig.clock.now = NOON + 100
    assert rig.consider(run_id="run-2") is None
    assert rig.actions("refused")[0]["reason"] == "rate-limit-hour"


def test_a_failing_report_is_counted(tmp_path: Path) -> None:
    rig = acted(tmp_path)

    def broken(text: str) -> None:
        raise RuntimeError("telegram is down")

    rig.actor.report = broken
    rig.drain()
    assert rig.metric("failures_total", stage="post") == 1
    assert rig.actions("done")


def test_restore_rebuilds_pause_history_and_expires_waiting_confirmations(tmp_path: Path) -> None:
    records: list[dict[str, Any]] = [
        {"kind": "control", "paused": True, "reason": "", "by": "cli"},
        {
            "kind": "action",
            "run": "r0",
            "status": "done",
            "sent": True,
            "service": "web",
            "sent_epoch": NOON - 100,
        },
        {"kind": "action", "run": "r1", "status": "failed", "sent": False, "service": "api"},
        {"kind": "action", "run": "r2", "status": "pending", "service": "web"},
        {"kind": "action", "run": "r3", "status": "pending", "service": "api"},
        {"kind": "action", "run": "r3", "status": "confirmed"},
        {"kind": "action", "run": "r4", "status": "pending", "service": "api"},
        {"kind": "action", "run": "r4", "status": "cancelled"},
    ]
    rig = Rig(tmp_path, records=records)
    assert rig.actor.paused is True
    assert rig.metric("paused") == 1
    assert rig.actor.history == {"web": [NOON - 100]}
    assert rig.actions("expired") == [
        {
            "kind": "action",
            "run": "r2",
            "status": "expired",
            "reason": "the agent restarted",
            "at": autopilot.iso(NOON),
        }
    ]
    rig.actor.pause(False, "", "cli")
    again = Rig(tmp_path)
    assert again.actor.paused is False
    assert again.actions("expired") == rig.actions("expired")
    assert again.consider() is None
    assert again.actions("refused")[0]["reason"] == "rate-limit-hour"


def test_telegram_call_posts_json_and_refuses_a_failed_answer() -> None:
    calls: list[tuple[str, Any, float]] = []
    answer = {"ok": True, "result": []}

    def http(url: str, body: bytes | None, headers: Mapping[str, str], timeout: float) -> bytes:
        calls.append((url, json.loads(body or b"{}"), timeout))
        return json.dumps(answer).encode()

    call = autopilot.telegram_call("123:abc", http)
    assert call("getMe", {"x": 1}) == answer
    assert calls == [("https://api.telegram.org/bot123:abc/getMe", {"x": 1}, 40.0)]
    answer = {"ok": False}
    with pytest.raises(RuntimeError, match="telegram getMe failed"):
        call("getMe", {})


class Calls:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Mapping[str, Any]]] = []

    def __call__(self, method: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        self.calls.append((method, body))
        return {}


def test_telegram_asker_sends_a_confirm_button() -> None:
    recorded = Calls()
    ask = autopilot.telegram_asker(recorded, "-100")
    ask("Restart?", "tok")
    assert recorded.calls == [
        (
            "sendMessage",
            {
                "chat_id": "-100",
                "text": "Restart?",
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
                "reply_markup": {
                    "inline_keyboard": [[{"text": "Confirm", "callback_data": "ap:tok"}]]
                },
            },
        )
    ]


def callback(data: str, user: int = 42, chat: int = -100, update: int = 5) -> dict[str, Any]:
    return {
        "update_id": update,
        "callback_query": {
            "id": "cb1",
            "data": data,
            "from": {"id": user},
            "message": {"message_id": 9, "chat": {"id": chat}},
        },
    }


def test_a_tapped_button_confirms_and_clears_the_keyboard(tmp_path: Path) -> None:
    rig, token = confirmed_rig(tmp_path)
    recorded = Calls()
    autopilot.handle_callback(rig.actor, recorded, callback("ap:" + token))
    assert recorded.calls == [
        (
            "editMessageReplyMarkup",
            {"chat_id": "-100", "message_id": 9, "reply_markup": {"inline_keyboard": []}},
        ),
        (
            "answerCallbackQuery",
            {"callback_query_id": "cb1", "text": "confirmed: restart-container on web"},
        ),
    ]
    assert len(rig.queue) == 1


def test_a_button_from_a_stranger_or_another_bot_confirms_nothing(tmp_path: Path) -> None:
    rig, token = confirmed_rig(tmp_path)
    calls: list[tuple[str, Mapping[str, Any]]] = []

    def call(method: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        calls.append((method, body))
        return {}

    autopilot.handle_callback(rig.actor, call, callback("ap:" + token, user=7))
    autopilot.handle_callback(rig.actor, call, callback("other:" + token))
    autopilot.handle_callback(rig.actor, call, {"update_id": 6, "message": {"text": "hi"}})
    assert calls == [
        ("answerCallbackQuery", {"callback_query_id": "cb1", "text": "you may not confirm this"}),
        (
            "answerCallbackQuery",
            {"callback_query_id": "cb1", "text": "this button is not the autopilot's"},
        ),
    ]
    assert rig.queue == [] and token in rig.actor.pending


def test_poll_updates_moves_the_offset_and_survives_a_bad_update(tmp_path: Path) -> None:
    rig, token = confirmed_rig(tmp_path)
    asked: list[Mapping[str, Any]] = []
    broken = {"update_id": 8, "callback_query": {"id": "x", "from": "nobody"}}

    def call(method: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        if method == "getUpdates":
            asked.append(body)
            return {"ok": True, "result": [callback("ap:" + token, update=7), broken]}
        return {}

    assert autopilot.poll_updates(rig.actor, call, 3) == 9
    assert asked == [{"offset": 3, "timeout": 30, "allowed_updates": ["callback_query"]}]
    assert rig.metric("failures_total", stage="telegram") == 1
    assert len(rig.queue) == 1
    assert autopilot.poll_updates(rig.actor, lambda m, b: {"ok": True}, 9) == 9


def test_poll_loop_waits_after_a_failure(tmp_path: Path) -> None:
    rig = Rig(tmp_path)
    sleeps: list[float] = []

    class Stop(Exception):
        pass

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        raise Stop

    def call(method: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        raise RuntimeError("telegram is down")

    with pytest.raises(Stop):
        autopilot.poll_loop(rig.actor, call, sleep)
    assert sleeps == [5.0]
    assert rig.metric("failures_total", stage="telegram") == 1


def test_control_confirms_pauses_and_resumes(tmp_path: Path) -> None:
    rig, _ = confirmed_rig(tmp_path)
    assert autopilot.control(rig.actor, "/confirm", {"run": "run-9"}) == (
        409,
        {"confirmed": False, "message": "nothing to confirm"},
    )
    assert autopilot.control(rig.actor, "/pause", {"reason": "deploy", "by": "ops"}) == (
        200,
        {"paused": True},
    )
    assert rig.actor.paused
    assert autopilot.control(rig.actor, "/resume", {}) == (200, {"paused": False})
    assert not rig.actor.paused
    assert [r["by"] for r in rig.journal.records() if r.get("kind") == "control"] == ["ops", "cli"]
    assert autopilot.control(
        rig.actor, "/confirm", {"run": "run-1", "action": "restart-container"}
    ) == (200, {"confirmed": True, "message": "confirmed: restart-container on web"})


class ControlHttp:
    def __init__(self, error: urllib.error.HTTPError | None = None) -> None:
        self.calls: list[tuple[str, Any, dict[str, str], float]] = []
        self.error = error

    def __call__(
        self, url: str, body: bytes | None, headers: Mapping[str, str], timeout: float
    ) -> bytes:
        self.calls.append((url, json.loads(body or b"{}"), dict(headers), timeout))
        if self.error is not None:
            raise self.error
        return b'{"paused": true}'


CONTROL_SECRET = "-".join(["control"] * 5)
CONTROL_ENV = {
    "AYE_AUTOPILOT_WEBHOOK_SECRET": SECRET,
    "AYE_AUTOPILOT_EXECUTOR_SECRET": CONTROL_SECRET,
    "AYE_AUTOPILOT_LISTEN": "8181",
}


def test_run_control_posts_to_the_local_endpoint(capsys: pytest.CaptureFixture[str]) -> None:
    http = ControlHttp()
    assert autopilot.run_control(CONTROL_ENV, ["pause", "deploy", "window"], http) == 0
    assert autopilot.run_control(CONTROL_ENV, ["confirm", "run-1"], http) == 0
    assert autopilot.run_control(CONTROL_ENV, ["confirm", "run-1", "restart-container"], http) == 0
    assert autopilot.run_control(CONTROL_ENV, ["resume"], http) == 0
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {CONTROL_SECRET}"}
    assert http.calls == [
        ("http://127.0.0.1:8181/pause", {"reason": "deploy window", "by": "cli"}, headers, 10.0),
        ("http://127.0.0.1:8181/confirm", {"run": "run-1", "action": ""}, headers, 10.0),
        (
            "http://127.0.0.1:8181/confirm",
            {"run": "run-1", "action": "restart-container"},
            headers,
            10.0,
        ),
        ("http://127.0.0.1:8181/resume", {"reason": "", "by": "cli"}, headers, 10.0),
    ]
    assert capsys.readouterr().out.splitlines() == ['{"paused": true}'] * 4


def test_run_control_reports_a_refusal(capsys: pytest.CaptureFixture[str]) -> None:
    detail = io.BytesIO(b'{"confirmed": false, "message": "nothing to confirm"}')
    refused = urllib.error.HTTPError("http://x/confirm", 409, "Conflict", Message(), detail)
    assert autopilot.run_control(CONTROL_ENV, ["confirm", "run-1"], ControlHttp(refused)) == 1
    assert capsys.readouterr().err.strip() == (
        'confirm refused: 409 {"confirmed": false, "message": "nothing to confirm"}'
    )
    denied = urllib.error.HTTPError("http://x/pause", 401, "No", Message(), io.BytesIO(b"x"))
    assert autopilot.run_control(CONTROL_ENV, ["pause"], ControlHttp(denied)) == 1
    assert capsys.readouterr().err.strip() == "pause refused: 401"
    assert autopilot.run_control(CONTROL_ENV, ["confirm"], ControlHttp()) == 2
    assert "usage: autopilot.py confirm <run> [action]" in capsys.readouterr().err


ACT_ENV = {
    "AYE_AUTOPILOT_WEBHOOK_SECRET": SECRET,
    "AYE_AUTOPILOT_MODE": "act",
    "AYE_AUTOPILOT_HOST": "central",
    "AYE_AUTOPILOT_ACTIONS": json.dumps(ALLOWED),
    "AYE_AUTOPILOT_ACTIONS_PER_HOUR": "2",
    "AYE_AUTOPILOT_ACTIONS_PER_DAY": "5",
    "AYE_AUTOPILOT_HEALTH_WINDOW": "120",
    "AYE_AUTOPILOT_CONFIRM_MINUTES": "15",
    "AYE_AUTOPILOT_HIT_RATE_FLOOR": "0.9",
    "AYE_AUTOPILOT_HIT_RATE_MIN_RUNS": "20",
    "AYE_AUTOPILOT_CONFIRM_USERS": "[42, 43]",
    "AYE_AUTOPILOT_CHAT_ID": "-100",
    "AYE_AUTOPILOT_EXECUTOR": "/executor/other.sock",
    "AYE_AUTOPILOT_EXECUTOR_SECRET": CONTROL_SECRET,
}


def test_settings_read_the_act_policy() -> None:
    settings = autopilot.settings_from(ACT_ENV)
    assert settings.config.mode == "act"
    assert settings.executor == "/executor/other.sock"
    assert settings.control_secret == CONTROL_SECRET
    assert settings.policy == autopilot.Policy(
        actions=ALLOWED,
        host="central",
        per_hour=2,
        per_day=5,
        window=120.0,
        confirm_seconds=900.0,
        floor=0.9,
        min_runs=20,
        users=frozenset({"42", "43"}),
        chat_id="-100",
    )


def test_settings_default_to_shadow_without_a_policy() -> None:
    settings = autopilot.settings_from({"AYE_AUTOPILOT_WEBHOOK_SECRET": SECRET})
    assert settings.config.mode == "shadow"
    assert settings.policy is None
    assert settings.executor == "/executor/executor.sock"
    assert settings.control_secret == ""
    minimal = {
        "AYE_AUTOPILOT_WEBHOOK_SECRET": SECRET,
        "AYE_AUTOPILOT_MODE": "act",
        "AYE_AUTOPILOT_HOST": "central",
        "AYE_AUTOPILOT_ACTIONS": json.dumps(ALLOWED),
        "AYE_AUTOPILOT_EXECUTOR_SECRET": CONTROL_SECRET,
    }
    assert autopilot.settings_from(minimal).policy == autopilot.Policy(ALLOWED, "central")


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"AYE_AUTOPILOT_MODE": "loud"}, ValueError),
        ({"AYE_AUTOPILOT_ACTIONS": "{}"}, ValueError),
        ({"AYE_AUTOPILOT_ACTIONS": ""}, ValueError),
        ({"AYE_AUTOPILOT_HOST": None}, KeyError),
    ],
)
def test_settings_refuse_a_broken_act_policy(
    changes: dict[str, str | None], error: type[Exception]
) -> None:
    environ = {**ACT_ENV, **changes}
    with pytest.raises(error):
        autopilot.settings_from({k: v for k, v in environ.items() if v is not None})


def test_actor_from_wires_the_report_and_the_confirm_bot(tmp_path: Path) -> None:
    calls: list[tuple[str, Any]] = []

    def http(url: str, body: bytes | None, headers: Mapping[str, str], timeout: float) -> bytes:
        calls.append((url, json.loads(body or b"{}")))
        return b'{"ok": true, "result": {}}'

    settings = autopilot.settings_from(ACT_ENV)
    collector = autopilot.Collector(http, "http://vm", "", ACT_CATALOG, Clock(NOON))
    journal, counters = autopilot.Journal(tmp_path), autopilot.Counters()
    environ = {
        **ACT_ENV,
        "AYE_ONCALL_TELEGRAM_TOKEN": "111:oncall",
        "AYE_AUTOPILOT_EXECUTOR_SECRET": "exec",
    }
    shadow = autopilot.settings_from({"AYE_AUTOPILOT_WEBHOOK_SECRET": SECRET})
    assert autopilot.actor_from(shadow, environ, http, collector, journal, counters) is None
    actor = autopilot.actor_from(settings, environ, http, collector, journal, counters)
    assert actor is not None and actor.ask is None and actor.report is not None
    actor.report("hello")
    assert calls[-1][0] == "https://api.telegram.org/bot111:oncall/sendMessage"
    assert calls[-1][1]["disable_notification"] is False
    assert calls[-1][1]["chat_id"] == "-100"
    with_bot = {**environ, "AYE_AUTOPILOT_TELEGRAM_TOKEN": "222:confirm"}
    actor = autopilot.actor_from(settings, with_bot, http, collector, journal, counters)
    assert actor is not None and actor.ask is not None
    actor.ask("Restart?", "tok")
    assert calls[-1][0] == "https://api.telegram.org/bot222:confirm/sendMessage"
    assert calls[-1][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "ap:tok"


class ActEngine:
    def __init__(self, tmp_path: Path, confirm: str = "never") -> None:
        self.rig = Rig(tmp_path, policy(actions={"container-down": {"restart-container": confirm}}))
        rig = self.rig
        rig.http.model_answer = api_answer([FIRST])
        rig.http.probe = [0.0]
        self.engine = autopilot.Engine(
            autopilot.Config(limits=autopilot.Limits(), mode="act"),
            rig.collector,
            autopilot.api_runner(API_KEY, rig.http),
            rig.journal,
            rig.clock,
            lambda work: work(),
            None,
            rig.counters,
            actor=rig.actor,
        )


def test_an_act_run_restarts_and_the_labeller_credits_the_autopilot(tmp_path: Path) -> None:
    act = ActEngine(tmp_path)
    rig, engine = act.rig, act.engine
    engine.on_webhook(payload(grafana_alert()))
    [run] = [r for r in rig.journal.records() if r.get("kind") == "run"]
    assert run["mode"] == "act"
    assert (tmp_path / "dossiers" / f"{run['run']}.json").exists()
    model = next(json.loads(b or b"{}") for u, b, _ in rig.http.calls if u.endswith("/messages"))
    assert model["system"] == autopilot.ACT_PROMPT
    rig.drain()
    [done] = rig.actions("done")
    assert done["run"] == run["run"] and done["healthy"] is True
    rig.clock.now += 60
    engine.on_webhook(payload(grafana_alert(status="resolved")))
    rig.clock.now += autopilot.SETTLE + 1
    assert engine.label(rig.clock.now) == 1
    [label] = [r for r in rig.journal.records() if r.get("kind") == "label"]
    assert label["source"] == "autopilot"
    assert label["matched_rank"] == 1
    assert label["fix"]["cause_class"] == "container-down"


def test_a_resolved_alert_cancels_the_waiting_confirmation_of_its_run(tmp_path: Path) -> None:
    act = ActEngine(tmp_path, confirm="always")
    rig, engine = act.rig, act.engine
    engine.on_webhook(payload(grafana_alert()))
    assert len(rig.actor.pending) == 1
    engine.on_webhook(payload(grafana_alert(status="resolved")))
    assert rig.actor.pending == {}
    assert len(rig.actions("cancelled")) == 1


def test_the_labeller_expires_confirmations(tmp_path: Path) -> None:
    act = ActEngine(tmp_path, confirm="always")
    rig, engine = act.rig, act.engine
    engine.on_webhook(payload(grafana_alert()))
    engine.label(NOON + 601)
    assert rig.actor.pending == {}
    assert len(rig.actions("expired")) == 1


def test_a_failing_actor_is_counted_and_the_run_is_kept(tmp_path: Path) -> None:
    act = ActEngine(tmp_path)
    rig, engine = act.rig, act.engine

    def broken(run: Any, record: Mapping[str, Any]) -> None:
        raise RuntimeError("bug")

    rig.actor.consider = broken
    engine.on_webhook(payload(grafana_alert()))
    assert rig.metric("failures_total", stage="act") == 1
    assert [r["status"] for r in rig.journal.records() if r.get("kind") == "run"] == ["ok"]


def test_the_act_secrets_are_masked_and_the_act_settings_are_not() -> None:
    environ = {
        "AYE_AUTOPILOT_EXECUTOR_SECRET": "-".join(["executor", "value", "to", "mask"]),
        "AYE_AUTOPILOT_TELEGRAM_TOKEN": "-".join(["confirm", "bot", "value", "to", "mask"]),
        "AYE_AUTOPILOT_HOST": "central-host-name",
        "AYE_AUTOPILOT_EXECUTOR": "/executor/executor.sock",
    }
    masker = autopilot.masker_from(environ, [])
    counts: dict[str, int] = {}
    out = masker.text(" ".join(environ.values()), counts)
    assert out == (
        "[masked:env:AYE_AUTOPILOT_EXECUTOR_SECRET] [masked:env:AYE_AUTOPILOT_TELEGRAM_TOKEN]"
        " central-host-name /executor/executor.sock"
    )


def test_the_verdict_text_says_nothing_ran_only_in_shadow_mode() -> None:
    alert = the_alert()
    verdict = {"summary": "s", "hypotheses": []}
    assert "Nothing was run." in autopilot.verdict_text(alert, verdict, 30.0, "r")
    acted_text = autopilot.verdict_text(alert, verdict, 30.0, "r", "act")
    assert "Nothing was run." not in acted_text
    assert "Autopilot, act mode" in acted_text
    assert "Nothing you propose runs" in autopilot.SYSTEM_PROMPT
    assert "Nothing you propose runs" not in autopilot.ACT_PROMPT


@pytest.fixture
def served_act(tmp_path: Path) -> Iterator[tuple[ActEngine, str]]:
    act = ActEngine(tmp_path, confirm="always")
    settings = autopilot.settings_from(ACT_ENV)
    server = ThreadingHTTPServer(("127.0.0.1", 0), autopilot.make_handler(settings, act.engine))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield act, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def post(url: str, body: dict[str, Any], token: str | None) -> tuple[int, bytes]:
    headers = {"Content-Type": "application/json"}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=WAIT) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as error:
        return int(error.code), error.read()


def test_the_control_endpoints_need_the_executor_secret_not_grafanas(served_act: Any) -> None:
    act, base = served_act
    for path in ("/pause", "/resume", "/confirm"):
        assert post(f"{base}{path}", {"run": "nope"}, None)[0] == 401
        assert post(f"{base}{path}", {"run": "nope"}, "wrong")[0] == 401
        assert post(f"{base}{path}", {"run": "nope"}, SECRET)[0] == 401
    assert not act.rig.actor.paused
    assert post(f"{base}/pause", {"reason": "x"}, CONTROL_SECRET) == (200, b'{"paused": true}')
    assert act.rig.actor.paused
    assert post(f"{base}/resume", {}, CONTROL_SECRET) == (200, b'{"paused": false}')
    code, body = post(f"{base}/confirm", {"run": "nope"}, CONTROL_SECRET)
    assert code == 409 and json.loads(body)["message"] == "nothing to confirm"
    assert post(f"{base}/grafana", payload(), CONTROL_SECRET)[0] == 401
    assert post(f"{base}/grafana", payload(), SECRET)[0] == 200


def test_the_control_endpoints_do_not_exist_in_shadow_mode(tmp_path: Path) -> None:
    from tests.test_autopilot_agent import Harness

    h = Harness(tmp_path)
    settings = autopilot.settings_from({"AYE_AUTOPILOT_WEBHOOK_SECRET": SECRET})
    server = ThreadingHTTPServer(("127.0.0.1", 0), autopilot.make_handler(settings, h.engine))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{server.server_address[1]}"
        for path in ("/pause", "/resume", "/confirm"):
            assert post(f"{base}{path}", {}, SECRET)[0] == 404
    finally:
        server.shutdown()
        server.server_close()
