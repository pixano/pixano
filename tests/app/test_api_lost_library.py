# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A library whose storage is lost while a request writes: refused, and never made again (ARCH-63)."""

import itertools
import json
import os
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import lancedb
import pytest
from fastapi.testclient import TestClient
from httpx import Response
from lancedb.db import LanceDBConnection
from lancedb.merge import LanceMergeInsertBuilder
from lancedb.table import LanceTable

from pixano.api.routers import statistics as statistics_router
from pixano.api.settings import Settings
from pixano.datasets.dataset import Dataset, DatasetInfo
from pixano.datasets.utils import lance
from pixano.features import BBox, Entity, Image, Record
from tests.fixtures.deployment import deploy
from tests.fixtures.storage import cut


ENTITIES = "/datasets/ds/entities"

#: Every way in which LanceDB writes.
MUTATIONS = [
    *((LanceTable, name) for name in ("add", "delete", "update", "add_columns", "alter_columns", "merge_insert")),
    (LanceMergeInsertBuilder, "execute"),
    (LanceDBConnection, "create_table"),
]


class Labelled(Entity):
    """An entity with an attribute of its own."""

    label: str = ""


@dataclass(frozen=True)
class _Write:
    """A request that writes, with what it leaves in the library, and the last of its writes there, from 1."""

    ask: Callable[[TestClient], Response]
    is_done: Callable[[Path], bool]
    writes: int


def _column(library: Path, table: str, name: str) -> list[object]:
    """Read from the library itself, by a connection that owes nothing to the server's."""
    return lancedb.connect(library / "ds" / "db").open_table(table).to_arrow().column(name).to_pylist()


def _labels(library: Path) -> list[object]:
    store = library / ".pixano"
    if not (store / "statistic_definitions.lance").exists():
        return []
    return lancedb.connect(store).open_table("statistic_definitions").to_arrow().column("label").to_pylist()


REQUESTS = {
    "a statistic": _Write(
        lambda client: client.post(
            "/statistics/definitions",
            json={"choices": {"level": "record", "element": "bbox", "measure": "count"}, "label": "Boxes"},
        ),
        lambda library: _labels(library) == ["Boxes"],
        2,
    ),
    "an entity made": _Write(
        lambda client: client.post(ENTITIES, json={"id": "e2", "record_id": "r1", "parent_id": ""}),
        lambda library: "e2" in _column(library, "entities", "id"),
        1,
    ),
    "an entity changed": _Write(
        lambda client: client.put(f"{ENTITIES}/e1", json={"parent_id": "e0"}),
        lambda library: "e0" in _column(library, "entities", "parent_id"),
        1,
    ),
    "an entity removed": _Write(
        lambda client: client.delete(f"{ENTITIES}/e1"),
        lambda library: "e1" not in _column(library, "entities", "id"),
        1,
    ),
    "a record changed": _Write(
        lambda client: client.put("/datasets/ds/records/r1", json={"split": "val"}),
        lambda library: _column(library, "records", "split") == ["val"],
        1,
    ),
}


@pytest.fixture
def library(tmp_path: Path) -> Path:
    library = tmp_path / "library"
    info = DatasetInfo(id="ds", name="ds", record=Record, entity=Labelled, bbox=BBox, views={"image": Image})
    dataset = Dataset.create(library / "ds", info)
    dataset.add_records({"records": [Record(id="r1")]})
    dataset.add_data("entities", [Labelled(id=id, record_id="r1") for id in ("e0", "e1")], raise_or_warn="none")
    return library


@pytest.fixture
def client(library: Path, tmp_path: Path) -> TestClient:
    (tmp_path / "models").mkdir()
    statistics_router._registries.clear()
    return TestClient(deploy(Settings(library_dir=str(library), models_dir=str(tmp_path / "models"))))


