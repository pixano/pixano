# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The adapters of external providers, OpenAI-compatible and Gemini, and value images (INF-40, INF-41).

An external provider reads pictures, not numbers. Given a value image, an adapter sends an 8-bit gray PNG of it, of
the size of its file, painted as a preview is (DATA-61) but on its effective range (DATA-63), and it refuses one whose
file holds another type than its pixel values declare, or that cannot be decoded, before any request. An ordinary
image (DATA-62) and a URL pass as they do today.

The server is stubbed with an in-process httpx `MockTransport`, so these run with no network.
"""

import base64
import copy
import io
import json
import threading
from pathlib import Path
from urllib.parse import quote_from_bytes

import httpx
import numpy as np
import PIL.Image
import pytest

from pixano.datasets.pixel_values import PixelValueSpec
from pixano.datasets.value_ranges import automatic_range, holds_value, paint_gray
from pixano.inference.exceptions import InferenceRequestError
from pixano.inference.providers import gemini as gemini_provider
from pixano.inference.providers import openai as openai_provider
from pixano.inference.providers.gemini import GeminiProvider
from pixano.inference.providers.ollama import OllamaProvider
from pixano.inference.providers.openai import LiteLLMProvider, LMStudioProvider, OpenAIProvider, VLLMProvider
from pixano.inference.types import VLMInput
from tests.datasets._value_image_files import BROKEN_NPY, break_npy, pixels_of, save_npy, write_tiff


ASSETS = Path(__file__).parents[1] / "assets"
# A 16-bit depth map that holds the uint16 numbers 1 to 6, in 2 rows of 3, and one of 640 × 480.
SMALL_DEPTH = ASSETS / "depth_images" / "000934.png"
LARGE_DEPTH = ASSETS / "depth_images" / "000067.png"
#: The cases of DATA-60 and DATA-61, which the server, the browser and the model server test against too.
AUTOMATIC_RANGES = json.loads((ASSETS / "value_images" / "automatic_ranges.json").read_text(encoding="utf-8"))
GRAY_LEVELS = json.loads((ASSETS / "value_images" / "gray_levels.json").read_text(encoding="utf-8"))

DEPTH = PixelValueSpec(modality="depth", dtype="uint16", unit="mm")
DEPTH_ON_2_TO_5 = PixelValueSpec(modality="depth", dtype="uint16", unit="mm", default_display_range=(2, 5))
FLOAT_DEPTH = PixelValueSpec(modality="depth", dtype="float32", unit="m")
# DATA-66: a uint64 view whose invalid value is 2⁶⁴ − 1, which a float64 does not tell from 2⁶⁴ − 2, read on a range
# from 2⁵³ − 1, the last whole number that JSON writes as a number, to 2⁵³, the first that it writes as its digits.
LAST_EXACT = 2**53 - 1
FIRST_ROUNDED = 2**53
UINT64_MAX = 2**64 - 1
WIDE = PixelValueSpec(modality="intensity", dtype="uint64", invalid_values=(UINT64_MAX,))

# The numbers 1 to 6 of SMALL_DEPTH: on 2 to 5, 1 is below the range, 3 and 4 fall on the levels 85 and 170, and 6 is
# above it; on 3 to 6, 4 and 5 fall on 85 and 170; on their automatic range, 1 to 6, they lie 51 levels apart.
GRAYS_ON_2_TO_5 = [[0, 0, 85], [170, 255, 255]]
GRAYS_ON_3_TO_6 = [[0, 0, 0], [85, 170, 255]]
GRAYS_ON_1_TO_6 = [[0, 51, 102], [153, 204, 255]]

OPENAI_COMPATIBLE = [OpenAIProvider, VLLMProvider, LMStudioProvider, LiteLLMProvider, OllamaProvider]
EVERY_PROVIDER = [*OPENAI_COMPATIBLE, GeminiProvider]


def _provider(provider_class, handler):
    provider = provider_class(url="http://external.test", api_key="made-up-key")
    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return provider


def _answering(provider_class) -> tuple:
    """A provider whose server answers every call, and the requests that the server gets."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if provider_class is GeminiProvider:
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "A wall."}]}}]})
        return httpx.Response(200, json={"choices": [{"message": {"content": "A wall."}}]})

    return _provider(provider_class, handler), requests


