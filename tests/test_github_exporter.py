from __future__ import annotations

import importlib.util
import io
import json
import sys
import threading
import urllib.error
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from ayeops.registry import Module
from tests.broken_http import BROKEN, answering, refused
from tests.conftest import (
    EXAMPLE_STAMP,
    ROOT,
    WAIT,
    manifest_from,
    render_once,
    rules_hit,
)

MODULES = ROOT / "src" / "ayeops" / "modules"
FIXTURES = ROOT / "tests" / "fixtures" / "github"
TOKEN = "ghp_secret-token-never-shown"
NOW = 1_792_800_000.0
NOW_MS = int(NOW * 1000)


def load_exporter() -> ModuleType:
    path = MODULES / "github" / "files" / "github_exporter.py"
    spec = importlib.util.spec_from_file_location("github_exporter", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


gx = load_exporter()


def usage_items() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = json.loads((FIXTURES / "usage.json").read_text("utf-8"))[
        "usageItems"
    ]
    return items


def value(samples: list[Any], name: str, **pairs: str) -> float:
    wanted = gx.labels(**pairs)
    found = [v for n, labels, v in samples if n == name and labels == wanted]
    assert len(found) == 1, (name, pairs, found)
    return float(found[0])


def test_usage_is_summed_per_repository_and_sku() -> None:
    account = gx.Account("org", "acme", 2000.0)
    samples = gx.usage_samples(account, usage_items(), {})
    linux = {"account": "acme", "product": "actions", "sku": "Actions Linux", "unit": "Minutes"}
    assert value(samples, "ayeops_github_usage", repo="acme/shop", **linux) == 133.0
    assert value(samples, "ayeops_github_usage", repo="acme/site", **linux) == 500.0
    assert value(samples, "ayeops_github_usage_net_dollars", account="acme", product="actions") == (
        pytest.approx(0.32)
    )


def test_included_minutes_weigh_windows_twice_and_skip_public_and_larger_runners() -> None:
    account = gx.Account("org", "acme", 2000.0)
    private = gx.usage_samples(account, usage_items(), {"acme/shop": "private"})
    assert value(private, "ayeops_github_included_minutes_used", account="acme") == 133 + 20 + 500
    public_site = gx.usage_samples(account, usage_items(), {"acme/site": "public"})
    assert value(public_site, "ayeops_github_included_minutes_used", account="acme") == 153
    assert value(public_site, "ayeops_github_included_minutes", account="acme") == 2000


def test_user_items_without_an_organization_belong_to_the_user() -> None:
    account = gx.Account("user", "jane", 3000.0)
    item = {"product": "actions", "sku": "Actions macOS", "unitType": "Minutes", "quantity": 3}
    samples = gx.usage_samples(account, [{**item, "repositoryName": "app"}], {})
    assert value(samples, "ayeops_github_included_minutes_used", account="jane") == 30
    assert account.usage_path == "/users/jane/settings/billing/usage"
    assert gx.Account("org", "acme", 1).usage_path == "/organizations/acme/settings/billing/usage"


class FakeHttp:
    def __init__(self, routes: Mapping[str, Any]):
        self.routes = dict(routes)
        self.seen: list[tuple[str, dict[str, str]]] = []
        self.posted: list[tuple[str, bytes]] = []

    def get(self, url: str, headers: Mapping[str, str]) -> tuple[int, Mapping[str, str], bytes]:
        self.seen.append((url, dict(headers)))
        answer = self.routes.get(url)
        if answer is None:
            raise gx.GitHubError("HTTP 404", status=404)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, tuple):
            return answer
        if isinstance(answer, bytes):
            return 200, {}, answer
        return 200, {}, json.dumps(answer).encode()

    def post(self, url: str, body: bytes) -> None:
        self.posted.append((url, body))


def exporter(http: FakeHttp, tmp_path: Path, **config: Any) -> Any:
    settings = {
        "accounts": [gx.Account("org", "acme", 2000.0)],
        "import_url": "http://victoriametrics:8428/api/v1/import/prometheus",
        "state_path": str(tmp_path / "imported.json"),
        **config,
    }
    logs: list[Mapping[str, Any]] = []
    made = gx.Exporter(gx.Config(**settings), gx.Client(TOKEN, http), logs.append, lambda: NOW)
    made.logs = logs
    return made


USAGE = "https://api.github.com/organizations/acme/settings/billing/usage?year=2026&month=10"


