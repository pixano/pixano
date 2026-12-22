# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Tests for the vLLM plugin.

vLLM needs Linux and a GPU, so these tests substitute a fake ``vllm`` module that mirrors the
parts of its API the model uses.
"""

from __future__ import annotations

import base64
import copy
import io
import sys
import types
from types import SimpleNamespace
from typing import Any

import msgspec
import numpy as np
import pytest
from PIL import Image
from pixano_inference_vllm import VLLMVLMModel, VLLMVLMParams
from pydantic import ValidationError

from pixano_inference.configs import ModelDeploymentConfig, ModelParamsRegistry
from pixano_inference.models.registry import ModelClassRegistry
from pixano_inference.models.vlm import VLMInput
from pixano_inference.plugins import load_plugin_models
from pixano_inference.schemas import ImageRead
from pixano_inference.utils.media_security import MediaPolicy


class _SamplingParams(msgspec.Struct):
    temperature: float = 1.0
    max_tokens: int = 16


class _FakeLLM:
    instances: list[_FakeLLM] = []

    def __init__(self, model, **kwargs):
        # vllm.LLM forwards unknown kwargs to EngineArgs, which has no `device` field.
        if "device" in kwargs:
            raise TypeError("EngineArgs.__init__() got an unexpected keyword argument 'device'")
        self.model = model
        self.kwargs = kwargs
        self.chat_calls: list[dict] = []
        _FakeLLM.instances.append(self)

    def chat(self, messages, sampling_params=None, use_tqdm=True):
        self.chat_calls.append({"messages": messages, "sampling_params": sampling_params})
        output = SimpleNamespace(text="two cats", token_ids=[5, 6, 7])
        return [SimpleNamespace(prompt_token_ids=[1, 2], outputs=[output])]


@pytest.fixture
def fake_vllm(monkeypatch: pytest.MonkeyPatch):
    module: Any = types.ModuleType("vllm")
    module.LLM = _FakeLLM
    module.SamplingParams = _SamplingParams
    monkeypatch.setitem(sys.modules, "vllm", module)
    _FakeLLM.instances.clear()
    return module


def _model(**params) -> VLLMVLMModel:
    return VLLMVLMModel(
        ModelDeploymentConfig(
            name="vllm", capability="vlm", model_class="VLLMVLMModel", model_params={"path": "org/model", **params}
        )
    )


def test_entry_point_registers_model_and_params():
    result = load_plugin_models()
    assert "vllm_vlm" in result["loaded"]
    assert ModelClassRegistry.has("VLLMVLMModel")
    assert ModelParamsRegistry.get("VLLMVLMModel") is VLLMVLMParams


def test_params():
    assert VLLMVLMParams(path="p").config == {}
    with pytest.raises(ValidationError):
        VLLMVLMParams()


def test_load_model_forwards_config_without_device(fake_vllm):
    model = _model(config={"max_model_len": 4096}, processor_config={"mm_processor_kwargs": {"fps": 1}})
    model.load_model()
    llm = _FakeLLM.instances[-1]
    assert llm.model == "org/model"
    assert llm.kwargs == {"max_model_len": 4096, "mm_processor_kwargs": {"fps": 1}, "tensor_parallel_size": 1}


def test_predict(fake_vllm):
    model = _model()
    model.load_model()
    messages = [{"role": "user", "content": [{"type": "text", "text": "How many cats?"}]}]
    out = model.predict(VLMInput(prompt=messages, max_new_tokens=32, temperature=0.2))

    call = _FakeLLM.instances[-1].chat_calls[-1]
    assert call["messages"] == messages
    assert (call["sampling_params"].temperature, call["sampling_params"].max_tokens) == (0.2, 32)
    assert out.generated_text == "two cats"
    assert (out.usage.prompt_tokens, out.usage.completion_tokens, out.usage.total_tokens) == (2, 3, 5)
    assert out.generation_config == {"temperature": 0.2, "max_tokens": 32}


def test_predict_rejects_string_prompt_and_separate_images(fake_vllm):
    model = _model()
    model.load_model()
    with pytest.raises(ValueError, match="chat template"):
        model.predict(VLMInput(prompt="hi", max_new_tokens=4))
    with pytest.raises(ValueError, match="images should be passed in the prompt"):
        model.predict(VLMInput(prompt=[{"role": "user", "content": []}], images=["x"], max_new_tokens=4))


def test_discovery_does_not_import_the_framework():
    """Importing the package (what plugin discovery does at startup) must not load torch/vllm."""
    import subprocess
    import sys

    code = (
        "import sys\n"
        "import pixano_inference_vllm\n"
        "print(','.join(m for m in ('torch', 'vllm') if m in sys.modules))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "", f"discovery imported: {result.stdout.strip()}"


# --- The images that vLLM gets: value images in gray, ordinary images as with 0.7.1 ----------------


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


def _data_uri(payload: bytes, media_type: str) -> str:
    return f"data:{media_type};base64," + base64.b64encode(payload).decode()


def _gray(levels: list[list[int]]) -> np.ndarray:
    """The pixels of the RGB image of gray levels that a model made for photos reads."""
    return np.repeat(np.array(levels, dtype=np.uint8)[..., None], 3, axis=-1)


DEPTH = np.array([[0, 1000], [2000, 3000]], dtype=np.uint16)
DEPTH_VALUES = {"modality": "depth", "dtype": "uint16", "unit": "mm"}


def _sent_messages() -> list[dict]:
    return _FakeLLM.instances[-1].chat_calls[-1]["messages"]


def test_a_value_image_of_a_message_reaches_vllm_in_gray_and_an_ordinary_one_as_it_came(fake_vllm):
    model = _model()
    model.load_model()
    value_part = {
        "type": "image_url",
        "image_url": {"url": _data_uri(_npy(DEPTH), "application/x-npy"), "detail": "high"},
        "pixel_values": DEPTH_VALUES,
        "range": ["1000", 3000],
    }
    photo_part = {"type": "image_url", "image_url": {"url": _data_uri(_photo("JPEG"), "image/jpeg")}}
    messages = [{"role": "user", "content": [value_part, photo_part, {"type": "text", "text": "How far?"}]}]
    call = copy.deepcopy(messages)

    out = model.predict(VLMInput(prompt=messages, max_new_tokens=8))

    gray_part, ordinary_part, text_part = _sent_messages()[0]["content"]
    # vLLM gets the gray image as a PNG, and no key that it does not know.
    assert set(gray_part) == {"type", "image_url"} and gray_part["image_url"]["detail"] == "high"
    url = gray_part["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    image = Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1])))
    assert image.mode == "RGB"
    np.testing.assert_array_equal(np.asarray(image), _gray([[0, 0], [128, 255]]))
    # It reads the ordinary image itself, from the same URL as with 0.7.1.
    assert ordinary_part == photo_part
    assert text_part == {"type": "text", "text": "How far?"}
    assert messages == call  # the prompt of the call is left as it is
    assert out.model_dump(mode="json")["media"] == [
        {"range": [1000, 3000], "width": 2, "height": 2},
        {"range": None, "width": None, "height": None},
    ]


@pytest.mark.parametrize(
    ("payload", "media_type"), [(_photo("JPEG"), "image/jpeg"), (_photo("PNG"), "image/png")], ids=["jpeg", "png"]
)
def test_an_ordinary_image_reaches_vllm_as_with_0_7_1_whatever_its_part_carries(fake_vllm, payload, media_type):
    model = _model()
    model.load_model()
    url = _data_uri(payload, media_type)
    part = {"type": "image_url", "image_url": {"url": url}, "pixel_values": DEPTH_VALUES, "range": [0, 10]}

    out = model.predict(VLMInput(prompt=[{"role": "user", "content": [part]}], max_new_tokens=8))

    (sent,) = _sent_messages()[0]["content"]
    assert sent == {"type": "image_url", "image_url": {"url": url}}
    assert out.media == [ImageRead()]


@pytest.mark.parametrize(
    "image_url",
    [{"url": "file:///data/frames/00001.png"}, "https://example.com/00001.png"],
    ids=["a file url, without media roots", "a part of another shape"],
)
def test_a_part_that_the_media_policy_does_not_read_is_left_to_vllm_as_with_0_7_1(fake_vllm, monkeypatch, image_url):
    """vLLM reads a ``file:`` URL under its own ``allowed_local_media_path``, and accepts or refuses another shape."""
    monkeypatch.setattr("pixano_inference.utils.media_security._ACTIVE_POLICY", MediaPolicy())
    model = _model()
    model.load_model()
    part = {"type": "image_url", "image_url": image_url}

    out = model.predict(VLMInput(prompt=[{"role": "user", "content": [part]}], max_new_tokens=8))

    assert _sent_messages()[0]["content"] == [part]
    assert out.media == [ImageRead()]


def test_a_value_image_of_another_type_than_its_part_declares_never_reaches_vllm(fake_vllm):
    model = _model()
    model.load_model()
    part = {
        "type": "image_url",
        "image_url": {"url": _data_uri(_npy(DEPTH), "application/x-npy")},
        "pixel_values": {**DEPTH_VALUES, "dtype": "float32"},
    }

    with pytest.raises(ValueError, match="uint16"):
        model.predict(VLMInput(prompt=[{"role": "user", "content": [part]}], max_new_tokens=8))
    assert _FakeLLM.instances[-1].chat_calls == []


# --- Each image is read once, under the media policy, and vLLM gets the bytes that the server read ---


@pytest.fixture
def media_root(monkeypatch: pytest.MonkeyPatch, tmp_path) -> Any:
    """The default media policy, with ``tmp_path`` as its media root."""
    root = tmp_path.resolve()
    monkeypatch.setattr("pixano_inference.utils.media_security._ACTIVE_POLICY", MediaPolicy(media_roots=(root,)))
    return root


def _decoded(url: str) -> bytes:
    """The bytes of a base64 ``data:`` URI."""
    header, payload = url.split(",", 1)
    assert header.startswith("data:") and header.endswith(";base64")
    return base64.b64decode(payload)


class _Fetches:
    """Stands in for ``fetch_url_bytes``: answers the bytes of each URL, and records each fetch."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self.urls: list[str] = []

    def __call__(self, url: str, *, max_bytes: int, policy: MediaPolicy) -> bytes:
        assert max_bytes == policy.max_image_bytes  # the byte cap of the media policy
        self.urls.append(url)
        return self.files[url]


