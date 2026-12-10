from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from ayeops import secrets
from ayeops.logins import (
    GRANTS,
    Login,
    credential_keys,
    declarations,
    declared_anywhere,
    grant,
    host_logins,
    image_registry,
    pulled_images,
    registry_problems,
    registry_warnings,
)
from ayeops.permissions import login_lines, permissions_text
from ayeops.registry import load_modules
from tests.conftest import (
    RENDERED,
    example_data,
    manifest_from,
    render_once,
    rules_hit,
    warnings_hit,
)

GHCR_KEYS = {"user": "AYE_REGISTRY_GHCR_USER", "token": "AYE_REGISTRY_GHCR_TOKEN"}
QUAY_KEYS = {"user": "AYE_REGISTRY_QUAY_USER", "token": "AYE_REGISTRY_QUAY_TOKEN"}
EDGE_KEYS = {"user": "AYE_REGISTRY_EDGE_USER", "token": "AYE_REGISTRY_EDGE_TOKEN"}
GHCR = Login("ghcr.io", GHCR_KEYS["user"], GHCR_KEYS["token"])
QUAY = Login("quay.io", QUAY_KEYS["user"], QUAY_KEYS["token"])


def declared(top: dict[str, Any] | None = None, **hosts: dict[str, Any]) -> dict[str, Any]:
    data = example_data()
    if top is not None:
        data["registries"] = top
    for host, own in hosts.items():
        data["hosts"][host]["registries"] = own
    return data


def rendered(host: str) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((RENDERED / host / "compose.yaml").read_text("utf-8"))
    return loaded


def compose_of(host: str) -> dict[str, Any]:
    return rendered(host)


@pytest.mark.parametrize(
    ("image", "registry"),
    [
        ("grafana/grafana:13.2.3", "docker.io"),
        ("busybox:1.38.0-musl", "docker.io"),
        ("busybox", "docker.io"),
        ("ghcr.io/acme/tool:1.4.2", "ghcr.io"),
        ("ghcr.io/acme/tool@sha256:00", "ghcr.io"),
        ("localhost/app:1", "localhost"),
        ("localhost:5000/app:1", "localhost:5000"),
        ("registry:5000/app:1", "registry:5000"),
        ("registry.gitlab.com/acme/app/web:2", "registry.gitlab.com"),
        ("acme/app:1", "docker.io"),
        ("docker.io/library/nginx:1", "docker.io"),
    ],
)
def test_image_registry_reads_the_first_component_only_when_it_is_a_host(
    image: str, registry: str
) -> None:
    assert image_registry(image) == registry


def test_pulled_images_groups_the_pulled_images_by_registry() -> None:
    compose = {
        "services": {
            "a": {"image": "ghcr.io/acme/b:1"},
            "b": {"image": "ghcr.io/acme/a:1"},
            "c": {"image": "ghcr.io/acme/a:1"},
            "d": {"image": "quay.io/x:1", "build": "./d"},
            "e": {"image": "${REGISTRY}/x:1"},
            "f": {"image": ""},
            "g": {"image": 7},
            "h": "not a mapping",
            "i": {"build": "./i"},
            "j": {"image": "nginx:1"},
        }
    }
    assert pulled_images(compose) == {
        "docker.io": ["nginx:1"],
        "ghcr.io": ["ghcr.io/acme/a:1", "ghcr.io/acme/b:1"],
    }
    assert list(pulled_images(compose)) == ["docker.io", "ghcr.io"]
    assert pulled_images({}) == {}
    assert pulled_images({"services": None}) == {}