@pytest.mark.parametrize("fate", ["moved", "deleted", "moved, and another in its place"])
@pytest.mark.parametrize(
    ("request_", "nth"),
    [(name, nth) for name, write in REQUESTS.items() for nth in range(1, write.writes + 1)],
)
def test_a_library_that_goes_as_a_request_writes(
    library: Path,
    tmp_path: Path,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    request_: str,
    nth: int,
    fate: str,
) -> None:
    """Every check was passed, and the table is open. What is answered as written is in the library, or none is."""
    write = REQUESTS[request_]
    moved, copy = tmp_path / "moved", tmp_path / "copy"
    shutil.copytree(library, copy)
    calls = itertools.count(1)

    def losing(function: Callable) -> Callable:
        def write_without_library(*args: object, **options: object) -> object:
            if next(calls) == nth:
                library.rename(moved)
                if fate == "deleted":
                    shutil.rmtree(moved)
                elif fate != "moved":
                    shutil.copytree(copy, library)
            return function(*args, **options)

        return write_without_library

    with monkeypatch.context() as patched:
        for owner, name in MUTATIONS:
            patched.setattr(owner, name, losing(getattr(owner, name)))
        answer = write.ask(client)

    assert next(calls) > nth, "it did not write that often"
    assert not answer.is_success or write.is_done(moved)
    if fate == "moved, and another in its place":
        assert not write.is_done(library)
        if request_ == "a statistic":  # it belongs to no dataset, and its library is gone
            assert (answer.status_code, "the folder of the library" in answer.text) == (503, True), answer.text
        else:
            assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "dataset_replaced"), answer.text
        # Whole: what was lost is another library, which this one owes nothing.
        assert write.ask(client).is_success
        assert write.is_done(library)
        return

    assert not library.exists()
    assert client.get("/health/ready").status_code == 503
    if not answer.is_success:
        assert answer.status_code == 503, answer.text
        assert "the folder of the library" in answer.json()["detail"]
    refused = write.ask(client)
    assert (refused.status_code, "the folder of the library" in refused.json()["detail"]) == (503, True)

    (copy if fate == "deleted" else moved).rename(library)
    assert client.get("/health/ready").status_code == 200
    if fate == "deleted":
        assert not write.is_done(library)
    if not write.is_done(library):
        assert write.ask(client).is_success
    assert write.is_done(library)


@pytest.mark.parametrize("request_", [name for name in REQUESTS if name != "a statistic"])
@pytest.mark.parametrize("deleted", [True, False], ids=["deleted", "moved"])
@pytest.mark.parametrize("of_the_day", [True, False], ids=["of the day before", "as it is"])
def test_a_backup_put_back_as_a_request_writes_is_left_whole(
    library: Path,
    tmp_path: Path,
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    request_: str,
    deleted: bool,
    of_the_day: bool,
) -> None:
    """Of the day before, it lacks the files of the last writes: a table that names them cannot be read."""
    write, dataset = REQUESTS[request_], library / "ds"
    shutil.copytree(dataset, tmp_path / "backup")
    kept = {table: _column(library, table, "id") for table in ("records", "entities")}
    assert client.get(f"{ENTITIES}/e1").is_success
    if of_the_day:
        assert client.post(ENTITIES, json={"id": "of the day", "record_id": "r1", "parent_id": ""}).is_success
        assert client.put("/datasets/ds/records/r1", json={"split": "test"}).is_success

    def late(function: Callable) -> Callable:
        def write_late(*args: object, **options: object) -> object:
            if (tmp_path / "backup").exists():
                dataset.rename(tmp_path / "moved") if not deleted else shutil.rmtree(dataset)
                shutil.copytree(tmp_path / "backup", dataset)
                shutil.rmtree(tmp_path / "backup")
            return function(*args, **options)

        return write_late

    with monkeypatch.context() as patched:
        for owner, name in MUTATIONS:
            patched.setattr(owner, name, late(getattr(owner, name)))
        answer = write.ask(client)

    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "dataset_replaced"), answer.text
    assert {table: _column(library, table, "id") for table in kept} == kept
    assert not write.is_done(library)
    assert write.ask(client).is_success
    assert write.is_done(library)


@pytest.mark.parametrize("request_", [*(name for name in REQUESTS if name != "a statistic"), "a bookmark"])
@pytest.mark.parametrize("replaced", ["ds", "ds/db"], ids=["the dataset", "its database"])
def test_a_backup_put_back_before_a_request_writes_is_left_whole(
    library: Path, tmp_path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch, request_: str, replaced: str
) -> None:
    """The app has checked the dataset for this request, and does not hold its lock yet (API-34)."""
    ask = REQUESTS[request_].ask if request_ in REQUESTS else _bookmark
    shutil.copytree(library / replaced, tmp_path / "backup")
    kept = {path: path.read_bytes() for path in (library / "ds").rglob("*") if path.is_file()}
    assert client.get(f"{ENTITIES}/e1").is_success
    write_lock = Dataset.write_lock

    def late(dataset: Dataset) -> object:
        shutil.rmtree(library / replaced)
        shutil.copytree(tmp_path / "backup", library / replaced)
        return write_lock(dataset)

    with monkeypatch.context() as patched:
        patched.setattr(Dataset, "write_lock", late)
        answer = ask(client)

    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "dataset_replaced"), answer.text
    assert {path: path.read_bytes() for path in (library / "ds").rglob("*") if path.is_file()} == kept
    assert ask(client).is_success


