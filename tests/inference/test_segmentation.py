# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import base64
import os
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest
from lancedb.pydantic import Vector
from pixano_inference.schemas import SegmentationRequest, TrackingRequestV1

from pixano.features import (
    BBox,
    CompressedRLE,
    Entity,
    Image,
    NDArrayFloat,
    ViewEmbedding,
)
from pixano.inference.provider import InferenceProvider
from pixano.inference.segmentation import segmentation, tracking
from pixano.inference.types import (
    CompressedRLEData,
    ImageMaskGenerationOutput,
    ImageMaskGenerationResult,
    NDArrayData,
    TrackedFrameData,
    TrackedObjectData,
    VideoMaskGenerationOutput,
    VideoMaskGenerationResult,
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
    frame_view,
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


class ViewEmbedding8(ViewEmbedding):
    vector: Vector(8)  # type: ignore
    shape: list[int] = [2, 4]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response, expected_output, image_embedding, high_resolution_features, bbox, points, labels",
    [
        (
            ImageMaskGenerationResult(
                timestamp=datetime(year=2025, month=2, day=19),
                processing_time=1.0,
                metadata={"metadata": "value"},
                data=ImageMaskGenerationOutput(
                    masks=[[CompressedRLEData(size=[10, 2], counts=bytes([3, 4]))]],
                    scores=NDArrayData(values=[0.9], shape=[1]),
                    image_embedding=NDArrayData(values=[1], shape=[1]),
                    high_resolution_features=[NDArrayData(values=[1], shape=[1])],
                ),
            ),
            (
                CompressedRLE(
                    size=[10, 2],
                    counts=bytes([3, 4]),
                    entity_id="test_entity",
                    view_id="image",
                    record_id="test_item",
                    frame_id="image",
                    source_type="model",
                    source_name="test_source",
                ),
                0.9,
                NDArrayFloat(values=[1], shape=[1]),
                [NDArrayFloat(values=[1], shape=[1])],
            ),
            None,
            None,
            None,
            None,
            None,
        ),
        (
            ImageMaskGenerationResult(
                timestamp=datetime(year=2025, month=2, day=19),
                processing_time=1.0,
                metadata={"metadata": "value"},
                data=ImageMaskGenerationOutput(
                    masks=[[CompressedRLEData(size=[10, 2], counts=bytes([3, 4]))]],
                    scores=NDArrayData(values=[0.9], shape=[1]),
                    image_embedding=None,
                    high_resolution_features=None,
                ),
            ),
            (
                CompressedRLE(
                    size=[10, 2],
                    counts=bytes([3, 4]),
                    entity_id="test_entity",
                    view_id="image",
                    record_id="test_item",
                    frame_id="image",
                    source_type="model",
                    source_name="test_source",
                ),
                0.9,
                None,
                None,
            ),
            ViewEmbedding8(vector=list(range(8))),
            [ViewEmbedding8(vector=list(range(8)))],
            BBox(coords=[1, 2, 3, 4], is_normalized=False, format="xyxy"),
            [[1, 2]],
            [0],
        ),
    ],
)
async def test_segmentation(
    simple_inference_provider: InferenceProvider,
    response: ImageMaskGenerationResult,
    expected_output: tuple[CompressedRLE, float, NDArrayFloat | None, list[NDArrayFloat] | None],
    image_embedding: ViewEmbedding | None,
    high_resolution_features: list[ViewEmbedding] | None,
    bbox: BBox | None,
    points: list[list[int]] | None,
    labels: list[int],
    image_url: Image,
):
    simple_inference_provider.image_mask_generation.return_value = response

    entity = Entity(id="test_entity")

    mask, score, out_image_embedding, out_high_resolution_features = await segmentation(
        provider=simple_inference_provider,
        image=image_url,
        entity=entity,
        source_name="test_source",
        image_embedding=image_embedding,
        high_resolution_features=high_resolution_features,
        bbox=bbox,
        points=points,
        labels=labels,
    )

    expected_mask, expected_score, expected_image_embedding, expected_high_resolution_features = expected_output

    exclude_keys = ["id", "created_at", "updated_at"]
    assert mask.model_dump(exclude=exclude_keys) == expected_mask.model_dump(exclude=exclude_keys)
    assert score == expected_score
    assert out_image_embedding == expected_image_embedding
    assert out_high_resolution_features == expected_high_resolution_features


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response, expected_output, bbox, points, labels",
    [
        (
            VideoMaskGenerationResult(
                status="SUCCESS",
                timestamp=datetime(year=2025, month=2, day=19),
                processing_time=1.0,
                metadata={"metadata": "value"},
                data=VideoMaskGenerationOutput(
                    frames=[
                        TrackedFrameData(
                            frame_index=0,
                            objects=[
                                TrackedObjectData(
                                    track_id=0, mask=CompressedRLEData(size=[10, 2], counts=bytes([3, 4]))
                                )
                            ],
                        )
                    ],
                ),
            ),
            (
                CompressedRLE(
                    size=[10, 2],
                    counts=bytes([3, 4]),
                    entity_id="test_entity",
                    view_id="image",
                    record_id="test_item",
                    frame_id="image",
                    source_type="model",
                    source_name="test_source",
                ),
                [0],
                [0],
            ),
            None,
            None,
            None,
        ),
        (
            VideoMaskGenerationResult(
                status="SUCCESS",
                timestamp=datetime(year=2025, month=2, day=19),
                processing_time=1.0,
                metadata={"metadata": "value"},
                data=VideoMaskGenerationOutput(
                    frames=[
                        TrackedFrameData(
                            frame_index=0,
                            objects=[
                                TrackedObjectData(
                                    track_id=0, mask=CompressedRLEData(size=[10, 2], counts=bytes([3, 4]))
                                )
                            ],
                        )
                    ],
                ),
            ),
            (
                CompressedRLE(
                    size=[10, 2],
                    counts=bytes([3, 4]),
                    entity_id="test_entity",
                    view_id="image",
                    record_id="test_item",
                    frame_id="image",
                    source_type="model",
                    source_name="test_source",
                ),
                [0],
                [0],
            ),
            BBox(coords=[1, 2, 3, 4], is_normalized=False, format="xyxy"),
            [[1, 2]],
            [0],
        ),
        (
            VideoMaskGenerationResult(
                status="SUCCESS",
                timestamp=datetime(year=2025, month=2, day=19),
                processing_time=1.0,
                metadata={"metadata": "value"},
                data=VideoMaskGenerationOutput(
                    frames=[
                        TrackedFrameData(
                            frame_index=0,
                            objects=[
                                TrackedObjectData(
                                    track_id=0, mask=CompressedRLEData(size=[10, 2], counts=bytes([3, 4]))
                                )
                            ],
                        )
                    ],
                ),
            ),
            (
                CompressedRLE(
                    size=[10, 2],
                    counts=bytes([3, 4]),
                    entity_id="test_entity",
                    view_id="image",
                    record_id="test_item",
                    frame_id="image",
                    source_type="model",
                    source_name="test_source",
                ),
                [0],
                [0],
            ),
            BBox(coords=[0.1, 0.2, 0.3, 0.4], is_normalized=True, format="xyxy"),
            [[1, 2]],
            [0],
        ),
    ],
)
async def test_tracking(
    simple_inference_provider: InferenceProvider,
    response: VideoMaskGenerationResult,
    expected_output: tuple[CompressedRLE, float, NDArrayFloat | None, list[NDArrayFloat] | None],
    bbox: BBox | None,
    points: list[list[int]] | None,
    labels: list[int],
    image_url: Image,
):
    simple_inference_provider.video_mask_generation.return_value = response

    entity = Entity(id="test_entity")

    masks, objects_ids, frame_indexes = await tracking(
        provider=simple_inference_provider,
        video=[image_url],
        entity=entity,
        source_name="test_source",
        bbox=bbox,
        points=points,
        labels=labels,
    )

    expected_mask, expected_objects_ids, expected_frame_indexes = expected_output

    exclude_keys = ["id", "created_at", "updated_at"]
    assert masks[0].model_dump(exclude=exclude_keys) == expected_mask.model_dump(exclude=exclude_keys)
    assert objects_ids == expected_objects_ids
    assert frame_indexes == expected_frame_indexes
    # One object, prompted on the first frame of the window.
    input_data = simple_inference_provider.video_mask_generation.await_args.args[0]
    assert input_data.objects_ids == [0]
    assert input_data.frame_indexes == [0]


