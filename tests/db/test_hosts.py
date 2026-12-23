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
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from sqlalchemy import text

from pixano.db import Database, set_up_database
from pixano.db.engine import fetch_value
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
        ("postgresql://10.0.0.1,10.0.0.2/pixano", [("10.0.0.1", ""), ("10.0.0.2", "")]),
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


@pytest.mark.parametrize("host", ["db.example", "10.0.0.1,10.0.0.2", "one.example,two.example"])
def test_the_other_settings_stay_as_they_are_given(
    network: _Hosts, monkeypatch: pytest.MonkeyPatch, host: str
) -> None:
    """An empty one above all: it is what keeps the one of the environment out."""
    found = [(None, None, None, "", (address, 0)) for address in ("10.0.0.1", "10.0.0.2")]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: found)
    network.does = dict.fromkeys(["10.0.0.1", "10.0.0.2"], network.refuses)
    names = [option.keyword.decode() for option in psycopg.pq.Conninfo.get_defaults()]
    others = [name for name in names if name not in ("host", "hostaddr", "port", "load_balance_hosts")]
    # Each one is given, empty and absent in turn.
    for turn in range(3):
        kinds = {name: (number + turn) % 3 for number, name in enumerate(others)}
        settings = {name: "it's given" if kind else "" for name, kind in kinds.items() if kind < 2}
        network.asked.clear()

        with pytest.raises(psycopg.OperationalError):
            Connecting(make_conninfo("", host=host, **settings), 2).result()

        assert len(network.asked) >= 2
        for asked in network.asked:
            assert {name: value for name, value in asked.items() if name in others} == settings


@pytest.mark.parametrize(
    "url", ["postgresql://10.0.0.1,10.0.0.2/pixano?port=", "postgresql://db.example/pixano?port="]
)
def test_an_empty_port_is_not_the_one_of_the_environment(
    network: _Hosts, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    found = [(None, None, None, "", (address, 0)) for address in ("10.0.0.1", "10.0.0.2")]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: found)
    monkeypatch.setenv("PGPORT", "6000")
    network.does = dict.fromkeys(["10.0.0.1", "10.0.0.2"], network.refuses)

    with pytest.raises(psycopg.OperationalError):
        Connecting(url, 2).result()

    assert [asked["port"] for asked in network.asked] == ["", ""]


def test_an_empty_host_is_not_the_one_of_the_environment(network: _Hosts, monkeypatch: pytest.MonkeyPatch) -> None:
    """It is the socket of this machine."""
    monkeypatch.setenv("PGHOST", "10.0.0.1,10.0.0.2")
    network.does = {"": network.refuses}

    with pytest.raises(psycopg.OperationalError):
        Connecting("postgresql:///pixano?host=", 2).result()

    assert network.addresses() == [""]


@pytest.mark.parametrize("hosts", [1, 2], ids=["a name", "two hosts"])
@pytest.mark.parametrize("options", [None, "", "-c search_path=tenant_b"], ids=["absent", "empty", "given"])
def test_the_schema_is_the_one_that_psycopg_finds(
    postgresql_url: str, monkeypatch: pytest.MonkeyPatch, hosts: int, options: str | None
) -> None:
    """What `pixano init` makes must be where every other reader of the same URL looks."""
    with psycopg.connect(postgresql_url, autocommit=True) as connection:
        connection.execute("CREATE SCHEMA tenant_a")
        connection.execute("CREATE SCHEMA tenant_b")
    host = str(conninfo_to_dict(postgresql_url)["host"]).replace("127.0.0.1", "localhost")
    url = make_conninfo(postgresql_url, host=",".join([host] * hosts), options=options)
    monkeypatch.setenv("PGOPTIONS", "-c search_path=tenant_a")
    database = Database(url, create=True)

    set_up_database(database)

    with psycopg.connect(url) as connection:
        expected = connection.execute("SELECT current_schema()").fetchone()
        found = connection.execute("SELECT schemaname FROM pg_tables WHERE tablename = 'alembic_version'").fetchall()
    with database.read() as connection:
        assert connection.scalar(text("SELECT current_schema()")) == expected[0]
    assert fetch_value(url, "SELECT current_schema()", timeout_s=2) == expected[0]
    assert found == [expected]
    database.close()


def test_lists_that_do_not_match_are_an_error() -> None:
    with pytest.raises(psycopg.Error, match="could not match 2 port numbers"):
        Connecting("postgresql:///pixano?host=127.0.0.1,127.0.0.1,127.0.0.1&port=1,2", 2).result()


@pytest.mark.parametrize("given", ["the URL", "the environment"])
def test_the_load_is_shared_between_the_addresses_of_a_name(
    network: _Hosts, monkeypatch: pytest.MonkeyPatch, given: str
) -> None:
    found = [(None, None, None, "", (address, 0)) for address in ("10.0.0.1", "10.0.0.2")]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: found)
    network.does = {"10.0.0.1": Mock, "10.0.0.2": Mock}
    url = "postgresql://db.example/pixano?sslmode=verify-full"
    if given == "the URL":
        url += "&load_balance_hosts=random"
    else:
        monkeypatch.setenv("PGLOADBALANCEHOSTS", "random")

    for _ in range(64):
        Connecting(url, 2).result()

    assert set(network.addresses()) == {"10.0.0.1", "10.0.0.2"}
    assert {asked["host"] for asked in network.asked} == {"db.example"}


@pytest.mark.parametrize("policy", ["", "&load_balance_hosts=", "&load_balance_hosts=disable"])
def test_nor_is_it_when_nobody_asks(network: _Hosts, monkeypatch: pytest.MonkeyPatch, policy: str) -> None:
    found = [(None, None, None, "", (address, 0)) for address in ("10.0.0.1", "10.0.0.2")]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: found)
    network.does = {"10.0.0.1": Mock, "10.0.0.2": Mock}
    if policy:
        monkeypatch.setenv("PGLOADBALANCEHOSTS", "random")

    for _ in range(32):
        Connecting(f"postgresql://db.example/pixano?user=pixano{policy}", 2).result()

    assert set(network.addresses()) == {"10.0.0.1"}


def test_the_load_is_shared_between_hosts_and_their_addresses(
    network: _Hosts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The addresses of a host stay together, as PostgreSQL's own client has it."""
    addresses = {"one.example": ("10.0.0.1", "10.0.0.2"), "two.example": ("10.0.0.3", "10.0.0.4")}
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda host, *_, **__: [(None, None, None, "", (a, 0)) for a in addresses[host]]
    )
    network.does = dict.fromkeys([a for each in addresses.values() for a in each], network.refuses)
    orders = set()
    for _ in range(200):
        network.asked.clear()
        with pytest.raises(psycopg.OperationalError):
            Connecting("postgresql://one.example,two.example/pixano?load_balance_hosts=random", 2).result()
        orders.add(tuple(network.addresses()))

    assert len(orders) == 8
    assert all({order[0], order[1]} in ({"10.0.0.1", "10.0.0.2"}, {"10.0.0.3", "10.0.0.4"}) for order in orders)
