# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A deployment's production database, and the connections to it, on PostgreSQL or SQLite."""

import socket
import sqlite3
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError, Future
from contextlib import closing, contextmanager, suppress
from functools import cached_property
from pathlib import Path
from typing import cast
from urllib.parse import quote, unquote

import psycopg
from psycopg.conninfo import conninfo_to_dict
from s3path import S3Path
from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.exc import DBAPIError, DisconnectionError, IntegrityError, OperationalError
from sqlalchemy.pool import QueuePool


DATABASE_URL_VARIABLE = "PIXANO_DATABASE_URL"

_SQLITE_PREFIX = "sqlite:///"

CONNECT_TIMEOUT_S = 5
"""How long a connection to PostgreSQL may take for each address, whatever the URL sets: a host that
drops packets would otherwise hold a server that starts, or a command, for minutes."""

SQLITE_LOCK_TIMEOUT_S = 30
"""How long a transaction waits for the one that writes the SQLite file: a file has one writer."""

POOL_SIZE = 5
"""The connections a process holds at most (ARCH-10)."""

_REPLACED = "another file took the place of the production database"

_ENDED = "its time is up"

_WRITES = "pixano_writes"
_WAIT_S = "pixano_wait_s"

_STATEMENT_FLOOR_S = 1.0
"""The least time a statement is given in a transaction whose wait is bounded: a sound database may
take that long to answer."""


class ProductionDatabaseError(RuntimeError):
    """The production database cannot be used. The message is for an operator to read."""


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
    return _SQLITE_PREFIX + quote((Path(data_dir).absolute() / ".pixano" / "pixano.sqlite").as_posix(), safe="/:")


_CONNECTING = threading.BoundedSemaphore(32)
"""The connections to PostgreSQL that a process makes at once, those that nobody waits for any more
included."""


