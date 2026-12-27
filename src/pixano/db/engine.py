# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A deployment's production database, and the connections to it, on PostgreSQL or SQLite."""

import os
import re
import socket
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from functools import cached_property
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote, unquote

import psycopg
from psycopg.conninfo import conninfo_to_dict
from s3path import S3Path
from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.exc import DBAPIError, DisconnectionError, IntegrityError, OperationalError
from sqlalchemy.pool import QueuePool

from .hosts import ENDED, Connecting


DATABASE_URL_VARIABLE = "PIXANO_DATABASE_URL"

_SQLITE_PREFIX = "sqlite:///"

CONNECT_TIMEOUT_S = 5
"""The time in which every host of PostgreSQL is tried, and how long each may take, whatever the URL sets:
one that drops packets would otherwise hold a server that starts, or a command, for minutes."""

SQLITE_LOCK_TIMEOUT_S = 30
"""How long a transaction waits for the one that writes the SQLite file: a file has one writer."""

POOL_SIZE = 5
"""The connections a process holds at most (ARCH-10)."""

_REPLACED = "another file took the place of the production database"

_WRITES = "pixano_writes"
_WAIT_S = "pixano_wait_s"

_STATEMENT_FLOOR_S = 1.0
"""The least time a statement is given in a transaction whose wait is bounded: a sound database may
take that long to answer."""


DATABASE_FAILED = "the production database does not answer, or cannot serve this release: the server's log says why"
"""What is told to somebody who is not the operator: the error itself can name a host, or a file."""


class ProductionDatabaseError(RuntimeError):
    """The production database cannot be used. The message is for an operator to read (`DATABASE_FAILED`)."""


class DatabaseUnreachableError(ProductionDatabaseError):
    """The database does not answer. It may, later."""


class DatabaseNotReadyError(ProductionDatabaseError):
    """The database cannot serve this release as it is, and waiting changes nothing."""


def is_sqlite(url: str) -> bool:
    """Whether a database URL names a SQLite file rather than a PostgreSQL server."""
    return url.startswith("sqlite:")


def default_database_url(data_dir: Path | S3Path) -> str:
    """The SQLite file of a deployment that configures no database.

    Args:
        data_dir: The deployment's data directory.

    Returns:
        The file's URL.

    Raises:
        ValueError: The data directory is not local, and a SQLite file must be.
    """
    if isinstance(data_dir, S3Path):
        raise ValueError(
            f"A data directory on S3 cannot hold the production database: set {DATABASE_URL_VARIABLE} "
            "to a PostgreSQL database."
        )
    path = Path(data_dir).absolute() / "pixano.sqlite"
    # The bytes of the name: the system takes some that are no text.
    return _SQLITE_PREFIX + quote(os.fsencode(path.as_posix()), safe="/:")


def _names_a_server(url: str) -> bool:
    """Whether psycopg reads a URL of PostgreSQL as it is meant.

    A password whose special characters are not encoded ends at the first `@` or `/`. The rest is read as a host, a
    port or the name of the database, which never answer, and which the errors name. The `@` that was to end it is
    then left behind.
    """
    try:
        ports = str(conninfo_to_dict(url).get("port") or "").split(",")
    except psycopg.Error:  # its message quotes the URL
        return False
    given = re.match(r"postgres(?:ql)?://(?:[^@/]*@)?([^?]*)", url)
    return not (given and "@" in given[1]) and all(not port or port.strip().isdecimal() for port in ports)


def _sqlite_path(url: str) -> Path:
    return Path(unquote(url[len(_SQLITE_PREFIX) :], errors="surrogateescape"))


def _sqlite_uri(path: Path, *, create: bool = False) -> str:
    """What opens a SQLite file, which is made only on request."""
    # In full: in a shorter URI, `//data/file` names a server.
    return f"{path.absolute().as_uri()}?mode={'rwc' if create else 'rw'}"


