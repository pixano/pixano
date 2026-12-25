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
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import lancedb
import pyarrow as pa
import pytest
from lancedb.permutation import Permutation
from lancedb.table import LanceTable

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets import dataset as dataset_module
from pixano.datasets.utils import lance
from pixano.datasets.utils.errors import DatasetReplacedError
from pixano.datasets.utils.lance import connect_in_library, connect_to, folder_of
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


def _open(library: Path, *, itself: bool = False) -> tuple[lancedb.DBConnection, LanceTable]:
    """A database of the library, by the folder of the library, or by its own."""
    db = connect_in_library(library, "ds/db", create=True)
    if itself:
        db = connect_to(library / "ds" / "db")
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


@pytest.mark.parametrize(("write", "expected"), WRITES.values(), ids=WRITES)
@pytest.mark.parametrize("place", ["ds", "ds/db"], ids=["the dataset", "the database"])
@pytest.mark.parametrize("fate", ["moved", "deleted", "deleted for good"])
def test_so_is_a_database_that_takes_the_place_of_one_that_is_written(
    tmp_path: Path,
    library: Path,
    write: Callable[..., object],
    expected: list[dict[str, object]],
    place: str,
    fate: str,
) -> None:
    db, table = _open(library, itself=True)
    if fate == "moved":
        (library / place).rename(tmp_path / "moved")
    else:
        shutil.rmtree(library / place)
    if fate != "deleted for good":
        (library / "ds" / "db").mkdir(parents=True)
        lancedb.connect(library / "ds" / "db").create_table("rows", data=OTHERS)

    if fate == "moved":
        write(db, table)
        assert _rows(tmp_path / "moved" / ("db" if place == "ds" else "")) == expected
    else:
        with pytest.raises(Exception):  # noqa: B017 - whatever LanceDB fails with
            write(db, table)

    if fate == "deleted for good":
        assert not (library / place).exists()
    else:
        assert [entry.name for entry in (library / "ds" / "db").iterdir()] == ["rows.lance"]
        assert _rows(library / "ds" / "db") == OTHERS


@pytest.mark.parametrize("there", ["", "library", "library/ds"])
def test_what_is_missing_is_not_made(tmp_path: Path, there: str) -> None:
    """Neither a library, nor a dataset, nor the database that a backup is about to replace."""
    (tmp_path / there).mkdir(parents=True, exist_ok=True)
    before = sorted(tmp_path.rglob("*"))

    with pytest.raises(FileNotFoundError):
        connect_in_library(tmp_path / "library", "ds/db")
    with pytest.raises(FileNotFoundError):
        connect_to(tmp_path / "library" / "ds" / "db")
    if there != "library/ds":
        with pytest.raises(FileNotFoundError):
            connect_in_library(tmp_path / "library", "ds/db", create=True)

    assert sorted(tmp_path.rglob("*")) == before


def test_nor_is_one_that_goes_as_it_is_opened(tmp_path: Path) -> None:
    """Before each line: a library that is gone must not look like a system that has no path for it."""

    def write(library: Path) -> None:
        connect_in_library(library, "ds/db", create=True).create_table("rows", data=ROWS)

    steps = 0
    for steps in itertools.count(1):
        library = tmp_path / str(steps) / "library"
        (library / "ds").mkdir(parents=True)
        if not run_until(lance, steps, lambda library=library: shutil.rmtree(library.parent), write, library):
            break
        assert not library.parent.exists(), f"made again when it goes before line {steps}"
    assert steps > 5


@pytest.mark.parametrize("without_paths", [False, True], ids=["", "on a system without such paths"])
def test_a_database_that_is_taken_away_as_it_is_opened_is_not_made_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, without_paths: bool
) -> None:
    """Before each line. LanceDB makes the folder that it connects to: a backup would land inside an empty one."""
    if without_paths:
        monkeypatch.setattr(sys, "platform", "win32")
    library = tmp_path / "library"
    Dataset.create(library / "ds", DatasetInfo(id="ds", name="ds", record=Record))
    db, away = library / "ds" / "db", tmp_path / "away"

    def read() -> None:
        connection = connect_in_library(library, "ds/db")
        connection.open_table("records").count_rows()
        assert connection.list_tables().tables

    for module in (lance, dataset_module):
        steps = 0
        for steps in itertools.count(1):
            done = not run_until(module, steps, lambda: db.rename(away), read)
            if not done:
                assert not db.exists(), f"made again when it goes before line {steps}"
                away.rename(db)
                continue
            break
        assert module is not lance or steps > 5
    read()


