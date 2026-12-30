# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A production database that nothing was done to yet, on each engine."""

import selectors
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from pixano.db import default_database_url
from tests.fixtures import deployment
from tests.fixtures.deployment import close_databases, create_database, drop_database, has_postgresql


@pytest.fixture(autouse=True)
def _connections_are_given_back() -> Iterator[None]:
    """A PostgreSQL server takes a hundred connections, and each app that a test leaves behind holds one or more."""
    yield
    close_databases()


@pytest.fixture
def postgresql_url() -> Iterator[str]:
    """The URL of an empty PostgreSQL database, dropped after the test."""
    if not has_postgresql():
        pytest.skip("PIXANO_TEST_DATABASE_URL not set")
    name, url = create_database("pixano_db")
    try:
        yield url
    finally:
        drop_database(name)


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    """The URL of a production database that does not exist yet, or is empty."""
    if request.param == "postgresql":
        return request.getfixturevalue("postgresql_url")
    return default_database_url(tmp_path / "data")


@pytest.fixture
def on_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    """The apps of the test run on SQLite, which holds no job queue, whatever PIXANO_TEST_ENGINE says."""
    monkeypatch.setattr(deployment, "ON_POSTGRESQL", False)


@contextmanager
def _server(serve: Callable[[socket.socket], None]) -> Iterator[int]:
    """The port of a server that gives each connection a thread, and ends them all with the test.

    What a thread fails with, other than a connection that ends, fails the test.
    """

    def accept() -> None:
        with suppress(OSError):
            while True:
                client, _ = listener.accept()
                clients.append(client)
                threading.Thread(target=answer, args=(client,), daemon=True).start()

    def answer(client: socket.socket) -> None:
        try:
            serve(client)
        except OSError:
            pass
        except Exception as error:  # noqa: BLE001 - raised below, in the thread of the test
            errors.append(error)
            client.close()  # whoever waits for an answer is told at once

    errors: list[Exception] = []
    clients: list[socket.socket] = []
    with socket.create_server(("127.0.0.1", 0)) as listener:
        threading.Thread(target=accept, daemon=True).start()
        try:
            yield listener.getsockname()[1]
        finally:
            for client in clients:
                with suppress(OSError):
                    client.shutdown(socket.SHUT_RDWR)
                client.close()
    if errors:
        raise errors[0]


def _open_and_stall(client: socket.socket) -> None:
    """Open the connection as PostgreSQL does, then answer nothing."""

    def message(kind: bytes, body: bytes) -> bytes:
        return kind + struct.pack("!I", len(body) + 4) + body

    client.recv(4096)
    settings = {b"server_version": b"16.0", b"client_encoding": b"UTF8"}
    opened = message(b"R", struct.pack("!I", 0))
    opened += b"".join(message(b"S", name + b"\0" + value + b"\0") for name, value in settings.items())
    client.sendall(opened + message(b"Z", b"I"))


@pytest.fixture
def stalled_url() -> Iterator[str]:
    """A PostgreSQL that opens the connection, then answers no query: a pooler whose own database is gone."""
    with _server(_open_and_stall) as port:
        yield f"postgresql://pixano@127.0.0.1:{port}/pixano?sslmode=disable&gssencmode=disable"


@pytest.fixture
def silent_hosts_url() -> Iterator[str]:
    """Eight hosts that take the connection and never open it: each is given its own time by psycopg."""
    with _server(lambda client: threading.Event().wait(60)) as port:
        hosts, ports = ",".join(["127.0.0.1"] * 8), ",".join([str(port)] * 8)
        yield f"postgresql://pixano@/pixano?host={hosts}&port={ports}&sslmode=disable&gssencmode=disable"


@pytest.fixture
def behind_silent_hosts_url(postgresql_url: str) -> Iterator[Callable[[int], str]]:
    """A PostgreSQL that is the last host of its URL: `behind_silent_hosts_url(2)` puts two silent ones before."""
    target = conninfo_to_dict(postgresql_url)
    with _server(lambda client: threading.Event().wait(60)) as port:

        def behind(silent: int) -> str:
            hosts = ["127.0.0.1"] * silent + [str(target["host"])]
            ports = [str(port)] * silent + [str(target.get("port") or 5432)]
            return make_conninfo(postgresql_url, host=",".join(hosts), port=",".join(ports))

        yield behind


def _relay(client: socket.socket, target: dict[str, object], frozen: threading.Event) -> None:
    """Pass on what a client and PostgreSQL tell each other, but while it is frozen."""
    address = str(target["host"]), int(str(target.get("port") or 5432))
    # Not `select.select`, which refuses the high descriptors of a long run.
    with socket.create_connection(address) as server, selectors.DefaultSelector() as ready:
        ready.register(client, selectors.EVENT_READ, server)
        ready.register(server, selectors.EVENT_READ, client)
        while True:
            for key, _ in ready.select():
                sent = key.fileobj.recv(65536)
                while frozen.is_set():
                    time.sleep(0.01)
                if not sent:
                    return client.shutdown(socket.SHUT_RDWR)
                key.data.sendall(sent)


@pytest.fixture
def freezing_url(postgresql_url: str) -> Iterator[tuple[str, threading.Event]]:
    """A PostgreSQL that answers nothing, and takes no other connection, while the event is set."""
    target = conninfo_to_dict(postgresql_url)
    frozen = threading.Event()

    def serve(client: socket.socket) -> None:
        if frozen.is_set():
            return client.shutdown(socket.SHUT_RDWR)
        _relay(client, target, frozen)

    with _server(serve) as port:
        yield (
            make_conninfo(postgresql_url, host="127.0.0.1", port=port, sslmode="disable", gssencmode="disable"),
            frozen,
        )


@pytest.fixture
def stalled_at_first_url(postgresql_url: str) -> Iterator[Callable[[int], str]]:
    """A PostgreSQL that is back: the connections made before stay stalled, and the later ones answer.

    `stalled_at_first_url(4)` is the URL of one whose first four connections stall.
    """
    target = conninfo_to_dict(postgresql_url)
    to_stall = 0
    lock = threading.Lock()

    def serve(client: socket.socket) -> None:
        nonlocal to_stall
        with lock:
            stalls = to_stall > 0
            to_stall -= 1
        if stalls:
            return _open_and_stall(client)
        _relay(client, target, threading.Event())

    with _server(serve) as port:

        def stall(connections: int) -> str:
            nonlocal to_stall
            to_stall = connections
            return make_conninfo(postgresql_url, host="127.0.0.1", port=port, sslmode="disable", gssencmode="disable")

        yield stall
