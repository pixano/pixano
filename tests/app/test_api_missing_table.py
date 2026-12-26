# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The API facing a dataset without a table that every dataset has from its creation (DATA-54).

No request makes one: it says that there is none, and leaves the dataset as it was. So does one for a table that
the dataset still declares, and whose files are gone.
"""

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pixano.api.settings import Settings
from pixano.datasets.dataset import Dataset, DatasetInfo
from pixano.datasets.io.testing import create_dataset, open_dataset
from pixano.features import BBox, Entity, Image, Record, SequenceFrame
from tests.fixtures.datasets.older import drop_tables
from tests.fixtures.deployment import deploy


MASKS = "/datasets/ds/masks"
INFO = DatasetInfo(id="ds", name="ds", record=Record, entity=Entity, bbox=BBox, views={"image": Image})
MASK = {"id": "m1", "record_id": "r1", "view_id": "v1", "entity_id": "e1", "size": [1, 1], "counts": "01"}


@pytest.mark.parametrize("missing", ["the table", "its files", "its files, once it was read"])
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
def test_no_request_makes_the_table(tmp_path: Path, method: str, path: str, missing: str) -> None:
    folder = tmp_path / "library" / "ds"
    before = create_dataset(folder, INFO)
    if missing == "the table":
        before = drop_tables(before, "mask")
    client = TestClient(deploy(Settings(data_dir=tmp_path)))
    if missing == "its files, once it was read":
        assert client.get(MASKS).status_code == 200
    if missing != "the table":
        shutil.rmtree(folder / Dataset._DB_PATH / "masks.lance")
    tables = before._db_connection.list_tables().tables

    answer = client.request(method, path, json=MASK if method in ("POST", "PUT") else None)

    assert answer.status_code == 404, answer.text
    assert answer.json() == {"detail": "No table found for resource 'masks'."}
    assert client.get("/datasets/ds/bboxes").json()["items"] == []
    after = open_dataset(folder)
    assert after.description.revision == before.description.revision
    assert after._db_connection.list_tables().tables == tables


@pytest.mark.parametrize(
    ("table", "path", "status"),
    [
        ("images", "/datasets/ds/images", 404),
        ("images", "/datasets/ds/images/v1", 404),
        ("images", "/datasets/ds/images/v1/blob", 404),
        ("images", "/datasets/ds/records/r1/images", 404),
        ("sequence_frames", "/datasets/ds/sframes", 404),
        ("sequence_frames", "/datasets/ds/records/r1/sframes/batch", 400),
        ("records", "/datasets/ds/records", 404),
    ],
)
def test_another_route_says_which_table_is_missing(tmp_path: Path, table: str, path: str, status: int) -> None:
    """API-21, and API-52 for a batch of frames. The files are for the log: an answer names none (API-100)."""
    folder = tmp_path / "library" / "ds"
    views = {"image": Image, "video": SequenceFrame}
    create_dataset(folder, DatasetInfo(id="ds", name="ds", record=Record, views=views))
    shutil.rmtree(folder / Dataset._DB_PATH / f"{table}.lance")
    client = TestClient(deploy(Settings(data_dir=tmp_path)))

    answer = client.get(path)

    assert answer.status_code == status, answer.text
    assert table in answer.json()["detail"]
    assert str(tmp_path) not in answer.text and ".lance" not in answer.text
