from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

PROVIDER = "sops"
DIRECTORY = "secrets"
SUFFIX = ".env"
BINARY = "sops"
METADATA = "sops_"
SEALS = ("sops_mac", "sops_version")
CIPHERTEXT = re.compile(r"^ENC\[[A-Za-z0-9_]+,.*\]$")
KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
REQUIRED = re.compile(r"\$\{([A-Z][A-Z0-9_]*):?\?")
REFERENCE = re.compile(r"\$\{([A-Z][A-Z0-9_]*)")
COMPOSE_OWN = "COMPOSE_"
DOTENV = ("--input-type", "dotenv", "--output-type", "dotenv")
MIN_VERSION = (3, 9)
TIMEOUT = 60
TIMED_OUT = 124
NOT_FOUND = 127
NO_KEY = 128
MAC_MISMATCH = 51
GEN_FIXES = frozenset({"secrets-sops-file", "secrets-sops-keys"})
INFISICAL_ONLY = ("url", "google_login", "backup_hour", "backup_keep_days", "expose")


class SopsError(Exception):
    pass


@dataclass(frozen=True)
class Done:
    code: int
    out: str = ""
    err: str = ""


Runner = Callable[[list[str], bytes | None, Path], Done]


def sops_runner(argv: list[str], stdin: bytes | None, cwd: Path) -> Done:
    found = shutil.which(argv[0])
    if found is None:
        return Done(NOT_FOUND, "", f"{argv[0]} is not on PATH")
    try:
        done = subprocess.run(
            [found, *argv[1:]],
            input=stdin or b"",
            capture_output=True,
            cwd=cwd,
            timeout=TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return Done(TIMED_OUT, "", f"{argv[0]} timed out after {TIMEOUT}s")
    except OSError as error:
        return Done(NOT_FOUND, "", f"{argv[0]}: {error}")
    return Done(
        done.returncode,
        done.stdout.decode("utf-8", "replace"),
        done.stderr.decode("utf-8", "replace"),
    )


def host_file(base_dir: Path, host: str) -> Path:
    return base_dir / DIRECTORY / f"{host}{SUFFIX}"


def shown(host: str) -> str:
    return f"{DIRECTORY}/{host}{SUFFIX}"


def uses_sops(settings: Mapping[str, object] | None) -> bool:
    return isinstance(settings, Mapping) and settings.get("provider") == PROVIDER


def split_line(line: str, number: int) -> tuple[str, str] | None:
    if not line or line.startswith("#"):
        return None
    key, sign, value = line.partition("=")
    if not sign:
        raise SopsError(f"line {number} is not KEY=value")
    return key, value


def pairs(text: str) -> list[tuple[str, str]]:
    found = []
    for number, line in enumerate(text.replace("\r\n", "\n").split("\n"), start=1):
        pair = split_line(line, number)
        if pair is not None:
            found.append(pair)
    return found


def file_problems(text: str) -> list[str]:
    try:
        found = pairs(text)
    except SopsError as error:
        return [str(error)]
    present = {key for key, _ in found}
    problems = [f"no {seal}, not encrypted by sops" for seal in SEALS if seal not in present]
    for key, value in found:
        if key.startswith(METADATA):
            continue
        if not KEY.match(key):
            problems.append(f"{key!r} is not a variable name")
        elif not CIPHERTEXT.match(value):
            problems.append(f"the value of {key} is not encrypted")
    return problems


def encrypted_keys(text: str) -> list[str]:
    problems = file_problems(text)
    if problems:
        raise SopsError("; ".join(problems))
    return sorted({key for key, _ in pairs(text) if not key.startswith(METADATA)})


def parse_plain(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for key, value in pairs(text):
        if key.startswith(METADATA):
            raise SopsError(f"{key} is sops metadata, the file did not decrypt")
        values[key] = value.replace("\\n", "\n")
    return values


def plain_text(values: Mapping[str, str]) -> str:
    lines = []
    for key in sorted(values):
        value = values[key]
        if not KEY.match(key) or key.startswith(METADATA):
            raise SopsError(f"{key!r} is not a variable name sops keeps")
        if "\n" in value or "\r" in value or "\\n" in value:
            raise SopsError(f"{key}: a line break or \\n in the value does not survive sops dotenv")
        lines.append(f"{key}={value}\n")
    return "".join(lines)


def decrypt_argv(path: Path) -> list[str]:
    return [BINARY, "decrypt", *DOTENV, str(path)]


def encrypt_argv(path: Path) -> list[str]:
    return [BINARY, "encrypt", *DOTENV, "--filename-override", str(path)]


def failure(action: str, path: Path, done: Done) -> str:
    where = path.as_posix()
    if done.code == NO_KEY:
        return (
            f"sops {action} {where}: no age key of this machine opens it; put the key into"
            " SOPS_AGE_KEY_FILE or ~/.config/sops/age/keys.txt"
        )
    if done.code == MAC_MISMATCH:
        return f"sops {action} {where}: the MAC does not match, the file was changed without sops"
    lines = [line.strip() for line in done.err.splitlines() if line.strip()]
    return f"sops {action} {where}: {lines[-1] if lines else f'exit {done.code}'}"


def version_of(text: str) -> tuple[int, ...] | None:
    found = re.search(r"(?<![0-9.])([0-9]+)\.([0-9]+)(?:\.([0-9]+))?", text)
    if found is None:
        return None
    return tuple(int(part) for part in found.groups() if part is not None)


def key_problems(
    present: Iterable[str], compose: str, file: str, logins: Iterable[str] = ()
) -> tuple[list[str], list[str]]:
    keys = set(present)
    pulls = set(logins)
    needed = set(REQUIRED.findall(compose))
    required = sorted(needed - keys)
    referenced = set(REFERENCE.findall(compose)) | pulls
    unused = sorted(key for key in keys - referenced if not key.startswith(COMPOSE_OWN))
    missing = [
        f"{key} is required by the compose project and missing in {file}" for key in required
    ]
    missing += [
        f"{key} is a registry credential aye deploy logs in with and missing in {file}"
        for key in sorted(pulls - keys - needed)
    ]
    idle = [f"{key} in {file} is referenced by no rendered file" for key in unused]
    return missing, idle


def provider_problems(overrides: Mapping[str, object]) -> list[str]:
    if not uses_sops(overrides):
        return []
    return [
        f"{setting} belongs to the Infisical provider; sops renders no service, drop it"
        for setting in INFISICAL_ONLY
        if setting in overrides
    ]