def _vlm(**fields) -> VLMInput:
    return VLMInput(model="a-vlm", prompt=fields.pop("prompt", "How far is the wall?"), **fields)


def _data_uri(mime: str, data: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _npy(pixels: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, pixels)
    return buffer.getvalue()


def _picture(mode: str, image_format: str, size: tuple[int, int] = (8, 6)) -> bytes:
    """An ordinary picture: an 8-bit RGB or gray image of random pixels, as a PNG or a JPEG."""
    width, height = size
    shape = (height, width) if mode == "L" else (height, width, 3)
    pixels = np.random.default_rng(0).integers(0, 256, size=shape, dtype=np.uint8)
    buffer = io.BytesIO()
    PIL.Image.fromarray(pixels).save(buffer, format=image_format)
    return buffer.getvalue()


def _sent_images(request: httpx.Request) -> list[str]:
    """The images of a request, in order: the URL of each image part, or the data URI of a Gemini part."""
    body = json.loads(request.content)
    if "contents" in body:
        inline = [part["inlineData"] for part in body["contents"][0]["parts"] if "inlineData" in part]
        return [_data_uri(data["mimeType"], base64.b64decode(data["data"])) for data in inline]
    return [
        part["image_url"]["url"]
        for message in body["messages"]
        if isinstance(message["content"], list)
        for part in message["content"]
        if part.get("type") == "image_url"
    ]


def _grays(sent: str) -> list[list[int]]:
    """The gray levels of the 8-bit gray PNG of a data URI, in rows."""
    prefix = "data:image/png;base64,"
    assert sent.startswith(prefix), sent[:60]
    with PIL.Image.open(io.BytesIO(base64.b64decode(sent[len(prefix) :]))) as picture:
        assert (picture.format, picture.mode) == ("PNG", "L")
        return np.asarray(picture).tolist()


def _levels(uri: str) -> list[list[int]]:
    """The numbers of an 8-bit gray picture of a data URI, in rows."""
    with PIL.Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1]))) as picture:
        return np.asarray(picture).tolist()


def _number(value: int | float | str, dtype: str) -> int | float:
    """A number of the shared tables as an image of `dtype` holds it, a whole number given as its digits or not."""
    return float(value) if np.dtype(dtype).kind == "f" else int(value)


def _pixels(case: dict) -> np.ndarray:
    return np.array([[_number(value, case["dtype"]) for value in row] for row in case["pixels"]], dtype=case["dtype"])


def _declared(case: dict) -> PixelValueSpec | None:
    return None if case["pixel_values"] is None else PixelValueSpec.model_validate(case["pixel_values"])


def _range(case: dict) -> tuple[int | float, int | float]:
    low, high = (_number(value, case["dtype"]) for value in case["range"])
    return low, high


# --- Value images in gray, on their effective range ---------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", OPENAI_COMPATIBLE)
async def test_an_openai_compatible_provider_gets_a_value_image_in_gray_on_its_range(provider_class):
    """INF-40: a 16-bit depth map goes as an 8-bit gray PNG of its 3 × 2 pixels, painted on the range of the call."""
    provider, requests = _answering(provider_class)

    await provider.vlm(
        _vlm(images=[_data_uri("image/png", SMALL_DEPTH.read_bytes())], pixel_values=[DEPTH], range=[(2, 5)])
    )

    (request,) = requests
    [message] = json.loads(request.content)["messages"]
    assert message["role"] == "user"
    text, image = message["content"]
    assert text == {"type": "text", "text": "How far is the wall?"}
    assert set(image) == {"type", "image_url"} and image["type"] == "image_url"
    assert _grays(image["image_url"]["url"]) == GRAYS_ON_2_TO_5


