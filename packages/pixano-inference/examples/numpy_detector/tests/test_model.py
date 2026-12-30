# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Tests for the numpy-only example detector."""

import base64
import io

import numpy as np
import pytest
from PIL import Image
from pixano_numpy_detector import NumpyDetector, NumpyDetectorParams
from pydantic import ValidationError

from pixano_inference.configs import ModelConfig
from pixano_inference.models import DetectionInput, DetectionInterface
from pixano_inference.plugins import load_plugin_models
from pixano_inference.schemas import ImageRead


def _image_with_square() -> str:
    image = Image.new("RGB", (64, 64), (255, 255, 255))
    image.paste((0, 0, 0), (10, 20, 30, 40))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


def test_discovered_through_its_entry_point():
    assert "numpy_detector" in load_plugin_models()["loaded"]


def test_params_defaults_and_validation():
    config = ModelConfig(name="np", model_class="NumpyDetector")
    assert config.to_deployment_config().model_params == {"path": "numpy-detector", "threshold": 20}
    with pytest.raises(ValidationError):
        NumpyDetectorParams(threshold=-1)


def test_detects_the_foreground_box():
    model = NumpyDetector(ModelConfig(name="np", model_class="NumpyDetector").to_deployment_config())
    model.load_model()
    out = model.predict(DetectionInput(image=_image_with_square()))
    assert out.boxes == [[10, 20, 29, 39]]
    assert out.classes == ["object"]


def test_describes_itself_as_a_closed_vocabulary_detector():
    model = NumpyDetector(ModelConfig(name="np", model_class="NumpyDetector").to_deployment_config())

    assert model.interface == DetectionInterface(
        classes="closed", class_names=["object"], outputs=["box", "score", "class"]
    )
    assert model.interface.model_dump(by_alias=True)["classNames"] == ["object"]


def _detector() -> NumpyDetector:
    model = NumpyDetector(ModelConfig(name="np", model_class="NumpyDetector").to_deployment_config())
    model.load_model()
    return model


def _npy(array: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, array, allow_pickle=False)
    return buffer.getvalue()


def _png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


DEPTH_VALUES = {"modality": "depth", "dtype": "uint16", "unit": "mm"}


def test_reads_a_value_image_in_gray():
    # A depth map: a square at 3000 mm before a wall at 1000 mm, the ends of its automatic range.
    depth = np.full((64, 64), 1000, dtype=np.uint16)
    depth[20:40, 10:30] = 3000
    levels = np.where(depth == 3000, 255, 0).astype(np.uint8)  # its gray image: the wall black, the square white
    model = _detector()

    out = model.predict(DetectionInput(image=_npy(depth), pixel_values=DEPTH_VALUES))
    on_gray = model.predict(DetectionInput(image=_png(Image.fromarray(levels).convert("RGB"))))

    assert (out.boxes, out.scores) == (on_gray.boxes, on_gray.scores) == ([[10, 20, 29, 39]], [0.0977])
    assert out.media == [ImageRead(range=(1000, 3000), width=64, height=64)]
    # On a range that the whole image is above, every pixel is white: nothing stands out.
    assert model.predict(DetectionInput(image=_npy(depth), range=[0, 500])).boxes == []


def test_reads_an_ordinary_image_as_with_0_7_1_whatever_the_call_carries():
    out = _detector().predict(DetectionInput(image=_image_with_square(), pixel_values=DEPTH_VALUES, range=[0, 10]))

    assert out.boxes == [[10, 20, 29, 39]]
    assert out.media == [ImageRead()]
