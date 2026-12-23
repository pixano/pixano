# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import socket
import threading
import time
from collections.abc import Callable, Iterator
from unittest.mock import Mock

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

from pixano.db.hosts import Connecting


TWO_HOSTS = "postgresql://pixano:secret@10.0.0.1,10.0.0.2/pixano"


class _Hosts:
    """Stands for the network: what each address does when it is asked for a connection."""

    def __init__(self) -> None:
        self.does: dict[str, Callable[[], Mock]] = {}
        self.asked: list[dict[str, object]] = []
        self.end = threading.Event()

    def connect(self, conninfo: str, **_: object) -> Mock:
        params = conninfo_to_dict(conninfo)
        self.asked.append(params)
        return self.does[str(params.get("hostaddr") or params["host"])]()

    def addresses(self) -> list[object]:
        return [params.get("hostaddr") or params["host"] for params in self.asked]

    def silent(self) -> Mock:
        self.end.wait(10)
        raise psycopg.OperationalError("timeout expired")

    @staticmethod
    def refuses() -> Mock:
        raise psycopg.OperationalError("connection refused")


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Hosts]:
    made = _Hosts()
    monkeypatch.setattr(psycopg, "connect", made.connect)
    yield made
    made.end.set()


def _after(seconds: float, connection: Mock) -> Callable[[], Mock]:
    def connect() -> Mock:
        time.sleep(seconds)
        return connection

    return connect


def test_the_first_host_is_the_only_one_asked_when_it_answers(network: _Hosts) -> None:
    first = Mock()
    network.does = {"10.0.0.1": _after(0.1, first)}

    assert Connecting(TWO_HOSTS, 2).result() is first
    assert network.addresses() == ["10.0.0.1"]


def test_the_next_one_is_asked_at_once_when_the_first_refuses(network: _Hosts) -> None:
    second = Mock()
    network.does = {"10.0.0.1": network.refuses, "10.0.0.2": lambda: second}

    started = time.monotonic()
    assert Connecting(TWO_HOSTS, 5).result() is second
    assert time.monotonic() - started < 1


def test_a_first_host_that_is_only_slow_still_counts(network: _Hosts) -> None:
    """The second one is asked beside it, and is silent: the time of the first did not begin again."""
    first = Mock()
    network.does = {"10.0.0.1": _after(0.8, first), "10.0.0.2": network.silent}

    started = time.monotonic()
    assert Connecting(TWO_HOSTS, 1).result() is first
    assert time.monotonic() - started < 1.2
    assert network.addresses() == ["10.0.0.1", "10.0.0.2"]


def test_the_connection_that_comes_second_is_closed(network: _Hosts) -> None:
    first, second = Mock(), Mock()
    network.does = {"10.0.0.1": _after(0.8, first), "10.0.0.2": lambda: second}

    assert Connecting(TWO_HOSTS, 1).result() is second

    deadline = time.monotonic() + 5
    while not first.close.called:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert not second.close.called


def test_every_address_of_a_name_is_tried(network: _Hosts, monkeypatch: pytest.MonkeyPatch) -> None:
    """A name that has an address of each family, the first of which leads nowhere."""
    found = [(None, None, None, "", (address, 0)) for address in ("fd00::1", "10.0.0.2", "10.0.0.2")]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: found)
    second = Mock()
    network.does = {"fd00::1": network.silent, "10.0.0.2": lambda: second}

    assert Connecting("postgresql://pixano@db.example:5433/pixano?sslmode=verify-full", 1).result() is second
    assert network.addresses() == ["fd00::1", "10.0.0.2"]
    # The name is still there, for the certificate, and so is the rest of the URL.
    assert network.asked[1]["host"] == "db.example"
    assert (network.asked[1]["port"], network.asked[1]["sslmode"]) == ("5433", "verify-full")


def test_a_name_that_does_not_resolve_is_passed_over(network: _Hosts, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_such_name(*_: object, **__: object) -> None:
        raise socket.gaierror("no such name")

    monkeypatch.setattr(socket, "getaddrinfo", no_such_name)
    second = Mock()
    network.does = {"10.0.0.2": lambda: second}

    assert Connecting("postgresql://gone.example,10.0.0.2/pixano", 5).result() is second


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("postgresql://10.0.0.1,10.0.0.2/pixano", [("10.0.0.1", None), ("10.0.0.2", None)]),
        ("postgresql://10.0.0.1:1,10.0.0.2:2/pixano", [("10.0.0.1", "1"), ("10.0.0.2", "2")]),
        ("postgresql:///pixano?host=10.0.0.1,10.0.0.2&port=5433", [("10.0.0.1", "5433"), ("10.0.0.2", "5433")]),
        ("postgresql:///pixano?hostaddr=10.0.0.1,10.0.0.2&port=1,2", [("10.0.0.1", "1"), ("10.0.0.2", "2")]),
        ("postgresql:///pixano?host=/run/a,/run/b", [("/run/a", None), ("/run/b", None)]),
        ("postgresql:///pixano", [("10.0.0.1", "1"), ("10.0.0.2", "2")]),
    ],
    ids=["no port", "a port each", "one port", "addresses", "sockets", "the environment"],
)
def test_each_host_has_its_port(
    network: _Hosts, monkeypatch: pytest.MonkeyPatch, url: str, expected: list[tuple[str, str | None]]
) -> None:
    if url == "postgresql:///pixano":
        monkeypatch.setenv("PGHOST", "10.0.0.1,10.0.0.2")
        monkeypatch.setenv("PGPORT", "1,2")
    network.does = {host: network.refuses for host, _ in expected}

    with pytest.raises(psycopg.OperationalError):
        Connecting(url, 2).result()

    assert list(zip(network.addresses(), [params.get("port") for params in network.asked])) == expected


def test_the_error_tells_of_every_host_and_not_of_the_password(network: _Hosts) -> None:
    network.does = dict.fromkeys(["10.0.0.1", "10.0.0.2"], network.refuses)

    with pytest.raises(psycopg.OperationalError) as refused:
        Connecting(TWO_HOSTS, 2).result()

    assert str(refused.value).count("connection refused") == 2
    assert "secret" not in str(refused.value)


def test_lists_that_do_not_match_are_an_error() -> None:
    with pytest.raises(psycopg.Error):
        Connecting("postgresql:///pixano?host=127.0.0.1,127.0.0.1,127.0.0.1&port=1,2", 2).result()