@pytest.mark.asyncio
async def test_gemini_gets_a_value_image_in_gray_on_its_range():
    """INF-40: Gemini gets the depth map as the inline data of an 8-bit gray PNG, painted on the range of the call."""
    provider, requests = _answering(GeminiProvider)

    await provider.vlm(
        _vlm(images=[_data_uri("image/png", SMALL_DEPTH.read_bytes())], pixel_values=[DEPTH], range=[(2, 5)])
    )

    (request,) = requests
    image, text = json.loads(request.content)["contents"][0]["parts"]
    assert text == {"text": "How far is the wall?"}
    assert image["inlineData"]["mimeType"] == "image/png"
    assert _grays(_data_uri("image/png", base64.b64decode(image["inlineData"]["data"]))) == GRAYS_ON_2_TO_5


@pytest.mark.asyncio
@pytest.mark.parametrize("case", GRAY_LEVELS["cases"], ids=[case["name"] for case in GRAY_LEVELS["cases"]])
async def test_the_gray_follows_the_shared_gray_levels(case):
    """DATA-61: each case of gray_levels.json, as a `.npy` with its pixel values and its range, goes in its grays.

    The model server and the small pictures paint the same grays, every number compared exactly (DATA-66).
    """
    provider, requests = _answering(OpenAIProvider)
    image, declared = _data_uri("application/x-npy", _npy(_pixels(case))), _declared(case)
    if declared is not None and declared.dtype != case["dtype"]:
        # Not with pixel values of another type (INF-41): without them, the grays of the table (DATA-64).
        with pytest.raises(InferenceRequestError):
            await provider.vlm(_vlm(images=[image], pixel_values=[declared], range=[_range(case)]))
        declared = None

    await provider.vlm(_vlm(images=[image], pixel_values=[declared], range=[_range(case)]))

    assert _grays(_sent_images(requests[-1])[0]) == case["grays"]


