# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The database a deployment configures, and what a connection to it does."""

import os
import re
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import quote

import psycopg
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
    hosts,
)
from pixano.db.engine import POOL_SIZE, fetch_value


class TestTheUrl:
    def test_the_default_is_a_file_of_the_data_directory(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)

        assert Database(default_database_url(Path("data"))).sqlite_path == tmp_path / "data/pixano.sqlite"

    @staticmethod
    def _is_served(data_dir: Path) -> bool:
        url = default_database_url(data_dir)
        database = Database(url, create=True)
        with database.write() as connection:
            connection.execute(text("CREATE TABLE t (id int)"))
        database.close()
        assert fetch_value(url, "SELECT count(*) FROM t", timeout_s=1) == 0
        return (data_dir / "pixano.sqlite").is_file()

    @pytest.mark.parametrize("name", ["with space", "a?b", "a#b", "100%25", "été"])
    def test_a_directory_of_any_name_works(self, tmp_path: Path, name: str) -> None:
        """Each of these characters means something in a URL."""
        assert self._is_served(tmp_path / name)

    @pytest.mark.skipif(sys.platform != "linux", reason="names are text elsewhere")
    def test_so_does_one_whose_name_is_no_text(self, tmp_path: Path) -> None:
        """A folder that came from a disk of another encoding."""
        assert self._is_served(tmp_path / os.fsdecode(b"donn\xe9es"))

    @pytest.mark.skipif(sys.platform == "win32", reason="the name of a server there")
    def test_so_does_one_that_begins_with_two_slashes(self, tmp_path: Path) -> None:
        """`$ROOT/data`, where `$ROOT` is `/`. In a URL, what follows them is the name of a server."""
        assert self._is_served(Path(f"/{tmp_path}"))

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

    @pytest.mark.parametrize("scheme", ["postgresql", "postgres"])
    @pytest.mark.parametrize(
        "password",
        [
            *("pa@s3cret", "s3cret/word", "pa@s3cret:word", "pa@word,s3cret@", "s3cret@", "s3cret%"),
            *("pa@s3cret/word", "pa@s3cret?word", "2026/s3cret", "2026/s3cret?word", "/s3cret"),
        ],
    )
    def test_a_password_that_is_not_encoded_is_said_to_be(self, password: str, scheme: str) -> None:
        """What follows its first `@` or `/` is read as a host, a port or a name: errors would show it."""
        with pytest.raises(DatabaseNotReadyError, match="special characters of the password encoded") as refused:
            Database(f"{scheme}://pixano:{password}@db:5432/pixano")
        assert "s3cret" not in str(refused.value)

        Database(f"postgresql://pixano:{quote(password, safe='')}@db:5432/pixano")

    @pytest.mark.parametrize(
        "url",
        [
            "postgresql:///pixano",
            "postgresql:///pixano?host=@socket",
            "postgresql:///pixano?host=/run/postgresql",
            "postgresql:///pixano?host=/tmp/a@b&user=pixano@corp",
            "postgresql://pixano:pa:s?#s,w=rd@db/pixano",
            "postgresql://pixano@one:5432,two:,[::1]:5434/pixano",
            "host=one,two port=5432 user=pixano@corp password=s3cret@",
            "host=/tmp/a@b port='5432 ' dbname=pixano@corp",
        ],
    )
    def test_every_other_way_to_name_a_server_is_read(self, url: str) -> None:
        Database(url)

    def test_postgresql_is_reached_with_the_driver_of_the_worker(self, postgresql_url: str) -> None:
        """One variable configures both. SQLAlchemy alone reads `postgresql://` as another driver's."""
        database = Database(postgresql_url)
        assert database.engine.dialect.driver == "psycopg"

        with database.read() as connection:
            assert connection.scalar(text("SELECT 1")) == 1
        database.close()


