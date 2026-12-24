from __future__ import annotations

import http.client
import json
import os
import re
import socket
import sys
from collections.abc import Callable, Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

DOCKER_SOCKET = "/var/run/docker.sock"
PROXY_SOCKET = "/run/image-updates/docker.sock"
ALLOWED = re.compile(r"/_ping|/containers/json|/images/sha256:[0-9a-f]{64}/json")
TIMEOUT = 30.0
OWNER_ONLY = 0o177

Answer = tuple[int, bytes]
Docker = Callable[[str], Answer]


def problem(status: int, text: str) -> Answer:
    return status, json.dumps({"message": text}).encode()


def answer(path: str, docker: Docker) -> Answer:
    if ALLOWED.fullmatch(path) is None:
        return problem(403, "only the container list and image inspect by id are allowed")
    try:
        return docker(path)
    except (OSError, http.client.HTTPException) as error:
        return problem(502, f"docker did not answer: {type(error).__name__}")


def handler_for(docker: Docker) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        timeout = TIMEOUT

        def do_GET(self) -> None:
            status, body = answer(self.path, docker)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    return Handler


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, socket_path: str) -> None:
        super().__init__("localhost", timeout=TIMEOUT)
        self.socket_path = socket_path

    def connect(self) -> None:
        if sys.platform == "win32":
            raise OSError("a unix socket needs a unix host")
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.socket_path)


def reader(
    socket_path: str, connect: Callable[[str], http.client.HTTPConnection] = UnixConnection
) -> Docker:
    def get(path: str) -> Answer:
        connection = connect(socket_path)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    return get


class UnixServer(ThreadingHTTPServer):
    address_family = getattr(socket, "AF_UNIX", socket.AF_INET)

    def server_bind(self) -> None:
        self.socket.bind(self.server_address)
        self.server_name = "image-updates-proxy"
        self.server_port = 0


def listen(path: Path, docker: Docker) -> ThreadingHTTPServer:
    if sys.platform == "win32":
        raise OSError("a unix socket needs a unix host")
    address: Any = str(path)
    path.unlink(missing_ok=True)
    before = os.umask(OWNER_ONLY)
    try:
        return UnixServer(address, handler_for(docker))
    finally:
        os.umask(before)


def healthy(docker: Docker) -> bool:
    status, _ = answer("/_ping", docker)
    return status == 200


def main(argv: Sequence[str] = sys.argv, environ: Mapping[str, str] = os.environ) -> int:
    path = environ.get("AYE_IMAGES_PROXY_SOCKET", PROXY_SOCKET)
    if list(argv[1:]) == ["health"]:
        return 0 if healthy(reader(path)) else 1
    docker = reader(environ.get("AYE_IMAGES_DOCKER_SOCKET", DOCKER_SOCKET))
    listen(Path(path), docker).serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
