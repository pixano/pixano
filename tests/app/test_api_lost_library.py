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


ENTITIES = "/datasets/ds/entities"

#: Every way in which LanceDB writes.
MUTATIONS = [
    *((LanceTable, name) for name in ("add", "delete", "update", "add_columns", "alter_columns", "merge_insert")),
    (LanceMergeInsertBuilder, "execute"),
    (LanceDBConnection, "create_table"),
]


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
    info = DatasetInfo(id="ds", name="ds", record=Record, entity=Entity, bbox=BBox, views={"image": Image})
    dataset = Dataset.create(library / "ds", info)
    dataset.add_records({"records": [Record(id="r1")]})
    dataset.add_data("entities", [Entity(id=id, record_id="r1") for id in ("e0", "e1")], raise_or_warn="none")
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
def test_the_datasets_that_are_visited_leave_no_file_open(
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
    assert client.get("/datasets/ds/stats").is_success
    before = len(os.listdir("/proc/self/fd"))

    for number in range(100):
        assert client.get(f"/datasets/ds{number}/stats").is_success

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
