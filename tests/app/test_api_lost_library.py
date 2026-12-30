# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A library whose storage is lost, or a dataset that is gone: refused, and never made again (ARCH-63)."""

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import lancedb
import pytest
from fastapi.testclient import TestClient
from httpx import Response
from lancedb.db import LanceDBConnection
from lancedb.merge import LanceMergeInsertBuilder
from lancedb.table import LanceTable
from sqlalchemy import delete, update

from pixano.api.routers import statistics as statistics_router
from pixano.api.settings import Settings
from pixano.datasets.dataset import Dataset, DatasetInfo
from pixano.datasets.io.testing import create_dataset, open_dataset
from pixano.db import Catalogue
from pixano.db.tables import DatasetRow, IncarnationRow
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
    """A request that writes, with what it leaves in the library."""

    ask: Callable[[TestClient], Response]
    is_done: Callable[[Path], bool]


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
    ),
    "an entity made": _Write(
        lambda client: client.post(ENTITIES, json={"id": "e2", "record_id": "r1", "parent_id": ""}),
        lambda library: "e2" in _column(library, "entities", "id"),
    ),
    "an entity changed": _Write(
        lambda client: client.put(f"{ENTITIES}/e1", json={"parent_id": "e0"}),
        lambda library: "e0" in _column(library, "entities", "parent_id"),
    ),
    "an entity removed": _Write(
        lambda client: client.delete(f"{ENTITIES}/e1"),
        lambda library: "e1" not in _column(library, "entities", "id"),
    ),
    "a record changed": _Write(
        lambda client: client.put("/datasets/ds/records/r1", json={"split": "val"}),
        lambda library: _column(library, "records", "split") == ["val"],
    ),
}


def _info(id: str) -> DatasetInfo:
    return DatasetInfo(id=id, name=id, record=Record, entity=Labelled, bbox=BBox, views={"image": Image})


@pytest.fixture
def library(tmp_path: Path) -> Path:
    library = tmp_path / "library"
    dataset = create_dataset(library / "ds", _info("ds"))
    dataset.add_records({"records": [Record(id="r1")]})
    dataset.add_data("entities", [Labelled(id=id, record_id="r1") for id in ("e0", "e1")], raise_or_warn="none")
    return library


@pytest.fixture
def client(library: Path, tmp_path: Path) -> TestClient:
    (tmp_path / "models").mkdir()
    statistics_router._registries.clear()
    return TestClient(deploy(Settings(library_dir=str(library), models_dir=str(tmp_path / "models"))))


@pytest.mark.parametrize("request_", REQUESTS)
@pytest.mark.parametrize("opened", [True, False], ids=["opened before", "not opened yet"])
def test_a_library_that_is_missing_refuses_a_write_and_is_not_made_again(
    library: Path, tmp_path: Path, client: TestClient, request_: str, opened: bool
) -> None:
    write, lost = REQUESTS[request_], tmp_path / "lost"
    if opened:
        assert client.get(f"{ENTITIES}/e1").is_success
    library.rename(lost)

    refused = write.ask(client)

    assert (refused.status_code, "the folder of the library" in refused.text) == (503, True), refused.text
    assert not library.exists()
    assert client.get("/health/ready").status_code == 503

    lost.rename(library)
    assert client.get("/health/ready").status_code == 200
    assert write.ask(client).is_success
    assert write.is_done(library)


@pytest.mark.parametrize("lost", ["library", "library/ds"], ids=["the library", "the dataset"])
@pytest.mark.parametrize("opened", [True, False], ids=["opened before", "not opened yet"])
def test_a_read_says_what_is_missing_and_makes_nothing(
    tmp_path: Path, library: Path, client: TestClient, lost: str, opened: bool
) -> None:
    if opened:
        assert client.get(ENTITIES).is_success
    shutil.rmtree(tmp_path / lost)

    answers = [client.get(path) for path in (ENTITIES, f"{ENTITIES}/e1", "/datasets/ds/records")]

    said = "the folder of the library" if lost == "library" else "the files of the dataset 'ds' are missing"
    assert [(answer.status_code, said in answer.text) for answer in answers] == [(503, True)] * 3, answers[0].text
    assert not (tmp_path / lost).exists()


def _replace(client: TestClient, library: Path) -> Path:
    """Give the dataset another incarnation, in a folder of its own, as something else would. Return the folder."""
    other = library / "other"
    shutil.copytree(library / "ds", other)
    catalogue = Catalogue(client.app.state.database, library)
    old = catalogue.open("ds")
    now = datetime.now(timezone.utc).isoformat()
    new = Dataset.open_draft(other, old.info.model_copy(update={"creation_date": now}))
    with catalogue.adding(new, other.name, replacing=old.incarnation):
        pass
    return other


