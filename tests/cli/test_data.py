# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest
import typer
import yaml
from click.testing import Result
from typer.testing import CliRunner

from pixano.cli import app, data
from pixano.cli.data import _echo_follow_ups
from pixano.datasets import Dataset
from pixano.datasets.io.jobs import FollowUp, JobStore
from pixano.datasets.io.testing import catalogue_of, open_dataset
from pixano.db import Catalogue, Database, default_database_url
from tests.datasets.io._review_fixture import (
    DROPPED_ENTITIES,
    KEPT_ENTITIES,
    REVIEW_DATASET_NAME,
    build_review_dataset,
)
from tests.datasets.io.formats.test_jsonl_importer import SPECS, materialize_corpus
from tests.fixtures.job_queue import queued_jobs
from tests.fixtures.storage import count_stored


runner = CliRunner()


def _init(data_dir: Path) -> Path:
    """Set up a deployment, on the database that the environment configures. Its library is empty."""
    result = runner.invoke(app, ["init", str(data_dir)])
    assert result.exit_code == 0, result.output
    (data_dir / "library").mkdir(parents=True)
    return data_dir


def _dataset(data_dir: Path, name: str = "voc_like") -> Dataset:
    """The dataset of this name, as the catalogue of the deployment finds it."""
    catalogue = _catalogue(data_dir)
    return catalogue.open(catalogue.resolve(name))


def _catalogue(data_dir: Path) -> Catalogue:
    return Catalogue(
        Database(os.environ.get("PIXANO_DATABASE_URL") or default_database_url(data_dir)), data_dir / "library"
    )


def _prepare_source(tmp_path: Path, name: str = "voc_like") -> tuple[Path, Path]:
    """Materialize a golden corpus with its dataset.yaml and an empty data dir."""
    source = materialize_corpus(name, tmp_path / "src")
    spec_payload = {"pixano": 2, "format": "pixano_jsonl", **SPECS[name]}
    (source / "dataset.yaml").write_text(yaml.safe_dump(spec_payload, sort_keys=False))
    return _init(tmp_path / "data"), source


class TestImportCommand:
    def test_dry_run_writes_nothing(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)
        result = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "Dry-run completed" in result.output
        assert not any((data_dir / "library").iterdir())

    def test_import_export_reimport_round_trip(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)

        imported = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"])
        assert imported.exit_code == 0, imported.output
        assert "imported successfully" in imported.output

        dataset = _dataset(data_dir)
        assert dataset.open_table("records").count_rows() == 1

        destination = tmp_path / "exported"
        exported = runner.invoke(app, ["data", "export", str(data_dir), "voc_like", str(destination)])
        assert exported.exit_code == 0, exported.output
        assert (destination / "dataset.yaml").is_file()

        # The exported folder re-imports via its own dataset.yaml — no flags needed.
        data_dir_2 = tmp_path / "data2"
        _init(data_dir_2)
        reimported = runner.invoke(
            app, ["data", "import", str(data_dir_2), str(destination), "--yes", "--name", "voc_like"]
        )
        assert reimported.exit_code == 0, reimported.output
        second = _dataset(data_dir_2)
        first_ids = sorted(row["id"] for row in dataset.open_table("bboxes").search().select(["id"]).to_list())
        second_ids = sorted(row["id"] for row in second.open_table("bboxes").search().select(["id"]).to_list())
        assert second_ids == first_ids

    def test_invalid_source_fails_with_findings(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)
        metadata = source / "train" / "metadata.jsonl"
        metadata.write_text(metadata.read_text() + '{"views": {"imge": "nope.jpg"}}\n')
        result = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"])
        assert result.exit_code == 1
        assert "undeclared_view" in result.output
        assert not any((data_dir / "library").iterdir())

    def test_create_refuses_existing(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)
        assert runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"]).exit_code == 0
        again = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"])
        assert again.exit_code == 1
        assert "already holds a dataset named 'voc_like'" in again.output


