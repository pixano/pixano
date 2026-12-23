# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A library lost between a check and the write of LanceDB, which makes every folder that it misses (ARCH-63)."""

import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import lancedb
import pyarrow as pa
import pytest
from lancedb.table import LanceTable

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.utils.lance import connect_in_library, linked
from pixano.schemas import Record


ROWS = pa.table({"id": ["b"], "v": [2]})

WRITES: dict[str, Callable[[lancedb.DBConnection, LanceTable], object]] = {
    "add": lambda _, table: table.add(ROWS),
    "merge": lambda _, table: (
        table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(ROWS)
    ),
    "delete": lambda _, table: table.delete("id = 'a'"),
    "update": lambda _, table: table.update(where="id = 'a'", values={"v": 3}),
    "add columns": lambda _, table: table.add_columns({"w": "v + 1"}),
    "alter columns": lambda _, table: table.alter_columns({"path": "v", "nullable": True}),
    "index": lambda _, table: table.create_scalar_index("id"),
    "optimize": lambda _, table: table.optimize(),
    "create a table": lambda db, table: db.create_table("other", schema=table.schema, exist_ok=True),
    "overwrite a table": lambda db, _: db.create_table("rows", data=ROWS, mode="overwrite"),
    "connect again": lambda db, _: lancedb.connect(db.uri),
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


@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES)
@pytest.mark.parametrize("lost", ["data/library", "data"])
def test_a_write_through_an_open_table_makes_nothing_again(
    tmp_path: Path, library: Path, write: Callable[..., object], lost: str
) -> None:
    db, table = _open(library)
    (tmp_path / lost).rename(tmp_path / "lost")

    with pytest.raises(Exception):  # noqa: B017 - whatever LanceDB fails with
        write(db, table)

    assert not (tmp_path / lost).exists()


@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES)
def test_nor_does_it_write_into_the_empty_library_that_a_person_made(
    tmp_path: Path, library: Path, write: Callable[..., object]
) -> None:
    db, table = _open(library)
    library.rename(tmp_path / "lost")
    library.mkdir()

    with pytest.raises(Exception):  # noqa: B017 - whatever LanceDB fails with
        write(db, table)

    assert list(library.iterdir()) == []


def test_the_same_connection_writes_again_once_the_library_is_back(tmp_path: Path, library: Path) -> None:
    db, table = _open(library)
    library.rename(tmp_path / "lost")
    with pytest.raises(Exception):  # noqa: B017 - whatever LanceDB fails with
        table.add(ROWS)
    (tmp_path / "lost").rename(library)

    db.open_table("rows").add(ROWS)

    assert lancedb.connect(library / "ds" / "db").open_table("rows").count_rows() == 3


def test_a_folder_named_from_the_current_one_stays_the_same(
    tmp_path: Path, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(library)
    db = connect_in_library(Path("ds/db"))
    monkeypatch.chdir(tmp_path)

    db.create_table("rows", data=ROWS)

    assert (library / "ds" / "db" / "rows.lance").is_dir()


@pytest.mark.parametrize("swept", ["the link", "its folder"])
def test_a_link_that_was_swept_away_is_made_again(library: Path, swept: str) -> None:
    """The system removes what is old from the folder of temporary files. A server lives longer."""
    db, _ = _open(library)
    link = Path(db.uri)
    if swept == "the link":
        link.unlink()
    else:
        shutil.rmtree(link.parent)

    assert linked(library / "ds" / "db") == link

    db.open_table("rows").add(ROWS)
    assert lancedb.connect(library / "ds" / "db").open_table("rows").count_rows() == 3


def test_a_dataset_that_is_kept_open_is_read_and_written_once_its_link_was_swept_away(tmp_path: Path) -> None:
    dataset = Dataset.create(tmp_path / "ds", DatasetInfo(id="ds", name="ds", record=Record))
    dataset.add_records({"records": [Record(id="r1")]})
    assert [row.id for row in dataset.get_data("records")] == ["r1"]

    shutil.rmtree(linked(tmp_path / "ds" / "db").parent)
    assert [row.id for row in dataset.get_data("records")] == ["r1"]

    shutil.rmtree(linked(tmp_path / "ds" / "db").parent)
    dataset.add_records({"records": [Record(id="r2")]})
    assert dataset.open_table("records").count_rows() == 2


def test_a_process_leaves_no_link_behind(tmp_path: Path, library: Path) -> None:
    """And not its data either: only the links go."""
    script = (
        "import sys; from pathlib import Path; import pyarrow as pa\n"
        "from pixano.datasets.utils.lance import connect_in_library\n"
        "db = connect_in_library(Path(sys.argv[1])); db.create_table('rows', data=pa.table({'id': ['a']}))\n"
        "assert list(Path(sys.argv[2]).iterdir())"
    )
    temporary = tmp_path / "tmp"
    temporary.mkdir()

    subprocess.run(
        [sys.executable, "-c", script, str(library / "ds" / "db"), str(temporary)],
        check=True,
        env={**os.environ, "TMPDIR": str(temporary)},
    )

    assert list(temporary.iterdir()) == []
    assert lancedb.connect(library / "ds" / "db").open_table("rows").count_rows() == 1


@pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork on this system")
def test_a_fork_has_links_of_its_own(tmp_path: Path) -> None:
    """It goes on beside its parent, and both open other datasets."""
    script = (
        "import os, sys; from pathlib import Path\n"
        "from pixano.datasets.utils.lance import linked\n"
        "root = Path(sys.argv[1]); shared = linked(root / 'shared')\n"
        "child = os.fork()\n"
        "if child == 0:\n"
        "    assert linked(root / 'shared') == shared\n"
        "    assert os.readlink(linked(root / 'of the child')) == str(root / 'of the child')\n"
        "    os._exit(0)\n"  # as a child of `multiprocessing`: LanceDB's thread is not there to end
        "assert os.waitpid(child, 0)[1] == 0\n"
        "assert os.readlink(shared) == str(root / 'shared')\n"
        "assert os.readlink(linked(root / 'of the parent')) == str(root / 'of the parent')\n"
    )
    temporary = tmp_path / "tmp"
    temporary.mkdir()

    subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        check=True,
        timeout=60,
        env={**os.environ, "TMPDIR": str(temporary)},
    )