def test_a_dataset_whose_database_goes_as_it_is_opened_is_not_found(tmp_path: Path) -> None:
    """Rather than kept without one: it would then be written, or read as empty, once a database is there."""
    library = tmp_path / "library"
    Dataset.create(library / "ds", DatasetInfo(id="ds", name="ds", record=Record))
    db, away = library / "ds" / "db", tmp_path / "away"
    outcomes = set()

    def read() -> None:
        try:
            assert Dataset(library / "ds").num_rows == 0
            outcomes.add("read")
        except (FileNotFoundError, DatasetReplacedError) as error:
            outcomes.add(type(error).__name__)
        except Exception as error:
            outcomes.add(repr(error))

    for module in (lance, dataset_module):
        for steps in itertools.count(1):
            if not run_until(module, steps, lambda: db.rename(away), read):
                break
            assert not db.exists()
            away.rename(db)
    assert outcomes == {"read", "FileNotFoundError", "DatasetReplacedError"}


def test_nothing_is_written_through_a_connection_to_read(library: Path) -> None:
    """LanceDB would keep the table in memory, and say that it is written."""
    _open(library)
    db = connect_in_library(library, "ds/db")

    assert sorted(db.table_names()) == ["rows"]
    with pytest.raises(NotImplementedError):
        db.create_table("other", data=ROWS)
    with pytest.raises(NotImplementedError):
        db.drop_table("rows")
    with pytest.raises(ValueError, match="name"):
        db.open_table("../db/rows")
    assert sorted(path.name for path in (library / "ds" / "db").iterdir()) == ["rows.lance"]