def test_a_host_takes_the_fleet_credential_unless_it_declares_its_own() -> None:
    manifest = manifest_from(
        declared({"ghcr.io": GHCR_KEYS, "quay.io": QUAY_KEYS}, edge={"ghcr.io": EDGE_KEYS})
    )
    assert manifest.registries == {"ghcr.io": GHCR_KEYS, "quay.io": QUAY_KEYS}
    assert manifest.host_registries("central") == {"ghcr.io": GHCR_KEYS, "quay.io": QUAY_KEYS}
    assert manifest.host_registries("edge") == {"ghcr.io": EDGE_KEYS, "quay.io": QUAY_KEYS}
    assert host_logins(manifest, "central", rendered("central")) == [GHCR, QUAY]
    assert host_logins(manifest, "edge", rendered("edge")) == [
        Login("ghcr.io", EDGE_KEYS["user"], EDGE_KEYS["token"])
    ]
    assert host_logins(manifest, "edge", {}) == []
    plain = manifest_from(example_data())
    assert plain.registries == {}
    assert plain.host_registries("edge") == {}


def test_a_profile_carries_registries_to_its_hosts() -> None:
    data = declared()
    data["profiles"] = {"pulls": {"registries": {"ghcr.io": EDGE_KEYS}}}
    data["hosts"]["edge"]["profile"] = "pulls"
    manifest = manifest_from(data)
    assert manifest.host_registries("edge") == {"ghcr.io": EDGE_KEYS}
    assert manifest.host_registries("central") == {}
    assert "registry-credential" in rules_hit(data)


def test_credential_keys_are_the_sorted_names_of_both_keys() -> None:
    assert credential_keys([QUAY, GHCR, GHCR]) == [
        "AYE_REGISTRY_GHCR_TOKEN",
        "AYE_REGISTRY_GHCR_USER",
        "AYE_REGISTRY_QUAY_TOKEN",
        "AYE_REGISTRY_QUAY_USER",
    ]
    assert credential_keys([]) == []


def test_declarations_list_the_fleet_then_each_host() -> None:
    manifest = manifest_from(
        declared({"quay.io": QUAY_KEYS, "ghcr.io": GHCR_KEYS}, edge={"ghcr.io": EDGE_KEYS})
    )
    assert declarations(manifest) == [
        ("registries.ghcr.io", GHCR_KEYS),
        ("registries.quay.io", QUAY_KEYS),
        ("hosts.edge.registries.ghcr.io", EDGE_KEYS),
    ]
    assert declared_anywhere(manifest) == {"ghcr.io", "quay.io"}
    assert declared_anywhere(manifest_from(declared(central={"x.io": GHCR_KEYS}))) == {"x.io"}
    assert declared_anywhere(manifest_from(example_data())) == set()


def test_a_fleet_credential_for_registries_in_use_passes_the_check() -> None:
    assert not {"registry-credential", "registry-keys", "schema"} & rules_hit(
        declared({"ghcr.io": GHCR_KEYS, "quay.io": QUAY_KEYS})
    )
    assert not {"registry-used"} & warnings_hit(declared({"ghcr.io": GHCR_KEYS}))


@pytest.mark.parametrize(
    "top",
    [
        {"GHCR.io": GHCR_KEYS},
        {"ghcr": GHCR_KEYS},
        {"ghcr.io/acme": GHCR_KEYS},
        {"-ghcr.io": GHCR_KEYS},
        {"ghcr.io:port": GHCR_KEYS},
        {"ghcr.io": {"user": "AYE_GHCR_USER", "token": "AYE_REGISTRY_GHCR_TOKEN"}},
        {"ghcr.io": {"user": "AYE_REGISTRY_GHCR_USER", "token": "AYE_REGISTRY_ghcr"}},
        {"ghcr.io": {"user": "AYE_REGISTRY_", "token": "AYE_REGISTRY_GHCR_TOKEN"}},
        {"ghcr.io": {"user": "AYE_REGISTRY_GHCR_USER"}},
        {"ghcr.io": {**GHCR_KEYS, "password": "AYE_REGISTRY_GHCR_PASSWORD"}},
        {"ghcr.io": "AYE_REGISTRY_GHCR_TOKEN"},
    ],
)
def test_the_schema_refuses_a_bad_registry_declaration(top: dict[str, Any]) -> None:
    assert "schema" in rules_hit(declared(top))
    assert "schema" in rules_hit(declared(edge=top))


