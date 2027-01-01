# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests for resizable view previews (`?size=`) and text-excerpt view previews."""

import io
import tempfile
from functools import lru_cache
from pathlib import Path

import numpy as np
import PIL.Image
import pytest
from fastapi.testclient import TestClient

from pixano.api.settings import Settings, get_settings
from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.io.testing import create_dataset
from pixano.datasets.pixel_values import PixelValueSpec
from pixano.features import Image, Record, Text
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL
from tests.datasets._today_pictures import sized_thumbnail
from tests.fixtures.deployment import deploy


DATASET_ID = "preview_resize_dataset"
BASE = f"/datasets/{DATASET_ID}"

TEXT_CONTENT = "lorem ipsum " * 40  # 480 chars → excerpt must truncate at 160


def _png_bytes(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    PIL.Image.new("RGB", (width, height), color=(30, 90, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


@pytest.fixture(scope="module")
def client() -> TestClient:
    tmp = Path(tempfile.mkdtemp())
    target = tmp / "library" / DATASET_ID
    dataset = create_dataset(
        target,
        DatasetInfo(
            id=DATASET_ID,
            name=DATASET_ID,
            description="d",
            record=Record,
            views={"image": Image, "text": Text},
        ),
    )
    records = [Record(id=f"r{i}") for i in range(4)]
    # r0: embedded image with a real full-resolution blob (800x600).
    embedded = Image.from_bytes(record_id="r0", logical_name="image", raw_bytes=_png_bytes(800, 600), id="img_full")
    # r1: image carrying only a stored preview (no raw_bytes) — resize must fall back.
    preview_only = Image(
        id="img_preview_only",
        record_id="r1",
        logical_name="image",
        uri="r1.jpg",
        width=64,
        height=64,
        format="png",
        preview=_png_bytes(64, 64),
        preview_format="png",
    )
    # r2: datalake image — the raw remote URL must pass through untouched.
    datalake = Image(
        id="img_remote",
        record_id="r2",
        logical_name="image",
        uri="https://datalake.example.com/r2.jpg",
        width=640,
        height=480,
        format="jpg",
    )
    # r3: text-only record — the card gets an excerpt, no thumbnail.
    text = Text(id="txt_0", record_id="r3", logical_name="text", content=TEXT_CONTENT)

    dataset.add_records({"records": records, "images": [embedded, preview_only, datalake], "texts": [text]})

    models_dir = tmp / "models"
    models_dir.mkdir()
    settings = Settings(library_dir=str(target.parent), models_dir=str(models_dir))

    @lru_cache
    def get_settings_override():
        return settings

    app = deploy(settings)
    app.dependency_overrides[get_settings] = get_settings_override
    return TestClient(app)


class TestPreviewResize:
    def test_resized_preview_bounds_the_larger_dimension(self, client: TestClient):
        resp = client.get(f"{BASE}/images/img_full/preview", params={"size": 256})
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/jpeg"
        image = PIL.Image.open(io.BytesIO(resp.content))
        assert max(image.size) == 256
        assert min(image.size) < 256  # aspect ratio preserved (800x600 → 256x192)

    def test_invalid_size_is_400(self, client: TestClient):
        resp = client.get(f"{BASE}/images/img_full/preview", params={"size": 300})
        assert resp.status_code == 400

    def test_etag_varies_by_size(self, client: TestClient):
        etag_small = client.get(f"{BASE}/images/img_full/preview", params={"size": 128}).headers["etag"]
        etag_large = client.get(f"{BASE}/images/img_full/preview", params={"size": 256}).headers["etag"]
        assert etag_small != etag_large

    def test_size_without_blob_falls_back_to_stored_preview(self, client: TestClient):
        resp = client.get(f"{BASE}/images/img_preview_only/preview", params={"size": 256})
        assert resp.status_code == 200
        assert resp.content == _png_bytes(64, 64)

    def test_unsized_preview_still_serves_the_stored_blob(self, client: TestClient):
        resp = client.get(f"{BASE}/images/img_preview_only/preview")
        assert resp.status_code == 200
        assert resp.content == _png_bytes(64, 64)


class TestViewPreviewDescriptors:
    @pytest.fixture()
    def previews(self, client: TestClient) -> dict:
        resp = client.get(f"{BASE}/records", params={"include": "view_previews", "limit": 10})
        assert resp.status_code == 200
        return {item["id"]: item.get("view_previews", {}) for item in resp.json()["items"]}

    def test_embedded_image_gets_a_sized_preview_url(self, previews: dict):
        assert previews["r0"]["image"]["preview_url"] == f"{BASE}/images/img_full/preview?size=256"

    def test_datalake_uri_passes_through_unsized(self, previews: dict):
        assert previews["r2"]["image"]["preview_url"] == "https://datalake.example.com/r2.jpg"

    def test_text_view_yields_a_truncated_excerpt(self, previews: dict):
        descriptor = previews["r3"]["text"]
        assert descriptor["kind"] == "text"
        assert descriptor["resource"] == "texts"
        assert descriptor["preview_url"] == ""
        assert descriptor["excerpt"] == TEXT_CONTENT[:160]
        assert len(descriptor["excerpt"]) == 160


VALUE_DATASET_ID = "preview_value_dataset"
VALUE_BASE = f"/datasets/{VALUE_DATASET_ID}"
# The view `depth` declares uint16 numbers, shown on 0 to 400; the view `rgb` declares none.
DEPTH = PixelValueSpec(modality="depth", dtype="uint16", default_display_range=(0, 400))
# Four flat quadrants, whose grays a JPEG keeps: 100, 200, 300 and 500, of 300 × 200 pixels.
QUADRANTS = (100, 200, 300, 500)


def _quadrants(dtype: str) -> np.ndarray:
    pixels = np.empty((200, 300), dtype=dtype)
    pixels[:100, :150], pixels[:100, 150:], pixels[100:, :150], pixels[100:, 150:] = QUADRANTS
    return pixels


def _png16_bytes() -> bytes:
    buffer = io.BytesIO()
    PIL.Image.fromarray(_quadrants("uint16")).save(buffer, format="PNG")
    return buffer.getvalue()


def _npy_bytes(pixels: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, pixels)
    return buffer.getvalue()


@pytest.fixture(scope="module")
def value_client() -> TestClient:
    tmp = Path(tempfile.mkdtemp())
    target = tmp / "library" / VALUE_DATASET_ID
    dataset = create_dataset(
        target,
        DatasetInfo(
            id=VALUE_DATASET_ID,
            name=VALUE_DATASET_ID,
            description="d",
            record=Record,
            views={"depth": Image, "rgb": Image},
            pixel_values={"depth": DEPTH},
        ),
    )
    images = [
        Image.from_bytes(record_id="r0", logical_name="depth", raw_bytes=_png16_bytes(), id="depth_png"),
        Image.from_bytes(record_id="r0", logical_name="rgb", raw_bytes=_png16_bytes(), id="plain_png"),
        Image.from_bytes(record_id="r1", logical_name="depth", raw_bytes=_npy_bytes(_quadrants("float32")), id="npy"),
        Image.from_bytes(record_id="r1", logical_name="rgb", raw_bytes=IMAGE_JPG_ASSET_URL.read_bytes(), id="jpg"),
        Image.from_bytes(record_id="r2", logical_name="depth", raw_bytes=_png_bytes(300, 200), id="photo"),
    ]
    dataset.add_records({"records": [Record(id=f"r{i}") for i in range(3)], "images": images})
    models_dir = tmp / "models"
    models_dir.mkdir()
    settings = Settings(library_dir=str(target.parent), models_dir=str(models_dir))

    app = deploy(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    return TestClient(app)


def _quadrant_grays(content: bytes, size: int) -> list[int]:
    """The gray of the center of each quadrant of a sized thumbnail."""
    image = PIL.Image.open(io.BytesIO(content))
    assert image.format == "JPEG" and max(image.size) == size
    grays = np.asarray(image.convert("L")).astype(int)
    height, width = grays.shape
    return [int(grays[y * height // 4, x * width // 4]) for y, x in ((1, 1), (1, 3), (3, 1), (3, 3))]


class TestPreviewOfValueImages:
    """A sized thumbnail of a value image is painted in gray on the range of its view (DATA-61, DATA-63)."""

    @pytest.mark.parametrize("size", [128, 256])
    def test_on_the_display_range_that_its_view_declares(self, value_client: TestClient, size: int):
        resp = value_client.get(f"{VALUE_BASE}/images/depth_png/preview", params={"size": size})
        assert resp.status_code == 200 and resp.headers["content-type"] == "image/jpeg"
        # 100, 200, 300 and 500 on 0 to 400.
        assert _quadrant_grays(resp.content, size) == pytest.approx([64, 128, 191, 255], abs=2)

    def test_on_its_automatic_range_in_a_view_that_declares_none(self, value_client: TestClient):
        resp = value_client.get(f"{VALUE_BASE}/images/plain_png/preview", params={"size": 256})
        # 100 to 500.
        assert _quadrant_grays(resp.content, 256) == pytest.approx([0, 64, 128, 255], abs=2)

    def test_a_file_of_another_type_on_its_automatic_range(self, value_client: TestClient):
        resp = value_client.get(f"{VALUE_BASE}/images/npy/preview", params={"size": 256})
        assert resp.status_code == 200
        # A float32 file in the uint16 view: 100 to 500, not 0 to 400 (DATA-64).
        assert _quadrant_grays(resp.content, 256) == pytest.approx([0, 64, 128, 255], abs=2)

    @pytest.mark.parametrize("row_id", ["jpg", "photo"])
    @pytest.mark.parametrize("size", [128, 256, 512])
    def test_an_ordinary_image_keeps_its_thumbnail(self, value_client: TestClient, row_id: str, size: int):
        blob = IMAGE_JPG_ASSET_URL.read_bytes() if row_id == "jpg" else _png_bytes(300, 200)
        resp = value_client.get(f"{VALUE_BASE}/images/{row_id}/preview", params={"size": size})
        assert resp.content == sized_thumbnail(blob, size)

    def test_an_ordinary_image_of_the_first_dataset_keeps_its_thumbnail(self, client: TestClient):
        resp = client.get(f"{BASE}/images/img_full/preview", params={"size": 256})
        assert resp.content == sized_thumbnail(_png_bytes(800, 600), 256)
