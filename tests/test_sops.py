from __future__ import annotations

import copy
import getpass
import os
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml

from ayeops import secrets, sopsfile
from ayeops.cli import main
from ayeops.manifest import Manifest
from ayeops.registry import load_modules
from ayeops.rules import check_manifest, check_warnings
from ayeops.secrets import FolderMissing, Scope, SecretsError, Sops
from ayeops.sopsfile import Done, SopsError
from tests.conftest import ROOT

QUICKSTART = ROOT / "examples" / "quickstart.yaml"
DAY = date(2026, 12, 9)
USER = "AYE_GRAFANA_ADMIN_USER"
PASSWORD = "AYE_GRAFANA_ADMIN_PASSWORD"
VALUE = "s3cret-value-never-on-disk"
CIPHER = re.compile(r"^ENC\[AES256_GCM,data:([0-9a-f]*),iv:aXY=,tag:dGFn,type:str\]$")
TRAILER = [
    "sops_age__list_0__map_recipient=age1host",
    "sops_lastmodified=2026-12-09T00:00:00Z",
    "sops_mac=ENC[AES256_GCM,data:bWFj,iv:aXY=,tag:dGFn,type:str]",
    "sops_version=3.13.3",
]


def sealed(value: str) -> str:
    return f"ENC[AES256_GCM,data:{value.encode().hex()},iv:aXY=,tag:dGFn,type:str]"


def encrypted(values: dict[str, str]) -> str:
    lines = [f"{key}={sealed(value)}" for key, value in values.items()]
    return "\n".join([*lines, *TRAILER]) + "\n"


class FakeSops:
    def __init__(self, code: int = 0, err: str = "", out: str | None = None) -> None:
        self.code = code
        self.err = err
        self.out = out
        self.calls: list[tuple[list[str], bytes | None, Path]] = []

    def __call__(self, argv: list[str], stdin: bytes | None, cwd: Path) -> Done:
        self.calls.append((argv, stdin, cwd))
        if self.code:
            return Done(self.code, "", self.err)
        if self.out is not None:
            return Done(0, self.out)
        if argv[1] == "encrypt":
            assert stdin is not None
            return Done(0, encrypted(dict(sopsfile.pairs(stdin.decode()))))
        text = Path(argv[-1]).read_text(encoding="utf-8")
        plain = [
            f"{key}={bytes.fromhex(match.group(1)).decode()}"
            for key, value in sopsfile.pairs(text)
            if not key.startswith("sops_") and (match := CIPHER.match(value))
        ]
        return Done(0, "".join(f"{line}\n" for line in plain))


def quickstart(**secrets_settings: Any) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(QUICKSTART.read_text(encoding="utf-8"))
    data["hosts"]["local"]["modules"]["secrets"] = {"provider": "sops", **secrets_settings}
    return data


def write_manifest(base: Path, data: dict[str, Any]) -> Path:
    path = base / "ayeops.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def rules_of(base: Path, data: dict[str, Any]) -> list[tuple[str, str, str]]:
    found = check_manifest(Manifest(copy.deepcopy(data), base), load_modules(), DAY)
    return [(finding.rule, finding.path, finding.message) for finding in found]


def warnings_of(base: Path, data: dict[str, Any]) -> list[tuple[str, str, str]]:
    found = check_warnings(Manifest(copy.deepcopy(data), base), DAY, load_modules())
    return [(finding.rule, finding.path, finding.message) for finding in found]


def host_secrets(base: Path, values: dict[str, str] | None = None, text: str | None = None) -> Path:
    path = base / "secrets" / "local.env"
    path.parent.mkdir(exist_ok=True)
    body = encrypted(values or {}) if text is None else text
    path.write_bytes(body.encode())
    return path


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeSops:
    runner = FakeSops()
    monkeypatch.setitem(secrets.PROVIDERS, "sops", lambda url: Sops(runner))
    return runner