@pytest.mark.asyncio
async def test_without_a_range_the_picture_takes_the_default_else_the_automatic_range():
    """INF-37, DATA-63: the range of the call, else the default display range of the view, else the automatic range."""
    provider, requests = _answering(OpenAIProvider)
    depth = _data_uri("image/png", SMALL_DEPTH.read_bytes())

    await provider.vlm(
        _vlm(
            images=[depth] * 5,
            pixel_values=[DEPTH_ON_2_TO_5, DEPTH, DEPTH_ON_2_TO_5, None, None],
            range=[None, None, (3, 6), (3, 6), None],
        )
    )

    (request,) = requests
    assert [_grays(sent) for sent in _sent_images(request)] == [
        GRAYS_ON_2_TO_5,  # the default display range of its view
        GRAYS_ON_1_TO_6,  # the automatic range, without one
        GRAYS_ON_3_TO_6,  # the range of the call, before the default
        GRAYS_ON_3_TO_6,  # the range of the call, for a view that declares nothing
        GRAYS_ON_1_TO_6,  # the automatic range, for a view that declares nothing
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", AUTOMATIC_RANGES["cases"], ids=[case["name"] for case in AUTOMATIC_RANGES["cases"]])
async def test_without_a_range_a_value_image_is_painted_on_its_automatic_range(case):
    """DATA-60: each case of automatic_ranges.json, as a `.npy` with its pixel values, is painted on the range of the
    table, the one that the server, the browser and the model server take."""
    provider, requests = _answering(OpenAIProvider)
    pixels, declared = _pixels(case), _declared(case)
    image = _data_uri("application/x-npy", _npy(pixels))
    if declared is not None and declared.dtype != case["dtype"]:
        # Not with pixel values of another type (INF-41): without them, the range of the table (DATA-64).
        with pytest.raises(InferenceRequestError):
            await provider.vlm(_vlm(images=[image], pixel_values=[declared]))
        declared = None

    await provider.vlm(_vlm(images=[image], pixel_values=[declared]))

    expected = paint_gray(pixels, _range(case), holds_value(pixels, declared))
    assert _grays(_sent_images(requests[-1])[0]) == expected.tolist()


UNDECLARED = [
    "16-bit PNG",
    "float32 .npy",
    "float32 TIFF at a path",
    "float32 TIFF at a path as text",
    "percent-encoded .npy",
    ".npy in base64 cut in lines",
    ".npy in bare base64",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", [OpenAIProvider, GeminiProvider])
@pytest.mark.parametrize("given", UNDECLARED)
async def test_an_undeclared_value_image_is_painted_on_its_automatic_range(provider_class, given, tmp_path):
    """DATA-60, DATA-62: a value image needs no declaration. Without pixel values, it goes in gray on its automatic
    range, whatever form the call gives it in."""
    provider, requests = _answering(provider_class)
    floats = pixels_of("float32")
    npy, tiff = _npy(floats), write_tiff(tmp_path / "heat.tif", floats)
    image = {
        "16-bit PNG": _data_uri("image/png", SMALL_DEPTH.read_bytes()),
        "float32 .npy": _data_uri("application/x-npy", npy),
        "float32 TIFF at a path": tiff,
        "float32 TIFF at a path as text": str(tiff),
        "percent-encoded .npy": "data:application/x-npy," + quote_from_bytes(npy),
        ".npy in base64 cut in lines": "data:application/x-npy;base64," + base64.encodebytes(npy).decode("ascii"),
        ".npy in bare base64": base64.b64encode(npy).decode("ascii"),
    }[given]
    on_their_range = paint_gray(floats, automatic_range(floats), holds_value(floats)).tolist()

    await provider.vlm(_vlm(images=[image]))

    (request,) = requests
    assert [_grays(sent) for sent in _sent_images(request)] == [
        GRAYS_ON_1_TO_6 if given == "16-bit PNG" else on_their_range
    ]


@pytest.mark.asyncio
async def test_only_the_value_images_of_a_call_are_painted():
    """INF-40, DATA-62: of a view that declares uint16, a JPEG and an 8-bit gray PNG are ordinary images, and go as
    they are, with the range of the call or not; an 8-bit gray PNG is a value image in a view that declares uint8."""
    provider, requests = _answering(OpenAIProvider)
    photo = _data_uri("image/jpeg", _picture("RGB", "JPEG"))
    gray = _data_uri("image/png", _picture("L", "PNG", size=(3, 2)))
    depth = _data_uri("image/png", SMALL_DEPTH.read_bytes())
    uint8 = PixelValueSpec(modality="intensity", dtype="uint8")

    await provider.vlm(
        _vlm(
            images=[photo, gray, depth, gray],
            pixel_values=[DEPTH, DEPTH, DEPTH, uint8],
            range=[(2, 5), (2, 5), (2, 5), (0, 255)],
        )
    )

    (request,) = requests
    sent_photo, sent_gray, sent_depth, sent_declared_gray = _sent_images(request)
    assert (sent_photo, sent_gray) == (photo, gray)
    assert _grays(sent_depth) == GRAYS_ON_2_TO_5
    # On 0 to 255, each number of 8 bits keeps its level.
    assert _grays(sent_declared_gray) == _levels(gray)


# --- Refusals, before any request --------------------------------------------


# A float32 and a uint8 `.npy`: a `.npy` is a value image whatever its type (DATA-62).
FLOAT32_NPY = _npy(np.arange(6, dtype=np.float32).reshape(2, 3))
UINT8_NPY = _npy(np.arange(6, dtype=np.uint8).reshape(2, 3))
ANOTHER_TYPE = [
    pytest.param("application/x-npy", FLOAT32_NPY, DEPTH, "float32", id="float32-npy-in-a-uint16-view"),
    pytest.param("image/png", SMALL_DEPTH.read_bytes(), FLOAT_DEPTH, "uint16", id="16-bit-png-in-a-float32-view"),
    pytest.param("application/x-npy", UINT8_NPY, DEPTH, "uint8", id="uint8-npy-in-a-uint16-view"),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", EVERY_PROVIDER)
@pytest.mark.parametrize(("mime", "data", "declared", "held"), ANOTHER_TYPE)
async def test_a_value_image_of_another_type_is_refused_before_any_request(provider_class, mime, data, declared, held):
    """INF-41: a value image whose file holds another type than its pixel values declare is refused with 422, the
    message naming the image and both types, and nothing is sent, not even the other images of the call."""
    provider, requests = _answering(provider_class)
    photo = _data_uri("image/jpeg", _picture("RGB", "JPEG"))

    with pytest.raises(InferenceRequestError) as refused:
        await provider.vlm(_vlm(images=[photo, _data_uri(mime, data)], pixel_values=[None, declared]))

    assert (refused.value.status_code, refused.value.code) == (422, "invalid_media")
    assert str(refused.value) == (
        f"'images[1]' holds {held} numbers, and its pixel values declare {declared.dtype}: it is not sent with them. "
        f"Save it as {declared.dtype} numbers, or declare {held}."
    )
    assert requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", [OpenAIProvider, GeminiProvider])
@pytest.mark.parametrize("how", BROKEN_NPY)
async def test_a_npy_whose_header_does_not_read_is_refused(provider_class, how, tmp_path):
    """A `.npy` is a value image, declared or not: one whose header does not read cannot be decoded, and is refused
    with 422 and the reason, before any request."""
    provider, requests = _answering(provider_class)
    broken = break_npy(save_npy(tmp_path / "depth.npy", pixels_of("uint16")), how).read_bytes()

    with pytest.raises(InferenceRequestError) as refused:
        await provider.vlm(_vlm(images=[_data_uri("application/x-npy", broken)]))

    assert (refused.value.status_code, refused.value.code) == (422, "invalid_media")
    assert str(refused.value).startswith("'images[0]' ") and str(refused.value).endswith("save it again")
    assert requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", [OpenAIProvider, GeminiProvider])
@pytest.mark.parametrize("given", ["16-bit PNG cut short", "TIFF compressed with JPEG"])
async def test_a_value_image_that_cannot_be_decoded_is_refused(provider_class, given, tmp_path):
    """A value image whose numbers cannot be decoded is refused with 422, with what keeps them from it and how to save
    it, before any request."""
    provider, requests = _answering(provider_class)
    if given == "16-bit PNG cut short":
        depth = LARGE_DEPTH.read_bytes()
        image, reason = _data_uri("image/png", depth[: len(depth) // 2]), "is a PNG cut short"
    else:
        jpeg_tiff = write_tiff(tmp_path / "depth.tif", pixels_of("uint16"), compression=7).read_bytes()
        image, reason = _data_uri("image/tiff", jpeg_tiff), "is a TIFF compressed with JPEG"

    with pytest.raises(InferenceRequestError) as refused:
        await provider.vlm(_vlm(images=[image], pixel_values=[DEPTH]))

    assert (refused.value.status_code, refused.value.code) == (422, "invalid_media")
    assert str(refused.value).startswith(f"'images[0]' {reason}"), str(refused.value)
    assert requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", EVERY_PROVIDER)
@pytest.mark.parametrize(
    ("fields", "message"),
    [
        pytest.param({"range": [(1, 2)]}, "'range' has 1 values for 2 images.", id="a-range-for-two-images"),
        pytest.param({"pixel_values": DEPTH}, "'pixel_values' must be a list, one per image.", id="not-a-list"),
        pytest.param(
            {"images": None, "pixel_values": [DEPTH]},
            "'pixel_values' goes with the images of the call, and the call has none.",
            id="no-images",
        ),
        pytest.param(
            {"range": [(5, 5), None]},
            "range[0]: Value error, the first number must be below the second, got [5, 5]",
            id="a-range-out-of-order",
        ),
        pytest.param(
            {"range": [None, ("1e3", 5)]},
            "range[1].0: Value error, expected a number, or a whole number as the string of its digits, got '1e3'",
            id="a-number-as-text",
        ),
    ],
)
async def test_pixel_values_and_ranges_that_cannot_go_with_the_images_are_refused_with_422(
    provider_class, fields, message
):
    """INF-30: as the wire of a model server refuses them, before any image is read and any request is sent."""
    provider, requests = _answering(provider_class)
    depth = _data_uri("image/png", SMALL_DEPTH.read_bytes())

    with pytest.raises(InferenceRequestError) as refused:
        await provider.vlm(_vlm(**{"images": [depth, depth], **fields}))

    assert (refused.value.status_code, refused.value.code, str(refused.value)) == (422, "invalid_request", message)
    assert requests == []


# --- The images of a prompt -----------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", OPENAI_COMPATIBLE)
async def test_prompt_image_parts_are_painted_on_their_own_keys_and_the_keys_are_removed(provider_class):
    """INF-38, INF-40: the image of a message goes in gray on the pixel values and the range of its content part, in
    either spelling of the wire, its numbers exact (DATA-66). An external provider gets neither key, and a URL part
    passes as it is. The prompt of the call does not change."""
    provider, requests = _answering(provider_class)
    depth = _data_uri("image/png", SMALL_DEPTH.read_bytes())
    photo_url = "https://example.com/photo.jpg"
    # Compared exactly, 2⁵³ − 1 is black and 2⁵³ white on their range, 2⁶⁴ − 2 above it white, and the invalid 2⁶⁴ − 1
    # black. As float64 numbers, 2⁶⁴ − 2 would be invalid too.
    wide = np.array([[LAST_EXACT, FIRST_ROUNDED], [UINT64_MAX - 1, UINT64_MAX]], dtype=np.uint64)
    prompt = [
        {"role": "system", "content": "You read depth maps."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "How far is the wall?"},
                {"type": "image_url", "image_url": {"url": depth}, "pixel_values": DEPTH.to_json(), "range": [2, 5]},
                {
                    "type": "image_url",
                    "image_url": {"url": depth},
                    "pixel_values": {"modality": "depth", "dtype": "uint16", "defaultDisplayRange": [3, 6]},
                },
                {
                    "type": "image_url",
                    "image_url": {"url": _data_uri("application/x-npy", _npy(wide))},
                    "pixel_values": WIDE.to_json(),
                    "range": [LAST_EXACT, str(FIRST_ROUNDED)],
                },
                {"type": "image_url", "image_url": {"url": depth}},
                {
                    "type": "image_url",
                    "image_url": {"url": photo_url, "detail": "low"},
                    "pixel_values": DEPTH.to_json(),
                    "range": [2, 5],
                },
            ],
        },
    ]
    given = copy.deepcopy(prompt)

    await provider.vlm(_vlm(prompt=prompt))

    (request,) = requests
    system, user = json.loads(request.content)["messages"]
    assert system == {"role": "system", "content": "You read depth maps."}
    text, on_its_range, on_its_default, exact, undeclared, url = user["content"]
    assert text == {"type": "text", "text": "How far is the wall?"}
    assert all(set(part) == {"type", "image_url"} for part in (on_its_range, on_its_default, exact, undeclared, url))
    assert _grays(on_its_range["image_url"]["url"]) == GRAYS_ON_2_TO_5
    assert _grays(on_its_default["image_url"]["url"]) == GRAYS_ON_3_TO_6
    assert _grays(exact["image_url"]["url"]) == [[0, 255], [255, 0]]
    assert _grays(undeclared["image_url"]["url"]) == GRAYS_ON_1_TO_6
    assert url == {"type": "image_url", "image_url": {"url": photo_url, "detail": "low"}}
    assert prompt == given


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", OPENAI_COMPATIBLE)
@pytest.mark.parametrize(
    ("keys", "where"),
    [
        pytest.param({"range": [5, 5]}, "prompt[1].content[1].range: ", id="range-out-of-order"),
        pytest.param({"range": ["1e3", 5]}, "prompt[1].content[1].range.0: ", id="range-number-as-text"),
        pytest.param({"range": [1]}, "prompt[1].content[1].range.1: ", id="range-of-one-number"),
        pytest.param(
            {"pixel_values": {"modality": "depth"}}, "prompt[1].content[1].pixel_values.dtype: ", id="no-dtype"
        ),
        pytest.param(
            {"pixel_values": {"modality": "depth", "dtype": "uint12"}},
            "prompt[1].content[1].pixel_values.dtype: ",
            id="unknown-dtype",
        ),
        pytest.param(
            {"pixel_values": {"modality": "depth", "dtype": "uint16", "invalidValues": ["NaN"]}},
            "prompt[1].content[1].pixel_values.invalidValues.0: ",
            id="invalid-value-as-text",
        ),
    ],
)
@pytest.mark.parametrize("url", ["data", "https://example.com/depth.png"], ids=["data-uri", "url"])
async def test_invalid_pixel_values_or_range_in_a_prompt_part_are_refused_with_422(provider_class, keys, where, url):
    """INF-30: the keys of an image part that cannot be valid are refused as the wire refuses them, with where they
    are, whatever the image is, and nothing is sent."""
    provider, requests = _answering(provider_class)
    image = _data_uri("image/png", SMALL_DEPTH.read_bytes()) if url == "data" else url
    prompt = [
        {"role": "system", "content": "You read depth maps."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "How far?"},
                {"type": "image_url", "image_url": {"url": image}, **keys},
            ],
        },
    ]

    with pytest.raises(InferenceRequestError) as refused:
        await provider.vlm(_vlm(prompt=prompt))

    assert (refused.value.status_code, refused.value.code) == (422, "invalid_request")
    assert str(refused.value).startswith(where), str(refused.value)
    assert requests == []


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", OPENAI_COMPATIBLE)
async def test_a_prompt_image_of_another_type_is_refused_before_any_request(provider_class):
    """INF-41: the image of a message whose file holds another type than the pixel values of its part declare is
    refused with 422, the message naming the part and both types, and nothing is sent."""
    provider, requests = _answering(provider_class)
    prompt = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "How far is the wall?"},
                {
                    "type": "image_url",
                    "image_url": {"url": _data_uri("application/x-npy", FLOAT32_NPY)},
                    "pixel_values": DEPTH.to_json(),
                },
            ],
        }
    ]

    with pytest.raises(InferenceRequestError) as refused:
        await provider.vlm(_vlm(prompt=prompt))

    assert (refused.value.status_code, refused.value.code) == (422, "invalid_media")
    assert str(refused.value) == (
        "'prompt[0].content[1]' holds float32 numbers, and its pixel values declare uint16: it is not sent with them. "
        "Save it as uint16 numbers, or declare float32."
    )
    assert requests == []


