from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any, cast

import pytest

from ayeops.portal.pages import asset
from tests.conftest import WAIT

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

CARD = (
    "const card = { classList: { contains: (name) => name === 'red' },"
    " querySelector: () => ({ dataset: { st: 'down' } }),"
    " dataset: { state: 'live', host: 'central', kind: 'module', search: 'web' } };\n"
)


def follow(hash_text: str) -> dict[str, Any]:
    source = asset("client.js")
    states = re.search(r"  const liveOf = .*?\n  const holds = .*?\n  \};\n", source, re.S)
    read = re.search(r"  const readHash = .*?\n  \};\n", source, re.S)
    assert states and read
    script = (
        "const GROUPS = ['filter', 'host', 'kind'];\n"
        "const chosen = { filter: 'all', host: '', kind: '' };\n"
        "const query = null;\n"
        f"const location = {{ hash: {json.dumps('#' + hash_text)} }};\n"
        f"{CARD}{states.group(0)}{read.group(0)}"
        "const result = {};\n"
        "try {\n"
        "  result.read = readHash();\n"
        "  result.filter = chosen.filter;\n"
        "  result.shown = holds(card, 'filter', chosen.filter);\n"
        f"  result.direct = holds(card, 'filter', {json.dumps(hash_text.split('=', 1)[1])});\n"
        "} catch (error) { result.error = error.constructor.name; }\n"
        "console.log(JSON.stringify(result));\n"
    )
    done = subprocess.run(
        ["node", "-e", script], capture_output=True, encoding="utf-8", timeout=WAIT, check=True
    )
    return cast(dict[str, Any], json.loads(done.stdout))


@pytest.mark.parametrize(
    "name", ["constructor", "valueOf", "hasOwnProperty", "toString", "__proto__", "isPrototypeOf"]
)
def test_a_hash_naming_an_object_method_falls_back_to_all_instead_of_calling_it(
    name: str,
) -> None:
    assert follow(f"filter={name}") == {
        "read": True,
        "filter": "all",
        "shown": True,
        "direct": True,
    }


@pytest.mark.parametrize(("value", "shown"), [("red", True), ("described", False), ("down", True)])
def test_a_hash_naming_a_filter_applies_it(value: str, shown: bool) -> None:
    assert follow(f"filter={value}") == {
        "read": True,
        "filter": value,
        "shown": shown,
        "direct": shown,
    }


def test_the_filters_are_a_map_looked_up_by_name() -> None:
    script = asset("client.js")
    assert "const STATES = new Map([" in script
    assert "const state = STATES.get(value);" in script
    assert "return typeof state === 'function' ? state(card) : true;" in script
    assert "if (!STATES.has(chosen.filter)) chosen.filter = 'all';" in script
