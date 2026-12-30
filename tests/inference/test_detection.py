# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import os
import re
from datetime import datetime
from pathlib import Path

import pytest
from pixano_inference.schemas import DetectionRequest

from pixano.features import (
    BBox,
    Classification,
    Entity,
    Image,
)
from pixano.inference.detection import detection
from pixano.inference.provider import InferenceProvider
from pixano.inference.types import (
    DetectionOutput,
    DetectionResult,
)
from tests.inference._sdk_views import (
    DEPTH,
    FIRST_ROUNDED,
    GRAY,
    LAST_EXACT,
    ORDINARY_IMAGES,
    REMOTE_URIS,
    UINT64_MAX,
    VALUE_IMAGES,
    WIDE,
    data_uri,
    held,
    image_file,
    image_view,
    recording_provider,
)


FILE_PATH = Path(os.path.dirname(os.path.realpath(__file__)))
ASSETS_PATH = FILE_PATH.parent / "assets"


@pytest.fixture(scope="module")
def image_url() -> Image:
    image = Image(
        id="image",
        record_id="test_item",
        logical_name="image",
        uri="http://www.fake_url.com/coco_dataset/image/val/000000000139.png",
        width=640,
        height=426,
        format="png",
    )
    return image


@pytest.mark.asyncio
async def test_detection(
    simple_inference_provider: InferenceProvider,
    image_url: Image,
):
    response = DetectionResult(
        timestamp=datetime(year=2025, month=2, day=19),
        processing_time=1.0,
        metadata={"metadata": "value"},
        data=DetectionOutput(boxes=[[1, 2, 3, 4]], scores=[0.5], classes=["a cat"]),
    )

    expected_box = BBox(
        entity_id="test_entity",
        view_id="image",
        record_id="test_item",
        frame_id="image",
        source_type="model",
        source_name="test_source",
        coords=[1, 2, 3, 4],
        format="xyxy",
        is_normalized=False,
        confidence=0.5,
    )
    expected_classif = Classification(
        entity_id="test_entity",
        view_id="image",
        record_id="test_item",
        source_type="model",
        source_name="test_source",
        labels=["a cat"],
        confidences=[0.5],
    )

    simple_inference_provider.detection.return_value = response

    entity = Entity(id="test_entity")

    output = await detection(
        provider=simple_inference_provider,
        image=image_url,
        entity=entity,
        source_name="test_source",
        classes=["a cat", "a dog"],
    )

    exclude_keys = ["id", "created_at", "updated_at"]
    assert len(output) == 1
    assert len(output[0]) == 2
    assert output[0][0].model_dump(exclude=exclude_keys) == expected_box.model_dump(exclude=exclude_keys)
    assert output[0][1].model_dump(exclude=exclude_keys) == expected_classif.model_dump(exclude=exclude_keys)


# --- Value images -----------------------------------------------------------------------------------------------
#
# A value image goes as the file that the dataset holds, a `.npy` included (INF-36), with the pixel values and the
# range that the caller gives (INF-37). Any other image goes as Pillow writes it again, as before.


def _detecting(provider: InferenceProvider) -> InferenceProvider:
    """The provider, answering every detection with one box."""
    provider.detection.return_value = DetectionResult(
        timestamp=datetime(year=2025, month=2, day=19),
        processing_time=1.0,
        metadata={},
        data=DetectionOutput(boxes=[[1, 2, 3, 4]], scores=[0.5], classes=["car"]),
    )
    return provider


async def _detect(provider: InferenceProvider, image: Image, **arguments):
    """Detect cars in an image, and give the input that the provider got."""
    await detection(provider, image, Entity(id="test_entity"), "test_source", classes=["car"], **arguments)
    return provider.detection.await_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "holding"), VALUE_IMAGES)
async def test_detection_sends_a_value_image_as_its_file(
    simple_inference_provider_fn_scope: InferenceProvider, tmp_path: Path, kind: str, holding: str
):
    data, mime = image_file(kind, tmp_path)
    provider = _detecting(simple_inference_provider_fn_scope)

    sent = await _detect(provider, image_view(**held(data, holding, tmp_path)))

    # The file as the dataset holds it, named by its own type: Pillow opens no `.npy`, and writes a TIFF or a 16-bit
    # PNG again.
    assert sent.image == data_uri(mime, data)