class _Connections:
    """Connections to PostgreSQL that another thread can end, since one can stall for good.

    One that is being made is left behind (`Connecting`). One that is made cannot be closed while a thread
    waits on it, but its socket can be shut down. That is done through a second descriptor: the
    connection's own may be closed, and be another file by then.

    Attributes:
        ended: Whether they were ended. A new one is refused then, until `clear`.
    """

    def __init__(self) -> None:
        self.ended = False
        self._making: set[Connecting] = set()
        self._sockets: dict[psycopg.Connection, socket.socket] = {}
        self._limit: object | None = None
        self._lock = threading.Lock()

    def connect(self, url: str, timeout_s: int) -> psycopg.Connection:
        """Make a connection.

        Args:
            url: The database.
            timeout_s: The time in which every host is tried, as for `Connecting`.

        Raises:
            psycopg.Error: No connection can be made, or it was ended meanwhile.
        """
        connecting = Connecting(url, timeout_s)
        with self._lock:
            if self.ended:
                raise psycopg.OperationalError(ENDED)
            self._making.add(connecting)
        try:
            connection = connecting.result()
        finally:
            with self._lock:
                self._making.discard(connecting)
        with self._lock:
            if self.ended:
                connection.close()
                raise psycopg.OperationalError(ENDED)
            self._sockets[connection] = socket.fromfd(connection.fileno(), socket.AF_INET, socket.SOCK_STREAM)
        return connection

    def forget(self, connection: psycopg.Connection) -> None:
        """Let go of a connection that is being closed."""
        with self._lock:
            if connection in self._sockets:
                self._sockets.pop(connection).close()

    def end(self, limit: object | None = None) -> None:
        """End them all. With a time limit, only if that one still runs."""
        with self._lock:
            if limit is not None and limit is not self._limit:
                return
            self.ended = True
            for connecting in self._making:
                connecting.give_up()
            for twin in self._sockets.values():
                with suppress(OSError):
                    twin.shutdown(socket.SHUT_RDWR)

    @contextmanager
    def time_limit(self, seconds: float) -> Iterator[Callable[[], bool]]:
        """End them all after a time, unless the block ends first, or lifts the limit.

        The block is given what lifts it, which returns False when the time was up already.
        """

        def lift() -> bool:
            with self._lock:
                self._limit = None
                return not self.ended

        self._limit = limit = object()
        timer = threading.Timer(seconds, self.end, (limit,))
        timer.daemon = True
        timer.start()
        try:
            yield lift
        finally:
            timer.cancel()
            lift()

    def clear(self) -> None:
        """Close those that are left, and accept new ones."""
        with self._lock:
            while self._sockets:
                connection, twin = self._sockets.popitem()
                connection.close()
                twin.close()
            self.ended = False