@pytest.mark.parametrize("name", ["localhost", "localhost:5000", "registry:5000", "a.b-c.d:443"])
def test_the_schema_takes_a_registry_host_with_a_dot_a_port_or_localhost(name: str) -> None:
    assert "schema" not in rules_hit(declared({name: GHCR_KEYS}))


def test_a_registry_declared_private_on_one_host_needs_a_credential_on_every_host() -> None:
    manifest = manifest_from(declared(edge={"quay.io": QUAY_KEYS}))
    quay = pulled_images(rendered("central"))["quay.io"][0]
    assert registry_problems(manifest, compose_of) == [
        (
            "hosts.central",
            "registry-credential",
            f"{quay} comes from quay.io, which the manifest declares private, and central has no"
            " credential for it; add registries.quay.io to the manifest or to the host",
        )
    ]
    assert "registry-credential" in rules_hit(declared(edge={"quay.io": QUAY_KEYS}))
    assert registry_problems(manifest_from(example_data()), compose_of) == []


def test_a_credential_must_be_two_keys_the_containers_never_read() -> None:
    same = {"user": "AYE_REGISTRY_ONE", "token": "AYE_REGISTRY_ONE"}
    manifest = manifest_from(declared({"ghcr.io": same}, edge={"ghcr.io": same}))
    assert registry_problems(manifest, compose_of) == [
        (
            "registries.ghcr.io",
            "registry-keys",
            "user and token name the same key AYE_REGISTRY_ONE",
        ),
        (
            "hosts.edge.registries.ghcr.io",
            "registry-keys",
            "user and token name the same key AYE_REGISTRY_ONE",
        ),
    ]
    assert "registry-keys" in rules_hit(declared({"ghcr.io": same}))
    leaky = manifest_from(declared({"ghcr.io": GHCR_KEYS}))

    def reading(host: str) -> dict[str, Any]:
        compose = rendered(host)
        compose["services"]["extra"] = {"environment": {"T": "${AYE_REGISTRY_GHCR_TOKEN:?x}"}}
        return compose

    message = (
        "AYE_REGISTRY_GHCR_TOKEN is the pull credential of ghcr.io and the compose project"
        " reads it too; give the credential a key of its own"
    )
    assert registry_problems(leaky, reading) == [
        ("hosts.central", "registry-keys", message),
        ("hosts.edge", "registry-keys", message),
    ]
    assert registry_problems(leaky, compose_of) == []


def test_a_credential_no_service_pulls_with_warns() -> None:
    manifest = manifest_from(
        declared(
            {"registry.gitlab.com": GHCR_KEYS, "quay.io": QUAY_KEYS, "ghcr.io": GHCR_KEYS},
            edge={"quay.io": EDGE_KEYS, "ghcr.io": EDGE_KEYS},
            central={"ghcr.io": GHCR_KEYS},
        )
    )
    assert registry_warnings(manifest, compose_of) == [
        ("hosts.edge.registries.quay.io", "registry-used", "no service of edge pulls from quay.io"),
        (
            "registries.ghcr.io",
            "registry-used",
            "no host pulls from ghcr.io with this credential",
        ),
        (
            "registries.registry.gitlab.com",
            "registry-used",
            "no host pulls from registry.gitlab.com with this credential",
        ),
    ]
    assert registry_warnings(manifest_from(example_data()), compose_of) == []
    assert "registry-used" in warnings_hit(declared({"registry.gitlab.com": GHCR_KEYS}))
    assert "registry-used" not in warnings_hit(declared({"quay.io": QUAY_KEYS}))