def test_a_bookmark_is_not_kept_when_it_is_answered_that_it_failed(
    library: Path, tmp_path: Path, client: TestClient
) -> None:
    """While the database of the dataset is taken away. Asked for again, it would be removed."""
    before = (library / "ds" / "info.json").read_bytes()
    (library / "ds" / "db").rename(tmp_path / "away")

    assert _bookmark(client).status_code == 404
    assert (library / "ds" / "info.json").read_bytes() == before

    (tmp_path / "away").rename(library / "ds" / "db")
    answers = [_bookmark(client) for _ in range(3)]
    assert [answer.json()["bookmarks"] for answer in answers] == [["TODO"], [], ["TODO"]]
    assert answers[0].json()["num_records"] == 1
    assert client.get("/datasets/ds/info").json()["bookmarks"] == ["TODO"]


@pytest.mark.parametrize("request_", [name for name in REQUESTS if name != "a statistic"])
@pytest.mark.parametrize("backup", [True, False], ids=["a backup in the first", "none"])
def test_a_dataset_that_changed_library_is_written_where_it_is(
    library: Path, tmp_path: Path, client: TestClient, request_: str, backup: bool
) -> None:
    """The library is renamed, another is made, and the dataset goes there. The server had it open before."""
    write, first = REQUESTS[request_], tmp_path / "first"
    assert client.get(f"{ENTITIES}/e1").is_success
    library.rename(first)
    library.mkdir()
    (first / "ds").rename(library / "ds")
    if backup:
        shutil.copytree(library / "ds", first / "ds")

    assert write.ask(client).is_success

    assert write.is_done(library)
    if backup:
        assert not write.is_done(first)


@pytest.mark.parametrize("request_", REQUESTS)
@pytest.mark.parametrize("nth", [0, 1], ids=["before the request", "as it writes"])
def test_a_library_whose_storage_stops_answering_is_lost_too(
    library: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch, request_: str, nth: int
) -> None:
    """A network mount that died: the folder is there, and nothing about it can be read."""
    write = REQUESTS[request_]
    assert client.get(f"{ENTITIES}/e1").is_success

    def dying(*_: object, **__: object) -> object:
        cut(patched, library)
        raise RuntimeError("lance error: Transport endpoint is not connected")

    with monkeypatch.context() as patched:
        if nth:
            for owner, name in MUTATIONS:
                patched.setattr(owner, name, dying)
        else:
            cut(patched, library)
        answer = write.ask(client)
        assert client.get("/health/ready").status_code == 503

    assert (answer.status_code, "the folder of the library" in answer.text) == (503, True), answer.text
    assert client.get("/health/ready").status_code == 200
    assert not write.is_done(library)
    assert write.ask(client).is_success


def _bookmark(client: TestClient) -> Response:
    return client.patch("/datasets/info/ds/bookmark", params={"bookmark": "TODO"})


@pytest.mark.parametrize("request_", [*(name for name in REQUESTS if name != "a statistic"), "a bookmark"])
@pytest.mark.parametrize("opened", [True, False], ids=["opened before", "not opened yet"])
def test_a_library_that_goes_before_the_dataset_is_found_is_the_reason_given(
    library: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch, request_: str, opened: bool
) -> None:
    """The library was there when the request came. A 404 would say that the dataset never was."""
    if opened:
        assert client.get(f"{ENTITIES}/e1").is_success

    def losing(function: Callable) -> Callable:
        def after_the_library(*args: object, **options: object) -> object:
            shutil.rmtree(library, ignore_errors=True)
            return function(*args, **options)

        return after_the_library

    monkeypatch.setattr(Dataset, "is_stale", losing(Dataset.is_stale))
    monkeypatch.setattr(Dataset, "find", losing(Dataset.find))
    monkeypatch.setattr(DatasetInfo, "load_id", losing(DatasetInfo.load_id))

    answer = REQUESTS[request_].ask(client) if request_ in REQUESTS else _bookmark(client)

    assert not library.exists()
    assert (answer.status_code, "the folder of the library" in answer.text) == (503, True), answer.text


def test_a_write_to_a_dataset_that_never_was_is_still_a_404(client: TestClient) -> None:
    answer = client.post("/datasets/none/entities", json={"id": "e2", "record_id": "r1", "parent_id": ""})

    assert answer.status_code == 404


