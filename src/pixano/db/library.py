# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The default library of a deployment, made once (ARCH-63)."""

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError

from pixano.datasets.utils.errors import require_library

from .engine import Database
from .schema import remedy_for, require_version
from .tables import DefaultLibrary


logger = logging.getLogger(__name__)


def is_default_library_set_up(database: Database, library_dir: Path, *, wait_s: float | None = None) -> bool:
    """Whether the database has the record of the default library: a folder that is missing was then lost.

    Args:
        database: The production database, at the current schema.
        library_dir: `<data_dir>/library`.
        wait_s: How long to wait for a lock that another holds. None: the usual time of the engine.

    Raises:
        DatabaseUnreachableError: The database does not answer.
        DatabaseNotReadyError: The database is no longer at the current schema.
    """
    with database.read(wait_s=wait_s) as connection:
        # In each transaction: a SQLite file may have been restored in place since its schema was checked,
        # and the record that it has says nothing of its version.
        require_version(connection, remedy_for(database, library_dir.parent))
        return connection.scalar(select(DefaultLibrary.id)) is not None


def set_up_default_library(
    database: Database,
    library_dir: Path,
    *,
    wait_s: float | None = None,
    making: Callable[[], AbstractContextManager[None]] = nullcontext,
) -> None:
    """Create the folder of the default library and record it, unless the database has the record.

    With the record, nothing is created: a folder that is then missing is storage that was lost, and
    a new one in its place would hide the loss. Of the processes that find no record at the same moment,
    one creates the folder.

    Args:
        database: The production database, at the current schema.
        library_dir: `<data_dir>/library`.
        wait_s: How long to wait for a lock that another holds. None: the usual time of the engine.
        making: Entered to create the folder. One that raises leaves everything as it was.

    Raises:
        DatabaseUnreachableError: The database does not answer.
        DatabaseNotReadyError: The database is no longer at the current schema.
        OSError: The folder cannot be created.
    """
    if is_default_library_set_up(database, library_dir, wait_s=wait_s):
        return
    try:
        with database.write(wait_s=wait_s) as connection:
            require_version(connection, remedy_for(database, library_dir.parent))
            # The record first, which only one process can write: another one waits here, then makes
            # nothing, as the folder that the first one made may be lost by then. The folder before the
            # commit: a crash in between leaves a folder that the next start records.
            connection.execute(insert(DefaultLibrary).values(id=1))
            with making():
                library_dir.mkdir(parents=True, exist_ok=True)
    except IntegrityError:
        return  # another process set it up first
    logger.info("the default library is set up: %s", library_dir)


def open_default_library(database: Database, library_dir: Path, *, wait_s: float | None = None) -> None:
    """Have the default library ready to be written into: set up the first time, there afterwards.

    Args:
        database: The production database, at the current schema.
        library_dir: `<data_dir>/library`.
        wait_s: How long to wait for a lock that another holds. None: the usual time of the engine.

    Raises:
        LibraryMissingError: The library was set up, and its folder is gone.
        DatabaseUnreachableError: The database does not answer.
        DatabaseNotReadyError: The database is no longer at the current schema.
        OSError: The folder cannot be created.
    """
    set_up_default_library(database, library_dir, wait_s=wait_s)
    require_library(library_dir)
