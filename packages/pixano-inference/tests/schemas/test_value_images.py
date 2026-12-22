# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""The value images on the wire: the pixel values of a view (DATA-62), the ranges, and exact numbers (DATA-66)."""

from __future__ import annotations

import copy
import json

import numpy as np
import pytest
from pydantic import ValidationError

from pixano_inference.client import PixanoInferenceClient
from pixano_inference.schemas import (
    DetectionOutput,
    DetectionRequest,
    EmbeddingRequest,
    ImageRead,
    PixelValues,
    SegmentationRequest,
    TrackingOutput,
    TrackingRequestV1,
    VLMRequest,
)
from pixano_inference.utils.value_images import as_pixel_values, as_range


BIG = 2**64 - 1  # beyond 2⁵³ - 1: a JSON reader of 64-bit floats would round it to 2⁶⁴
DEPTH = {"modality": "depth", "dtype": "uint16", "unit": "mm", "scale": 0.001, "validRange": [200, 10000]}


# --- The pixel values of a view (DATA-62) --------------------------------------------------------


def test_pixel_values_take_the_fields_of_a_view_in_both_cases():
    camel = PixelValues.model_validate({**DEPTH, "invalidValues": [0, 65535], "defaultDisplayRange": [200, 5000]})
    snake = PixelValues(
        modality="depth",
        dtype="uint16",
        unit="mm",
        scale=0.001,
        valid_range=(200, 10000),
        invalid_values=[0, 65535],
        default_display_range=(200, 5000),
    )

    assert camel == snake
    assert camel.offset == 0.0 and camel.valid_range == (200, 10000)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"dtype": "float128"}, "must be one of"),
        ({"dtype": "<u2"}, "must be one of"),
        ({"modality": "depth map"}, "one word"),
        ({"scale": 0}, "must not be 0"),
        ({"validRange": [10000, 200]}, "below the second"),
        ({"defaultDisplayRange": [5, 5]}, "below the second"),
        ({"invalidValues": [65536]}, "cannot hold the invalid value 65536"),
        ({"invalidValues": [-1]}, "cannot hold the invalid value -1"),
        ({"invalidValues": [1.5]}, "cannot hold the invalid value 1.5"),
        ({"invalidValues": ["nan"]}, "whole number as the string of its digits"),
        ({"offset": float("inf")}, "finite number"),
        ({"scale": True}, "expected a number"),
        ({"colormap": "viridis"}, "Extra inputs are not permitted"),
    ],
)
def test_pixel_values_refuse_what_a_view_cannot_declare(change, message):
    with pytest.raises(ValidationError, match=message):
        PixelValues.model_validate({**DEPTH, **change})


def test_an_invalid_value_must_fit_a_float_type():
    PixelValues(modality="depth", dtype="float16", invalid_values=[65504])

    with pytest.raises(ValidationError, match="cannot hold"):
        PixelValues(modality="depth", dtype="float16", invalid_values=[1e6])


def test_a_whole_number_beyond_any_float_is_refused():
    with pytest.raises(ValidationError, match="too large"):
        PixelValues(modality="count", dtype="uint64", valid_range=(0, 10**400))


# --- Exact numbers (DATA-66) ---------------------------------------------------------------------


def test_a_whole_number_stays_whole_and_one_beyond_2_53_is_written_as_a_string():
    pixel_values = PixelValues(
        modality="count",
        dtype="uint64",
        valid_range=(0, str(2**60)),
        invalid_values=[str(BIG), np.uint64(7)],
        default_display_range=(np.int64(-(2**53)), 2**53 - 1),
    )

    assert pixel_values.invalid_values == [BIG, 7] and type(pixel_values.invalid_values[1]) is int
    assert pixel_values.model_dump()["invalid_values"] == [BIG, 7]
    written = pixel_values.model_dump(mode="json", by_alias=True)
    assert written["validRange"] == [0, str(2**60)]
    assert written["invalidValues"] == [str(BIG), 7]
    assert written["defaultDisplayRange"] == [str(-(2**53)), 2**53 - 1]
    assert written["scale"] == 1.0 and written["offset"] == 0.0
    # Read back, the strings are the same whole numbers.
    assert PixelValues.model_validate_json(pixel_values.model_dump_json(by_alias=True)) == pixel_values


