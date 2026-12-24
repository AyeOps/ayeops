from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from ayeops.registry import Module
from tests.broken_http import BROKEN, answering, refused
from tests.conftest import WAIT

ROOT = Path(__file__).resolve().parents[1]

MODULES = ROOT / "src" / "ayeops" / "modules"
BOOTSTRAP = {
    "services": [
        [["com", "net"], ["http://rdap.verisign.example/", "https://rdap.verisign.example/"]],
        [["example"], ["https://rdap.example-registry.example/v1"]],
        [["co.example"], ["https://rdap.co-registry.example/"]],
    ]
}


def load_rdap() -> ModuleType:
    path = MODULES / "probes" / "files" / "rdap_exporter.py"
    spec = importlib.util.spec_from_file_location("rdap_exporter", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rdap = load_rdap()


def offline(url: str) -> Any:
    raise OSError("offline")


def test_bootstrap_lookup_prefers_https_and_the_longest_suffix() -> None:
    assert rdap.rdap_base(BOOTSTRAP, "acme.com") == "https://rdap.verisign.example/"
    assert rdap.rdap_base(BOOTSTRAP, "shop.co.example") == "https://rdap.co-registry.example/"
    assert rdap.rdap_base(BOOTSTRAP, "acme.example") == "https://rdap.example-registry.example/v1/"


def test_bootstrap_lookup_returns_none_for_unknown_tld() -> None:
    assert rdap.rdap_base(BOOTSTRAP, "acme.zz") is None


def test_expiry_is_read_from_the_expiration_event() -> None:
    record = {
        "events": [
            {"eventAction": "registration", "eventDate": "2020-01-01T00:00:00Z"},
            {"eventAction": "expiration", "eventDate": "2030-01-01T00:00:00Z"},
        ]
    }
    assert rdap.expiry_timestamp(record) == 1893456000.0
    assert rdap.expiry_timestamp({"events": []}) is None


def test_lookup_queries_the_registry_named_by_the_bootstrap() -> None:
    calls: list[str] = []

    def fetch(url: str) -> Any:
        calls.append(url)
        if url == "bootstrap":
            return BOOTSTRAP
        return {"events": [{"eventAction": "expiration", "eventDate": "2030-01-01T00:00:00Z"}]}

    assert rdap.lookup(["acme.com"], "bootstrap", fetch) == {"acme.com": 1893456000.0}
    assert calls == ["bootstrap", "https://rdap.verisign.example/domain/acme.com"]


def test_failed_lookups_are_reported_as_unknown_not_dropped() -> None:
    def fetch(url: str) -> Any:
        if url == "bootstrap":
            return BOOTSTRAP
        raise OSError("registry down")

    results = rdap.lookup(["acme.com", "acme.zz"], "bootstrap", fetch)
    assert results == {"acme.com": None, "acme.zz": None}
    text = rdap.render_metrics(results, 0.0)
    assert 'ayeops_domain_rdap_success{domain="acme.com"} 0' in text
    assert "ayeops_domain_expiry_days" not in text


def test_unreachable_bootstrap_marks_every_domain_unknown() -> None:
    def fetch(url: str) -> Any:
        raise OSError("offline")

    assert rdap.lookup(["a.com", "b.net"], "bootstrap", fetch) == {"a.com": None, "b.net": None}


def test_metrics_report_days_until_expiry() -> None:
    text = rdap.render_metrics({"acme.com": 86400.0 * 31}, 86400.0)
    assert 'ayeops_domain_rdap_success{domain="acme.com"} 1' in text
    assert 'ayeops_domain_expiry_days{domain="acme.com"} 30.00' in text
    assert 'ayeops_domain_expiry_timestamp_seconds{domain="acme.com"} 2678400' in text


def test_exporter_serves_the_last_refresh() -> None:
    clock = iter([5.0, 7.0])
    exporter = rdap.Exporter(["acme.com"], "bootstrap", offline, clock=lambda: next(clock))
    failed = 'ayeops_domain_rdap_success{domain="acme.com"} 0\n'
    limit = "ayeops_rdap_poll_max_age_seconds 65400\n"
    assert exporter.metrics(0.0) == f"{failed}ayeops_rdap_poll_timestamp_seconds 5\n{limit}"
    exporter.refresh()
    assert exporter.metrics(0.0) == f"{failed}ayeops_rdap_poll_timestamp_seconds 7\n{limit}"


@pytest.mark.parametrize("raw", BROKEN.values(), ids=BROKEN)
def test_a_broken_registry_response_marks_only_its_domain_unknown(raw: bytes) -> None:
    good = {"events": [{"eventAction": "expiration", "eventDate": "2030-01-01T00:00:00Z"}]}
    with answering(raw) as url:

        def fetch(asked: str) -> Any:
            if asked == "bootstrap":
                return BOOTSTRAP
            return rdap.fetch_json(url) if asked.endswith("bad.com") else good

        results = rdap.lookup(["bad.com", "acme.com"], "bootstrap", fetch)
        assert results == {"bad.com": None, "acme.com": 1893456000.0}
        assert rdap.lookup(["acme.com"], url, rdap.fetch_json) == {"acme.com": None}
    assert rdap.lookup(["acme.com"], refused(), rdap.fetch_json) == {"acme.com": None}


@pytest.mark.parametrize("bootstrap", [[], "text", {"services": [[["com"]]]}, {"services": 3}])
def test_a_malformed_bootstrap_marks_the_domains_unknown(bootstrap: Any) -> None:
    assert rdap.lookup(["acme.com"], "bootstrap", lambda url: bootstrap) == {"acme.com": None}


class Stop(Exception):
    pass


def test_a_poll_that_raises_is_logged_and_the_next_one_still_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logs: list[Any] = []
    ex = rdap.Exporter(["acme.com"], "bootstrap", offline, log=logs.append)
    polls: list[int] = []
    naps: list[float] = []

    def refresh() -> None:
        polls.append(1)
        raise RuntimeError("boom")

    def sleep(seconds: float) -> None:
        naps.append(seconds)
        if len(naps) == 2:
            raise Stop

    monkeypatch.setattr(ex, "refresh", refresh)
    with pytest.raises(Stop):
        rdap.run_forever(ex, sleep)
    assert len(polls) == 2
    assert naps == [21600, 21600]
    assert logs == [{"event": "poll_crashed", "error": "RuntimeError('boom')"}] * 2


def test_health_fails_once_the_last_complete_poll_is_older_than_three_intervals() -> None:
    now = [1000.0]
    logs: list[Any] = []
    ex = rdap.Exporter(["acme.com"], "bootstrap", offline, log=logs.append)
    ex.clock = lambda: now[0]
    ex.polled = 1000.0
    server = rdap.make_server(ex, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        now[0] = 1000.0 + 3 * 21600 + 600
        with urllib.request.urlopen(f"{base}/health", timeout=WAIT) as response:
            assert (response.status, response.read()) == (200, b"ok\n")
        now[0] += 1
        with pytest.raises(urllib.error.HTTPError) as stale:
            urllib.request.urlopen(f"{base}/health", timeout=WAIT)
        assert (stale.value.code, stale.value.read()) == (503, b"stale\n")
        with urllib.request.urlopen(f"{base}/metrics", timeout=WAIT) as response:
            text = response.read().decode()
        assert "ayeops_rdap_poll_timestamp_seconds 1000\n" in text
        assert "ayeops_rdap_poll_max_age_seconds 65400\n" in text
        with pytest.raises(urllib.error.HTTPError) as missing:
            urllib.request.urlopen(f"{base}/other", timeout=WAIT)
        assert missing.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_a_poll_that_raises_does_not_renew_the_poll_time(monkeypatch: pytest.MonkeyPatch) -> None:
    logs: list[Any] = []
    ex = rdap.Exporter(["acme.com"], "bootstrap", offline, log=logs.append)
    ex.polled = 1.0

    def crash(*args: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(ex, "fetch", crash)
    rdap.poll_once(ex)
    assert ex.polled == 1.0
    monkeypatch.undo()
    rdap.poll_once(ex)
    assert ex.polled > 1.0


def test_the_stale_alert_compares_the_poll_time_with_the_exported_limit(
    modules: dict[str, Module],
) -> None:
    name = "rdap-exporter-stale"
    (alert,) = [a for a in modules["probes"].alerts if a["name"] == name]
    assert alert["expr"] == (
        "time() - max by (host, project, group) (ayeops_rdap_poll_timestamp_seconds)"
        " > bool max by (host, project, group) (ayeops_rdap_poll_max_age_seconds)"
    )
    assert (alert["for"], alert["severity"], alert["runbook"]) == (
        "10m",
        "warning",
        "rdap-exporter-stale",
    )


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())


def run_battery(tmp_path: Path) -> str:
    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("no POSIX shell")
    out = tmp_path / "textfile"
    out.mkdir()
    env = {
        **os.environ,
        "AYE_POWER_SUPPLY_DIR": (tmp_path / "power_supply").as_posix(),
        "AYE_TEXTFILE_DIR": out.as_posix(),
        "AYE_BATTERY_ONCE": "1",
    }
    script = (MODULES / "node" / "files" / "battery.sh").as_posix()
    subprocess.run([shell, script], env=env, check=True, timeout=WAIT)
    return (out / "battery.prom").read_text(encoding="utf-8")


def test_battery_collector_reports_capacity_status_and_ac(tmp_path: Path) -> None:
    supply = tmp_path / "power_supply"
    write(supply / "BAT0" / "type", "Battery\n")
    write(supply / "BAT0" / "capacity", "17\n")
    write(supply / "BAT0" / "status", "Discharging\n")
    write(supply / "AC" / "type", "Mains\n")
    write(supply / "AC" / "online", "0\n")
    lines = set(run_battery(tmp_path).splitlines())
    assert lines == {
        'ayeops_battery_capacity_percent{battery="BAT0"} 17',
        'ayeops_battery_status{battery="BAT0",status="Discharging"} 1',
        "ayeops_power_on_ac 0",
    }


def test_battery_collector_reports_ac_when_any_supply_is_online(tmp_path: Path) -> None:
    supply = tmp_path / "power_supply"
    write(supply / "AC" / "type", "Mains\n")
    write(supply / "AC" / "online", "0\n")
    write(supply / "USB-C" / "type", "USB\n")
    write(supply / "USB-C" / "online", "1\n")
    assert run_battery(tmp_path).splitlines() == ["ayeops_power_on_ac 1"]


def test_battery_collector_stays_silent_about_ac_without_a_mains_supply(
    tmp_path: Path,
) -> None:
    (tmp_path / "power_supply").mkdir()
    assert run_battery(tmp_path) == ""
