# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import errno
import itertools
import multiprocessing
import os
import shutil
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import ClassVar

import lancedb
import pytest
from lancedb.db import LanceDBConnection
from lancedb.table import LanceTable
from s3path import S3Path

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets import dataset as dataset_module
from pixano.datasets.contents import Contents, Incarnation
from pixano.datasets.dataset_features_values import DatasetFeaturesValues
from pixano.datasets.io import ImportEngine, ImportSpec
from pixano.datasets.io.testing import create_dataset, import_dataset, import_engine, open_dataset
from pixano.datasets.locking import dataset_mutation_lock, mark_dataset_mutated
from pixano.datasets.utils.errors import DatasetBusyError, DatasetReplacedError, LibraryMissingError
from pixano.schemas import Record
from tests.datasets.io._toy_importer import ToyImporter
from tests.fixtures.steps import run_until


def _hold_process_lock(path, ready, release):
    with dataset_mutation_lock(Path(path)):
        ready.set()
        release.wait(30)


@contextmanager
def _other_process_lock(path):
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    process = context.Process(target=_hold_process_lock, args=(str(path), ready, release))
    process.start()
    try:
        assert ready.wait(15), "child did not acquire its dataset lock"
        yield process
    finally:
        if process.is_alive():
            release.set()
        process.join(15)
        if process.is_alive():
            process.terminate()
            process.join(5)


def test_mutations_fail_fast_across_processes_and_release_after_exit(tmp_path):
    dataset = create_dataset(tmp_path / "ds", DatasetInfo(record=Record))
    with _other_process_lock(dataset.path) as owner:
        with pytest.raises(DatasetBusyError, match="retry"):
            dataset.add_records({"records": Record(id="blocked")})
        owner.terminate()
        owner.join(5)
    dataset.add_records({"records": Record(id="allowed")})
    assert dataset.get_records(ids="allowed") is not None
    assert dataset.get_records(ids="blocked") is None


@pytest.mark.skipif(sys.platform == "win32", reason="a folder that holds an open file cannot be moved")
def test_a_writer_that_waits_does_not_make_a_lost_library_again(tmp_path):
    """The library goes while one writer holds the lock and another waits for it (ARCH-63)."""
    library = tmp_path / "library"
    (library / "ds").mkdir(parents=True)

    def wait():
        with dataset_mutation_lock(library / "ds", timeout=10):
            pytest.fail("two writers hold the lock of one dataset")

    with _other_process_lock(library / "ds"), ThreadPoolExecutor(max_workers=1) as pool:
        waiting = pool.submit(wait)
        time.sleep(0.3)  # a few attempts
        assert not waiting.done()
        library.rename(tmp_path / "lost")

        with pytest.raises(LibraryMissingError, match="lost or not mounted"):
            waiting.result(timeout=5)
        assert not library.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="a folder that holds an open file cannot be moved")
def test_a_library_moved_away_as_its_lock_is_taken_is_not_locked(tmp_path, monkeypatch):
    """The file is open, then the folder goes: the lock would be that of a file nobody finds."""
    import fcntl

    library = tmp_path / "library"
    (library / "ds").mkdir(parents=True)
    flock = fcntl.flock

    def flock_once_moved(descriptor, operation):
        if library.exists():
            library.rename(tmp_path / "lost")
        flock(descriptor, operation)

    monkeypatch.setattr(fcntl, "flock", flock_once_moved)

    with pytest.raises(LibraryMissingError), dataset_mutation_lock(library / "ds", timeout=5):
        pytest.fail("the lock was taken")
    assert not library.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the lock is the one of `filelock` there")