def test_the_host_file_lives_under_secrets_next_to_the_manifest(tmp_path: Path) -> None:
    assert sopsfile.host_file(tmp_path, "edge") == tmp_path / "secrets" / "edge.env"
    assert sopsfile.shown("edge") == "secrets/edge.env"


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({"provider": "sops"}, True),
        ({"provider": "infisical"}, False),
        ({}, False),
        (None, False),
        ("sops", False),
    ],
)
def test_uses_sops_only_for_a_mapping_naming_the_provider(settings: Any, expected: bool) -> None:
    assert sopsfile.uses_sops(settings) is expected


def test_split_line_skips_blank_and_comment_lines_and_splits_at_the_first_equals() -> None:
    assert sopsfile.split_line("", 1) is None
    assert sopsfile.split_line("#ENC[comment]", 1) is None
    assert sopsfile.split_line("A=b=c", 1) == ("A", "b=c")
    assert sopsfile.split_line("A=", 1) == ("A", "")
    with pytest.raises(SopsError, match=r"^line 7 is not KEY=value$"):
        sopsfile.split_line("no equals", 7)


def test_pairs_counts_lines_from_one_and_drops_carriage_returns() -> None:
    assert sopsfile.pairs("A=1\r\n\r\n#x\r\nB=2\r\n") == [("A", "1"), ("B", "2")]
    with pytest.raises(SopsError, match=r"^line 2 is not KEY=value$"):
        sopsfile.pairs("A=1\nbroken\n")


def test_a_sops_dotenv_file_has_no_problem_and_lists_its_keys_without_metadata() -> None:
    text = encrypted({"B": "2", "A": "1"})
    assert sopsfile.file_problems(text) == []
    assert sopsfile.encrypted_keys(text) == ["A", "B"]
    assert sopsfile.encrypted_keys("\n".join(TRAILER)) == []


def test_file_problems_name_a_missing_seal_a_plaintext_value_and_a_bad_name() -> None:
    assert sopsfile.file_problems("A=plain\n") == [
        "no sops_mac, not encrypted by sops",
        "no sops_version, not encrypted by sops",
        "the value of A is not encrypted",
    ]
    only_version = "sops_version=3.13.3\n"
    assert sopsfile.file_problems(only_version) == ["no sops_mac, not encrypted by sops"]
    only_mac = f"sops_mac={sealed('m')}\n"
    assert sopsfile.file_problems(only_mac) == ["no sops_version, not encrypted by sops"]
    sealed_text = "\n".join(TRAILER)
    assert sopsfile.file_problems(f"export A={sealed('1')}\n{sealed_text}") == [
        "'export A' is not a variable name"
    ]
    assert sopsfile.file_problems(f"A=ENC[]\nB={sealed('2')}x\n{sealed_text}") == [
        "the value of A is not encrypted",
        "the value of B is not encrypted",
    ]
    assert sopsfile.file_problems("A=1\nbroken\n") == ["line 2 is not KEY=value"]
    after = f"{sealed_text}\nA=plain\n"
    assert sopsfile.file_problems(after) == ["the value of A is not encrypted"]


def test_encrypted_keys_raises_every_problem_at_once() -> None:
    with pytest.raises(SopsError) as raised:
        sopsfile.encrypted_keys(f"A=plain\nsops_mac={sealed('m')}\n")
    assert str(raised.value) == (
        "no sops_version, not encrypted by sops; the value of A is not encrypted"
    )


def test_parse_plain_reads_sops_output_and_unescapes_line_breaks() -> None:
    assert sopsfile.parse_plain("B=x\\ny\n#c\n\nA=a b 'c'\n") == {"A": "a b 'c'", "B": "x\ny"}
    with pytest.raises(SopsError, match=r"^sops_mac is sops metadata, the file did not decrypt$"):
        sopsfile.parse_plain("A=1\nsops_mac=x\n")


def test_plain_text_is_sorted_raw_dotenv() -> None:
    assert sopsfile.plain_text({"B": "two words", "A": "a'b\"c#d"}) == ("A=a'b\"c#d\nB=two words\n")
    assert sopsfile.plain_text({}) == ""


@pytest.mark.parametrize("key", ["1A", "A-B", "", "sops_mac", "sops_X"])
def test_plain_text_refuses_names_sops_would_not_keep(key: str) -> None:
    with pytest.raises(SopsError) as raised:
        sopsfile.plain_text({"A": "1", key: "v"})
    assert str(raised.value) == f"{key!r} is not a variable name sops keeps"


