# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Views for the tests of the task functions of the SDK, holding their files as a dataset holds them.

A view holds its file as its bytes, or at a local path or a ``file://`` URI. A value image goes to the model as that
file (INF-36). An ordinary image goes as Pillow writes it again, as it went before: these pictures carry a text
chunk, or a JPEG quality, that Pillow does not write again, so that a test sees which of the two a call sends.
"""

import base64
import io
from pathlib import Path

import httpx
import numpy as np
import PIL.Image
import PIL.PngImagePlugin
import pytest
from pixano_inference.client import PixanoInferenceClient

from pixano.datasets.pixel_values import PixelValueSpec
from pixano.inference.providers.pixano_inference import PixanoInferenceProvider
from pixano.schemas import Image, SequenceFrame
from tests.datasets._value_image_files import pixels_of, save_npy, write_tiff


ASSETS = Path(__file__).parents[1] / "assets"
# A 16-bit depth map of 3 × 2 pixels.
DEPTH_PNG = ASSETS / "depth_images" / "000934.png"

# DATA-66: a uint64 view whose invalid value, 2⁶⁴ − 1, and the second end of its range, 2⁵³, are beyond 2⁵³ − 1.
LAST_EXACT = 2**53 - 1
FIRST_ROUNDED = 2**53
UINT64_MAX = 2**64 - 1
WIDE = PixelValueSpec(modality="intensity", dtype="uint64", invalid_values=(UINT64_MAX,))
DEPTH = PixelValueSpec(modality="depth", dtype="uint16", unit="m", scale=0.001, default_display_range=(1000, 1200))
GRAY = PixelValueSpec(modality="intensity", dtype="uint8")

#: Value images of each kind, held in each way: (kind, holding).
VALUE_IMAGES = [
    pytest.param("npy", "raw-bytes", id="npy-raw-bytes"),
    pytest.param("npy", "path", id="npy-path"),
    pytest.param("tiff", "file-uri", id="tiff-file-uri"),
    pytest.param("png-16-bit", "raw-bytes", id="png-16-bit-raw-bytes"),
]

#: Ordinary images, held in each way: (kind, holding).
ORDINARY_IMAGES = [
    pytest.param("jpeg", "raw-bytes", id="jpeg-raw-bytes"),
    pytest.param("jpeg", "path", id="jpeg-path"),
    pytest.param("png-8-bit-rgb", "raw-bytes", id="png-8-bit-rgb-raw-bytes"),
    pytest.param("png-8-bit-gray", "file-uri", id="png-8-bit-gray-file-uri"),
]

#: Images that the model server fetches: they go as their URI.
REMOTE_URIS = [
    "http://www.fake_url.com/depth/000934.png",
    "https://www.fake_url.com/depth/000934.npy",
    "s3://bucket/depth/000934.npy",
]


def data_uri(mime: str, data: bytes) -> str:
    """The ``data:`` URI of a file, as the model server reads it."""
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def picture(mode: str, image_format: str) -> bytes:
    """An ordinary picture of 8 × 6 pixels, which Pillow does not write again byte for byte.

    A JPEG of quality 95, which Pillow writes again at its own quality, and a PNG with a text chunk, which it leaves
    out when it writes it again.
    """
    shape = (6, 8) if mode == "L" else (6, 8, 3)
    pixels = np.random.default_rng(0).integers(0, 256, size=shape, dtype=np.uint8)
    buffer = io.BytesIO()
    if image_format == "PNG":
        text = PIL.PngImagePlugin.PngInfo()
        text.add_text("Software", "a camera")
        PIL.Image.fromarray(pixels, mode=mode).save(buffer, format="PNG", pnginfo=text)
    else:
        PIL.Image.fromarray(pixels, mode=mode).save(buffer, format=image_format, quality=95)
    return buffer.getvalue()


def image_file(kind: str, folder: Path) -> tuple[bytes, str]:
    """The bytes of an image file of a kind, and the type that names it in a ``data:`` URI."""
    if kind == "npy":
        return save_npy(folder / "depth.npy", pixels_of("float32")).read_bytes(), "application/x-npy"
    if kind == "npy-uint64":
        return save_npy(folder / "wide.npy", pixels_of("uint64")).read_bytes(), "application/x-npy"
    if kind == "tiff":
        return write_tiff(folder / "heat.tif", pixels_of("uint16")).read_bytes(), "image/tiff"
    if kind == "png-16-bit":
        return DEPTH_PNG.read_bytes(), "image/png"
    if kind == "jpeg":
        return picture("RGB", "JPEG"), "image/jpeg"
    if kind == "png-8-bit-rgb":
        return picture("RGB", "PNG"), "image/png"
    if kind == "png-8-bit-gray":
        return picture("L", "PNG"), "image/png"
    raise ValueError(f"No such image file: {kind!r}")


def held(data: bytes, holding: str, folder: Path, name: str = "image") -> dict[str, str | bytes]:
    """The fields of a view that holds a file: its bytes, or its local path, or its ``file://`` URI.

    The file has no suffix of an image: its type comes from its bytes, whatever its name says (DATA-64).
    """
    if holding == "raw-bytes":
        return {"raw_bytes": data}
    path = folder / f"{name}.held"
    path.write_bytes(data)
    if holding == "path":
        return {"uri": str(path)}
    if holding == "file-uri":
        return {"uri": path.as_uri()}
    raise ValueError(f"No such way to hold a file: {holding!r}")


def image_view(**fields) -> Image:
    """An image of the record `test_item`, in the view `depth`."""
    return Image(id="image", record_id="test_item", logical_name="depth", **fields)


def frame_view(index: int, **fields) -> SequenceFrame:
    """A frame of the record `test_item`, in the view of frames `depth_frames`."""
    return SequenceFrame(
        id=f"frame-{index}",
        record_id="test_item",
        logical_name="depth_frames",
        timestamp=float(index),
        frame_index=index,
        **fields,
    )


def recording_provider(answer: dict) -> tuple[PixanoInferenceProvider, list[httpx.Request]]:
    """A `PixanoInferenceProvider` whose server answers every call with `answer`, and keeps the requests it gets."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        envelope = {
            "id": "req-1",
            "status": "success",
            "timestamp": "2026-07-25T00:00:00",
            "processingTime": 0.5,
            "metadata": {},
            "data": answer,
        }
        return httpx.Response(200, json=envelope)

    provider = PixanoInferenceProvider("http://test-server")
    provider._client = PixanoInferenceClient("http://test-server", transport=httpx.MockTransport(handler))
    return provider, requests
