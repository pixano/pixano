# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Tests for the Transformers VLM plugin (no weights: the transformers objects are faked)."""

from __future__ import annotations

import base64
import io

import numpy as np
import pytest
import torch
import transformers
from PIL import Image
from pixano_inference_transformers_vlm import TransformersVLMModel, TransformersVLMParams
from pydantic import ValidationError

from pixano_inference.configs import ModelDeploymentConfig, ModelParamsRegistry
from pixano_inference.models.registry import ModelClassRegistry
from pixano_inference.models.vlm import VLMInput
from pixano_inference.plugins import load_plugin_models
from pixano_inference.schemas import ImageRead


def _data_uri() -> str:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 0, 0)).save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


class _Inputs(dict):
    def to(self, device):
        return self


class _FakeProcessor:
    def __init__(self):
        self.calls: dict = {}

    def apply_chat_template(self, messages, add_generation_prompt=False):
        self.calls["template"] = messages
        return "<chat prompt>"

    # Processors take `images` first; the prompt must reach `text`, not `images`.
    def __call__(self, images=None, text=None, **kwargs):
        self.calls["call"] = {"images": images, "text": text, **kwargs}
        return _Inputs(input_ids=torch.tensor([[1, 2, 3, 4]]))

    def decode(self, ids, **kwargs):
        self.calls["decode"] = ids.tolist()
        return "a red square"


class _FakeModel:
    device = torch.device("cpu")

    def generate(self, input_ids, generation_config):
        return torch.cat([input_ids, torch.tensor([[7, 8]])], dim=1)


def _model() -> TransformersVLMModel:
    model = TransformersVLMModel(
        ModelDeploymentConfig(
            name="vlm", capability="vlm", model_class="TransformersVLMModel", model_params={"path": "x"}
        )
    )
    model._processor = _FakeProcessor()
    model._model = _FakeModel()
    return model


def test_entry_point_registers_model_and_params():
    result = load_plugin_models()
    assert "transformers_vlm" in result["loaded"]
    assert ModelClassRegistry.has("TransformersVLMModel")
    assert ModelParamsRegistry.get("TransformersVLMModel") is TransformersVLMParams


def test_params():
    params = TransformersVLMParams(path="llava-hf/llava-1.5-7b-hf", model_type="llava", config={"dtype": "float16"})
    assert params.model_type == "llava"
    assert TransformersVLMParams(path="p").processor_config == {}
    with pytest.raises(ValidationError):
        TransformersVLMParams()


def test_predict_chat_prompt_passes_text_and_images_by_keyword():
    model = _model()
    prompt = [
        {
            "role": "user",
            "content": [
                {"type": "image_url", "image_url": {"url": _data_uri()}},
                {"type": "text", "text": "What is this?"},
            ],
        }
    ]
    out = model.predict(VLMInput(prompt=prompt, max_new_tokens=8))

    calls = model._processor.calls
    assert calls["template"][0]["content"][0] == {"type": "image"}
    assert calls["call"]["text"] == "<chat prompt>"
    assert len(calls["call"]["images"]) == 1 and isinstance(calls["call"]["images"][0], Image.Image)
    assert calls["decode"] == [7, 8]
    assert out.generated_text == "a red square"
    assert (out.usage.prompt_tokens, out.usage.completion_tokens, out.usage.total_tokens) == (4, 2, 6)


def test_predict_decodes_images_uploaded_as_raw_bytes():
    """The binary route hands the model raw image bytes; they decode like any other reference."""
    model = _model()
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), (0, 200, 0)).save(buffer, format="PNG")

    out = model.predict(VLMInput(prompt="describe", images=[buffer.getvalue()], max_new_tokens=8))

    images = model._processor.calls["call"]["images"]
    assert len(images) == 1 and isinstance(images[0], Image.Image)
    assert out.generated_text == "a red square"


def test_string_prompt_requires_images():
    with pytest.raises(ValueError, match="Images must be provided"):
        _model().predict(VLMInput(prompt="describe", max_new_tokens=8))


def test_generic_fallback_uses_image_text_to_text(monkeypatch: pytest.MonkeyPatch):
    loaded = {}

    class _FakeAuto:
        @staticmethod
        def from_pretrained(path, **kwargs):
            loaded["path"] = path
            return "model"

    monkeypatch.setattr(transformers, "AutoModelForImageTextToText", _FakeAuto)
    assert TransformersVLMModel._load_vlm_model("org/smolvlm", None, "cpu", {}) == "model"
    assert loaded["path"] == "org/smolvlm"


def test_discovery_does_not_import_the_framework():
    """Importing the package (what plugin discovery does at startup) must not load torch/transformers."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "import pixano_inference_transformers_vlm\n"
        "print(','.join(m for m in ('torch', 'transformers') if m in sys.modules))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "", f"discovery imported: {result.stdout.strip()}"


# --- The images that the VLM reads: value images in gray, ordinary images as with 0.7.1 ------------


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


def test_a_value_image_of_a_message_reaches_the_vlm_in_gray_on_the_range_of_its_part():
    model = _model()
    prompt = [
        {
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {"url": "data:application/x-npy;base64," + base64.b64encode(_npy(DEPTH)).decode()},
                    "pixel_values": DEPTH_VALUES,
                    "range": ["1000", "3000"],
                },
                {"type": "text", "text": "How far is the wall?"},
            ],
        }
    ]

    out = model.predict(VLMInput(prompt=prompt, max_new_tokens=8))

    calls = model._processor.calls
    assert calls["template"][0]["content"] == [{"type": "image"}, {"type": "text", "text": "How far is the wall?"}]
    (image,) = calls["call"]["images"]
    assert image.mode == "RGB"
    np.testing.assert_array_equal(np.asarray(image), _gray([[0, 0], [128, 255]]))
    assert out.model_dump(mode="json")["media"] == [{"range": [1000, 3000], "width": 2, "height": 2}]


def test_each_image_of_images_is_read_with_its_own_pixel_values_and_range():
    model = _model()
    photo = _photo("PNG")

    out = model.predict(
        VLMInput(
            prompt="describe",
            images=[_npy(DEPTH), photo],
            pixel_values=[DEPTH_VALUES, None],
            range=[None, [0, 10]],
            max_new_tokens=8,
        )
    )

    depth, ordinary = model._processor.calls["call"]["images"]
    np.testing.assert_array_equal(np.asarray(depth), _gray([[0, 85], [170, 255]]))
    assert ordinary.tobytes() == _as_0_7_1(photo)
    assert out.media == [ImageRead(range=(0, 3000), width=2, height=2), ImageRead()]


@pytest.mark.parametrize("payload", [_photo("JPEG"), _photo("PNG")], ids=["jpeg", "8-bit color png"])
def test_an_ordinary_image_of_a_message_reaches_the_vlm_as_with_0_7_1_whatever_its_part_carries(payload):
    model = _model()
    url = "data:image/png;base64," + base64.b64encode(payload).decode()
    part = {"type": "image_url", "image_url": {"url": url}, "pixel_values": DEPTH_VALUES, "range": [0, 10]}

    out = model.predict(VLMInput(prompt=[{"role": "user", "content": [part]}], max_new_tokens=8))

    (image,) = model._processor.calls["call"]["images"]
    assert image.mode == "RGB" and image.tobytes() == _as_0_7_1(payload)
    assert out.media == [ImageRead()]