@pytest.mark.parametrize("written", ["1.5", "1e3", " 7", "0x10", "+7", ""])
def test_only_a_string_of_decimal_digits_reads_as_a_number(written):
    with pytest.raises(ValidationError, match="string of its digits"):
        DetectionRequest(model="m", image="x.png", range=(0, written))


def test_a_request_carries_its_range_and_pixel_values_to_the_model_exactly():
    request = DetectionRequest.model_validate(
        {
            "model": "m",
            "image": "data:application/x-npy;base64,AAAA",
            "pixelValues": {"modality": "count", "dtype": "uint64", "invalidValues": [str(BIG)]},
            "range": [str(BIG - 1), str(BIG)],
        }
    )

    body = PixanoInferenceClient._json_body(request)  # what the client sends
    assert body["range"] == [str(BIG - 1), str(BIG)]
    assert body["pixelValues"]["invalidValues"] == [str(BIG)]
    assert json.loads(json.dumps(body))["range"] == [str(BIG - 1), str(BIG)]
    model_input = request.to_input()
    assert model_input.range == (BIG - 1, BIG) and model_input.pixel_values.invalid_values == [BIG]


def test_a_range_of_small_numbers_stays_json_numbers():
    request = SegmentationRequest(model="m", image="x.png", range=(200, 10000.5))

    assert PixanoInferenceClient._json_body(request)["range"] == [200, 10000.5]


def test_the_answer_writes_what_the_server_read_exactly():
    output = DetectionOutput(
        boxes=[],
        scores=[],
        classes=[],
        media=[ImageRead(range=(BIG - 1, BIG), width=3, height=2), ImageRead()],
    )

    written = output.model_dump(mode="json", by_alias=True)

    assert written["media"] == [
        {"range": [str(BIG - 1), str(BIG)], "width": 3, "height": 2},
        {"range": None, "width": None, "height": None},
    ]
    assert DetectionOutput.model_validate(written).media[0].range == (BIG - 1, BIG)


def test_an_answer_of_0_7_1_still_reads():
    output = TrackingOutput.model_validate({"frames": []})

    assert output.range is None and output.media is None


def test_the_json_schema_of_a_number_says_how_it_is_written():
    schema = DetectionRequest.model_json_schema()
    number = schema["$defs"]["PixelValues"]["properties"]["scale"]

    assert {"type": "string", "pattern": "^-?[0-9]+$"} in number["anyOf"]


# --- Which field goes with which image ------------------------------------------------------------


def test_tracking_request_v1_passes_the_pixel_values_and_the_range_to_the_model():
    request = TrackingRequestV1.model_validate(
        {
            "model": "m",
            "video": ["f0.npy", "f1.npy"],
            "pixelValues": DEPTH,
            "range": ["200", 5000],
        }
    )

    model_input = request.to_input()

    assert model_input.pixel_values == PixelValues.model_validate(DEPTH)
    assert model_input.range == (200, 5000)
    assert PixanoInferenceClient._json_body(request)["range"] == [200, 5000]


def test_an_embedding_call_gives_one_value_per_image():
    request = EmbeddingRequest(model="m", image=["a.npy", "b.jpg"], pixel_values=[DEPTH, None], range=[(0, 10), None])
    assert request.to_input().range == [(0, 10), None]

    EmbeddingRequest(model="m", image="a.npy", pixel_values=DEPTH, range=(0, 10))


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"image": ["a.npy", "b.npy"], "range": [(0, 10)]}, "1 values for 2 images"),
        ({"image": ["a.npy"], "range": (0, 10)}, "a list, one per image"),
        ({"image": "a.npy", "pixel_values": [DEPTH]}, "one value, as the call has one image"),
        ({"text": "a cat", "pixel_values": DEPTH}, "the call has none"),
    ],
)
def test_an_embedding_call_refuses_values_that_do_not_go_with_its_images(fields, message):
    with pytest.raises(ValidationError, match=message):
        EmbeddingRequest(model="m", **fields)


