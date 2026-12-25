# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A library whose storage is lost while an import, a rollback or an export uses it: it is not made again (ARCH-63)."""

import itertools
import shutil
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest
from lancedb.merge import LanceMergeInsertBuilder
from lancedb.table import LanceTable
from typer.testing import CliRunner

from pixano.cli import app as cli
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io import engine, export_dataset, import_dataset
from pixano.datasets.io.engine import ImportEngine
from pixano.datasets.io.errors import SpecValidationError
from pixano.datasets.io.formats.coco import exporter as coco
from pixano.datasets.io.formats.pixano_jsonl import exporter as jsonl
from pixano.datasets.io.jobs import JobRunner, JobStore
from pixano.datasets.io.manifest import ImportManifest
from pixano.datasets.io.reader import RecordBundleReader
from pixano.datasets.queries import TableQueryBuilder
from pixano.datasets.utils.errors import DatasetReplacedError, LibraryMissingError
from tests.cli.test_data import _prepare_source
from tests.datasets.io._toy_importer import ToyImporter
from tests.datasets.io.test_rollback import _spec
from tests.fixtures.steps import run_until


STEPS: dict[str, tuple[object, str, int]] = {
    "while the source is read again": (ToyImporter, "source_fingerprint", 2),
    "before the source is recorded": (engine, "verify_import_source", 1),
    "before the journals": (engine, "replay_journals", 1),
    "before the lock": (engine, "dataset_mutation_lock", 1),
    "before the dataset is opened": (engine, "Dataset", 1),
    "before the first manifest": (ImportManifest, "save", 1),
    "before the indexes": (Dataset, "create_scalar_indexes", 1),
    "before the rows": (ImportEngine, "_flush_rows", 1),
    "as the first rows are written": (LanceMergeInsertBuilder, "execute", 1),
    "as the last rows are written": (LanceMergeInsertBuilder, "execute", 3),
    "as the tables are compacted": (LanceTable, "optimize", 1),
    "before the end": (ImportEngine, "_finalize", 1),
    "before the last manifest": (ImportManifest, "save", 2),
}


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """A library with one dataset, to which an import was added."""
    data_dir = tmp_path / "data"
    import_dataset(tmp_path / "s1", data_dir, _spec("ds", namespace="base"), importer=ToyImporter(num_records=3))
    added = _spec("ds", mode="add", namespace="first")
    import_dataset(tmp_path / "s2", data_dir, added, importer=ToyImporter(num_records=2), job_id="added")
    return data_dir