@pytest.mark.asyncio
async def test_tracking_skips_objects_without_mask(simple_inference_provider: InferenceProvider, image_url: Image):
    # A detection-based tracker returns boxes; the helper only stores masks.
    simple_inference_provider.video_mask_generation.return_value = VideoMaskGenerationResult(
        status="SUCCESS",
        timestamp=datetime(year=2025, month=2, day=19),
        processing_time=1.0,
        metadata={},
        data=VideoMaskGenerationOutput(
            frames=[
                TrackedFrameData(
                    frame_index=0,
                    objects=[TrackedObjectData(track_id=3, box=[1.0, 2.0, 3.0, 4.0], score=0.9, class_name="car")],
                )
            ]
        ),
    )

    masks, objects_ids, frame_indexes = await tracking(
        provider=simple_inference_provider, video=[image_url], source_name="test_source"
    )

    assert (masks, objects_ids, frame_indexes) == ([], [], [])


@pytest.mark.asyncio
async def test_error_tracking(
    simple_inference_provider: InferenceProvider,
):
    with pytest.raises(ValueError, match="Video format not currently supported, please use sequence frames."):
        await tracking(
            provider=simple_inference_provider,
            video="not a list",
            source_name="test_source",
            bbox=None,
            points=None,
            labels=None,
        )