def test_a_poll_reads_this_month_and_looks_up_visibility_once_a_day(tmp_path: Path) -> None:
    http = FakeHttp(
        {
            USAGE: {"usageItems": usage_items()},
            "https://api.github.com/repos/acme/shop": {"private": True, "visibility": "private"},
            "https://api.github.com/repos/acme/site": {"private": False, "visibility": "public"},
        }
    )
    made = exporter(http, tmp_path)
    made.refresh()
    made.refresh()
    text = made.metrics()
    assert 'ayeops_github_included_minutes_used{account="acme"} 153' in text
    assert 'ayeops_github_query_success{account="acme"} 1' in text
    assert [url for url, _ in http.seen].count("https://api.github.com/repos/acme/site") == 1
    assert http.seen[0][1]["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in json.dumps(made.logs)


def test_a_failed_usage_query_reports_zero_success_and_logs_no_token(tmp_path: Path) -> None:
    made = exporter(FakeHttp({}), tmp_path)
    made.refresh()
    assert 'ayeops_github_query_success{account="acme"} 0' in made.metrics()
    assert made.logs[0]["event"] == "usage-failed"
    assert TOKEN not in json.dumps(made.logs)


def report_zip(*texts: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for index, text in enumerate(texts):
            archive.writestr(f"report-{index}.prom", text)
    return buffer.getvalue()


HOME = 523043277
FORK = 1357143790


def run_of(head_repository: Any, branch: Any, repository: Any = HOME) -> dict[str, Any]:
    return {
        "id": 99,
        "repository_id": repository,
        "head_repository_id": head_repository,
        "head_branch": branch,
        "head_sha": "abc",
    }


def artifact(number: int, name: str = "aye-report-test-ci-1-ab", **extra: Any) -> dict[str, Any]:
    return {
        "id": number,
        "name": name,
        "expired": False,
        "created_at": "2026-10-24T03:00:00Z",
        "archive_download_url": f"https://api.github.com/repos/acme/shop/actions/artifacts/{number}/zip",
        "workflow_run": run_of(HOME, "main"),
        **extra,
    }


ARTIFACTS = "https://api.github.com/repos/acme/shop/actions/artifacts?per_page=100"
GOOD = f'aye_step_success{{project="shop",repo="evil/other",step="ci"}} 1 {NOW_MS - 1000}\n'


def test_report_artifacts_are_imported_once_with_the_repo_label_forced(tmp_path: Path) -> None:
    blob = "https://blob.example/zip?sig=1"
    http = FakeHttp(
        {
            ARTIFACTS: {
                "artifacts": [
                    artifact(1),
                    artifact(2, name="coverage-html"),
                    artifact(3, expired=True),
                    artifact(4, created_at="2026-01-01T00:00:00Z"),
                ]
            },
            artifact(1)["archive_download_url"]: (302, {"Location": blob}, b""),
            blob: report_zip(GOOD, f"node_cpu 1 {NOW_MS}\nnot a line\n"),
        }
    )
    made = exporter(http, tmp_path, accounts=[], reports=["acme/shop"])
    made.refresh()
    made.refresh()
    assert len(http.posted) == 1
    url, body = http.posted[0]
    assert url.endswith("/api/v1/import/prometheus")
    assert body.decode() == (
        f'aye_step_success{{branch="main",project="shop",repo="acme/shop",step="ci"}}'
        f" 1 {NOW_MS - 1000}\n"
    )
    blob_headers = next(headers for seen, headers in http.seen if seen == blob)
    assert "Authorization" not in blob_headers
    text = made.metrics()
    assert 'ayeops_github_reports_imported_total{repo="acme/shop"} 1' in text
    assert 'ayeops_github_report_lines_rejected_total{repo="acme/shop"} 2' in text
    assert 'ayeops_github_report_import_success{repo="acme/shop"} 1' in text
    assert json.loads((tmp_path / "imported.json").read_text("utf-8")) == {
        "imported": {"1": gx.iso_ms("2026-10-24T03:00:00Z")},
        "unreadable": {},
    }
    again = exporter(http, tmp_path, accounts=[], reports=["acme/shop"])
    again.refresh()
    assert len(http.posted) == 1


def test_a_failed_download_marks_the_import_failed_and_is_retried(tmp_path: Path) -> None:
    url = artifact(1)["archive_download_url"]
    http = FakeHttp({ARTIFACTS: {"artifacts": [artifact(1)]}, url: gx.GitHubError("cut")})
    made = exporter(http, tmp_path, accounts=[], reports=["acme/shop"])
    made.refresh()
    assert 'ayeops_github_report_import_success{repo="acme/shop"} 0' in made.metrics()
    assert made.imported == {}
    assert made.logs[0] == {
        "event": "import-failed",
        "repo": "acme/shop",
        "artifact": "1",
        "error": "cut",
    }
    http.routes[url] = report_zip(GOOD)
    made.refresh()
    assert 'ayeops_github_report_import_success{repo="acme/shop"} 1' in made.metrics()
    assert len(http.posted) == 1


def test_an_unreadable_artifact_list_marks_the_import_failed(tmp_path: Path) -> None:
    made = exporter(FakeHttp({}), tmp_path, accounts=[], reports=["acme/shop"])
    made.refresh()
    assert 'ayeops_github_report_import_success{repo="acme/shop"} 0' in made.metrics()


def test_an_unwritable_state_keeps_the_billing_numbers_and_flags_the_import(
    tmp_path: Path,
) -> None:
    http = FakeHttp(
        {
            USAGE: {"usageItems": usage_items()},
            "https://api.github.com/repos/acme/shop": {"private": True, "visibility": "private"},
            "https://api.github.com/repos/acme/site": {"private": False, "visibility": "public"},
            "https://api.github.com/repos/acme/shop/actions/artifacts?per_page=100": {
                "artifacts": []
            },
        }
    )
    made = exporter(
        http, tmp_path, reports=["acme/shop"], state_path=str(tmp_path / "no" / "x.json")
    )
    made.refresh()
    text = made.metrics()
    assert 'ayeops_github_query_success{account="acme"} 1' in text
    assert 'ayeops_github_included_minutes_used{account="acme"} 153' in text
    assert 'ayeops_github_report_import_success{repo="acme/shop"} 0' in text
    assert any(record.get("event") == "state-save-failed" for record in made.logs)


def test_clean_report_keeps_only_recent_aye_series() -> None:
    oldest = NOW_MS - 3600_000
    text = "\n".join(
        [
            "# a comment",
            f'aye_tests{{outcome="passed",test="a, b=\\"c\\""}} 3 {NOW_MS}',
            f"aye_tests_flaky 0 {NOW_MS}",
            f"aye_x 1 {oldest - 1}",
            f"aye_x 1 {NOW_MS + 7200_000}",
            f"aye_x NaNa {NOW_MS}",
            f"go_gc 1 {NOW_MS}",
            f"aye_x{{bad label}} 1 {NOW_MS}",
        ]
    )
    kept, rejected = gx.clean_report(text, "acme/shop", "main", NOW_MS, oldest)
    assert kept == [
        f'aye_tests{{branch="main",outcome="passed",repo="acme/shop",test="a, b=\\"c\\""}}'
        f" 3 {NOW_MS}",
        f'aye_tests_flaky{{branch="main",repo="acme/shop"}} 0 {NOW_MS}',
    ]
    assert rejected == 5


def test_a_zip_bomb_is_refused() -> None:
    big = report_zip("a" * (gx.MAX_ARTIFACT_BYTES + 1))
    with pytest.raises(gx.GitHubError, match="more than 4 MiB"):
        gx.unzip_report(big)


def test_a_redirect_without_https_is_refused() -> None:
    url = "https://api.github.com/x"
    client = gx.Client(TOKEN, FakeHttp({url: (302, {"Location": "http://plain"}, b"")}))
    with pytest.raises(gx.GitHubError, match="https"):
        client.download(url)


def test_config_from_the_environment() -> None:
    config = gx.config_from(
        {
            "AYE_GITHUB_ACCOUNTS": '[{"org": "acme"}, {"user": "jane", "included_minutes": 3000}]',
            "AYE_GITHUB_REPORTS": "acme/shop, acme/site",
            "AYE_GITHUB_LOOKBACK_HOURS": "24",
            "AYE_GITHUB_REFRESH_SECONDS": "60",
        }
    )
    assert config.accounts == [
        gx.Account("org", "acme", 2000.0),
        gx.Account("user", "jane", 3000.0),
    ]
    assert config.reports == ["acme/shop", "acme/site"]
    assert config.lookback_hours == 24
    assert (config.refresh_seconds, config.max_age) == (60, 780)
    assert gx.config_from({}).refresh_seconds == gx.Config().refresh_seconds == 300


def with_github(data: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    data["hosts"]["central"]["modules"]["github"] = settings
    return data


def test_the_module_renders_the_token_from_the_environment_only(
    data: dict[str, Any], modules: dict[str, Module]
) -> None:
    tree = render_once(manifest_from(data), modules, EXAMPLE_STAMP)
    service = yaml.safe_load(tree["central/compose.yaml"])["services"]["github-exporter"]
    assert service["environment"]["AYE_GITHUB_TOKEN"] == "${AYE_GITHUB_TOKEN:?set AYE_GITHUB_TOKEN}"
    assert json.loads(service["environment"]["AYE_GITHUB_ACCOUNTS"]) == [
        {"org": "acme", "included_minutes": 2000}
    ]
    assert service["environment"]["AYE_GITHUB_REPORTS"] == "acme/shop"
    assert "github-state:/tmp" in service["volumes"]
    assert service["environment"]["AYE_GITHUB_STATE"] == "/tmp/imported.json"
    assert "AYE_GITHUB_TOKEN" in tree["central/.env.example"]


def test_the_module_needs_an_account_or_a_repository(data: dict[str, Any]) -> None:
    assert "module-settings" in rules_hit(with_github(data, {}))
    bad = {"accounts": [{"org": "acme", "user": "jane"}]}
    assert "module-settings" in rules_hit(with_github(data, bad))
    assert "module-settings" in rules_hit(with_github(data, {"reports": ["not a repo"]}))
    assert "module-settings" not in rules_hit(with_github(data, {"accounts": [{"user": "jane"}]}))


def importer(http: FakeHttp, tmp_path: Path, **config: Any) -> Any:
    return exporter(http, tmp_path, accounts=[], reports=["acme/shop"], **config)


def total(made: Any, name: str) -> float:
    line = next(
        line
        for line in made.metrics().splitlines()
        if line.startswith(f'ayeops_github_{name}{{repo="acme/shop"}} ')
    )
    return float(line.rsplit(" ", 1)[1])


def serving(*artifacts: tuple[dict[str, Any], Any]) -> FakeHttp:
    routes = {found["archive_download_url"]: data for found, data in artifacts}
    return FakeHttp({ARTIFACTS: {"artifacts": [found for found, _ in artifacts]}, **routes})


@pytest.mark.parametrize(
    "run",
    [
        run_of(FORK, "main"),
        run_of(None, "main"),
        run_of(None, "main", repository=None),
        run_of(HOME, None),
        run_of(HOME, ""),
        {},
        None,
    ],
)
def test_an_artifact_of_a_run_outside_the_repository_is_never_downloaded(
    run: Any, tmp_path: Path
) -> None:
    http = serving((artifact(1, workflow_run=run), report_zip(GOOD)))
    made = importer(http, tmp_path)
    made.refresh()
    made.refresh()
    assert http.posted == []
    assert [url for url, _ in http.seen] == [ARTIFACTS, ARTIFACTS]
    assert total(made, "reports_refused_total") == 1
    assert total(made, "reports_imported_total") == 0
    assert total(made, "report_import_success") == 1
    refused_logs = [record for record in made.logs if record["event"] == "import-refused"]
    assert [record["artifact"] for record in refused_logs] == ["aye-report-test-ci-1-ab"]


def test_a_refused_artifact_does_not_keep_the_reports_of_the_repository_out(
    tmp_path: Path,
) -> None:
    fork = artifact(1, workflow_run=run_of(FORK, "main"))
    http = serving((fork, report_zip(GOOD)), (artifact(2), report_zip(GOOD)))
    made = importer(http, tmp_path)
    made.refresh()
    assert len(http.posted) == 1
    assert sorted(made.imported) == ["1", "2"]


@pytest.mark.parametrize("name", ["__name__", "__other", "__"])
def test_a_line_whose_label_could_rename_its_series_is_rejected(name: str) -> None:
    text = (
        f'aye_x{{{name}="ayeops_backup_last_success_timestamp_seconds",host="db1"}} 1 {NOW_MS}\n'
        f'aye_x{{_name_="kept"}} 1 {NOW_MS}\n'
    )
    kept, rejected = gx.clean_report(text, "acme/shop", "main", NOW_MS, NOW_MS)
    assert kept == [f'aye_x{{_name_="kept",branch="main",repo="acme/shop"}} 1 {NOW_MS}']
    assert rejected == 1


def test_the_branch_of_a_report_is_the_branch_of_its_run_except_for_pull_requests(
    tmp_path: Path,
) -> None:
    lines = (
        f'aye_step_success{{branch="main",step="deploy"}} 0 {NOW_MS}\n'
        f'aye_step_success{{step="ci"}} 1 {NOW_MS}\n'
        f'aye_pr_commits{{branch="main"}} 3 {NOW_MS}\n'
    )
    http = serving((artifact(1, workflow_run=run_of(HOME, 'fix"x')), report_zip(lines)))
    importer(http, tmp_path).refresh()
    assert http.posted[0][1].decode().splitlines() == [
        f'aye_step_success{{branch="fix\\"x",repo="acme/shop",step="deploy"}} 0 {NOW_MS}',
        f'aye_step_success{{branch="fix\\"x",repo="acme/shop",step="ci"}} 1 {NOW_MS}',
        f'aye_pr_commits{{branch="main",repo="acme/shop"}} 3 {NOW_MS}',
    ]


def test_an_artifact_adds_a_limited_number_of_series(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gx, "MAX_ARTIFACT_SERIES", 2)
    lines = ['x{a="1 b"} 1 5', 'x{a="2 b"} 1 5', 'x{a="3 b"} 1 5', 'x{a="1 b"} 2 6']
    kept, found = gx.cap_series(lines, set(), 9)
    assert kept == [lines[0], lines[1], lines[3]]
    assert len(found) == 2


def test_a_branch_adds_a_limited_number_of_new_series(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gx, "MAX_BRANCH_SERIES", 3)
    _, known = gx.cap_series(["a 1 5", "b 1 5"], set(), 9)
    kept, found = gx.cap_series(["c 1 5", "d 1 5", "a 2 6", "b 2 6"], known, 9)
    assert kept == ["c 1 5", "a 2 6", "b 2 6"]
    assert len(known | found) == 3


def test_the_series_of_a_branch_are_counted_per_day_and_past_the_limit_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gx, "MAX_BRANCH_SERIES", 2)

    def report(step: str) -> bytes:
        return report_zip(f'aye_step_success{{step="{step}"}} 1 {NOW_MS}\n')

    http = serving(
        (artifact(1), report("a")), (artifact(2), report("b")), (artifact(3), report("c"))
    )
    made = importer(http, tmp_path)
    made.refresh()
    assert len(http.posted) == 2
    assert total(made, "report_lines_rejected_total") == 1
    assert total(made, "reports_imported_total") == 3
    tomorrow = artifact(4)
    http.routes[ARTIFACTS] = {"artifacts": [tomorrow]}
    http.routes[tomorrow["archive_download_url"]] = report("c")
    made.clock = lambda: NOW + 86400
    made.refresh()
    assert len(http.posted) == 3


def test_a_busy_topic_branch_leaves_the_reports_of_main_their_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gx, "MAX_BRANCH_SERIES", 2)
    busy = "".join(f'aye_step_success{{step="{step}"}} 1 {NOW_MS}\n' for step in "abc")
    http = serving(
        (artifact(1, workflow_run=run_of(HOME, "topic")), report_zip(busy)),
        (artifact(2), report_zip(f'aye_step_success{{step="deploy"}} 0 {NOW_MS}\n')),
    )
    made = importer(http, tmp_path)
    made.refresh()
    assert total(made, "report_lines_rejected_total") == 1
    assert [body.decode() for _, body in http.posted][1:] == [
        f'aye_step_success{{branch="main",repo="acme/shop",step="deploy"}} 0 {NOW_MS}\n'
    ]


def steps_of(*names: str) -> bytes:
    return report_zip("".join(f'aye_step_success{{step="{n}"}} 1 {NOW_MS}\n' for n in names))


def on_branch(number: int, branch: str) -> dict[str, Any]:
    return artifact(number, workflow_run=run_of(HOME, branch))


def test_the_branches_of_a_repository_share_a_daily_limit_and_a_drop_by_it_shows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gx, "MAX_BRANCH_SERIES", 2)
    monkeypatch.setattr(gx, "MAX_REPO_SERIES", 3)
    http = serving((on_branch(1, "one"), steps_of("a", "b")), (on_branch(2, "two"), steps_of("a")))
    made = importer(http, tmp_path)
    made.refresh()
    assert total(made, "report_lines_rejected_total") == 0
    assert total(made, "report_import_success") == 1
    third = on_branch(3, "three")
    http.routes[ARTIFACTS] = {"artifacts": [third]}
    http.routes[third["archive_download_url"]] = steps_of("a", "b")
    made.refresh()
    assert len(http.posted) == 2
    assert total(made, "report_lines_rejected_total") == 2
    assert total(made, "report_import_success") == 0
    limited = [record for record in made.logs if record["event"] == "import-limited"]
    assert [(r["repo"], r["branch"], r["dropped"]) for r in limited] == [("acme/shop", "three", 2)]
    http.routes[ARTIFACTS] = {"artifacts": []}
    made.refresh()
    assert total(made, "report_import_success") == 0
    made.clock = lambda: NOW + 86400
    made.refresh()
    assert total(made, "report_import_success") == 1


