# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What `pixano init` does to a production database, on each engine, and what a server asks of it."""

import shutil
import signal
import sqlite3
import textwrap
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from psycopg import sql
from s3path import S3Path
from sqlalchemy import inspect, text

from pixano.db import (
    Database,
    DatabaseNotReadyError,
    DatabaseUnreachableError,
    MigrationInterruptedError,
    check_schema,
    default_database_url,
    expected_version,
    schema,
    set_up_database,
)
from pixano.db.tables import Base
from tests.fixtures.deployment import create_database, drop_database, has_postgresql
from tests.fixtures.storage import cut


UNREACHABLE_DATABASE_URL = "postgresql://pixano@127.0.0.1:1/pixano"

HEADER = 'import sqlalchemy as sa\nfrom alembic import op\n\n\nrevision = "{version}"\ndown_revision = {after}\n\n\n'

CREATE_ITEMS = """
def upgrade():
    op.create_table(
        "items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(20)),
        sa.Column("parent", sa.Integer(), sa.ForeignKey("items.id", name="fk_parent", ondelete="CASCADE")),
    )
    op.execute("INSERT INTO items (id, name, parent) VALUES (1, 'one', NULL), (2, 'two', 1)")
"""

# On SQLite, Alembic copies the table to change a column, then drops the old one.
ALTER_ITEMS = """
def upgrade():
    with op.batch_alter_table("items") as items:
        items.alter_column("name", existing_type=sa.String(20), nullable=False)
        items.add_column(sa.Column("size", sa.Integer(), server_default="0", nullable=False))
"""

CREATE_LAST = """
def upgrade():
    op.create_table("last", sa.Column("id", sa.Integer(), primary_key=True))
"""

# Two statements of DDL, then an error: neither may stay.
FAIL_HALFWAY = """
def upgrade():
    op.create_table("half", sa.Column("id", sa.Integer(), primary_key=True))
    with op.batch_alter_table("items") as items:
        items.drop_column("name")
    raise RuntimeError("cut off")
"""


@pytest.fixture
def migrations(tmp_path: Path) -> Callable[..., Path]:
    """Write a folder of migrations: `migrations(CREATE_ITEMS, ALTER_ITEMS)` holds versions 0001 and 0002."""

    def write(*bodies: str) -> Path:
        folder = tmp_path / f"migrations_{len(list(tmp_path.iterdir()))}"
        (folder / "versions").mkdir(parents=True)
        shutil.copy(schema.MIGRATIONS / "env.py", folder / "env.py")
        for number, body in enumerate(bodies, start=1):
            after = f'"{number - 1:04}"' if number > 1 else "None"
            content = HEADER.format(version=f"{number:04}", after=after) + textwrap.dedent(body).strip() + "\n"
            (folder / "versions" / f"{number:04}.py").write_text(content)
        return folder

    return write


@pytest.fixture
def database(database_url: str) -> Iterator[Database]:
    """The database, as `pixano init` opens it."""
    opened = Database(database_url, create=True)
    yield opened
    opened.close()


def _tables(database: Database) -> set[str]:
    with database.read() as connection:
        return set(inspect(connection).get_table_names())


def _version(database: Database) -> str | None:
    with database.read() as connection:
        return MigrationContext.configure(connection).get_current_revision()


class TestTheMigrations:
    def test_they_make_the_tables_that_the_code_declares(self, database: Database) -> None:
        """Nothing else holds the two together: no code creates a table from its class."""
        set_up_database(database)

        with database.read() as connection:
            context = MigrationContext.configure(connection, opts={"compare_type": True})
            assert compare_metadata(context, Base.metadata) == []

    def test_they_are_one_line_of_versions(self) -> None:
        """Alembic allows branches; `pixano init` applies one version after the other."""
        scripts = ScriptDirectory(str(schema.MIGRATIONS))

        assert scripts.get_heads() == [expected_version()]
        assert all(not script.is_merge_point and not script.is_branch_point for script in scripts.walk_revisions())