# --- Value images -----------------------------------------------------------------------------------------------
#
# A value image, or a frame of value images, goes as the file that the dataset holds, a `.npy` included (INF-36), with
# the pixel values and the range that the caller gives (INF-37). Any other image goes as Pillow writes it again, as
# before.

_POINT = {"points": [[1, 1]], "labels": [1]}


@pytest.fixture
def provider(simple_inference_provider_fn_scope: InferenceProvider) -> InferenceProvider:
    """A provider that answers each segmentation with one mask, and each tracking with no frame."""
    simple_inference_provider_fn_scope.image_mask_generation.return_value = ImageMaskGenerationResult(
        timestamp=datetime(year=2025, month=2, day=19),
        processing_time=1.0,
        metadata={},
        data=ImageMaskGenerationOutput(
            masks=[[CompressedRLEData(size=[10, 2], counts=bytes([3, 4]))]],
            scores=NDArrayData(values=[0.9], shape=[1]),
        ),
    )
    simple_inference_provider_fn_scope.video_mask_generation.return_value = VideoMaskGenerationResult(
        status="SUCCESS",
        timestamp=datetime(year=2025, month=2, day=19),
        processing_time=1.0,
        metadata={},
        data=VideoMaskGenerationOutput(frames=[]),
    )
    return simple_inference_provider_fn_scope


async def _segment(provider: InferenceProvider, image: Image, **arguments):
    """Segment the object under a point of an image, and give the input that the provider got."""
    await segmentation(provider, image, None, "test_source", **_POINT, **arguments)
    return provider.image_mask_generation.await_args.args[0]


async def _track(provider: InferenceProvider, video: list, **arguments):
    """Track the object under a point of the first frame of a video, and give the input that the provider got."""
    await tracking(provider, video, "test_source", **_POINT, **arguments)
    return provider.video_mask_generation.await_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "holding"), VALUE_IMAGES)
async def test_segmentation_and_tracking_send_a_value_image_as_its_file(
    provider: InferenceProvider, tmp_path: Path, kind: str, holding: str
):
    data, mime = image_file(kind, tmp_path)

    segmented = await _segment(provider, image_view(**held(data, holding, tmp_path)))
    tracked = await _track(
        provider, [frame_view(index, **held(data, holding, tmp_path, f"f{index}")) for index in (0, 1)]
    )

    # The file as the dataset holds it, named by its own type: Pillow opens no `.npy`, and writes a TIFF or a 16-bit
    # PNG again.
    assert segmented.image == data_uri(mime, data)
    assert tracked.video == [data_uri(mime, data)] * 2


@pytest.mark.asyncio
async def test_each_frame_of_a_video_goes_its_own_way(provider: InferenceProvider, tmp_path: Path):
    npy, npy_mime = image_file("npy", tmp_path)
    tiff, tiff_mime = image_file("tiff", tmp_path)
    jpeg, _ = image_file("jpeg", tmp_path)
    video = [
        frame_view(0, raw_bytes=npy),
        frame_view(1, **held(tiff, "path", tmp_path, "frame-1")),
        frame_view(2, raw_bytes=jpeg),
        frame_view(3, uri=REMOTE_URIS[0]),
    ]

    tracked = await _track(provider, video, pixel_values=DEPTH)

    assert tracked.video == [
        # A value image goes as its file, even of another type than declared: the server refuses it (INF-41).
        data_uri(npy_mime, npy),
        data_uri(tiff_mime, tiff),
        # An ordinary image goes as Pillow writes it, and a URI as it is, as before.
        video[2].open(as_base64=True),
        REMOTE_URIS[0],
    ]


@pytest.mark.asyncio
async def test_segmentation_and_tracking_take_pixel_values_and_range_from_the_caller(provider: InferenceProvider):
    # Images that the model server fetches: they go as their URIs, before the change as after.
    image, video = image_view(uri="s3://bucket/wide.npy"), [frame_view(0, uri="s3://bucket/wide-0.npy")]
    exact = (LAST_EXACT, FIRST_ROUNDED)

    chosen = [
        await _segment(provider, image, pixel_values=WIDE, value_range=exact),
        await _track(provider, video, pixel_values=WIDE, value_range=exact),
    ]
    neither = [await _segment(provider, image), await _track(provider, video)]

    # As the caller gives them, every number exact (DATA-66). The provider adds the default display range of the view.
    for sent in chosen:
        assert sent.pixel_values is WIDE
        assert sent.range == exact
        assert [type(number) for number in sent.range] == [int, int]
    for sent in neither:
        assert (sent.pixel_values, sent.range) == (None, None)


