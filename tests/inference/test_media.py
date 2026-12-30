# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""How Pixano names the media it sends to a model, and which images go as the file that the dataset holds.

A value image goes to `pixano-inference` as its file, a `.npy` included, named by its own type (INF-36).
An ordinary image keeps the type that it had (UI-103). The helpers are reached through the module, so
that the tests of what did not change run on a module that lacks the new ones.
"""

import base64
import io
from pathlib import Path

import PIL.Image
import pytest

from pixano.inference import media
from tests.datasets._value_image_files import BROKEN_NPY, break_npy, pixels_of, save_npy, write_tiff


ASSETS = Path(__file__).parents[1] / "assets"
# A 16-bit depth map of 3 × 2 pixels.
DEPTH_PNG = ASSETS / "depth_images" / "000934.png"


def _picture(mode: str, image_format: str) -> bytes:
    """An ordinary picture of 4 × 3 pixels, written by Pillow in a format."""
    buffer = io.BytesIO()
    PIL.Image.new(mode, (4, 3), color=7 if mode == "L" else (10, 20, 30)).save(buffer, format=image_format)
    return buffer.getvalue()


def _encoded(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


@pytest.fixture
def npy_bytes(tmp_path: Path) -> bytes:
    """A float32 `.npy` of 5 rows of 7 numbers."""
    return save_npy(tmp_path / "depth.npy", pixels_of("float32")).read_bytes()


@pytest.mark.parametrize("bigtiff", [False, True], ids=["classic", "bigtiff"])
@pytest.mark.parametrize("byteorder", ["<", ">"], ids=["little-endian", "big-endian"])
def test_a_tiff_and_a_npy_are_named_by_their_own_type(tmp_path: Path, byteorder: str, bigtiff: bool):
    tiff = write_tiff(tmp_path / "heat.tif", pixels_of("uint16"), byteorder, bigtiff=bigtiff).read_bytes()
    npy = save_npy(tmp_path / "depth.npy", pixels_of("float32"), byteorder).read_bytes()

    assert media.detect_image_mime(tiff) == "image/tiff"
    assert media.detect_image_mime(npy) == "application/x-npy"
    # The data URI holds the same bytes, under that type.
    assert media.bytes_to_data_uri(tiff) == f"data:image/tiff;base64,{_encoded(tiff)}"
    assert media.bytes_to_data_uri(npy) == f"data:application/x-npy;base64,{_encoded(npy)}"


@pytest.mark.parametrize(
    ("data", "mime"),
    [
        pytest.param(_picture("RGB", "JPEG"), "image/jpeg", id="jpeg"),
        pytest.param(DEPTH_PNG.read_bytes(), "image/png", id="png-16-bit"),
        pytest.param(_picture("RGB", "PNG"), "image/png", id="png-8-bit"),
        pytest.param(_picture("RGB", "GIF"), "image/gif", id="gif"),
        pytest.param(_picture("RGB", "WEBP"), "image/webp", id="webp"),
        pytest.param(_picture("RGB", "BMP"), "image/bmp", id="bmp"),
        pytest.param(b"no image format starts with these bytes", "image/png", id="unknown-bytes"),
        pytest.param(b"", "image/png", id="no-bytes"),
    ],
)
def test_ordinary_images_keep_their_type_and_unknown_bytes_stay_png(data: bytes, mime: str):
    assert media.detect_image_mime(data) == mime
    assert media.bytes_to_data_uri(data) == f"data:{mime};base64,{_encoded(data)}"


def test_value_image_data_uri_takes_value_images_only(tmp_path: Path, npy_bytes: bytes):
    depth = DEPTH_PNG.read_bytes()
    tiff = write_tiff(tmp_path / "heat.tif", pixels_of("uint16")).read_bytes()
    gray = _picture("L", "PNG")

    # Value images, declared or not (DATA-62): the file as it is, under its own type.
    assert media.value_image_data_uri(depth) == f"data:image/png;base64,{_encoded(depth)}"
    assert media.value_image_data_uri(depth, "uint16") == f"data:image/png;base64,{_encoded(depth)}"
    assert media.value_image_data_uri(npy_bytes) == f"data:application/x-npy;base64,{_encoded(npy_bytes)}"
    assert media.value_image_data_uri(tiff, "uint16") == f"data:image/tiff;base64,{_encoded(tiff)}"
    # A gray image of 8 bits is a value image in a view that declares that type.
    assert media.value_image_data_uri(gray, "uint8") == f"data:image/png;base64,{_encoded(gray)}"
    # A file of another type than the declared one is still a value image: the server refuses it (INF-41).
    assert media.value_image_data_uri(npy_bytes, "uint16") == f"data:application/x-npy;base64,{_encoded(npy_bytes)}"

    # Ordinary images go as they went.
    assert media.value_image_data_uri(_picture("RGB", "JPEG")) is None
    assert media.value_image_data_uri(_picture("RGB", "PNG"), "uint8") is None
    assert media.value_image_data_uri(_picture("RGB", "TIFF")) is None
    assert media.value_image_data_uri(gray) is None
    assert media.value_image_data_uri(gray, "uint16") is None
    # Bytes whose header does not read, and that are no `.npy`, are no value image; neither is nothing.
    assert media.value_image_data_uri(b"no image format starts with these bytes") is None
    assert media.value_image_data_uri(b"") is None
    assert media.value_image_data_uri(None, "uint16") is None


@pytest.mark.parametrize("how", BROKEN_NPY)
def test_a_npy_whose_header_does_not_read_goes_as_its_file(tmp_path: Path, how: str):
    # The model server refuses it, and says why (INF-7): the app does not decide for it.
    broken = break_npy(save_npy(tmp_path / "depth.npy", pixels_of("uint16")), how).read_bytes()

    assert media.value_image_data_uri(broken, "uint16") == f"data:application/x-npy;base64,{_encoded(broken)}"


def test_stored_bytes_reads_raw_bytes_and_local_files(tmp_path: Path, npy_bytes: bytes):
    path = tmp_path / "depth.npy"
    path.write_bytes(npy_bytes)

    assert media.stored_bytes(npy_bytes, "") == npy_bytes
    assert media.stored_bytes(b"", str(path)) == npy_bytes
    assert media.stored_bytes(b"", path.as_uri()) == npy_bytes
    # The app does not open a remote URI (IO-146): it goes as it is.
    for uri in ("http://example.com/depth.npy", "https://example.com/depth.npy", "s3://bucket/depth.npy"):
        assert media.stored_bytes(b"", uri) is None
    assert media.stored_bytes(b"", "") is None


def test_stored_bytes_reports_a_local_file_that_cannot_be_read(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        media.stored_bytes(b"", str(tmp_path / "missing.npy"))
