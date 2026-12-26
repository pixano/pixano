# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Tests for YOLOModel with a fake ultralytics model (no weights, no network): the image it reads."""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from PIL import Image
from pixano_yolo import YOLOModel

from pixano_inference.configs import ModelDeploymentConfig
from pixano_inference.models.detection import DetectionInput
from pixano_inference.schemas import ImageRead


class FakeYOLO:
    """Records the image of each ``predict`` call, and detects nothing."""

    names = {0: "person"}

    def __init__(self) -> None:
        self.images: list[Any] = []

    def predict(self, image, conf=None):
        self.images.append(image)
        return [SimpleNamespace(boxes=None, names=self.names)]


def _model() -> tuple[YOLOModel, FakeYOLO]:
    model = YOLOModel(ModelDeploymentConfig(name="yolo", capability="detection", model_class="YOLOModel"))
    fake = FakeYOLO()
    model._model = fake
    return model, fake


def _npy(array: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, array, allow_pickle=False)
    return buffer.getvalue()


def _png(array: np.ndarray) -> bytes:
    """A PNG of an array: a 16-bit gray PNG for ``uint16`` numbers."""
    buffer = io.BytesIO()
    Image.fromarray(array).save(buffer, format="PNG")
    return buffer.getvalue()


def _photo(image_format: str) -> bytes:
    rows, columns = np.mgrid[0:12, 0:16]
    pixels = np.stack([rows * 9 % 256, columns * 13 % 256, (rows + columns) * 5 % 256], axis=-1)
    buffer = io.BytesIO()
    Image.fromarray(pixels.astype(np.uint8)).save(buffer, format=image_format)
    return buffer.getvalue()


def _gray(levels: list[list[int]]) -> np.ndarray:
    """The pixels of the RGB image of gray levels that a model made for photos reads."""
    return np.repeat(np.array(levels, dtype=np.uint8)[..., None], 3, axis=-1)


DEPTH = np.array([[0, 1000], [2000, 3000]], dtype=np.uint16)
DEPTH_VALUES = {"modality": "depth", "dtype": "uint16", "unit": "mm"}


@pytest.mark.parametrize("encode", [_npy, _png], ids=["npy", "16-bit png"])
@pytest.mark.parametrize(
    ("call", "levels", "taken"),
    [
        ({}, [[0, 85], [170, 255]], [0, 3000]),
        ({"range": [1000, "3000"]}, [[0, 0], [128, 255]], [1000, 3000]),
    ],
    ids=["on its automatic range", "on the range of the call"],
)
def test_a_value_image_reaches_yolo_in_gray(encode, call, levels, taken):
    model, fake = _model()

    output = model.predict(DetectionInput(image=encode(DEPTH), pixel_values=DEPTH_VALUES, **call))

    (image,) = fake.images
    assert image.mode == "RGB"
    np.testing.assert_array_equal(np.asarray(image), _gray(levels))
    assert output.model_dump(mode="json")["media"] == [{"range": taken, "width": 2, "height": 2}]


@pytest.mark.parametrize("payload", [_photo("JPEG"), _photo("PNG")], ids=["jpeg", "8-bit color png"])
@pytest.mark.parametrize(
    "call", [{}, {"pixel_values": DEPTH_VALUES, "range": [0, 10]}], ids=["alone", "with pixel values and a range"]
)
def test_an_ordinary_image_reaches_yolo_as_with_0_7_1(payload, call):
    model, fake = _model()

    output = model.predict(DetectionInput(image=payload, **call))

    (image,) = fake.images
    assert image.tobytes() == Image.open(io.BytesIO(payload)).convert("RGB").tobytes()
    assert (output.boxes, output.media) == ([], [ImageRead()])


def test_a_value_image_of_another_type_than_declared_never_reaches_yolo():
    model, fake = _model()

    with pytest.raises(ValueError, match="uint16"):
        model.predict(DetectionInput(image=_npy(DEPTH), pixel_values={**DEPTH_VALUES, "dtype": "float32"}))
    assert fake.images == []