@pytest.mark.asyncio
async def test_an_8_bit_gray_image_goes_as_its_file_where_its_view_declares_that_type(
    provider: InferenceProvider, tmp_path: Path
):
    gray, _ = image_file("png-8-bit-gray", tmp_path)

    declared = [
        await _segment(provider, image_view(raw_bytes=gray), pixel_values=GRAY),
        await _track(provider, [frame_view(0, raw_bytes=gray)], pixel_values=GRAY),
    ]
    undeclared = [
        await _segment(provider, image_view(raw_bytes=gray)),
        await _track(provider, [frame_view(0, raw_bytes=gray)]),
    ]

    # It is a value image in a view that declares that type (DATA-62), and an ordinary image elsewhere.
    assert declared[0].image == data_uri("image/png", gray)
    assert declared[1].video == [data_uri("image/png", gray)]
    assert undeclared[0].image == image_view(raw_bytes=gray).open(as_base64=True)
    assert undeclared[1].video == [frame_view(0, raw_bytes=gray).open(as_base64=True)]


@pytest.mark.asyncio
@pytest.mark.parametrize("pixel_values", [None, DEPTH], ids=["undeclared", "declared-uint16"])
@pytest.mark.parametrize(("kind", "holding"), ORDINARY_IMAGES)
async def test_a_jpeg_and_an_8_bit_png_view_are_sent_as_pillow_writes_them_today(
    provider: InferenceProvider, tmp_path: Path, kind: str, holding: str, pixel_values
):
    data, mime = image_file(kind, tmp_path)
    image = image_view(**held(data, holding, tmp_path))
    frame = frame_view(0, **held(data, holding, tmp_path, "frame"))

    segmented = await _segment(provider, image, pixel_values=pixel_values)
    tracked = await _track(provider, [frame], pixel_values=pixel_values)

    # Pillow writes it again, as it did before, whatever its view declares: not the stored file.
    assert segmented.image == image.open(as_base64=True)
    assert tracked.video == [frame.open(as_base64=True)]
    assert segmented.image != data_uri(mime, data)


@pytest.mark.asyncio
@pytest.mark.parametrize("uri", REMOTE_URIS)
async def test_a_url_view_is_sent_as_it_is(provider: InferenceProvider, uri: str):
    segmented = await _segment(provider, image_view(uri=uri), pixel_values=DEPTH)
    tracked = await _track(provider, [frame_view(0, uri=uri)], pixel_values=DEPTH)

    # The model server fetches it, and reads it with the pixel values of the call.
    assert segmented.image == uri
    assert tracked.video == [uri]


@pytest.mark.asyncio
async def test_a_value_image_reaches_the_server_as_its_file_with_its_numbers_exact(tmp_path: Path):
    wide, mime = image_file("npy-uint64", tmp_path)
    scores = {"shape": [1], "dtype": "float32", "data": base64.b64encode(np.float32([0.9]).tobytes()).decode()}
    mask = {"size": [4, 4], "counts": "abcd"}
    exact = (LAST_EXACT, FIRST_ROUNDED)
    provider, requests = recording_provider({"masks": [[mask]], "scores": scores})
    try:
        await segmentation(
            provider, image_view(raw_bytes=wide), None, "test_source", pixel_values=WIDE, value_range=exact
        )
    finally:
        await provider.close()
    provider, tracking_requests = recording_provider(
        {"frames": [{"frameIndex": 0, "objects": [{"trackId": 0, "mask": mask}]}]}
    )
    try:
        masks, _, _ = await tracking(
            provider, [frame_view(0, raw_bytes=wide)], "test_source", pixel_values=WIDE, value_range=exact, **_POINT
        )
    finally:
        await provider.close()

    assert [request.url.path for request in (*requests, *tracking_requests)] == [
        "/v1/inference/segmentation",
        "/v1/inference/tracking",
    ]
    for request in (*requests, *tracking_requests):
        text = request.content.decode()
        # 2⁵³ − 1 stays a number, 2⁵³ and 2⁶⁴ − 1 become the strings of their digits (DATA-66).
        assert re.search(r'"range":\s*\[9007199254740991,\s*"9007199254740992"\]', text)
        assert re.search(r'"invalidValues":\s*\["18446744073709551615"\]', text)
    segmented = SegmentationRequest.model_validate_json(requests[0].content)
    tracked = TrackingRequestV1.model_validate_json(tracking_requests[0].content)
    assert segmented.image == data_uri(mime, wide)
    assert tracked.video == [data_uri(mime, wide)]
    for sent in (segmented, tracked):
        assert sent.range == exact
        assert sent.pixel_values is not None and sent.pixel_values.invalid_values == [UINT64_MAX]
    assert len(masks) == 1