def test_unused_credentials_of_every_host_are_warned_about() -> None:
    manifest = manifest_from(
        declared(
            central={"registry.gitlab.com": GHCR_KEYS, "quay.io": QUAY_KEYS},
            edge={"quay.io": EDGE_KEYS, "ghcr.io": EDGE_KEYS},
        )
    )
    assert registry_warnings(manifest, compose_of) == [
        (
            "hosts.central.registries.registry.gitlab.com",
            "registry-used",
            "no service of central pulls from registry.gitlab.com",
        ),
        ("hosts.edge.registries.quay.io", "registry-used", "no service of edge pulls from quay.io"),
    ]


def test_the_env_example_names_the_credential_keys_of_the_registries_a_host_pulls_from() -> None:
    data = declared({"quay.io": QUAY_KEYS, "registry.gitlab.com": EDGE_KEYS})
    tree = render_once(manifest_from(data), load_modules())
    central = tree["central/.env.example"].splitlines()
    assert "AYE_REGISTRY_QUAY_USER=replace-me" in central
    assert "AYE_REGISTRY_QUAY_TOKEN=replace-me" in central
    assert central == sorted(central)
    assert "AYE_REGISTRY" not in tree["edge/.env.example"]
    assert "AYE_REGISTRY" not in tree["central/compose.yaml"]
    plain = render_once(manifest_from(example_data()), load_modules())
    assert sorted(set(central) - set(plain["central/.env.example"].splitlines())) == [
        "AYE_REGISTRY_QUAY_TOKEN=replace-me",
        "AYE_REGISTRY_QUAY_USER=replace-me",
    ]


def test_the_infisical_and_env_file_paths_require_the_credential_keys_like_any_variable() -> None:
    manifest = manifest_from(declared({"quay.io": QUAY_KEYS}))
    variables = secrets.host_variables(manifest, load_modules(), "central")
    assert {"AYE_REGISTRY_QUAY_USER", "AYE_REGISTRY_QUAY_TOKEN"} <= set(variables)
    assert "AYE_REGISTRY_QUAY_USER" not in secrets.host_variables(manifest, load_modules(), "edge")
    plain = secrets.host_variables(manifest_from(example_data()), load_modules(), "central")
    assert sorted(set(variables) - set(plain)) == [
        "AYE_REGISTRY_QUAY_TOKEN",
        "AYE_REGISTRY_QUAY_USER",
    ]


def test_grant_names_the_narrowest_token_of_each_known_registry() -> None:
    assert grant("ghcr.io")[:2] == ("GitHub", "personal access token (classic)")
    assert "read:packages only" in grant("ghcr.io")[2][0]
    assert "read_registry only" in grant("registry.gitlab.com")[2][0]
    assert "Repo Read-only" in grant("docker.io")[2][0]
    assert grant("quay.io") == (
        "quay.io",
        "pull-only credential",
        ("a token that may pull the images in use and nothing else",),
    )
    assert set(GRANTS) == {"ghcr.io", "registry.gitlab.com", "docker.io"}


def test_permissions_name_the_registry_credentials_of_each_host() -> None:
    assert login_lines([]) == []
    data = declared({"quay.io": QUAY_KEYS}, edge={"ghcr.io": EDGE_KEYS})
    text = permissions_text(manifest_from(data), load_modules(), Path("acme.yaml"))
    central, edge = text.split("\n\n")
    header = "  registries, pulled by aye deploy after a docker login on the host"
    lines = central.splitlines()
    start = lines.index(header)
    assert lines[start : start + 3] == [
        header,
        "    quay.io, pull-only credential: AYE_REGISTRY_QUAY_USER, AYE_REGISTRY_QUAY_TOKEN",
        "      - a token that may pull the images in use and nothing else",
    ]
    assert lines.count(header) == 1
    lines = edge.splitlines()
    start = lines.index(header)
    assert lines[start + 1] == (
        "    GitHub, personal access token (classic): AYE_REGISTRY_EDGE_USER,"
        " AYE_REGISTRY_EDGE_TOKEN"
    )
    assert lines[start + 2].startswith("      - scope read:packages only")
    plain = permissions_text(manifest_from(example_data()), load_modules(), Path("acme.yaml"))
    assert "registries, pulled" not in plain
