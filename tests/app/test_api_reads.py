# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What every route that reads a dataset has in common: it writes nothing, and names no folder of the server.

DATA-42, ARCH-15, API-100.
"""

import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import select

from pixano.api.settings import Settings
from pixano.datasets import DatasetInfo
from pixano.datasets.io.testing import catalogue_of, create_dataset
from pixano.db.tables import Base
from pixano.schemas import BBox, Entity, Image, Record
from tests.fixtures.deployment import deploy


#: What the routes name in their paths. Any other parameter gets an ID that the dataset does not hold.
NAMED = {"dataset_id": "ds", "record_id": "r1", "view_id": "i1", "image_id": "i1", "entity_id": "e1", "id": "ds"}


@pytest.fixture
def library(tmp_path: Path) -> Path:
    library = tmp_path / "library"
    info = DatasetInfo(id="ds", name="pets", record=Record, entity=Entity, bbox=BBox, views={"image": Image})
    dataset = create_dataset(library / "ds", info)
    dataset.add_records(
        {
            "records": [Record(id="r1"), Record(id="r2")],
            "images": [Image(id="i1", record_id="r1", logical_name="image", uri="a.jpg", width=8, height=8)],
            "entities": [Entity(id="e1", record_id="r1")],
        }
    )
    dataset.create_record_embedding_table(dim=2, model_id="clip")
    dataset.add_record_embeddings([{"record_id": "r1", "view_id": "i1", "vector": [0.0, 1.0]}])
    return library


@pytest.fixture
def app(library: Path) -> FastAPI:
    return deploy(Settings(data_dir=library.parent))


def _reads(app: FastAPI) -> list[str]:
    """The path of every GET route that names a dataset, or lists them."""
    paths = {route.path for route in app.routes if isinstance(route, APIRoute) and "GET" in route.methods}
    of_datasets = sorted(path for path in paths if path.startswith("/datasets"))
    return [re.sub(r"\{(\w+)(:\w+)?\}", lambda name: NAMED.get(name[1], "none"), path) for path in of_datasets]


def _held(library: Path) -> dict[str, Any]:
    """The files of the library, and the rows that describe its datasets."""
    files: dict[str, Any] = {str(path): path.read_bytes() for path in library.rglob("*") if path.is_file()}
    with catalogue_of(library)._database.read() as connection:
        for table in Base.metadata.sorted_tables:
            files[table.name] = connection.execute(select(table)).all()
    return files


def test_no_read_writes_in_the_library_nor_in_the_database(library: Path, app: FastAPI) -> None:
    client = TestClient(app)
    before = _held(library)
    paths = _reads(app)

    answers = {path: client.get(path).status_code for path in paths}

    assert {path: code for path, code in answers.items() if code >= 500} == {}
    assert len([code for code in answers.values() if code == 200]) > 20
    after = _held(library)
    assert {name for name in before.keys() | after.keys() if before.get(name) != after.get(name)} == set()


@pytest.mark.parametrize("lost", ["nothing", "a table", "the rows of the tables", "the dataset", "the library"])
def test_no_answer_names_a_folder_of_the_server(library: Path, app: FastAPI, lost: str) -> None:
    client = TestClient(app, raise_server_exceptions=False)
    folders = {
        "nothing": [],
        "a table": [library / "ds" / "db" / "entities.lance"],
        "the rows of the tables": list(library.glob("ds/db/*.lance/data")),
        "the dataset": [library / "ds"],
        "the library": [library],
    }
    for folder in folders[lost]:
        shutil.rmtree(folder)

    answers = {path: client.get(path) for path in _reads(app)}
    for table in ("records", "entities", "bboxes"):
        answers[f"{table}, filtered"] = client.get(f"/datasets/ds/{table}", params={"where": "id = 'r1'"})
    body = {"similar_to": "r1", "k": 1}
    answers["a search"] = client.post("/datasets/ds/records/search", json=body)

    if lost == "nothing":
        assert answers["a search"].status_code == answers["records, filtered"].status_code == 200
    named = {path: answer.text for path, answer in answers.items() if str(library.parent) in answer.text}
    assert named == {}


def test_a_dataset_is_described_without_its_place(client_answer: dict[str, Any]) -> None:
    assert client_answer.keys() == {"id", "tables", "feature_values", "info"}
    assert "records" in client_answer["tables"]
    assert not [name for name in client_answer["tables"] if name.startswith("embeddings")]


@pytest.fixture
def client_answer(app: FastAPI) -> dict[str, Any]:
    return TestClient(app).get("/datasets/ds").json()