@pytest.mark.parametrize("value", ["a\nb", "a\rb", "a\\nb", "\n"])
def test_plain_text_refuses_values_the_dotenv_store_cannot_carry(value: str) -> None:
    with pytest.raises(SopsError) as raised:
        sopsfile.plain_text({"A": "1", "K": value})
    assert str(raised.value) == "K: a line break or \\n in the value does not survive sops dotenv"


def test_the_sops_command_lines_use_dotenv_both_ways(tmp_path: Path) -> None:
    path = tmp_path / "secrets" / "edge.env"
    assert sopsfile.decrypt_argv(path) == [
        "sops",
        "decrypt",
        "--input-type",
        "dotenv",
        "--output-type",
        "dotenv",
        str(path),
    ]
    assert sopsfile.encrypt_argv(path) == [
        "sops",
        "encrypt",
        "--input-type",
        "dotenv",
        "--output-type",
        "dotenv",
        "--filename-override",
        str(path),
    ]


def test_failure_explains_a_missing_key_and_a_broken_mac_and_quotes_sops_otherwise() -> None:
    path = Path("secrets/edge.env")
    assert sopsfile.failure("decrypt", path, Done(128, "", "Failed to get the data key")) == (
        "sops decrypt secrets/edge.env: no age key of this machine opens it; put the key into"
        " SOPS_AGE_KEY_FILE or ~/.config/sops/age/keys.txt"
    )
    assert sopsfile.failure("decrypt", path, Done(51)) == (
        "sops decrypt secrets/edge.env: the MAC does not match, the file was changed without sops"
    )
    noisy = Done(1, "", "first line\n  error loading config: no matching creation rules  \n\n")
    assert sopsfile.failure("encrypt", path, noisy) == (
        "sops encrypt secrets/edge.env: error loading config: no matching creation rules"
    )
    assert sopsfile.failure("encrypt", path, Done(3, "", " \n")) == (
        "sops encrypt secrets/edge.env: exit 3"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("sops 3.13.3 (latest)", (3, 13, 3)),
        ("sops 3.9", (3, 9)),
        ("3.8.1", (3, 8, 1)),
        ("v10.2.0", (10, 2, 0)),
        ("sops", None),
        ("", None),
    ],
)
def test_version_of_reads_the_first_dotted_number(
    text: str, expected: tuple[int, ...] | None
) -> None:
    assert sopsfile.version_of(text) == expected


def test_key_problems_name_required_keys_the_file_lacks_and_keys_nothing_reads() -> None:
    compose = (
        'a: "${AYE_A:?set AYE_A}"\nb: "${AYE_B?set}"\nc: "${AYE_C:-}"\nd: "${AYE_D}"\n'
        'e: "${AYE_A:?again}"\n'
    )
    missing, unused = sopsfile.key_problems(
        ["AYE_C", "AYE_OLD", "COMPOSE_PROFILES", "AYE_D", "AAA"], compose, "secrets/x.env"
    )
    assert missing == [
        "AYE_A is required by the compose project and missing in secrets/x.env",
        "AYE_B is required by the compose project and missing in secrets/x.env",
    ]
    assert unused == [
        "AAA in secrets/x.env is referenced by no rendered file",
        "AYE_OLD in secrets/x.env is referenced by no rendered file",
    ]
    assert sopsfile.key_problems(["AYE_A", "AYE_B"], compose, "f") == ([], [])


def test_key_problems_count_registry_credentials_as_required_and_read() -> None:
    compose = 'a: "${AYE_A:?set AYE_A}"\nb: "${AYE_B:-}"\n'
    logins = ["AYE_REGISTRY_U", "AYE_REGISTRY_T"]
    missing, unused = sopsfile.key_problems(["AYE_A", "AYE_REGISTRY_U"], compose, "f", logins)
    assert missing == [
        "AYE_REGISTRY_T is a registry credential aye deploy logs in with and missing in f"
    ]
    assert unused == []
    assert sopsfile.key_problems(["AYE_REGISTRY_U", "AYE_REGISTRY_T"], compose, "f") == (
        ["AYE_A is required by the compose project and missing in f"],
        [
            "AYE_REGISTRY_T in f is referenced by no rendered file",
            "AYE_REGISTRY_U in f is referenced by no rendered file",
        ],
    )
    assert sopsfile.key_problems([], compose, "f", ["AYE_A", "AYE_B"]) == (
        [
            "AYE_A is required by the compose project and missing in f",
            "AYE_B is a registry credential aye deploy logs in with and missing in f",
        ],
        [],
    )