@pytest.mark.parametrize("call", ["stat", "fstat"])
@pytest.mark.parametrize("error", [OSError(errno.EIO, "I/O error"), KeyboardInterrupt()], ids=["EIO", "ctrl-c"])
def test_a_lock_that_could_not_be_checked_is_let_go(tmp_path, monkeypatch, call, error):
    """The file is locked, then the file system fails: nobody holds the lock after that."""
    (tmp_path / "ds").mkdir()
    real = getattr(os, call)

    def failing(target, *args, **options):
        if call == "fstat" or str(target).endswith(".pixano-write.lock"):
            raise error
        return real(target, *args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(os, call, failing)
        with pytest.raises(type(error)), dataset_mutation_lock(tmp_path / "ds"):
            pytest.fail("the lock was taken")

    with dataset_mutation_lock(tmp_path / "ds"):
        pass
    with _other_process_lock(tmp_path / "ds"):
        pass


def test_nested_writes_are_reentrant_and_refresh_stale_handles(tmp_path):
    dataset = create_dataset(tmp_path / "ds", DatasetInfo(record=Record))
    cached = open_dataset(dataset.path)
    cached.open_table("records")  # cache an empty snapshot
    with dataset_mutation_lock(dataset.path):
        with dataset.write_lock():
            dataset.add_records({"records": Record(id="existing")})
    with cached.write_lock():
        assert cached.get_records(ids="existing") is not None
        cached.delete_records(["existing"])
    assert cached.get_records() == []


def test_add_holds_lock_between_flushes(tmp_path):
    spec = ImportSpec.model_validate({"dataset": {"name": "ds", "workspace": "image"}})
    first = import_dataset(tmp_path / "source", tmp_path / "data", spec, importer=ToyImporter(num_records=2))
    writer = open_dataset(first.dataset_path)
    attempts = []

    def checkpoint(cursor, counts):
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(writer.add_records, {"records": Record(id="interleaved")}, check_integrity="none")
            with pytest.raises(DatasetBusyError):
                result.result(timeout=10)
        attempts.append(cursor)

    import_dataset(
        tmp_path / "source",
        tmp_path / "data",
        spec.model_copy(update={"mode": "add"}),
        importer=ToyImporter(num_records=8, batch_size=2),
        engine=import_engine(tmp_path / "data", flush_rows=1, checkpoint=checkpoint),
    )
    assert len(attempts) > 1
    assert open_dataset(first.dataset_path).get_records(ids="interleaved") is None


def test_overwrite_promotion_uses_live_dataset_lock(tmp_path):
    info = DatasetInfo(record=Record)
    live = create_dataset(tmp_path / "live", info)
    staged = Dataset.create(tmp_path / "staged", DatasetInfo(record=Record))
    with _other_process_lock(live.path):
        with pytest.raises(DatasetBusyError):
            import_engine(tmp_path)._promote(staged.path, live.path, "overwrite")
    assert live.path.is_dir() and staged.path.is_dir()


def test_create_cannot_claim_a_target_reserved_for_promotion(tmp_path):
    target = tmp_path / "between-trash-and-promotion"
    with _other_process_lock(target):
        with pytest.raises(DatasetBusyError):
            create_dataset(target, DatasetInfo(record=Record))
    assert not target.exists()


def test_cached_constraint_updates_preserve_other_writers(tmp_path):
    dataset = create_dataset(tmp_path / "ds", DatasetInfo(record=Record))
    other = open_dataset(dataset.path)
    dataset.add_constraint("records", "status", ["new"])
    other.add_constraint("records", "split", ["train"])
    dataset.add_constraint("records", "status", ["new", "validated"])
    constraints = open_dataset(dataset.path).features_values.records["records"]
    assert {value.name: value.values for value in constraints} == {
        "status": ["new", "validated"],
        "split": ["train"],
    }


def test_remote_dataset_does_not_use_local_stat_or_lock_paths(mocker):
    from pixano.datasets.dataset_features_values import DatasetFeaturesValues
    from pixano.datasets.io.errors import UnsupportedStorageError

    path = S3Path("/bucket/dataset")
    mocker.patch.object(S3Path, "stat", side_effect=AssertionError("local inode assumptions"))
    mocker.patch.object(S3Path, "resolve", side_effect=AssertionError("local path conversion"))
    mocker.patch.object(S3Path, "is_file", return_value=False)
    mocker.patch.object(DatasetInfo, "from_json", return_value=DatasetInfo(id="remote", record=Record))
    mocker.patch.object(DatasetFeaturesValues, "from_json", return_value=DatasetFeaturesValues())
    mocker.patch.object(Dataset, "_connect")
    mocker.patch.object(Dataset, "_load_record_embedding_spaces")
    dataset = Dataset(path)
    with dataset_mutation_lock(path), dataset.write_lock():
        mark_dataset_mutated(path)
    assert dataset.path is path
    with pytest.raises(UnsupportedStorageError):
        ImportEngine(path)


def test_a_remote_dataset_of_the_catalogue_asks_its_row_too(tmp_path, mocker):
    """There is no lock on S3, but a dataset that was replaced there is not written either."""

    class Row:
        incarnation = Incarnation("remote", datetime(2026, 12, 25, tzinfo=timezone.utc))
        replaced = False
        kept: ClassVar[list[Contents]] = []

        def preview_images(self):
            if self.replaced:
                raise DatasetReplacedError()
            return ()

        def update(self, contents):
            self.kept.append(contents)

    info = DatasetInfo(id="remote", record=Record)
    local = Dataset.create(tmp_path / "local", info)
    mocker.patch.object(S3Path, "stat", side_effect=AssertionError("an object store has no stat"))
    mocker.patch.object(S3Path, "is_file", return_value=False)
    mocker.patch.object(S3Path, "read_text", return_value=local._info_file.read_text())
    mocker.patch.object(DatasetInfo, "from_json", return_value=info)
    mocker.patch.object(DatasetFeaturesValues, "from_json", return_value=DatasetFeaturesValues())
    mocker.patch.object(Dataset, "_connect", return_value=lancedb.connect(tmp_path / "local" / "db"))
    mocker.patch.object(Dataset, "_load_record_embedding_spaces")
    row = Row()
    dataset = Dataset(S3Path("/bucket/remote"), registration=row)

    with dataset.write_lock():
        dataset.add_data("records", [Record(id="r1")])
        dataset.add_data("records", [Record(id="r2")])
    assert [(contents.num_records, contents.description["id"]) for contents in row.kept] == [(2, "remote")]

    row.replaced = True
    with pytest.raises(DatasetReplacedError):
        dataset.add_data("records", [Record(id="r3")])
    with pytest.raises(DatasetReplacedError), dataset.table_to_maintain("records"):
        pytest.fail("it must not be written")
    assert Dataset(tmp_path / "local")._db_path.is_dir()
    assert lancedb.connect(tmp_path / "local" / "db").open_table("records").count_rows() == 2


def test_a_library_lost_as_a_dataset_is_opened_is_not_made_again(tmp_path, monkeypatch):
    """LanceDB makes the folder that it opens, and those above it (ARCH-63)."""
    library = tmp_path / "library"
    create_dataset(library / "ds", DatasetInfo(record=Record))
    from_json = DatasetFeaturesValues.from_json

    def then_lost(path):
        values = from_json(path)
        library.rename(tmp_path / "lost")
        return values

    monkeypatch.setattr(DatasetFeaturesValues, "from_json", then_lost)

    with pytest.raises(LibraryMissingError):
        open_dataset(library / "ds")
    assert not library.exists()


def _ids(library, folder="ds"):
    """The records of the dataset of a library, read by an instance that owes nothing to the one that wrote."""
    return sorted(lancedb.connect(library / folder / "db").open_table("records").to_arrow()["id"].to_pylist())


def _files(library, folder="ds"):
    """What LanceDB keeps for the dataset of a library."""
    return {path.relative_to(library) for path in (library / folder / "db").rglob("*")}


@pytest.fixture
def library(tmp_path):
    create_dataset(tmp_path / "library" / "ds", DatasetInfo(id="ds", record=Record))
    return tmp_path / "library"


@pytest.mark.skipif(sys.platform == "win32", reason="a folder that holds an open file cannot be moved")
@pytest.mark.parametrize("backup", [True, False], ids=["a backup in the first", "none"])
def test_a_dataset_that_changed_library_is_written_where_it_is(tmp_path, library, backup):
    """It is back under its name, in another library. The connection went away with the first one."""
    dataset = open_dataset(library / "ds")
    library.rename(tmp_path / "first")
    library.mkdir()
    (tmp_path / "first" / "ds").rename(library / "ds")
    if backup:
        shutil.copytree(library / "ds", tmp_path / "first" / "ds")

    dataset.add_records({"records": Record(id="r1")})

    assert _ids(library) == ["r1"]
    if backup:
        assert _ids(tmp_path / "first") == []


@pytest.mark.skipif(sys.platform == "win32", reason="a folder that holds an open file cannot be moved")
@pytest.mark.parametrize("replaced", ["ds", "ds/db"], ids=["the dataset", "its database"])
@pytest.mark.parametrize("restored", [True, False], ids=["and restored", "for good"])
def test_what_is_deleted_during_a_write_is_not_written(tmp_path, library, monkeypatch, replaced, restored):
    """The file system may give the inode of the deleted folder to the one that is copied in its place."""
    shutil.copytree(library / replaced, tmp_path / "backup")
    files = _files(library)
    dataset = open_dataset(library / "ds")
    dataset.add_records({"records": Record(id="of the day")})  # a version that the backup does not have
    add = LanceTable.add

    def late(*args, **options):
        shutil.rmtree(library / replaced)
        if restored:
            shutil.copytree(tmp_path / "backup", library / replaced)
        return add(*args, **options)

    with monkeypatch.context() as patched, pytest.raises((DatasetReplacedError, FileNotFoundError, RuntimeError)):
        patched.setattr(LanceTable, "add", late)
        dataset.add_records({"records": Record(id="late")})

    if restored:
        assert (_files(library), _ids(library)) == (files, [])
    else:
        assert not (library / replaced).exists()


@pytest.mark.skipif(sys.platform == "win32", reason="a folder that holds an open file cannot be moved")
def test_a_table_that_is_compacted_without_the_lock_stays_in_its_dataset(tmp_path):
    """As the worker does. The backup that is put back meanwhile lacks the rows of the last import."""
    spec = ImportSpec.model_validate({"dataset": {"name": "ds", "workspace": "image"}})
    library, added = tmp_path / "library", spec.model_copy(update={"mode": "add"})
    ds = import_dataset(tmp_path / "source", tmp_path, spec, importer=ToyImporter(num_records=3)).dataset_path
    shutil.copytree(ds, tmp_path / "backup")
    files = _files(library, ds.name)
    import_dataset(tmp_path / "source", tmp_path, added, importer=ToyImporter(num_records=5))

    with open_dataset(ds).table_to_maintain("records") as table:
        ds.rename(tmp_path / "moved")
        (tmp_path / "backup").rename(ds)
        table.create_scalar_index("split", replace=True)
        table.optimize()

    assert (_files(library, ds.name), len(_ids(library, ds.name))) == (files, 3)


def test_a_table_that_another_process_makes_is_no_replacement(library):
    """The folder of the database changes with each table: it is still the same one."""
    dataset, other = open_dataset(library / "ds"), open_dataset(library / "ds")
    other.ensure_record_embedding_space("clip", "", 4)

    assert dataset.is_stale()
    with dataset.table_to_maintain("records") as table:
        table.create_scalar_index("split")
    dataset.add_records({"records": Record(id="r1")})

    assert _ids(library) == ["r1"]


def test_a_dataset_that_is_deleted_is_refused_as_one_that_is_replaced(library):
    dataset = open_dataset(library / "ds")
    shutil.rmtree(library / "ds")

    with pytest.raises(DatasetReplacedError):
        dataset.add_records({"records": Record(id="r1")})
    with pytest.raises(DatasetReplacedError):
        dataset.open_table("records")
    assert not (library / "ds").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="LanceDB gets the folder by its name there, and makes it")
