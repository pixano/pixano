# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Tests for the Grounding DINO plugin (no weights: the transformers objects are faked)."""

from __future__ import annotations

import base64
import io

import numpy as np
import pytest
import torch
from PIL import Image
from pixano_inference_grounding_dino import GroundingDINOModel, GroundingDINOParams
from pydantic import ValidationError

from pixano_inference.configs import ModelDeploymentConfig, ModelParamsRegistry
from pixano_inference.models.detection import DetectionInput
from pixano_inference.models.registry import ModelClassRegistry
from pixano_inference.plugins import load_plugin_models
from pixano_inference.schemas import ImageRead


def _data_uri(size=(32, 16)) -> str:
    buffer = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


class _Inputs(dict):
    """Stand-in for a ``BatchFeature``: a dict with attribute access and ``.to()``."""

    def __getattr__(self, name):
        return self[name]

    def to(self, device):
        return self


class _FakeProcessor:
    def __init__(self):
        self.calls: dict = {}

    def __call__(self, images=None, text=None, **kwargs):
        self.calls["call"] = {"images": images, "text": text, **kwargs}
        return _Inputs(input_ids=torch.tensor([[1, 2, 3]]), pixel_values=torch.zeros(1))

    # Mirrors the transformers >= 4.51 signature: no `box_threshold`, no **kwargs.
    def post_process_grounded_object_detection(
        self, outputs, input_ids=None, threshold=0.25, text_threshold=0.25, target_sizes=None, text_labels=None
    ):
        self.calls["post"] = {"threshold": threshold, "text_threshold": text_threshold, "target_sizes": target_sizes}
        return [
            {
                "boxes": torch.tensor([[1.4, 2.6, 10.0, 12.2]]),
                "scores": torch.tensor([0.75]),
                "text_labels": ["cat"],
            }
        ]


class _FakeModel:
    device = torch.device("cpu")

    def __call__(self, **inputs):
        return object()


def _model() -> GroundingDINOModel:
    model = GroundingDINOModel(
        ModelDeploymentConfig(
            name="gd", capability="detection", model_class="GroundingDINOModel", model_params={"path": "x"}
        )
    )
    model._processor = _FakeProcessor()
    model._model = _FakeModel()
    return model


def test_entry_point_registers_model_and_params():
    result = load_plugin_models()
    assert "grounding_dino" in result["loaded"]
    assert ModelClassRegistry.has("GroundingDINOModel")
    assert ModelParamsRegistry.get("GroundingDINOModel") is GroundingDINOParams


def test_params():
    assert GroundingDINOParams(path="IDEA-Research/grounding-dino-tiny").config == {}
    with pytest.raises(ValidationError):
        GroundingDINOParams()


def test_predict_maps_thresholds_and_text_labels():
    model = _model()
    out = model.predict(
        DetectionInput(image=_data_uri(), classes=["cat", "dog"], box_threshold=0.4, text_threshold=0.3)
    )
    calls = model._processor.calls
    assert calls["call"]["text"] == "cat. dog"
    assert isinstance(calls["call"]["images"], Image.Image)
    assert calls["post"]["threshold"] == 0.4
    assert calls["post"]["text_threshold"] == 0.3
    assert calls["post"]["target_sizes"] == [(16, 32)]
    assert out.boxes == [[1, 3, 10, 12]]
    assert out.scores == pytest.approx([0.75])
    assert out.classes == ["cat"]


def test_predict_requires_classes():
    with pytest.raises(ValueError, match="requires 'classes'"):
        _model().predict(DetectionInput(image=_data_uri(), classes=None))


def test_discovery_does_not_import_the_framework():
    """Importing the package (what plugin discovery does at startup) must not load torch/transformers."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "import pixano_inference_grounding_dino\n"
        "print(','.join(m for m in ('torch', 'transformers') if m in sys.modules))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "", f"discovery imported: {result.stdout.strip()}"


# --- The image that Grounding DINO reads: a value image in gray, an ordinary one as with 0.7.1 -----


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


DEPTH = np.array([[0, 1000], [2000, 3000]], dtype=np.uint16)
DEPTH_VALUES = {"modality": "depth", "dtype": "uint16", "unit": "mm"}


@pytest.mark.parametrize(
    ("call", "levels", "taken"),
    [
        ({}, [[0, 85], [170, 255]], [0, 3000]),
        ({"range": [1000, 3000]}, [[0, 0], [128, 255]], [1000, 3000]),
    ],
    ids=["on its automatic range", "on the range of the call"],
)
def test_a_value_image_reaches_grounding_dino_in_gray(call, levels, taken):
    model = _model()
    image = "data:application/x-npy;base64," + base64.b64encode(_npy(DEPTH)).decode()

    out = model.predict(DetectionInput(image=image, classes=["person"], pixel_values=DEPTH_VALUES, **call))

    received = model._processor.calls["call"]["images"]
    assert received.mode == "RGB"
    np.testing.assert_array_equal(np.asarray(received), _gray(levels))
    assert model._processor.calls["post"]["target_sizes"] == [(2, 2)]
    assert out.model_dump(mode="json")["media"] == [{"range": taken, "width": 2, "height": 2}]


@pytest.mark.parametrize("payload", [_photo("JPEG"), _photo("PNG")], ids=["jpeg", "8-bit color png"])
@pytest.mark.parametrize(
    "call", [{}, {"pixel_values": DEPTH_VALUES, "range": [0, 10]}], ids=["alone", "with pixel values and a range"]
)
def test_an_ordinary_image_reaches_grounding_dino_as_with_0_7_1(payload, call):
    model = _model()

    out = model.predict(DetectionInput(image=payload, classes=["person"], **call))

    received = model._processor.calls["call"]["images"]
    assert received.tobytes() == Image.open(io.BytesIO(payload)).convert("RGB").tobytes()
    assert out.media == [ImageRead()]