def test_provider_problems_refuse_infisical_settings_only_with_sops() -> None:
    assert sopsfile.provider_problems({"url": "https://s.example", "expose": [8090]}) == []
    assert sopsfile.provider_problems({"provider": "sops"}) == []
    assert sopsfile.provider_problems(
        {"provider": "sops", "expose": [], "url": "https://s.example", "backup_hour": 3}
    ) == [
        "url belongs to the Infisical provider; sops renders no service, drop it",
        "backup_hour belongs to the Infisical provider; sops renders no service, drop it",
        "expose belongs to the Infisical provider; sops renders no service, drop it",
    ]
    assert len(sopsfile.provider_problems({"provider": "sops", "google_login": False})) == 1
    assert len(sopsfile.provider_problems({"provider": "sops", "backup_keep_days": 9})) == 1


def python_sops(monkeypatch: pytest.MonkeyPatch) -> None:
    def which(name: str) -> str | None:
        return sys.executable if name == "sops" else None

    monkeypatch.setattr(shutil, "which", which)


def test_the_runner_feeds_stdin_and_runs_in_the_given_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_sops(monkeypatch)
    code = (
        "import os,sys; d=sys.stdin.buffer.read();"
        " sys.stdout.write(os.getcwd()+'|'+d.decode()); sys.stderr.write('err'); sys.exit(3)"
    )
    done = sopsfile.sops_runner(["sops", "-c", code], b"plain", tmp_path)
    assert done.code == 3
    out, _, fed = done.out.partition("|")
    assert Path(out).resolve() == tmp_path.resolve()
    assert fed == "plain"
    assert done.err == "err"
    empty = sopsfile.sops_runner(["sops", "-c", code], None, tmp_path)
    assert empty.out.endswith("|")


def test_the_runner_replaces_bytes_that_are_not_utf8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_sops(monkeypatch)
    code = "import sys; sys.stdout.buffer.write(b'a\\xff'); sys.stderr.buffer.write(b'\\xfeb')"
    done = sopsfile.sops_runner(["sops", "-c", code], None, tmp_path)
    assert (done.code, done.out, done.err) == (0, "a�", "�b")


def test_the_runner_reports_a_missing_binary_and_one_that_does_not_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert sopsfile.sops_runner(["sops", "decrypt"], None, tmp_path) == Done(
        127, "", "sops is not on PATH"
    )
    gone = tmp_path / "gone"
    monkeypatch.setattr(shutil, "which", lambda name: str(gone))
    done = sopsfile.sops_runner(["sops", "decrypt"], None, tmp_path)
    with pytest.raises(OSError) as raised:
        subprocess.run([str(gone), "decrypt"], cwd=tmp_path, check=False)
    assert done == Done(127, "", f"sops: {raised.value}")


def test_the_runner_kills_sops_after_its_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    python_sops(monkeypatch)
    monkeypatch.setattr(sopsfile, "TIMEOUT", 0.5)
    done = sopsfile.sops_runner(["sops", "-c", "import time; time.sleep(20)"], None, tmp_path)
    assert done == Done(124, "", "sops timed out after 0.5s")


def test_the_provider_lists_keys_without_decrypting(tmp_path: Path) -> None:
    runner = FakeSops()
    path = host_secrets(tmp_path, {USER: "u", PASSWORD: "p"})
    scope = Scope("", "", path.as_posix())
    assert Sops(runner).keys(scope) == {USER, PASSWORD}
    assert runner.calls == []
    with pytest.raises(FolderMissing, match="does not exist"):
        Sops(runner).keys(Scope("", "", (tmp_path / "none.env").as_posix()))
    host_secrets(tmp_path, text=f"{USER}=plain\n")
    with pytest.raises(SopsError, match="not encrypted"):
        Sops(runner).keys(scope)


