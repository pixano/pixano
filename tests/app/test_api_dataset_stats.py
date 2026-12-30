# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The row counts of a dataset (`GET /datasets/{id}/stats`): a table that holds no row counts as absent (API-13)."""

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pixano.api.settings import Settings, get_settings
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io.testing import create_dataset
from pixano.schemas import BBox, Entity, Image, Record, SchemaGroup
from pixano.schemas.table_names import FAMILIES_OF_EVERY_DATASET
from tests.fixtures.deployment import deploy


ROUTE = "/datasets/counted"


@pytest.fixture
def dataset(tmp_path: Path) -> Dataset:
    """A dataset as an import of boxes makes it, before its first row."""
    info = DatasetInfo(id="counted", name="counted", record=Record, entity=Entity, bbox=BBox, views={"image": Image})
    return create_dataset(tmp_path / "library" / "counted", info)


@pytest.fixture
def client(dataset: Dataset, tmp_path: Path) -> TestClient:
    settings = Settings(library_dir=str(dataset.path.parent), models_dir=str(tmp_path / "models"))
    app = deploy(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app)


def _fill(dataset: Dataset) -> None:
    """An image with a box."""
    dataset.add_records(
        {
            "records": Record(id="r1"),
            "images": Image(id="v1", record_id="r1", logical_name="image", uri="1.jpg", width=8, height=8),
            "entities": Entity(id="e1", record_id="r1"),
            "bboxes": BBox(
                id="b1", record_id="r1", entity_id="e1", coords=[0, 0, 1, 1], format="xywh", is_normalized=True
            ),
        }
    )


def test_a_dataset_without_a_row_counts_nothing(client: TestClient) -> None:
    assert client.get(f"{ROUTE}/stats").json() == {}


def test_its_description_still_lists_every_table(client: TestClient) -> None:
    """The interfaces build their schema of the dataset from it (API-12)."""
    described = {
        family.table_name for family in FAMILIES_OF_EVERY_DATASET if family.schema_group is not SchemaGroup.STATISTICS
    }

    assert client.get(ROUTE).json()["tables"].keys() == {"records", "images", *described}


def test_the_tables_that_hold_rows_are_counted_and_no_other(dataset: Dataset, client: TestClient) -> None:
    _fill(dataset)

    assert client.get(f"{ROUTE}/stats").json() == {
        "views": {"images": 1},
        "entities": {"entities": 1},
        "annotations": {"bboxes": 1},
    }


def test_what_another_process_writes_after_the_counts_is_served(dataset: Dataset, client: TestClient) -> None:
    """The library page counts every table, and the first row of one changes no file that the app watches."""
    client.get(f"{ROUTE}/stats")

    _fill(dataset)

    assert client.get(f"{ROUTE}/stats").json()["annotations"] == {"bboxes": 1}
    assert client.get(f"{ROUTE}/bboxes").json()["total"] == 1


def test_a_table_that_cannot_be_counted_counts_zero(dataset: Dataset, client: TestClient) -> None:
    """It hides no other table, and does not read as an empty one."""
    _fill(dataset)
    shutil.rmtree(dataset.path / Dataset._DB_PATH / "masks.lance")

    assert client.get(f"{ROUTE}/stats").json()["annotations"] == {"bboxes": 1, "masks": 0}
