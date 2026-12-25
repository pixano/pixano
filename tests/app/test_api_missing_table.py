# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The API facing a dataset without a table that every dataset has from its creation (DATA-54).

No request makes one: it says that there is none, and leaves the dataset as it was.
"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pixano.api.settings import Settings
from pixano.datasets.dataset import DatasetInfo
from pixano.datasets.io.testing import create_dataset, open_dataset
from pixano.features import BBox, Entity, Image, Record
from tests.fixtures.datasets.older import drop_tables
from tests.fixtures.deployment import deploy


MASKS = "/datasets/ds/masks"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", MASKS),
        ("GET", f"{MASKS}/m1"),
        ("POST", MASKS),
        ("PUT", f"{MASKS}/m1"),
        ("DELETE", f"{MASKS}/m1"),
    ],
)
def test_no_request_makes_the_table(tmp_path: Path, method: str, path: str) -> None:
    folder = tmp_path / "library" / "ds"
    info = DatasetInfo(id="ds", name="ds", record=Record, entity=Entity, bbox=BBox, views={"image": Image})
    before = drop_tables(create_dataset(folder, info), "mask")
    tables = before._db_connection.list_tables().tables
    client = TestClient(deploy(Settings(data_dir=tmp_path)))
    mask = {"id": "m1", "record_id": "r1", "view_id": "v1", "entity_id": "e1", "size": [1, 1], "counts": "01"}

    answer = client.request(method, path, json=mask if method in ("POST", "PUT") else None)

    assert answer.status_code == 404, answer.text
    assert client.get("/datasets/ds/bboxes").json()["items"] == []
    after = open_dataset(folder)
    assert after.description.revision == before.description.revision
    assert after._db_connection.list_tables().tables == tables
