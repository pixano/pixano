# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A deployment's production database, and the connections to it, on PostgreSQL or SQLite."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cached_property
from pathlib import Path
from urllib.parse import quote, unquote

import psycopg
from psycopg.conninfo import conninfo_to_dict
from s3path import S3Path
from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError
from sqlalchemy.pool import QueuePool


DATABASE_URL_VARIABLE = "PIXANO_DATABASE_URL"

_SQLITE_PREFIX = "sqlite:///"

CONNECT_TIMEOUT_S = 5
"""How long a connection to PostgreSQL may take, whatever the URL sets: a host that drops packets
would otherwise hold a server that starts, or a command, for minutes."""

SQLITE_LOCK_TIMEOUT_S = 30
"""How long a transaction waits for the one that writes the SQLite file: a file has one writer."""

POOL_SIZE = 5
"""The connections a process holds at most (ARCH-10)."""

_WRITES = "pixano_writes"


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


def deployment_database_url(data_dir: Path | S3Path) -> str:
    """The database that the environment configures, or the default one of the data directory.

    For the commands that need no other setting of the deployment.
    """
    return os.environ.get(DATABASE_URL_VARIABLE) or default_database_url(data_dir)


class Database:
    """The production database of a deployment.

    Nothing connects before the first transaction. A SQLite file that is missing is never created,
    except by `pixano init` (`create`): opened like any other, it would hide that it was lost.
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
        return engine

    def _connect_sqlite(self) -> sqlite3.Connection:
        path = self.sqlite_path
        assert path is not None
        if self._create:
            path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(
            f"file:{quote(path.as_posix(), safe='/:')}?mode={'rwc' if self._create else 'rw'}",
            uri=True,
            timeout=SQLITE_LOCK_TIMEOUT_S,
            # The driver starts no transaction of its own (`_begin_sqlite` does): it starts none before
            # a CREATE or an ALTER, which would each be committed alone.
            isolation_level=None,
            check_same_thread=False,
        )
        # A migration that rebuilds a table drops the old one, which would delete the rows that refer to
        # it: the connection that migrates leaves the keys unchecked, as SQLite asks.
        if not self._create:
            connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def _connect_postgresql(self) -> psycopg.Connection:
        return psycopg.connect(self.url, connect_timeout=CONNECT_TIMEOUT_S)

    @contextmanager
    def read(self) -> Iterator[Connection]:
        """A transaction that only reads.

        Raises:
            DatabaseUnreachableError: The database does not answer.
        """
        with self._transaction(writes=False) as connection:
            yield connection

    @contextmanager
    def write(self) -> Iterator[Connection]:
        """A transaction that writes, committed when the block ends without error.

        On SQLite it takes the file's one write lock from its start. One that took it after a read
        would fail, without waiting, when another wrote in between.

        Raises:
            DatabaseUnreachableError: The database does not answer.
        """
        with self._transaction(writes=True) as connection:
            yield connection

    @contextmanager
    def _transaction(self, *, writes: bool) -> Iterator[Connection]:
        try:
            with self.engine.connect().execution_options(**{_WRITES: writes}) as connection, connection.begin():
                yield connection
        except OperationalError as error:
            raise DatabaseUnreachableError(f"the production database does not answer: {error.orig}") from error
        except IntegrityError:
            raise  # the caller's to answer: a row that another wrote first
        except DBAPIError as error:
            raise DatabaseNotReadyError(f"the production database cannot be used: {error.orig}") from error

    def close(self) -> None:
        """Close the pooled connections."""
        if "engine" in self.__dict__:
            self.engine.dispose()


def _begin_sqlite(connection: Connection) -> None:
    connection.exec_driver_sql("BEGIN IMMEDIATE" if connection.get_execution_options().get(_WRITES) else "BEGIN")


def ping(url: str, timeout_s: int) -> None:
    """Ask a database for an answer, over a connection of its own.

    Not one of a pool: a pooled connection to a host that vanished holds its caller long after the
    host is back. On SQLite the file is read, and never created.

    Args:
        url: The database.
        timeout_s: How long the connection may take. psycopg takes no less than 2 s.

    Raises:
        Exception: Whatever the database fails with.
    """
    if not is_sqlite(url):
        psycopg.connect(url, connect_timeout=timeout_s).close()
        return
    path = unquote(url[len(_SQLITE_PREFIX) :])
    connection = sqlite3.connect(f"file:{quote(path, safe='/:')}?mode=rw", uri=True, timeout=timeout_s)
    try:
        connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
    finally:
        connection.close()


_MIGRATIONS_LOCK = 7_492_209
"""The PostgreSQL advisory lock of the migrations. Any number does, as long as every release keeps it."""


def lock_migrations(connection: Connection) -> None:
    """Let one transaction at a time migrate; the lock ends with the transaction.

    On SQLite a transaction that writes has the file to itself already.
    """
    if connection.dialect.name == "postgresql":
        connection.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": _MIGRATIONS_LOCK})
