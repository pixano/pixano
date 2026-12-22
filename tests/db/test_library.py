# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The default library: made once, and never in the place of one that was lost (ARCH-63)."""

from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from sqlalchemy import text

from pixano.datasets.utils.errors import LibraryMissingError
from pixano.db import Database, open_default_library, set_up_database, set_up_default_library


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


def test_another_process_may_record_it_first(database: Database, tmp_path: Path, monkeypatch) -> None:
    library = tmp_path / "library"
    mkdir = Path.mkdir

    def mkdir_while_another_records(self: Path, *args: object, **options: object) -> None:
        mkdir(self, *args, **options)
        with database.write() as connection:
            connection.execute(text("INSERT INTO default_library (id) VALUES (1)"))

    monkeypatch.setattr(Path, "mkdir", mkdir_while_another_records)

    set_up_default_library(database, library)

    assert _records(database) == 1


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
