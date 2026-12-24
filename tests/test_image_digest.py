from __future__ import annotations

import importlib.util
import json
import sys
import urllib.request
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from tests.conftest import ROOT

SCRIPT = ROOT / "ci" / "image_digest.py"
FIXTURES = ROOT / "tests" / "fixtures" / "image_digest"
TRIVY = "sha256:790fd66d1697395d8693d1acaa1ea702406a20f109b6fc7bac8db623eca6c06c"
OAUTH2_PROXY = "sha256:8e4bec4f9fe4de10de63070209204075e4407503170aa19893d6e8d99f083d1b"
OTHER = "sha256:" + "0" * 64
TRIVY_URL = "https://registry-1.docker.io/v2/aquasec/trivy/manifests/0.76.1"
TRIVY_TOKEN_URL = (
    "https://auth.docker.io/token?service=registry.docker.io"
    "&scope=repository%3Aaquasec%2Ftrivy%3Apull"
)
QUAY_URL = "https://quay.io/v2/oauth2-proxy/oauth2-proxy/manifests/v7.15.5-alpine"
TOKEN = json.dumps({"token": "anonymous-pull", "expires_in": 300}).encode()


def load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("image_digest", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


digest = load_script()
Response = tuple[int, dict[str, str], bytes]


def captured(name: str, body: bytes = b"") -> Response:
    lines = (FIXTURES / name).read_text(encoding="utf-8").splitlines()
    fields = (line.partition(":") for line in lines[1:] if line)
    headers = {key.strip().lower(): value.strip() for key, _, value in fields}
    return int(lines[0].split()[1]), headers, body


class Registry:
    def __init__(self, answers: dict[str, list[Response]]) -> None:
        self.answers = answers
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request) -> Response:
        self.requests.append(request)
        queue = self.answers[request.full_url]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def to(self, url: str) -> list[urllib.request.Request]:
        return [request for request in self.requests if request.full_url == url]


def docker_hub(index: str = "docker-hub-index.http") -> Registry:
    return Registry(
        {
            TRIVY_URL: [captured("docker-hub-challenge.http"), captured(index)],
            TRIVY_TOKEN_URL: [(200, {}, TOKEN)],
        }
    )


def no_sleep(seconds: float) -> None:
    raise AssertionError(f"slept {seconds}")


@pytest.mark.parametrize(
    ("reference", "registry", "repository", "name", "tag", "pin"),
    [
        (
            "python:3.13.16-alpine3.23",
            "docker.io",
            "library/python",
            "python",
            "3.13.16-alpine3.23",
            None,
        ),
        (
            f"aquasec/trivy:0.76.1@{TRIVY}",
            "docker.io",
            "aquasec/trivy",
            "aquasec/trivy",
            "0.76.1",
            TRIVY,
        ),
        (
            "ghcr.io/google/cadvisor:v0.60.6",
            "ghcr.io",
            "google/cadvisor",
            "ghcr.io/google/cadvisor",
            "v0.60.6",
            None,
        ),
        (
            "quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine",
            "quay.io",
            "oauth2-proxy/oauth2-proxy",
            "quay.io/oauth2-proxy/oauth2-proxy",
            "v7.15.5-alpine",
            None,
        ),
        (
            "docker.io/library/docker:29.9.1-dind",
            "docker.io",
            "library/docker",
            "docker.io/library/docker",
            "29.9.1-dind",
            None,
        ),
        (
            "index.docker.io/busybox:1.37.0",
            "docker.io",
            "library/busybox",
            "index.docker.io/busybox",
            "1.37.0",
            None,
        ),
        (
            "registry.local:5000/tool:1.0",
            "registry.local:5000",
            "tool",
            "registry.local:5000/tool",
            "1.0",
            None,
        ),
        ("localhost/tool:1.0", "localhost", "tool", "localhost/tool", "1.0", None),
    ],
)
def test_a_reference_splits_into_registry_repository_tag_and_digest(
    reference: str, registry: str, repository: str, name: str, tag: str, pin: str | None
) -> None:
    parsed = digest.parse(reference)
    assert (parsed.registry, parsed.repository, parsed.name, parsed.tag, parsed.digest) == (
        registry,
        repository,
        name,
        tag,
        pin,
    )
    assert parsed.tagged == f"{name}:{tag}"


def test_docker_hub_is_asked_at_its_registry_host_and_others_at_their_own() -> None:
    assert digest.parse("python:3.13.16").api == "registry-1.docker.io"
    assert digest.parse("ghcr.io/google/cadvisor:v0.60.6").api == "ghcr.io"


