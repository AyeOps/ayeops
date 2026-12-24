from __future__ import annotations

import html
import re
from typing import Any

import pytest

from ayeops.render import slack_template, telegram_template
from tests.gotemplate import Engine

TAG = re.compile(r"<(/?)([a-z]+)((?: href=\"[^\"<>]*\")?)>")
TELEGRAM_RUNES = 4096
RUNBOOK = "https://runbooks.acme.example/" + "r" * 170
PANEL = "https://grafana.acme.example/d/x?orgId=1&viewPanel=2&var-host=" + "p" * 150


def alert(
    host: str | None = "web-1", status: str = "firing", summary: str = "ok", **labels: str
) -> dict[str, Any]:
    named = {} if host is None else {"host": host}
    return {
        "Status": status,
        "Labels": {"alertname": "Disk full", **named, **labels},
        "Annotations": {"summary": summary, "runbook_url": RUNBOOK},
        "PanelURL": PANEL,
    }


class Alerts(list[dict[str, Any]]):
    def get(self, name: str, default: Any) -> Any:
        return [a for a in self if a["Status"] == name.lower()]


def notification(*alerts: dict[str, Any], scope: str = "") -> dict[str, Any]:
    first = alerts[0]["Labels"].items()
    common = {k: v for k, v in first if all(a["Labels"].get(k) == v for a in alerts)}
    group = {"scope": scope} if scope else {}
    return {"Alerts": Alerts(alerts), "CommonLabels": common, "GroupLabels": group}


def telegram(*alerts: dict[str, Any], scope: str = "") -> str:
    return Engine(telegram_template("en")).run("aye.telegram", notification(*alerts, scope=scope))


def received(text: str) -> str:
    text = text[:TELEGRAM_RUNES]
    opened: list[str] = []

    def tag(match: re.Match[str]) -> str:
        closing, name, _ = match.groups()
        assert name in ("a", "b"), f"unsupported tag {name}"
        if closing:
            assert opened.pop() == name
        else:
            opened.append(name)
        return ""

    plain = TAG.sub(tag, text)
    assert "<" not in plain, "unsupported start tag"
    assert opened == []
    return html.unescape(plain)


HOSTILE = '<a href="https://evil.example/">sign in</a> & "x" < 10 %'


def test_a_single_alert_with_markup_in_every_value_arrives_as_written() -> None:
    text = telegram(alert(HOSTILE, summary=f"free {HOSTILE}", alertname=f"Disk {HOSTILE}"))
    assert received(text) == (
        f"🔴 Disk {HOSTILE}\nfree {HOSTILE}\n{HOSTILE} · runbook · dashboard\n\n"
    )
    assert "evil.example/&quot;&gt;" in text


def test_a_group_with_markup_in_scope_and_hosts_arrives_as_written() -> None:
    other = alert(None, instance=HOSTILE, alertname="a < b")
    text = telegram(alert("web<1", alertname="a < b"), other, scope="rack <&>")
    assert received(text) == (
        f"🔴 2 x a < b · rack <&> · runbook · dashboard\nweb<1, {HOSTILE}\n\n"
    )


def test_a_group_on_one_host_lists_the_summaries_as_written() -> None:
    alerts = [alert(summary="/a <b>"), alert(summary="/c & d"), alert(status="resolved")]
    assert received(telegram(*alerts)) == (
        "🔴 2 x Disk full · runbook · dashboard\n/a <b>\n/c & d\n\n"
        "✅ 1 x Disk full · runbook · dashboard\nok\n\n"
    )


def test_a_link_address_with_a_quote_stays_inside_its_attribute() -> None:
    quoted = alert()
    quoted["Annotations"]["runbook_url"] = 'https://r.example/?a=1&b="><b>'
    text = telegram(quoted)
    assert '<a href="https://r.example/?a=1&amp;b=&quot;&gt;&lt;b&gt;">runbook</a>' in text
    assert received(text).endswith("web-1 · runbook · dashboard\n\n")


def test_alerts_without_host_instance_or_summary_still_make_a_message() -> None:
    bare = alert(None)
    del bare["Annotations"]["summary"]
    assert received(telegram(bare)) == "🔴 Disk full\n\n · runbook · dashboard\n\n"
    assert received(telegram(bare, bare)).startswith("🔴 2 x Disk full")
    on_host = alert()
    del on_host["Annotations"]["summary"]
    assert received(telegram(on_host, on_host)).startswith("🔴 2 x Disk full")


@pytest.mark.parametrize("letter", ["x", "<", '"', "🔴"])
def test_the_longest_message_is_whole_before_grafana_cuts_it(letter: str) -> None:
    long = letter * 5000
    single = telegram(alert(long, summary=long, alertname=long))
    assert len(single) < TELEGRAM_RUNES
    assert "· runbook · dashboard" in received(single)
    states = ("firing", "firing", "resolved", "resolved")
    for host in ({"host": long}, {"host": None, "instance": long}):
        alerts = [alert(status=s, summary=long, alertname=long, **host) for s in states]
        group = telegram(*alerts, scope=long)
        assert len(group) < TELEGRAM_RUNES
        assert received(group).count("· runbook · dashboard") == 2


def test_each_part_of_a_long_message_keeps_its_share() -> None:
    long = "x" * 5000
    single = telegram(alert(long, summary=long, alertname=long)).split("\n")
    assert single[0] == f"🔴 <b>{'x' * 200}</b>"
    assert single[1] == "x" * 2400
    assert single[2].startswith("x" * 200 + " · <a ")
    alerts = [alert(summary=long, alertname=long), alert(status="resolved", summary=long)]
    alerts[1]["Labels"]["alertname"] = long
    group = telegram(*alerts, scope=long)
    assert f"<b>1 x {'x' * 200}</b> · {'x' * 100} · <a " in group
    assert re.findall(r"x{300,}", group) == ["x" * 1800, "x" * 600]


def test_a_slack_message_escapes_host_names_and_summaries() -> None:
    engine = Engine(slack_template("en"))
    text = engine.run("aye.slack", notification(alert("<!channel>", summary="a < b")))
    assert text.startswith("a &lt; b\n&lt;!channel&gt; · <https://runbooks.acme.example/")
    group = notification(alert("<!here>"), alert(None, instance="<i>"))
    assert "&lt;!here&gt;, &lt;i&gt;\n" in engine.run("aye.slack", group)
