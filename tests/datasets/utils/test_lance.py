# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A library that goes between a check and the write of LanceDB, which makes every folder that it misses (ARCH-63)."""

import gc
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

import lancedb
import pyarrow as pa
import pytest
from lancedb.table import LanceTable

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.utils import lance
from pixano.datasets.utils.errors import DatasetReplacedError
from pixano.datasets.utils.lance import connect_in_library
from pixano.schemas import Record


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
    db = connect_in_library(library / "ds" / "db")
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
        connect_in_library(tmp_path / "library" / "ds" / "db")

    assert list(tmp_path.iterdir()) == []


def test_nor_is_one_that_goes_as_it_is_opened(library: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    connect = lancedb.connect

    def lost(*args: object, **options: object) -> object:
        shutil.rmtree(library.parent)
        return connect(*args, **options)

    monkeypatch.setattr(lancedb, "connect", lost)

    with pytest.raises(Exception):  # noqa: B017 - now, or at the first write
        connect_in_library(library / "ds" / "db").create_table("rows", data=ROWS)

    assert not library.parent.exists()


def test_a_folder_named_from_the_current_one_stays_the_same(
    tmp_path: Path, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(library)
    db = connect_in_library(Path("ds/db"))
    monkeypatch.chdir(tmp_path)

    db.create_table("rows", data=ROWS)

    assert _rows(library / "ds" / "db") == [B]


def test_a_table_goes_on_without_the_connection_that_opened_it(library: Path) -> None:
    db, table = _open(library)
    del db
    gc.collect()

    table.add(ROWS)

    assert _rows(library / "ds" / "db") == [A, B, C]


def test_so_does_a_stream_without_the_table(library: Path) -> None:
    """`for batch in Dataset(path).open_table(name).search().to_batches()` keeps nothing else."""
    db, table = _open(library)
    batches = table.search().to_batches()
    del db, table
    gc.collect()

    assert sum(batch.num_rows for batch in batches) == 2


@pytest.mark.skipif(sys.platform != "linux", reason="the folder is held open on Linux only")
def test_the_folders_are_let_go_in_the_end(library: Path) -> None:
    """A server opens many datasets in its life, and a process may only have so many files open."""

    def held(name: str) -> int:
        links = [Path("/proc/self/fd") / number for number in os.listdir("/proc/self/fd")]
        return sum(link.is_symlink() and os.readlink(link) == str(library / name / "db") for link in links)

    db, table = _open(library)
    for number in range(2 * lance._KEPT_OPEN):
        (library / str(number)).mkdir()
        connect_in_library(library / str(number) / "db")
    gc.collect()

    assert sum(held(str(number)) for number in range(2 * lance._KEPT_OPEN)) <= lance._KEPT_OPEN
    del db
    gc.collect()
    assert held("ds") == 1
    assert table.count_rows() == 2


@pytest.mark.parametrize("platform", ["win32", "linux", "darwin"])
def test_a_system_without_such_a_path_gets_the_folder(
    library: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    """Windows, a container without `/proc`, a network volume on macOS."""
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(lance, "_PATHS", {"linux": "/nowhere/{fd}", "darwin": "/nowhere/{ino}"})
    monkeypatch.setattr(os, "O_PATH", 0, raising=False)

    db = connect_in_library(library / "ds" / "db")

    assert db.uri == str(library / "ds" / "db")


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