class Database:
    """The production database of a deployment.

    Nothing connects before the first transaction. A SQLite file that is missing is never created,
    except by `pixano init` (`create`): opened like any other, it would hide that it was lost.

    The SQLite file that is opened first is the only one: what was read in it, the version of its schema
    above all, says nothing of a file that takes its place. `pixano init` goes on with the new one, since
    it reads the version again in each transaction.
    """

    def __init__(self, url: str, *, create: bool = False) -> None:
        """Name a database.

        Args:
            url: `postgresql://…`, given to psycopg as it is, or `sqlite:///<path>`.
            create: Create the SQLite file, and its directory, when they are missing.

        Raises:
            DatabaseNotReadyError: The URL cannot be read.
        """
        self.url = url
        self._create = create
        self._connections = _Connections()
        self._deadline: float | None = None
        self._file: tuple[int, int] | None = None
        self._was_replaced = False
        if self.is_sqlite and not url.startswith(_SQLITE_PREFIX):
            raise DatabaseNotReadyError(f"{DATABASE_URL_VARIABLE} names no SQLite file: expected sqlite:///<path>")
        if not self.is_sqlite and not _names_a_server(url):
            raise DatabaseNotReadyError(
                f"{DATABASE_URL_VARIABLE} cannot be read: expected postgresql://user:password@host:5432/name, "
                "with the special characters of the password encoded"
            )

    @property
    def is_sqlite(self) -> bool:
        """Whether the engine is SQLite."""
        return is_sqlite(self.url)

    @property
    def sqlite_path(self) -> Path | None:
        """The database's file, on SQLite."""
        return _sqlite_path(self.url) if self.is_sqlite else None

    @cached_property
    def engine(self) -> Engine:
        """The SQLAlchemy engine, with its pool of connections."""
        # Each driver is given its own address, rather than let SQLAlchemy read the URL: the worker
        # hands the same value to psycopg, and one variable must mean the same to both.
        options: dict[str, Any] = {}
        if self.is_sqlite:
            dialect, connect = "sqlite+pysqlite://", self._connect_sqlite
        else:
            dialect, connect = "postgresql+psycopg://", self._connect_postgresql
            # Whatever the server's default: whoever waited for a lock must see what its holder did. Who only
            # reads waits for none (`read`).
            options["isolation_level"] = "READ COMMITTED"
        engine = create_engine(
            dialect,
            creator=connect,
            poolclass=QueuePool,
            pool_size=POOL_SIZE,
            max_overflow=0,
            pool_pre_ping=True,
            **options,
        )
        if self.is_sqlite:
            event.listen(engine, "begin", _begin_sqlite)
            event.listen(engine, "checkout", self._refuse_a_stale_one)
        else:
            event.listen(engine, "close", lambda connection, _: self._connections.forget(connection))
        return engine

    def _connect_sqlite(self) -> sqlite3.Connection:
        path = self.sqlite_path
        assert path is not None
        if self._create:
            path.parent.mkdir(parents=True, exist_ok=True)
        before = _identity(path)
        # Asked before and after: the right may come or go meanwhile. A file that is made now is written.
        may_write = before is None or os.access(path, os.W_OK)
        connection = sqlite3.connect(
            _sqlite_uri(path, create=self._create),
            uri=True,
            timeout=SQLITE_LOCK_TIMEOUT_S,
            # The driver starts no transaction of its own (`_begin_sqlite` does): it starts none before
            # a CREATE or an ALTER, which would each be committed alone.
            isolation_level=None,
            check_same_thread=False,
            factory=_SqliteConnection,
        )
        connection.file = _identity(path)
        connection.only_reads = not (may_write and os.access(path, os.W_OK))
        if self._file is None or self._create:
            self._file = connection.file
        if self._was_replaced or connection.file != self._file or before not in (None, connection.file):
            connection.close()
            raise sqlite3.OperationalError(_REPLACED)
        # A migration that rebuilds a table drops the old one, which would delete the rows that refer to
        # it: the connection that migrates leaves the keys unchecked, as SQLite asks.
        if not self._create:
            connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _connect_postgresql(self) -> psycopg.Connection:
        connection = self._connections.connect(self.url, CONNECT_TIMEOUT_S)
        if connection.info.parameter_status("server_encoding") == "SQL_ASCII":
            self._connections.forget(connection)
            connection.close()
            raise DatabaseNotReadyError(
                "the production database cannot be used: its encoding is SQL_ASCII, which says nothing of its text. "
                "Pixano needs a database in UTF8"
            )
        return connection

    def _refuse_a_stale_one(self, connection: "_SqliteConnection", *_: object) -> None:
        """Have the pool let go of a connection that is not to be used any more, and connect again.

        Its file is no longer at the path, or it only reads a file that can be written by now.
        """
        path = self.sqlite_path
        assert path is not None
        if not _is_at(connection.file, path):
            # For good: the system may give the number of a file that nobody holds to another.
            self._was_replaced = not self._create
            raise DisconnectionError(_REPLACED)
        if connection.only_reads and os.access(path, os.W_OK):
            raise DisconnectionError("the production database was opened when there was no right to write it")

    def _require_same_file(self, connection: Connection) -> None:
        path = self.sqlite_path
        if path is not None:
            opened = cast(_SqliteConnection, connection.connection.dbapi_connection)
            if not _is_at(opened.file, path):
                raise DatabaseUnreachableError(_REPLACED)

    def is_same_file(self) -> bool:
        """Whether the file that was opened is still the one at the path. Always, on PostgreSQL.

        Asked before `close`: the system may give the number of a file that nobody holds to another.
        """
        path = self.sqlite_path
        return path is None or (not self._was_replaced and _is_at(self._file, path))

    @contextmanager
    def read(self, *, wait_s: float | None = None) -> Iterator[Connection]:
        """A transaction that only reads, and that reads one state: what others commit meanwhile is not in it.

        Args:
            wait_s: As for `write`.

        Raises:
            DatabaseUnreachableError: The database does not answer.
        """
        with self._transaction(writes=False, wait_s=wait_s) as connection:
            yield connection

    @contextmanager
    def write(self, *, wait_s: float | None = None) -> Iterator[Connection]:
        """A transaction that writes, committed when the block ends without error.

        On SQLite it takes the file's one write lock from its start. One that took it after a read
        would fail, without waiting, when another wrote in between.

        Args:
            wait_s: How long to wait for a lock that another holds, until `stop_bounding`. On
                PostgreSQL this bounds each statement too. None: the usual time of the engine.

        Raises:
            DatabaseUnreachableError: The database does not answer.
        """
        with self._transaction(writes=True, wait_s=wait_s) as connection:
            yield connection

    @contextmanager
    def _transaction(self, *, writes: bool, wait_s: float | None = None) -> Iterator[Connection]:
        options: dict[str, Any] = {_WRITES: writes, _WAIT_S: self._within_limit(wait_s)}
        if not writes and not self.is_sqlite:
            options["isolation_level"] = "REPEATABLE READ"
        try:
            with self.engine.connect().execution_options(**options) as connection, connection.begin():
                if wait_s is not None and not self.is_sqlite:
                    _bound_postgresql(connection, wait_s)
                # Once it has waited for its lock, and again before it is committed: what is read or
                # written in a file that is no longer the database counts for nothing.
                self._require_same_file(connection)
                yield connection
                self._require_same_file(connection)
                if self._deadline is not None:
                    # The commit waits too, for those who read.
                    _wait_on_sqlite(connection, max(0.0, self._deadline - time.monotonic()))
        except OperationalError as error:
            self._require_usable_file(writes=writes)
            raise DatabaseUnreachableError(f"the production database does not answer: {error.orig}") from error
        except IntegrityError:
            raise  # the caller's to answer: a row that another wrote first
        except DBAPIError as error:
            raise DatabaseNotReadyError(f"the production database cannot be used: {error.orig}") from error

    def require_writable(self) -> None:
        """Refuse a SQLite file that this user may not write, for whoever first writes elsewhere what it is to tell.

        Raises:
            DatabaseNotReadyError: There is no right to write the file, or its folder. Waiting changes nothing.
        """
        self._require_usable_file(writes=True)

    def _require_usable_file(self, *, writes: bool) -> None:
        """Refuse what waiting does not change: a folder in place of the SQLite file, or a file not to be written."""
        path = self.sqlite_path
        if path is None:
            return
        if os.path.isdir(path):  # Docker makes one where it is to mount a file that is missing
            raise DatabaseNotReadyError(f"the production database cannot be used: {path} is a folder")
        for needed in (path, path.parent) if writes else ():  # SQLite writes its journal beside the file
            if os.path.exists(needed) and not os.access(needed, os.W_OK):
                raise DatabaseNotReadyError(f"the production database cannot be used: no right to write {needed}")

    def _within_limit(self, wait_s: float | None) -> float | None:
        """How long to wait for a lock, in what is left of the time limit on SQLite."""
        if self._deadline is None:
            return wait_s
        left_s = max(0.0, self._deadline - time.monotonic())
        return left_s if wait_s is None else min(wait_s, left_s)

    def interrupt(self) -> None:
        """End what the database is asked, from another thread: a connection can stall for good.

        The transaction in progress fails with `DatabaseUnreachableError`, and so does the next one. On
        SQLite nothing stalls: a transaction waits for its lock no longer than it is told.
        """
        self._connections.end()

    @contextmanager
    def time_limit(self, seconds: float) -> Iterator[Callable[[], None]]:
        """Give all that the block asks one time: connections that stall, and on SQLite every lock.

        The block is given what lifts the limit: what follows takes the time it needs. The limit is
        lifted, or the block fails, never both. On SQLite the time only bounds the waits for a lock, the
        one thing that takes long there: a transaction that finds the file free goes on.

        Args:
            seconds: The time, for all that the block asks.

        Raises:
            DatabaseUnreachableError: The time is up. The next transaction opens a new connection.
        """
        if self.is_sqlite:

            def forget() -> None:
                self._deadline = None

            self._deadline = time.monotonic() + seconds
            try:
                yield forget
            finally:
                forget()
            return
        too_late = f"the production database does not answer: nothing within {seconds:.3g} s"

        def lift() -> None:
            if not lift_limit():
                raise DatabaseUnreachableError(too_late)

        try:
            with self._connections.time_limit(seconds) as lift_limit:
                yield lift
        except ProductionDatabaseError as error:
            if self._connections.ended:
                raise DatabaseUnreachableError(too_late) from error
            raise
        finally:
            if self._connections.ended:
                self.close()

    def close(self) -> None:
        """Close the pooled connections."""
        if "engine" in self.__dict__:
            self.engine.dispose()
        self._connections.clear()


