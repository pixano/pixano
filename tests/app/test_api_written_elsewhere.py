# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A running API answers with the rows that another process wrote: a command, a worker, another replica (ARCH-20)."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pixano.api.settings import Settings
from pixano.datasets import Dataset
from pixano.datasets.io import ImportEngine, ImportSpec, import_dataset
from pixano.db import Catalogue, DatabaseUnreachableError
from pixano.db.catalogue import _RowsOfDataset
from pixano.schemas import Record
from tests.datasets.io._toy_importer import ToyImporter
from tests.fixtures.deployment import catalogue_of, deploy


@contextmanager
def _in_another_process() -> Iterator[None]:
    """What the block changes reaches the app through the production database only."""
    hooks, Dataset._cache_invalidation_hooks = Dataset._cache_invalidation_hooks, []
    try:
        yield
    finally:
        Dataset._cache_invalidation_hooks = hooks


def _import(catalogue: Catalogue, records: int, mode: str, namespace: str = "toy", job_id: str = "") -> str:
    spec = {"dataset": {"name": "pets", "workspace": "image"}, "format": "toy", "mode": mode}
    result = import_dataset(
        "unused-source",
        catalogue.library_dir.parent,
        ImportSpec.model_validate({**spec, "ids": {"namespace": namespace}}),
        importer=ToyImporter(num_records=records),
        engine=ImportEngine(catalogue.library_dir.parent, catalogue),
        job_id=job_id or None,
    )
    return result.dataset_id


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    (tmp_path / "models").mkdir()
    (tmp_path / "library").mkdir()
    return TestClient(deploy(Settings(data_dir=str(tmp_path), models_dir=str(tmp_path / "models"))))


@pytest.fixture
def catalogue(client: TestClient, tmp_path: Path) -> Catalogue:
    return catalogue_of(tmp_path)


def _counts(client: TestClient, dataset_id: str) -> list[int]:
    """How many records each route tells of."""
    info = client.get(f"/datasets/{dataset_id}/info").json()
    records = client.get(f"/datasets/{dataset_id}/records").json()
    explored = client.post(f"/datasets/{dataset_id}/records/query", json={}).json()
    stats = client.get(f"/datasets/{dataset_id}/stats").json()
    return [
        info["num_records"],
        records["total"],
        len(records["items"]),
        explored.get("total", records["total"]),
        next(iter(stats["records"].values())) if "records" in stats else records["total"],
    ]


def test_an_import_and_its_rollback(client: TestClient, catalogue: Catalogue) -> None:
    """Neither changes the description: the dataset has the same tables, and its media are kept alike."""
    dataset_id = _import(catalogue, 3, "create")
    assert _counts(client, dataset_id) == [3] * 5

    with _in_another_process():
        _import(catalogue, 2, "add", namespace="more", job_id="job")
    assert _counts(client, dataset_id) == [5] * 5

    with _in_another_process():
        ImportEngine(catalogue.library_dir.parent, catalogue).rollback(catalogue.open(dataset_id), "job")
    assert _counts(client, dataset_id) == [3] * 5


def _add(dataset: Dataset) -> None:
    dataset.add_data("records", [Record(id="new", split="val")])


def _change(dataset: Dataset) -> None:
    dataset.update_data("records", [Record(id=dataset.get_all_ids("records")[0], split="val")])


@pytest.mark.parametrize(("write", "found"), [(_add, 1), (_change, 1)])
def test_a_row_that_is_added_or_changed(
    client: TestClient, catalogue: Catalogue, write: Callable[[Dataset], None], found: int
) -> None:
    dataset_id = _import(catalogue, 3, "create")
    of_val = f"/datasets/{dataset_id}/records?where=split = 'val'"
    assert client.get(of_val).json()["total"] == 0

    with _in_another_process():
        write(catalogue.open(dataset_id))

    assert client.get(of_val).json()["total"] == found


@pytest.fixture
def untold(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """From now on, the production database is lost each time that a write ends."""

    def lose(*_: object) -> int:
        raise DatabaseUnreachableError("the database does not answer")

    return lambda: monkeypatch.setattr(_RowsOfDataset, "update", lose)


def test_a_change_of_the_description_is_one_transaction(
    client: TestClient, catalogue: Catalogue, untold: Callable[[], None]
) -> None:
    """Nothing comes after the commit, whose failure would say of a change that was made that it was not (DATA-33)."""
    dataset_id = _import(catalogue, 3, "create")
    dataset = catalogue.open(dataset_id)
    for model in ("clip", "siglip"):
        dataset.ensure_record_embedding_space(model, "", dim=2)
    other = dataset.record_embedding_space("siglip")["id"]
    untold()

    answer = client.put(f"/datasets/{dataset_id}/embedding-spaces/default", json={"space_id": other})

    assert answer.status_code == 200, answer.text
    assert catalogue.open(dataset_id).record_embedding_space()["id"] == other


def test_a_write_that_the_catalogue_was_not_told_of_is_no_success(
    client: TestClient, catalogue: Catalogue, untold: Callable[[], None]
) -> None:
    """The others would go on without the rows: whoever wrote them is to try again."""
    dataset_id = _import(catalogue, 3, "create")
    record = client.get(f"/datasets/{dataset_id}/records").json()["items"][0]["id"]
    untold()

    answer = client.put(f"/datasets/{dataset_id}/records/{record}", json={"split": "val"})

    assert answer.status_code == 503, answer.text
