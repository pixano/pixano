# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The routes answer the pixel values of each view (API-95), and none of them changes them (DATA-62)."""

import json
import shutil
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import String, cast, select, update

from pixano.api.settings import Settings
from pixano.datasets import DatasetInfo
from pixano.datasets.io import ImportSpec
from pixano.datasets.io.testing import create_dataset, import_dataset
from pixano.datasets.workspaces import WorkspaceType
from pixano.db.tables import ViewRow
from pixano.schemas import Image, Record
from tests.fixtures.deployment import deploy


DEPTH_IMAGES = Path(__file__).parents[1] / "assets" / "depth_images"

DEPTH = {
    "modality": "depth",
    "dtype": "uint16",
    "unit": "m",
    "scale": 0.001,
    "valid_range": [200, 10000],
    "invalid_values": [0, 65535],
    "default_display_range": [500, 5000],
}
# Every field, the defaults included (API-95).
DEPTH_ANSWERED = {**DEPTH, "offset": 0.0}
# A view of the largest unsigned type: a whole number beyond 2⁵³ − 1 is answered as its digits (DATA-66).
FAR = {
    "modality": "depth",
    "dtype": "uint64",
    "valid_range": [0, 18446744073709551614],
    "invalid_values": [18446744073709551615],
}
FAR_ANSWERED = {
    **FAR,
    "unit": None,
    "scale": 1.0,
    "offset": 0.0,
    "valid_range": [0, "18446744073709551614"],
    "invalid_values": ["18446744073709551615"],
    "default_display_range": None,
}
THERMAL_ANSWERED = {
    "modality": "thermal",
    "dtype": "float32",
    "unit": None,
    "scale": 1.0,
    "offset": 0.0,
    "valid_range": None,
    "invalid_values": [],
    "default_display_range": None,
}


def _client(library: Path) -> TestClient:
    return TestClient(deploy(Settings(data_dir=str(library.parent))))


def _stored(client: TestClient, view: str) -> str | None:
    """The `pixel_values` of the row of a view, as the column of the catalogue holds them."""
    query = select(cast(ViewRow.pixel_values, String)).where(ViewRow.name == view)
    with client.app.state.catalogue._database.read() as connection:
        return connection.scalar(query)


@pytest.fixture()
def library(tmp_path: Path) -> Path:
    library = tmp_path / "data" / "library"
    library.mkdir(parents=True)
    info = DatasetInfo(
        id="value_images",
        name="value_images",
        workspace=WorkspaceType.IMAGE,
        record=Record,
        views={"rgb": Image, "depth": Image, "thermal": Image, "far": Image},
        pixel_values={"depth": DEPTH, "thermal": {"modality": "thermal", "dtype": "float32"}, "far": FAR},
    )
    create_dataset(library / "value_images", info)
    return library


def _assert_views(views: dict) -> None:
    assert views["depth"]["pixel_values"] == DEPTH_ANSWERED
    assert views["depth"]["base"] == "Image"
    assert views["thermal"]["pixel_values"] == THERMAL_ANSWERED
    assert views["far"]["pixel_values"] == FAR_ANSWERED
    assert views["rgb"]["pixel_values"] is None