class TestConnections:
    def test_a_sqlite_file_that_is_missing_is_never_made(self, tmp_path: Path) -> None:
        database = Database(default_database_url(tmp_path))

        with pytest.raises(DatabaseUnreachableError), database.write():
            pass

        assert list(tmp_path.iterdir()) == []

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


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root writes any file")
class TestAFileThatThisUserMayNotWrite:
    """`pixano init` was run by another user, say. Waiting changes nothing."""

    @pytest.fixture(params=["pixano.sqlite", "."], ids=["the file", "the data directory"])
    def refused(self, request: pytest.FixtureRequest, tmp_path: Path) -> Path:
        return tmp_path / request.param

    @pytest.fixture
    def database(self, refused: Path, tmp_path: Path) -> Iterator[Database]:
        made = Database(default_database_url(tmp_path), create=True)
        with made.write() as connection:
            connection.execute(text("CREATE TABLE t (id int)"))
        made.close()
        mode = refused.stat().st_mode
        refused.chmod(mode & 0o555)
        opened = Database(made.url)
        yield opened
        opened.close()
        refused.chmod(mode)

    def test_a_write_is_refused_with_the_reason(self, database: Database, refused: Path) -> None:
        reason = f"no right to write {re.escape(str(refused))}$"

        with pytest.raises(DatabaseNotReadyError, match=reason), database.write() as connection:
            connection.execute(text("INSERT INTO t VALUES (1)"))

    def test_a_read_is_served(self, database: Database) -> None:
        with database.read() as connection:
            assert connection.execute(text("SELECT * FROM t")).all() == []

    def test_a_write_is_served_once_the_right_is_back(self, database: Database, refused: Path) -> None:
        """SQLite opens a file that it may not write to read it only, and that connection stays so for good."""
        with database.read() as connection:
            connection.execute(text("SELECT * FROM t"))
        refused.chmod(refused.stat().st_mode | 0o200)

        with database.write() as connection:
            connection.execute(text("INSERT INTO t VALUES (1)"))
        with database.read() as connection:
            assert connection.scalar(text("SELECT count(*) FROM t")) == 1


@pytest.mark.parametrize("create", [False, True], ids=["the server", "`pixano init`"])
@pytest.mark.parametrize("kind", ["read", "write"])
def test_a_folder_in_place_of_the_file_is_refused(tmp_path: Path, create: bool, kind: str) -> None:
    """Docker makes one where it is to mount a file that is missing. Waiting changes nothing."""
    database = Database(default_database_url(tmp_path), create=create)
    database.sqlite_path.mkdir(parents=True)

    with pytest.raises(DatabaseNotReadyError, match="is a folder"), getattr(database, kind)():
        pass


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

    def test_a_command_that_makes_the_database_goes_on_with_the_new_one(self, database: Database) -> None:
        """`pixano init` reads the version of the database again in each transaction."""
        self._replace(database)

        with database.read() as connection:
            assert inspect(connection).get_table_names() == []

    def test_no_other_goes_on_with_it(self, database: Database) -> None:
        """What was read in the first one, its version above all, says nothing of the second."""
        opened = Database(database.url)
        with opened.read() as connection:
            assert inspect(connection).get_table_names() == ["t"]
        kept = database.sqlite_path.with_name("kept")
        database.sqlite_path.rename(kept)
        kept.with_name("other").touch()
        kept.with_name("other").replace(database.sqlite_path)

        for _ in range(2):
            with pytest.raises(DatabaseUnreachableError, match="took the place"), opened.write():
                pass
        assert not opened.is_same_file()

        # Nor with the first one, once it was let go: the system may give its number to another file.
        kept.replace(database.sqlite_path)
        with pytest.raises(DatabaseUnreachableError, match="took the place"), opened.read():
            pass
        opened.close()

    @pytest.mark.parametrize("kind", ["read", "write"])
    def test_a_transaction_that_it_cuts_across_is_refused(self, database: Database, kind: str) -> None:
        with pytest.raises(DatabaseUnreachableError, match="took the place"), getattr(database, kind)() as connection:
            assert connection.execute(text("SELECT * FROM t")).all() == []
            self._replace(database)


def test_the_time_of_a_value_is_that_of_all_the_hosts(silent_hosts_url: str) -> None:
    started = time.monotonic()

    with pytest.raises(psycopg.OperationalError):
        fetch_value(silent_hosts_url, "SELECT 1", timeout_s=1)

    assert time.monotonic() - started < 2


@pytest.mark.parametrize("silent", [1, 2, 7])
def test_a_host_that_answers_is_reached_in_time_behind_silent_ones(
    behind_silent_hosts_url: Callable[[int], str], silent: int
) -> None:
    assert fetch_value(behind_silent_hosts_url(silent), "SELECT 1", timeout_s=2) == 1


def test_a_connection_that_is_being_made_is_ended_too(silent_hosts_url: str) -> None:
    database = Database(silent_hosts_url)

    with ThreadPoolExecutor(max_workers=1) as pool:
        reading = pool.submit(lambda: database.read().__enter__())
        with pytest.raises(FuturesTimeoutError):
            reading.result(timeout=0.3)
        database.interrupt()
        with pytest.raises(DatabaseUnreachableError):
            reading.result(timeout=1)
    database.close()