def _files(folder: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.mark.parametrize("request_", [name for name in REQUESTS if name != "a statistic"])
@pytest.mark.parametrize("deleted", [True, False], ids=["deleted", "replaced"])
def test_a_dataset_that_is_replaced_before_a_request_writes_gets_nothing_of_it(
    library: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch, request_: str, deleted: bool
) -> None:
    """The app has found the dataset for this request, and does not hold its lock yet (API-34)."""
    write, write_lock = REQUESTS[request_], Dataset.write_lock
    before = _files(library / "ds")

    def late(dataset: Dataset) -> object:
        if deleted:
            with client.app.state.database.write() as connection:
                connection.execute(delete(DatasetRow))
        else:
            _replace(client, library)
        return write_lock(dataset)

    with monkeypatch.context() as patched:
        patched.setattr(Dataset, "write_lock", late)
        answer = write.ask(client)

    assert (answer.status_code, answer.json()["detail"]["code"]) == (409, "dataset_replaced"), answer.text
    assert _files(library / "ds") == before
    again = write.ask(client)
    if deleted:
        assert again.status_code == 404
    else:
        assert again.is_success, again.text
        assert _files(library / "ds") == before


def test_a_dataset_that_was_replaced_is_read_as_it_now_is(library: Path, client: TestClient) -> None:
    assert len(client.get(ENTITIES).json()["items"]) == 2
    open_dataset(_replace(client, library)).delete_data("entities", ["e1"])

    assert [entity["id"] for entity in client.get(ENTITIES).json()["items"]] == ["e0"]


def test_a_folder_that_the_catalogue_does_not_name_is_no_dataset(library: Path, client: TestClient) -> None:
    """Whatever is in it (DATA-32)."""
    shutil.copytree(library / "ds", library / "stray")

    assert [dataset["id"] for dataset in client.get("/datasets").json()] == ["ds"]
    assert client.get("/datasets/stray").status_code == 404
    entity = {"id": "e2", "record_id": "r1", "parent_id": ""}
    assert client.post("/datasets/stray/entities", json=entity).status_code == 404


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


@pytest.mark.parametrize("request_", [name for name in REQUESTS if name != "a statistic"])
@pytest.mark.parametrize("opened", [True, False], ids=["opened before", "not opened yet"])
def test_a_library_that_goes_before_the_dataset_is_opened_is_the_reason_given(
    library: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch, request_: str, opened: bool
) -> None:
    """The library was there when the request came. A 404 would say that the dataset never was."""
    if opened:
        assert client.get(f"{ENTITIES}/e1").is_success
    find = Catalogue.find

    def losing(catalogue: Catalogue, dataset_id: str) -> object:
        shutil.rmtree(library, ignore_errors=True)
        return find(catalogue, dataset_id)

    monkeypatch.setattr(Catalogue, "find", losing)

    answer = REQUESTS[request_].ask(client)

    assert not library.exists()
    assert (answer.status_code, "the folder of the library" in answer.text) == (503, True), answer.text


@pytest.mark.parametrize("request_", [name for name in REQUESTS if name != "a statistic"])
def test_a_dataset_whose_files_alone_are_lost_is_said_to_be(library: Path, client: TestClient, request_: str) -> None:
    """The library is there, on another storage than the one that the database describes. No path is said."""
    shutil.rmtree(library / "ds")

    answer = REQUESTS[request_].ask(client)

    assert answer.status_code == 503, answer.text
    assert "the files of the dataset 'ds' are missing" in answer.text and str(library) not in answer.text
    assert not (library / "ds").exists()


def test_the_library_is_listed_and_bookmarked_without_its_folder(library: Path, client: TestClient) -> None:
    """What the library shows is in the production database alone."""
    shown = client.get("/datasets").json()
    shutil.rmtree(library)

    assert client.get("/datasets").json() == shown
    assert client.get("/datasets/ds/info").json() == shown[0]
    assert _bookmark(client).json() == {**shown[0], "bookmarks": ["TODO"]}
    assert not library.exists()


def test_a_write_to_a_dataset_that_never_was_is_still_a_404(client: TestClient) -> None:
    answer = client.post("/datasets/none/entities", json={"id": "e2", "record_id": "r1", "parent_id": ""})

    assert answer.status_code == 404