class TestTheNameOfADataset:
    """It is compared letter for letter, before the import has a job (IO-147)."""

    @pytest.fixture
    def deployed(self, tmp_path: Path) -> tuple[Path, Path]:
        data_dir, source = _prepare_source(tmp_path)
        assert self._import(data_dir, source, "my-pets").exit_code == 0
        return data_dir, source

    @staticmethod
    def _import(data_dir: Path, source: Path, name: str, mode: str = "create") -> Result:
        options = ["--name", name, "--mode", mode, "--yes"]
        return runner.invoke(app, ["data", "import", str(data_dir), str(source), *options])

    def test_two_names_that_differ_by_a_character_are_two_datasets(self, deployed: tuple[Path, Path]) -> None:
        data_dir, source = deployed

        result = self._import(data_dir, source, "my_pets")

        assert result.exit_code == 0, result.output
        dash, underscore = _dataset(data_dir, "my-pets"), _dataset(data_dir, "my_pets")
        assert dash.id != underscore.id
        assert f"id: {underscore.id}" in result.output
        assert (dash.path.name, underscore.path.name) == (dash.id, underscore.id)

    @pytest.mark.parametrize(
        ("name", "mode", "reason"),
        [("my-pets", "create", "already holds a dataset named 'my-pets'"), ("my_pets", "add", "'my_pets'")],
    )
    def test_an_import_that_the_library_refuses_has_no_job(
        self, deployed: tuple[Path, Path], name: str, mode: str, reason: str
    ) -> None:
        data_dir, source = deployed
        jobs = len(JobStore.for_data_dir(data_dir).list_jobs())

        result = self._import(data_dir, source, name, mode)

        assert result.exit_code == 1
        assert reason in result.output and "Nothing was imported" in result.output
        assert len(JobStore.for_data_dir(data_dir).list_jobs()) == jobs
        assert len(_catalogue(data_dir).list_datasets()) == 1

    def test_a_dataset_is_exported_and_optimized_by_its_name_or_its_id(
        self, deployed: tuple[Path, Path], tmp_path: Path
    ) -> None:
        data_dir, _ = deployed
        for given in ("my-pets", _dataset(data_dir, "my-pets").id):
            exported = runner.invoke(app, ["data", "export", str(data_dir), given, str(tmp_path / given)])
            assert exported.exit_code == 0, exported.output
            assert (tmp_path / given / "dataset.yaml").is_file()
            optimized = runner.invoke(app, ["data", "optimize", str(data_dir), given])
            assert optimized.exit_code == 0, optimized.output

    @pytest.mark.parametrize("command", ["export", "optimize"])
    def test_a_table_that_was_lost_is_named(self, deployed: tuple[Path, Path], tmp_path: Path, command: str) -> None:
        data_dir, _ = deployed
        shutil.rmtree(_dataset(data_dir, "my-pets").path / "db" / "bboxes.lance")
        arguments = [str(tmp_path / "out")] if command == "export" else []

        result = runner.invoke(app, ["data", command, str(data_dir), "my-pets", *arguments])

        assert result.exit_code == 1
        assert "Error: The files of the table 'bboxes' are missing" in result.output

    @pytest.mark.parametrize("command", ["export", "optimize"])
    def test_another_name_is_no_dataset(self, deployed: tuple[Path, Path], tmp_path: Path, command: str) -> None:
        arguments = [str(tmp_path / "out")] if command == "export" else []

        result = runner.invoke(app, ["data", command, str(deployed[0]), "my_pets", *arguments])

        assert result.exit_code == 1
        assert "'my_pets'" in result.output
        assert not (tmp_path / "out").exists()


class TestADatabaseThatStalls:
    """It opens the connection, and answers nothing on it: no import waits for it for good."""

    @pytest.fixture(autouse=True)
    def short(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(data, "DATABASE_TIME_S", 0.5)

    @pytest.mark.parametrize("url", ["stalled_url", "silent_hosts_url"])
    def test_an_import_is_refused_and_no_job_is_made(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, url: str
    ) -> None:
        data_dir, source = _prepare_source(tmp_path)
        monkeypatch.setenv("PIXANO_DATABASE_URL", request.getfixturevalue(url))

        flags = ["--yes", "--no-embeddings", "--no-statistics"]
        started = time.monotonic()
        result = runner.invoke(app, ["data", "import", str(data_dir), str(source), *flags])

        assert result.exit_code == 1
        assert "does not answer" in result.output and "Nothing was imported" in result.output
        assert time.monotonic() - started < 5
        assert JobStore.for_data_dir(data_dir).list_jobs() == []

    def test_so_is_one_that_is_resumed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stalled_url: str
    ) -> None:
        data_dir, _, store = _interrupted_import(tmp_path, monkeypatch)
        job = store.list_jobs()[0]
        monkeypatch.setenv("PIXANO_DATABASE_URL", stalled_url)

        result = runner.invoke(app, ["data", "jobs", str(data_dir), "resume", job.id])

        assert result.exit_code == 1
        assert "Nothing was imported" in result.output
        assert store.get_job(job.id).status == job.status


