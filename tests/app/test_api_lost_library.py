# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A library whose storage is lost while a request writes: refused, and never made again (ARCH-63)."""

from collections.abc import Callable
from pathlib import Path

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

REQUESTS: dict[str, Callable[[TestClient], Response]] = {
    "a statistic": lambda client: client.post(
        "/statistics/definitions",
        json={"choices": {"level": "record", "element": "bbox", "measure": "count"}, "label": "Boxes"},
    ),
    "an entity made": lambda client: client.post(ENTITIES, json={"id": "e2", "record_id": "r1", "parent_id": ""}),
    "an entity changed": lambda client: client.put(f"{ENTITIES}/e1", json={"parent_id": ""}),
    "an entity removed": lambda client: client.delete(f"{ENTITIES}/e1"),
    "a record changed": lambda client: client.put("/datasets/ds/records/r1", json={"split": "val"}),
}


@pytest.fixture
def library(tmp_path: Path) -> Path:
    library = tmp_path / "library"
    info = DatasetInfo(id="ds", name="ds", record=Record, entity=Entity, bbox=BBox, views={"image": Image})
    dataset = Dataset.create(library / "ds", info)
    dataset.add_records({"records": [Record(id="r1")]})
    dataset.add_data("entities", [Entity(id="e1", record_id="r1")], raise_or_warn="none")
    return library


@pytest.fixture
def client(library: Path, tmp_path: Path) -> TestClient:
    (tmp_path / "models").mkdir()
    statistics_router._registries.clear()
    return TestClient(deploy(Settings(library_dir=str(library), models_dir=str(tmp_path / "models"))))


@pytest.mark.parametrize("ask", REQUESTS.values(), ids=REQUESTS)
def test_a_write_that_loses_the_library_is_refused(
    library: Path, tmp_path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch, ask: Callable
) -> None:
    """Lost at the last instant: every check was passed, and the table is open."""
    lost = tmp_path / "lost"

    def losing(write: Callable) -> Callable:
        def write_without_library(*args: object, **options: object) -> object:
            if not lost.exists():
                library.rename(lost)
            return write(*args, **options)

        return write_without_library

    with monkeypatch.context() as patched:
        for owner, name in MUTATIONS:
            patched.setattr(owner, name, losing(getattr(owner, name)))
        answer = ask(client)

    assert lost.exists(), "nothing was written"
    assert answer.status_code == 503, answer.text
    assert "the folder of the library" in answer.json()["detail"]
    assert not library.exists()
    assert client.get("/health/ready").status_code == 503

    lost.rename(library)
    # What was refused is not there, and the same request is answered now.
    assert client.get("/health/ready").status_code == 200
    assert ask(client).is_success