@pytest.fixture
def lose(data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Lose the library just before the `call`-th call of a function, or just after."""

    def lose_at(owner: object, name: str, call: int = 1, *, after: bool = False) -> None:
        function = getattr(owner, name)
        calls = 0

        def lost(*args: object, **options: object) -> object:
            nonlocal calls
            calls += 1
            if calls == call and not after:
                (data_dir / "library").rename(data_dir / "lost")
            result = function(*args, **options)
            if calls == call and after:
                (data_dir / "library").rename(data_dir / "lost")
            return result

        monkeypatch.setattr(owner, name, lost)

    return lose_at


def _import(data_dir: Path, source: Path, mode: str = "add") -> None:
    spec = _spec("new" if mode == "create" else "ds", mode=mode, namespace="second")
    # As the command line and the server run it.
    engine_ = ImportEngine(data_dir, create_library=False)
    import_dataset(source, data_dir, spec, importer=ToyImporter(num_records=2), engine=engine_)


@pytest.mark.parametrize("step", [*STEPS, "before the provenance"])
def test_an_add_import_says_so_and_makes_nothing(data_dir: Path, tmp_path: Path, lose, step: str) -> None:
    if step in STEPS:
        lose(*STEPS[step])
    else:
        lose(DatasetInfo, "to_json", after=True)

    with pytest.raises(LibraryMissingError):
        _import(data_dir, tmp_path / "s3")

    assert not (data_dir / "library").exists()


@pytest.mark.parametrize("mode", ["create", "overwrite"])
@pytest.mark.parametrize(
    "step",
    [
        (ToyImporter, "source_fingerprint", 2),
        (engine, "verify_import_source"),
        (engine, "replay_journals"),
        (ImportEngine, "_flush_rows"),
        (LanceTable, "add"),
        (ImportEngine, "_finalize"),
    ],
    ids=lambda step: step[1],
)
def test_so_does_one_that_makes_a_dataset(data_dir: Path, tmp_path: Path, lose, step: tuple, mode: str) -> None:
    lose(*step)

    with pytest.raises(LibraryMissingError):
        _import(data_dir, tmp_path / "s3", mode)

    assert not (data_dir / "library").exists()


def test_so_does_the_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PIXANO_DATABASE_URL", raising=False)
    data_dir, source = _prepare_source(tmp_path)
    command = ["data", "import", str(data_dir), str(source), "--yes", "--no-embeddings", "--no-statistics"]
    made = CliRunner().invoke(cli, command)
    assert made.exit_code == 0, made.output
    save = ImportManifest.save

    def lost(manifest: ImportManifest, path: Path) -> None:
        if (data_dir / "library").exists():
            (data_dir / "library").rename(data_dir / "lost")
        save(manifest, path)

    monkeypatch.setattr(ImportManifest, "save", lost)

    result = CliRunner().invoke(cli, [*command, "--mode", "add"])

    assert result.exit_code == 1, result.output
    assert "Error: the folder of the library" in result.output
    assert not (data_dir / "library").exists()


@pytest.mark.parametrize(
    "step",
    [
        (engine, "dataset_mutation_lock"),
        (ImportManifest, "load"),
        (engine, "Dataset"),
        (engine, "mark_dataset_mutated"),
        (LanceTable, "restore"),
        (ImportEngine, "_restamp_storage_mode"),
    ],
    ids=lambda step: step[1],
)
def test_a_rollback_says_so_and_makes_nothing(data_dir: Path, lose, step: tuple[object, str]) -> None:
    lose(*step)

    with pytest.raises(LibraryMissingError):
        ImportEngine(data_dir).rollback(data_dir / "library" / "ds", "added")

    assert not (data_dir / "library").exists()


@pytest.fixture(params=["library", "library/ds"], ids=["the library", "the dataset"])
def replace(request: pytest.FixtureRequest, data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Have a copy take the place of the library, or of its dataset, just before the first call of a function."""
    place, copy = data_dir / request.param, data_dir / "copy"
    shutil.copytree(place, copy)

    def replace_at(owner: object, name: str) -> None:
        function = getattr(owner, name)

        def late(*args: object, **options: object) -> object:
            if copy.exists():
                place.rename(data_dir / "moved")
                copy.rename(place)
            return function(*args, **options)

        monkeypatch.setattr(owner, name, late)

    return replace_at


@pytest.mark.parametrize(
    "step",
    [(LanceMergeInsertBuilder, "execute"), (LanceTable, "optimize"), (ImportManifest, "save")],
    ids=lambda step: step[1],
)
def test_rows_added_to_a_dataset_that_was_replaced_are_not_said_to_be_there(
    data_dir: Path, tmp_path: Path, replace, step: tuple[object, str]
) -> None:
    replace(*step)

    with pytest.raises(DatasetReplacedError):
        _import(data_dir, tmp_path / "s3")

    assert Dataset(data_dir / "library" / "ds").num_rows == 5


@pytest.mark.parametrize(
    "step",
    [(LanceTable, "checkout_latest"), (LanceTable, "restore"), (ImportEngine, "_restamp_storage_mode")],
    ids=lambda step: step[1],
)
def test_a_rollback_leaves_alone_a_dataset_that_took_the_place(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, replace, step: tuple[object, str]
) -> None:
    """It keeps its rows, with the manifest that lets them be taken out."""
    monkeypatch.delenv("PIXANO_DATABASE_URL", raising=False)
    manifest = data_dir / "library" / "ds" / "imports" / "added.manifest.json"
    store = JobStore.for_data_dir(data_dir)
    store.update_job(store.create_job("import", "ds").id, id="added", status="done", manifest_path=str(manifest))
    replace(*step)
    command = ["data", "jobs", str(data_dir), "rollback", "added"]

    refused = CliRunner().invoke(cli, command)

    assert (refused.exit_code, "Error: Dataset was replaced" in refused.output) == (1, True), refused.output
    assert Dataset(data_dir / "library" / "ds").num_rows == 5
    done = CliRunner().invoke(cli, command)
    assert done.exit_code == 0, done.output
    assert Dataset(data_dir / "library" / "ds").num_rows == 3


@pytest.mark.parametrize(("format", "exporter"), [("pixano_jsonl", jsonl), ("coco", coco)], ids=["jsonl", "coco"])
def test_an_export_into_the_library_does_not_make_it_again(tmp_path: Path, format: str, exporter: ModuleType) -> None:
    """Before each line of the exporter that it goes through."""
    library, lost, exports = tmp_path / "library", tmp_path / "lost", tmp_path / "library" / "exports"
    import_dataset(tmp_path / "source", tmp_path, _spec("ds"), importer=ToyImporter(num_records=1))
    dataset = Dataset(library / "ds")

    for step in itertools.count(1):
        if not run_until(exporter, step, lambda: library.rename(lost), export_dataset, dataset, exports / "x", format):
            break
        assert not library.exists(), f"made again when it goes before line {step}"
        lost.rename(library)
        shutil.rmtree(exports, ignore_errors=True)

    assert step > 50
    assert any((exports / "x").iterdir())


@pytest.mark.parametrize("format", ["pixano_jsonl", "coco"])
def test_an_export_says_so_too(data_dir: Path, lose, format: str) -> None:
    lose(RecordBundleReader, "iter_bundles")

    with pytest.raises(LibraryMissingError):
        export_dataset(data_dir / "library" / "ds", data_dir / "library" / "exports" / "x", format)

    assert not (data_dir / "library").exists()


def test_so_does_the_job_of_an_export(data_dir: Path, lose) -> None:
    lose(RecordBundleReader, "iter_bundles")
    runner = JobRunner(JobStore.for_data_dir(data_dir), data_dir)

    paths = [str(data_dir / "library" / name) for name in ("ds", "exports")]
    job = runner.submit_export(*paths, "pixano_jsonl", "files")
    runner.join(timeout=30)

    ended = runner.store.get_job(job.id)
    assert (ended.status, ended.error["type"]) == ("error", "LibraryMissingError")
    assert not (data_dir / "library").exists()


def test_so_does_its_command(data_dir: Path, lose) -> None:
    lose(RecordBundleReader, "iter_bundles")
    destination = data_dir / "library" / "exports"

    result = CliRunner().invoke(cli, ["data", "export", str(data_dir), "ds", str(destination)])

    assert result.exit_code == 1, result.output
    assert "Error: the folder of the library" in result.output
    assert not (data_dir / "library").exists()


def test_a_query_makes_nothing(data_dir: Path) -> None:
    """One that is given no connection opens its own."""
    table = Dataset(data_dir / "library" / "ds").open_table("records")
    shutil.rmtree(data_dir / "library")

    with pytest.raises(Exception):  # noqa: B017 - whatever LanceDB fails with
        TableQueryBuilder(table).select(["id"]).order_by("#image").limit(1).to_pandas()

    assert not (data_dir / "library").exists()


def test_an_import_that_fails_for_another_reason_says_which(data_dir: Path, tmp_path: Path) -> None:
    """A script may import into a library that is still to be made: that one was not lost."""
    with pytest.raises(SpecValidationError):
        import_dataset(tmp_path / "s", tmp_path / "new", _spec("ds", mode="add"), importer=ToyImporter(num_records=1))