@pytest.mark.parametrize("connected", [False, True], ids=["before it connects", "once it is connected"])
def test_a_dataset_that_is_deleted_as_a_write_connects_to_it_is_refused_too(library, monkeypatch, connected):
    """On Linux, a connection to a folder that was just deleted is made without an error."""
    dataset, connect = open_dataset(library / "ds"), LanceDBConnection.__init__

    def late(*args, **options):
        if connected:
            connect(*args, **options)
        shutil.rmtree(library / "ds", ignore_errors=True)
        if not connected:
            connect(*args, **options)

    monkeypatch.setattr(LanceDBConnection, "__init__", late)

    with pytest.raises(DatasetReplacedError):
        dataset.add_records({"records": Record(id="r1")})
    assert not (library / "ds").exists()


def test_a_count_made_during_a_write_is_not_kept(library):
    """The reader has the table as it was before, until the write is over."""
    dataset = open_dataset(library / "ds")
    dataset.add_records({"records": Record(id="r1")})
    assert dataset.num_rows == 1

    with ThreadPoolExecutor(1) as reader, dataset.write_lock():
        dataset.delete_data("records", ["r1"])
        assert dataset.num_rows == 0
        assert reader.submit(lambda: dataset.num_rows).result(15) == 1

    assert dataset.num_rows == 0


