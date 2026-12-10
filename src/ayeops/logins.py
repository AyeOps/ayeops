from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from ayeops.manifest import Manifest

DOCKER_HUB = "docker.io"
Problem = tuple[str, str, str]
ComposeOf = Callable[[str], Mapping[str, Any]]

GRANTS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "ghcr.io": (
        "GitHub",
        "personal access token (classic)",
        (
            "scope read:packages only; GHCR takes no fine-grained token",
            "user: the GitHub login of the token's owner, who can read the packages",
        ),
    ),
    "registry.gitlab.com": (
        "GitLab",
        "deploy token of the project or group",
        ("scope read_registry only", "user: the deploy token's username, gitlab+deploy-token-<n>"),
    ),
    DOCKER_HUB: (
        "Docker Hub",
        "personal access token",
        (
            "access permission Repo Read-only, or an organization access token with Image Pull"
            " on the repositories in use",
            "user: the Docker ID, or the organization name for an organization access token",
        ),
    ),
}
OTHER = (
    "pull-only credential",
    ("a token that may pull the images in use and nothing else",),
)


@dataclass(frozen=True)
class Login:
    registry: str
    user: str
    token: str


def image_registry(image: str) -> str:
    first, slash, _ = image.partition("/")
    if slash and ("." in first or ":" in first or first == "localhost"):
        return first
    return DOCKER_HUB


def pulled_images(compose: Mapping[str, Any]) -> dict[str, list[str]]:
    found: dict[str, set[str]] = {}
    for spec in (compose.get("services") or {}).values():
        image = spec.get("image") if isinstance(spec, dict) else None
        if isinstance(image, str) and image and "$" not in image and "build" not in spec:
            found.setdefault(image_registry(image), set()).add(image)
    return {registry: sorted(images) for registry, images in sorted(found.items())}


def host_logins(manifest: Manifest, host: str, compose: Mapping[str, Any]) -> list[Login]:
    used = pulled_images(compose)
    declared = manifest.host_registries(host)
    return [
        Login(name, declared[name]["user"], declared[name]["token"])
        for name in sorted(declared)
        if name in used
    ]


def credential_keys(logins: Iterable[Login]) -> list[str]:
    return sorted({key for login in logins for key in (login.user, login.token)})


def own_registries(manifest: Manifest, host: str) -> dict[str, Any]:
    return dict(manifest.hosts[host].get("registries") or {})


def declared_anywhere(manifest: Manifest) -> set[str]:
    names = set(manifest.registries)
    for host in manifest.hosts:
        names |= set(own_registries(manifest, host))
    return names


def declarations(manifest: Manifest) -> list[tuple[str, dict[str, str]]]:
    found = [(f"registries.{name}", keys) for name, keys in sorted(manifest.registries.items())]
    for host in sorted(manifest.hosts):
        for name, keys in sorted(own_registries(manifest, host).items()):
            found.append((f"hosts.{host}.registries.{name}", dict(keys)))
    return found


def registry_problems(manifest: Manifest, compose_of: ComposeOf) -> list[Problem]:
    private = declared_anywhere(manifest)
    if not private:
        return []
    problems: list[Problem] = [
        (path, "registry-keys", f"user and token name the same key {keys['user']}")
        for path, keys in declarations(manifest)
        if keys["user"] == keys["token"]
    ]
    for host in sorted(manifest.hosts):
        compose = compose_of(host)
        used = pulled_images(compose)
        held = manifest.host_registries(host)
        for registry in sorted(private & set(used) - set(held)):
            problems.append(
                (
                    f"hosts.{host}",
                    "registry-credential",
                    f"{used[registry][0]} comes from {registry}, which the manifest declares"
                    f" private, and {host} has no credential for it; add registries.{registry}"
                    " to the manifest or to the host",
                )
            )
        text = json.dumps(compose)
        for login in host_logins(manifest, host, compose):
            for key in credential_keys([login]):
                if "${" + key in text:
                    problems.append(
                        (
                            f"hosts.{host}",
                            "registry-keys",
                            f"{key} is the pull credential of {login.registry} and the compose"
                            " project reads it too; give the credential a key of its own",
                        )
                    )
    return problems


def registry_warnings(manifest: Manifest, compose_of: ComposeOf) -> list[Problem]:
    if not declared_anywhere(manifest):
        return []
    problems: list[Problem] = []
    fleet_wide: set[str] = set()
    for host in sorted(manifest.hosts):
        used = pulled_images(compose_of(host))
        own = own_registries(manifest, host)
        fleet_wide |= {name for name in used if name not in own}
        problems += [
            (
                f"hosts.{host}.registries.{name}",
                "registry-used",
                f"no service of {host} pulls from {name}",
            )
            for name in sorted(own)
            if name not in used
        ]
    problems += [
        (f"registries.{name}", "registry-used", f"no host pulls from {name} with this credential")
        for name in sorted(manifest.registries)
        if name not in fleet_wide
    ]
    return problems


def grant(registry: str) -> tuple[str, str, tuple[str, ...]]:
    if registry in GRANTS:
        return GRANTS[registry]
    return (registry, *OTHER)