class TestSetUp:
    def test_a_new_database_gets_the_current_schema(self, database: Database) -> None:
        assert set_up_database(database)[-1] == expected_version()

        check_schema(database)

    def test_run_again_it_changes_nothing(self, database: Database) -> None:
        set_up_database(database)
        path = database.sqlite_path
        before = path.read_bytes() if path else None

        assert set_up_database(database) == []

        assert before is None or path.read_bytes() == before

    def test_it_applies_only_what_the_database_lacks(self, database: Database, migrations) -> None:
        set_up_database(database, migrations=migrations(CREATE_ITEMS))

        applied = set_up_database(database, migrations=migrations(CREATE_ITEMS, ALTER_ITEMS, CREATE_LAST))

        assert applied == ["0002", "0003"]
        assert _version(database) == "0003"

    def test_a_table_that_is_altered_keeps_its_rows(self, database: Database, migrations) -> None:
        """The rows that refer to others too: the copy that SQLite needs drops the table they refer to."""
        set_up_database(database, migrations=migrations(CREATE_ITEMS, ALTER_ITEMS))

        with database.read() as connection:
            rows = connection.execute(text("SELECT id, name, parent, size FROM items ORDER BY id")).all()
        assert [tuple(row) for row in rows] == [(1, "one", None, 0), (2, "two", 1, 0)]

    @pytest.mark.parametrize("isolation", ["read committed", "repeatable read", "serializable"])
    def test_so_do_two_runs_whatever_a_transaction_sees_by_default(
        self, postgresql_url: str, migrations, isolation: str
    ) -> None:
        """The one that waited for its turn must see what the other did meanwhile."""
        by_default = sql.SQL("ALTER DATABASE {} SET default_transaction_isolation = {}")
        with psycopg.connect(postgresql_url, autocommit=True) as admin:
            admin.execute(by_default.format(sql.Identifier(admin.info.dbname), sql.Literal(isolation)))

        self.test_two_runs_at_once_apply_each_migration_once(postgresql_url, migrations)

    def test_two_runs_at_once_apply_each_migration_once(self, database_url: str, migrations) -> None:
        folder = migrations(CREATE_ITEMS, ALTER_ITEMS, CREATE_LAST)
        start = threading.Barrier(4)

        def run() -> list[str]:
            opened = Database(database_url, create=True)
            try:
                start.wait(timeout=30)
                return set_up_database(opened, migrations=folder)
            finally:
                opened.close()

        with ThreadPoolExecutor(max_workers=4) as pool:
            runs = [future.result(timeout=60) for future in [pool.submit(run) for _ in range(4)]]

        assert sorted(version for applied in runs for version in applied) == ["0001", "0002", "0003"]


