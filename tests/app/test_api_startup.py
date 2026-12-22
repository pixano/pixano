# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What a server does with its production database when it starts, and with a library that was lost."""

import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pixano.api import startup
from pixano.api.main import create_app
from pixano.api.settings import Settings, get_settings
from pixano.cli import app as cli
from pixano.datasets.utils.errors import LIBRARY_MISSING
from pixano.db import Database, DatabaseNotReadyError, DatabaseUnreachableError, expected_version, set_up_database
from tests.fixtures.deployment import deploy


UNREACHABLE_DATABASE_URL = "postgresql://pixano@127.0.0.1:1/pixano"


def _client_of(settings: Settings, make: Callable = deploy, **options: object) -> TestClient:
    app = make(settings, **options)
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app)


def _until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "it did not happen within 10 s"
        time.sleep(0.01)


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


class TestADatabaseThatDoesNotAnswer:
    @pytest.fixture
    def down(self, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, bool]]:
        """A switch: while it is on, the database refuses every connection."""
        switch = {"on": True}
        check = startup.check_schema

        def check_schema(*args: object) -> None:
            if switch["on"]:
                raise DatabaseUnreachableError("connection refused")
            check(*args)

        monkeypatch.setattr(startup, "check_schema", check_schema)
        monkeypatch.setattr(startup, "RETRY_S", 0.01)
        yield switch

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
