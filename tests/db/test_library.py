# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The default library: made once, and never in the place of one that was lost (ARCH-63)."""

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import Connection, text

from pixano.datasets.utils.errors import LibraryMissingError
from pixano.db import (
    Database,
    DatabaseNotReadyError,
    check_schema,
    open_default_library,
    set_up_database,
    set_up_default_library,
)


@pytest.fixture
def database(database_url: str) -> Iterator[Database]:
    made = Database(database_url, create=True)
    set_up_database(made)
    made.close()
    opened = Database(database_url)
    yield opened
    opened.close()


def _records(database: Database) -> int:
    with database.read() as connection:
        return connection.scalar(text("SELECT count(*) FROM default_library"))


def test_a_new_deployment_gets_its_library_and_the_record(database: Database, tmp_path: Path) -> None:
    library = tmp_path / "data" / "library"
    assert _records(database) == 0

    set_up_default_library(database, library)
    set_up_default_library(database, library)

    assert library.is_dir()
    assert _records(database) == 1


@pytest.mark.parametrize("was_set_up", [True, False], ids=["recorded", "new"])
def test_a_schema_that_changed_since_its_check_is_refused(
    database: Database, tmp_path: Path, was_set_up: bool
) -> None:
    """A SQLite file restored in place, for one: the record that it has says nothing of its version."""
    library = tmp_path / "data" / "library"
    if was_set_up:
        set_up_default_library(database, library)
    check_schema(database)
    with database.write() as connection:
        connection.execute(text("DELETE FROM alembic_version"))

    for set_up in (set_up_default_library, open_default_library):
        with pytest.raises(DatabaseNotReadyError, match="it has no version"):
            set_up(database, library)

    assert library.is_dir() == was_set_up
    assert _records(database) == int(was_set_up)


def test_a_library_that_was_lost_is_not_made_again(database: Database, tmp_path: Path) -> None:
    library = tmp_path / "data" / "library"
    set_up_default_library(database, library)
    library.rmdir()

    set_up_default_library(database, library)
    with pytest.raises(LibraryMissingError, match="lost or not mounted"):
        open_default_library(database, library)
    assert not library.exists()

    # Whoever wants an empty library makes the folder.
    library.mkdir()
    open_default_library(database, library)


def test_a_crash_before_the_record_leaves_a_folder_that_the_next_start_records(
    database: Database, tmp_path: Path
) -> None:
    library = tmp_path / "library"
    library.mkdir()
    (library / "kept").touch()

    set_up_default_library(database, library)

    assert _records(database) == 1
    assert (library / "kept").exists()


def test_a_folder_that_cannot_be_made_is_not_recorded(database: Database, tmp_path: Path) -> None:
    (tmp_path / "file").touch()  # a file where the data directory should be

    with pytest.raises(OSError):
        set_up_default_library(database, tmp_path / "file" / "library")

    assert _records(database) == 0


def test_one_that_goes_while_two_set_it_up_is_not_made_again(
    database: Database, database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One has read that there is no record. Before it goes on, another sets the library up, which is then lost."""
    library = tmp_path / "library"
    other = Database(database_url)
    read = database.read

    @contextmanager
    def read_then_wait(**options: object) -> Iterator[Connection]:
        with read(**options) as connection:
            yield connection
        monkeypatch.undo()
        set_up_default_library(other, library)
        library.rename(tmp_path / "lost")

    monkeypatch.setattr(database, "read", read_then_wait)

    set_up_default_library(database, library)

    assert (tmp_path / "lost").is_dir()
    assert not library.exists()
    assert _records(database) == 1
    other.close()


def test_two_at_once_set_it_up_one_after_the_other(
    database: Database, database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = tmp_path / "library"
    other = Database(database_url)
    making, go_on = threading.Event(), threading.Event()
    mkdir = Path.mkdir

    def mkdir_slowly(self: Path, *args: object, **options: object) -> None:
        if self == library and not making.is_set():
            making.set()
            assert go_on.wait(10)
        mkdir(self, *args, **options)

    monkeypatch.setattr(Path, "mkdir", mkdir_slowly)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(set_up_default_library, database, library)
        assert making.wait(10)
        second = pool.submit(set_up_default_library, other, library)
        try:
            with pytest.raises(FuturesTimeoutError):
                second.result(timeout=0.5)
        finally:
            go_on.set()
        first.result(timeout=10)
        second.result(timeout=10)

    assert library.is_dir()
    assert _records(database) == 1
    other.close()


def test_a_database_where_a_worker_installed_its_queue_was_in_use(postgresql_url: str, tmp_path: Path) -> None:
    """The library of such a deployment was in use too: a missing one was lost. The queue is left as it is."""
    with psycopg.connect(postgresql_url, autocommit=True) as worker:
        worker.execute("CREATE SCHEMA pixano_jobs")
        worker.execute("CREATE TABLE pixano_jobs.jobs (id int)")
        worker.execute("INSERT INTO pixano_jobs.jobs VALUES (1)")
    database = Database(postgresql_url, create=True)

    set_up_database(database)

    assert _records(database) == 1
    with pytest.raises(LibraryMissingError):
        open_default_library(database, tmp_path / "library")
    with database.read() as connection:
        assert connection.scalar(text("SELECT count(*) FROM pixano_jobs.jobs")) == 1
    database.close()
