# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What a server does with its production database when it starts, and with a library that was lost."""

import json
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pixano.api import startup
from pixano.api.main import create_app
from pixano.api.settings import Settings, get_settings
from pixano.api.startup import DATABASE_NOT_CHECKED_YET
from pixano.cli import app as cli
from pixano.datasets import Dataset
from pixano.datasets.io import import_dataset
from pixano.datasets.utils.errors import LIBRARY_MISSING
from pixano.db import Database, DatabaseNotReadyError, DatabaseUnreachableError, expected_version, set_up_database
from tests.datasets.io import test_hardening as hardening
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


@pytest.fixture
def down(monkeypatch: pytest.MonkeyPatch) -> dict[str, bool]:
    """A switch: while it is on, the database refuses every connection."""
    switch = {"on": True}
    check = startup.check_schema

    def check_schema(*args: object) -> None:
        if switch["on"]:
            raise DatabaseUnreachableError("connection refused")
        check(*args)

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