# --- The event loop -----------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", EVERY_PROVIDER)
async def test_the_pictures_are_painted_off_the_event_loop(provider_class, monkeypatch):
    """API-89: painting a value image takes time that the event loop of the app does not wait for, since
    `/health/live` and every other route answer on it. An adapter paints the images of the call, and an
    OpenAI-compatible one those of its prompt, in a worker thread, and sends the same pictures."""
    module = gemini_provider if provider_class is GeminiProvider else openai_provider
    painted_in: dict[str, int] = {}

    def on_its_thread(name, paint):
        def recorded(*args, **kwargs):
            painted_in[name] = threading.get_ident()
            return paint(*args, **kwargs)

        return recorded

    monkeypatch.setattr(module, "provider_images", on_its_thread("images", module.provider_images))
    if module is openai_provider:
        monkeypatch.setattr(module, "provider_messages", on_its_thread("messages", module.provider_messages))
    provider, requests = _answering(provider_class)
    depth = _data_uri("image/png", SMALL_DEPTH.read_bytes())

    await provider.vlm(
        _vlm(
            prompt=[{"role": "user", "content": "How far is the wall?"}],
            images=[depth],
            pixel_values=[DEPTH],
            range=[(2, 5)],
        )
    )

    assert set(painted_in) == ({"images"} if module is gemini_provider else {"images", "messages"})
    assert threading.get_ident() not in painted_in.values()
    (request,) = requests
    assert [_grays(sent) for sent in _sent_images(request)] == [GRAYS_ON_2_TO_5]


