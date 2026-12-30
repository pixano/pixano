# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import tempfile
from functools import lru_cache
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pixano.api.settings import Settings, get_settings
from pixano.datasets import DatasetInfo
from pixano.datasets.io.testing import create_dataset, open_dataset
from pixano.datasets.locking import dataset_mutation_lock
from pixano.schemas import Classification, Entity, Image, Record, Relation
from tests.fixtures.deployment import deploy


DATASET_ID = "classified_ds"


@pytest.fixture()
def client_with_classification_dataset() -> TestClient:
    library_dir = Path(tempfile.mkdtemp())
    info = DatasetInfo(
        id=DATASET_ID,
        name=DATASET_ID,
        record=Record,
        entity=Entity,
        classification=Classification,
        relation=Relation,
        views={"image": Image},
    )
    dataset = create_dataset(library_dir / DATASET_ID, info)
    dataset.merge_records(
        {"records": Record(id="rec1"), "entities": Entity(id="ent1", record_id="rec1")},
        check_integrity="none",
    )

    settings = Settings(library_dir=str(library_dir), models_dir=str(library_dir))

    @lru_cache
    def get_settings_override():
        return settings

    app = deploy(settings)
    app.dependency_overrides[get_settings] = get_settings_override
    return TestClient(app)


def _crud_cycle(client: TestClient, path: str, create_payload: dict, update_payload: dict) -> None:
    base = f"/datasets/{DATASET_ID}/{path}"
    row_id = create_payload["id"]

    created = client.post(base, json=create_payload)
    assert created.status_code == 201, created.text

    fetched = client.get(f"{base}/{row_id}")
    assert fetched.status_code == 200, fetched.text
    for key, value in create_payload.items():
        if not isinstance(value, dict):
            assert fetched.json()[key] == value

    listed = client.get(base)
    assert listed.status_code == 200
    assert listed.json()["total"] == 1

    updated = client.put(f"{base}/{row_id}", json=update_payload)
    assert updated.status_code == 200, updated.text
    for key, value in update_payload.items():
        if not isinstance(value, dict):
            assert updated.json()[key] == value

    deleted = client.delete(f"{base}/{row_id}")
    assert deleted.status_code == 204
    assert client.get(f"{base}/{row_id}").status_code == 404


class TestNewResourceRouters:
    def test_repeated_post_with_same_id_and_normalized_payload_returns_existing(
        self, client_with_classification_dataset
    ):
        client = client_with_classification_dataset
        url = f"/datasets/{DATASET_ID}/classifications"
        payload = {"id": "retry-id", "record_id": "rec1", "entity_id": "ent1", "labels": ["car"], "confidences": [1]}
        first = client.post(url, json=payload)
        assert first.status_code == 201, first.text
        retried = client.post(url, json={**payload, "confidences": [1.0]})
        assert retried.status_code == 201, retried.text
        assert retried.json() == first.json()
        assert client.get(url).json()["total"] == 1

        conflicting = client.post(url, json={**payload, "labels": ["truck"]})
        assert conflicting.status_code == 409
        assert conflicting.json()["detail"]["code"] == "id_conflict"
        assert client.get(f"{url}/retry-id").json()["labels"] == ["car"]

    def test_writer_contention_returns_structured_409(self, client_with_classification_dataset):
        client = client_with_classification_dataset
        settings = client.app.dependency_overrides[get_settings]()
        path = settings.library_dir / DATASET_ID
        with dataset_mutation_lock(path):
            response = client.post(
                f"/datasets/{DATASET_ID}/entities",
                json={"id": "blocked", "record_id": "rec1"},
            )
        assert response.status_code == 409, response.text
        assert response.json()["detail"]["code"] == "dataset_busy"
        assert open_dataset(path).get_data("entities", ids="blocked") is None

    def test_classifications_crud(self, client_with_classification_dataset: TestClient):
        _crud_cycle(
            client_with_classification_dataset,
            "classifications",
            {
                "id": "cls1",
                "record_id": "rec1",
                "entity_id": "ent1",
                "labels": ["car"],
                "confidences": [0.9],
            },
            {"labels": ["truck"], "confidences": [0.7]},
        )

    def test_relations_crud(self, client_with_classification_dataset: TestClient):
        _crud_cycle(
            client_with_classification_dataset,
            "relations",
            {
                "id": "rel1",
                "record_id": "rec1",
                "entity_id": "ent1",
                "predicate": "left_of",
            },
            {"predicate": "right_of"},
        )

    def test_dataset_info_includes_new_slots(self, client_with_classification_dataset: TestClient):
        response = client_with_classification_dataset.get(f"/datasets/{DATASET_ID}/info")
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["classification"] == {"base": "Classification", "fields": {}}
        assert payload["relation"] == {"base": "Relation", "fields": {}}