def test_an_image_at_a_url_is_fetched_once_and_vllm_gets_the_bytes_that_the_server_read(fake_vllm, monkeypatch):
    photo = _photo("JPEG")
    fetches = _Fetches({"https://example.com/photo.jpg": photo, "https://example.com/depth.npy": _npy(DEPTH)})
    monkeypatch.setattr("pixano_inference_vllm.model.fetch_url_bytes", fetches)
    model = _model()
    model.load_model()
    parts = [
        {"type": "image_url", "image_url": {"url": "https://example.com/photo.jpg"}},
        {
            "type": "image_url",
            "image_url": {"url": "https://example.com/depth.npy"},
            "pixel_values": DEPTH_VALUES,
            "range": [1000, 3000],
        },
    ]

    out = model.predict(VLMInput(prompt=[{"role": "user", "content": parts}], max_new_tokens=8))

    assert fetches.urls == ["https://example.com/photo.jpg", "https://example.com/depth.npy"]  # once each
    ordinary, gray = _sent_messages()[0]["content"]
    # vLLM decodes the very bytes of the photo, as it decoded those that it fetched itself in 0.7.1.
    assert ordinary == {"type": "image_url", "image_url": {"url": ordinary["image_url"]["url"]}}
    assert ordinary["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert _decoded(ordinary["image_url"]["url"]) == photo
    assert gray["image_url"]["url"].startswith("data:image/png;base64,")
    image = Image.open(io.BytesIO(_decoded(gray["image_url"]["url"])))
    np.testing.assert_array_equal(np.asarray(image), _gray([[0, 0], [128, 255]]))
    assert out.model_dump(mode="json")["media"] == [
        {"range": None, "width": None, "height": None},
        {"range": [1000, 3000], "width": 2, "height": 2},
    ]


@pytest.mark.parametrize(
    ("url", "payload", "policy", "message"),
    [
        ("http://10.0.0.5/photo.jpg", None, MediaPolicy(), "blocked address"),
        (
            "https://example.com/photo.jpg",
            _photo("JPEG"),
            MediaPolicy(allowed_image_formats=frozenset({"PNG"})),
            "Image format JPEG is not allowed",
        ),
        ("https://example.com/photo.png", _photo("PNG"), MediaPolicy(max_image_pixels=100), "too large to decode"),
    ],
    ids=["a blocked host", "a format that the policy does not allow", "an image over the pixel cap"],
)
def test_an_ordinary_image_that_the_media_policy_refuses_fails_the_call(
    fake_vllm, monkeypatch, url, payload, policy, message
):
    """0.7.1 left these images to vLLM. The server now reads each one under its media policy (INF-33, INF-34).

    The blocked host goes through ``fetch_url_bytes`` itself, which refuses a private address before any
    connection; the byte cap is the one that the model hands to it (``_Fetches``).
    """
    monkeypatch.setattr("pixano_inference.utils.media_security._ACTIVE_POLICY", policy)
    if payload is not None:
        monkeypatch.setattr("pixano_inference_vllm.model.fetch_url_bytes", _Fetches({url: payload}))
    model = _model()
    model.load_model()
    part = {"type": "image_url", "image_url": {"url": url}}

    with pytest.raises(ValueError, match=message):
        model.predict(VLMInput(prompt=[{"role": "user", "content": [part]}], max_new_tokens=8))
    assert _FakeLLM.instances[-1].chat_calls == []


def test_a_file_url_under_the_media_roots_is_read_as_the_other_urls(fake_vllm, media_root):
    photo = _photo("PNG")
    (media_root / "photo.png").write_bytes(photo)
    (media_root / "depth.npy").write_bytes(_npy(DEPTH))
    model = _model()
    model.load_model()
    parts = [
        {"type": "image_url", "image_url": {"url": (media_root / "depth.npy").as_uri()}, "pixel_values": DEPTH_VALUES},
        {"type": "image_url", "image_url": {"url": (media_root / "photo.png").as_uri()}},
    ]

    out = model.predict(VLMInput(prompt=[{"role": "user", "content": parts}], max_new_tokens=8))

    gray, ordinary = _sent_messages()[0]["content"]
    image = Image.open(io.BytesIO(_decoded(gray["image_url"]["url"])))
    np.testing.assert_array_equal(np.asarray(image), _gray([[0, 85], [170, 255]]))  # on its automatic range
    assert ordinary["image_url"]["url"].startswith("data:image/png;base64,")
    assert _decoded(ordinary["image_url"]["url"]) == photo
    assert out.model_dump(mode="json")["media"] == [
        {"range": [0, 3000], "width": 2, "height": 2},
        {"range": None, "width": None, "height": None},
    ]


@pytest.mark.parametrize("where", ["outside the media roots", "on another host"])
def test_another_file_url_is_left_to_vllm_as_with_0_7_1(fake_vllm, media_root, tmp_path_factory, where):
    if where == "outside the media roots":
        outside = tmp_path_factory.mktemp("outside") / "depth.npy"
        outside.write_bytes(_npy(DEPTH))
        url = outside.as_uri()
    else:  # the path is under the media roots, of another machine
        (media_root / "depth.npy").write_bytes(_npy(DEPTH))
        url = "file://storage" + (media_root / "depth.npy").as_posix()
    model = _model()
    model.load_model()
    part = {"type": "image_url", "image_url": {"url": url}, "pixel_values": DEPTH_VALUES}

    out = model.predict(VLMInput(prompt=[{"role": "user", "content": [part]}], max_new_tokens=8))

    # vLLM reads it under its own allowed_local_media_path, without the keys that it does not know.
    assert _sent_messages()[0]["content"] == [{"type": "image_url", "image_url": {"url": url}}]
    assert out.media == [ImageRead()]
