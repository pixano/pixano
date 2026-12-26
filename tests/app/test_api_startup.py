# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What a server does with its production database when it starts, and with a library that was lost."""

import errno
import json
import os
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, nullcontext
from pathlib import Path
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pixano.api import main, startup
from pixano.api.main import create_app
from pixano.api.settings import Settings, get_settings
from pixano.api.startup import DATABASE_NOT_CHECKED_YET, STORAGE_NOT_PREPARED_YET
from pixano.cli import app as cli
from pixano.datasets import Dataset
from pixano.datasets.io import import_dataset
from pixano.datasets.utils.errors import LIBRARY_MISSING
from pixano.db import (
    Database,
    DatabaseNotReadyError,
    DatabaseUnreachableError,
    default_database_url,
    expected_version,
    set_up_database,
)
from tests.datasets.io import test_hardening as hardening
from tests.fixtures.deployment import deploy


UNREACHABLE_DATABASE_URL = "postgresql://pixano@127.0.0.1:1/pixano"


def _client_of(settings: Settings, make: Callable = deploy, **options: object) -> TestClient:
    """A client of the app as the public factory makes it: nothing is overridden."""
    return TestClient(make(settings, **options))


def _until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "it did not happen within 10 s"
        time.sleep(0.01)


@pytest.fixture
def down(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """A switch: while it is on, the database refuses every connection."""
    switch = {"on": True}
    check = startup.check_schema

    def check_schema(*args: object, **options: object) -> None:
        if switch["on"]:
            raise DatabaseUnreachableError("connection refused")
        check(*args, **options)

    monkeypatch.setattr(startup, "check_schema", check_schema)
    monkeypatch.setattr(startup, "RETRY_S", 0.01)
    return switch


def _to_an_older_layout(dataset: Path) -> str:
    """Make the next one that opens a dataset upgrade it; return the dataset's id."""
    info_file = dataset / "info.json"
    info = json.loads(info_file.read_text(encoding="utf-8"))
    info.pop("spec_version", None)
    info_file.write_text(json.dumps(info), encoding="utf-8")
    return info["id"]


class TestADatabaseThatIsNotReady:
    def test_the_server_does_not_start_without_it(self, tmp_path: Path) -> None:
        with pytest.raises(DatabaseNotReadyError, match="pixano init"):
            create_app(Settings(data_dir=tmp_path / "data"))

        assert not (tmp_path / "data").exists()

    def test_nor_on_one_that_is_behind(self, tmp_path: Path, database_url: str) -> None:
        """The version table alone: a database that an older release would have made."""
        database = Database(database_url, create=True)
        set_up_database(database)
        with database.write() as connection:
            connection.exec_driver_sql("DELETE FROM alembic_version")
        database.close()

        with pytest.raises(DatabaseNotReadyError, match=expected_version()):
            create_app(Settings(data_dir=tmp_path / "data", PIXANO_DATABASE_URL=database_url))

        assert not (tmp_path / "data" / "library").exists()

    def test_the_command_says_what_to_run(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PIXANO_DATABASE_URL", raising=False)

        result = CliRunner().invoke(cli, ["server", "run", str(tmp_path / "data")])

        assert result.exit_code == 1
        assert f"pixano init {tmp_path / 'data'}" in result.output

    def test_a_data_directory_on_s3_says_that_it_needs_postgresql(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("PIXANO_DATABASE_URL", raising=False)

        result = CliRunner().invoke(cli, ["server", "run", "s3://bucket/data", "--aws-secret-key", "s3cret"])

        assert result.exit_code == 1
        assert result.output.startswith("Error: ") and "PIXANO_DATABASE_URL" in result.output
        assert "s3cret" not in result.output

    def test_a_setting_that_is_wrong_is_named(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PIXANO_STATISTICS_AFTER_IMPORT", "maybe")

        result = CliRunner().invoke(cli, ["server", "run", str(tmp_path)])

        assert result.exit_code == 1
        assert result.output.startswith("Error: PIXANO_STATISTICS_AFTER_IMPORT: ") and "maybe" not in result.output


class TestADatabaseThatDoesNotAnswer:
    def test_the_server_is_live_then_ready_once_it_answers(self, tmp_path: Path, down: dict[str, bool]) -> None:
        with _client_of(Settings(data_dir=tmp_path)) as client:
            assert client.get("/health/live").status_code == 200
            response = client.get("/health/ready")
            assert (response.status_code, "database" in response.json()["missing"]) == (503, True)
            assert not (tmp_path / "library").exists()

            down["on"] = False
            _until(lambda: client.get("/health/ready").status_code == 200)

            assert (tmp_path / "library").is_dir()

    def test_the_server_stops_if_it_is_then_refused(self, tmp_path: Path, down: dict[str, bool]) -> None:
        stopped: list[bool] = []
        settings = Settings(data_dir=tmp_path)
        with _client_of(settings, create_app, stop=lambda: stopped.append(True)) as client:
            assert stopped == []

            down["on"] = False
            _until(lambda: bool(stopped))

            assert "pixano init" in str(client.app.state.database_startup.refusal)
            assert client.get("/health/ready").status_code == 503

    def test_a_postgresql_that_is_down_keeps_nothing_from_starting(self, tmp_path: Path) -> None:
        settings = Settings(data_dir=tmp_path, PIXANO_DATABASE_URL=UNREACHABLE_DATABASE_URL)
        client = _client_of(settings, create_app)

        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").json()["missing"] == ["storage", "database"]


@contextmanager
def _locked(file: Path) -> Iterator[None]:
    """Another process has the SQLite file to itself: whoever opens it waits, and reads nothing."""
    other = sqlite3.connect(file, isolation_level=None)
    other.execute("BEGIN EXCLUSIVE")
    try:
        yield
    finally:
        other.close()


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads and writes any file")
class TestAFileThatIsNotTheServersToUse:
    """`pixano init` was run by another user, say."""

    @pytest.fixture
    def settings(self, tmp_path: Path) -> Iterator[Settings]:
        settings = Settings(data_dir=tmp_path, PIXANO_DATABASE_URL=default_database_url(tmp_path))
        database = Database(settings.database_url, create=True)
        set_up_database(database)
        database.close()
        yield settings
        (tmp_path / ".pixano").chmod(0o755)

    def test_one_that_it_may_not_write_stops_it(self, settings: Settings, tmp_path: Path) -> None:
        (tmp_path / ".pixano").chmod(0o555)

        with pytest.raises(DatabaseNotReadyError, match="write"):
            create_app(settings)

    def test_one_that_it_may_not_read_is_waited_for(self, settings: Settings, tmp_path: Path) -> None:
        """It does not answer (API-90)."""
        (tmp_path / ".pixano").chmod(0)

        with _client_of(settings, create_app) as client:
            assert client.get("/health/live").status_code == 200
            assert "database" in client.get("/health/ready").json()["missing"]

            (tmp_path / ".pixano").chmod(0o755)
            _until(lambda: client.get("/health/ready").status_code == 200)


class TestADatabaseThatTakesItsTime:
    """It takes the connection, then answers nothing. The server is live all the same (API-89)."""

    @pytest.fixture(autouse=True)
    def _short(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(startup, "FIRST_CHECK_S", 0.2, raising=False)
        monkeypatch.setattr(startup, "RETRY_S", 0.01)

    def _serves_then_is_ready(self, settings: Settings, held: contextmanager) -> None:
        with held:
            started = time.monotonic()
            client = _client_of(settings, create_app)
            assert time.monotonic() - started < 2
            client.__enter__()
            assert client.get("/health/live").status_code == 200
            assert client.get("/datasets").status_code == 503
            assert not settings.library_dir.exists()
        try:
            _until(lambda: client.get("/health/ready").status_code == 200)
            assert settings.library_dir.is_dir()
        finally:
            client.__exit__(None, None, None)

    def test_a_sqlite_file_that_another_locks(self, tmp_path: Path) -> None:
        settings = Settings(data_dir=tmp_path, PIXANO_DATABASE_URL=default_database_url(tmp_path))
        database = Database(settings.database_url, create=True)
        set_up_database(database)
        database.close()

        self._serves_then_is_ready(settings, _locked(database.sqlite_path))

    def test_a_table_that_another_locks(self, tmp_path: Path, postgresql_url: str) -> None:
        settings = Settings(data_dir=tmp_path, PIXANO_DATABASE_URL=postgresql_url)
        database = Database(postgresql_url, create=True)
        set_up_database(database)
        database.close()

        @contextmanager
        def held() -> Iterator[None]:
            with psycopg.connect(postgresql_url) as other:
                other.execute("LOCK TABLE alembic_version IN ACCESS EXCLUSIVE MODE")
                yield

        self._serves_then_is_ready(settings, held())

    def test_the_server_stops_if_it_is_then_refused(self, tmp_path: Path) -> None:
        """The attempt in progress is the one that refuses it, whether it ends before the server is up or after."""
        settings = Settings(data_dir=tmp_path, PIXANO_DATABASE_URL=default_database_url(tmp_path))
        file = Database(settings.database_url).sqlite_path
        file.parent.mkdir()
        sqlite3.connect(file).close()
        file.touch()
        stopped: list[bool] = []
        with _locked(file):
            client = _client_of(settings, create_app, stop=lambda: stopped.append(True))

        with client:
            _until(lambda: bool(stopped))
            assert "pixano init" in str(client.app.state.database_startup.refusal)
        assert not (tmp_path / "library").exists() and not (tmp_path / "models").exists()


class TestACheckThatTheServerGivesUp:
    """What it finds afterwards counts for nothing, and it changes nothing (ARCH-7, ARCH-63)."""

    @pytest.fixture(autouse=True)
    def _short(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(startup, "FIRST_CHECK_S", 0.2)
        monkeypatch.setattr(startup, "CHECK_S", 0.5, raising=False)
        monkeypatch.setattr(startup, "RETRY_S", 0.01)

    @pytest.fixture
    def settings(self, tmp_path: Path) -> Settings:
        """A deployment that was initialized, on SQLite."""
        settings = Settings(data_dir=tmp_path, PIXANO_DATABASE_URL=default_database_url(tmp_path))
        database = Database(settings.database_url, create=True)
        set_up_database(database)
        database.close()
        return settings

    @staticmethod
    def _no_check_is_left() -> bool:
        return not any(thread.name == "pixano-database-check" for thread in threading.enumerate())

    def test_one_that_stalls_is_replaced(self, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
        """The first connection never answers, and a new one does."""
        check = startup.check_schema
        begun: list[bool] = []
        answers = threading.Event()

        def stalls_first(*args: object, **options: object) -> None:
            begun.append(True)
            if len(begun) == 1:
                assert answers.wait(20)
            check(*args, **options)

        monkeypatch.setattr(startup, "check_schema", stalls_first)
        with _client_of(settings, create_app) as client:
            try:
                _until(lambda: client.get("/health/ready").status_code == 200)
                settings.library_dir.rename(settings.data_dir / "lost")
            finally:
                answers.set()
            _until(self._no_check_is_left)

            assert not settings.library_dir.exists()
            assert client.get("/health/ready").json()["missing"] == ["storage"]

    def test_one_that_ends_after_the_server_makes_nothing(self, settings: Settings) -> None:
        """A notebook goes on once its server has stopped."""
        file = Database(settings.database_url).sqlite_path
        with _locked(file):
            with _client_of(settings, create_app) as client:
                assert client.get("/health/live").status_code == 200

        _until(self._no_check_is_left)
        assert not settings.library_dir.exists()
        database = Database(settings.database_url)
        with database.read() as connection:
            assert connection.exec_driver_sql("SELECT count(*) FROM default_library").scalar() == 0
        database.close()

        # The same app may start again.
        with client:
            _until(lambda: client.get("/health/ready").status_code == 200)

    def test_the_recovery_that_has_begun_ends_before_the_server(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        file = Database(settings.database_url).sqlite_path
        begun, ended = threading.Event(), threading.Event()

        def recover(*_: object) -> None:
            begun.set()
            time.sleep(0.3)
            ended.set()

        monkeypatch.setattr(main, "_recover_imports", recover)
        with _locked(file):
            client = _client_of(settings, create_app)
        with client:
            assert begun.wait(10)

        assert ended.is_set()


class TestAStorageThatHangs:
    """A network mount whose server is down: every look at it blocks, for as long as that lasts (API-89, API-90)."""

    @pytest.fixture
    def settings(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
        monkeypatch.setattr(startup, "FIRST_CHECK_S", 0.2)
        monkeypatch.setattr(startup, "END_S", 0.5, raising=False)
        monkeypatch.setattr(startup, "RETRY_S", 0.01)
        settings = Settings(data_dir=tmp_path, PIXANO_DATABASE_URL=default_database_url(tmp_path))
        database = Database(settings.database_url, create=True)
        set_up_database(database)
        database.close()
        return settings

    @pytest.fixture
    def recovered(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[list[bool], threading.Event]]:
        """The times that the storage was asked, and what has it answer."""
        asked: list[bool] = []
        answers = threading.Event()

        def recover(*_: object) -> None:
            asked.append(True)
            assert answers.wait(20)

        monkeypatch.setattr(main, "_recover_imports", recover)
        yield asked, answers
        answers.set()

    @pytest.mark.parametrize("late", [False, True], ids=["from the start", "once the database answers"])
    def test_the_server_is_live_then_ready_once_it_answers(
        self, settings: Settings, recovered: tuple[list[bool], threading.Event], late: bool
    ) -> None:
        asked, answers = recovered
        started = time.monotonic()
        with _locked(Database(settings.database_url).sqlite_path) if late else nullcontext():
            client = _client_of(settings, create_app)
        assert time.monotonic() - started < 2

        with client:
            _until(lambda: bool(asked))
            self._is_live_and_waits_for_the_storage(client)

            answers.set()
            _until(lambda: client.get("/health/ready").status_code == 200)
            assert client.get("/datasets").status_code == 200
        assert asked == [True]

    def test_so_is_one_that_makes_its_library(self, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
        """The first start. The check that makes the folder is not given up for another, which would hang there too."""
        monkeypatch.setattr(startup, "CHECK_S", 0.3)
        asked: list[bool] = []
        answers = threading.Event()
        mkdir = Path.mkdir

        def hangs(folder: Path, *args: Any, **options: Any) -> None:
            if folder == settings.library_dir:
                asked.append(True)
                assert answers.wait(20)
            mkdir(folder, *args, **options)

        monkeypatch.setattr(Path, "mkdir", hangs)
        with _client_of(settings, create_app) as client:
            time.sleep(1)
            self._is_live_and_waits_for_the_storage(client)

            answers.set()
            _until(lambda: client.get("/health/ready").status_code == 200)
        assert asked == [True]

    @staticmethod
    def _is_live_and_waits_for_the_storage(client: TestClient) -> None:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").json()["missing"] == ["storage"]
        refused = client.get("/datasets")
        assert (refused.status_code, refused.json()) == (503, {"detail": STORAGE_NOT_PREPARED_YET})

    @pytest.mark.parametrize("late", [False, True], ids=["from the start", "once the database answers"])
    def test_the_server_ends_without_it(
        self, settings: Settings, recovered: tuple[list[bool], threading.Event], late: bool
    ) -> None:
        asked, _ = recovered
        with _locked(Database(settings.database_url).sqlite_path) if late else nullcontext():
            client = _client_of(settings, create_app)
        with client:
            _until(lambda: bool(asked))
            ending = time.monotonic()

        assert time.monotonic() - ending < 3

    def test_its_work_there_is_begun_again_when_no_thread_could_do_it(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        start, refused = threading.Thread.start, []

        def refuse(thread: threading.Thread) -> None:
            if thread.name == "pixano-storage-work" and not refused:
                refused.append(thread)
                raise RuntimeError("can't start new thread")
            start(thread)

        monkeypatch.setattr(threading.Thread, "start", refuse)
        with _locked(Database(settings.database_url).sqlite_path):
            client = _client_of(settings, create_app)

        with client:
            _until(lambda: client.get("/health/ready").status_code == 200)
        assert refused

    def test_the_server_ends_when_its_work_there_fails_meanwhile(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        begun = threading.Event()

        def fail(*_: object) -> None:
            begun.set()
            time.sleep(0.2)
            raise RuntimeError("Symlink loop")

        monkeypatch.setattr(main, "_recover_imports", fail)
        with _locked(Database(settings.database_url).sqlite_path):
            client = _client_of(settings, create_app)

        def serve() -> None:
            with client:
                assert begun.wait(10)

        server = threading.Thread(target=serve, daemon=True)
        server.start()
        server.join(5)
        assert not server.is_alive()


class TestADatabaseThatIsReplaced:
    """An empty one takes the place of the one that is being checked (ARCH-7)."""

    @pytest.fixture
    def first_check_is_short(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """For a test that holds the database. The others need the first check to end, however slow the machine is."""
        monkeypatch.setattr(startup, "FIRST_CHECK_S", 0.2)

    @pytest.fixture
    def settings(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
        monkeypatch.setattr(startup, "RETRY_S", 0.01)
        settings = Settings(data_dir=tmp_path, PIXANO_DATABASE_URL=default_database_url(tmp_path))
        database = Database(settings.database_url, create=True)
        set_up_database(database)
        database.close()
        return settings

    @staticmethod
    def _replace(settings: Settings) -> None:
        file = Database(settings.database_url).sqlite_path
        other = file.with_name("other")
        other.touch()
        other.replace(file)

    @staticmethod
    def _put_behind(file: Path) -> None:
        """Leave the tables, and no version."""
        with closing(sqlite3.connect(file)) as connection:
            connection.execute("DELETE FROM alembic_version")
            connection.commit()

    def _is_refused(self, client: TestClient, stopped: list[bool]) -> None:
        with client:
            _until(lambda: bool(stopped))
            assert "it has no version" in str(client.app.state.database_startup.refusal)
            assert client.get("/datasets").status_code == 503

    @pytest.mark.usefixtures("first_check_is_short")
    def test_while_the_check_waits(self, settings: Settings) -> None:
        stopped: list[bool] = []
        with _locked(Database(settings.database_url).sqlite_path):
            client = _client_of(settings, create_app, stop=lambda: stopped.append(True))
            self._replace(settings)

        self._is_refused(client, stopped)
        assert not settings.library_dir.exists()

    def test_while_the_imports_are_recovered(self, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
        stopped: list[bool] = []
        monkeypatch.setattr(main, "_recover_imports", lambda settings, _: self._replace(settings))

        self._is_refused(_client_of(settings, create_app, stop=lambda: stopped.append(True)), stopped)

    @pytest.mark.usefixtures("first_check_is_short")
    def test_before_the_server_takes_the_check_over(self, settings: Settings) -> None:
        """The check ends well after the app is made, and the app is started later still."""
        stopped: list[bool] = []
        with _locked(Database(settings.database_url).sqlite_path):
            client = _client_of(settings, create_app, stop=lambda: stopped.append(True))
        _until(settings.library_dir.is_dir)
        time.sleep(0.1)
        self._replace(settings)

        self._is_refused(client, stopped)

    @pytest.mark.usefixtures("first_check_is_short")
    def test_in_place_before_the_server_takes_the_check_over(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """What an old check found is not enough for the work on the storage either."""
        stopped: list[bool] = []
        prepared: list[Settings] = []
        monkeypatch.setattr(main, "_recover_imports", lambda settings, _: prepared.append(settings))
        file = Database(settings.database_url).sqlite_path
        with _locked(file):
            client = _client_of(settings, create_app, stop=lambda: stopped.append(True))
        _until(settings.library_dir.is_dir)
        time.sleep(0.1)
        self._put_behind(file)

        self._is_refused(client, stopped)
        assert prepared == []

    def test_between_the_schema_and_the_library(self, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
        """By one that has the tables, at a version that is not that of the release."""
        stopped: list[bool] = []
        check_schema, replaced = startup.check_schema, []

        def check_then_replace(*args: object, **options: object) -> None:
            check_schema(*args, **options)
            if not replaced:
                replaced.append(True)
                file = Database(settings.database_url).sqlite_path
                other = file.with_name("other")
                shutil.copy(file, other)
                self._put_behind(other)
                other.replace(file)

        monkeypatch.setattr(startup, "check_schema", check_then_replace)
        client = _client_of(settings, create_app, stop=lambda: stopped.append(True))
        assert not client.app.state.database_startup.passed

        self._is_refused(client, stopped)
        assert not settings.library_dir.exists()

    def test_before_the_app_is_started(self, settings: Settings) -> None:
        stopped: list[bool] = []
        client = _client_of(settings, create_app, stop=lambda: stopped.append(True))
        assert client.app.state.database_startup.passed
        self._replace(settings)

        self._is_refused(client, stopped)

    def test_removed_before_the_app_is_started(self, settings: Settings) -> None:
        stopped: list[bool] = []
        client = _client_of(settings, create_app, stop=lambda: stopped.append(True))
        Database(settings.database_url).sqlite_path.unlink()

        with client:
            _until(lambda: bool(stopped))
            assert "pixano init" in str(client.app.state.database_startup.refusal)
            assert client.get("/datasets").status_code == 503

    @staticmethod
    def _empty(file: Path) -> None:
        with closing(sqlite3.connect(":memory:")) as empty, closing(sqlite3.connect(file)) as target:
            empty.backup(target)

    @pytest.mark.parametrize("how", ["restored", "truncated", "copied over"])
    def test_in_place_before_the_app_is_started(self, settings: Settings, how: str) -> None:
        """The file is the same one for the system, and its content is another."""
        stopped: list[bool] = []
        client = _client_of(settings, create_app, stop=lambda: stopped.append(True))
        file = Database(settings.database_url).sqlite_path
        number = file.stat().st_ino
        if how == "restored":
            self._empty(file)
        elif how == "truncated":
            file.write_bytes(b"")
        else:
            behind = file.with_name("behind")
            shutil.copy(file, behind)
            self._put_behind(behind)
            file.write_bytes(behind.read_bytes())
        assert file.stat().st_ino == number

        self._is_refused(client, stopped)

    def test_in_place_while_the_imports_are_recovered_late(
        self, settings: Settings, down: dict[str, bool], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """What a server does on the storage takes time: the last thing before it serves is a check."""
        stopped: list[bool] = []
        file = Database(settings.database_url).sqlite_path
        monkeypatch.setattr(main, "_recover_imports", lambda *_: self._empty(file))
        client = _client_of(settings, create_app, stop=lambda: stopped.append(True))
        down["on"] = False

        self._is_refused(client, stopped)

    @pytest.mark.parametrize("was_set_up", [True, False], ids=["recorded", "new"])
    def test_in_place_between_the_schema_and_the_library(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch, was_set_up: bool
    ) -> None:
        if was_set_up:
            _client_of(settings, create_app)
        stopped: list[bool] = []
        check_schema = startup.check_schema
        file = Database(settings.database_url).sqlite_path

        def check_then_change(*args: object, **options: object) -> None:
            check_schema(*args, **options)
            self._put_behind(file)

        monkeypatch.setattr(startup, "check_schema", check_then_change)
        with pytest.raises(DatabaseNotReadyError, match="it has no version"):
            _client_of(settings, create_app, stop=lambda: stopped.append(True))

        assert settings.library_dir.exists() == was_set_up

    def test_by_a_sound_one_before_the_app_is_started(self, settings: Settings) -> None:
        """A backup that was restored: it is checked like any other, then served."""
        client = _client_of(settings, create_app)
        file = Database(settings.database_url).sqlite_path
        shutil.copy(file, file.with_name("backup"))
        file.with_name("backup").replace(file)

        with client:
            _until(lambda: client.get("/health/ready").status_code == 200)
            assert client.get("/datasets").status_code == 200

    def test_an_app_that_is_started_again_is_ready_at_once(self, settings: Settings) -> None:
        client = _client_of(settings, create_app)

        for _ in range(2):
            with client:
                assert client.get("/health/ready").status_code == 200


class TestTheSettingsOfTheApp:
    @pytest.fixture
    def elsewhere(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
        """Another deployment, which the environment names."""
        data_dir = tmp_path / "elsewhere"
        (data_dir / "library").mkdir(parents=True)
        monkeypatch.setenv("DATA_DIR", str(data_dir))
        get_settings.cache_clear()
        yield data_dir
        get_settings.cache_clear()

    def test_it_serves_the_deployment_that_it_checked(self, tmp_path: Path, elsewhere: Path) -> None:
        client = _client_of(Settings(data_dir=tmp_path / "data"))

        assert client.get("/health/ready").status_code == 200
        choices = {"level": "record", "element": "bbox", "measure": "count"}
        response = client.post("/statistics/definitions", json={"choices": choices, "label": "Boxes"})

        assert response.status_code == 201, response.text
        assert _files(elsewhere) == {}
        assert _files(tmp_path / "data" / "library") != {}


def _files(folder: Path) -> dict[str, bytes]:
    return {str(path.relative_to(folder)): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()}


class TestStorageBeforeTheDatabaseIsChecked:
    """A server may still be refused: until its database is checked, it changes nothing (ARCH-7)."""

    @pytest.fixture
    def data_dir(self, tmp_path: Path) -> Path:
        """Work for a server that starts, and for one that is read: a crashed overwrite, an old layout."""
        data_dir = tmp_path / "data"
        # First: an import finishes the overwrite that it finds.
        import_dataset(
            tmp_path / "s2", data_dir, hardening._spec("old"), importer=hardening.ToyImporter(num_records=1)
        )
        target, _, trash, _ = hardening.TestOverwriteSwapCrashCells()._seed(tmp_path)
        target.rename(trash)
        return data_dir

    def test_every_route_of_the_api_is_refused(self, data_dir: Path, down: dict[str, bool]) -> None:
        """The reads too: opening a dataset of an older layout upgrades it."""
        old = _to_an_older_layout(data_dir / "library" / "old")
        client = _client_of(Settings(data_dir=data_dir))
        before = _files(data_dir)

        for method, path in [
            ("GET", "/datasets"),
            ("GET", f"/datasets/{old}/records"),
            ("POST", "/statistics/definitions"),
            ("POST", "/io/uploads"),
            ("POST", "/io/imports"),
            ("GET", "/io/jobs"),
            ("POST", "/jobs"),
            ("POST", "/inference/connect"),
        ]:
            response = client.request(method, path, json={} if method == "POST" else None)
            assert (response.status_code, response.json()) == (503, {"detail": DATABASE_NOT_CHECKED_YET}), path

        assert _files(data_dir) == before
        assert client.get("/health/live").status_code == 200
        assert client.get("/app/ui").status_code == 200

    def test_a_database_that_is_refused_late_leaves_the_storage_as_it_was(
        self, data_dir: Path, down: dict[str, bool]
    ) -> None:
        stopped: list[bool] = []
        _to_an_older_layout(data_dir / "library" / "old")
        before = _files(data_dir)

        # No `pixano init` was run: the database that answers is refused.
        with _client_of(Settings(data_dir=data_dir), create_app, stop=lambda: stopped.append(True)) as client:
            down["on"] = False
            _until(lambda: bool(stopped))
            assert client.get("/datasets").status_code == 503

        assert _files(data_dir) == before

    def test_the_recovery_is_done_before_the_first_answer(self, data_dir: Path, down: dict[str, bool]) -> None:
        with _client_of(Settings(data_dir=data_dir)) as client:
            assert client.get("/datasets").status_code == 503
            assert not (data_dir / "library" / "ds").exists()

            down["on"] = False
            _until(lambda: client.get("/datasets").status_code == 200)

            assert Dataset(data_dir / "library" / "ds").open_table("records").count_rows() == 5
            assert list((data_dir / ".pixano" / "journal").iterdir()) == []


class TestTheDefaultLibrary:
    def test_the_first_start_makes_it_and_no_other_does(self, tmp_path: Path) -> None:
        settings = Settings(data_dir=tmp_path)
        assert _client_of(settings).get("/health/ready").status_code == 200
        (tmp_path / "library").rmdir()

        client = _client_of(settings, create_app)

        assert client.get("/health/ready").json()["missing"] == ["storage"]
        assert not (tmp_path / "library").exists()

    def test_a_library_that_the_configuration_names_is_never_made(self, tmp_path: Path) -> None:
        named = tmp_path / "elsewhere"

        client = _client_of(Settings(data_dir=tmp_path, library_dir=str(named)))

        assert client.get("/health/ready").json()["missing"] == ["storage"]
        assert not named.exists() and not (tmp_path / "library").exists()


class TestAFirstStartWithoutItsStorage:
    """The folder of the library cannot be made yet."""

    @pytest.fixture
    def settings(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settings:
        monkeypatch.setattr(startup, "RETRY_S", 0.01)
        settings = Settings(data_dir=tmp_path, PIXANO_DATABASE_URL=default_database_url(tmp_path))
        database = Database(settings.database_url, create=True)
        set_up_database(database)
        database.close()
        return settings

    @staticmethod
    def _fail(monkeypatch: pytest.MonkeyPatch, settings: Settings, code: int) -> dict[str, bool]:
        """A switch: while it is on, the storage has no answer but an error."""
        down, mkdir = {"on": True}, Path.mkdir

        def fail(folder: Path, *args: Any, **options: Any) -> None:
            if down["on"] and folder == settings.library_dir:
                raise OSError(code, os.strerror(code), str(folder))
            mkdir(folder, *args, **options)

        monkeypatch.setattr(Path, "mkdir", fail)
        return down

    @staticmethod
    def _is_live_and_waits_for_the_storage(client: TestClient) -> None:
        assert client.get("/health/live").status_code == 200
        for _ in range(20):  # it tries again meanwhile
            assert client.get("/health/ready").json()["missing"] == ["storage"]
            refused = client.get("/datasets")
            assert (refused.status_code, refused.json()) == (503, {"detail": STORAGE_NOT_PREPARED_YET})

    @pytest.mark.parametrize("code", [errno.ENOTCONN, errno.ETIMEDOUT, errno.EIO, errno.ENOSPC], ids=os.strerror)
    def test_the_server_is_live_then_ready_once_it_answers(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch, code: int
    ) -> None:
        down = self._fail(monkeypatch, settings, code)
        with _client_of(settings, create_app) as client:
            self._is_live_and_waits_for_the_storage(client)

            down["on"] = False
            _until(lambda: client.get("/health/ready").status_code == 200)
            assert client.get("/datasets").status_code == 200

    @pytest.mark.parametrize("link", ["library", "."], ids=["the library", "the data directory"])
    def test_so_is_one_whose_volume_is_not_mounted_yet(
        self, settings: Settings, tmp_path: Path, link: str, caplog: pytest.LogCaptureFixture
    ) -> None:
        """`mkdir` says no more than that a link exists, wherever it leads."""
        data_dir, volume = tmp_path / "data", tmp_path / "volume"
        settings = Settings(data_dir=data_dir, PIXANO_DATABASE_URL=settings.database_url)
        (data_dir / link).parent.mkdir(exist_ok=True)
        (data_dir / link).symlink_to(volume, target_is_directory=True)
        with _client_of(settings, create_app) as client:
            self._is_live_and_waits_for_the_storage(client)
            told = [record.message for record in caplog.records if "waiting for" in record.message]
            assert told == [f"not ready, waiting for the storage: {data_dir / link} is a link that leads to no folder"]

            volume.mkdir()
            _until(lambda: client.get("/health/ready").status_code == 200)
        assert settings.library_dir.is_dir()

    @pytest.mark.parametrize("code", [errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOTDIR], ids=os.strerror)
    def test_what_waiting_does_not_change_ends_it(
        self, settings: Settings, monkeypatch: pytest.MonkeyPatch, code: int
    ) -> None:
        self._fail(monkeypatch, settings, code)

        with pytest.raises(DatabaseNotReadyError, match="the folder of the library cannot be made"):
            create_app(settings)

    def test_so_does_a_file_in_its_place(self, settings: Settings) -> None:
        settings.library_dir.touch()

        with pytest.raises(DatabaseNotReadyError, match="the folder of the library cannot be made"):
            create_app(settings)


class TestAModelsFolderInTheLibrary:
    """Making the one never makes the other (ARCH-63)."""

    @pytest.fixture(params=["library/models", "library/a/models", "link/models", "library"])
    def settings(self, request: pytest.FixtureRequest, tmp_path: Path) -> Settings:
        (tmp_path / "link").symlink_to(tmp_path / "library", target_is_directory=True)
        return Settings(data_dir=tmp_path, models_dir=str(tmp_path / request.param))

    def test_it_is_made_in_a_new_library_and_not_in_a_lost_one(self, settings: Settings, tmp_path: Path) -> None:
        assert _client_of(settings).get("/health/ready").status_code == 200
        assert settings.models_dir.is_dir()
        (settings.models_dir / "sam.onnx").write_bytes(b"model")
        (tmp_path / "library").rename(tmp_path / "lost")

        client = _client_of(settings, create_app)

        assert client.get("/health/ready").json()["missing"] == ["storage"]
        assert client.get("/app_models/sam.onnx").status_code == 404
        assert not (tmp_path / "library").exists()

        (tmp_path / "lost").rename(tmp_path / "library")
        assert client.get("/health/ready").status_code == 200
        assert client.get("/app_models/sam.onnx").content == b"model"

    def test_it_waits_for_the_database(self, settings: Settings, tmp_path: Path, down: dict[str, bool]) -> None:
        with _client_of(settings) as client:
            assert not (tmp_path / "library").exists()

            down["on"] = False
            _until(lambda: client.get("/health/ready").status_code == 200)

            _until(settings.models_dir.is_dir)


def test_a_models_folder_that_cannot_be_made_does_not_end_the_server(tmp_path: Path) -> None:
    """The data directory is not mounted, and its place is not the server's to write in, say."""
    (tmp_path / "file").touch()

    client = _client_of(Settings(data_dir=tmp_path, models_dir=str(tmp_path / "file" / "models")))

    assert client.get("/health/ready").status_code == 200
    assert client.get("/app_models/sam.onnx").status_code == 404


class TestALibraryThatWasLost:
    @pytest.fixture
    def client(self, tmp_path: Path) -> TestClient:
        client = _client_of(Settings(data_dir=tmp_path))
        (tmp_path / "library").rmdir()
        return client

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            ("DELETE", "/datasets/pets/embedding-spaces/clip", None),
            ("POST", "/datasets/pets/entities", {}),
            ("PUT", "/datasets/pets/records/one", {}),
            ("POST", "/statistics/definitions", {}),
            ("POST", "/io/imports", {"source": "/nowhere"}),
            ("POST", "/io/jobs/one/resume", None),
            ("DELETE", "/io/jobs/one", None),
        ],
    )
    def test_a_write_is_refused_and_does_not_make_it(
        self, client: TestClient, tmp_path: Path, method: str, path: str, body: dict | None
    ) -> None:
        """Not a 404: no dataset was deleted."""
        response = client.request(method, path, json=body)

        assert (response.status_code, response.json()) == (503, {"detail": LIBRARY_MISSING})
        assert not (tmp_path / "library").exists()

    def test_what_only_reads_still_answers(self, client: TestClient) -> None:
        assert client.get("/health/live").status_code == 200
        assert client.get("/io/jobs").status_code == 200