@pytest.mark.parametrize(
    ("reference", "says"),
    [
        ("python", "no tag"),
        (f"python@{TRIVY}", "no tag"),
        ("registry.local:5000/tool", "no tag"),
        ("python:3.13@sha256:abc", "not sha256"),
        ("python:3.13@md5:" + "a" * 32, "not sha256"),
        ("Python:3.13", "not a repository name"),
        ("python:-3.13", "no tag"),
    ],
)
def test_a_reference_without_an_exact_tag_or_with_a_bad_digest_is_refused(
    reference: str, says: str
) -> None:
    with pytest.raises(digest.DigestError, match=says):
        digest.parse(reference)


def test_the_token_url_comes_from_the_challenge_of_docker_hub() -> None:
    _, headers, _ = captured("docker-hub-challenge.http")
    assert digest.token_url(headers["www-authenticate"], "aquasec/trivy") == TRIVY_TOKEN_URL


def test_the_token_url_comes_from_the_challenge_of_ghcr() -> None:
    _, headers, _ = captured("ghcr-challenge.http")
    assert digest.token_url(headers["www-authenticate"], "google/cadvisor") == (
        "https://ghcr.io/token?service=ghcr.io&scope=repository%3Agoogle%2Fcadvisor%3Apull"
    )


def test_a_challenge_without_scope_asks_for_pull_of_the_repository() -> None:
    url = digest.token_url('Bearer realm="https://auth.example/token"', "acme/tool")
    assert url == "https://auth.example/token?scope=repository%3Aacme%2Ftool%3Apull"


@pytest.mark.parametrize(
    "challenge",
    ['Basic realm="registry"', 'Bearer realm="http://auth.example/token"', "Bearer", ""],
)
def test_a_challenge_that_is_not_an_https_bearer_realm_is_refused(challenge: str) -> None:
    with pytest.raises(digest.DigestError):
        digest.token_url(challenge, "acme/tool")


def test_the_token_is_read_from_token_or_access_token() -> None:
    assert digest.token_from(TOKEN) == "anonymous-pull"
    assert digest.token_from(b'{"access_token": "other"}') == "other"
    for body in (b"<html>", b"[]", b'{"token": ""}'):
        with pytest.raises(digest.DigestError):
            digest.token_from(body)


def test_docker_hub_answers_the_index_digest_after_an_anonymous_token() -> None:
    registry = docker_hub()
    assert digest.resolve(digest.parse("aquasec/trivy:0.76.1"), registry, no_sleep) == TRIVY
    first, second = registry.to(TRIVY_URL)
    assert first.get_method() == second.get_method() == "HEAD"
    assert not first.has_header("Authorization")
    assert second.get_header("Authorization") == "Bearer anonymous-pull"
    accept = second.get_header("Accept") or ""
    assert "application/vnd.oci.image.index.v1+json" in accept
    assert "application/vnd.docker.distribution.manifest.list.v2+json" in accept
    assert len(registry.to(TRIVY_TOKEN_URL)) == 1


def test_a_registry_that_answers_without_a_token_needs_none() -> None:
    registry = Registry({QUAY_URL: [captured("quay-index.http")]})
    reference = digest.parse("quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine")
    assert digest.resolve(reference, registry, no_sleep) == OAUTH2_PROXY
    assert len(registry.requests) == 1


def test_a_single_platform_manifest_is_not_pinned() -> None:
    registry = Registry({QUAY_URL: [captured("quay-platform-manifest.http")]})
    reference = digest.parse("quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine")
    with pytest.raises(digest.DigestError, match="not a multi-arch index"):
        digest.resolve(reference, registry, no_sleep)


def test_a_missing_tag_fails_at_once_without_a_retry() -> None:
    registry = docker_hub("docker-hub-missing.http")
    with pytest.raises(digest.DigestError, match="answered 404") as raised:
        digest.resolve(digest.parse("aquasec/trivy:0.76.1"), registry, no_sleep)
    assert not isinstance(raised.value, digest.Unavailable)


def test_an_answer_without_a_digest_is_refused() -> None:
    status, headers, _ = captured("quay-index.http")
    del headers["docker-content-digest"]
    registry = Registry({QUAY_URL: [(status, headers, b"")]})
    with pytest.raises(digest.DigestError, match="no sha256 digest"):
        digest.resolve(digest.parse("quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine"), registry)


def test_a_busy_registry_is_asked_again_with_a_growing_pause() -> None:
    busy: Response = (503, {}, b"")
    registry = Registry({QUAY_URL: [busy, (429, {}, b""), captured("quay-index.http")]})
    slept: list[float] = []
    reference = digest.parse("quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine")
    assert digest.resolve(reference, registry, slept.append) == OAUTH2_PROXY
    assert slept == [15, 30]