def test_a_library_that_goes_as_it_is_opened_is_not_made_again(
    library: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is gone right after its folder was looked at, before LanceDB opens anything in it."""
    lost = []

    def then_lost(look: Callable) -> Callable:
        def looking(path: object, *args: object, **options: object) -> object:
            found = look(path, *args, **options)
            by = sys._getframe(1).f_globals["__name__"]
            if not lost and by == lance.__name__ and Path(str(path)).is_relative_to(library):
                lost.append(path)
                shutil.rmtree(library)
            return found

        return looking

    with monkeypatch.context() as patched:
        patched.setattr(os, "stat", then_lost(os.stat))
        patched.setattr(os, "open", then_lost(os.open))
        answer = REQUESTS["a statistic"].ask(client)

    assert lost
    assert answer.status_code == 503, answer.text
    assert not library.exists()
    assert client.get("/health/ready").status_code == 503


@pytest.mark.skipif(sys.platform != "linux", reason="a folder is held open on Linux only")
@pytest.mark.parametrize("linked", [False, True], ids=["in the library", "links"])
def test_the_datasets_that_are_visited_and_written_leave_no_file_open(
    tmp_path: Path, library: Path, client: TestClient, linked: bool
) -> None:
    """The app keeps every dataset that it opened."""
    for number in range(100):
        dataset = tmp_path / "far" / str(number) / "ds" if linked else library / f"ds{number}"
        shutil.copytree(library / "ds", dataset)
        if linked:
            (library / f"ds{number}").symlink_to(dataset)
        info = dataset / "info.json"
        info.write_text(json.dumps({**json.loads(info.read_text()), "id": f"ds{number}"}))
    entity = {"id": "e2", "record_id": "r1", "parent_id": ""}
    assert client.post(ENTITIES, json=entity).is_success
    before = len(os.listdir("/proc/self/fd"))

    for number in range(100):
        assert client.get(f"/datasets/ds{number}/stats").is_success
        assert client.post(f"/datasets/ds{number}/entities", json=entity).is_success

    # Not one for each: the pool of threads may open a few of its own.
    assert len(os.listdir("/proc/self/fd")) - before < 20


def test_a_database_restored_between_two_requests_is_the_one_that_answers(
    tmp_path: Path, library: Path, client: TestClient
) -> None:
    def write(name: str) -> None:
        answer = client.post(ENTITIES, json={"id": name, "record_id": "r1", "parent_id": ""})
        assert answer.is_success, answer.text

    def read() -> list[str]:
        answer = client.get(ENTITIES)
        assert answer.status_code == 200, answer.text
        return sorted(entity["id"] for entity in answer.json()["items"])

    db = library / "ds" / "db"
    at_first = read()
    shutil.copytree(db, tmp_path / "backup")
    write("late")
    assert read() == sorted([*at_first, "late"])

    shutil.rmtree(db)
    shutil.copytree(tmp_path / "backup", db)

    assert read() == at_first
    write("later")
    assert read() == sorted([*at_first, "later"])


def test_a_request_that_comes_as_a_backup_is_put_back_makes_no_database(
    tmp_path: Path, library: Path, client: TestClient
) -> None:
    """`rm -r db; cp -r backup db`: an empty folder made in between would take the copy inside it."""
    db = library / "ds" / "db"
    at_first = client.get(ENTITIES).json()
    shutil.copytree(db, tmp_path / "backup")
    shutil.rmtree(db)

    for path in (ENTITIES, "/datasets/ds", "/datasets/ds/info"):
        assert client.get(path).status_code == 404
    assert client.post(ENTITIES, json={"id": "new", "record_id": "r1", "parent_id": ""}).status_code == 404
    assert client.get("/datasets").json() == []
    assert not db.exists()

    shutil.copytree(tmp_path / "backup", db)
    assert client.get(ENTITIES).json() == at_first


def test_the_values_offered_are_those_of_the_database_that_was_restored(
    tmp_path: Path, library: Path, client: TestClient
) -> None:
    """The filters and the statistics list them once for each version of a table, and a backup counts from its own."""

    def write(split: str) -> None:
        assert client.put("/datasets/ds/records/r1", json={"split": split}).is_success
        assert client.put(f"{ENTITIES}/e1", json={"label": split}).is_success

    def offered() -> tuple[list[str], list[str]]:
        columns = client.get("/datasets/ds/filters").json()["columns"]
        attributes = client.get("/datasets/ds/statistics/choices").json()["attributes"]
        return (
            next(column["values"] for column in columns if column["name"] == "split"),
            next(attribute["values"] for attribute in attributes if attribute["field"] == "label"),
        )

    db = library / "ds" / "db"
    shutil.copytree(db, tmp_path / "backup")
    write("lost")
    assert offered() == (["lost"], ["lost"])

    shutil.rmtree(db)
    shutil.copytree(tmp_path / "backup", db)
    write("kept")

    assert offered() == (["kept"], ["kept"])
