# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The library as the API shows it: from the production database alone (API-1, API-10, API-15, IO-147)."""

import base64
import io
import time
from pathlib import Path

import PIL.Image
import pytest
import yaml
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import event, update

from pixano.api.settings import Settings
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io.testing import create_dataset, open_dataset
from pixano.datasets.locking import dataset_mutation_lock
from pixano.db.tables import IncarnationRow
from pixano.schemas import Image, Record
from tests.fixtures.deployment import deploy


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """Two datasets whose names differ by one character, and one image in the first."""
    library = tmp_path / "data" / "library"
    library.mkdir(parents=True)
    for id, name in (("ds1", "my-pets"), ("ds2", "my_pets")):
        dataset = create_dataset(library / id, DatasetInfo(id=id, name=name, record=Record, views={"image": Image}))
        dataset.add_data("records", [Record(id="r1")])
    encoded = io.BytesIO()
    PIL.Image.new("RGB", (40, 20), "red").save(encoded, "JPEG")
    image = Image(id="i1", record_id="r1", logical_name="image", width=40, height=20, format="JPEG")
    image.raw_bytes = encoded.getvalue()
    open_dataset(library / "ds1").add_data("images", [image])
    return library


@pytest.fixture
def client(library: Path) -> TestClient:
    return TestClient(deploy(Settings(data_dir=str(library.parent))))


def _files(folder: Path) -> dict[str, int]:
    return {str(path): path.stat().st_mtime_ns for path in folder.rglob("*")}


# ----------------------------------------------------------------------
# Listing
# ----------------------------------------------------------------------