def test_a_registry_busy_four_times_fails_as_unavailable() -> None:
    registry = Registry({QUAY_URL: [(502, {}, b"")]})
    slept: list[float] = []
    reference = digest.parse("quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine")
    with pytest.raises(digest.Unavailable):
        digest.resolve(reference, registry, slept.append)
    assert slept == [15, 30, 45]
    assert len(registry.requests) == 4


def test_a_refused_token_request_is_reported() -> None:
    registry = Registry(
        {TRIVY_URL: [captured("docker-hub-challenge.http")], TRIVY_TOKEN_URL: [(403, {}, b"")]}
    )
    with pytest.raises(digest.DigestError, match="403 to the token request"):
        digest.resolve(digest.parse("aquasec/trivy:0.76.1"), registry, no_sleep)


def test_a_pin_that_matches_the_tag_passes_the_check() -> None:
    assert digest.check(digest.parse(f"aquasec/trivy:0.76.1@{TRIVY}"), TRIVY) is None


def test_a_tag_pushed_again_fails_the_check_with_both_digests() -> None:
    problem = digest.check(digest.parse(f"aquasec/trivy:0.76.1@{OTHER}"), TRIVY)
    assert problem is not None
    assert problem.startswith("aquasec/trivy:0.76.1: the tag now points to " + TRIVY)
    assert OTHER in problem and "pushed again" in problem


def test_a_reference_without_a_digest_fails_the_check_with_the_pin_to_use() -> None:
    problem = digest.check(digest.parse("aquasec/trivy:0.76.1"), TRIVY)
    assert problem == (
        f"aquasec/trivy:0.76.1: not pinned by digest; pin it as aquasec/trivy:0.76.1@{TRIVY}"
    )


def test_main_prints_each_tag_once_with_its_digest(capsys: pytest.CaptureFixture[str]) -> None:
    code = digest.main(
        ["aquasec/trivy:0.76.1", f"aquasec/trivy:0.76.1@{OTHER}"], docker_hub(), no_sleep
    )
    assert code == 0
    assert capsys.readouterr().out == f"aquasec/trivy:0.76.1@{TRIVY}\n"


