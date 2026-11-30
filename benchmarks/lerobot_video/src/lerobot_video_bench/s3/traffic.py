# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Count S3 traffic: a reverse proxy that logs every request between a client and the server.

The question: how many requests and how many bytes does each operation cost on the object store
(a write of the clips, a scan of the metadata, a seek in a video)? The server's own metrics
differ from one S3 implementation to the next; a proxy in front of it counts the same way for
any of them.

The proxy forwards every request unchanged, its ``Host`` header included, so that the client's
SigV4 signature stays valid; it only reads the bodies to count them. It adds latency of its
own, so timing runs go straight to the server and the proxy is used in dedicated traffic runs.
"""

import http.client
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit


_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
_CHUNK = 256 * 1024


@dataclass
class Exchange:
    """One request through the proxy."""

    method: str
    path: str
    range: str | None
    status: int
    bytes_in: int
    bytes_out: int
    started: float
    seconds: float


def _read_chunked(stream) -> bytes:
    parts: list[bytes] = []
    while True:
        size = int(stream.readline().split(b";", 1)[0].strip() or b"0", 16)
        if size == 0:
            while stream.readline() not in (b"\r\n", b"\n", b""):
                pass
            return b"".join(parts)
        parts.append(stream.read(size))
        stream.readline()


class CountingProxy:
    """A threaded reverse proxy that records every exchange."""

    def __init__(self, upstream: str, port: int = 0) -> None:
        """Forward to ``upstream`` (``http://host:port``); listen on ``port`` (0 picks a free one)."""
        parts = urlsplit(upstream)
        self.upstream_host = parts.hostname or "127.0.0.1"
        self.upstream_port = parts.port or 80
        self.exchanges: list[Exchange] = []
        self._lock = threading.Lock()
        proxy = self
        local = threading.local()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - signature of the base class
                return

            def _upstream(self) -> http.client.HTTPConnection:
                connection = getattr(local, "connection", None)
                if connection is None:
                    connection = http.client.HTTPConnection(proxy.upstream_host, proxy.upstream_port, timeout=300)
                    local.connection = connection
                return connection

            def _forward(self) -> None:
                started = time.time()
                t0 = time.perf_counter()
                if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                    body = _read_chunked(self.rfile)
                else:
                    body = self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
                headers = {k: v for k, v in self.headers.items() if k.lower() not in _HOP_BY_HOP}
                if body or self.command in ("PUT", "POST"):
                    headers["Content-Length"] = str(len(body))
                for attempt in range(2):
                    connection = self._upstream()
                    try:
                        connection.request(self.command, self.path, body=body, headers=headers)
                        response = connection.getresponse()
                        break
                    except (http.client.HTTPException, ConnectionError, OSError):
                        connection.close()
                        local.connection = None
                        if attempt:
                            raise
                self.send_response_only(response.status, response.reason)
                length = response.getheader("Content-Length")
                payload = None if length is not None or self.command == "HEAD" else response.read()
                for key, value in response.getheaders():
                    if key.lower() not in _HOP_BY_HOP and not (
                        payload is not None and key.lower() == "content-length"
                    ):
                        self.send_header(key, value)
                if payload is not None:
                    self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                sent = 0
                if self.command != "HEAD":
                    if payload is not None:
                        self.wfile.write(payload)
                        sent = len(payload)
                    else:
                        while chunk := response.read(_CHUNK):
                            self.wfile.write(chunk)
                            sent += len(chunk)
                response.close()
                exchange = Exchange(
                    method=self.command,
                    path=self.path,
                    range=self.headers.get("Range"),
                    status=response.status,
                    bytes_in=len(body),
                    bytes_out=sent,
                    started=started,
                    seconds=time.perf_counter() - t0,
                )
                with proxy._lock:
                    proxy.exchanges.append(exchange)

            do_GET = do_PUT = do_POST = do_DELETE = do_HEAD = _forward  # noqa: N815 - names http.server calls

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self._thread = threading.Thread(target=self.server.serve_forever, name="s3-proxy", daemon=True)

    @property
    def url(self) -> str:
        """Return the address clients should use."""
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self) -> "CountingProxy":
        """Start serving."""
        self._thread.start()
        return self

    def __exit__(self, *exc_info: Any) -> None:
        """Stop serving."""
        self.server.shutdown()
        self.server.server_close()

    def take(self) -> list[Exchange]:
        """Return the exchanges recorded so far, and forget them."""
        with self._lock:
            taken, self.exchanges = self.exchanges, []
        return taken


def totals(exchanges: list[Exchange]) -> dict[str, float]:
    """Sum exchanges: requests and bytes per method, ranged GETs, errors."""
    result: dict[str, float] = {"requests": len(exchanges), "bytes_in": 0, "bytes_out": 0, "errors": 0}
    for exchange in exchanges:
        method = exchange.method.lower()
        result[f"{method}_requests"] = result.get(f"{method}_requests", 0) + 1
        result[f"{method}_bytes_in"] = result.get(f"{method}_bytes_in", 0) + exchange.bytes_in
        result[f"{method}_bytes_out"] = result.get(f"{method}_bytes_out", 0) + exchange.bytes_out
        result["bytes_in"] += exchange.bytes_in
        result["bytes_out"] += exchange.bytes_out
        result["ranged_gets"] = result.get("ranged_gets", 0) + int(method == "get" and exchange.range is not None)
        result["errors"] += int(exchange.status >= 400 and exchange.status != 404)
    return result