def test_the_library_is_listed_by_one_query_without_opening_a_dataset(
    library: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _files(library)
    queries: list[str] = []
    event.listen(client.app.state.database.engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
    monkeypatch.setattr(Dataset, "__init__", lambda *args, **options: pytest.fail("a dataset was opened"))

    listed = client.get("/datasets").json()

    assert [(info["id"], info["name"], info["num_records"]) for info in listed] == [
        ("ds1", "my-pets", 1),
        ("ds2", "my_pets", 1),
    ]
    assert len([query for query in queries if "datasets" in query]) == 1, queries
    assert _files(library) == before


def test_the_preview_of_a_dataset_comes_with_it(client: TestClient) -> None:
    with_image, without = client.get("/datasets").json()

    kind, encoded = with_image["preview"].split(",")
    assert kind == "data:image/jpeg;base64"
    assert PIL.Image.open(io.BytesIO(base64.b64decode(encoded))).format == "JPEG"
    assert without["preview"] == ""


def test_a_description_that_cannot_be_read_hides_no_other_dataset(client: TestClient) -> None:
    unreadable = {"record": {"base": "NoSuchSchema"}}
    with client.app.state.database.write() as connection:
        connection.execute(
            update(IncarnationRow).where(IncarnationRow.dataset_id == "ds1").values(description=unreadable)
        )

    assert [info["id"] for info in client.get("/datasets").json()] == ["ds2"]


def test_the_image_of_a_record_that_is_deleted_leaves_the_library(client: TestClient) -> None:
    assert client.get("/datasets/ds1/info").json()["preview"]

    assert client.delete("/datasets/ds1/records/r1").status_code == 204

    shown = client.get("/datasets/ds1/info").json()
    assert (shown["num_records"], shown["preview"]) == (0, "")


# ----------------------------------------------------------------------
# Bookmarks
# ----------------------------------------------------------------------


def _bookmark(client: TestClient, bookmark: str, dataset: str = "ds1") -> Response:
    return client.patch(f"/datasets/info/{dataset}/bookmark", params={"bookmark": bookmark})


def test_a_bookmark_is_put_on_and_taken_off_without_a_write_in_the_library(library: Path, client: TestClient) -> None:
    before = _files(library)

    assert _bookmark(client, "TODO").json()["bookmarks"] == ["TODO"]
    assert _bookmark(client, "FAVORITE").json()["bookmarks"] == ["TODO", "FAVORITE"]
    assert _bookmark(client, "TODO").json()["bookmarks"] == ["FAVORITE"]

    assert [info["bookmarks"] for info in client.get("/datasets").json()] == [["FAVORITE"], []]
    assert _files(library) == before


def test_a_dataset_that_is_being_written_takes_a_bookmark(library: Path, client: TestClient) -> None:
    with dataset_mutation_lock(library / "ds1"):
        assert _bookmark(client, "NEW").status_code == 200

    assert client.get("/datasets/ds1/info").json()["bookmarks"] == ["NEW"]


def test_a_bookmark_that_is_none_and_a_dataset_that_is_not_there_are_refused(client: TestClient) -> None:
    assert _bookmark(client, "LATER").status_code == 422
    assert _bookmark(client, "NEW", dataset="ds3").status_code == 404


# ----------------------------------------------------------------------
# The name of an import, checked before it has a job
# ----------------------------------------------------------------------


@pytest.mark.parametrize("name", ["\u6570\u636e\u96c6", "\u00e9", "***"])
def test_a_name_in_any_script_is_a_name(client: TestClient, source: Path, name: str) -> None:
    started = _import(client, source, name, "create", planned=False)
    assert started.status_code == 202, started.text
    job = client.get(f"/io/jobs/{started.json()['job_id']}").json()
    while job["status"] in ("pending", "running"):
        time.sleep(0.05)
        job = client.get(f"/io/jobs/{job['job_id']}").json()

    assert job["status"] == "done", job["error"]
    assert name in [info["name"] for info in client.get("/datasets").json()]
    assert _import(client, source, name, "create", planned=False).status_code == 409


@pytest.mark.parametrize("name", ["   ", "a\u0000b", "two\nlines"])
def test_a_name_that_nobody_can_read_is_refused(client: TestClient, source: Path, name: str) -> None:
    answer = _import(client, source, name, "create", planned=False)

    assert answer.status_code == 422, answer.text
    assert client.get("/io/jobs").json() == []


@pytest.fixture
def source(tmp_path: Path) -> Path:
    folder = tmp_path / "src"
    (folder / "train").mkdir(parents=True)
    PIL.Image.new("RGB", (16, 16), "blue").save(folder / "train" / "a.jpg")
    return folder


def _import(client: TestClient, source: Path, name: str, mode: str, planned: bool) -> Response:
    spec = {"pixano": 2, "format": "pixano_jsonl", "dataset": {"name": name, "workspace": "image"}, "mode": mode}
    if not planned:
        return client.post("/io/imports", json={"source": str(source), "spec": spec})
    (source / "dataset.yaml").write_text(yaml.safe_dump(spec))
    plan = client.post("/io/analyze", json={"source": str(source), "spec": {}}).json()
    return client.post("/io/imports", json={"plan_id": plan["plan_id"], "source": str(source)})


@pytest.mark.parametrize("planned", [False, True], ids=["from a spec", "from a plan"])
def test_a_dataset_is_not_created_under_a_name_that_is_taken(client: TestClient, source: Path, planned: bool) -> None:
    answer = _import(client, source, "my-pets", "create", planned)

    assert answer.status_code == 409, answer.text
    assert answer.json()["detail"]["code"] == "name_taken"
    assert "my-pets" in answer.json()["detail"]["message"]
    assert client.get("/io/jobs").json() == []


@pytest.mark.parametrize("planned", [False, True], ids=["from a spec", "from a plan"])
def test_nothing_is_added_to_a_dataset_that_is_not_there(client: TestClient, source: Path, planned: bool) -> None:
    answer = _import(client, source, "My-pets", "add", planned)

    assert answer.status_code == 404, answer.text
    assert "'My-pets'" in answer.json()["detail"]
    assert client.get("/io/jobs").json() == []