def test_a_folder_named_from_the_current_one_stays_the_same(
    tmp_path: Path, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(library)
    db = connect_in_library(Path("."), "ds/db", create=True)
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
    db = connect_in_library(library, "ds/db", create=True)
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
            connect_in_library(near, f"{number}/db", create=True)
    gc.collect()

    assert read + sum(batch.num_rows for batch in batches) == 20 * 1500


def _noise(part: int) -> pa.Table:
    """Rows that do not compress: LanceDB does not read them all ahead."""
    return pa.table({"id": [f"{part}_{row}" for row in range(1500)], "v": [os.urandom(4000) for _ in range(1500)]})


def _numbers(folder: Path) -> list[int]:
    """The files that this process has open there, by the numbers that the system gave them. None but on Linux."""
    found = []
    for number in os.listdir("/proc/self/fd") if sys.platform == "linux" else ():
        with suppress(OSError):  # the listing itself was one, and is closed
            if os.readlink(f"/proc/self/fd/{number}").startswith(str(folder)):
                found.append(int(number))
    return found


def _held(folder: Path) -> int:
    return len(_numbers(folder))


def _is_let_go(folder: Path) -> bool:
    """Whether nothing there is open any more. LanceDB lets go from threads of its own, some at its next call."""
    deadline = time.monotonic() + 10
    while _held(folder) and time.monotonic() < deadline:
        lancedb.connect("memory://")
        gc.collect()
        time.sleep(0.01)
    return not _held(folder)


@contextmanager
def _given_to(other: Path, numbers: list[int]) -> Iterator[None]:
    """Give another library each of these numbers that is free again, as the system does sooner or later."""
    given = [os.open(other, os.O_RDONLY)]
    for number in numbers:
        try:
            os.fstat(number)
        except OSError:
            given.append(os.dup2(given[0], number))
    try:
        yield
    finally:
        for number in given:
            os.close(number)


@on_linux
def test_a_library_takes_one_file_until_nothing_uses_it(tmp_path: Path, library: Path) -> None:
    kept: list[object] = []
    for number in range(50):
        (library / str(number)).mkdir()
        kept.append(connect_in_library(library, f"{number}/db", create=True))
    other = tmp_path / "other"
    (other / "ds").mkdir(parents=True)
    kept.append(connect_in_library(other, "ds/db", create=True))
    assert _held(tmp_path) == 2

    kept.clear()
    gc.collect()
    assert _held(tmp_path) == 0


def _in_order(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    return sorted(rows, key=lambda row: str(row["id"]))


def _tags(_: object, table: LanceTable) -> object:
    table.tags.create("first", table.version)
    return table.tags


def _tag(tags: Any, _: Path) -> list[str]:
    tags.create("late", max(tag["version"] for tag in tags.list().values()))
    return sorted(tags.list())


def _merge(merge: Any, library: Path) -> list[dict[str, object]]:
    merge.execute(ROWS)
    return _rows(library / "ds" / "db")


#: What goes on without its table: how it is made, how it is used, and what comes of it.
OUTLIVING: dict[str, tuple[Callable[..., Any], Callable[[Any, Path], object], object]] = {
    "tags": (_tags, _tag, ["first", "late"]),
    "rows by offset": (lambda _, table: table.take_offsets([0, 1]), lambda rows, _: _in_order(rows.to_list()), [A, C]),
    "rows by id": (lambda _, table: table.take_row_ids([0]), lambda rows, _: rows.to_list(), [A]),
    "a search": (lambda _, table: table.search().where("v > 1"), lambda search, _: search.to_list(), [C]),
    "a stream": (
        lambda _, table: table.search().to_batches(1),
        lambda batches, _: _in_order(batches.read_all().to_pylist()),
        [A, C],
    ),
    "a merge": (lambda _, table: table.merge_insert("id").when_not_matched_insert_all(), _merge, [A, B, C]),
    "a permutation": (
        lambda _, table: Permutation.identity(table).with_format("arrow"),
        lambda rows, _: _in_order([row for batch in rows.iter(2, False) for row in batch.to_pylist()]),
        [A, C],
    ),
}

#: Every way to have a table.
TABLES: dict[str, Callable[[lancedb.DBConnection, LanceTable], LanceTable]] = {
    "opened": lambda db, _: db.open_table("rows"),
    "made": lambda db, table: db.create_table("other", data=table.to_arrow()),
    "made if it is missing": lambda db, table: db.create_table("rows", schema=table.schema, exist_ok=True),
    "made again": lambda db, table: db.create_table("rows", data=table.to_arrow(), mode="overwrite"),
    "cloned": lambda db, table: db.clone_table("other", table.uri),
}


@pytest.fixture
def other(tmp_path: Path) -> Path:
    """Another library, with a dataset and a table of the same names."""
    (tmp_path / "other" / "ds").mkdir(parents=True)
    table = lancedb.connect(tmp_path / "other" / "ds" / "db").create_table("rows", data=OTHERS)
    table.tags.create("other", 1)
    return tmp_path / "other"


def _files(folder: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def _use_without_its_table(library: Path, other: Path, have: Callable, make: Callable, use: Callable) -> object:
    """The system gives the number of a closed folder to the next file: here, to the folder of another library."""
    db, table = _open(library)
    table = have(db, table)
    numbers, before = _numbers(library), _files(other)
    kept = make(db, table)
    del db, table
    gc.collect()

    with _given_to(other, numbers):
        result = use(kept, library)

    assert _files(other) == before
    del kept
    assert _is_let_go(library)
    return result


@pytest.mark.parametrize(("make", "use", "expected"), OUTLIVING.values(), ids=OUTLIVING)
def test_what_goes_on_without_its_table_stays_in_its_library(
    library: Path, other: Path, make: Callable, use: Callable, expected: object
) -> None:
    assert _use_without_its_table(library, other, TABLES["opened"], make, use) == expected


@pytest.mark.parametrize("have", TABLES.values(), ids=TABLES)
def test_however_the_table_was_made(library: Path, other: Path, have: Callable) -> None:
    assert _use_without_its_table(library, other, have, _tags, _tag) == ["first", "late"]


def test_a_connection_and_its_tables_say_the_name_of_the_folder(
    library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone writes it down, and `pylance`, which Pixano does not install, opens the dataset by it."""
    monkeypatch.setitem(sys.modules, "lance", SimpleNamespace(dataset=lambda uri, **_: uri))
    db, table = _open(library)
    rows = str(library / "ds" / "db" / "rows.lance")

    assert db.uri == str(library / "ds" / "db")
    assert [table.uri, db.open_table("rows").uri, table.to_lance()] == [rows] * 3
    db.clone_table("clone", table.uri)
    del db, table
    gc.collect()
    library.rename(library.with_name("moved"))
    library.with_name("moved").rename(library)
    assert _in_order(lancedb.connect(library / "ds" / "db").open_table("clone").to_arrow().to_pylist()) == [A, C]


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

    assert folder_of(second) != folder_of(first)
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
        with pytest.raises(FileNotFoundError):
            connect_in_library(library, "ds/db")
        db = connect_in_library(library, "ds/db", create=True)

    assert folder_of(db) == library / "ds" / "db"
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


def test_a_dataset_is_opened_from_one_of_its_own_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """LanceDB reads `..` as text, and the path that names a folder itself has another folder above it."""
    (tmp_path / "library").mkdir()
    path = Dataset.create(tmp_path / "library" / "ds", DatasetInfo(id="ds", name="ds", record=Record)).path
    monkeypatch.chdir(path / "db")

    dataset = Dataset(Path(".."))
    dataset.add_records({"records": [Record(id="r1")]})

    assert [row.id for row in dataset.get_data("records")] == ["r1"]
    assert [row.id for row in Dataset(path).get_data("records")] == ["r1"]


@pytest.mark.skipif(sys.platform != "linux", reason="a folder is held open on Linux only")
def test_the_folder_that_is_compared_is_held_meanwhile(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Another thread may connect again right then: the number of the folder would be closed, or another file's."""
    (tmp_path / "library").mkdir()
    dataset = Dataset.create(tmp_path / "library" / "ds", DatasetInfo(id="ds", name="ds", record=Record))
    stamp, find = dataset._db_stamp, dataset_module.folder_of

    def then_let_go(connection: lancedb.DBConnection) -> Path:
        folder = find(connection)
        monkeypatch.setattr(dataset, "_reading", None)
        return folder

    monkeypatch.setattr(dataset_module, "folder_of", then_let_go)

    assert dataset._database_stamp(dataset._reading) == stamp