def test_a_vlm_call_gives_its_images_and_the_images_of_its_messages_their_values():
    request = VLMRequest.model_validate(
        {
            "model": "m",
            "maxNewTokens": 8,
            "images": ["a.npy"],
            "pixelValues": [DEPTH],
            "range": [[0, 10]],
            "prompt": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "What is near?"},
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:application/x-npy;base64,AAAA"},
                            "pixel_values": {"modality": "count", "dtype": "uint64"},
                            "range": [str(BIG - 1), str(BIG)],
                        },
                    ],
                }
            ],
        }
    )

    assert request.to_input().range == [(0, 10)]
    # The parts of the messages go to the model as they came.
    assert request.to_input().prompt[0]["content"][1]["range"] == [str(BIG - 1), str(BIG)]


@pytest.mark.parametrize(
    "pixel_values",
    [
        PixelValues(modality="count", dtype="uint64", invalid_values=[BIG]),
        {"modality": "count", "dtype": "uint64", "invalid_values": [BIG]},
        {"modality": "count", "dtype": "uint64", "invalidValues": [str(BIG)]},
    ],
    ids=["pixel values", "a dict of python numbers", "a dict as json writes it"],
)
def test_the_client_writes_the_numbers_of_an_image_of_a_message_exactly(pixel_values):
    """DATA-66 holds in the messages of a prompt too: a whole number beyond 2⁵³ - 1 goes as its digits."""
    part = {
        "type": "image_url",
        "image_url": {"url": "data:application/x-npy;base64,AAAA"},
        "pixel_values": pixel_values,
        "range": (BIG - 1, BIG),
    }
    prompt = [{"role": "user", "content": [{"type": "text", "text": "How many?"}, part]}]
    before = copy.deepcopy(prompt)
    request = VLMRequest(model="m", max_new_tokens=8, prompt=prompt)

    body = PixanoInferenceClient._json_body(request)  # what the client sends

    written = json.loads(json.dumps(body))["prompt"][0]["content"]
    assert written[0] == {"type": "text", "text": "How many?"}
    assert written[1]["image_url"] == {"url": "data:application/x-npy;base64,AAAA"}
    assert written[1]["range"] == [str(BIG - 1), str(BIG)]
    assert written[1]["pixel_values"]["invalidValues"] == [str(BIG)]
    assert written[1]["pixel_values"]["dtype"] == "uint64"
    # The caller's messages, and what a model reads of them, stay as they were.
    assert prompt == before and request.prompt == before
    assert list(request.to_input().prompt[0]["content"][1]["range"]) == [BIG - 1, BIG]
    # The server reads the numbers back exactly.
    received = VLMRequest.model_validate(body).to_input().prompt[0]["content"][1]
    assert as_range(received["range"]) == (BIG - 1, BIG)
    assert as_pixel_values(received["pixel_values"]).invalid_values == [BIG]


def test_the_client_writes_the_small_numbers_of_an_image_of_a_message_as_json_numbers():
    part = {"type": "image_url", "image_url": {"url": "x.png"}, "pixel_values": DEPTH, "range": [200, 10000.5]}
    request = VLMRequest(model="m", max_new_tokens=8, prompt=[{"role": "user", "content": [part]}])

    written = PixanoInferenceClient._json_body(request)["prompt"][0]["content"][0]

    assert written["range"] == [200, 10000.5] and type(written["range"][0]) is int
    assert written["pixel_values"]["validRange"] == [200, 10000]
    assert written["pixel_values"]["scale"] == 0.001


@pytest.mark.parametrize(
    ("part", "message"),
    [
        ({"range": [10, 0]}, r"prompt\[0\]\.content\[0\]: range: .*below the second"),
        ({"pixel_values": {"modality": "depth", "dtype": "uint12"}}, r"pixel_values\.dtype: .*must be one of"),
    ],
)
def test_a_vlm_call_refuses_wrong_values_in_its_messages(part, message):
    content = [{"type": "image_url", "image_url": {"url": "x.npy"}, **part}]

    with pytest.raises(ValidationError, match=message):
        VLMRequest(model="m", max_new_tokens=8, prompt=[{"role": "user", "content": content}])


def test_a_vlm_call_refuses_values_for_images_it_does_not_have():
    with pytest.raises(ValidationError, match="the call has none"):
        VLMRequest(model="m", max_new_tokens=8, prompt="hi", range=[(0, 1)])
