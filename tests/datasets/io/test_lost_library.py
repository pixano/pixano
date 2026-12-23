# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A library whose storage is lost while an import, or a rollback, writes into it: nothing makes it again (ARCH-63)."""

import shutil
from collections.abc import Callable
from pathlib import Path

import pytest
from lancedb.merge import LanceMergeInsertBuilder
from lancedb.table import LanceTable
from typer.testing import CliRunner

from pixano.cli import app as cli
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io import engine, import_dataset
from pixano.datasets.io.engine import ImportEngine
from pixano.datasets.io.errors import SpecValidationError
from pixano.datasets.io.manifest import ImportManifest
from pixano.datasets.queries import TableQueryBuilder
from pixano.datasets.utils.errors import LibraryMissingError
from tests.cli.test_data import _prepare_source
from tests.datasets.io._toy_importer import ToyImporter
from tests.datasets.io.test_rollback import _spec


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