class _SqliteConnection(sqlite3.Connection):
    """A connection that remembers which file it opened, and how: it keeps both, whatever changes at the path since.

    Attributes:
        file: The file.
        only_reads: Whether SQLite opened it to read it only, as it does, without a word, when there is no
            right to write it.
    """

    file: tuple[int, int] | None = None
    only_reads: bool = False


def _identity(path: Path) -> tuple[int, int] | None:
    """The file at a path, whatever its content. None when there is none, or none that can be read."""
    try:
        found = path.stat()
    except OSError:
        return None
    return found.st_dev, found.st_ino


def _is_at(opened: tuple[int, int] | None, path: Path) -> bool:
    return opened is not None and opened == _identity(path)


def _begin_sqlite(connection: Connection) -> None:
    options = connection.get_execution_options()
    begin = "BEGIN IMMEDIATE" if options.get(_WRITES) else "BEGIN"
    wait_s = options.get(_WAIT_S)
    # Each time: the connection may come from a transaction that was bounded.
    _wait_on_sqlite(connection, SQLITE_LOCK_TIMEOUT_S if wait_s is None else wait_s)
    connection.exec_driver_sql(begin)


def _wait_on_sqlite(connection: Connection, wait_s: float) -> None:
    connection.exec_driver_sql(f"PRAGMA busy_timeout = {_milliseconds(wait_s)}")