def test_main_check_fails_on_a_moved_tag_and_passes_on_a_current_pin(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert digest.main(["--check", f"aquasec/trivy:0.76.1@{TRIVY}"], docker_hub(), no_sleep) == 0
    assert capsys.readouterr().err == ""
    assert digest.main(["--check", f"aquasec/trivy:0.76.1@{OTHER}"], docker_hub(), no_sleep) == 1
    assert "the tag now points to" in capsys.readouterr().err


def test_main_check_reads_the_image_lines_of_a_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    compose = tmp_path / "compose.yaml"
    compose.write_text(
        f"services:\n  vulns:\n    image: aquasec/trivy:0.76.1@{OTHER}\n", encoding="utf-8"
    )
    assert digest.main(["--check", "--file", str(compose)], docker_hub(), no_sleep) == 1
    assert OTHER in capsys.readouterr().err


def test_main_check_reports_a_reference_it_cannot_parse(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert digest.main(["--check", "python"], Registry({}), no_sleep) == 1
    assert "python: no tag" in capsys.readouterr().err


def test_main_write_repins_every_image_line_and_leaves_templated_ones(tmp_path: Path) -> None:
    template = tmp_path / "compose.yaml.j2"
    template.write_text(
        "services:\n"
        "  vulns:\n"
        f"    image: aquasec/trivy:0.76.1@{OTHER}\n"
        "  oauth2-proxy:\n"
        "    image: quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine\n"
        "  app:\n"
        "    image: {{ settings.image }}\n",
        encoding="utf-8",
    )
    registry = docker_hub()
    registry.answers[QUAY_URL] = [captured("quay-index.http")]
    assert digest.main(["--write", "--file", str(template)], registry, no_sleep) == 0
    assert template.read_text(encoding="utf-8") == (
        "services:\n"
        "  vulns:\n"
        f"    image: aquasec/trivy:0.76.1@{TRIVY}\n"
        "  oauth2-proxy:\n"
        f"    image: quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine@{OAUTH2_PROXY}\n"
        "  app:\n"
        "    image: {{ settings.image }}\n"
    )


def test_main_write_leaves_the_file_alone_when_one_image_fails(tmp_path: Path) -> None:
    template = tmp_path / "compose.yaml.j2"
    text = "services:\n  vulns:\n    image: aquasec/trivy:0.76.1\n"
    template.write_text(text, encoding="utf-8")
    assert (
        digest.main(
            ["--write", "--file", str(template)], docker_hub("docker-hub-missing.http"), no_sleep
        )
        == 1
    )
    assert template.read_text(encoding="utf-8") == text


def test_main_list_prints_each_pin_once_sorted_without_asking_a_registry(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    template = tmp_path / "compose.yaml.j2"
    template.write_text(
        "services:\n"
        "  vulns:\n"
        f"    image: aquasec/trivy:0.76.1@{TRIVY}\n"
        "  oauth2-proxy:\n"
        "    image: quay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine\n"
        "  again:\n"
        f"    image: aquasec/trivy:0.76.1@{TRIVY}\n"
        "  app:\n"
        "    image: {{ settings.image }}\n",
        encoding="utf-8",
    )
    registry = Registry({})
    assert digest.main(["--list", "--file", str(template)], registry, no_sleep) == 0
    assert registry.requests == []
    assert capsys.readouterr().out == (
        f"aquasec/trivy:0.76.1@{TRIVY}\nquay.io/oauth2-proxy/oauth2-proxy:v7.15.5-alpine\n"
    )
    assert digest.main(["--list", "python"], registry, no_sleep) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "python: no tag" in captured.err


def test_the_list_of_the_module_templates_has_every_pinned_image(
    capsys: pytest.CaptureFixture[str],
) -> None:
    templates = sorted((ROOT / "src" / "ayeops" / "modules").glob("*/compose.yaml.j2"))
    argv = ["--list", *(arg for path in templates for arg in ("--file", str(path)))]
    assert digest.main(argv, Registry({}), no_sleep) == 0
    listed = capsys.readouterr().out.splitlines()
    assert len(listed) >= 30
    assert listed == sorted(set(listed))
    assert all("@sha256:" in reference for reference in listed)


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--write", "python:3.13.16"],
        ["--check", "--write", "--file", "x"],
        ["--list", "--check", "python:3.13.16"],
    ],
)
def test_main_refuses_arguments_that_do_nothing_or_contradict(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        digest.main(argv, Registry({}), no_sleep)


def image_tags_workflow() -> dict[Any, Any]:
    path = ROOT / ".github" / "workflows" / "image-tags.yml"
    data: dict[Any, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def test_the_tag_check_runs_weekly_and_on_changes_to_any_image_line() -> None:
    triggers = image_tags_workflow()[True]
    assert triggers["schedule"] == [{"cron": "41 5 * * 1"}]
    watched = {"src/ayeops/modules/*/compose.yaml.j2", "examples/rendered/*/compose.yaml"}
    assert watched <= set(triggers["pull_request"]["paths"])
    assert watched <= set(triggers["push"]["paths"])
    assert "workflow_dispatch" in triggers


def test_the_tag_check_reads_every_template_and_rendered_compose_read_only() -> None:
    workflow = image_tags_workflow()
    assert workflow["permissions"] == {"contents": "read"}
    steps = workflow["jobs"]["digests"]["steps"]
    run = steps[-1]["run"]
    assert "src/ayeops/modules/*/compose.yaml.j2 examples/rendered/*/compose.yaml" in run
    assert "python -I ci/image_digest.py --check" in run
    assert steps[0]["with"]["persist-credentials"] is False


def test_a_pull_request_checks_only_the_pins_it_adds_and_the_week_checks_them_all() -> None:
    steps = image_tags_workflow()["jobs"]["digests"]["steps"]
    changed, full = steps[-2], steps[-1]
    assert changed["if"] == "github.event_name == 'pull_request' || github.event_name == 'push'"
    assert (
        full["if"] == "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    )
    assert 'git diff --unified=0 "$BASE" HEAD' in changed["run"]
    assert "python -I ci/image_digest.py --check" in changed["run"]
    assert changed["env"]["BASE"] == (
        "${{ github.event.pull_request.base.sha || github.event.before }}"
    )
    assert steps[0]["with"]["fetch-depth"] == 0


TODAY = date(2026, 12, 23)
INDEX_HEADERS = {
    "content-type": "application/vnd.oci.image.index.v1+json",
    "docker-content-digest": OTHER,
}


SOURCES = "https://github.com/docker-library/tool"
Dockerfiles = list[tuple[str, str]]


def feed_entry(number: int, day: str) -> str:
    return (
        "  <entry>\n"
        f"    <id>tag:github.com,2008:Grit::Commit/{number:040x}</id>\n"
        f'    <link type="text/html" rel="alternate" href="{SOURCES}/commit/{number:040x}"/>\n'
        f"    <title>\n        Change {number}\n    </title>\n"
        f"    <updated>{day}T18:18:43Z</updated>\n"
        "  </entry>\n"
    )


def feed_of(history: Dockerfiles) -> str:
    entries = "".join(feed_entry(number, day) for number, (day, _) in enumerate(history))
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n<feed>\n'
        "  <id>tag:github.com,2008:/docker-library/tool/commits/main/18/alpine3.24</id>\n"
        f"  <updated>2026-12-22T21:58:50Z</updated>\n{entries}</feed>\n"
    )


class Images:
    def __init__(
        self, repository: str, built: dict[str, str], committed: dict[str, str] | None = None
    ) -> None:
        self.base = f"/v2/{repository}/"
        self.built = built
        self.committed = committed or {}
        self.source = f"{SOURCES}.git"
        self.history: dict[str, Dockerfiles] = {}
        self.refusal = 404
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request) -> Response:
        self.requests.append(request)
        if request.host == "github.com" and "/commit/" not in request.full_url:
            return self.directory(request.full_url.removeprefix(f"{SOURCES}/"))
        if request.host == "github.com":
            tag = request.full_url.removeprefix(f"{SOURCES}/commit/of-").removesuffix(".patch")
            if tag not in self.committed:
                return self.refusal, {}, b"Date: Thu, 1 Jan 2026 00:00:00 +0000\n"
            patch = f"From {tag}\nFrom: A <a@b.example>\nDate: {self.committed[tag]}\nSubject: x\n"
            return 200, {}, patch.encode()
        path = request.selector.removeprefix(self.base)
        kind, name = path.split("/", 1)
        tag, _, part = name.partition("-from-")
        if tag not in self.built:
            return 404, {}, b""
        if kind == "blobs":
            return 200, {}, json.dumps({"created": self.built[tag]}).encode()
        if part:
            return 200, {}, json.dumps({"config": {"digest": f"{tag}-from-config"}}).encode()
        platforms = [("linux", "arm64"), ("windows", "amd64"), ("linux", "amd64")]
        manifests = [
            {
                "digest": f"{tag}-from-{os}-{arch}",
                "platform": {"os": os, "architecture": arch},
                "annotations": {
                    "org.opencontainers.image.source": self.source,
                    "org.opencontainers.image.revision": f"of-{tag}",
                },
            }
            for os, arch in platforms
        ]
        return 200, INDEX_HEADERS, json.dumps({"manifests": manifests}).encode()

    def directory(self, path: str) -> Response:
        kind, commit, rest = path.split("/", 2)
        if kind == "commits":
            history = self.history.get(rest.removesuffix(".atom"))
            if history is None:
                return self.refusal, {}, b"Not Found"
            return 200, {}, feed_of(history).encode()
        assert kind == "raw"
        return 200, {}, self.history[rest.removesuffix("/Dockerfile")][int(commit, 16)][1].encode()

    def paths(self) -> list[str]:
        return [r.selector.removeprefix(self.base) for r in self.requests]


def overdue(reference: str, images: Images) -> str | None:
    found: str | None = digest.overdue(digest.parse(reference), TODAY, images)
    return found


@pytest.mark.parametrize(
    ("tag", "later"),
    [
        (
            "18.6-alpine3.24",
            [
                ["18.7-alpine3.24", "18.7-alpine3.25", "18.7-alpine3.26"],
                ["18.8-alpine3.24", "18.8-alpine3.25", "18.8-alpine3.26"],
                ["18.9-alpine3.24", "18.9-alpine3.25", "18.9-alpine3.26"],
            ],
        ),
        (
            "1.27.4-fpm-alpine3.9",
            [
                [f"1.27.{n}-fpm-alpine3.9", f"1.27.{n}-fpm-alpine3.10", f"1.27.{n}-fpm-alpine3.11"]
                for n in (5, 6, 7)
            ],
        ),
        ("v0.61.9", [["v0.61.10"], ["v0.61.11"], ["v0.61.12"]]),
        ("29.9.1-dind", [["29.9.2-dind"], ["29.9.3-dind"], ["29.9.4-dind"]]),
        ("7.15.5-alpine", [["7.15.6-alpine"], ["7.15.7-alpine"], ["7.15.8-alpine"]]),
        ("7", []),
        ("latest", []),
        ("18-alpine3.24", []),
        ("1.2.3_build", []),
    ],
)
def test_the_later_patches_of_a_tag_keep_its_line_and_take_its_alpine_or_the_next_two(
    tag: str, later: list[list[str]]
) -> None:
    found = digest.later_patches(digest.parse(f"acme/tool:{tag}@{OTHER}"))
    assert [[reference.tag for reference in patch] for patch in found] == later
    assert all(reference.digest is None for patch in found for reference in patch)


def test_a_pin_is_overdue_once_a_later_patch_is_out_for_more_than_four_weeks() -> None:
    images = Images("acme/tool", {"1.2.5": "2026-11-24T10:00:00.123456789Z"})
    assert overdue("ghcr.io/acme/tool:1.2.3", images) == (
        "ghcr.io/acme/tool:1.2.3: the patch release 1.2.5 has been out since about 2026-11-24, "
        "more than 28 days; move the pin to 1.2.5 or later and find out why no update was proposed"
    )
    assert images.paths() == [
        "manifests/1.2.4",
        "manifests/1.2.5",
        "manifests/1.2.6",
        "manifests/1.2.5",
        "manifests/1.2.5-from-linux-amd64",
        "blobs/1.2.5-from-config",
    ]
    assert [request.get_method() for request in images.requests] == ["HEAD"] * 3 + ["GET"] * 3
    accepts = [str(request.get_header("Accept")) for request in images.requests]
    assert accepts[3] == digest.ACCEPT and "image.manifest.v1+json" in accepts[4]


@pytest.mark.parametrize("built", ["2026-11-25T00:00:00Z", "2026-12-22T00:00:00Z"])
def test_a_patch_of_the_last_four_weeks_leaves_the_pin_alone(built: str) -> None:
    assert overdue("ghcr.io/acme/tool:1.2.3", Images("acme/tool", {"1.2.4": built})) is None


def test_a_pin_on_the_newest_patch_is_not_overdue() -> None:
    images = Images("acme/tool", {"1.2.3": "2025-01-01T00:00:00Z"})
    assert overdue("ghcr.io/acme/tool:1.2.3", images) is None
    assert images.paths() == ["manifests/1.2.4", "manifests/1.2.5", "manifests/1.2.6"]


def test_a_patch_published_only_on_the_next_alpine_is_found() -> None:
    built = {"9.2.1-alpine3.24": "2026-11-01", "9.2.2-alpine3.25": "2026-11-20"}
    found = overdue("valkey/valkey:9.2.1-alpine3.24", Images("valkey/valkey", built))
    assert found is not None and "the patch release 9.2.2-alpine3.25 has been out" in found
    assert "move the pin to 9.2.2-alpine3.25 or later" in found


def test_the_newest_patch_is_named_even_when_an_older_one_keeps_the_alpine() -> None:
    built = {"9.2.1-alpine3.24": "2026-11-01", "9.2.2-alpine3.25": "2026-12-09"}
    found = overdue("valkey/valkey:9.2.0-alpine3.24", Images("valkey/valkey", built))
    assert found is not None and "the patch release 9.2.1-alpine3.24 has been out" in found
    assert "move the pin to 9.2.2-alpine3.25 or later" in found


def test_the_pinned_alpine_is_named_when_the_newest_patch_has_it_too() -> None:
    built = {"9.2.1-alpine3.24": "2026-11-01", "9.2.1-alpine3.25": "2026-11-01"}
    found = overdue("valkey/valkey:9.2.0-alpine3.24", Images("valkey/valkey", built))
    assert found is not None and "move the pin to 9.2.1-alpine3.24 or later" in found


def test_a_later_patch_that_is_new_does_not_hide_an_older_one_that_is_late() -> None:
    built = {"1.2.4": "2026-12-20", "1.2.5": "2026-11-01"}
    found = overdue("ghcr.io/acme/tool:1.2.3", Images("acme/tool", built))
    assert found is not None and "the patch release 1.2.5 has been out" in found


def test_the_same_patch_on_a_newer_alpine_is_no_reason_to_move() -> None:
    built = {"18.7-alpine3.24": "2025-01-01", "18.7-alpine3.25": "2025-01-01"}
    images = Images("acme/tool", built)
    assert overdue("ghcr.io/acme/tool:18.7-alpine3.24", images) is None


@pytest.mark.parametrize(
    ("committed", "late"),
    [
        ("Tue, 24 Nov 2026 16:00:00 +0000", True),
        ("Tue, 24 Nov 2026 16:00:00 -0800", False),
        ("Sun, 27 Dec 2026 10:00:00 +0000", False),
    ],
)
def test_an_official_patch_is_as_old_as_the_commit_it_is_built_from(
    committed: str, late: bool
) -> None:
    built = {"1.38.0": "2026-05-13", "1.38.1": "2026-05-13", "1.38.2": "2026-12-22"}
    commits = {"1.38.1": committed, "1.38.2": "Mon, 21 Dec 2026 10:00:00 +0000"}
    images = Images("library/busybox", built, commits)
    found = overdue("busybox:1.38.0", images)
    assert (found is not None) is late
    assert found is None or "1.38.1 has been out since about 2026-11-24" in found
    asked = [r.full_url for r in images.requests if r.host == "github.com"]
    assert asked[0] == f"{SOURCES}/commit/of-1.38.1.patch"
    assert all("/commit/of-1.38.0" not in url for url in asked)


POSTGRES_18 = [
    ("2026-12-15", "FROM alpine:3.24\nENV PG_VERSION 18.7\nRUN fetch postgresql-18.7.tar.bz2\n"),
    ("2026-12-04", "FROM alpine:3.24\nENV PG_VERSION 18.7\n"),
    ("2026-11-12", "FROM alpine:3.24\nENV PG_VERSION 18.7\n"),
    ("2026-08-13", "FROM alpine:3.24\nENV PG_VERSION 18.6\n"),
    ("2026-07-06", "FROM alpine:3.24\nENV PG_VERSION 18.7\n"),
]


def official(history: Dockerfiles) -> Images:
    built = {"18.7-alpine3.24": "2026-12-16"}
    images = Images(
        "library/postgres", built, {"18.7-alpine3.24": "Tue, 15 Dec 2026 10:00:00 +0000"}
    )
    images.source = f"{SOURCES}.git#of-18.7-alpine3.24:18/alpine3.24"
    images.history = {"18/alpine3.24": history}
    return images


def test_an_official_patch_counts_from_its_release_when_its_dockerfile_changed_since() -> None:
    images = official(POSTGRES_18)
    found = overdue("postgres:18.6-alpine3.24", images)
    assert found is not None
    assert "18.7-alpine3.24 has been out since about 2026-11-12, more than 28 days" in found
    assert [r.full_url for r in images.requests if r.host == "github.com"] == [
        f"{SOURCES}/commits/of-18.7-alpine3.24/18/alpine3.24.atom",
        *(f"{SOURCES}/raw/{number:040x}/18/alpine3.24/Dockerfile" for number in range(4)),
    ]


def test_an_official_patch_released_in_the_last_four_weeks_leaves_the_pin_alone() -> None:
    assert overdue("postgres:18.6-alpine3.24", official([*POSTGRES_18[:2], POSTGRES_18[3]])) is None


def test_the_oldest_listed_commit_counts_when_all_of_them_have_the_version() -> None:
    found = overdue("postgres:18.6-alpine3.24", official(POSTGRES_18[:3]))
    assert found is not None and "since about 2026-11-12" in found


@pytest.mark.parametrize(
    "history", [None, [], [("2026-10-01", "FROM docker:29-cli\n"), ("2026-09-01", "ENV V 18.7\n")]]
)
def test_an_official_patch_its_dockerfile_does_not_name_is_as_old_as_its_commit(
    history: Dockerfiles | None,
) -> None:
    images = official(history or [])
    if history is None:
        images.history = {}
    images.committed = {"18.7-alpine3.24": "Thu, 12 Nov 2026 10:00:00 +0000"}
    found = overdue("postgres:18.6-alpine3.24", images)
    assert found is not None and "since about 2026-11-12" in found
    assert images.requests[-1].full_url == f"{SOURCES}/commit/of-18.7-alpine3.24.patch"


@pytest.mark.parametrize("status", [403, 429, 500, 503])
def test_a_busy_github_is_asked_for_the_history_again_instead_of_a_younger_date(
    status: int,
) -> None:
    images = official([])
    images.history = {}
    images.refusal = status
    with pytest.raises(digest.Unavailable, match=rf"alpine3\.24\.atom: GitHub answered {status}"):
        overdue("postgres:18.6-alpine3.24", images)


def test_a_dockerfile_github_refuses_does_not_make_the_release_younger() -> None:
    images = official(
        [("2026-12-22", "ENV PG_VERSION 18.7"), ("2026-11-12", "ENV PG_VERSION 18.7")]
    )
    pin = digest.parse("postgres:18.6-alpine3.24")

    def refusing(request: urllib.request.Request) -> Response:
        return (403, {}, b"") if "/raw/" in request.full_url else images(request)

    with pytest.raises(digest.Unavailable, match="/Dockerfile: GitHub answered 403"):
        digest.overdue(pin, TODAY, refusing)


@pytest.mark.parametrize(
    ("dockerfile", "tag", "named"),
    [
        ("ENV PG_VERSION 18.7", "18.7-alpine3.24", True),
        ("wget postgresql-18.7.tar.bz2", "18.7", True),
        ("wget v3.7.20/traefik_v3.7.20_linux.tar.gz", "v3.7.20", True),
        ("ENV PG_VERSION 18.70", "18.7", False),
        ("ENV PG_VERSION 18.7.1", "18.7", False),
        ("ENV PG_VERSION 118.7", "18.7", False),
        ("ENV PG_VERSION 3.18.7", "18.7", False),
        ("ENV PG_VERSION 18x7", "18.7", False),
    ],
)
def test_a_dockerfile_names_a_version_only_as_a_whole(
    dockerfile: str, tag: str, named: bool
) -> None:
    assert digest.names_version(dockerfile.encode(), tag) is named


def test_the_commit_of_an_image_that_is_not_official_is_not_asked_for() -> None:
    for name in ("acme/tool", "ghcr.io/library/tool"):
        images = Images(name.removeprefix("ghcr.io/"), {"1.2.4": "2026-12-16"})
        assert overdue(f"{name}:1.2.3", images) is None
        assert all(request.host != "github.com" for request in images.requests)


def test_an_official_patch_whose_commit_cannot_be_dated_is_reported() -> None:
    images = Images("library/busybox", {"1.38.1": "2026-12-22"})
    with pytest.raises(digest.DigestError, match=r"1\.38\.1: no release date in the image.*404"):
        overdue("busybox:1.38.0", images)
    images.refusal = 429
    with pytest.raises(digest.Unavailable, match="GitHub answered 429"):
        overdue("busybox:1.38.0", images)


@pytest.mark.parametrize(
    "source", ["https://evil.example/a/b.git", "https://github.com.evil.example/a/b", "a/b"]
)
def test_the_commit_is_looked_up_on_github_only(source: str) -> None:
    images = Images("library/busybox", {"1.38.1": "2026-12-22"})
    images.source = source
    with pytest.raises(digest.DigestError, match="is not a GitHub repository"):
        overdue("busybox:1.38.0", images)
    assert {request.host for request in images.requests} == {"registry-1.docker.io"}


def test_an_image_without_a_build_date_is_reported() -> None:
    with pytest.raises(digest.DigestError, match=r"tool:1\.2\.4: no release date in the image"):
        overdue("ghcr.io/acme/tool:1.2.3", Images("acme/tool", {"1.2.4": "soon"}))


def test_the_pull_token_is_not_sent_on_to_the_storage_a_registry_redirects_to() -> None:
    request = digest.ask(digest.parse("acme/tool:1.2.3"), "blobs/x", "GET", "*/*", "secret")
    assert request.unredirected_hdrs == {"Authorization": "Bearer secret"}
    assert "Authorization" not in request.headers


def test_main_overdue_fails_on_a_late_pin_and_passes_on_a_current_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    images = Images("acme/tool", {"1.2.4": "2026-11-01T00:00:00Z"})
    argv = ["--overdue", "ghcr.io/acme/tool:1.2.3", "ghcr.io/acme/tool:1.2.3"]
    assert digest.main(argv, images, no_sleep, TODAY) == 1
    assert capsys.readouterr().err.count("the patch release 1.2.4") == 1
    assert digest.main(["--overdue", "ghcr.io/acme/tool:1.2.4"], images, no_sleep, TODAY) == 0
    assert capsys.readouterr().err == ""


def test_main_overdue_fails_when_a_registry_does_not_answer(
    capsys: pytest.CaptureFixture[str],
) -> None:
    pauses: list[float] = []

    def busy(request: urllib.request.Request) -> Response:
        return 503, {}, b""

    argv = ["--overdue", "ghcr.io/acme/tool:1.2.3"]
    assert digest.main(argv, busy, pauses.append, TODAY) == 1
    assert "the registry answered 503" in capsys.readouterr().err
    assert pauses == [15, 30, 45]


def test_every_week_the_pins_of_the_templates_are_compared_with_later_patches() -> None:
    job = image_tags_workflow()["jobs"]["patches"]
    assert (
        job["if"] == "github.event_name == 'schedule' || github.event_name == 'workflow_dispatch'"
    )
    run = job["steps"][-1]["run"]
    assert "for file in src/ayeops/modules/*/compose.yaml.j2" in run
    assert 'python -I ci/image_digest.py --overdue "$@"' in run


FIXED_IN = {
    "grafana/grafana": ["13.2.9"],
    "valkey/valkey": ["9.2.2"],
    "postgres": ["18.7", "17.12", "16.16", "15.20", "14.25"],
}


def test_no_pin_is_older_than_the_security_release_of_its_line() -> None:
    def numbers(tag: str) -> list[int]:
        return [int(part) for part in tag.split("-")[0].split(".")]

    seen = set()
    for template in sorted((ROOT / "src" / "ayeops" / "modules").glob("*/compose.yaml.j2")):
        for text in digest.references_in(template.read_text(encoding="utf-8")):
            reference = digest.parse(text)
            for fixed in FIXED_IN.get(reference.name, []):
                if numbers(fixed)[0] == numbers(reference.tag)[0]:
                    assert numbers(reference.tag) >= numbers(fixed), (template.parent.name, text)
                    seen.add(fixed)
    assert seen == {fixed for versions in FIXED_IN.values() for fixed in versions}