class TestARunThatIsCutOff:
    def test_a_migration_that_stops_leaves_nothing_of_it(self, database: Database, migrations) -> None:
        """The driver of SQLite would commit each CREATE and each ALTER alone, if it were let to."""
        with pytest.raises(MigrationInterruptedError, match="run `pixano init` again") as stopped:
            set_up_database(database, migrations=migrations(CREATE_ITEMS, FAIL_HALFWAY))

        assert "0002" in str(stopped.value) and "cut off" in str(stopped.value)
        assert _version(database) == "0001"
        assert "half" not in _tables(database)
        with database.read() as connection:
            assert connection.scalar(text("SELECT count(name) FROM items")) == 2

        assert set_up_database(database, migrations=migrations(CREATE_ITEMS, ALTER_ITEMS)) == ["0002"]

    @pytest.mark.parametrize("committed", [False, True], ids=["before the commit", "after the commit"])
    def test_a_connection_lost_during_a_commit_is_run_again(
        self, database: Database, migrations, monkeypatch: pytest.MonkeyPatch, committed: bool
    ) -> None:
        """The command cannot know whether the commit took place. The next run reads it in the database."""
        folder = migrations(CREATE_ITEMS, CREATE_LAST)
        dialect = database.engine.dialect
        commit = dialect.do_commit
        commits = []

        def lose_the_second(connection) -> None:
            commits.append(connection)
            if len(commits) != 2:
                return commit(connection)
            if committed:
                commit(connection)
            lost = sqlite3.OperationalError if database.is_sqlite else psycopg.OperationalError
            raise lost("the connection was lost")

        with monkeypatch.context() as patch:
            patch.setattr(dialect, "do_commit", lose_the_second)
            with pytest.raises(MigrationInterruptedError, match="may not be finished"):
                set_up_database(database, migrations=folder)
        database.close()

        assert set_up_database(database, migrations=folder) == ([] if committed else ["0002"])
        assert _version(database) == "0002"
        assert {"items", "last"} <= _tables(database)

    @pytest.mark.parametrize("when", ["during", "between"])
    def test_ctrl_c_says_to_run_it_again(
        self, database: Database, migrations, monkeypatch: pytest.MonkeyPatch, when: str
    ) -> None:
        folder = migrations(CREATE_ITEMS, CREATE_LAST)
        apply = schema._apply

        def interrupted(connection, version: str, migrations: Path) -> None:
            if version == "0002" and when == "between":
                raise KeyboardInterrupt
            apply(connection, version, migrations)
            if version == "0002":
                raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            patch.setattr(schema, "_apply", interrupted)
            with pytest.raises(MigrationInterruptedError, match="run `pixano init` again"):
                set_up_database(database, migrations=folder)

        assert _version(database) == "0001"
        assert "last" not in _tables(database)
        assert set_up_database(database, migrations=folder) == ["0002"]

    @pytest.mark.parametrize("applied", [["0001"], []], ids=["after a migration", "before the first"])
    def test_ctrl_c_while_it_waits_to_try_again(
        self, database: Database, migrations, monkeypatch: pytest.MonkeyPatch, applied: list[str]
    ) -> None:
        folder = migrations(CREATE_ITEMS, CREATE_LAST)
        write = database.write
        done: list[str] = []

        def write_then_fail(**options: object):
            if len(done) == len(applied):
                raise DatabaseUnreachableError("connection refused")
            done.append("a migration")
            return write(**options)

        def interrupted(seconds: float) -> None:
            raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            patch.setattr(database, "write", write_then_fail)
            patch.setattr(schema.time, "sleep", interrupted)
            # Nothing was changed: only a Ctrl-C.
            expected = MigrationInterruptedError if applied else KeyboardInterrupt
            with pytest.raises(expected, match="run `pixano init` again" if applied else None):
                set_up_database(database, migrations=folder)

        assert applied + set_up_database(database, migrations=folder) == ["0001", "0002"]

    def test_ctrl_c_before_the_first_migration_is_only_that(
        self, database: Database, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def interrupted(connection) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(schema, "lock_migrations", interrupted)

        with pytest.raises(KeyboardInterrupt):
            set_up_database(database)


class TestAConnectionThatStalls:
    """PostgreSQL opened the connection, and answers nothing on it (ARCH-60)."""

    @pytest.fixture(autouse=True)
    def short(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(schema, "ATTEMPT_S", 0.5)
        monkeypatch.setattr(schema, "LEAST_ATTEMPT_S", 0.5)

    def test_the_command_ends_and_says_that_nothing_was_changed(self, stalled_url: str) -> None:
        database = Database(stalled_url, create=True)
        reasons: list[str] = []

        def run() -> None:
            set_up_database(database, wait_s=1.5, on_wait=reasons.append)

        with ThreadPoolExecutor(max_workers=1) as pool:
            started = time.monotonic()
            with pytest.raises(DatabaseUnreachableError, match="nothing within .* Nothing was changed"):
                pool.submit(run).result(timeout=10)
        assert time.monotonic() - started < 5
        assert len(reasons) == 1
        database.close()

    def test_nor_do_hosts_that_never_open_one_hold_it(self, silent_hosts_url: str) -> None:
        database = Database(silent_hosts_url, create=True)

        started = time.monotonic()
        with pytest.raises(DatabaseUnreachableError, match="Nothing was changed"):
            set_up_database(database, wait_s=1.5)

        assert time.monotonic() - started < 4
        database.close()

    def test_a_host_that_answers_is_found_behind_silent_ones(
        self, behind_silent_hosts_url: Callable[[int], str], migrations, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """With the times of a release: each attempt begins again at the first host."""
        monkeypatch.setattr(schema, "LEAST_ATTEMPT_S", 5.0)
        monkeypatch.setattr(schema, "ATTEMPT_S", 10.0)
        database = Database(behind_silent_hosts_url(2), create=True)
        reasons: list[str] = []

        assert set_up_database(database, migrations=migrations(CREATE_ITEMS), on_wait=reasons.append) == ["0001"]
        assert reasons == []
        database.close()

    @pytest.mark.parametrize("url", ["stalled_url", "silent_hosts_url"])
    def test_ctrl_c_is_not_lost(
        self, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, url: str
    ) -> None:
        """psycopg catches it, then waits for the server again: only an error of the connection comes out."""
        monkeypatch.setattr(schema, "LEAST_ATTEMPT_S", 1.0)
        database = Database(request.getfixturevalue(url), create=True)
        # A process that a shell starts in the background ignores the signal.
        before = signal.signal(signal.SIGINT, signal.default_int_handler)
        ctrl_c = threading.Timer(0.2, signal.raise_signal, (signal.SIGINT,))
        ctrl_c.start()

        started = time.monotonic()
        try:
            with pytest.raises(KeyboardInterrupt):
                set_up_database(database, wait_s=8)
        finally:
            signal.signal(signal.SIGINT, before)

        assert time.monotonic() - started < 4
        ctrl_c.join()
        database.close()

    def test_the_next_connection_is_tried(self, stalled_at_first_url: Callable[[int], str], migrations) -> None:
        database = Database(stalled_at_first_url(1), create=True)

        with ThreadPoolExecutor(max_workers=1) as pool:
            running = pool.submit(set_up_database, database, wait_s=20, migrations=migrations(CREATE_ITEMS))
            assert running.result(timeout=20) == ["0001"]
        database.close()

    def test_a_migration_takes_the_time_that_it_needs(self, postgresql_url: str, migrations) -> None:
        """Once it has begun, nothing cuts it."""
        database = Database(postgresql_url, create=True)
        slow = CREATE_ITEMS + '    op.execute("SELECT pg_sleep(1.5)")\n'

        assert set_up_database(database, wait_s=1, migrations=migrations(slow, CREATE_LAST)) == ["0001", "0002"]
        database.close()

    def test_one_that_is_cut_as_the_migration_would_begin_is_not_migrated(
        self, postgresql_url: str, migrations, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The time is up between the last answer of the database and the migration."""
        stop_bounding, slow = schema.stop_bounding, [True]
        applied: list[str] = []
        apply = schema._apply

        def stop_late(connection) -> None:
            stop_bounding(connection)
            if slow:
                time.sleep(1)
                slow.clear()

        def record(connection, version: str, folder: Path) -> None:
            applied.append(version)
            apply(connection, version, folder)

        monkeypatch.setattr(schema, "stop_bounding", stop_late)
        monkeypatch.setattr(schema, "_apply", record)
        database = Database(postgresql_url, create=True)

        assert set_up_database(database, wait_s=20, migrations=migrations(CREATE_ITEMS)) == ["0001"]
        assert applied == ["0001"]
        database.close()


class TestADatabaseThatDoesNotAnswer:
    @contextmanager
    def _held(self, url: str) -> Iterator[None]:
        """Another process migrates, and takes its time."""
        other = Database(url, create=True)
        try:
            with other.write() as connection:
                schema.lock_migrations(connection)
                yield
        finally:
            other.close()

    def test_a_lock_that_another_holds_is_waited_for_no_longer(self, database: Database, database_url: str) -> None:
        told: list[str] = []
        with self._held(database_url):
            started = time.monotonic()
            with pytest.raises(DatabaseUnreachableError, match="Nothing was changed"):
                set_up_database(database, wait_s=0.1, on_wait=told.append)
            assert time.monotonic() - started < 1

        assert len(told) <= 1
        assert "default_library" not in _tables(database)
        assert set_up_database(database, wait_s=0.1)[-1] == expected_version()

    def test_a_table_that_another_holds_is_waited_for_no_longer(self, postgresql_url: str) -> None:
        """The version is read before the first migration, and that read may wait too."""
        database = Database(postgresql_url, create=True)
        set_up_database(database)
        with psycopg.connect(postgresql_url) as other:
            other.execute("LOCK TABLE alembic_version IN ACCESS EXCLUSIVE MODE")
            started = time.monotonic()
            with pytest.raises(DatabaseUnreachableError):
                set_up_database(database, wait_s=0.1)
            assert time.monotonic() - started < 2
        database.close()

    def test_a_migration_itself_has_no_time_limit(self, postgresql_url: str, migrations) -> None:
        database = Database(postgresql_url, create=True)
        slow = "def upgrade():\n    op.execute('SELECT pg_sleep(1.5)')\n"

        assert set_up_database(database, wait_s=0.1, migrations=migrations(slow)) == ["0001"]
        database.close()

    def test_a_commit_still_waits_for_a_reader(self, tmp_path: Path) -> None:
        """On SQLite a reader holds the commit back, and by then the migration has begun."""
        url = default_database_url(tmp_path)
        made = Database(url, create=True)
        with made.write() as connection:
            connection.execute(text("CREATE TABLE t (id int)"))
        reader = sqlite3.connect(made.sqlite_path, isolation_level=None, check_same_thread=False)
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM t").fetchall()
        threading.Timer(0.8, reader.close).start()

        assert set_up_database(made, wait_s=0.1)[-1] == expected_version()
        made.close()

    def test_it_fails_after_a_bounded_time(self) -> None:
        told: list[str] = []

        with pytest.raises(DatabaseUnreachableError, match="Nothing was changed"):
            set_up_database(Database(UNREACHABLE_DATABASE_URL), wait_s=0.2, on_wait=told.append)

        assert len(told) == 1

    def test_it_waits_for_a_database_that_has_just_started(
        self, database: Database, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(schema, "RETRY_S", 0.01)
        write = database.write
        refused: list[bool] = []

        def refuse_twice(**options: object):
            if len(refused) < 2:
                refused.append(True)
                raise DatabaseUnreachableError("the database system is starting up")
            return write(**options)

        monkeypatch.setattr(database, "write", refuse_twice)

        assert set_up_database(database)[-1] == expected_version()
        assert len(refused) == 2


def test_a_check_waits_no_longer_than_it_is_told(database: Database, database_url: str) -> None:
    """Another process has the database to itself, and PostgreSQL would wait for as long as it does."""
    set_up_database(database)
    if database.is_sqlite:
        other = sqlite3.connect(database.sqlite_path, isolation_level=None)
        other.execute("BEGIN EXCLUSIVE")
    else:
        other = psycopg.connect(database_url)
        other.execute("LOCK TABLE alembic_version IN ACCESS EXCLUSIVE MODE")
    try:
        started = time.monotonic()
        with pytest.raises(DatabaseUnreachableError):
            check_schema(database, wait_s=0.1)
        assert time.monotonic() - started < 2
    finally:
        other.close()

    check_schema(database, wait_s=0.1)


class TestAVersionThatThisReleaseDoesNotKnow:
    def test_nothing_is_changed_and_nothing_is_to_drop(self, database: Database, migrations) -> None:
        newer = migrations(CREATE_ITEMS, ALTER_ITEMS, CREATE_LAST)
        set_up_database(database, migrations=newer)
        older = migrations(CREATE_ITEMS, ALTER_ITEMS)

        with pytest.raises(DatabaseNotReadyError) as refused:
            set_up_database(database, migrations=older)

        message = str(refused.value)
        assert "0003" in message and "0002" in message and "newer release" in message
        assert "drop" not in message.lower()
        assert _version(database) == "0003"
        with pytest.raises(DatabaseNotReadyError, match="newer release"):
            check_schema(database, migrations=older)


class TestCheck:
    def test_a_database_that_is_not_set_up(self, database_url: str, tmp_path: Path) -> None:
        opened = Database(database_url)

        with pytest.raises(DatabaseNotReadyError, match="not set up") as refused:
            check_schema(opened, "./data")

        assert "`pixano init ./data`" in str(refused.value) and expected_version() in str(refused.value)
        assert not (tmp_path / "data").exists()

    @pytest.mark.parametrize("where", ["data/.pixano", "elsewhere"])
    def test_the_command_is_the_one_for_the_file_that_is_configured(self, tmp_path: Path, where: str) -> None:
        """Without the variable, it would set up another database, and the server would be refused again."""
        opened = Database(f"sqlite:///{tmp_path / where}/pixano.sqlite")

        with pytest.raises(DatabaseNotReadyError) as refused:
            check_schema(opened, tmp_path / "data")

        assert ("with the same PIXANO_DATABASE_URL" in str(refused.value)) == (where == "elsewhere")

    def test_a_file_that_cannot_be_looked_at_does_not_answer(self, tmp_path: Path, monkeypatch) -> None:
        """Its storage died, or its folder is closed to this user. Not a file that is missing (API-90)."""
        database = Database(default_database_url(tmp_path), create=True)
        set_up_database(database)
        database.close()

        with monkeypatch.context() as patched:
            cut(patched, tmp_path)
            with pytest.raises(DatabaseUnreachableError, match="does not answer"):
                check_schema(Database(database.url))

        check_schema(Database(database.url))

    @pytest.mark.skipif(not has_postgresql(), reason="PIXANO_TEST_DATABASE_URL not set")
    @pytest.mark.parametrize("encoding", ["UTF8", "LATIN1", "SQL_ASCII"])
    def test_the_encoding_that_counts_is_that_of_the_database(self, monkeypatch, encoding: str) -> None:
        """Not the one that the environment, or the database, has a connection ask for.

        `SQL_ASCII` is what PostgreSQL makes where the locale is `C`: it says nothing of its text.
        """
        name, url = create_database("pixano_encoded", encoding)
        try:
            with psycopg.connect(url) as admin:
                admin.execute(
                    sql.SQL("ALTER DATABASE {} SET client_encoding = 'SQL_ASCII'").format(sql.Identifier(name))
                )
            for asked in (None, "UTF8", "SQL_ASCII"):
                if asked is not None:
                    monkeypatch.setenv("PGCLIENTENCODING", asked)
                opened = Database(url, create=True)
                if encoding == "SQL_ASCII":
                    with pytest.raises(DatabaseNotReadyError, match="its encoding is SQL_ASCII"):
                        set_up_database(opened)
                else:
                    set_up_database(opened)
                    check_schema(opened)
                    with opened.read() as connection:
                        assert connection.scalar(text("SELECT :name"), {"name": "données"}) == "données"
                opened.close()
        finally:
            drop_database(name)

    @pytest.mark.parametrize(
        ("data_dir", "argument"),
        [(Path("my data"), "'my data'"), (S3Path("/bucket/data"), "s3://bucket/data")],
        ids=["with a space", "on S3"],
    )
    def test_the_command_can_be_typed_as_it_is(self, tmp_path: Path, data_dir: Path, argument: str) -> None:
        with pytest.raises(DatabaseNotReadyError) as refused:
            check_schema(Database(f"sqlite:///{tmp_path}/pixano.sqlite"), data_dir)

        assert f"`pixano init {argument}`" in str(refused.value)

    def test_an_empty_sqlite_file(self, tmp_path: Path) -> None:
        """What `sqlite3.connect` leaves when it is given a path by mistake."""
        file = tmp_path / "empty.sqlite"
        file.touch()

        with pytest.raises(DatabaseNotReadyError, match="not set up"):
            check_schema(Database(f"sqlite:///{file}"))

        assert file.stat().st_size == 0

    def test_a_database_that_is_behind(self, database: Database, migrations) -> None:
        set_up_database(database, migrations=migrations(CREATE_ITEMS))

        with pytest.raises(DatabaseNotReadyError, match="behind") as refused:
            check_schema(database, "./data", migrations=migrations(CREATE_ITEMS, ALTER_ITEMS))

        assert all(part in str(refused.value) for part in ("`pixano init ./data`", "0001", "0002"))

    def test_a_file_that_is_no_database(self, tmp_path: Path) -> None:
        file = tmp_path / "notes.txt"
        file.write_text("not a database, for longer than the header of one. " * 100)

        with pytest.raises(DatabaseNotReadyError, match="cannot be used"):
            check_schema(Database(f"sqlite:///{file}"))

    def test_a_postgresql_role_that_can_create_nothing_is_enough(self, postgresql_url: str) -> None:
        """What the server runs with (ARCH-7): it reads the version, and writes rows."""
        owner = Database(postgresql_url, create=True)
        set_up_database(owner)
        owner.close()
        role = f"server_{postgresql_url.rpartition('pixano_db_')[2][:12].strip()}"
        with psycopg.connect(postgresql_url, autocommit=True) as admin:
            admin.execute(sql.SQL("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
            admin.execute(
                sql.SQL("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {}").format(
                    sql.Identifier(role)
                )
            )
        server = Database(psycopg.conninfo.make_conninfo(postgresql_url, options=f"-crole={role}"))
        try:
            check_schema(server)
            with pytest.raises(DatabaseNotReadyError, match="permission denied"), server.write() as connection:
                connection.execute(text("CREATE TABLE refused (id int)"))
        finally:
            server.close()
            with psycopg.connect(postgresql_url, autocommit=True) as admin:
                admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
                admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
