from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any

import pytest

from ayeops.portal.i18n import STRINGS
from ayeops.portal.pages import asset
from tests.conftest import WAIT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

LIMITS = {"wear_warn": 80.0, "temp_warn": 60.0}


def block(source: str, name: str) -> str:
    found = re.search(rf"  const {name} = \(.*?\n  \}};\n", source, re.S)
    assert found, name
    return found.group(0)


def line(source: str, name: str) -> str:
    found = re.search(rf"  const {name} = .*?\n", source)
    assert found, name
    return found.group(0)


def series(device: str, value: float) -> dict[str, Any]:
    return {"metric": {"host": "h", "device": device}, "value": [0, str(value)]}


def rows(data: dict[str, list[dict[str, Any]]], lang: str = "en") -> list[str]:
    source = asset("live.js")
    texts = {key: value[lang] for key, value in STRINGS.items() if key.startswith("js.smart")}
    script = (
        f"const texts = {json.dumps(texts)};\n"
        f"const limits = {json.dumps(LIMITS)};\n"
        "const T = (key, vars) => texts[key].replace(/\\{(\\w+)\\}/g, (m, k) => vars[k]);\n"
        + "".join(line(source, name) for name in ("pct", "html", "valueOf", "pick"))
        + "".join(block(source, name) for name in ("level", "drives", "driveRow"))
        + f"console.log(JSON.stringify(drives('h', {json.dumps(data)}).map(driveRow)));\n"
    )
    done = subprocess.run(
        ["node", "-e", script], capture_output=True, encoding="utf-8", timeout=WAIT, check=True
    )
    found: list[str] = json.loads(done.stdout)
    return found


def drive(failing: float | None, heat: float | None, temp: float = 35) -> str:
    data = {"smart_temp": [series("nvme0", temp)]}
    if failing is not None:
        data["smart_failing"] = [series("nvme0", failing)]
    if heat is not None:
        data["smart_heat"] = [series("nvme0", heat)]
    (row,) = rows(data)
    return row


def test_a_healthy_drive_is_plain() -> None:
    assert drive(0, 0) == (
        '<div class="drive "><code>nvme0</code><span class="">SMART healthy</span>'
        '<span class="">35 °C</span></div>'
    )


def test_a_drive_the_alert_calls_failing_is_red() -> None:
    assert drive(1, 0) == (
        '<div class="drive crit"><code>nvme0</code><span class="crit">SMART failing</span>'
        '<span class="">35 °C</span></div>'
    )


def test_a_temperature_only_warning_is_amber_and_named_not_failing() -> None:
    assert drive(0, 1, -1) == (
        '<div class="drive warn"><code>nvme0</code>'
        '<span class="warn">SMART temperature warning</span>'
        '<span class="warn">-1 °C</span></div>'
    )


def test_a_failing_drive_that_also_warns_on_temperature_stays_red() -> None:
    assert drive(1, 1, 75) == (
        '<div class="drive crit"><code>nvme0</code><span class="crit">SMART failing</span>'
        '<span class="warn">75 °C</span></div>'
    )


def test_without_the_failing_series_the_temperature_warning_still_tints_the_drive() -> None:
    assert drive(None, 1) == (
        '<div class="drive warn"><code>nvme0</code><span class="warn">35 °C</span></div>'
    )


def test_a_drive_whose_sensor_is_ignored_has_no_heat_series_and_shows_healthy() -> None:
    assert drive(0, None, -1) == (
        '<div class="drive "><code>nvme0</code><span class="">SMART healthy</span>'
        '<span class="">-1 °C</span></div>'
    )


def test_the_temperature_warning_is_in_ukrainian_too() -> None:
    data = {"smart_failing": [series("nvme0", 0)], "smart_heat": [series("nvme0", 1)]}
    assert rows(data, "uk") == [
        '<div class="drive warn"><code>nvme0</code>'
        '<span class="warn">SMART попередження про температуру</span></div>'
    ]


def test_drives_of_other_hosts_are_left_out() -> None:
    other = {"metric": {"host": "x", "device": "sda"}, "value": [0, "1"]}
    assert rows({"smart_failing": [other]}) == []