def test_a_known_series_still_passes_a_repository_at_its_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gx, "MAX_REPO_SERIES", 1)
    http = serving((artifact(1), steps_of("a")), (artifact(2), steps_of("a")))
    made = importer(http, tmp_path)
    made.refresh()
    assert len(http.posted) == 2
    assert total(made, "report_lines_rejected_total") == 0
    assert total(made, "report_import_success") == 1


def test_a_branch_at_its_own_limit_does_not_fail_the_import_of_the_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gx, "MAX_BRANCH_SERIES", 1)
    monkeypatch.setattr(gx, "MAX_REPO_SERIES", 5)
    made = importer(serving((artifact(1), steps_of("a", "b"))), tmp_path)
    made.refresh()
    assert total(made, "report_lines_rejected_total") == 1
    assert total(made, "report_import_success") == 1
    assert [r for r in made.logs if r["event"] == "import-limited"] == []


def test_the_limit_of_one_repository_leaves_the_others_their_room(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gx, "MAX_REPO_SERIES", 2)
    other = {**artifact(2), "archive_download_url": "https://api.github.com/other.zip"}
    http = serving((artifact(1), steps_of("a", "b", "c")))
    http.routes[ARTIFACTS.replace("acme/shop", "acme/api")] = {"artifacts": [other]}
    http.routes[other["archive_download_url"]] = steps_of("a", "b")
    made = exporter(http, tmp_path, accounts=[], reports=["acme/shop", "acme/api"])
    made.refresh()
    assert value(made.samples, "ayeops_github_report_import_success", repo="acme/shop") == 0
    assert value(made.samples, "ayeops_github_report_import_success", repo="acme/api") == 1
    assert [len(body.splitlines()) for _, body in http.posted] == [2, 2]