@pytest.mark.skipif(sys.platform == "win32", reason="a folder that holds an open file cannot be moved")
def test_a_write_does_not_go_through_a_table_that_a_reader_opened_before(tmp_path, library, monkeypatch):
    """The reader had it from the first library, and keeps it for the next ones once the write has begun."""
    dataset, first = open_dataset(library / "ds"), tmp_path / "first"
    open_table = dataset._db_connection.open_table

    with ExitStack() as writer:

        def slow(name):
            table = open_table(name)
            library.rename(first)
            library.mkdir()
            (first / "ds").rename(library / "ds")
            shutil.copytree(library / "ds", first / "ds")
            writer.enter_context(dataset.write_lock())
            return table

        monkeypatch.setattr(dataset._db_connection, "open_table", slow)
        dataset.open_table("records")
        dataset.add_records({"records": Record(id="r1")})

    assert (_ids(library), _ids(first)) == (["r1"], [])


@pytest.mark.parametrize("ends", ["during the write", "after it"])
def test_a_reader_that_is_slow_leaves_an_older_table_to_nobody(library, monkeypatch, ends):
    """What a write reads after it wrote decides what it does next: whether an entity still has a box, say."""
    dataset = open_dataset(library / "ds")
    dataset.add_records({"records": Record(id="r1")})
    kind = type(dataset._db_connection)
    open_table, opened, go_on = kind.open_table, threading.Event(), threading.Event()

    def slow(connection, name, **options):
        table = open_table(connection, name, **options)
        if threading.current_thread() is not threading.main_thread():
            opened.set()
            assert go_on.wait(15)
        return table

    monkeypatch.setattr(kind, "open_table", slow)
    with ThreadPoolExecutor(1) as reader:
        with dataset.write_lock():
            table = reader.submit(dataset.open_table, "records")
            assert opened.wait(15)
            dataset.delete_data("records", ["r1"])
            if ends == "during the write":
                go_on.set()
                table.result(15)
                assert dataset.open_table("records").count_rows() == 0
        go_on.set()
        table.result(15)

    assert dataset.open_table("records").count_rows() == 0
