# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A library that goes between a check and the write of LanceDB, which makes every folder that it misses (ARCH-63)."""

import errno
import gc
import itertools
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import lancedb
import pyarrow as pa
import pytest
from lancedb.table import LanceTable

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.utils import lance
from pixano.datasets.utils.errors import DatasetReplacedError
from pixano.datasets.utils.lance import connect_in_library
from pixano.schemas import Record
from tests.fixtures.steps import run_until


on_linux = pytest.mark.skipif(sys.platform != "linux", reason="a folder is held open on Linux only")

ROWS = pa.table({"id": ["b"], "v": [2]})
OTHERS = [{"id": "other", "v": 0}]


def _rows(db: Path) -> list[dict[str, object]]:
    """What the table holds, read by a connection that owes nothing to the one that wrote."""
    return sorted(lancedb.connect(db).open_table("rows").to_arrow().to_pylist(), key=lambda row: str(row["id"]))


A, C = {"id": "a", "v": 1}, {"id": "c", "v": 7}
B = {"id": "b", "v": 2}

#: Each write, and the rows that it leaves.
WRITES: dict[str, tuple[Callable[[lancedb.DBConnection, LanceTable], object], list[dict[str, object]]]] = {
    "add": (lambda _, table: table.add(ROWS), [A, B, C]),
    "merge": (
        lambda _, table: (
            table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(ROWS)
        ),
        [A, B, C],
    ),
    "delete": (lambda _, table: table.delete("id = 'a'"), [C]),
    "update": (lambda _, table: table.update(where="id = 'a'", values={"v": 3}), [{"id": "a", "v": 3}, C]),
    "add columns": (lambda _, table: table.add_columns({"w": "v + 1"}), [{**A, "w": 2}, {**C, "w": 8}]),
    "alter columns": (
        lambda _, table: table.alter_columns({"path": "v", "rename": "w"}),
        [{"id": "a", "w": 1}, {"id": "c", "w": 7}],
    ),
    "index": (lambda _, table: table.create_scalar_index("id"), [A, C]),
    "optimize": (lambda _, table: table.optimize(), [A, C]),
    "create a table": (lambda db, table: db.create_table("other", schema=table.schema, exist_ok=True), [A, C]),
    "overwrite a table": (lambda db, _: db.create_table("rows", data=ROWS, mode="overwrite"), [B]),
}


@pytest.fixture
def library(tmp_path: Path) -> Path:
    library = tmp_path / "data" / "library"
    (library / "ds").mkdir(parents=True)
    return library


def _open(library: Path) -> tuple[lancedb.DBConnection, LanceTable]:
    db = connect_in_library(library, "ds/db")
    table = db.create_table("rows", data=pa.table({"id": ["a"], "v": [1]}))
    table.add(pa.table({"id": ["c"], "v": [7]}))
    return db, table


@pytest.mark.parametrize("write", [write for write, _ in WRITES.values()], ids=WRITES)
@pytest.mark.parametrize("lost", ["data/library", "data"])
def test_a_library_that_was_deleted_is_not_made_again(
    tmp_path: Path, library: Path, write: Callable[..., object], lost: str
) -> None:
    db, table = _open(library)
    shutil.rmtree(tmp_path / lost)

    with pytest.raises(Exception):  # noqa: B017 - whatever LanceDB fails with
        write(db, table)

    assert not (tmp_path / lost).exists()


@pytest.mark.parametrize(("write", "expected"), WRITES.values(), ids=WRITES)
@pytest.mark.parametrize("lost", ["data/library", "data"])
def test_a_write_that_succeeds_is_in_the_library_that_was_moved(
    tmp_path: Path, library: Path, write: Callable[..., object], expected: list[dict[str, object]], lost: str
) -> None:
    db, table = _open(library)
    (tmp_path / lost).rename(tmp_path / "moved")

    write(db, table)

    assert not (tmp_path / lost).exists()
    (tmp_path / "moved").rename(tmp_path / lost)
    assert _rows(library / "ds" / "db") == expected


@pytest.mark.parametrize("write", [write for write, _ in WRITES.values()], ids=WRITES)
@pytest.mark.parametrize("moved", [True, False], ids=["moved", "deleted"])
def test_another_library_in_its_place_is_left_alone(
    tmp_path: Path, library: Path, write: Callable[..., object], moved: bool
) -> None:
    db, table = _open(library)
    if moved:
        library.rename(tmp_path / "moved")
    else:
        shutil.rmtree(library)
    (library / "ds" / "db").mkdir(parents=True)
    lancedb.connect(library / "ds" / "db").create_table("rows", data=OTHERS)

    try:
        write(db, table)
    except Exception:  # noqa: BLE001 - the library was deleted: whatever LanceDB fails with
        assert not moved

    assert [entry.name for entry in (library / "ds" / "db").iterdir()] == ["rows.lance"]
    assert _rows(library / "ds" / "db") == OTHERS