# --- What does not change ---------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", OPENAI_COMPATIBLE)
@pytest.mark.parametrize("prompt", ["Describe the image.", "messages"], ids=["text", "messages"])
async def test_an_ordinary_image_and_a_url_pass_as_they_do_today(provider_class, prompt, tmp_path):
    """Guard (DATA-62): a JPEG, an 8-bit PNG, a URL, a local file and base64 go as they went before value images, with
    a prompt of text or of messages."""
    provider, requests = _answering(provider_class)
    jpeg = _picture("RGB", "JPEG")
    rgb_png = _data_uri("image/png", _picture("RGB", "PNG"))
    gray_png = _data_uri("image/png", _picture("L", "PNG"))
    photo_url = "http://example.com/photo.jpg"
    path = tmp_path / "photo.jpg"
    path.write_bytes(jpeg)
    small = base64.b64encode(_picture("RGB", "PNG", size=(1, 1))).decode("ascii")
    images = [_data_uri("image/jpeg", jpeg), rgb_png, gray_png, photo_url, str(path), small]
    messages = [
        {"role": "system", "content": "You describe images."},
        {"role": "user", "content": "Describe the image."},
    ]

    await provider.vlm(VLMInput(model="a-vlm", prompt=prompt if prompt != "messages" else messages, images=images))

    (request,) = requests
    sent = json.loads(request.content)["messages"]
    image_parts = [
        {"type": "image_url", "image_url": {"url": url}}
        for url in (
            _data_uri("image/jpeg", jpeg),
            rgb_png,
            gray_png,
            photo_url,
            _data_uri("image/jpeg", jpeg),  # the file, under the type of its name
            f"data:image/jpeg;base64,{small}",  # base64, as a JPEG
        )
    ]
    user = {"role": "user", "content": [{"type": "text", "text": "Describe the image."}, *image_parts]}
    assert sent == ([user] if prompt != "messages" else [messages[0], user])
    assert messages[1] == {"role": "user", "content": "Describe the image."}


