# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A connection to PostgreSQL, made to the first host of the URL that answers.

psycopg tries the hosts of a URL one after the other, and the addresses of a host too, each for 2 s at
least. Whoever waits less than that in all never gets past a first host that is gone, however often they
try again. Here each has its share of the time before the next one is tried too.
"""

import os
import random
import socket
import threading
import time
from collections import deque
from ipaddress import ip_address
from queue import Empty, SimpleQueue

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo


ENDED = "its time is up"

_ATTEMPTS = threading.BoundedSemaphore(128)
"""The attempts that a process makes at once, those that nobody waits for any more included."""


class Connecting:
    """A connection to PostgreSQL that is being made.

    Each attempt runs in a thread, which closes what comes too late: nothing else can leave behind a host
    that does not answer, or the search for a name.
    """

    def __init__(self, url: str, timeout_s: int) -> None:
        """Try nothing yet.

        Args:
            url: The database.
            timeout_s: The time in which every address is tried, and how long each one may take. Also,
                where the system knows it (Linux), how long a host that vanishes once connected may.
                Whatever the URL sets: it could hold a caller for minutes.
        """
        self._url = url
        self._timeout_s = timeout_s
        self._outcomes: SimpleQueue[psycopg.Connection | list[str] | BaseException] = SimpleQueue()
        self._over = False
        self._lock = threading.Lock()

    def give_up(self) -> None:
        """Have `result` fail now, from another thread."""
        self._outcomes.put(_GivenUp())

    def result(self) -> psycopg.Connection:
        """Wait for the connection.

        The hosts are tried in the order of the URL. The next one is tried when the last one failed, or
        did not answer in its share of the time. An attempt that is only slow goes on meanwhile.

        Raises:
            psycopg.Error: No host answers, or it was given up.
        """
        waiting = deque(_each_host(self._url))
        running = 0
        errors: list[BaseException] = []
        next_at = time.monotonic()
        deadline = next_at + self._timeout_s
        try:
            while waiting or running:
                now = time.monotonic()
                if waiting and now >= next_at:
                    self._start(waiting.popleft())
                    running += 1
                    next_at = now + max(0.0, deadline - now) / (len(waiting) + 1)
                    continue
                try:
                    outcome = self._outcomes.get(timeout=next_at - now if waiting else None)
                except Empty:
                    continue
                if isinstance(outcome, _GivenUp):
                    raise psycopg.OperationalError(ENDED)
                running -= 1
                next_at = now
                if isinstance(outcome, list):
                    waiting.extendleft(reversed(outcome))
                elif isinstance(outcome, BaseException):
                    errors.append(outcome)
                else:
                    return outcome
        finally:
            with self._lock:
                self._over = True
            while not self._outcomes.empty():
                _close(self._outcomes.get())
        if len(errors) == 1:
            raise errors[0]
        raise psycopg.OperationalError("; ".join(str(error) for error in errors))

    def _start(self, conninfo: str) -> None:
        slots = _ATTEMPTS
        if not slots.acquire(blocking=False):
            self._outcomes.put(psycopg.OperationalError("too many connections are still being made"))
            return
        try:
            threading.Thread(
                target=self._attempt, args=(conninfo, slots), name="pixano-database-connect", daemon=True
            ).start()
        except RuntimeError as error:
            slots.release()
            self._outcomes.put(psycopg.OperationalError(str(error)))

    def _attempt(self, conninfo: str, slots: threading.BoundedSemaphore) -> None:
        outcome: psycopg.Connection | list[str] | BaseException
        try:
            outcome = _each_address(conninfo) or psycopg.connect(
                conninfo,
                connect_timeout=self._timeout_s,
                tcp_user_timeout=self._timeout_s * 1000,
                # Whatever the environment, or the database, has a connection ask for: another may give bytes for text.
                client_encoding="UTF8",
            )
        except BaseException as error:  # noqa: BLE001 - for who waits, if anyone still does
            outcome = error
        finally:
            slots.release()
        with self._lock:
            if not self._over:
                self._outcomes.put(outcome)
                return
        _close(outcome)


class _GivenUp(Exception):
    """Nobody waits for the connection any more."""


def _close(outcome: psycopg.Connection | list[str] | BaseException) -> None:
    if not isinstance(outcome, (list, BaseException)):
        outcome.close()


def _setting(params: dict[str, object], name: str) -> str:
    """A setting of the connection, which the environment gives (`PGHOST`) when the URL does not.

    One that the URL gives empty is given: PostgreSQL then ignores the environment.
    """
    return str(params[name]) if name in params else os.environ.get(f"PG{name.upper()}", "")


def _each_host(url: str) -> list[str]:
    """The URL of each host of a URL, in the order to try them.

    What differs between them is set, and nothing else: a setting that is empty is not one that is absent.
    """
    params = conninfo_to_dict(url)
    given = {name: _setting(params, name) for name in ("host", "hostaddr", "port")}
    lists = {name: value.split(",") for name, value in given.items() if value}
    count = max(len(lists.get("host", [])), len(lists.get("hostaddr", [])))
    if len(lists.get("port", [])) == 1:
        lists["port"] *= count  # the port of every host
    if count <= 1 or any(len(values) != count for values in lists.values()):
        return [url]  # psycopg says which list has too few
    each = [make_conninfo(url, **dict(zip(lists, values))) for values in zip(*lists.values())]
    return _balanced(params, each)


def _each_address(conninfo: str) -> list[str]:
    """The URL of each address of a host that is given by its name. None for one that needs no search."""
    params = conninfo_to_dict(conninfo)
    host = _setting(params, "host")
    if not host or host[0] in "/@" or "," in host or _setting(params, "hostaddr") or _is_address(host):
        return []
    try:
        found = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as error:
        raise psycopg.OperationalError(f"failed to resolve host {host!r}: {error}") from None
    addresses = dict.fromkeys(str(address[0]) for *_, address in found)
    # The name stays: it is what the certificate of the server is checked against.
    return _balanced(params, [make_conninfo(conninfo, hostaddr=address) for address in addresses])


def _balanced(params: dict[str, object], each: list[str]) -> list[str]:
    """In a random order when the load is to be shared.

    The hosts are drawn, then the addresses of each: libpq has it so, where psycopg draws them all at once.
    """
    if params.get("load_balance_hosts", os.environ.get("PGLOADBALANCEHOSTS")) == "random":
        random.shuffle(each)
    return each


def _is_address(host: str) -> bool:
    try:
        ip_address(host)
    except ValueError:
        return False
    return True
