# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

from __future__ import annotations

import io
from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image
from pixano_inference_sam.image import Sam2ImageModel

from pixano_inference.configs import ModelDeploymentConfig
from pixano_inference.models.segmentation import SegmentationInput
from pixano_inference.schemas import ImageRead
from pixano_inference.schemas.rle import CompressedRLE


def _encoded(image: Image.Image, image_format: str) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=image_format)
    return buffer.getvalue()


def _npy(array: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, array, allow_pickle=False)
    return buffer.getvalue()


def _photo() -> Image.Image:
    rows, columns = np.mgrid[0:12, 0:16]
    pixels = np.stack([rows * 9 % 256, columns * 13 % 256, (rows + columns) * 5 % 256], axis=-1)
    return Image.fromarray(pixels.astype(np.uint8))


def _gray(levels: list[list[int]]) -> np.ndarray:
    """The pixels of the RGB image of gray levels that a model made for photos reads."""
    return np.repeat(np.array(levels, dtype=np.uint8)[..., None], 3, axis=-1)


IMAGE = _encoded(Image.new("RGB", (2, 2), color="black"), "PNG")
# A depth map in millimeters, read on its automatic range (0 to 3000) unless the call gives one.
DEPTH = np.array([[0, 1000], [2000, 3000]], dtype=np.uint16)
DEPTH_VALUES = {"modality": "depth", "dtype": "uint16", "unit": "mm", "scale": 0.001}


class FakePredictor:
    def __init__(self) -> None:
        self.device = SimpleNamespace(type="cpu")
        self._is_image_set = True
        self._features: dict[str, object] = {
            "image_embed": None,
            "high_res_feats": [],
        }
        self.predict_calls: list[dict[str, object]] = []
        self.images: list[Image.Image] = []

    def reset_predictor(self) -> None:
        self._is_image_set = False

    def set_image(self, image: Image.Image) -> None:
        self.images.append(image)
        self._is_image_set = True

    def predict(self, **kwargs):
        self.predict_calls.append(kwargs)
        return (
            np.array([[[1, 0], [0, 1]]], dtype=np.uint8),
            np.array([0.95], dtype=np.float32),
            np.array([[[0.1, 0.2], [0.3, 0.4]]], dtype=np.float32),
        )


@pytest.fixture
def sam2_model(monkeypatch: pytest.MonkeyPatch) -> tuple[Sam2ImageModel, FakePredictor]:
    import torch

    config = ModelDeploymentConfig(
        name="sam2-image",
        capability="segmentation",
        model_class="Sam2ImageModel",
    )
    model = Sam2ImageModel(config)
    predictor = FakePredictor()
    model._predictor = predictor
    model._torch_dtype = torch.float32

    monkeypatch.setattr(torch, "inference_mode", lambda: nullcontext())
    monkeypatch.setattr(torch, "autocast", lambda *args, **kwargs: nullcontext())

    return model, predictor


def test_predict_keeps_binary_masks_while_returning_low_res_logits(
    sam2_model: tuple[Sam2ImageModel, FakePredictor],
):
    model, predictor = sam2_model

    output = model.predict(
        SegmentationInput(
            model="sam2-image",
            image=IMAGE,
            points=[[[1, 1]]],
            labels=[[1]],
            multimask_output=False,
            return_logits=True,
        )
    )

    assert predictor.predict_calls[0]["return_logits"] is False
    assert output.masks[0][0] == CompressedRLE.from_mask(np.array([[1, 0], [0, 1]], dtype=np.uint8))
    assert output.mask_logits is not None
    assert output.mask_logits.to_numpy().flatten().tolist() == pytest.approx([0.1, 0.2, 0.3, 0.4])
    assert output.mask_logits.shape == [1, 2, 2]


def test_predict_accepts_native_low_res_mask_input_shape(
    sam2_model: tuple[Sam2ImageModel, FakePredictor],
):
    model, predictor = sam2_model

    first_output = model.predict(
        SegmentationInput(
            model="sam2-image",
            image=IMAGE,
            points=[[[1, 1]]],
            labels=[[1]],
            multimask_output=False,
            return_logits=True,
        )
    )

    model.predict(
        SegmentationInput(
            model="sam2-image",
            image=IMAGE,
            points=[[[1, 1], [2, 2]]],
            labels=[[1, 0]],
            mask_input=first_output.mask_logits,
            multimask_output=False,
            return_logits=True,
        )
    )

    mask_input = predictor.predict_calls[1]["mask_input"]
    assert isinstance(mask_input, np.ndarray)
    assert mask_input.shape == (1, 2, 2)


@pytest.mark.parametrize(
    ("call", "levels", "taken"),
    [
        ({}, [[0, 85], [170, 255]], [0, 3000]),
        ({"range": ["1000", 3000]}, [[0, 0], [128, 255]], [1000, 3000]),
    ],
    ids=["on its automatic range", "on the range of the call"],
)
def test_a_value_image_reaches_sam2_in_gray(sam2_model: tuple[Sam2ImageModel, FakePredictor], call, levels, taken):
    model, predictor = sam2_model

    output = model.predict(
        SegmentationInput(
            image=_npy(DEPTH),
            points=[[[1, 1]]],
            labels=[[1]],
            multimask_output=False,
            pixel_values=DEPTH_VALUES,
            **call,
        )
    )

    (image,) = predictor.images
    assert image.mode == "RGB"
    np.testing.assert_array_equal(np.asarray(image), _gray(levels))
    # The answer says the range taken and the size read, its whole numbers as whole numbers.
    assert output.model_dump(mode="json")["media"] == [{"range": taken, "width": 2, "height": 2}]


@pytest.mark.parametrize(
    "payload", [_encoded(_photo(), "JPEG"), _encoded(_photo(), "PNG")], ids=["jpeg", "8-bit color png"]
)
@pytest.mark.parametrize(
    "call", [{}, {"pixel_values": DEPTH_VALUES, "range": [0, 10]}], ids=["alone", "with pixel values and a range"]
)
def test_an_ordinary_image_reaches_sam2_as_with_0_7_1(
    sam2_model: tuple[Sam2ImageModel, FakePredictor], payload: bytes, call
):
    model, predictor = sam2_model

    output = model.predict(
        SegmentationInput(image=payload, points=[[[1, 1]]], labels=[[1]], multimask_output=False, **call)
    )

    (image,) = predictor.images
    expected = Image.open(io.BytesIO(payload)).convert("RGB")  # what 0.7.1 gave the model
    assert image.mode == "RGB" and image.size == expected.size
    assert image.tobytes() == expected.tobytes()
    assert output.media == [ImageRead()]