def test_the_provider_decrypts_into_memory_with_its_directory_as_cwd(tmp_path: Path) -> None:
    runner = FakeSops()
    path = host_secrets(tmp_path, {USER: "u", PASSWORD: VALUE})
    assert Sops(runner).read(Scope("", "", path.as_posix())) == {USER: "u", PASSWORD: VALUE}
    argv, stdin, cwd = runner.calls[0]
    assert argv == sopsfile.decrypt_argv(path.resolve())
    assert (stdin, cwd) == (None, path.resolve().parent)


def test_a_failed_decrypt_names_the_file_and_the_cause(tmp_path: Path) -> None:
    path = host_secrets(tmp_path, {USER: "u"})
    with pytest.raises(SecretsError, match="no age key of this machine opens it"):
        Sops(FakeSops(code=128)).read(Scope("", "", path.as_posix()))


def test_creating_merges_with_the_decrypted_file_and_writes_only_ciphertext(
    tmp_path: Path,
) -> None:
    runner = FakeSops()
    path = host_secrets(tmp_path, {USER: "u"})
    Sops(runner).create(Scope("", "", path.as_posix()), {PASSWORD: VALUE})
    text = path.read_text(encoding="utf-8")
    assert VALUE not in text
    assert sopsfile.encrypted_keys(text) == [PASSWORD, USER]
    argv, stdin, cwd = runner.calls[-1]
    assert argv == sopsfile.encrypt_argv(path.resolve())
    assert stdin == f"{PASSWORD}={VALUE}\n{USER}=u\n".encode()
    assert cwd == path.resolve().parent
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


def test_updating_replaces_one_key(tmp_path: Path) -> None:
    runner = FakeSops()
    path = host_secrets(tmp_path, {USER: "u", PASSWORD: "old"})
    Sops(runner).update(Scope("", "", path.as_posix()), PASSWORD, "new")
    assert Sops(runner).read(Scope("", "", path.as_posix())) == {USER: "u", PASSWORD: "new"}


def test_output_that_is_not_the_encrypted_keys_is_never_written(tmp_path: Path) -> None:
    path = tmp_path / "local.env"
    for out in (f"{USER}={VALUE}\n", encrypted({"OTHER": "x"})):
        with pytest.raises((SecretsError, SopsError)):
            Sops(FakeSops(out=out))._write(path, {USER: VALUE})
        assert not path.exists()
    with pytest.raises(SecretsError, match="no matching creation rules"):
        Sops(FakeSops(code=1, err="no matching creation rules found"))._write(path, {USER: "x"})
    assert not path.exists()