def damaged(change: Callable[[bytearray, int], None]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("r.prom", GOOD * 50)
    data = bytearray(buffer.getvalue())
    change(data, data.rindex(b"PK\x01\x02"))
    return bytes(data)


def corrupt(data: bytearray, entry: int) -> None:
    data[45] ^= 0xFF


def encrypt(data: bytearray, entry: int) -> None:
    data[6] |= 1
    data[entry + 8] |= 1


def unknown_method(data: bytearray, entry: int) -> None:
    data[entry + 10] = 97


def bad_name(data: bytearray, entry: int) -> None:
    data[entry + 9] |= 8
    data[entry + 46] = 0xFF


def packed_with(method: int) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", method) as archive:
        archive.writestr("r.prom", GOOD)
    return buffer.getvalue()


UNREADABLE = {
    "not a zip": b"not a zip",
    "corrupt": damaged(corrupt),
    "encrypted": damaged(encrypt),
    "unknown method": damaged(unknown_method),
    "bad name": damaged(bad_name),
    "bzip2": packed_with(zipfile.ZIP_BZIP2),
    "lzma": packed_with(zipfile.ZIP_LZMA),
    "too large": b"x" * (gx.MAX_ARTIFACT_BYTES + 1),
}


@pytest.mark.parametrize("data", UNREADABLE.values(), ids=UNREADABLE)
def test_an_unreadable_artifact_is_skipped_for_good_and_the_others_are_imported(
    data: bytes, tmp_path: Path
) -> None:
    good = artifact(1, created_at="2026-10-24T02:00:00Z")
    http = serving((artifact(2), data), (good, report_zip(GOOD)))
    made = importer(http, tmp_path)
    made.refresh()
    assert len(http.posted) == 1
    assert total(made, "report_import_success") == 0
    assert total(made, "reports_unreadable_total") == 1
    made.refresh()
    assert total(made, "report_import_success") == 0
    assert total(made, "reports_unreadable_total") == 1
    downloads = [url for url, _ in http.seen if url == artifact(2)["archive_download_url"]]
    assert len(downloads) == 1
    unreadable = [record for record in made.logs if record["event"] == "import-unreadable"]
    assert [(record["artifact"], bool(record["error"])) for record in unreadable] == [("2", True)]
    assert sorted(json.loads((tmp_path / "imported.json").read_text("utf-8"))["imported"]) == [
        "1",
        "2",
    ]


def test_a_newer_report_or_the_end_of_the_lookback_clears_an_unreadable_one(
    tmp_path: Path,
) -> None:
    http = serving((artifact(1), b"not a zip"))
    made = importer(http, tmp_path, state_path="")
    made.refresh()
    assert total(made, "report_import_success") == 0
    aged = gx.iso_ms("2026-10-24T03:00:00Z") / 1000 + 72 * 3600
    made.clock = lambda: aged
    made.refresh()
    assert total(made, "report_import_success") == 0
    made.clock = lambda: aged + 1
    made.refresh()
    assert total(made, "report_import_success") == 1
    newer = artifact(2, created_at="2026-10-24T04:00:00Z")
    http = serving((newer, report_zip(GOOD)), (artifact(1), b"not a zip"))
    made = importer(http, tmp_path, state_path="")
    made.refresh()
    assert total(made, "report_import_success") == 1
    assert total(made, "reports_unreadable_total") == 1


def test_a_restart_keeps_an_unreadable_report_marked_until_a_newer_one_is_imported(
    tmp_path: Path,
) -> None:
    http = serving((artifact(1), b"not a zip"))
    importer(http, tmp_path).refresh()
    made = importer(http, tmp_path)
    made.refresh()
    assert total(made, "report_import_success") == 0
    newer = artifact(2, created_at="2026-10-24T04:00:00Z")
    http.routes[ARTIFACTS] = {"artifacts": [newer]}
    http.routes[newer["archive_download_url"]] = report_zip(GOOD)
    made.refresh()
    assert total(made, "report_import_success") == 1
    made = importer(http, tmp_path)
    made.refresh()
    assert total(made, "report_import_success") == 1


def test_a_state_file_without_marks_of_unreadable_reports_still_loads(tmp_path: Path) -> None:
    created = gx.iso_ms("2026-10-24T03:00:00Z")
    (tmp_path / "imported.json").write_text(json.dumps({"imported": {"1": created}}), "utf-8")
    http = serving((artifact(1), report_zip(GOOD)))
    made = importer(http, tmp_path)
    made.refresh()
    assert http.posted == []
    assert total(made, "report_import_success") == 1


@pytest.mark.parametrize("retried", ["good", "unreadable"])
def test_an_older_report_that_is_retried_leaves_the_unreadable_one_marked(
    retried: str, tmp_path: Path
) -> None:
    older = artifact(1, created_at="2026-10-24T02:00:00Z")
    http = serving((older, b""), (artifact(2), b"not a zip"))
    http.routes[older["archive_download_url"]] = gx.GitHubError("cut")
    made = importer(http, tmp_path)
    made.refresh()
    assert total(made, "report_import_success") == 0
    http.routes[older["archive_download_url"]] = (
        report_zip(GOOD) if retried == "good" else b"not a zip"
    )
    made.refresh()
    assert len(http.posted) == int(retried == "good")
    assert total(made, "report_import_success") == 0
    between = artifact(3, created_at="2026-10-24T02:30:00Z")
    newer = artifact(4, created_at="2026-10-24T04:00:00Z")
    for number, success in ((between, 0), (newer, 1)):
        http.routes[ARTIFACTS] = {"artifacts": [number]}
        http.routes[number["archive_download_url"]] = report_zip(GOOD)
        made.refresh()
        assert total(made, "report_import_success") == success


def lying_bomb() -> bytes:
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = packer.compress(b"a" * (64 * 1024 * 1024)) + packer.flush()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("r.prom", body)
    data = bytearray(buffer.getvalue())
    entry = data.rindex(b"PK\x01\x02")
    data[8] = data[entry + 10] = zipfile.ZIP_DEFLATED
    data[entry + 24 : entry + 28] = (10).to_bytes(4, "little")
    return bytes(data)


def test_an_archive_that_understates_its_size_is_not_unpacked_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unpacked: list[int] = []
    real = zlib.decompressobj

    class Watching:
        def __init__(self, bits: int) -> None:
            self.inner = real(bits)

        def __getattr__(self, name: str) -> Any:
            return getattr(self.inner, name)

        def decompress(self, data: bytes, limit: int) -> bytes:
            found = self.inner.decompress(data, limit)
            unpacked.append(len(found))
            return found

    monkeypatch.setattr(zlib, "decompressobj", Watching)
    with pytest.raises(gx.UnreadableReport, match="not a readable archive"):
        gx.unzip_report(lying_bomb())
    assert unpacked
    assert sum(unpacked) <= gx.MAX_ARTIFACT_BYTES + 1


def test_the_size_of_an_artifact_is_counted_over_all_its_files() -> None:
    half = "a" * (gx.MAX_ARTIFACT_BYTES // 2)
    assert len(gx.unzip_report(report_zip(half, half))) == gx.MAX_ARTIFACT_BYTES + 2
    with pytest.raises(gx.UnreadableReport, match="more than 4 MiB"):
        gx.unzip_report(report_zip(half, half, "a"))


def test_an_artifact_holds_at_most_a_hundred_files() -> None:
    assert gx.unzip_report(report_zip(*["a"] * 100)) == "a\n" * 100
    with pytest.raises(gx.UnreadableReport, match="more than 100 files"):
        gx.unzip_report(report_zip(*["a"] * 101))


@pytest.mark.parametrize("raw", BROKEN.values(), ids=BROKEN)
def test_a_broken_response_fails_the_account_and_the_repository_it_was_for(
    raw: bytes, tmp_path: Path
) -> None:
    http = FakeHttp(
        {
            USAGE: {"usageItems": []},
            ARTIFACTS: {"artifacts": [artifact(1)]},
            artifact(1)["archive_download_url"]: report_zip(GOOD),
        }
    )
    made = exporter(http, tmp_path, reports=["acme/shop"])
    made.refresh()
    assert 'ayeops_github_query_success{account="acme"} 1' in made.metrics()
    assert total(made, "report_import_success") == 1
    real = gx.Http(timeout=WAIT)
    with answering(raw) as url:
        made.client.http = FakeHttp({})
        made.client.http.get = lambda _, headers: real.get(url, headers)
        made.clock = lambda: NOW + 300
        made.refresh()
    text = made.metrics()
    assert 'ayeops_github_query_success{account="acme"} 0' in text
    assert total(made, "report_import_success") == 0
    assert f"ayeops_github_poll_timestamp_seconds {int(NOW) + 300}\n" in text
    assert TOKEN not in json.dumps(made.logs)


def test_transport_errors_of_the_api_and_the_storage_become_the_exporters_own_error() -> None:
    http = gx.Http(timeout=WAIT)
    with pytest.raises(gx.GitHubError, match="urlopen error"):
        http.get(refused(), {})
    with pytest.raises(gx.GitHubError, match=r"^storage: .*urlopen error"):
        http.post(refused(), b"x")
    with (
        answering(BROKEN["cut"]) as url,
        pytest.raises(gx.GitHubError, match="ended 992 bytes early"),
    ):
        http.get(url, {})
    assert gx.reason(TimeoutError()) == "TimeoutError"


def test_a_whole_response_is_read_with_its_status_and_headers() -> None:
    raw = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nX-A: b\r\n\r\n{}"
    with answering(raw) as url:
        status, headers, body = gx.Http(timeout=WAIT).get(url, {})
    assert (status, headers["X-A"], body) == (200, "b", b"{}")


@pytest.mark.parametrize("answer", [[], {"usageItems": 3}, "text"])
def test_an_answer_of_an_unexpected_shape_fails_its_own_part(answer: Any, tmp_path: Path) -> None:
    http = FakeHttp({USAGE: answer, ARTIFACTS: {"artifacts": ["text"]}})
    made = exporter(http, tmp_path, reports=["acme/shop"])
    made.refresh()
    assert 'ayeops_github_query_success{account="acme"} 0' in made.metrics()
    assert total(made, "report_import_success") == 0


def test_a_failed_visibility_lookup_is_not_remembered_for_a_day(tmp_path: Path) -> None:
    url = "https://api.github.com/repos/acme/shop"
    http = FakeHttp({url: gx.GitHubError("cut")})
    made = exporter(http, tmp_path)
    assert made.repo_visibility("acme/shop") == "unknown"
    http.routes[url] = {"visibility": "public"}
    assert made.repo_visibility("acme/shop") == "public"
    http.routes[url] = gx.GitHubError("HTTP 502", 502)
    made.clock = lambda: NOW + 86400
    assert made.repo_visibility("acme/shop") == "public"
    del http.routes[url]
    assert made.repo_visibility("acme/shop") == "unknown"
    http.routes[url] = {"visibility": "public"}
    assert made.repo_visibility("acme/shop") == "unknown"


class Stop(Exception):
    pass


def test_a_poll_that_raises_is_logged_and_the_next_one_still_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ex = exporter(FakeHttp({}), tmp_path)
    logs = ex.logs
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
        gx.run_forever(ex, sleep)
    assert len(polls) == 2
    assert naps == [300, 300]
    assert logs == [{"event": "poll-crashed", "error": "RuntimeError('boom')"}] * 2


def test_health_fails_once_the_last_complete_poll_is_older_than_three_intervals(
    tmp_path: Path,
) -> None:
    now = [1000.0]
    ex = exporter(FakeHttp({}), tmp_path)
    ex.clock = lambda: now[0]
    ex.polled = 1000.0
    server = gx.make_server(ex, 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        now[0] = 1000.0 + 3 * 300 + 600
        with urllib.request.urlopen(f"{base}/health", timeout=WAIT) as response:
            assert (response.status, response.read()) == (200, b"ok\n")
        now[0] += 1
        with pytest.raises(urllib.error.HTTPError) as stale:
            urllib.request.urlopen(f"{base}/health", timeout=WAIT)
        assert (stale.value.code, stale.value.read()) == (503, b"stale\n")
        with urllib.request.urlopen(f"{base}/metrics", timeout=WAIT) as response:
            text = response.read().decode()
        assert "ayeops_github_poll_timestamp_seconds 1000\n" in text
        assert "ayeops_github_poll_max_age_seconds 1500\n" in text
        with pytest.raises(urllib.error.HTTPError) as missing:
            urllib.request.urlopen(f"{base}/other", timeout=WAIT)
        assert missing.value.code == 404
    finally:
        server.shutdown()
        server.server_close()


def test_a_poll_that_raises_does_not_renew_the_poll_time(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ex = exporter(FakeHttp({}), tmp_path)
    ex.polled = 1.0

    def crash(*args: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(ex, "poll_account", crash)
    gx.poll_once(ex)
    assert ex.polled == 1.0
    monkeypatch.undo()
    gx.poll_once(ex)
    assert ex.polled > 1.0


def test_the_stale_alert_compares_the_poll_time_with_the_exported_limit(
    modules: dict[str, Module],
) -> None:
    name = "github-exporter-stale"
    (alert,) = [a for a in modules["github"].alerts if a["name"] == name]
    assert alert["expr"] == (
        "time() - max by (host, project, group) (ayeops_github_poll_timestamp_seconds)"
        " > bool max by (host, project, group) (ayeops_github_poll_max_age_seconds)"
    )
    assert (alert["for"], alert["severity"], alert["runbook"]) == (
        "10m",
        "warning",
        "github-exporter-stale",
    )