@pytest.mark.asyncio
async def test_detection_takes_pixel_values_and_range_from_the_caller(
    simple_inference_provider_fn_scope: InferenceProvider,
):
    # An image that the model server fetches: it goes as its URI, before the change as after.
    wide = image_view(uri="s3://bucket/wide.npy")
    provider = _detecting(simple_inference_provider_fn_scope)

    chosen = await _detect(provider, wide, pixel_values=WIDE, value_range=(LAST_EXACT, FIRST_ROUNDED))
    neither = await _detect(provider, wide)

    # As the caller gives them, every number exact (DATA-66). The provider adds the default display range of the view.
    assert chosen.pixel_values is WIDE
    assert chosen.range == (LAST_EXACT, FIRST_ROUNDED)
    assert [type(number) for number in chosen.range] == [int, int]
    assert (neither.pixel_values, neither.range) == (None, None)


@pytest.mark.asyncio
async def test_an_8_bit_gray_image_goes_as_its_file_where_its_view_declares_that_type(
    simple_inference_provider_fn_scope: InferenceProvider, tmp_path: Path
):
    gray, _ = image_file("png-8-bit-gray", tmp_path)
    provider = _detecting(simple_inference_provider_fn_scope)

    declared = await _detect(provider, image_view(raw_bytes=gray), pixel_values=GRAY)
    undeclared = await _detect(provider, image_view(raw_bytes=gray))

    # It is a value image in a view that declares that type (DATA-62), and an ordinary image elsewhere.
    assert declared.image == data_uri("image/png", gray)
    assert undeclared.image == image_view(raw_bytes=gray).open(as_base64=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("pixel_values", [None, DEPTH], ids=["undeclared", "declared-uint16"])
@pytest.mark.parametrize(("kind", "holding"), ORDINARY_IMAGES)
async def test_a_jpeg_and_an_8_bit_png_view_are_sent_as_pillow_writes_them_today(
    simple_inference_provider_fn_scope: InferenceProvider, tmp_path: Path, kind: str, holding: str, pixel_values
):
    data, mime = image_file(kind, tmp_path)
    image = image_view(**held(data, holding, tmp_path))
    provider = _detecting(simple_inference_provider_fn_scope)

    sent = await _detect(provider, image, pixel_values=pixel_values)

    # Pillow writes it again, as it did before, whatever its view declares: not the stored file.
    assert sent.image == image.open(as_base64=True)
    assert sent.image != data_uri(mime, data)


@pytest.mark.asyncio
@pytest.mark.parametrize("uri", REMOTE_URIS)
async def test_a_url_view_is_sent_as_it_is(simple_inference_provider_fn_scope: InferenceProvider, uri: str):
    provider = _detecting(simple_inference_provider_fn_scope)

    sent = await _detect(provider, image_view(uri=uri), pixel_values=DEPTH)

    # The model server fetches it, and reads it with the pixel values of the call.
    assert sent.image == uri


@pytest.mark.asyncio
async def test_a_value_image_reaches_the_server_as_its_file_with_its_numbers_exact(tmp_path: Path):
    wide, mime = image_file("npy-uint64", tmp_path)
    depth, _ = image_file("png-16-bit", tmp_path)
    provider, requests = recording_provider({"boxes": [[0, 0, 2, 2]], "scores": [0.9], "classes": ["car"]})
    try:
        found = await detection(
            provider,
            image_view(raw_bytes=wide),
            Entity(id="test_entity"),
            "test_source",
            classes=["car"],
            pixel_values=WIDE,
            value_range=(LAST_EXACT, FIRST_ROUNDED),
        )
        # Without a range, the call carries the default display range of the view (INF-37).
        await detection(
            provider, image_view(raw_bytes=depth), Entity(id="test_entity"), "test_source", pixel_values=DEPTH
        )
    finally:
        await provider.close()

    assert [request.url.path for request in requests] == ["/v1/inference/detection"] * 2
    text = requests[0].content.decode()
    # 2⁵³ − 1 stays a number, 2⁵³ and 2⁶⁴ − 1 become the strings of their digits (DATA-66).
    assert re.search(r'"range":\s*\[9007199254740991,\s*"9007199254740992"\]', text)
    assert re.search(r'"invalidValues":\s*\["18446744073709551615"\]', text)
    chosen, default = (DetectionRequest.model_validate_json(request.content) for request in requests)
    assert chosen.image == data_uri(mime, wide)
    assert chosen.range == (LAST_EXACT, FIRST_ROUNDED)
    assert chosen.pixel_values is not None and chosen.pixel_values.invalid_values == [UINT64_MAX]
    assert default.image == data_uri("image/png", depth)
    assert default.range == (1000, 1200)
    assert len(found) == 1