class TestASQLiteFileThatIsLocked:
    def test_the_time_is_that_of_every_lock(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
        """One process holds the whole file, then lets others read it and still writes."""
        monkeypatch.delenv("PIXANO_DATABASE_URL", raising=False)
        monkeypatch.setattr(data, "DATABASE_TIME_S", 1.0)
        data_dir = _init(tmp_path / "data")
        file = Database(default_database_url(data_dir)).sqlite_path

        with closing(sqlite3.connect(file, isolation_level=None, check_same_thread=False)) as other:
            other.execute("BEGIN EXCLUSIVE")
            # `executescript` ends the transaction in progress first.
            let_read = threading.Timer(0.7, other.executescript, ("BEGIN IMMEDIATE;",))
            let_read.start()
            started = time.monotonic()
            with pytest.raises(typer.Exit), data._open_library(data_dir):
                pytest.fail("the library was opened")
            assert time.monotonic() - started < 1.4
            let_read.join()

        said = capsys.readouterr().err
        assert "locked" in said and "Nothing was imported" in said
        assert "once no other process writes to it" in said
        assert "PIXANO_DATABASE_URL" not in said

    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root opens any folder")
    def test_one_that_cannot_be_opened_is_not_said_to_be(self, tmp_path: Path, monkeypatch, capsys) -> None:
        monkeypatch.delenv("PIXANO_DATABASE_URL", raising=False)
        data_dir = _init(tmp_path / "data")
        data_dir.chmod(0)
        try:
            with pytest.raises(typer.Exit), data._open_library(data_dir):
                pytest.fail("the library was opened")
        finally:
            data_dir.chmod(0o755)

        said = capsys.readouterr().err
        assert "Permission denied" in said and "Nothing was imported" in said
        assert "no other process" not in said


class TestPixelValues:
    """The plan shows what a view declares (IO-144), and an add declares it as its dataset, or not at all (IO-126)."""

    DEPTH = {
        "modality": "depth",
        "dtype": "uint8",
        "unit": "m",
        "scale": 0.01,
        "valid_range": [1, 254],
        "invalid_values": [0, 255],
        "default_display_range": [10, 200],
    }

    @staticmethod
    def _declare(source: Path, pixel_values: dict | None) -> None:
        spec_payload = yaml.safe_load((source / "dataset.yaml").read_text())
        view: dict = {"kind": "image"}
        if pixel_values is not None:
            view["pixel_values"] = pixel_values
        spec_payload["schema"]["views"] = {"image": view}
        (source / "dataset.yaml").write_text(yaml.safe_dump(spec_payload, sort_keys=False))

    def test_add_compares_the_pixel_values_with_the_datasets(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)
        self._declare(source, self.DEPTH)
        created = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"])
        assert created.exit_code == 0, created.output
        assert (
            "- View 'image': Image — pixel values: depth uint8; unit m; value = number × 0.01 + 0.0; valid 1 to 254; "
            "invalid 0, 255; shown on 10 to 200"
        ) in created.output
        # Its images are JPEGs, not value images: they import with a warning (IO-145).
        assert "- Warning: ordinary_image_in_value_view" in created.output

        self._declare(source, {**self.DEPTH, "unit": "mm"})
        added = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes", "--mode", "add"])

        assert added.exit_code == 1
        assert "pixel_values_mismatch" in added.output
        assert "view 'image' has unit 'mm' here and 'm' in the dataset" in added.output
        assert _dataset(data_dir).open_table("records").count_rows() == 1

    def test_an_add_that_declares_none_takes_the_datasets(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)
        self._declare(source, self.DEPTH)
        assert runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"]).exit_code == 0

        self._declare(source, None)
        added = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes", "--mode", "add"])

        assert added.exit_code == 0, added.output
        assert _dataset(data_dir).info.pixel_values["image"].to_declaration() == self.DEPTH

    def test_a_view_that_declares_none_shows_none(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)

        result = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--dry-run"])

        assert result.exit_code == 0, result.output
        assert "pixel values" not in result.output

    @staticmethod
    def _npy_source(root: Path, dtype: str, pixel_values: dict | None) -> Path:
        """A JSONL source of one view `depth` of one `.npy`, of the type given, which declares these pixel values."""
        (root / "train").mkdir(parents=True)
        np.save(root / "train" / "a.npy", np.arange(12, dtype=dtype).reshape(3, 4))
        (root / "train" / "metadata.jsonl").write_text(json.dumps({"id": "a", "views": {"depth": "a.npy"}}) + "\n")
        view: dict = {"kind": "image"}
        if pixel_values is not None:
            view["pixel_values"] = pixel_values
        spec = {"format": "pixano_jsonl", "dataset": {"name": "depth"}, "schema": {"views": {"depth": view}}}
        (root / "dataset.yaml").write_text(yaml.safe_dump(spec, sort_keys=False))
        return root

    def test_an_add_that_declares_none_checks_its_images_at_analyze(self, tmp_path: Path):
        """Against the dataset's pixel values, which its analysis reads in the catalogue (IO-126, IO-145)."""
        data_dir = _init(tmp_path / "data")
        first = self._npy_source(tmp_path / "first", "uint16", {"modality": "depth", "dtype": "uint16"})
        assert runner.invoke(app, ["data", "import", str(data_dir), str(first), "--yes"]).exit_code == 0
        second = self._npy_source(tmp_path / "second", "float32", None)

        added = runner.invoke(app, ["data", "import", str(data_dir), str(second), "--dry-run", "--mode", "add"])

        assert added.exit_code == 1, added.output
        assert "- Error: pixel_type_mismatch" in added.output
        assert "since a dataset keeps the pixel values of its views" in added.output


class TestExportCommand:
    """`--review-status` selects the model annotations to export (spec amendment 2026-10-05)."""

    @staticmethod
    def _data_dir_with_review_dataset(tmp_path: Path) -> Path:
        data_dir = _init(tmp_path / "data")
        build_review_dataset(data_dir / "library" / REVIEW_DATASET_NAME)
        return data_dir

    @pytest.mark.parametrize(
        ("requested", "recorded", "exported"),
        [
            pytest.param(["accepted", "accepted"], ["accepted"], KEPT_ENTITIES, id="accepted-without-repeats"),
            pytest.param(
                ["accepted", "pending"],
                ["pending", "accepted"],
                KEPT_ENTITIES | DROPPED_ENTITIES,
                id="both-in-declaration-order",
            ),
        ],
    )
    def test_review_status_selects_model_annotations(
        self, tmp_path: Path, requested: list[str], recorded: list[str], exported: set[str]
    ):
        data_dir = self._data_dir_with_review_dataset(tmp_path)
        destination = tmp_path / "out"

        flags = [argument for status in requested for argument in ("--review-status", status)]
        result = runner.invoke(app, ["data", "export", str(data_dir), REVIEW_DATASET_NAME, str(destination), *flags])

        assert result.exit_code == 0, result.output
        line = json.loads((destination / "train" / "metadata.jsonl").read_text(encoding="utf-8").splitlines()[1])
        assert {entity["id"] for entity in line["entities"]} == exported
        spec = yaml.safe_load((destination / "dataset.yaml").read_text(encoding="utf-8"))
        assert spec["options"] == {"review_statuses": recorded}

    def test_review_status_applies_to_coco(self, tmp_path: Path):
        data_dir = self._data_dir_with_review_dataset(tmp_path)
        destination = tmp_path / "out"

        result = runner.invoke(
            app,
            ["data", "export", str(data_dir), REVIEW_DATASET_NAME, str(destination)]
            + ["--format", "coco", "--review-status", "accepted"],
        )

        assert result.exit_code == 0, result.output
        document = json.loads((destination / "instances_train.json").read_text(encoding="utf-8"))
        exported = {annotation["pixano_id"] for annotation in document["annotations"]}
        assert exported == {"e_human", "e_truth", "e_accepted", "e_child", "e_mixed"}

    @pytest.mark.parametrize("status", ["bogus", "corrected", "rejected"])
    def test_unknown_review_status_fails_before_writing(self, tmp_path: Path, status: str):
        data_dir = self._data_dir_with_review_dataset(tmp_path)
        destination = tmp_path / "out"

        result = runner.invoke(
            app, ["data", "export", str(data_dir), REVIEW_DATASET_NAME, str(destination), "--review-status", status]
        )

        assert result.exit_code == 1
        assert "review_statuses" in result.output
        assert not destination.exists()


class TestFormatsCommand:
    def test_lists_builtin_formats(self):
        result = runner.invoke(app, ["data", "formats"])
        assert result.exit_code == 0
        assert "pixano_jsonl" in result.output


def test_dataset_maintenance_reports_busy_writer(tmp_path: Path):
    from pixano.datasets.locking import dataset_mutation_lock

    data_dir, source = _prepare_source(tmp_path)
    assert runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"]).exit_code == 0
    folder = _dataset(data_dir).path
    acquired, release = threading.Event(), threading.Event()

    def writer():
        with dataset_mutation_lock(folder):
            acquired.set()
            release.wait(30)

    thread = threading.Thread(target=writer)
    thread.start()
    try:
        assert acquired.wait(10)
        result = runner.invoke(app, ["data", "optimize", str(data_dir), "voc_like"])
        assert result.exit_code == 1, result.output
        assert "being modified" in result.output and "retry" in result.output
    finally:
        release.set()
        thread.join(timeout=10)


@pytest.mark.parametrize("command", ["optimize", "export", "import"])
def test_a_dataset_without_its_database_is_the_reason_given(tmp_path: Path, command: str):
    """A backup is being put back, say. An empty database made in its place would be in the way."""
    data_dir, source = _prepare_source(tmp_path)
    imported = ["data", "import", str(data_dir), str(source), "--yes"]
    assert runner.invoke(app, imported).exit_code == 0
    dataset = _dataset(data_dir)
    db = dataset.path / "db"
    db.rename(tmp_path / "backup")
    commands = {
        "optimize": ["data", "optimize", str(data_dir), "voc_like"],
        "export": ["data", "export", str(data_dir), "voc_like", str(tmp_path / "out")],
        "import": [*imported, "--mode", "add"],
    }

    result = runner.invoke(app, commands[command])

    assert result.exit_code == 1, result.output
    assert f"the files of the dataset '{dataset.id}' are missing from the library" in result.output
    assert not db.exists()


@pytest.mark.parametrize("command", ["optimize", "export"])
def test_a_library_that_is_missing_is_the_reason_given(tmp_path: Path, command: str):
    """Not that the dataset does not exist: its storage is lost, or not mounted."""
    data_dir, source = _prepare_source(tmp_path)
    assert runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"]).exit_code == 0
    (data_dir / "library").rename(tmp_path / "lost")
    args = ["data", command, str(data_dir), "voc_like", *([str(tmp_path / "out")] if command == "export" else [])]

    result = runner.invoke(app, args)

    assert result.exit_code == 1, result.output
    assert "Error: the folder of the library is missing" in result.output
    assert not (tmp_path / "data" / "library").exists() and not (tmp_path / "out").exists()


class TestJobsCommand:
    def test_cli_import_records_into_the_shared_store(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)
        assert runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"]).exit_code == 0

        from pixano.datasets.io.jobs import JobStore

        jobs = JobStore.for_data_dir(data_dir).list_jobs()
        assert jobs and jobs[0].status == "done" and jobs[0].kind == "import"
        assert jobs[0].spec["__source"] == str(source.resolve())
        assert jobs[0].cursor

        listing = runner.invoke(app, ["data", "jobs", str(data_dir), "list"])
        assert listing.exit_code == 0 and "done" in listing.output

        shown = runner.invoke(app, ["data", "jobs", str(data_dir), "show", jobs[0].id])
        assert shown.exit_code == 0 and jobs[0].id in shown.output

    def test_cancel_terminal_job_errors(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)
        runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"])
        from pixano.datasets.io.jobs import JobStore

        job = JobStore.for_data_dir(data_dir).list_jobs()[0]
        result = runner.invoke(app, ["data", "jobs", str(data_dir), "cancel", job.id])
        assert result.exit_code == 1 and "already" in result.output


class TestEmbeddingsAfterTheImport:
    """The embeddings job an import queues once done: asked for, or by default where it can run."""

    @staticmethod
    def _import(tmp_path: Path, *flags: str):
        data_dir, source = _prepare_source(tmp_path)
        result = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes", *flags])
        return result, JobStore.for_data_dir(data_dir).list_jobs()[0]

    def test_by_default_without_a_queue_nothing_is_asked(self, tmp_path: Path):
        result, job = self._import(tmp_path)

        assert result.exit_code == 0, result.output
        assert job.follow_ups == [] and "Embeddings" not in result.output

    def test_by_default_where_the_job_can_run_it_is_queued(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, embeddings_declared: str
    ):
        monkeypatch.setenv("PIXANO_DATABASE_URL", embeddings_declared)
        monkeypatch.setenv("PIXANO_EMBEDDINGS_MODEL", "clip")

        result, job = self._import(tmp_path)

        assert result.exit_code == 0, result.output
        (follow_up,) = job.follow_ups
        assert f"Embeddings (clip) queued as job {follow_up.job_id}" in result.output
        assert queued_jobs(embeddings_declared) == [("embeddings", job.dataset, {"model": "clip"})]

    def test_no_embeddings_asks_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, embeddings_declared: str
    ):
        monkeypatch.setenv("PIXANO_DATABASE_URL", embeddings_declared)
        monkeypatch.setenv("PIXANO_EMBEDDINGS_MODEL", "clip")

        result, job = self._import(tmp_path, "--no-embeddings")

        assert result.exit_code == 0, result.output
        assert job.follow_ups == [] and queued_jobs(embeddings_declared) == []

    def test_asked_for_without_a_queue_the_import_says_why(self, tmp_path: Path):
        """The import is done all the same: its data is in."""
        result, job = self._import(tmp_path, "--embeddings", "--embeddings-model", "clip")

        assert result.exit_code == 0, result.output
        assert job.status == "done"
        assert "Embeddings (clip) not queued: no job queue is configured" in result.output

    def test_asked_for_without_a_model_says_how_to_name_one(self, tmp_path: Path):
        """The command asks no inference: it names its own option."""
        result, _ = self._import(tmp_path, "--embeddings")

        assert result.exit_code == 0, result.output
        assert "Embeddings not queued: no embeddings model — pass --embeddings-model" in result.output

    def test_a_model_named_asks_for_the_job(self, tmp_path: Path):
        result, job = self._import(tmp_path, "--embeddings-model", "clip")

        assert result.exit_code == 0, result.output
        assert "Embeddings (clip) not queued: no job queue is configured" in result.output

    def test_no_embeddings_nor_statistics_reads_no_deployment(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """A setting the server would refuse does not stop an import that asks for no follow-up job."""
        monkeypatch.setenv("PIXANO_EMBEDDINGS_AFTER_IMPORT", "maybe")

        result, job = self._import(tmp_path, "--no-embeddings", "--no-statistics")

        assert result.exit_code == 0, result.output
        assert job.status == "done" and job.follow_ups == []
        assert "not considered" not in result.output

    def test_no_embeddings_alone_reads_the_deployment_for_the_statistics(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("PIXANO_EMBEDDINGS_AFTER_IMPORT", "maybe")

        result, job = self._import(tmp_path, "--no-embeddings")

        assert result.exit_code == 0, result.output
        assert job.status == "done" and job.follow_ups == []
        assert "Follow-up jobs not considered: the deployment's settings are invalid" in result.output

    def test_an_invalid_deployment_leaves_the_import_done_and_says_so(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("PIXANO_EMBEDDINGS_AFTER_IMPORT", "maybe")

        result, job = self._import(tmp_path)

        assert result.exit_code == 0, result.output
        assert job.status == "done"
        assert "Follow-up jobs not considered: the deployment's settings are invalid" in result.output

    def test_by_default_an_import_without_a_still_image_asks_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, embeddings_declared: str
    ):
        """A video's frames are not still images: an import of them reads no refusal."""
        monkeypatch.setenv("PIXANO_DATABASE_URL", embeddings_declared)
        monkeypatch.setenv("PIXANO_EMBEDDINGS_MODEL", "clip")
        data_dir, source = _prepare_source(tmp_path, "frames_masks")

        result = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes"])

        assert result.exit_code == 0, result.output
        assert JobStore.for_data_dir(data_dir).list_jobs()[0].follow_ups == []
        assert "Embeddings" not in result.output and queued_jobs(embeddings_declared) == []

    def test_the_dataset_is_looked_for_where_the_import_wrote_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, embeddings_declared: str
    ):
        """Whatever library the environment names, as the stack's does."""
        monkeypatch.setenv("PIXANO_DATABASE_URL", embeddings_declared)
        monkeypatch.setenv("PIXANO_EMBEDDINGS_MODEL", "clip")
        monkeypatch.setenv("LIBRARY_DIR", str(tmp_path / "elsewhere"))

        result, job = self._import(tmp_path)

        assert result.exit_code == 0, result.output
        (follow_up,) = job.follow_ups
        assert follow_up.job_id, follow_up

    def test_jobs_show_prints_the_follow_ups(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)
        runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes", "--embeddings-model", "clip"])
        job = JobStore.for_data_dir(data_dir).list_jobs()[0]

        shown = runner.invoke(app, ["data", "jobs", str(data_dir), "show", job.id])

        assert shown.exit_code == 0, shown.output
        assert json.loads(shown.output)["follow_ups"] == [follow_up.to_json() for follow_up in job.follow_ups]


def test_an_import_in_a_process_whose_environment_the_server_refuses_ends_done(tmp_path: Path):
    """In a fresh process, loading the server is where the environment is read first."""
    data_dir, source = _prepare_source(tmp_path)

    imported = subprocess.run(
        [
            sys.executable,
            "-c",
            "from pixano.cli import app; app()",
            "data",
            "import",
            str(data_dir),
            str(source),
            "--yes",
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "PIXANO_EMBEDDINGS_AFTER_IMPORT": "maybe"},
        check=False,
    )

    assert imported.returncode == 0, imported.stderr
    assert "Follow-up jobs not considered: the deployment's settings are invalid" in imported.stderr
    assert JobStore.for_data_dir(data_dir).list_jobs()[0].status == "done"


class TestStatisticsAfterTheImport:
    """The statistics job of the default statistics an import queues once done: asked for, or by default."""

    # What the golden corpus holds to count: an object, its box, its mask.
    DEFAULTS = ["entity_count", "bbox_count", "mask_count", "bbox_to_image_ratio_mean"]

    @staticmethod
    def _import(tmp_path: Path, *flags: str):
        data_dir, source = _prepare_source(tmp_path)
        result = runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes", *flags])
        return result, JobStore.for_data_dir(data_dir).list_jobs()[0]

    def test_by_default_without_a_queue_nothing_is_asked(self, tmp_path: Path):
        result, job = self._import(tmp_path)

        assert result.exit_code == 0, result.output
        assert job.follow_ups == [] and "Statistics" not in result.output

    def test_by_default_where_the_job_can_run_the_defaults_of_what_was_imported_are_queued(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, statistics_declared: str
    ):
        monkeypatch.setenv("PIXANO_DATABASE_URL", statistics_declared)

        result, job = self._import(tmp_path)

        assert result.exit_code == 0, result.output
        (follow_up,) = job.follow_ups
        assert f"Statistics queued as job {follow_up.job_id}" in result.output
        [(kind, _dataset, params)] = queued_jobs(statistics_declared)
        assert (kind, [statistic["name"] for statistic in params["statistics"]]) == ("statistics", self.DEFAULTS)

    def test_no_statistics_asks_none_where_the_job_can_run(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, statistics_declared: str
    ):
        monkeypatch.setenv("PIXANO_DATABASE_URL", statistics_declared)

        result, job = self._import(tmp_path, "--no-statistics")

        assert result.exit_code == 0, result.output
        assert job.follow_ups == [] and queued_jobs(statistics_declared) == []

    def test_asked_for_without_a_queue_the_import_says_why_they_were_not_queued(self, tmp_path: Path):
        result, job = self._import(tmp_path, "--statistics")

        assert result.exit_code == 0, result.output
        assert job.status == "done"
        assert "Statistics not queued: no job queue is configured" in result.output

    def test_a_follow_up_with_nothing_to_do_is_told_as_not_needed(self, capsys: pytest.CaptureFixture[str]):
        _echo_follow_ups(
            [FollowUp(kind="statistics", skipped="the dataset holds no objects, boxes nor masks to count")]
        )

        assert capsys.readouterr().out.strip() == (
            "Statistics not needed: the dataset holds no objects, boxes nor masks to count."
        )


def test_the_command_line_starts_without_the_server():
    """Loading the API reads every server setting: a value it refuses would break every command."""
    loaded = subprocess.run(
        [sys.executable, "-c", "import sys, pixano.cli; print('pixano.api' in sys.modules)"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert loaded.stdout.strip() == "False"


def _interrupted_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *flags: str) -> tuple[Path, Path, JobStore]:
    """Run an import of three images that fails after its first committed flush.

    Returns:
        The data directory, the source, and the job store, whose last job is the failed import.
    """
    import PIL.Image

    from pixano.datasets.io.engine import ImportEngine
    from pixano.datasets.io.formats.pixano_jsonl.importer import PixanoJsonlImporter

    source = tmp_path / "source"
    source.mkdir()
    for name in ("a", "b", "c"):
        PIL.Image.new("RGB", (8, 8), "red").save(source / f"{name}.png")
    data_dir = _init(tmp_path / "data")
    monkeypatch.chdir(tmp_path)
    original_batches = PixanoJsonlImporter.iter_batches

    def fail_after_first(self, source, spec, plan, cursor=None):
        for ordinal, bundle in enumerate(original_batches(self, source, spec, plan, cursor)):
            if ordinal == 1:
                raise RuntimeError("interrupted CLI import")
            yield bundle

    class SmallFlushEngine(ImportEngine):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, flush_rows=1, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(PixanoJsonlImporter, "iter_batches", fail_after_first)
        patch.setattr(data, "ImportEngine", SmallFlushEngine)
        imported = runner.invoke(app, ["data", "import", str(data_dir), "source", "--name", "ds", "--yes", *flags])
    assert imported.exit_code == 1, imported.output
    return data_dir, source, JobStore.for_data_dir(data_dir)


class TestTheDeploymentOfAnImport:
    """An import writes into a deployment that `pixano init` set up, and into its library (ARCH-63, IO-82)."""

    @staticmethod
    def _import(data_dir: Path, source: Path, *flags: str):
        return runner.invoke(app, ["data", "import", str(data_dir), str(source), "--yes", *flags])

    @pytest.mark.parametrize("flags", [(), ("--no-embeddings", "--no-statistics")])
    def test_the_first_import_makes_the_library(self, tmp_path: Path, flags: tuple[str, ...]):
        data_dir, source = _prepare_source(tmp_path)
        (data_dir / "library").rmdir()

        result = self._import(data_dir, source, *flags)

        assert result.exit_code == 0, result.output
        assert _dataset(data_dir).num_rows == 1

    @pytest.mark.parametrize("flags", [(), ("--no-embeddings", "--no-statistics")])
    def test_a_library_that_was_lost_is_not_made_again(self, tmp_path: Path, flags: tuple[str, ...]):
        data_dir, source = _prepare_source(tmp_path)
        assert self._import(data_dir, source).exit_code == 0
        lost = (data_dir / "library").rename(tmp_path / "lost")

        result = self._import(data_dir, source, "--name", "again", *flags)

        assert result.exit_code == 1
        assert "lost or not mounted" in result.output
        assert not (data_dir / "library").exists()
        lost.rename(data_dir / "library")
        assert self._import(data_dir, source, "--name", "again", *flags).exit_code == 0

    def test_a_deployment_that_is_not_set_up_gets_nothing(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("PIXANO_DATABASE_URL", raising=False)
        _, source = _prepare_source(tmp_path)
        other = tmp_path / "other"

        result = self._import(other, source)

        assert result.exit_code == 1
        assert f"pixano init {other}" in result.output
        assert not (other / "library").exists()
        assert self._import(other, source, "--dry-run").exit_code == 0

    def test_the_first_import_makes_the_data_directory_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, postgresql_url: str
    ):
        """On PostgreSQL, `pixano init` writes nothing there."""
        monkeypatch.setenv("PIXANO_DATABASE_URL", postgresql_url)
        _, source = _prepare_source(tmp_path / "elsewhere")
        data_dir = tmp_path / "data"
        assert not data_dir.exists()

        result = self._import(data_dir, source)

        assert result.exit_code == 0, result.output
        assert _dataset(data_dir).num_rows == 1

    def test_a_resume_asks_the_same(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        data_dir, _, store = _interrupted_import(tmp_path, monkeypatch)
        (data_dir / "library").rename(tmp_path / "lost")
        job = store.list_jobs()[0]

        result = runner.invoke(app, ["data", "jobs", str(data_dir), "resume", job.id])

        assert result.exit_code == 1 and "lost or not mounted" in result.output
        assert not (data_dir / "library").exists()
        assert store.get_job(job.id).status == "error"


class TestJobsCliRecovery:
    def test_cli_failure_boot_and_resume_preserve_all_records(self, tmp_path: Path, monkeypatch):
        from pixano.datasets.io.engine import state_dir
        from pixano.datasets.io.jobs import boot_recover

        data_dir, source, store = _interrupted_import(tmp_path, monkeypatch)
        job = store.list_jobs()[0]
        assert job.status == "error" and job.cursor
        assert job.spec["__source"] == str(source.resolve())
        staged = state_dir(data_dir) / "staging" / f"ds-{job.id}"
        assert count_stored(staged, "records") == 1
        boot_recover(data_dir, catalogue_of(data_dir / "library"))
        assert staged.exists()

        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        monkeypatch.chdir(elsewhere)
        resumed = runner.invoke(app, ["data", "jobs", str(data_dir), "resume", job.id])
        assert resumed.exit_code == 0, resumed.output
        assert store.get_job(job.id).status == "done"
        dataset = _dataset(data_dir, "ds")
        assert dataset.open_table("records").count_rows() == 3
        assert dataset.open_table("images").count_rows() == 3
        record_ids = {row.id for row in dataset.get_data("records")}
        assert {row.record_id for row in dataset.get_data("images")} == record_ids

    def test_a_resumed_import_queues_what_its_first_run_was_asked(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, embeddings_declared: str
    ):
        """Asked for when the import started, the embeddings are kept with its job through the failure."""
        monkeypatch.setenv("PIXANO_DATABASE_URL", embeddings_declared)
        data_dir, _, store = _interrupted_import(tmp_path, monkeypatch, "--embeddings", "--embeddings-model", "clip")
        job = store.list_jobs()[0]
        assert job.follow_ups == [FollowUp(kind="embeddings", params={"model": "clip"})]

        resumed = runner.invoke(app, ["data", "jobs", str(data_dir), "resume", job.id])

        assert resumed.exit_code == 0, resumed.output
        (follow_up,) = store.get_job(job.id).follow_ups
        assert f"Embeddings (clip) queued as job {follow_up.job_id}" in resumed.output
        assert queued_jobs(embeddings_declared) == [("embeddings", store.get_job(job.id).dataset, {"model": "clip"})]

    @pytest.mark.parametrize("python_option", ["--importer", "--info-py"])
    def test_file_based_python_import_is_restart_only(self, tmp_path: Path, monkeypatch, python_option):
        from pixano.datasets.io.engine import ImportEngine
        from pixano.datasets.io.jobs import JobStore
        from pixano.datasets.io.spec import ImportSpec, resolve_dataset_info
        from tests.datasets.io._toy_importer import ToyImporter

        data_dir, source = _prepare_source(tmp_path)
        monkeypatch.setattr("pixano.cli._schema_loader.load_importer", lambda _: ToyImporter(num_records=2))
        info = resolve_dataset_info(ImportSpec.model_validate(SPECS["voc_like"]))
        monkeypatch.setattr("pixano.cli._schema_loader.load_info", lambda _: info)

        def fail_at_finalize(self, *args, **kwargs):
            raise RuntimeError("finalization interrupted")

        monkeypatch.setattr(ImportEngine, "_finalize", fail_at_finalize)
        imported = runner.invoke(
            app, ["data", "import", str(data_dir), str(source), "--yes", python_option, "custom.py:Custom"]
        )
        assert imported.exit_code == 1, imported.output
        job = JobStore.for_data_dir(data_dir).list_jobs()[0]
        assert job.status == "error" and not job.cursor
        resumed = runner.invoke(app, ["data", "jobs", str(data_dir), "resume", job.id])
        assert resumed.exit_code == 1
        assert "no committed checkpoint" in resumed.output

    def test_jobs_command_marks_dead_running_jobs_interrupted(self, tmp_path: Path):
        data_dir, source = _prepare_source(tmp_path)
        from pixano.datasets.io.jobs import JobStore

        store = JobStore.for_data_dir(data_dir)
        job = store.create_job("import")
        store.update_job(job.id, status="running", pid=999_999_999)

        result = runner.invoke(app, ["data", "jobs", str(data_dir), "list"])
        assert result.exit_code == 0
        assert "interrupted" in result.output
        assert store.get_job(job.id).status == "interrupted"


class TestSayingWhatBecameOfTheFollowUps:
    def test_each_job_on_a_line_of_its_own(self, capsys: pytest.CaptureFixture[str]):
        """The embeddings of every model a dataset holds: one line each, queued or not."""
        _echo_follow_ups(
            [
                FollowUp(kind="embeddings", params={"model": "clip"}, job_id="j1"),
                FollowUp(kind="embeddings", params={"model": "siglip"}, error="not queued: no worker"),
            ]
        )

        out, err = capsys.readouterr()
        assert out == "Embeddings (clip) queued as job j1: follow it in the dataset's Jobs panel.\n"
        assert err == "Embeddings (siglip) not queued: no worker\n"