class TestDatasetRoutes:
    def test_list_datasets(self, library: Path):
        body = _client(library).get("/datasets").json()

        _assert_views(body[0]["views"])
        assert "pixel_values" not in body[0]

    def test_get_dataset_info(self, library: Path):
        response = _client(library).get("/datasets/value_images/info")

        assert response.status_code == 200
        _assert_views(response.json()["views"])
        assert "pixel_values" not in response.json()

    def test_get_dataset(self, library: Path):
        response = _client(library).get("/datasets/value_images")

        assert response.status_code == 200
        _assert_views(response.json()["info"]["views"])

    def test_a_bookmark_keeps_them(self, library: Path):
        client = _client(library)
        before = {view: _stored(client, view) for view in ("rgb", "depth", "thermal", "far")}

        response = client.patch("/datasets/info/value_images/bookmark", params={"bookmark": "TODO"})

        assert response.status_code == 200
        assert response.json()["bookmarks"] == ["TODO"]
        _assert_views(response.json()["views"])
        assert {view: _stored(client, view) for view in before} == before

    def test_a_declaration_that_does_not_read_answers_null_and_stays(self, library: Path):
        client = _client(library)
        unreadable = {**DEPTH, "colormap": "viridis"}  # a field that this release does not know
        with client.app.state.catalogue._database.write() as connection:
            connection.execute(update(ViewRow).where(ViewRow.name == "depth").values(pixel_values=unreadable))
        stored = _stored(client, "depth")

        assert client.get("/datasets/value_images/info").json()["views"]["depth"]["pixel_values"] is None
        assert client.get("/datasets/value_images").json()["info"]["views"]["depth"]["pixel_values"] is None
        assert client.patch("/datasets/info/value_images/bookmark", params={"bookmark": "TODO"}).status_code == 200
        assert _stored(client, "depth") == stored

    def test_an_ordinary_dataset_answers_null_for_each_view(self, library: Path):
        create_dataset(
            library / "photos",
            DatasetInfo(id="photos", name="photos", record=Record, views={"image": Image, "left": Image}),
        )

        views = _client(library).get("/datasets/photos/info").json()["views"]

        assert views == {
            "image": {"base": "Image", "fields": {}, "pixel_values": None},
            "left": {"base": "Image", "fields": {}, "pixel_values": None},
        }


class TestAnalyzeRoute:
    def test_an_unknown_key_in_the_dataset_yaml_of_a_source_is_an_error_finding(self, tmp_path: Path):
        """IO-133: the person is told which key, where the analysis used to fail with 422."""
        data_dir = tmp_path / "data"
        (data_dir / "library").mkdir(parents=True)
        source = tmp_path / "source"
        (source / "train" / "media").mkdir(parents=True)
        shutil.copy(sorted(DEPTH_IMAGES.glob("*.png"))[0], source / "train" / "media" / "depth_1.png")
        record = {"id": "b1", "views": {"depth": "media/depth_1.png"}}
        (source / "train" / "metadata.jsonl").write_text(json.dumps(record) + "\n")
        declared = {
            "pixano": 2,
            "format": "pixano_jsonl",
            "dataset": {"name": "unknown-key", "workspace": "image"},
            "schema": {"views": {"depth": {"kind": "image", "colour": "red", "pixel_values": DEPTH}}},
        }
        (source / "dataset.yaml").write_text(yaml.safe_dump(declared))
        client = _client(data_dir / "library")

        response = client.post("/io/analyze", json={"source": str(source), "spec": {}})

        assert response.status_code == 200, response.text
        finding = response.json()["report"]["findings"]["invalid_schema"]
        assert "View 'depth': unknown key(s) colour" in finding["suggestion"]

    def test_an_add_import_that_declares_them_otherwise_is_an_error_finding(self, tmp_path: Path):
        data_dir = tmp_path / "data"
        (data_dir / "library").mkdir(parents=True)
        source = tmp_path / "raw"
        source.mkdir()
        for image in sorted(DEPTH_IMAGES.glob("*.png")):
            shutil.copy(image, source / image.name)
        spec = {
            "format": "pixano_jsonl",
            "dataset": {"name": "depth", "workspace": "image"},
            "schema": {"views": {"depth": {"kind": "image", "pixel_values": DEPTH}}},
        }
        import_dataset(source, data_dir, ImportSpec.model_validate(spec))
        client = _client(data_dir / "library")

        same = client.post("/io/analyze", json={"source": str(source), "spec": {**spec, "mode": "add"}})
        assert same.status_code == 200, same.text
        assert same.json()["report"]["findings"] == {}

        other = {**spec, "mode": "add"}
        other["schema"] = {"views": {"depth": {"kind": "image", "pixel_values": {**DEPTH, "unit": "mm"}}}}
        response = client.post("/io/analyze", json={"source": str(source), "spec": other})

        assert response.status_code == 200, response.text
        finding = response.json()["report"]["findings"]["pixel_values_mismatch"]
        assert finding["samples"][0]["json_pointer"] == "/schema/views/depth/pixel_values"
