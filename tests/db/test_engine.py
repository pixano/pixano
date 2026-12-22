# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The database a deployment configures, and what a connection to it does."""

from pathlib import Path

import pytest
from s3path import S3Path
from sqlalchemy import text

from pixano.db import (
    Database,
    DatabaseNotReadyError,
    DatabaseUnreachableError,
    default_database_url,
    deployment_database_url,
)
from pixano.db.engine import POOL_SIZE


class TestTheUrl:
    def test_the_default_is_a_file_of_the_data_directory(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)

        assert Database(default_database_url(Path("data"))).sqlite_path == tmp_path / "data/.pixano/pixano.sqlite"

    @pytest.mark.parametrize("name", ["with space", "a?b", "a#b", "100%25", "été"])
    def test_a_directory_of_any_name_works(self, tmp_path: Path, name: str) -> None:
        """Each of these characters means something in a URL."""
        database = Database(default_database_url(tmp_path / name), create=True)

        with database.write() as connection:
            connection.execute(text("CREATE TABLE t (id int)"))
        database.close()

        assert (tmp_path / name / ".pixano" / "pixano.sqlite").is_file()

    def test_a_data_directory_on_s3_needs_postgresql(self) -> None:
        with pytest.raises(ValueError, match="PIXANO_DATABASE_URL"):
            default_database_url(S3Path("/bucket/data"))

    def test_an_empty_variable_is_one_that_is_not_set(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("PIXANO_DATABASE_URL", "")

        assert deployment_database_url(tmp_path) == default_database_url(tmp_path)

    @pytest.mark.parametrize("url", ["postgres//pixano:s3cret@db/pixano", "sqlite:pixano-s3cret.db"])
    def test_one_that_cannot_be_read_is_not_repeated(self, url: str) -> None:
        with pytest.raises(DatabaseNotReadyError, match="PIXANO_DATABASE_URL") as refused:
            Database(url)

        assert "s3cret" not in str(refused.value)

    def test_postgresql_is_reached_with_the_driver_of_the_worker(self, postgresql_url: str) -> None:
        """One variable configures both. SQLAlchemy alone reads `postgresql://` as another driver's."""
        database = Database(postgresql_url)
        assert database.engine.dialect.driver == "psycopg"

        with database.read() as connection:
            assert connection.scalar(text("SELECT 1")) == 1
        database.close()


class TestConnections:
    def test_a_sqlite_file_that_is_missing_is_never_made(self, tmp_path: Path) -> None:
        (tmp_path / ".pixano").mkdir()
        database = Database(default_database_url(tmp_path))

        with pytest.raises(DatabaseUnreachableError), database.write():
            pass

        assert list((tmp_path / ".pixano").iterdir()) == []

    def test_the_pool_has_a_fixed_maximum(self, database_url: str) -> None:
        """ARCH-10."""
        database = Database(database_url, create=True)

        assert (database.engine.pool.size(), database.engine.pool._max_overflow) == (POOL_SIZE, 0)

    def test_a_block_that_fails_commits_nothing(self, database_url: str) -> None:
        """The DDL included, on SQLite too."""
        database = Database(database_url, create=True)
        with pytest.raises(RuntimeError), database.write() as connection:
            connection.execute(text("CREATE TABLE t (id int)"))
            raise RuntimeError

        with pytest.raises((DatabaseNotReadyError, DatabaseUnreachableError)), database.read() as connection:
            connection.execute(text("SELECT * FROM t"))
        database.close()

    def test_sqlite_checks_the_foreign_keys_as_postgresql_does(self, tmp_path: Path) -> None:
        made = Database(default_database_url(tmp_path), create=True)
        with made.write() as connection:
            connection.execute(text("CREATE TABLE a (id int PRIMARY KEY, b int REFERENCES a (id))"))
        made.close()
        database = Database(default_database_url(tmp_path))

        with pytest.raises(Exception, match="FOREIGN KEY"), database.write() as connection:
            connection.execute(text("INSERT INTO a VALUES (1, 2)"))
        database.close()
