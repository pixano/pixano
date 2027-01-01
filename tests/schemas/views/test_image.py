# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import PIL.Image
import pytest

from pixano.schemas.views.image import Image, is_image
from tests.assets.sample_data.metadata import IMAGE_PNG_ASSET_URL
from tests.datasets._today_pictures import stored_preview
from tests.datasets._value_image_files import pixels_of, write_tiff


# ---------------------------------------------------------------------------
# Test asset: a real JPEG file shipped with the repository.
# ---------------------------------------------------------------------------
ASSETS_DIR = Path(__file__).resolve().parent.parent.parent / "assets"
SAMPLE_JPG = ASSETS_DIR / "coco_dataset" / "image" / "val" / "000000000632.jpg"
SAMPLE_JPG_WIDTH = 640
SAMPLE_JPG_HEIGHT = 483
SAMPLE_JPG_FORMAT = "JPEG"


def _make_dummy_png_bytes(width: int = 200, height: int = 100) -> bytes:
    """Create a minimal in-memory PNG image and return its raw bytes."""
    img = PIL.Image.new("RGB", (width, height), color=(255, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Helper to validate the preview field
# ---------------------------------------------------------------------------
def _assert_valid_preview(preview: bytes, max_size: int = 64) -> None:
    """Assert that *preview* is a valid PNG whose dimensions do not exceed *max_size*."""
    assert isinstance(preview, bytes)
    assert len(preview) > 0
    thumb = PIL.Image.open(io.BytesIO(preview))
    assert thumb.format == "PNG"
    assert thumb.width <= max_size
    assert thumb.height <= max_size


# ===================================================================
# Image.from_uri
# ===================================================================
class TestFromUri:
    def test_basic(self) -> None:
        image = Image.from_uri(
            record_id="rec-1",
            logical_name="front_camera",
            uri=str(SAMPLE_JPG),
        )

        # Auto-generated id is present and non-empty.
        assert isinstance(image.id, str)
        assert len(image.id) > 0

        # Metadata extracted from the file.
        assert image.width == SAMPLE_JPG_WIDTH
        assert image.height == SAMPLE_JPG_HEIGHT
        assert image.format == SAMPLE_JPG_FORMAT

        # URI stored, raw_bytes empty.
        assert image.uri == str(SAMPLE_JPG)
        assert image.raw_bytes == b""

        # Record identifiers propagated.
        assert image.record_id == "rec-1"
        assert image.logical_name == "front_camera"

        # Preview thumbnail.
        _assert_valid_preview(image.preview)
        assert image.preview_format == "png"

    def test_custom_id(self) -> None:
        image = Image.from_uri(
            record_id="rec-2",
            logical_name="side_camera",
            uri=str(SAMPLE_JPG),
            id="my-custom-id",
        )
        assert image.id == "my-custom-id"

    def test_missing_file_raises(self) -> None:
        with pytest.raises(FileNotFoundError):
            Image.from_uri(
                record_id="rec-x",
                logical_name="missing",
                uri="/tmp/does_not_exist_abc123.jpg",
            )


# ===================================================================
# Image.from_bytes
# ===================================================================
class TestFromBytes:
    def test_basic_png(self) -> None:
        raw = _make_dummy_png_bytes(width=200, height=100)
        image = Image.from_bytes(
            record_id="rec-3",
            logical_name="thermal",
            raw_bytes=raw,
        )

        # Auto-generated id.
        assert isinstance(image.id, str)
        assert len(image.id) > 0

        # Metadata.
        assert image.width == 200
        assert image.height == 100
        assert image.format == "PNG"

        # raw_bytes stored, uri empty.
        assert image.raw_bytes == raw
        assert image.uri == ""

        # Record identifiers.
        assert image.record_id == "rec-3"
        assert image.logical_name == "thermal"

        # Preview.
        _assert_valid_preview(image.preview)
        assert image.preview_format == "png"

    def test_basic_jpeg(self) -> None:
        """Ensure from_bytes works with a JPEG buffer as well."""
        raw = SAMPLE_JPG.read_bytes()
        image = Image.from_bytes(
            record_id="rec-4",
            logical_name="rgb",
            raw_bytes=raw,
        )
        assert image.width == SAMPLE_JPG_WIDTH
        assert image.height == SAMPLE_JPG_HEIGHT
        assert image.format == SAMPLE_JPG_FORMAT
        _assert_valid_preview(image.preview)

    def test_custom_id(self) -> None:
        raw = _make_dummy_png_bytes()
        image = Image.from_bytes(
            record_id="rec-5",
            logical_name="depth",
            raw_bytes=raw,
            id="explicit-id-42",
        )
        assert image.id == "explicit-id-42"

    def test_preview_dimensions(self) -> None:
        """A large image should produce a thumbnail no bigger than 64x64."""
        large = PIL.Image.new("RGB", (1024, 768), color=(0, 128, 255))
        buf = io.BytesIO()
        large.save(buf, format="PNG")
        raw = buf.getvalue()

        image = Image.from_bytes(
            record_id="rec-6",
            logical_name="wide",
            raw_bytes=raw,
        )
        thumb = PIL.Image.open(io.BytesIO(image.preview))
        assert thumb.width <= 64
        assert thumb.height <= 64
        # For a 1024x768 image, thumbnail preserves aspect ratio:
        # max dim = 64 => 64x48
        assert thumb.width == 64
        assert thumb.height == 48

    def test_small_image_preview_not_upscaled(self) -> None:
        """An image smaller than 64x64 should not be upscaled."""
        small = PIL.Image.new("RGB", (10, 10), color=(0, 0, 0))
        buf = io.BytesIO()
        small.save(buf, format="PNG")
        raw = buf.getvalue()

        image = Image.from_bytes(
            record_id="rec-7",
            logical_name="tiny",
            raw_bytes=raw,
        )
        thumb = PIL.Image.open(io.BytesIO(image.preview))
        assert thumb.width == 10
        assert thumb.height == 10


# ===================================================================
# A .npy (DATA-59)
# ===================================================================
class TestNpy:
    """A `.npy` is an image of its rows and its columns, of the format NPY."""

    @staticmethod
    def _npy(tmp_path: Path, shape: tuple[int, ...] = (5, 7)) -> Path:
        path = tmp_path / "depth.npy"
        np.save(path, np.arange(np.prod(shape), dtype=np.uint16).reshape(shape))
        return path

    def test_from_uri(self, tmp_path: Path) -> None:
        path = self._npy(tmp_path)
        image = Image.from_uri(record_id="rec-1", logical_name="depth", uri=str(path))

        assert (image.width, image.height, image.format) == (7, 5, "NPY")
        assert image.uri == str(path) and image.raw_bytes == b""

    def test_from_bytes(self, tmp_path: Path) -> None:
        raw = self._npy(tmp_path, (1, 5, 7, 1)).read_bytes()
        image = Image.from_bytes(record_id="rec-1", logical_name="depth", raw_bytes=raw)

        assert (image.width, image.height, image.format) == (7, 5, "NPY")
        assert image.raw_bytes == raw

    def test_an_array_that_is_not_an_image_is_refused(self, tmp_path: Path) -> None:
        path = self._npy(tmp_path, (5, 7, 3))
        with pytest.raises(ValueError, match=r"'depth\.npy' holds an array of shape \(5, 7, 3\)"):
            Image.from_uri(record_id="rec-1", logical_name="depth", uri=str(path))


# ===================================================================
# The preview of a value image (DATA-61), and of an ordinary image
# ===================================================================
DEPTH_IMAGES = ASSETS_DIR / "depth_images"
# 2 rows of 3 uint16 numbers, 1 to 6: painted on their automatic range, 1 to 6, 51 grays apart.
SMALL_DEPTH = DEPTH_IMAGES / "000934.png"
SMALL_DEPTH_GRAYS = [[0, 51, 102], [153, 204, 255]]


def _preview_grays(preview: bytes) -> list[list[int]]:
    thumb = PIL.Image.open(io.BytesIO(preview))
    assert thumb.format == "PNG" and thumb.mode == "L"
    return np.asarray(thumb).tolist()


class TestValueImagePreview:
    """The Python API has no view at hand: a value image is painted on its automatic range (DATA-60, DATA-61)."""

    def test_a_16_bit_png(self) -> None:
        image = Image.from_uri(record_id="rec-1", logical_name="depth", uri=str(SMALL_DEPTH))

        assert (image.width, image.height, image.format) == (3, 2, "PNG")
        assert image.preview_format == "png"
        assert _preview_grays(image.preview) == SMALL_DEPTH_GRAYS

    def test_a_16_bit_png_of_256_pixels_and_more(self) -> None:
        # Pillow refused the thumbnail of this 640 × 480 image: Image.from_uri failed.
        path = DEPTH_IMAGES / "000067.png"
        image = Image.from_uri(record_id="rec-1", logical_name="depth", uri=str(path))

        # Its automatic range goes from 0 to 1277, on which a number v takes the level ⌊255 v / 1277 + 1/2⌋, 255
        # at most (DATA-61), computed here with whole numbers; the gray picture is then reduced as any image is.
        pixels = np.asarray(PIL.Image.open(path)).astype(np.int64)
        gray = PIL.Image.fromarray(np.minimum((510 * pixels + 1277) // 2554, 255).astype(np.uint8))
        assert image.preview == stored_preview(gray)
        assert PIL.Image.open(io.BytesIO(image.preview)).size == (64, 48)

    def test_a_npy(self, tmp_path: Path) -> None:
        path = tmp_path / "depth.npy"
        np.save(path, np.array([[1, 2, 3], [4, 5, 6]], dtype=np.float32))

        from_bytes = Image.from_bytes(record_id="rec-1", logical_name="depth", raw_bytes=path.read_bytes())
        from_uri = Image.from_uri(record_id="rec-1", logical_name="depth", uri=str(path))

        assert _preview_grays(from_bytes.preview) == _preview_grays(from_uri.preview) == SMALL_DEPTH_GRAYS
        assert from_bytes.preview_format == from_uri.preview_format == "png"

    @pytest.mark.parametrize("dtype", ["float32", "float64", "int16", "uint32", "int64"])
    def test_a_tiff_of_any_type(self, tmp_path: Path, dtype: str) -> None:
        # Pillow could not write the preview of a float32 image, and opens no float64, uint32 or int64
        # one: Image.from_bytes failed on them. It gave an int16 image the preview of unpainted numbers.
        path = write_tiff(tmp_path / "depth.tif", np.array([[1, 2, 3], [4, 5, 6]], dtype=dtype), ">")

        image = Image.from_bytes(record_id="rec-1", logical_name="depth", raw_bytes=path.read_bytes())

        assert (image.width, image.height, image.format) == (3, 2, "TIFF")
        assert _preview_grays(image.preview) == SMALL_DEPTH_GRAYS

    def test_from_pil(self) -> None:
        with PIL.Image.open(SMALL_DEPTH) as pil_image:
            image = Image.from_pil(record_id="rec-1", logical_name="depth", pil_image=pil_image)
        assert _preview_grays(image.preview) == SMALL_DEPTH_GRAYS

    def test_a_value_image_that_cannot_be_decoded_gets_no_preview(self, tmp_path: Path) -> None:
        path = write_tiff(tmp_path / "depth.tif", pixels_of("uint32"), compression=5)

        image = Image.from_uri(record_id="rec-1", logical_name="depth", uri=str(path))

        assert (image.width, image.height, image.format) == (7, 5, "TIFF")
        assert (image.preview, image.preview_format) == (b"", "")


class TestOrdinaryImagePreview:
    """An ordinary image keeps the preview that Pixano made of it before value images."""

    @staticmethod
    def _gray_png(tmp_path: Path) -> Path:
        path = tmp_path / "gray.png"
        PIL.Image.fromarray((np.arange(120 * 90) % 256).astype(np.uint8).reshape(90, 120)).save(path)
        return path

    @pytest.mark.parametrize("asset", ["jpeg", "rgb png", "gray png"])
    def test_from_uri_from_bytes_and_from_pil(self, tmp_path: Path, asset: str) -> None:
        path = {"jpeg": SAMPLE_JPG, "rgb png": IMAGE_PNG_ASSET_URL}.get(asset) or self._gray_png(tmp_path)
        with PIL.Image.open(path) as pil_image:
            expected = stored_preview(pil_image)

        assert Image.from_uri(record_id="r", logical_name="v", uri=str(path)).preview == expected
        assert Image.from_bytes(record_id="r", logical_name="v", raw_bytes=path.read_bytes()).preview == expected
        with PIL.Image.open(path) as pil_image:
            assert Image.from_pil(record_id="r", logical_name="v", pil_image=pil_image).preview == expected
