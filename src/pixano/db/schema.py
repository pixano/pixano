# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The schema of the production database: its migrations, and what a server asks of it.

`pixano init` alone applies a migration (`set_up_database`). A server only checks (`check_schema`),
with a role that needs no right to create anything.
"""

import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection

from .engine import Database, DatabaseNotReadyError, DatabaseUnreachableError, ProductionDatabaseError, lock_migrations


MIGRATIONS = Path(__file__).parent / "migrations"

SET_UP_WAIT_S = 30.0
"""How long `pixano init` waits for a database that does not answer: one that has just started may
take a few seconds."""

RETRY_S = 1.0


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


def check_schema(database: Database, data_dir: object = "<data_dir>", migrations: Path = MIGRATIONS) -> None:
    """Refuse a database that `pixano init` has not brought to the version of this release.

    Args:
        database: The production database.
        data_dir: The deployment's data directory, for the command that the message gives.
        migrations: The folder of the migrations.

    Raises:
        DatabaseNotReadyError: The database is not set up, is behind, or is at a version that this
            release does not know.
        DatabaseUnreachableError: The database does not answer.
    """
    same = "" if database.is_sqlite else ", with the same PIXANO_DATABASE_URL"
    remedy = f"run `pixano init {data_dir}`{same}, then start again"
    expected = expected_version(migrations)
    path = database.sqlite_path
    if path is not None and not path.is_file():
        raise DatabaseNotReadyError(
            f"the production database is not set up: there is no {path}, and this release expects a database "
            f"at version {expected}. If the data directory is the right one, and is mounted, {remedy}"
        )
    with database.read() as connection:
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
        wait_s: How long to wait for a database that does not answer, before the first migration.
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
    deadline = time.monotonic() + wait_s
    waiting = False
    while True:
        applying: str | None = None
        try:
            with database.write() as connection:
                lock_migrations(connection)
                _, missing = _missing_versions(connection, migrations)
                if not missing:
                    return applied
                applying = missing[0]
                _apply(connection, applying, migrations)
            applied.append(applying)
        except Exception as error:
            if applying or applied:
                raise MigrationInterruptedError(
                    f"the migrations of the production database may not be finished, run `pixano init` again: "
                    f"{f'migration {applying}' if applying else 'the next migration'} stopped: {error}"
                ) from error
            if not isinstance(error, DatabaseUnreachableError):
                raise
            if time.monotonic() >= deadline:
                raise DatabaseUnreachableError(f"{error}. Nothing was changed") from error
            if not waiting:
                waiting = True
                on_wait(str(error))
            time.sleep(min(RETRY_S, wait_s))


def _apply(connection: Connection, version: str, migrations: Path) -> None:
    """Apply one migration and record it, in the transaction of the connection."""
    config = Config()
    # `%` is what a configuration file interpolates.
    config.set_main_option("script_location", str(migrations).replace("%", "%%"))
    config.attributes["connection"] = connection
    command.upgrade(config, version)
