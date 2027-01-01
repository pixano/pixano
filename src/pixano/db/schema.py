# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The schema of the production database: its migrations, and what a server asks of it.

`pixano init` alone applies a migration (`set_up_database`). A server only checks (`check_schema`),
with a role that needs no right to create anything.
"""

import os
import shlex
import sqlite3
import stat
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import psycopg
from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from s3path import S3Path
from sqlalchemy import Connection

from .engine import (
    Database,
    DatabaseNotReadyError,
    DatabaseUnreachableError,
    ProductionDatabaseError,
    default_database_url,
    fetch_value,
    lock_migrations,
    stop_bounding,
)


MIGRATIONS = Path(__file__).parent / "migrations"

SET_UP_WAIT_S = 30.0
"""How long `pixano init` waits for a database that does not answer: one that has just started may
take a few seconds."""

RETRY_S = 1.0

ATTEMPT_S = 10.0
"""How long an attempt may take before its migration begins: a connection can stall for good while a new
one is answered."""

LEAST_ATTEMPT_S = 5.0
"""How long the first attempt may take, however short the wait: the time that a connection is given."""


class MigrationInterruptedError(ProductionDatabaseError):
    """The migrations began and may not be finished."""


@lru_cache
def _versions(migrations: Path) -> tuple[str, ...]:
    """The versions of the schema, oldest first."""
    scripts = ScriptDirectory(str(migrations))
    return tuple(script.revision for script in reversed(list(scripts.walk_revisions())))


def expected_version(migrations: Path = MIGRATIONS) -> str:
    """The version of the schema that this release needs."""
    return _versions(migrations)[-1]


def _missing_versions(connection: Connection, migrations: Path) -> tuple[str | None, tuple[str, ...]]:
    """The version that the database recorded, and those that it lacks, oldest first.

    Raises:
        DatabaseNotReadyError: This release does not know the version that the database recorded.
    """
    versions = _versions(migrations)
    recorded = MigrationContext.configure(connection).get_current_heads()
    if not recorded:
        return None, versions
    if len(recorded) > 1 or recorded[0] not in versions:
        raise DatabaseNotReadyError(
            f"the production database is at version {', '.join(sorted(recorded))} of its schema, which this release "
            f"does not know: it expects {versions[-1]}. A newer release of Pixano may have made this database: "
            "run that release, or a later one. Nothing was changed"
        )
    return recorded[0], versions[versions.index(recorded[0]) + 1 :]


def remedy_for(database: Database, data_dir: object) -> str:
    """What to do about a database that is not at the version of this release."""
    if isinstance(data_dir, S3Path):
        is_default, data_dir = False, data_dir.as_uri()
    else:
        is_default = isinstance(data_dir, Path) and database.url == default_database_url(data_dir)
    same = "" if is_default else ", with the same PIXANO_DATABASE_URL"
    return f"run `pixano init {shlex.quote(str(data_dir))}`{same}, then start again"


def check_schema(
    database: Database,
    data_dir: object = "<data_dir>",
    migrations: Path = MIGRATIONS,
    *,
    wait_s: float | None = None,
) -> None:
    """Refuse a database that `pixano init` has not brought to the version of this release.

    Args:
        database: The production database.
        data_dir: The deployment's data directory, for the command that the message gives.
        migrations: The folder of the migrations.
        wait_s: How long to wait for a lock that another holds. None: the usual time of the engine.

    Raises:
        DatabaseNotReadyError: The database is not set up, is behind, or is at a version that this
            release does not know.
        DatabaseUnreachableError: The database does not answer.
    """
    remedy = remedy_for(database, data_dir)
    expected = expected_version(migrations)
    path = database.sqlite_path
    try:
        # Not `Path.is_file`: from Python 3.14, it says of a file that cannot be reached that it is not there.
        is_there = path is None or stat.S_ISREG(os.stat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        is_there = False
    except OSError as error:  # a folder that this user may not read, a mount that died
        raise DatabaseUnreachableError(f"the production database does not answer: {error}") from error
    if not is_there:
        raise DatabaseNotReadyError(
            f"the production database is not set up: there is no {path}, and this release expects a database "
            f"at version {expected}. If the data directory is the right one, and is mounted, {remedy}"
        )
    with database.read(wait_s=wait_s) as connection:
        require_version(connection, remedy, migrations)


def require_version(connection: Connection, remedy: str, migrations: Path = MIGRATIONS) -> None:
    """Refuse a database that is not at the version of this release, in the transaction that uses it.

    Args:
        connection: The transaction.
        remedy: What the message says to do.
        migrations: The folder of the migrations.

    Raises:
        DatabaseNotReadyError: As for `check_schema`.
    """
    expected = expected_version(migrations)
    recorded, missing = _missing_versions(connection, migrations)
    if recorded is None:
        raise DatabaseNotReadyError(
            f"the production database is not set up: it has no version, and this release expects {expected}: {remedy}"
        )
    if missing:
        raise DatabaseNotReadyError(
            f"the production database is behind: it is at version {recorded}, and this release expects "
            f"{expected}: {remedy}"
        )


def probe_schema(url: str, timeout_s: int, migrations: Path = MIGRATIONS) -> None:
    """Ask a running server's database whether it is still the one that the server checked.

    A file or a database that was replaced has no version, or an older one. One that a later release
    migrated passes: an upgrade migrates before its servers start, and those that run go on until then.

    Args:
        url: The production database.
        timeout_s: How long the connection may take.
        migrations: The folder of the migrations.

    Raises:
        DatabaseNotReadyError: The database has no version, or an older one.
        Exception: Whatever else the database fails with.
    """
    try:
        recorded = fetch_value(url, "SELECT version_num FROM alembic_version", timeout_s)
    except (sqlite3.OperationalError, psycopg.errors.UndefinedTable) as error:
        if isinstance(error, sqlite3.OperationalError) and "no such table" not in str(error):
            raise
        recorded = None
    versions = _versions(migrations)
    if recorded is None or recorded in versions[:-1]:
        raise DatabaseNotReadyError(
            f"the production database is at version {recorded}, and this server was started on {versions[-1]}"
        )


def set_up_database(
    database: Database,
    *,
    wait_s: float = SET_UP_WAIT_S,
    migrations: Path = MIGRATIONS,
    on_wait: Callable[[str], None] = lambda reason: None,
) -> list[str]:
    """Apply every migration that the database has not recorded.

    Each is applied in a transaction of its own, which takes the lock of the migrations, reads the
    version that the database recorded, applies the next migration and records it. So two runs at once
    apply each once, a run that is cut off leaves whole migrations, and the next one goes on from what
    the database says.

    Args:
        database: The production database, opened with `create`.
        wait_s: How long to wait, before each migration, for a database that does not answer or that
            another process migrates. The last attempt may end a second later.
        migrations: The folder of the migrations.
        on_wait: Told once why the database does not answer, when the wait begins.

    Returns:
        The versions applied now, in order. None when the database was up to date.

    Raises:
        DatabaseUnreachableError: The database did not answer in time. Nothing was changed.
        DatabaseNotReadyError: The database cannot be migrated by this release. Nothing was changed.
        MigrationInterruptedError: The migrations began and may not be finished.
    """
    applied: list[str] = []
    applying: str | None = None
    least_s = LEAST_ATTEMPT_S
    deadline = time.monotonic() + wait_s
    waiting = False
    # Around the waits too: once a migration is applied, whatever cuts the run off leaves the rest to do.
    try:
        while True:
            applying = None
            started = time.monotonic()
            try:
                remaining_s = max(0.0, deadline - started)
                # In short steps, so that a lock that another holds is told of like a database that is down.
                with (
                    database.time_limit(max(least_s, min(ATTEMPT_S, remaining_s))) as lift_limit,
                    database.write(wait_s=min(RETRY_S, remaining_s)) as connection,
                ):
                    lock_migrations(connection)
                    _, missing = _missing_versions(connection, migrations)
                    if not missing:
                        return applied
                    stop_bounding(connection)
                    # From here on nothing ends the connection: whether a commit took place would not be known.
                    lift_limit()
                    applying = missing[0]
                    _apply(connection, applying, migrations)
                applied.append(applying)
                deadline = time.monotonic() + wait_s
            except Exception as error:
                if applying:
                    raise _interrupted(applying, error) from error
                if _hides_ctrl_c(error):
                    raise KeyboardInterrupt from error
                now = time.monotonic()
                if not isinstance(error, DatabaseUnreachableError) or now >= deadline:
                    if applied:
                        raise _interrupted(None, error) from error
                    if isinstance(error, DatabaseUnreachableError):
                        raise DatabaseUnreachableError(f"{error}. Nothing was changed") from error
                    raise
                if not waiting:
                    waiting = True
                    on_wait(str(error))
                least_s = min(least_s, RETRY_S)
                time.sleep(max(0.0, min(started + RETRY_S, deadline) - now))
    except KeyboardInterrupt:
        if applying or applied:
            raise _interrupted(applying, "it was cut off") from None
        raise


def _hides_ctrl_c(error: BaseException | None) -> bool:
    """Whether an error took the place of a Ctrl-C.

    psycopg catches the Ctrl-C that comes during a query, asks the server to cancel it, then waits for the
    answer. From a connection that stalls comes an error instead, once its time is up.
    """
    while error is not None:
        if isinstance(error, KeyboardInterrupt):
            return True
        error = error.__cause__ or error.__context__
    return False


def _interrupted(applying: str | None, reason: object) -> MigrationInterruptedError:
    what = f"migration {applying}" if applying else "the next migration"
    return MigrationInterruptedError(
        "the migrations of the production database may not be finished, run `pixano init` again: "
        f"{what} stopped: {reason}"
    )


def _apply(connection: Connection, version: str, migrations: Path) -> None:
    """Apply one migration and record it, in the transaction of the connection."""
    config = Config()
    # `%` is what a configuration file interpolates.
    config.set_main_option("script_location", str(migrations).replace("%", "%%"))
    config.attributes["connection"] = connection
    command.upgrade(config, version)