def _bound_postgresql(connection: Connection, wait_s: float) -> None:
    limits = {"lock_timeout": wait_s, "statement_timeout": max(wait_s, _STATEMENT_FLOOR_S)}
    for name, limit_s in limits.items():
        # `true`: for this transaction only.
        query = text("SELECT set_config(:name, :limit, true)")
        connection.execute(query, {"name": name, "limit": f"{_milliseconds(limit_s)}ms"})


def stop_bounding(connection: Connection) -> None:
    """End the limits that `wait_s` set on a transaction: what follows takes the time it needs."""
    if connection.dialect.name == "sqlite":
        # The commit waits for those who read, and it comes after the work.
        _wait_on_sqlite(connection, SQLITE_LOCK_TIMEOUT_S)
    else:
        connection.exec_driver_sql("SET LOCAL lock_timeout TO DEFAULT")
        connection.exec_driver_sql("SET LOCAL statement_timeout TO DEFAULT")


def _milliseconds(seconds: float) -> int:
    # Never 0, which PostgreSQL reads as no limit.
    return max(1, round(seconds * 1000))


def fetch_value(url: str, query: str, timeout_s: int) -> object:
    """Ask a database for one value, over a connection of its own.

    Not one of a pool: a pooled connection to a host that vanished holds its caller long after the
    host is back. On SQLite the file is read, and never created.

    Args:
        url: The database.
        query: What to ask, in the SQL that both engines read.
        timeout_s: How long PostgreSQL may take in all, whatever the number of its hosts: a connection that
            stalls is ended. On SQLite, how long to wait for a lock.

    Returns:
        The first column of the first row. None without a row.

    Raises:
        Exception: Whatever the database fails with.
    """
    if is_sqlite(url):
        with closing(sqlite3.connect(_sqlite_uri(_sqlite_path(url)), uri=True, timeout=timeout_s)) as file:
            row = file.execute(query).fetchone()
    else:
        connections = _Connections()
        try:
            with connections.time_limit(timeout_s):
                connection = connections.connect(url, timeout_s)
                # The server gives up too: a query that waits for a lock would go on there, one more each time.
                connection.execute(f"SET LOCAL statement_timeout = {_milliseconds(timeout_s)}")
                row = connection.execute(query).fetchone()
        finally:
            connections.clear()
    return None if row is None else row[0]


_MIGRATIONS_LOCK = 7_492_209
"""The PostgreSQL advisory lock of the migrations. Any number does, as long as every release keeps it."""


def lock_migrations(connection: Connection) -> None:
    """Let one transaction at a time migrate; the lock ends with the transaction.

    On SQLite a transaction that writes has the file to itself already.
    """
    if connection.dialect.name == "postgresql":
        connection.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": _MIGRATIONS_LOCK})
