# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A library whose storage is lost while a request writes: refused, and never made again (ARCH-63)."""

import itertools
import shutil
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