def test_a_library_that_is_missing_is_not_made(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        connect_in_library(tmp_path / "library", "ds/db")

    assert list(tmp_path.iterdir()) == []


def test_nor_is_one_that_goes_as_it_is_opened(tmp_path: Path) -> None:
    """Before each line: a library that is gone must not look like a system that has no path for it."""

    def write(library: Path) -> None:
        connect_in_library(library, "ds/db").create_table("rows", data=ROWS)

    steps = 0
    for steps in itertools.count(1):
        library = tmp_path / str(steps) / "library"
        (library / "ds").mkdir(parents=True)
        if not run_until(lance, steps, lambda library=library: shutil.rmtree(library.parent), write, library):
            break
        assert not library.parent.exists(), f"made again when it goes before line {steps}"
    assert steps > 5


def test_a_folder_named_from_the_current_one_stays_the_same(
    tmp_path: Path, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(library)
    db = connect_in_library(Path("."), "ds/db")
    monkeypatch.chdir(tmp_path)

    db.create_table("rows", data=ROWS)

    assert _rows(library / "ds" / "db") == [B]


def test_a_table_goes_on_without_the_connection_that_opened_it(library: Path) -> None:
    db, table = _open(library)
    del db
    gc.collect()

    table.add(ROWS)

    assert _rows(library / "ds" / "db") == [A, B, C]


def test_so_does_a_stream_whatever_is_opened_meanwhile(tmp_path: Path, library: Path) -> None:
    """`for batch in Dataset(path).open_table(name).search().to_batches()` keeps nothing else."""
    db = connect_in_library(library, "ds/db")
    table = db.create_table("rows", data=_noise(0))
    for part in range(1, 20):
        table.add(_noise(part))
    batches = table.search().to_batches(500)
    read = next(batches).num_rows
    del db, table

    for number in range(100):
        other = tmp_path / f"library{number}"
        for near in (library, other):
            (near / str(number)).mkdir(parents=True)
            connect_in_library(near, f"{number}/db")
    gc.collect()

    assert read + sum(batch.num_rows for batch in batches) == 20 * 1500


def _noise(part: int) -> pa.Table:
    """Rows that do not compress: LanceDB does not read them all ahead."""
    return pa.table({"id": [f"{part}_{row}" for row in range(1500)], "v": [os.urandom(4000) for _ in range(1500)]})


def _held(folder: Path) -> int:
    """How many files this process has open there."""
    links = [Path("/proc/self/fd") / number for number in os.listdir("/proc/self/fd")]
    return sum(link.is_symlink() and os.readlink(link).startswith(str(folder)) for link in links)


@on_linux
def test_a_library_takes_one_file_until_nothing_uses_it(tmp_path: Path, library: Path) -> None:
    kept: list[object] = []
    for number in range(50):
        (library / str(number)).mkdir()
        kept.append(connect_in_library(library, f"{number}/db"))
    other = tmp_path / "other"
    (other / "ds").mkdir(parents=True)
    kept.append(connect_in_library(other, "ds/db"))
    assert _held(tmp_path) == 2

    kept.clear()
    gc.collect()
    assert _held(tmp_path) == 0


@on_linux
def test_a_table_then_a_stream_hold_the_library_as_long_as_they_last(tmp_path: Path, library: Path) -> None:
    """The system gives the number of a closed file to the next one: a stream would go on in another library."""
    db, table = _open(library)
    del db
    gc.collect()
    assert _held(tmp_path) == 1
    batches = table.search().to_batches(1)
    del table
    gc.collect()
    assert _held(tmp_path) == 1

    assert sum(batch.num_rows for batch in batches) == 2
    del batches
    gc.collect()
    assert _held(tmp_path) == 0


@on_linux
def test_so_does_what_the_lance_library_opens(library: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`to_lance` needs the `pylance` package, which Pixano does not install."""
    monkeypatch.setitem(sys.modules, "lance", SimpleNamespace(dataset=lambda uri, **_: SimpleNamespace(uri=uri)))
    db, table = _open(library)
    dataset = table.to_lance()
    del db, table
    gc.collect()
    assert Path(dataset.uri).is_dir()


@on_linux
def test_libraries_that_a_script_makes_and_drops_are_let_go(tmp_path: Path) -> None:
    """A search leaves a cycle that keeps the dataset, which only the garbage collector sees."""
    for number in range(3 * lance._LOOK_FROM):
        library = tmp_path / str(number)
        library.mkdir()
        dataset = Dataset.create(library / "ds", DatasetInfo(id="ds", name="ds", record=Record))
        dataset.add_records({"records": [Record(id="r1")]})
        assert [row.id for row in dataset.get_data("records")] == ["r1"]
        shutil.rmtree(library)
        assert _held(tmp_path) <= lance._LOOK_FROM + 1


@on_linux
def test_a_storage_that_was_cut_is_opened_again(library: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The folder that is held no longer answers, and the one that is there now has the same identity."""
    first, _ = _open(library)
    identity = lance._Folder.identity

    def cut(folder: lance._Folder) -> tuple[int, int]:
        if folder is first.folder:
            raise OSError(errno.ESTALE, "Stale file handle")
        return identity(folder)

    monkeypatch.setattr(lance._Folder, "identity", cut)
    second = connect_in_library(library, "ds/db")

    assert second.uri != first.uri
    second.open_table("rows").add(ROWS)
    assert _rows(library / "ds" / "db") == [A, B, C]


@pytest.mark.parametrize("lost", ["far", "far/away", "far/away/ds"])
def test_a_dataset_that_is_a_link_is_not_made_again_where_it_led(tmp_path: Path, library: Path, lost: str) -> None:
    (library / "ds").rmdir()
    (tmp_path / "far" / "away" / "ds").mkdir(parents=True)
    (library / "ds").symlink_to(tmp_path / "far" / "away" / "ds")
    db, table = _open(library)
    shutil.rmtree(tmp_path / lost)

    for write, _ in WRITES.values():
        with pytest.raises(Exception):  # noqa: B017 - whatever LanceDB fails with
            write(db, table)

    assert not (tmp_path / lost).exists()


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_a_system_without_such_a_path_gets_the_folder(
    library: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    """Windows, a container without `/proc`, a network volume on macOS."""
    isdir = os.path.isdir
    with monkeypatch.context() as patched:
        patched.setattr(sys, "platform", platform)
        patched.setattr(os.path, "isdir", lambda path: not str(path).startswith(("/proc", "/.vol")) and isdir(path))
        db = connect_in_library(library, "ds/db")

    assert db.uri == str(library / "ds" / "db")
    db.create_table("rows", data=ROWS)
    assert _rows(library / "ds" / "db") == [B]


@pytest.mark.parametrize("replaced", ["library", "library/ds", "library/ds/db"])
def test_a_dataset_that_is_kept_open_knows_that_its_folder_was_replaced(tmp_path: Path, replaced: str) -> None:
    """By a copy that was restored, say: the folder it holds is not the one that is there."""
    (tmp_path / "library").mkdir()
    dataset = Dataset.create(tmp_path / "library" / "ds", DatasetInfo(id="ds", name="ds", record=Record))
    dataset.add_records({"records": [Record(id="r1")]})
    assert not dataset.is_stale()

    shutil.copytree(tmp_path / replaced, tmp_path / "copy")
    shutil.rmtree(tmp_path / replaced)
    (tmp_path / "copy").rename(tmp_path / replaced)

    assert dataset.is_stale()
    with pytest.raises(DatasetReplacedError):
        dataset.add_records({"records": [Record(id="r2")]})
    assert [row.id for row in Dataset(dataset.path).get_data("records")] == ["r1"]


def test_a_database_restored_in_place_is_read_and_written_as_it_is(tmp_path: Path) -> None:
    """`rm -r db; cp -r backup db`: ext4 gives the new folder the inode of the one that was deleted."""
    (tmp_path / "library").mkdir()
    dataset = Dataset.create(tmp_path / "library" / "ds", DatasetInfo(id="ds", name="ds", record=Record))
    dataset.add_records({"records": [Record(id="r1")]})
    db = dataset.path / "db"
    shutil.copytree(db, tmp_path / "backup")
    dataset.add_records({"records": [Record(id="r2")]})
    assert dataset.num_rows == 2
    assert not dataset.is_stale()

    inode = db.stat().st_ino
    shutil.rmtree(db)
    shutil.copytree(tmp_path / "backup", db)

    assert dataset.is_stale()
    if db.stat().st_ino == inode:
        dataset.add_records({"records": [Record(id="r3")]})
        assert sorted(row.id for row in Dataset(dataset.path).get_data("records")) == ["r1", "r3"]
    else:
        with pytest.raises(DatasetReplacedError):
            dataset.add_records({"records": [Record(id="r3")]})