def test_a_connection_that_comes_too_late_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    made, late = threading.Event(), Mock()

    def connect(*_: object, **__: object) -> Mock:
        made.wait(10)
        return late

    monkeypatch.setattr(psycopg, "connect", connect)
    with pytest.raises(psycopg.OperationalError):
        fetch_value("postgresql://127.0.0.1/pixano", "SELECT 1", timeout_s=0.1)
    made.set()

    deadline = time.monotonic() + 5
    while not late.close.called:
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_the_connections_left_behind_have_a_maximum(monkeypatch: pytest.MonkeyPatch) -> None:
    """A name that does not resolve can hold a connection for minutes, and a probe calls every few seconds."""
    end, asked = threading.Event(), []

    def connect(*_: object, **__: object) -> None:
        asked.append(True)
        end.wait(10)
        raise psycopg.OperationalError("no such host")

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(hosts, "_ATTEMPTS", threading.BoundedSemaphore(2))
    try:
        for _ in range(4):
            with pytest.raises(psycopg.OperationalError):
                fetch_value("postgresql://127.0.0.1/pixano", "SELECT 1", timeout_s=0.05)
        assert len(asked) == 2
    finally:
        end.set()


def test_nor_does_one_that_no_thread_could_make_take_a_place(monkeypatch: pytest.MonkeyPatch) -> None:
    start = threading.Thread.start

    def refuse(thread: threading.Thread) -> None:
        if thread.name == "pixano-database-connect":
            raise RuntimeError("can't start new thread")
        start(thread)

    monkeypatch.setattr(hosts, "_ATTEMPTS", threading.BoundedSemaphore(1))
    with monkeypatch.context() as patched:
        patched.setattr(threading.Thread, "start", refuse)
        with pytest.raises(psycopg.OperationalError, match="can't start new thread"):
            fetch_value("postgresql://127.0.0.1:1/pixano", "SELECT 1", timeout_s=1)

    with pytest.raises(psycopg.OperationalError, match="refused"):
        fetch_value("postgresql://127.0.0.1:1/pixano", "SELECT 1", timeout_s=1)


def test_a_value_that_is_locked_leaves_nothing_on_the_server(postgresql_url: str) -> None:
    """A probe asks again and again. What it no longer waits for must not go on there, and take a connection each."""
    waiting = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    with psycopg.connect(postgresql_url, autocommit=True) as admin, psycopg.connect(postgresql_url) as other:
        admin.execute("CREATE TABLE t (id int)")
        other.execute("LOCK TABLE t")
        for _ in range(3):
            with pytest.raises(psycopg.Error):
                fetch_value(postgresql_url, "SELECT count(*) FROM t", timeout_s=1)

        deadline = time.monotonic() + 3
        while left := admin.execute(waiting).fetchone()[0]:
            assert time.monotonic() < deadline, f"{left} go on"
            time.sleep(0.05)


def test_a_connection_that_stalls_is_ended_from_another_thread(stalled_url: str) -> None:
    database = Database(stalled_url)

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


class TestTheTimeLimitOnSQLite:
    """One time for all that the block asks, however many locks it waits for."""

    @pytest.fixture
    def file(self, tmp_path: Path) -> Path:
        database = Database(default_database_url(tmp_path), create=True)
        with database.write() as connection:
            connection.execute(text("CREATE TABLE t (id int)"))
        database.close()
        return database.sqlite_path

    @staticmethod
    @contextmanager
    def _held(file: Path, begin: str) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(file, isolation_level=None, check_same_thread=False)) as other:
            other.execute(begin)
            other.execute("SELECT * FROM t").fetchall()
            yield other

    def test_the_transactions_share_it(self, file: Path) -> None:
        database = Database(f"sqlite:///{file}")

        with self._held(file, "BEGIN IMMEDIATE"):
            started = time.monotonic()
            with database.time_limit(1):
                for _ in range(3):
                    with pytest.raises(DatabaseUnreachableError), database.write(wait_s=1):
                        pass
            assert time.monotonic() - started < 1.5
        database.close()

    def test_so_does_the_end_of_a_transaction(self, file: Path) -> None:
        """The commit waits for those who read, once the transaction has waited to begin."""
        database = Database(f"sqlite:///{file}")

        with self._held(file, "BEGIN IMMEDIATE") as writer, self._held(file, "BEGIN"):
            release = threading.Timer(0.8, writer.execute, ("ROLLBACK",))
            release.start()
            started = time.monotonic()
            with pytest.raises(DatabaseUnreachableError), database.time_limit(1):
                with database.write(wait_s=1) as connection:
                    connection.execute(text("INSERT INTO t VALUES (1)"))
            assert time.monotonic() - started < 1.5
            release.join()
        database.close()

    @pytest.mark.parametrize("lifted", [True, False])
    def test_what_follows_it_has_the_usual_time(self, file: Path, lifted: bool) -> None:
        database = Database(f"sqlite:///{file}")

        with self._held(file, "BEGIN IMMEDIATE") as writer:
            release = threading.Timer(0.6, writer.execute, ("ROLLBACK",))
            release.start()
            with database.time_limit(0.1) as lift:
                if lifted:
                    lift()
                    with database.write():
                        pass
            with database.write():
                pass
            release.join()
        database.close()
