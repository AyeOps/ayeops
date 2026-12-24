#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from itertools import chain
from pathlib import Path
from typing import Any

DOCKER_HUB = "docker.io"
DOCKER_HUB_ALIASES = ("docker.io", "index.docker.io", "registry-1.docker.io")
DOCKER_HUB_API = "registry-1.docker.io"
INDEX_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
)
ACCEPT = ", ".join(INDEX_TYPES)
MANIFEST_TYPES = (
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
DIGEST = re.compile(r"^sha256:[a-f0-9]{64}$")
TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
NAME = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*$")
CHALLENGE_FIELD = re.compile(r'(\w+)="([^"]*)"')
IMAGE_LINE = re.compile(r"^(?P<lead>[ \t]*image:[ \t]*)(?P<ref>[^\s\"'{}$]+)[ \t]*$", re.M)
PATCHED = re.compile(r"^(?P<line>v?(?:\d+\.)+)(?P<patch>\d+)(?P<variant>(?:-[A-Za-z].*)?)$")
ALPINE = re.compile(r"^(?P<line>-(?:.+-)?alpine\d+\.)(?P<minor>\d+)$")
COMMIT_DATE = re.compile(rb"^Date: (.+)$", re.M)
GITHUB = re.compile(
    r"^(?P<repository>https://github\.com/[\w.-]+/[\w-]+)(?:\.git)?"
    r"(?:#(?:[^:]*:(?P<directory>[\w./-]+))?|$)"
)
FEED_COMMIT = re.compile(
    rb"<id>[^<]*Commit/(?P<commit>[0-9a-f]{40})</id>.*?<updated>(?P<day>\d{4}-\d\d-\d\d)T",
    re.S,
)
SOURCE = "org.opencontainers.image.source"
REVISION = "org.opencontainers.image.revision"
PATCHES_AHEAD = 3
ALPINES_AHEAD = 2
OVERDUE_DAYS = 28
TRIES = 4
TIMEOUT = 30
WORKERS = 8

Headers = Mapping[str, str]
Response = tuple[int, Headers, bytes]
Fetch = Callable[[urllib.request.Request], Response]
Sleep = Callable[[float], None]


class DigestError(Exception):
    pass


class Unavailable(DigestError):
    pass


class Missing(DigestError):
    pass


@dataclass(frozen=True)
class Reference:
    registry: str
    repository: str
    name: str
    tag: str
    digest: str | None

    @property
    def tagged(self) -> str:
        return f"{self.name}:{self.tag}"

    @property
    def api(self) -> str:
        return DOCKER_HUB_API if self.registry == DOCKER_HUB else self.registry

    def pinned(self, digest: str) -> str:
        return f"{self.tagged}@{digest}"


def is_registry(component: str) -> bool:
    return "." in component or ":" in component or component == "localhost"


def parse(reference: str) -> Reference:
    name, at, digest = reference.strip().partition("@")
    if at and not DIGEST.match(digest):
        raise DigestError(f"{reference}: the digest is not sha256 and 64 hex digits")
    head, _, last = name.rpartition("/")
    base, colon, tag = last.partition(":")
    if not colon or not TAG.match(tag):
        raise DigestError(f"{reference}: no tag; pin an exact version tag")
    path = f"{head}/{base}" if head else base
    first, slash, rest = path.partition("/")
    if slash and is_registry(first):
        registry, repository = first, rest
    else:
        registry, repository = DOCKER_HUB, path
    if registry in DOCKER_HUB_ALIASES:
        registry = DOCKER_HUB
        if "/" not in repository:
            repository = f"library/{repository}"
    if not NAME.match(repository):
        raise DigestError(f"{reference}: {repository!r} is not a repository name")
    return Reference(registry, repository, path, tag, digest or None)


def token_url(challenge: str, repository: str) -> str:
    scheme, _, params = challenge.strip().partition(" ")
    if scheme.lower() != "bearer":
        raise DigestError(f"the registry asks for {scheme or 'no'} authentication, not a token")
    fields = dict(CHALLENGE_FIELD.findall(params))
    realm = fields.get("realm", "")
    if not realm.startswith("https://"):
        raise DigestError(f"the token realm {realm!r} is not an https URL")
    query = {"scope": fields.get("scope") or f"repository:{repository}:pull"}
    if fields.get("service"):
        query = {"service": fields["service"], **query}
    return f"{realm}?{urllib.parse.urlencode(query)}"


def token_from(body: bytes) -> str:
    try:
        data = json.loads(body)
    except ValueError as error:
        raise DigestError("the token answer is not JSON") from error
    token = data.get("token") or data.get("access_token") if isinstance(data, dict) else None
    if not isinstance(token, str) or not token:
        raise DigestError("the token answer carries no token")
    return token


def lowered(headers: Iterable[tuple[str, str]]) -> dict[str, str]:
    return {key.lower(): value for key, value in headers}


def http_fetch(request: urllib.request.Request) -> Response:
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status, lowered(response.headers.items()), response.read()
    except urllib.error.HTTPError as error:
        return error.code, lowered(error.headers.items()), error.read()
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise Unavailable(f"{request.full_url}: {error}") from error


def failed(reference: Reference, status: int, what: str) -> DigestError:
    message = f"{reference.tagged}: the registry answered {status} to the {what}"
    if status == 429 or status >= 500:
        return Unavailable(message)
    return Missing(message) if status == 404 else DigestError(message)


def ask(
    reference: Reference, path: str, method: str, accept: str, token: str | None
) -> urllib.request.Request:
    url = f"https://{reference.api}/v2/{reference.repository}/{path}"
    request = urllib.request.Request(url, method=method, headers={"Accept": accept})
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    return request


def index_digest(reference: Reference, headers: Headers) -> str:
    media = headers.get("content-type", "").split(";", 1)[0].strip()
    if media not in INDEX_TYPES:
        raise DigestError(
            f"{reference.tagged}: {media or 'no media type'} is not a multi-arch index; "
            "the kit pins one digest for linux/amd64 and linux/arm64"
        )
    digest = headers.get("docker-content-digest", "")
    if not DIGEST.match(digest):
        raise DigestError(f"{reference.tagged}: the registry sent no sha256 digest")
    return digest


def answered(
    reference: Reference, path: str, method: str, accept: str, fetch: Fetch
) -> tuple[Headers, bytes]:
    status, headers, content = fetch(ask(reference, path, method, accept, None))
    if status == 401:
        url = token_url(headers.get("www-authenticate", ""), reference.repository)
        token_status, _, body = fetch(urllib.request.Request(url))
        if token_status != 200:
            raise failed(reference, token_status, "token request")
        token = token_from(body)
        status, headers, content = fetch(ask(reference, path, method, accept, token))
    if status != 200:
        raise failed(reference, status, f"{path.split('/', 1)[0].rstrip('s')} request")
    return headers, content


def resolve_once(reference: Reference, fetch: Fetch) -> str:
    headers, _ = answered(reference, f"manifests/{reference.tag}", "HEAD", ACCEPT, fetch)
    return index_digest(reference, headers)


def document(reference: Reference, path: str, accept: str, fetch: Fetch) -> dict[str, Any]:
    found: dict[str, Any] = json.loads(answered(reference, path, "GET", accept, fetch)[1])
    return found


def amd64_image(reference: Reference, fetch: Fetch) -> dict[str, Any]:
    index = document(reference, f"manifests/{reference.tag}", ACCEPT, fetch)
    entry: dict[str, Any]
    [entry] = [
        entry
        for entry in index["manifests"]
        if (entry["platform"]["os"], entry["platform"]["architecture"]) == ("linux", "amd64")
    ]
    return entry


def built_on(reference: Reference, image: Mapping[str, Any], fetch: Fetch) -> date:
    accept = ", ".join(MANIFEST_TYPES)
    manifest = document(reference, f"manifests/{image['digest']}", accept, fetch)
    config = document(reference, f"blobs/{manifest['config']['digest']}", "*/*", fetch)
    return date.fromisoformat(config["created"][:10])


def from_github(url: str, fetch: Fetch) -> tuple[int, bytes]:
    status, _, content = fetch(urllib.request.Request(url))
    if status in (403, 429) or status >= 500:
        raise Unavailable(f"{url}: GitHub answered {status}")
    return status, content


def names_version(dockerfile: bytes, tag: str) -> bool:
    version = tag.removeprefix("v").partition("-")[0]
    pattern = rf"(?<![\d.]){re.escape(version)}(?!\.?\d)"
    return re.search(pattern, dockerfile.decode("utf-8", "replace")) is not None


def introduced_on(
    repository: str, directory: str, revision: str, tag: str, fetch: Fetch
) -> date | None:
    path = urllib.parse.quote(directory)
    _, feed = from_github(f"{repository}/commits/{revision}/{path}.atom", fetch)
    since = None
    for match in FEED_COMMIT.finditer(feed):
        commit, day = match["commit"].decode("ascii"), match["day"].decode("ascii")
        url = f"{repository}/raw/{commit}/{path}/Dockerfile"
        status, dockerfile = from_github(url, fetch)
        if status != 200 or not names_version(dockerfile, tag):
            break
        since = date.fromisoformat(day)
    return since


def committed_on(tag: str, image: Mapping[str, Any], fetch: Fetch) -> date:
    source, revision = image["annotations"][SOURCE], image["annotations"][REVISION]
    match = GITHUB.match(source)
    if match is None:
        raise ValueError(f"{source} is not a GitHub repository")
    repository, commit = match["repository"], urllib.parse.quote(revision, safe="")
    if match["directory"]:
        introduced = introduced_on(repository, match["directory"], commit, tag, fetch)
        if introduced is not None:
            return introduced
    url = f"{repository}/commit/{commit}.patch"
    status, patch = from_github(url, fetch)
    found = COMMIT_DATE.search(patch)
    if status != 200 or found is None:
        raise ValueError(f"{url} answered {status} and no commit date")
    return parsedate_to_datetime(found.group(1).decode("ascii")).astimezone(UTC).date()


def is_official(reference: Reference) -> bool:
    return reference.registry == DOCKER_HUB and reference.repository.startswith("library/")


def out_since(reference: Reference, fetch: Fetch) -> date:
    try:
        image = amd64_image(reference, fetch)
        if is_official(reference):
            return committed_on(reference.tag, image, fetch)
        return built_on(reference, image, fetch)
    except (ValueError, KeyError, TypeError) as error:
        raise DigestError(f"{reference.tagged}: no release date in the image: {error!r}") from error


def variants(variant: str) -> list[str]:
    match = ALPINE.match(variant)
    if match is None:
        return [variant]
    line, minor = match["line"], int(match["minor"])
    return [f"{line}{n}" for n in range(minor, minor + ALPINES_AHEAD + 1)]


def later_patches(reference: Reference) -> list[list[Reference]]:
    match = PATCHED.match(reference.tag)
    if match is None:
        return []
    line, patch, variant = match.group("line", "patch", "variant")
    ahead = range(int(patch) + 1, int(patch) + PATCHES_AHEAD + 1)
    return [
        [replace(reference, tag=f"{line}{n}{other}", digest=None) for other in variants(variant)]
        for n in ahead
    ]


def published(reference: Reference, fetch: Fetch) -> bool:
    try:
        resolve_once(reference, fetch)
    except Missing:
        return False
    return True


def overdue(reference: Reference, today: date, fetch: Fetch) -> str | None:
    patches = [
        [later for later in patch if published(later, fetch)] for patch in later_patches(reference)
    ]
    found = [patch for patch in patches if patch]
    for later in chain.from_iterable(found):
        since = out_since(later, fetch)
        if (today - since).days > OVERDUE_DAYS:
            return (
                f"{reference.tagged}: the patch release {later.tag} has been out since about "
                f"{since}, more than {OVERDUE_DAYS} days; move the pin to {found[-1][0].tag} or "
                "later and find out why no update was proposed"
            )
    return None


def patiently[T](action: Callable[[], T], sleep: Sleep, tries: int = TRIES) -> T:
    for attempt in range(1, tries + 1):
        try:
            return action()
        except Unavailable as error:
            if attempt == tries:
                raise
            print(f"{error}, attempt {attempt}", file=sys.stderr)
            sleep(attempt * 15)
    raise AssertionError("unreachable")


def resolve(
    reference: Reference, fetch: Fetch = http_fetch, sleep: Sleep = time.sleep, tries: int = TRIES
) -> str:
    return patiently(lambda: resolve_once(reference, fetch), sleep, tries)


def check(reference: Reference, current: str) -> str | None:
    if reference.digest is None:
        return f"{reference.tagged}: not pinned by digest; pin it as {reference.pinned(current)}"
    if reference.digest != current:
        return (
            f"{reference.tagged}: the tag now points to {current}, the pin says "
            f"{reference.digest}; the tag was pushed again, find out why before you pin it"
        )
    return None


def references_in(text: str) -> list[str]:
    return [match.group("ref") for match in IMAGE_LINE.finditer(text)]


def repinned(text: str, digests: Mapping[str, str]) -> str:
    def swap(match: re.Match[str]) -> str:
        reference = parse(match.group("ref"))
        return f"{match.group('lead')}{reference.pinned(digests[reference.tagged])}"

    return IMAGE_LINE.sub(swap, text)


def resolve_all(
    references: Iterable[Reference], fetch: Fetch = http_fetch, sleep: Sleep = time.sleep
) -> dict[str, str | DigestError]:
    unique = {reference.tagged: reference for reference in references}

    def one(reference: Reference) -> str | DigestError:
        try:
            return resolve(reference, fetch, sleep)
        except DigestError as error:
            return error

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        results = list(pool.map(one, unique.values()))
    return dict(zip(unique, results, strict=True))


def overdue_all(
    references: Iterable[Reference], today: date, fetch: Fetch, sleep: Sleep
) -> list[str]:
    def one(reference: Reference) -> str | None:
        try:
            return patiently(lambda: overdue(reference, today, fetch), sleep)
        except DigestError as error:
            return str(error)

    unique = {reference.tagged: reference for reference in references}
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        return [problem for problem in pool.map(one, unique.values()) if problem]


def listed_reference(reference: Reference) -> str:
    return reference.pinned(reference.digest) if reference.digest else reference.tagged


def parsed(texts: Iterable[str]) -> tuple[list[Reference], list[str]]:
    references: list[Reference] = []
    problems: list[str] = []
    for text in texts:
        try:
            references.append(parse(text))
        except DigestError as error:
            problems.append(str(error))
    return references, problems


def run(args: argparse.Namespace, fetch: Fetch, sleep: Sleep, today: date) -> int:
    texts = {Path(path): Path(path).read_text(encoding="utf-8") for path in args.file}
    found = [reference for text in texts.values() for reference in references_in(text)]
    references, problems = parsed([*args.references, *found])
    if args.list:
        for listed in sorted({listed_reference(reference) for reference in references}):
            print(listed)
        for problem in dict.fromkeys(problems):
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    if args.overdue:
        problems += overdue_all(references, today, fetch, sleep)
        for problem in dict.fromkeys(problems):
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    results = resolve_all(references, fetch, sleep)
    digests = {tagged: value for tagged, value in results.items() if isinstance(value, str)}
    problems += [str(value) for value in results.values() if isinstance(value, DigestError)]
    if args.check:
        for reference in references:
            if reference.tagged in digests:
                problem = check(reference, digests[reference.tagged])
                if problem:
                    problems.append(problem)
    elif args.write:
        if not problems:
            for path, text in texts.items():
                updated = repinned(text, digests)
                if updated != text:
                    path.write_text(updated, encoding="utf-8", newline="\n")
                    print(f"pinned {path}")
    else:
        for tagged, digest in digests.items():
            print(f"{tagged}@{digest}")
    for problem in dict.fromkeys(problems):
        print(problem, file=sys.stderr)
    return 1 if problems else 0


def arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Print the multi-arch index digest of image references, check pins, repin files, "
            "list the pins, find the pins a patch release left behind"
        )
    )
    parser.add_argument("references", nargs="*", help="name:tag or name:tag@sha256:digest")
    parser.add_argument(
        "--file",
        action="append",
        default=[],
        metavar="FILE",
        help="also take the reference of every image: line of FILE",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="fail when a reference has no digest or its tag now points to another digest",
    )
    mode.add_argument(
        "--write",
        action="store_true",
        help="rewrite every image: line of each --file to name:tag@digest of its tag",
    )
    mode.add_argument(
        "--list",
        action="store_true",
        help="print each distinct reference once, sorted, without asking a registry",
    )
    mode.add_argument(
        "--overdue",
        action="store_true",
        help=f"fail when a later patch release has been out for more than {OVERDUE_DAYS} days",
    )
    args = parser.parse_args(argv)
    if args.write and not args.file:
        parser.error("--write needs at least one --file")
    if not args.references and not args.file:
        parser.error("name at least one reference or --file FILE")
    return args


def main(
    argv: Sequence[str] | None = None,
    fetch: Fetch = http_fetch,
    sleep: Sleep = time.sleep,
    today: date | None = None,
) -> int:
    return run(arguments(argv), fetch, sleep, today or datetime.now(UTC).date())


if __name__ == "__main__":
    sys.exit(main())
