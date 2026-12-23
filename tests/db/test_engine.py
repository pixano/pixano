# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The database a deployment configures, and what a connection to it does."""

import socket
import sqlite3
import struct
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import suppress
from pathlib import Path

import pytest
from s3path import S3Path
from sqlalchemy import inspect, text

from pixano.api.settings import Settings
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

    @pytest.mark.parametrize("name", ["PIXANO_DATABASE_URL", "pixano_database_url", "Pixano_Database_Url"])
    def test_the_commands_and_the_server_read_the_same(self, tmp_path: Path, monkeypatch, name: str) -> None:
        """Whatever the case of the variable: a second database would not know that a library was lost."""
        url = default_database_url(tmp_path / "elsewhere")
        monkeypatch.setenv(name, url)

        assert deployment_database_url(tmp_path) == Settings(data_dir=tmp_path).database_url == url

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


class TestAFileThatIsReplaced:
    """A connection keeps the file that it opened, whatever is at its path since (ARCH-7)."""

    @pytest.fixture
    def database(self, tmp_path: Path) -> Iterator[Database]:
        database = Database(default_database_url(tmp_path), create=True)
        with database.write() as connection:
            connection.execute(text("CREATE TABLE t (id int)"))
        yield database
        database.close()

    @staticmethod
    def _replace(database: Database) -> None:
        other = database.sqlite_path.with_name("other")
        sqlite3.connect(other).close()
        other.touch()
        other.replace(database.sqlite_path)

    def test_the_next_transaction_reads_the_new_one(self, database: Database) -> None:
        self._replace(database)

        with database.read() as connection:
            assert inspect(connection).get_table_names() == []

    @pytest.mark.parametrize("kind", ["read", "write"])
    def test_a_transaction_that_it_cuts_across_is_refused(self, database: Database, kind: str) -> None:
        with pytest.raises(DatabaseUnreachableError, match="took the place"), getattr(database, kind)() as connection:
            assert connection.execute(text("SELECT * FROM t")).all() == []
            self._replace(database)


@pytest.fixture
def stalled_url() -> Iterator[str]:
    """A PostgreSQL that opens the connection, then answers no query: a pooler whose own database is gone."""

    def message(kind: bytes, body: bytes) -> bytes:
        return kind + struct.pack("!I", len(body) + 4) + body

    def serve() -> None:
        with suppress(OSError):
            while True:
                client, _ = listener.accept()
                clients.append(client)
                client.recv(4096)
                settings = {b"server_version": b"16.0", b"client_encoding": b"UTF8"}
                opened = message(b"R", struct.pack("!I", 0))
                opened += b"".join(message(b"S", name + b"\0" + value + b"\0") for name, value in settings.items())
                client.sendall(opened + message(b"Z", b"I"))

    clients: list[socket.socket] = []
    with socket.create_server(("127.0.0.1", 0)) as listener:
        threading.Thread(target=serve, daemon=True).start()
        port = listener.getsockname()[1]
        yield f"postgresql://pixano@127.0.0.1:{port}/pixano?sslmode=disable&gssencmode=disable"
        for client in clients:
            client.close()


def test_a_connection_that_stalls_is_ended_from_another_thread(stalled_url: str) -> None:
    database = Database(stalled_url, interruptible=True)

    def read() -> None:
        with database.read(wait_s=0.1) as connection:
            connection.execute(text("SELECT 1"))

    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(read)
        with pytest.raises(FuturesTimeoutError):
            reading.result(timeout=0.5)

        database.interrupt()

        with pytest.raises(DatabaseUnreachableError):
            reading.result(timeout=5)
        # Nor is another one opened.
        with pytest.raises(DatabaseUnreachableError):
            pool.submit(read).result(timeout=5)
    database.close()