def test_gen_creates_the_host_file_from_the_manifest_without_a_key(
    tmp_path: Path, fake: FakeSops, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = write_manifest(tmp_path, quickstart())
    assert main(["secrets", "gen", "--provider", "sops", "--manifest", str(manifest)]) == 0
    path = tmp_path / "secrets" / "local.env"
    out = capsys.readouterr().out
    assert f"secrets: {PASSWORD} in {path.as_posix()}: created, 48 characters, sha256 " in out
    assert f"secrets: {path.as_posix()}: generated 2, kept 0 existing value(s)" in out
    assert [argv[1] for argv, _, _ in fake.calls] == ["encrypt"]
    assert sopsfile.encrypted_keys(path.read_text(encoding="utf-8")) == [PASSWORD, USER]
    assert rules_of(tmp_path, quickstart()) == []
    assert main(["secrets", "gen", "--provider", "sops", "--manifest", str(manifest)]) == 0
    assert "generated 0, kept 2 existing value(s)" in capsys.readouterr().out
    assert [argv[1] for argv, _, _ in fake.calls] == ["encrypt"]


def test_gen_adds_only_the_missing_keys_and_keeps_the_others(
    tmp_path: Path, fake: FakeSops, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = write_manifest(tmp_path, quickstart())
    path = host_secrets(tmp_path, {USER: "admin-kept"})
    assert main(["secrets", "gen", "--provider", "sops", "--manifest", str(manifest)]) == 0
    assert "generated 1, kept 1 existing value(s)" in capsys.readouterr().out
    assert Sops(fake).read(Scope("", "", path.as_posix()))[USER] == "admin-kept"


def test_pull_writes_the_decrypted_file_as_the_infisical_provider_does(
    tmp_path: Path, fake: FakeSops, capsys: pytest.CaptureFixture[str]
) -> None:
    path = host_secrets(tmp_path, {USER: "admin", PASSWORD: "two words"})
    out = tmp_path / ".env"
    code = main(["secrets", "pull", "--provider", "sops", "--file", str(path), "-o", str(out)])
    assert code == 0
    assert out.read_text(encoding="utf-8") == f"{PASSWORD}='two words'\n{USER}=admin\n"
    assert capsys.readouterr().out == (
        f"secrets: 2 secret(s) from {path.as_posix()} written to {out}\n"
    )
    if os.name == "posix":
        assert out.stat().st_mode & 0o777 == 0o600


def test_pull_writes_nothing_when_sops_cannot_decrypt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(secrets.PROVIDERS, "sops", lambda url: Sops(FakeSops(code=128)))
    path = host_secrets(tmp_path, {USER: "admin"})
    out = tmp_path / ".env"
    code = main(["secrets", "pull", "--provider", "sops", "--file", str(path), "-o", str(out)])
    assert code == 1
    assert not out.exists()
    assert "no age key of this machine opens it" in capsys.readouterr().err


def test_set_stores_a_typed_key_in_the_encrypted_file(
    tmp_path: Path, fake: FakeSops, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = host_secrets(tmp_path, {USER: "admin"})
    monkeypatch.setattr(getpass, "getpass", lambda prompt: VALUE)
    argv = ["secrets", "set", "AYE_SMTP_PASSWORD", "--provider", "sops", "--file", str(path)]
    assert main(argv) == 0
    assert VALUE not in path.read_text(encoding="utf-8")
    assert Sops(fake).read(Scope("", "", path.as_posix()))["AYE_SMTP_PASSWORD"] == VALUE


def test_push_imports_a_plain_env_into_a_new_encrypted_file(
    tmp_path: Path, fake: FakeSops, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "old.env"
    source.write_text(f"{USER}=admin\n", encoding="utf-8")
    path = tmp_path / "secrets" / "local.env"
    assert main(["secrets", "push", str(source), "--provider", "sops", "--file", str(path)]) == 0
    assert f"{path.as_posix()}: added {USER}; kept 0 existing value(s)" in capsys.readouterr().out
    assert sopsfile.encrypted_keys(path.read_text(encoding="utf-8")) == [USER]


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["pull"], "--provider sops needs --file, the SOPS-encrypted .env"),
        (["gen", "AYE_X"], "--provider sops needs --file, the SOPS-encrypted .env"),
        (
            ["pull", "--file", "x.env", "--url", "https://s.example", "-e", "prod"],
            "--provider sops reads a file and signs in nowhere; drop --url, --environment",
        ),
    ],
)
def test_sops_refuses_missing_files_and_infisical_flags(
    argv: list[str], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["secrets", *argv, "--provider", "sops"]) == 2
    assert capsys.readouterr().err == f"secrets: {message}\n"


def test_file_needs_the_sops_provider_and_env_file_refuses_both(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["secrets", "pull", "--file", "x.env"]) == 2
    assert capsys.readouterr().err == "secrets: --file goes with --provider sops\n"
    manifest = write_manifest(tmp_path, quickstart())
    env = tmp_path / ".env"
    argv = ["secrets", "gen", "--manifest", str(manifest), "--env-file", str(env)]
    assert main([*argv, "--provider", "sops", "--file", "x.env"]) == 1
    assert capsys.readouterr().err == (
        "secrets: --env-file writes a local file and talks to no provider;"
        " drop --file, --provider sops\n"
    )


def test_rules_accept_a_complete_host_file_and_need_no_backups_on_the_host(
    tmp_path: Path,
) -> None:
    host_secrets(tmp_path, {USER: "u", PASSWORD: "p"})
    assert rules_of(tmp_path, quickstart()) == []
    assert warnings_of(tmp_path, quickstart()) == []


def test_rules_name_a_missing_host_file(tmp_path: Path) -> None:
    assert rules_of(tmp_path, quickstart()) == [
        (
            "secrets-sops-file",
            "hosts.local.modules.secrets",
            "secrets/local.env does not exist next to the manifest; aye secrets gen"
            " --provider sops --host local creates it",
        )
    ]


def test_rules_refuse_a_file_that_is_not_utf8_or_not_encrypted(tmp_path: Path) -> None:
    path = host_secrets(tmp_path)
    path.write_bytes(b"A=\xff\n")
    assert rules_of(tmp_path, quickstart()) == [
        ("secrets-sops-file", "hosts.local.modules.secrets", "secrets/local.env is not UTF-8")
    ]
    host_secrets(tmp_path, text=f"{USER}=plain\n{PASSWORD}=plain\n")
    assert [message for _, _, message in rules_of(tmp_path, quickstart())] == [
        "secrets/local.env: no sops_mac, not encrypted by sops",
        "secrets/local.env: no sops_version, not encrypted by sops",
        f"secrets/local.env: the value of {PASSWORD} is not encrypted",
        f"secrets/local.env: the value of {USER} is not encrypted",
    ]


def test_rules_name_required_keys_the_file_lacks_and_warn_on_unused_ones(tmp_path: Path) -> None:
    host_secrets(tmp_path, {USER: "u", "AYE_LEFTOVER": "x"})
    assert rules_of(tmp_path, quickstart()) == [
        (
            "secrets-sops-keys",
            "hosts.local.modules.secrets",
            f"{PASSWORD} is required by the compose project and missing in secrets/local.env",
        )
    ]
    assert warnings_of(tmp_path, quickstart()) == [
        (
            "secrets-sops-unused",
            "hosts.local.modules.secrets",
            "AYE_LEFTOVER in secrets/local.env is referenced by no rendered file",
        )
    ]


def test_rules_require_the_registry_credentials_of_the_host_in_its_file(tmp_path: Path) -> None:
    data = quickstart()
    data["registries"] = {
        "docker.io": {"user": "AYE_REGISTRY_HUB_USER", "token": "AYE_REGISTRY_HUB_TOKEN"}
    }
    host_secrets(tmp_path, {USER: "u", PASSWORD: "p", "AYE_REGISTRY_HUB_USER": "bot"})
    assert rules_of(tmp_path, data) == [
        (
            "secrets-sops-keys",
            "hosts.local.modules.secrets",
            "AYE_REGISTRY_HUB_TOKEN is a registry credential aye deploy logs in with and missing"
            " in secrets/local.env",
        )
    ]
    assert warnings_of(tmp_path, data) == []
    assert warnings_of(tmp_path, quickstart()) == [
        (
            "secrets-sops-unused",
            "hosts.local.modules.secrets",
            "AYE_REGISTRY_HUB_USER in secrets/local.env is referenced by no rendered file",
        )
    ]
    keys = {USER: "u", PASSWORD: "p", "AYE_REGISTRY_HUB_USER": "b", "AYE_REGISTRY_HUB_TOKEN": "t"}
    host_secrets(tmp_path, keys)
    assert rules_of(tmp_path, data) == []
    assert warnings_of(tmp_path, data) == []


def test_rules_refuse_infisical_settings_with_sops(tmp_path: Path) -> None:
    host_secrets(tmp_path, {USER: "u", PASSWORD: "p"})
    assert rules_of(tmp_path, quickstart(url="https://secrets.example")) == [
        (
            "secrets-provider",
            "hosts.local.modules.secrets",
            "url belongs to the Infisical provider; sops renders no service, drop it",
        )
    ]


def test_gen_and_permissions_run_despite_the_findings_gen_fixes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = write_manifest(tmp_path, quickstart())
    assert main(["permissions", str(manifest)]) == 0
    out = capsys.readouterr().out
    assert f"aye secrets gen --manifest {manifest.as_posix()} --host local --provider sops" in out
    assert "AYE_SECRETS_" not in out
    manifest = write_manifest(tmp_path, quickstart(url="https://secrets.example"))
    assert main(["permissions", str(manifest)]) == 1
