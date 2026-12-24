from __future__ import annotations

import json
import os
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

Fetch = Callable[[str], Any]
LOOKUP_ERRORS = (
    OSError,
    HTTPException,
    ValueError,
    KeyError,
    TypeError,
    IndexError,
    AttributeError,
)


def fetch_json(url: str) -> Any:
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/rdap+json, application/json",
            "User-Agent": "ayeops-rdap-exporter",
        },
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.load(response)


def rdap_base(bootstrap: Mapping[str, Any], domain: str) -> str | None:
    labels = domain.lower().rstrip(".").split(".")
    best_length = 0
    best_url: str | None = None
    for suffixes, urls in bootstrap.get("services", []):
        secure = [url for url in urls if url.startswith("https://")] or list(urls)
        for suffix in suffixes:
            parts = suffix.lower().split(".")
            if len(parts) > best_length and labels[-len(parts) :] == parts and secure:
                best_length = len(parts)
                best_url = secure[0]
    return None if best_url is None else best_url.rstrip("/") + "/"


def expiry_timestamp(record: Mapping[str, Any]) -> float | None:
    for event in record.get("events", []):
        if event.get("eventAction") == "expiration" and event.get("eventDate"):
            moment = datetime.fromisoformat(str(event["eventDate"]).replace("Z", "+00:00"))
            return moment.timestamp()
    return None


def lookup(domains: Sequence[str], bootstrap_url: str, fetch: Fetch) -> dict[str, float | None]:
    try:
        bootstrap = fetch(bootstrap_url)
    except LOOKUP_ERRORS:
        return dict.fromkeys(domains)
    results: dict[str, float | None] = {}
    for domain in domains:
        results[domain] = None
        try:
            base = rdap_base(bootstrap, domain)
            if base is not None:
                results[domain] = expiry_timestamp(fetch(f"{base}domain/{domain}"))
        except LOOKUP_ERRORS:
            continue
    return results


def render_metrics(results: Mapping[str, float | None], now: float) -> str:
    lines: list[str] = []
    for domain in sorted(results):
        expiry = results[domain]
        label = f'domain="{domain}"'
        lines.append(f"ayeops_domain_rdap_success{{{label}}} {0 if expiry is None else 1}")
        if expiry is not None:
            lines.append(f"ayeops_domain_expiry_timestamp_seconds{{{label}}} {expiry:.0f}")
            lines.append(f"ayeops_domain_expiry_days{{{label}}} {(expiry - now) / 86400:.2f}")
    return "\n".join(lines) + "\n"


def log_json(record: Mapping[str, Any]) -> None:
    print(json.dumps(record, sort_keys=True), flush=True)


class Exporter:
    def __init__(
        self,
        domains: Sequence[str],
        bootstrap_url: str,
        fetch: Fetch = fetch_json,
        refresh_seconds: int = 21600,
        clock: Callable[[], float] = time.time,
        log: Callable[[Mapping[str, Any]], None] = log_json,
    ):
        self.domains = list(domains)
        self.bootstrap_url = bootstrap_url
        self.fetch = fetch
        self.refresh_seconds = refresh_seconds
        self.max_age = 3 * refresh_seconds + 600
        self.clock = clock
        self.log = log
        self.polled = clock()
        self.results: dict[str, float | None] = dict.fromkeys(self.domains)
        self.lock = threading.Lock()

    def refresh(self) -> None:
        began = self.clock()
        results = lookup(self.domains, self.bootstrap_url, self.fetch)
        with self.lock:
            self.results = results
            self.polled = began

    def healthy(self) -> bool:
        with self.lock:
            return self.clock() - self.polled <= self.max_age

    def metrics(self, now: float) -> str:
        with self.lock:
            return (
                render_metrics(self.results, now)
                + f"ayeops_rdap_poll_timestamp_seconds {self.polled:.0f}\n"
                + f"ayeops_rdap_poll_max_age_seconds {self.max_age}\n"
            )


def poll_once(exporter: Exporter) -> None:
    try:
        exporter.refresh()
    except Exception as error:
        exporter.log({"event": "poll_crashed", "error": repr(error)})


def run_forever(exporter: Exporter, sleep: Callable[[float], None] = time.sleep) -> None:
    while True:
        poll_once(exporter)
        sleep(exporter.refresh_seconds)


def make_server(exporter: Exporter, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            status = 200
            if self.path == "/health":
                status, body = (200, b"ok\n") if exporter.healthy() else (503, b"stale\n")
            elif self.path == "/metrics":
                body = exporter.metrics(time.time()).encode()
            else:
                self.send_error(404)
                return
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: Any) -> None:
            return

    return ThreadingHTTPServer(("", port), Handler)


def main() -> None:
    domains = [d.strip() for d in os.environ.get("AYE_RDAP_DOMAINS", "").split(",") if d.strip()]
    exporter = Exporter(
        domains,
        os.environ["AYE_RDAP_BOOTSTRAP_URL"],
        refresh_seconds=int(os.environ["AYE_RDAP_REFRESH_SECONDS"]),
    )
    threading.Thread(target=run_forever, args=(exporter,), daemon=True).start()
    make_server(exporter, int(os.environ["AYE_RDAP_PORT"])).serve_forever()


if __name__ == "__main__":
    main()