@pytest.mark.asyncio
async def test_gemini_gets_an_ordinary_file_a_url_and_base64_as_today(tmp_path):
    """Guard (DATA-62): Gemini gets a local file, a URL and base64 as it got them before value images."""
    provider, requests = _answering(GeminiProvider)
    jpeg = _picture("RGB", "JPEG")
    path = tmp_path / "photo.jpg"
    path.write_bytes(jpeg)
    small = base64.b64encode(_picture("RGB", "PNG", size=(1, 1))).decode("ascii")

    await provider.vlm(
        VLMInput(
            model="a-vlm", prompt="Describe the image.", images=[str(path), "http://example.com/photo.jpg", small]
        )
    )

    (request,) = requests
    assert json.loads(request.content)["contents"][0]["parts"] == [
        {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")}},
        {"inlineData": {"mimeType": "image/jpeg", "data": "http://example.com/photo.jpg"}},
        {"inlineData": {"mimeType": "image/jpeg", "data": small}},
        {"text": "Describe the image."},
    ]


@pytest.mark.asyncio
async def test_gemini_reads_a_data_uri():
    """Gemini gets an image given as a data URI, as the images of a dataset come, as its type and its base64 data,
    whatever its length: before, the URI went whole, as the data of a JPEG, or did not go."""
    provider, requests = _answering(GeminiProvider)
    png, jpeg = _picture("RGB", "PNG"), _picture("RGB", "JPEG")
    # Longer than the longest path a system takes: the test of a path used to fail on it.
    large = _picture("RGB", "PNG", size=(128, 128))
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="2" height="2"/>'

    await provider.vlm(
        VLMInput(
            model="a-vlm",
            prompt="Describe the images.",
            images=[
                _data_uri("image/png", png),
                _data_uri("image/png", large),
                _data_uri("image/jpeg", jpeg),
                "data:image/svg+xml," + quote_from_bytes(svg),
            ],
        )
    )

    (request,) = requests
    assert json.loads(request.content)["contents"][0]["parts"] == [
        {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(png).decode("ascii")}},
        {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(large).decode("ascii")}},
        {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(jpeg).decode("ascii")}},
        # Percent-encoded data goes in base64.
        {"inlineData": {"mimeType": "image/svg+xml", "data": base64.b64encode(svg).decode("ascii")}},
        {"text": "Describe the images."},
    ]
