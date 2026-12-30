# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""The images that the CLIP model embeds: value images in gray, ordinary images as with 0.7.1.

``open_clip`` is faked: its preprocessing records the image it gets, and its model returns ones.
"""

from __future__ import annotations

import io
from typing import Any

import numpy as np
import pytest
import torch
from PIL import Image
from pixano_inference_clip import OpenClipEmbeddingModel

from pixano_inference.configs import ModelDeploymentConfig
from pixano_inference.models.embedding import EmbeddingInput
from pixano_inference.schemas import ImageRead


class _Preprocess:
    """Records the image it is given, as open_clip's preprocessing gets it."""

    def __init__(self) -> None:
        self.images: list[Any] = []

    def __call__(self, image):
        self.images.append(image)
        return torch.zeros(3, 2, 2)


class _FakeClip:
    def encode_image(self, batch):
        return torch.ones(batch.shape[0], 4)

    def encode_text(self, tokens):
        return torch.ones(tokens.shape[0], 4)


def _model() -> tuple[OpenClipEmbeddingModel, _Preprocess]:
    model = OpenClipEmbeddingModel(
        ModelDeploymentConfig(
            name="clip", capability="embedding", model_class="OpenClipEmbeddingModel", model_params={"path": "x"}
        )
    )
    preprocess = _Preprocess()
    model._model = _FakeClip()
    model._preprocess = preprocess
    model._tokenizer = lambda texts: torch.zeros(len(texts), 8)
    model._device = "cpu"
    return model, preprocess


def _npy(array: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, array, allow_pickle=False)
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


def _as_0_7_1(payload: bytes) -> bytes:
    """The pixels that 0.7.1 gave the model for an ordinary image."""
    return Image.open(io.BytesIO(payload)).convert("RGB").tobytes()


DEPTH = np.array([[0, 1000], [2000, 3000]], dtype=np.uint16)
DEPTH_VALUES = {"modality": "depth", "dtype": "uint16", "unit": "mm"}
# A thermal image in kelvins, NaN where the sensor saw nothing, read on its automatic range (0.5 to 1.5).
THERMAL = np.array([[np.nan, 0.5], [1.0, 1.5]], dtype=np.float32)


def test_a_value_image_is_embedded_in_gray_on_the_range_of_the_call():
    model, preprocess = _model()

    output = model.predict(EmbeddingInput(image=_npy(DEPTH), pixel_values=DEPTH_VALUES, range=[1000, 3000]))

    (image,) = preprocess.images
    assert image.mode == "RGB"
    np.testing.assert_array_equal(np.asarray(image), _gray([[0, 0], [128, 255]]))
    assert output.model_dump(mode="json")["media"] == [{"range": [1000, 3000], "width": 2, "height": 2}]


def test_each_image_of_a_list_is_read_with_its_own_pixel_values_and_range():
    model, preprocess = _model()
    photo = _photo("JPEG")

    output = model.predict(
        EmbeddingInput(
            image=[_npy(DEPTH), _npy(THERMAL), photo],
            pixel_values=[DEPTH_VALUES, {"modality": "thermal", "dtype": "float32", "unit": "K"}, None],
            range=[None, None, [0, 10]],
        )
    )

    depth, thermal, ordinary = preprocess.images
    np.testing.assert_array_equal(np.asarray(depth), _gray([[0, 85], [170, 255]]))
    np.testing.assert_array_equal(np.asarray(thermal), _gray([[0, 0], [128, 255]]))
    assert ordinary.tobytes() == _as_0_7_1(photo)
    assert output.media == [
        ImageRead(range=(0, 3000), width=2, height=2),
        ImageRead(range=(0.5, 1.5), width=2, height=2),
        ImageRead(),
    ]
    assert output.embeddings.shape == [3, 4]


@pytest.mark.parametrize("payload", [_photo("JPEG"), _photo("PNG")], ids=["jpeg", "8-bit color png"])
@pytest.mark.parametrize(
    "call", [{}, {"pixel_values": DEPTH_VALUES, "range": [0, 10]}], ids=["alone", "with pixel values and a range"]
)
def test_an_ordinary_image_is_embedded_as_with_0_7_1(payload, call):
    model, preprocess = _model()

    output = model.predict(EmbeddingInput(image=payload, **call))

    (image,) = preprocess.images
    assert image.mode == "RGB" and image.tobytes() == _as_0_7_1(payload)
    assert output.media == [ImageRead()]


def test_a_text_reads_no_image():
    model, preprocess = _model()

    output = model.predict(EmbeddingInput(text=["a depth map"]))

    assert preprocess.images == [] and output.media is None
