from __future__ import annotations

import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from tests.conftest import WAIT

CUT = b'HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n{"a": 1}'
CUT_CHUNK = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\nff\r\nshort"
NO_ANSWER = b""
NOT_HTTP = b"hello\r\n\r\n"
BROKEN = {"cut": CUT, "cut chunk": CUT_CHUNK, "no answer": NO_ANSWER, "not http": NOT_HTTP}


@contextmanager
def answering(raw: bytes) -> Iterator[str]:
    listener = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                connection, _ = listener.accept()
            except OSError:
                return
            with connection:
                connection.settimeout(WAIT)
                connection.recv(65536)
                connection.sendall(raw)

    threading.Thread(target=serve, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}/"
    finally:
        listener.close()


def refused() -> str:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    return f"http://127.0.0.1:{port}/"