class _Connections:
    """Connections to PostgreSQL that another thread can end, since one can stall for good.

    One that is being made is left behind: psycopg gives each host of the URL, and each address of a
    host, a time of its own, and the search for a name has none. So it is made in a thread, which closes
    what comes too late.

    One that is made cannot be closed while a thread waits on it, but its socket can be shut down. That
    is done through a second descriptor: the connection's own may be closed, and be another file by then.

    Attributes:
        ended: Whether they were ended. A new one is refused then, until `clear`.
    """

    def __init__(self) -> None:
        self.ended = False
        self._making: set[Future[psycopg.Connection]] = set()
        self._sockets: dict[psycopg.Connection, socket.socket] = {}
        self._limit: object | None = None
        self._lock = threading.Lock()

    def connect(self, url: str, timeout_s: int) -> psycopg.Connection:
        """Make a connection.

        Args:
            url: The database.
            timeout_s: How long each address may take, and, where the system knows it (Linux), a host that
                vanishes once connected. Whatever the URL sets: it could hold a caller for minutes.

        Raises:
            psycopg.Error: No connection can be made, or it was ended meanwhile.
        """

        def make() -> None:
            try:
                connection = psycopg.connect(url, connect_timeout=timeout_s, tcp_user_timeout=timeout_s * 1000)
            except BaseException as error:  # noqa: BLE001 - for who waits, if anyone still does
                if made.set_running_or_notify_cancel():
                    made.set_exception(error)
            else:
                if made.set_running_or_notify_cancel():
                    made.set_result(connection)
                else:
                    connection.close()
            finally:
                slots.release()

        slots = _CONNECTING
        made: Future[psycopg.Connection] = Future()
        with self._lock:
            if self.ended:
                raise psycopg.OperationalError(_ENDED)
            if not slots.acquire(blocking=False):
                raise psycopg.OperationalError("too many connections are still being made")
            self._making.add(made)
        threading.Thread(target=make, name="pixano-database-connect", daemon=True).start()
        try:
            connection = made.result()
        except CancelledError:
            raise psycopg.OperationalError(_ENDED) from None
        except KeyboardInterrupt:
            if not made.cancel() and made.exception() is None:
                made.result().close()
            raise
        finally:
            with self._lock:
                self._making.discard(made)
        with self._lock:
            if self.ended:
                connection.close()
                raise psycopg.OperationalError(_ENDED)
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
            for made in self._making:
                made.cancel()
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
        self._file: tuple[int, int] | None = None
        self._was_replaced = False
        if self.is_sqlite and not url.startswith(_SQLITE_PREFIX):
            raise DatabaseNotReadyError(f"{DATABASE_URL_VARIABLE} names no SQLite file: expected sqlite:///<path>")
        if not self.is_sqlite:
            try:
                conninfo_to_dict(url)
            except psycopg.Error:
                # The error quotes the URL, password included.
                raise DatabaseNotReadyError(
                    f"{DATABASE_URL_VARIABLE} cannot be read: expected postgresql://user:password@host:5432/name, "
                    "with the special characters of the password encoded"
                ) from None

    @property
    def is_sqlite(self) -> bool:
        """Whether the engine is SQLite."""
        return is_sqlite(self.url)

    @property
    def sqlite_path(self) -> Path | None:
        """The database's file, on SQLite."""
        return Path(unquote(self.url[len(_SQLITE_PREFIX) :])) if self.is_sqlite else None

    @cached_property
    def engine(self) -> Engine:
        """The SQLAlchemy engine, with its pool of connections."""
        # Each driver is given its own address, rather than let SQLAlchemy read the URL: the worker
        # hands the same value to psycopg, and one variable must mean the same to both.
        if self.is_sqlite:
            dialect, connect = "sqlite+pysqlite://", self._connect_sqlite
        else:
            dialect, connect = "postgresql+psycopg://", self._connect_postgresql
        engine = create_engine(
            dialect, creator=connect, poolclass=QueuePool, pool_size=POOL_SIZE, max_overflow=0, pool_pre_ping=True
        )
        if self.is_sqlite:
            event.listen(engine, "begin", _begin_sqlite)
            event.listen(engine, "checkout", self._refuse_another_file)
        else:
            event.listen(engine, "close", lambda connection, _: self._connections.forget(connection))
        return engine

    def _connect_sqlite(self) -> sqlite3.Connection:
        path = self.sqlite_path
        assert path is not None
        if self._create:
            path.parent.mkdir(parents=True, exist_ok=True)
        before = _identity(path)
        connection = sqlite3.connect(
            f"file:{quote(path.as_posix(), safe='/:')}?mode={'rwc' if self._create else 'rw'}",
            uri=True,
            timeout=SQLITE_LOCK_TIMEOUT_S,
            # The driver starts no transaction of its own (`_begin_sqlite` does): it starts none before
            # a CREATE or an ALTER, which would each be committed alone.
            isolation_level=None,
            check_same_thread=False,
            factory=_SqliteConnection,
        )
        connection.file = _identity(path)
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
        return self._connections.connect(self.url, CONNECT_TIMEOUT_S)

    def _refuse_another_file(self, connection: "_SqliteConnection", *_: object) -> None:
        """Have the pool let go of a file that is no longer at the path, and connect again."""
        path = self.sqlite_path
        assert path is not None
        if not _is_at(connection.file, path):
            # For good: the system may give the number of a file that nobody holds to another.
            self._was_replaced = not self._create
            raise DisconnectionError(_REPLACED)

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
        """A transaction that only reads.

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
        options = {_WRITES: writes, _WAIT_S: wait_s}
        try:
            with self.engine.connect().execution_options(**options) as connection, connection.begin():
                if wait_s is not None and not self.is_sqlite:
                    _bound_postgresql(connection, wait_s)
                # Once it has waited for its lock, and again before it is committed: what is read or
                # written in a file that is no longer the database counts for nothing.
                self._require_same_file(connection)
                yield connection
                self._require_same_file(connection)
        except OperationalError as error:
            raise DatabaseUnreachableError(f"the production database does not answer: {error.orig}") from error
        except IntegrityError:
            raise  # the caller's to answer: a row that another wrote first
        except DBAPIError as error:
            raise DatabaseNotReadyError(f"the production database cannot be used: {error.orig}") from error

    def interrupt(self) -> None:
        """End what the database is asked, from another thread: a connection can stall for good.

        The transaction in progress fails with `DatabaseUnreachableError`, and so does the next one. On
        SQLite nothing stalls: a transaction waits for its lock no longer than it is told.
        """
        self._connections.end()

    @contextmanager
    def time_limit(self, seconds: float) -> Iterator[Callable[[], None]]:
        """Give what the block asks PostgreSQL a time, connections that stall included.

        The block is given what lifts the limit: what follows takes the time it needs. The limit is
        lifted, or the block fails, never both. On SQLite there is no limit: see `interrupt`.

        Args:
            seconds: The time, for all that the block asks.

        Raises:
            DatabaseUnreachableError: The time is up. The next transaction opens a new connection.
        """
        if self.is_sqlite:
            yield lambda: None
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
    """A connection that remembers which file it opened: it keeps it, whatever is at the path since."""

    file: tuple[int, int] | None = None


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
        path = unquote(url[len(_SQLITE_PREFIX) :])
        with closing(
            sqlite3.connect(f"file:{quote(path, safe='/:')}?mode=rw", uri=True, timeout=timeout_s)
        ) as connection:
            row = connection.execute(query).fetchone()
    else:
        connections = _Connections()
        try:
            with connections.time_limit(timeout_s):
                row = connections.connect(url, timeout_s).execute(query).fetchone()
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
