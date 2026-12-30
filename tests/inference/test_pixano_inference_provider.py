# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Unit tests for the pixano-inference provider's boundary converters.

The pixano-inference server is stubbed with an in-process httpx `MockTransport`, so these run
with no network and no live model. The tests of value images read the body that the client sends,
as the server parses it with the wire request models (INF-37, DATA-66).
"""

import base64
import json
import re

import httpx
import numpy as np
import pytest
from pixano_inference.client import PixanoInferenceClient
from pixano_inference.schemas import (
    DetectionRequest,
    EmbeddingRequest,
    SegmentationRequest,
    TrackingRequestV1,
    VLMRequest,
)

from pixano.datasets.pixel_values import PixelValueSpec
from pixano.inference.exceptions import InferenceRequestError
from pixano.inference.providers.pixano_inference import PixanoInferenceProvider
from pixano.inference.types import (
    DetectionInput,
    EmbeddingInput,
    ImageMaskGenerationInput,
    InferenceTask,
    NDArrayData,
    VideoMaskGenerationInput,
    VLMInput,
)
from tests.datasets._value_image_files import pixels_of, save_npy, write_tiff


def _envelope(data: dict) -> dict:
    return {
        "id": "req-1",
        "status": "success",
        "timestamp": "2026-07-25T00:00:00",
        "processingTime": 0.5,
        "metadata": {},
        "data": data,
    }


def _ndarray_wire(arr: np.ndarray) -> dict:
    import base64

    contiguous = np.ascontiguousarray(arr.astype(np.float32))
    return {
        "shape": list(arr.shape),
        "dtype": "float32",
        "data": base64.b64encode(contiguous.tobytes()).decode("ascii"),
    }


def _provider_with_transport(handler) -> PixanoInferenceProvider:
    provider = PixanoInferenceProvider("http://test-server")
    provider._client = PixanoInferenceClient("http://test-server", transport=httpx.MockTransport(handler))
    return provider


@pytest.mark.asyncio
async def test_list_models_maps_capability_to_task():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json=[
                {"name": "sam2", "capability": "segmentation", "status": "RUNNING"},
                {"name": "clip", "capability": "embedding", "status": "RUNNING"},
            ],
        )

    provider = _provider_with_transport(handler)
    try:
        models = await provider.list_models()
        by_name = {m.name: m for m in models}
        assert by_name["sam2"].task == InferenceTask.MASK_GENERATION.value
        assert by_name["clip"].task == InferenceTask.EMBEDDING.value

        only_embed = await provider.list_models(task=InferenceTask.EMBEDDING)
        assert [m.name for m in only_embed] == ["clip"]
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_list_models_passes_the_interface_through_in_snake_case():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json=[
                {
                    "name": "sam2-video",
                    "capability": "tracking",
                    "modelClass": "Sam2VideoModel",
                    "modelPath": "facebook/sam2-hiera-tiny",
                    "status": "RUNNING",
                    "interface": {
                        "capability": "tracking",
                        "prompts": ["points", "box", "mask"],
                        "promptFree": False,
                        "classes": "none",
                        "classNames": None,
                        "thresholds": [],
                        "interval": True,
                        "outputs": ["mask"],
                    },
                },
                {"name": "yolo-bytetrack", "capability": "tracking", "status": "RUNNING"},
            ],
        )

    provider = _provider_with_transport(handler)
    try:
        by_name = {m.name: m for m in await provider.list_models()}
        assert by_name["sam2-video"].interface == {
            "capability": "tracking",
            "prompts": ["points", "box", "mask"],
            "prompt_free": False,
            "classes": "none",
            "class_names": None,
            "thresholds": [],
            "interval": True,
            "outputs": ["mask"],
        }
        assert by_name["sam2-video"].model_class == "Sam2VideoModel"
        assert by_name["sam2-video"].model_path == "facebook/sam2-hiera-tiny"
        # A server that does not publish it (0.7.0) leaves it unknown rather than guessed.
        assert by_name["yolo-bytetrack"].interface is None
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_get_server_info_maps_models_to_tasks():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/info":
            return httpx.Response(200, json={"appVersion": "0.7.1"})
        assert request.url.path == "/v1/models"
        return httpx.Response(
            200,
            json=[
                {"name": "sam2-video", "capability": "tracking", "status": "RUNNING"},
                {"name": "clip", "capability": "embedding", "status": "RUNNING"},
                {"name": "mystery", "capability": "not-a-capability", "status": "RUNNING"},
            ],
        )

    provider = _provider_with_transport(handler)
    try:
        info = await provider.get_server_info()
        assert info.version == "0.7.1"
        assert info.models == ["sam2-video", "clip"]
        assert info.models_to_task == {"sam2-video": "video_mask_generation", "clip": "embedding"}
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_image_mask_generation_converts_payloads():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/inference/segmentation"
        data = {
            "masks": [[{"size": [4, 4], "counts": "abcd"}]],
            "scores": _ndarray_wire(np.array([0.9], dtype=np.float32)),
            "imageEmbedding": _ndarray_wire(np.zeros((2, 3), dtype=np.float32)),
        }
        return httpx.Response(200, json=_envelope(data))

    provider = _provider_with_transport(handler)
    try:
        result = await provider.image_mask_generation(
            ImageMaskGenerationInput(image="data:image/png;base64,AAAA", model="sam2", points=[[[1, 2]]], labels=[[1]])
        )
        assert result.status == "SUCCESS"
        assert len(result.data.masks) == 1 and len(result.data.masks[0]) == 1
        assert result.data.masks[0][0].size == [4, 4]
        assert result.data.scores.values == [pytest.approx(0.9)]
        assert result.data.image_embedding is not None
        assert result.data.image_embedding.shape == [2, 3]
    finally:
        await provider.close()


_FRAME = "data:image/png;base64,AAAA"
_MASK_WIRE = {"size": [4, 4], "counts": "abcd"}


def _job_wire(status: str, data: dict | None, job_id: str = "job-1") -> dict:
    """A `/v1/jobs` status envelope, keys deliberately camelCase as the server writes them."""
    return {
        "jobId": job_id,
        "status": status,
        "detail": None,
        "data": data,
        "metadata": {"backend": "stub"},
        "timestamp": "2026-07-25T00:00:00",
        "processingTime": 0.2,
    }


@pytest.mark.asyncio
async def test_video_mask_generation_box_is_converted_xyxy_to_xywh():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/inference/tracking"
        captured["body"] = json.loads(request.content)
        # The 0.7 output: for each frame, the objects tracked in it (camelCase on the wire).
        data = {"frames": [{"frameIndex": 0, "objects": [{"trackId": 1, "mask": _MASK_WIRE}]}]}
        return httpx.Response(200, json=_envelope(data))

    provider = _provider_with_transport(handler)
    try:
        result = await provider.video_mask_generation(
            VideoMaskGenerationInput(
                video=[_FRAME, _FRAME],
                model="sam2-video",
                objects_ids=[1],
                frame_indexes=[0],
                boxes=[[100, 100, 400, 300]],
            )
        )
        # xyxy [100,100,400,300] -> xywh {x:100, y:100, width:300, height:200}
        box = captured["body"]["keyframes"][0]["prompts"]["box"]
        assert box == {"x": 100, "y": 100, "width": 300, "height": 200}
        assert captured["body"]["objectsIds"] == [1]
        assert result.status == "SUCCESS"
        assert [frame.frame_index for frame in result.data.frames] == [0]
        tracked = result.data.frames[0].objects[0]
        assert tracked.track_id == 1
        assert tracked.mask is not None
        assert tracked.mask.size == [4, 4]
        assert tracked.mask.counts == b"abcd"
        assert (tracked.box, tracked.score, tracked.class_name) == (None, None, None)
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_video_mask_generation_point_prompt_is_converted():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        data = {"frames": [{"frameIndex": 0, "objects": [{"trackId": 1, "mask": _MASK_WIRE}]}]}
        return httpx.Response(200, json=_envelope(data))

    provider = _provider_with_transport(handler)
    try:
        await provider.video_mask_generation(
            VideoMaskGenerationInput(
                video=[_FRAME],
                model="sam2-video",
                objects_ids=[1],
                frame_indexes=[0],
                points=[[[320, 213]]],
                labels=[[1]],
            )
        )
        points = captured["body"]["keyframes"][0]["prompts"]["points"]
        assert points == [{"x": 320, "y": 213, "label": 1}]
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_video_mask_generation_parses_boxes_scores_and_classes():
    def handler(request: httpx.Request) -> httpx.Response:
        # A tracking-by-detection model: boxes with a score and a class, no mask; a frame may be empty.
        data = {
            "frames": [
                {"frameIndex": 0, "objects": [{"trackId": 4, "box": [1, 2, 3, 4], "score": 0.9, "class": "car"}]},
                {"frameIndex": 1, "objects": []},
            ]
        }
        return httpx.Response(200, json=_envelope(data))

    provider = _provider_with_transport(handler)
    try:
        result = await provider.video_mask_generation(
            VideoMaskGenerationInput(video=[_FRAME, _FRAME], model="yolo-bytetrack", classes=["car"])
        )
        tracked = result.data.frames[0].objects[0]
        assert tracked.track_id == 4
        assert tracked.box == [1.0, 2.0, 3.0, 4.0]
        assert tracked.score == 0.9
        assert tracked.class_name == "car"
        assert tracked.mask is None
        assert result.data.frames[1].frame_index == 1
        assert result.data.frames[1].objects == []
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_prompt_free_request_names_no_object_and_passes_classes():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json=_envelope({"frames": []}))

    provider = _provider_with_transport(handler)
    try:
        await provider.video_mask_generation(
            VideoMaskGenerationInput(video=[_FRAME], model="yolo-bytetrack", classes=["person"], box_threshold=0.4)
        )
        body = captured["body"]
        assert body["objectsIds"] == []
        assert body["frameIndexes"] == []
        assert body["keyframes"] is None  # an empty list would count as prompts
        assert body["classes"] == ["person"]
        assert body["boxThreshold"] == 0.4
    finally:
        await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "input_data",
    [
        pytest.param(
            VideoMaskGenerationInput(
                video=[_FRAME],
                model="sam2-video",
                keyframes=[{"frame_index": 0, "points": [{"x": 1, "y": 2, "label": 1}]}],
            ),
            id="prompts-without-object-ids",
        ),
        pytest.param(
            VideoMaskGenerationInput(
                video=[_FRAME],
                model="sam2-video",
                objects_ids=[1, 2],
                frame_indexes=[0, 0],
                keyframes=[{"frame_index": 0, "points": [{"x": 1, "y": 2, "label": 1}]}],
            ),
            id="one-keyframe-for-two-objects",
        ),
        pytest.param(
            VideoMaskGenerationInput(video=[_FRAME], model="sam2-video", objects_ids=[1], frame_indexes=[0]),
            id="object-without-any-prompt",
        ),
    ],
)
async def test_inconsistent_prompts_are_rejected_before_any_request(input_data: VideoMaskGenerationInput):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("an inconsistent request must not be sent")

    provider = _provider_with_transport(handler)
    try:
        with pytest.raises(InferenceRequestError) as excinfo:
            await provider.video_mask_generation(input_data)
        assert excinfo.value.status_code == 422
        assert excinfo.value.code == "invalid_request"
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_video_mask_generation_rejects_unexpected_response_shape():
    def handler(request: httpx.Request) -> httpx.Response:
        legacy = {"objectsIds": [1], "frameIndexes": [0], "masks": [_MASK_WIRE]}  # the 0.6 shape
        return httpx.Response(200, json=_envelope(legacy))

    provider = _provider_with_transport(handler)
    try:
        with pytest.raises(InferenceRequestError) as excinfo:
            await provider.video_mask_generation(
                VideoMaskGenerationInput(
                    video=[_FRAME], model="sam2-video", objects_ids=[1], frame_indexes=[0], boxes=[[0, 0, 2, 2]]
                )
            )
        assert excinfo.value.status_code == 502
        assert excinfo.value.code == "invalid_response"
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_tracking_job_parses_frame_grouped_data():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            assert request.url.path == "/v1/inference/tracking/jobs"
            return httpx.Response(202, json=_job_wire("running", None))
        assert request.url.path == "/v1/jobs/job-1"
        data = {"frames": [{"frameIndex": 1, "objects": [{"trackId": 7, "mask": _MASK_WIRE}]}]}
        return httpx.Response(200, json=_job_wire("completed", data))

    provider = _provider_with_transport(handler)
    try:
        submitted = await provider.submit_video_mask_generation_job(
            VideoMaskGenerationInput(
                video=[_FRAME, _FRAME], model="sam2-video", objects_ids=[7], frame_indexes=[0], boxes=[[0, 0, 2, 2]]
            )
        )
        assert (submitted.job_id, submitted.status, submitted.data) == ("job-1", "running", None)

        done = await provider.get_video_mask_generation_job("job-1")
        assert done.status == "completed"
        assert [frame.frame_index for frame in done.data.frames] == [1]
        tracked = done.data.frames[0].objects[0]
        assert tracked.track_id == 7
        assert tracked.mask is not None
        assert tracked.mask.counts == b"abcd"
        assert done.metadata == {"backend": "stub"}
        assert done.processing_time == 0.2
    finally:
        await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"objectsIds": [7], "frameIndexes": [0], "masks": [_MASK_WIRE]}, id="0.6-flat-shape"),
        pytest.param({}, id="no-frames"),
        pytest.param(None, id="completed-without-result"),
    ],
)
async def test_tracking_job_result_in_unexpected_shape_is_an_error(data: dict | None):
    # Before 0.7 support, an unknown job payload was read as an empty result; it must be an error.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_job_wire("completed", data))

    provider = _provider_with_transport(handler)
    try:
        with pytest.raises(InferenceRequestError) as excinfo:
            await provider.get_video_mask_generation_job("job-1")
        assert excinfo.value.status_code == 502
        assert excinfo.value.code == "invalid_response"
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_embedding_returns_vector():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/inference/embedding"
        body = json.loads(request.content)
        assert body["text"] == "a photo of a cat"
        data = {"embeddings": _ndarray_wire(np.ones((1, 512), dtype=np.float32)), "dim": 512}
        return httpx.Response(200, json=_envelope(data))

    provider = _provider_with_transport(handler)
    try:
        result = await provider.embedding(EmbeddingInput(model="clip", text="a photo of a cat"))
        assert result.data.dim == 512
        assert result.data.embedding.shape == [1, 512]
        assert len(result.data.embedding.values) == 512
    finally:
        await provider.close()


# --- Value images -----------------------------------------------------------------------------------------------
#
# DATA-66: a uint64 view whose invalid value, 2⁶⁴ − 1, and the second end of its range, 2⁵³, are beyond 2⁵³ − 1. They
# travel as the strings of their digits, and the first end of the range, 2⁵³ − 1, as a JSON number.

_LAST_EXACT = 9007199254740991  # 2⁵³ − 1
_FIRST_ROUNDED = 9007199254740992  # 2⁵³
_UINT64_MAX = 18446744073709551615  # 2⁶⁴ − 1
_WIDE = PixelValueSpec(modality="intensity", dtype="uint64", invalid_values=(_UINT64_MAX,))
_WIDE_DEFAULT = PixelValueSpec(
    modality="intensity",
    dtype="uint64",
    invalid_values=(_UINT64_MAX,),
    default_display_range=(_LAST_EXACT, _FIRST_ROUNDED),
)
_DEPTH = PixelValueSpec(modality="depth", dtype="uint16", unit="m", scale=0.001, default_display_range=(1000, 1200))
_PHOTO = "data:image/jpeg;base64,AAAA"

_SEGMENTATION_ANSWER = {"masks": [[_MASK_WIRE]], "scores": _ndarray_wire(np.array([0.9], dtype=np.float32))}
_DETECTION_ANSWER = {"boxes": [[0, 0, 2, 2]], "scores": [0.9], "classes": ["car"]}
_TRACKING_ANSWER = {"frames": [{"frameIndex": 0, "objects": [{"trackId": 1, "mask": _MASK_WIRE}]}]}
_VLM_ANSWER = {"generatedText": "a depth map", "usage": {"promptTokens": 1, "completionTokens": 2, "totalTokens": 3}}
# What a server writes of a uint64 image read on 2⁵³ − 1 to 2⁶⁴ − 1: the digits of the second end.
_READ_WIRE = {"range": [_LAST_EXACT, str(_UINT64_MAX)], "width": 3, "height": 2}


def _embedding_answer(count: int) -> dict:
    return {"embeddings": _ndarray_wire(np.ones((count, 4), dtype=np.float32)), "dim": 4}


def _recording_provider(answer: dict) -> tuple[PixanoInferenceProvider, list[httpx.Request]]:
    """A provider whose server answers each call with `answer`, and keeps the requests it gets."""
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/v1/inference/tracking/jobs":
            return httpx.Response(202, json=_job_wire("running", None))
        return httpx.Response(200, json=_envelope(answer))

    return _provider_with_transport(handler), requests


def _segmentation(**fields) -> ImageMaskGenerationInput:
    return ImageMaskGenerationInput(image=_FRAME, model="sam2", points=[[[1, 2]]], labels=[[1]], **fields)


def _detection(**fields) -> DetectionInput:
    return DetectionInput(image=_FRAME, model="grounding-dino", classes=["car"], **fields)


def _tracking(**fields) -> VideoMaskGenerationInput:
    return VideoMaskGenerationInput(
        video=[_FRAME, _FRAME], model="sam2-video", objects_ids=[1], frame_indexes=[0], boxes=[[0, 0, 2, 2]], **fields
    )


@pytest.mark.asyncio
async def test_segmentation_sends_pixel_values_and_range_exactly():
    provider, requests = _recording_provider(_SEGMENTATION_ANSWER)
    try:
        await provider.image_mask_generation(_segmentation(pixel_values=_WIDE, range=(_LAST_EXACT, _FIRST_ROUNDED)))
    finally:
        await provider.close()

    text = requests[0].content.decode()
    # 2⁵³ − 1 stays a number, 2⁵³ and 2⁶⁴ − 1 become the strings of their digits.
    assert re.search(r'"range":\s*\[9007199254740991,\s*"9007199254740992"\]', text)
    assert re.search(r'"invalidValues":\s*\["18446744073709551615"\]', text)
    body = json.loads(text)
    assert body["range"] == [_LAST_EXACT, str(_FIRST_ROUNDED)]
    assert body["pixelValues"]["dtype"] == "uint64"
    # The server reads the exact whole numbers back.
    sent = SegmentationRequest.model_validate_json(requests[0].content)
    assert sent.range == (_LAST_EXACT, _FIRST_ROUNDED)
    assert sent.pixel_values is not None
    assert sent.pixel_values.invalid_values == [_UINT64_MAX]
    assert [type(number) for number in (*sent.range, *sent.pixel_values.invalid_values)] == [int, int, int]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "build", "answer", "request_type"),
    [
        pytest.param(
            "image_mask_generation", _segmentation, _SEGMENTATION_ANSWER, SegmentationRequest, id="segmentation"
        ),
        pytest.param("detection", _detection, _DETECTION_ANSWER, DetectionRequest, id="detection"),
        pytest.param("video_mask_generation", _tracking, _TRACKING_ANSWER, TrackingRequestV1, id="tracking"),
    ],
)
async def test_without_a_range_the_default_display_range_is_sent(call, build, answer, request_type):
    provider, requests = _recording_provider(answer)
    try:
        await getattr(provider, call)(build(pixel_values=_WIDE_DEFAULT))
        await getattr(provider, call)(build(pixel_values=_WIDE_DEFAULT, range=(5, 2**60)))
        await getattr(provider, call)(build(pixel_values=_WIDE))
        await getattr(provider, call)(build())
    finally:
        await provider.close()

    default, chosen, none, ordinary = (request_type.model_validate_json(request.content) for request in requests)
    # Nobody chose a range: the view's default display range, exact (INF-37, DATA-63).
    assert default.range == (_LAST_EXACT, _FIRST_ROUNDED)
    assert json.loads(requests[0].content)["range"] == [_LAST_EXACT, str(_FIRST_ROUNDED)]
    # The caller's range comes before it.
    assert chosen.range == (5, 2**60)
    # A view that declares no default sends none: the server takes the automatic range (INF-39).
    assert none.range is None
    assert none.pixel_values is not None and none.pixel_values.dtype == "uint64"
    # An ordinary image carries neither, as before.
    assert (ordinary.pixel_values, ordinary.range) == (None, None)
    ordinary_body = json.loads(requests[3].content)
    assert (ordinary_body["pixelValues"], ordinary_body["range"]) == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("declared", "value_range", "field"),
    [
        pytest.param({"default_display_range": (0, 1e19)}, None, "defaultDisplayRange", id="the-views-default"),
        pytest.param({"valid_range": (0, 1e19)}, (0, 1e19), "validRange", id="the-callers-range"),
    ],
)
async def test_a_float_end_beyond_2_53_goes_as_its_digits_in_a_view_of_whole_numbers(declared, value_range, field):
    """DATA-66: a view of an integer type holds whole numbers. A float end of the range of its call beyond 2⁵³ − 1
    goes as its digits, as the same number goes in the pixel values of the same body, and the server reads an int."""
    provider, requests = _recording_provider(_SEGMENTATION_ANSWER)
    spec = PixelValueSpec(modality="counts", dtype="uint64", **declared)
    try:
        await provider.image_mask_generation(_segmentation(pixel_values=spec, range=value_range))
    finally:
        await provider.close()

    text = requests[0].content.decode()
    assert re.search(rf'"{field}":\s*\[0,\s*"10000000000000000000"\]', text)
    assert re.search(r'"range":\s*\[0,\s*"10000000000000000000"\]', text)
    sent = SegmentationRequest.model_validate_json(requests[0].content)
    assert sent.range == (0, 10**19) and [type(end) for end in sent.range] == [int, int]


@pytest.mark.asyncio
async def test_tracking_and_tracking_jobs_send_pixel_values_and_range():
    provider, requests = _recording_provider(_TRACKING_ANSWER)
    try:
        await provider.video_mask_generation(_tracking(pixel_values=_WIDE, range=(_LAST_EXACT, _FIRST_ROUNDED)))
        await provider.submit_video_mask_generation_job(_tracking(pixel_values=_DEPTH))
        # Tracking by detection: no prompt, the same fields.
        await provider.submit_video_mask_generation_job(
            VideoMaskGenerationInput(
                video=[_FRAME], model="yolo-bytetrack", pixel_values=_WIDE, range=(0, _UINT64_MAX)
            )
        )
    finally:
        await provider.close()

    assert [request.url.path for request in requests] == [
        "/v1/inference/tracking",
        "/v1/inference/tracking/jobs",
        "/v1/inference/tracking/jobs",
    ]
    synchronous, job, prompt_free = (TrackingRequestV1.model_validate_json(request.content) for request in requests)
    assert synchronous.range == (_LAST_EXACT, _FIRST_ROUNDED)
    assert synchronous.pixel_values is not None and synchronous.pixel_values.invalid_values == [_UINT64_MAX]
    assert json.loads(requests[0].content)["range"] == [_LAST_EXACT, str(_FIRST_ROUNDED)]
    assert job.range == (1000, 1200)
    assert job.pixel_values is not None
    assert (job.pixel_values.modality, job.pixel_values.unit, job.pixel_values.scale) == ("depth", "m", 0.001)
    assert prompt_free.range == (0, _UINT64_MAX)
    assert json.loads(requests[2].content)["range"] == [0, str(_UINT64_MAX)]


@pytest.mark.asyncio
async def test_vlm_and_embedding_send_one_entry_per_image():
    provider, requests = _recording_provider(_VLM_ANSWER)
    try:
        await provider.vlm(
            VLMInput(
                model="qwen",
                prompt="What is far?",
                images=[_FRAME, _PHOTO],
                pixel_values=[_WIDE, None],
                range=[(5, 2**60), None],
            )
        )
        await provider.vlm(
            VLMInput(model="qwen", prompt="What is far?", images=[_FRAME, _PHOTO], pixel_values=[_DEPTH, None])
        )
        await provider.vlm(
            VLMInput(model="qwen", prompt="What is it?", images=[_PHOTO, _PHOTO], pixel_values=[None, None])
        )
    finally:
        await provider.close()

    chosen, default, ordinary = (VLMRequest.model_validate_json(request.content) for request in requests)
    assert chosen.range == [(5, 2**60), None]
    assert chosen.pixel_values is not None and chosen.pixel_values[1] is None
    assert chosen.pixel_values[0] is not None and chosen.pixel_values[0].invalid_values == [_UINT64_MAX]
    assert json.loads(requests[0].content)["range"] == [[5, str(2**60)], None]
    # Each image without a chosen range takes the default of its own view.
    assert default.range == [(1000, 1200), None]
    # A call of ordinary images carries neither, as before.
    assert (ordinary.pixel_values, ordinary.range) == (None, None)

    provider, requests = _recording_provider(_embedding_answer(2))
    try:
        await provider.embedding(
            EmbeddingInput(model="clip", image=[_FRAME, _PHOTO], pixel_values=[_WIDE_DEFAULT, None])
        )
        await provider.embedding(EmbeddingInput(model="clip", image=_FRAME, pixel_values=_DEPTH, range=(0, 65535)))
        await provider.embedding(EmbeddingInput(model="clip", image=_FRAME, pixel_values=_DEPTH))
        await provider.embedding(EmbeddingInput(model="clip", image=[_PHOTO, _PHOTO]))
    finally:
        await provider.close()

    batch, one_chosen, one_default, ordinary = (EmbeddingRequest.model_validate_json(r.content) for r in requests)
    assert batch.range == [(_LAST_EXACT, _FIRST_ROUNDED), None]
    assert isinstance(batch.pixel_values, list) and batch.pixel_values[1] is None
    assert json.loads(requests[0].content)["range"] == [[_LAST_EXACT, str(_FIRST_ROUNDED)], None]
    # One image: one value, as the wire has it.
    assert one_chosen.range == (0, 65535)
    assert one_default.range == (1000, 1200)
    assert one_default.pixel_values is not None and not isinstance(one_default.pixel_values, list)
    assert (ordinary.pixel_values, ordinary.range) == (None, None)


@pytest.mark.asyncio
async def test_the_bytes_of_a_npy_and_a_tiff_reach_the_server_as_their_files(tmp_path):
    npy = save_npy(tmp_path / "depth.npy", pixels_of("float32")).read_bytes()
    tiff = write_tiff(tmp_path / "heat.tif", pixels_of("uint16")).read_bytes()
    provider, requests = _recording_provider(_SEGMENTATION_ANSWER)
    try:
        await provider.image_mask_generation(ImageMaskGenerationInput(image=npy, model="sam2", points=[[[1, 2]]]))
        await provider.image_mask_generation(ImageMaskGenerationInput(image=tiff, model="sam2", points=[[[1, 2]]]))
    finally:
        await provider.close()

    images = [json.loads(request.content)["image"] for request in requests]
    # Named by their own type, never as a PNG, and the same bytes (INF-36).
    assert images == [
        "data:application/x-npy;base64," + base64.b64encode(npy).decode("ascii"),
        "data:image/tiff;base64," + base64.b64encode(tiff).decode("ascii"),
    ]

    provider, requests = _recording_provider(_TRACKING_ANSWER)
    try:
        await provider.video_mask_generation(
            VideoMaskGenerationInput(
                video=[npy, tiff], model="sam2-video", objects_ids=[1], frame_indexes=[0], boxes=[[0, 0, 2, 2]]
            )
        )
    finally:
        await provider.close()

    video = json.loads(requests[0].content)["video"]
    assert [frame.split(";", 1)[0] for frame in video] == ["data:application/x-npy", "data:image/tiff"]


@pytest.mark.asyncio
async def test_answers_keep_the_ranges_and_sizes_the_server_read_exactly():
    provider, _ = _recording_provider({**_SEGMENTATION_ANSWER, "media": [_READ_WIRE]})
    try:
        segmentation = await provider.image_mask_generation(_segmentation(pixel_values=_WIDE))
    finally:
        await provider.close()
    provider, _ = _recording_provider({**_DETECTION_ANSWER, "media": [_READ_WIRE]})
    try:
        detection = await provider.detection(_detection(pixel_values=_WIDE))
    finally:
        await provider.close()
    provider, _ = _recording_provider({**_VLM_ANSWER, "media": [_READ_WIRE, {}]})
    try:
        vlm = await provider.vlm(
            VLMInput(model="qwen", prompt="?", images=[_FRAME, _PHOTO], pixel_values=[_WIDE, None])
        )
    finally:
        await provider.close()
    provider, _ = _recording_provider({**_embedding_answer(1), "media": [_READ_WIRE]})
    try:
        embedding = await provider.embedding(EmbeddingInput(model="clip", image=_FRAME, pixel_values=_WIDE))
    finally:
        await provider.close()

    for result in (segmentation, detection, vlm, embedding):
        read = result.data.media[0]
        assert read.range == (_LAST_EXACT, _UINT64_MAX)
        assert [type(number) for number in read.range] == [int, int]
        assert (read.width, read.height) == (3, 2)
    # An ordinary image: the server says nothing of it.
    assert (vlm.data.media[1].range, vlm.data.media[1].width, vlm.data.media[1].height) == (None, None, None)

    tracked = {**_TRACKING_ANSWER, "range": [0, str(_UINT64_MAX)], "media": [_READ_WIRE, _READ_WIRE]}

    def tracking_server(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/jobs/job-1":
            return httpx.Response(200, json=_job_wire("completed", tracked))
        return httpx.Response(200, json=_envelope(tracked))

    provider = _provider_with_transport(tracking_server)
    try:
        tracking = await provider.video_mask_generation(_tracking(pixel_values=_WIDE))
        job = await provider.get_video_mask_generation_job("job-1")
    finally:
        await provider.close()

    for output in (tracking.data, job.data):
        # The range of the video, which a later call on it sends back (INF-39).
        assert output.range == (0, _UINT64_MAX)
        assert [type(number) for number in output.range] == [int, int]
        assert [read.range for read in output.media] == [(_LAST_EXACT, _UINT64_MAX)] * 2


@pytest.mark.asyncio
async def test_an_answer_that_says_nothing_of_its_images_reads_as_none():
    provider, _ = _recording_provider(_SEGMENTATION_ANSWER)
    try:
        segmentation = await provider.image_mask_generation(_segmentation())
    finally:
        await provider.close()
    provider, _ = _recording_provider(_TRACKING_ANSWER)
    try:
        tracking = await provider.video_mask_generation(_tracking())
    finally:
        await provider.close()

    assert segmentation.data.media is None
    assert (tracking.data.range, tracking.data.media) == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("call", "build", "said"),
    [
        pytest.param(
            "vlm",
            lambda: VLMInput(model="qwen", prompt="?", range=[(0, 1)]),
            "'range' goes with the images of the call",
            id="vlm-ranges-without-images",
        ),
        pytest.param(
            "vlm",
            lambda: VLMInput(model="qwen", prompt="?", images=[_FRAME], pixel_values=[_DEPTH, _DEPTH]),
            "'pixel_values' has 2 values for 1 images",
            id="vlm-pixel-values-of-another-length",
        ),
        pytest.param(
            "vlm",
            lambda: VLMInput(
                model="qwen",
                prompt=[
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {"url": _FRAME},
                                "pixel_values": {"modality": "depth", "dtype": "complex64"},
                            }
                        ],
                    }
                ],
            ),
            "pixel_values.dtype",
            id="vlm-prompt-image-of-a-type-no-view-declares",
        ),
        pytest.param(
            "embedding",
            lambda: EmbeddingInput(model="clip", image=[_FRAME, _PHOTO], pixel_values=[_DEPTH]),
            "'pixel_values' has 1 values for 2 images",
            id="embedding-pixel-values-of-another-length",
        ),
        pytest.param(
            "embedding",
            lambda: EmbeddingInput(model="clip", image=[_FRAME, _PHOTO], range=[(0, 1), None, None]),
            "'range' has 3 values for 2 images",
            id="embedding-ranges-of-another-length",
        ),
        pytest.param(
            "embedding",
            lambda: EmbeddingInput(model="clip", image=_FRAME, text="a cat"),
            "exactly one of 'image' or 'text'",
            id="embedding-image-and-text",
        ),
        pytest.param(
            "image_mask_generation",
            lambda: _segmentation(pixel_values=_DEPTH, range=(1200, 1000)),
            "range: Value error, the first number must be below the second",
            id="segmentation-range-not-ordered",
        ),
        pytest.param(
            "image_mask_generation",
            lambda: ImageMaskGenerationInput(image=_FRAME, model="sam2", points=[[[1, 2, 3]]], labels=[[1]]),
            "Each point should have 2 coordinates",
            id="segmentation-point-of-three-coordinates",
        ),
        pytest.param(
            "image_mask_generation",
            lambda: _segmentation(image_embedding=NDArrayData(values=[0.0, 1.0, 2.0], shape=[2, 2])),
            "cannot reshape",
            id="segmentation-embedding-that-does-not-fill-its-shape",
        ),
        pytest.param(
            "detection",
            lambda: _detection(range=(0, float("nan"))),
            "expected a finite number",
            id="detection-range-not-finite",
        ),
        pytest.param(
            "video_mask_generation",
            lambda: _tracking(pixel_values=_DEPTH, range=(0, "1e3")),
            "expected a number, or a whole number as the string of its digits",
            id="tracking-range-of-text",
        ),
        pytest.param(
            "video_mask_generation",
            lambda: _tracking(interval={"start_frame": 0}),
            "endFrame: Field required",
            id="tracking-interval-without-its-end",
        ),
        pytest.param(
            "video_mask_generation",
            lambda: VideoMaskGenerationInput(
                video=[_FRAME], model="sam2-video", objects_ids=[1], frame_indexes=[0], boxes=[[0, 0, 2]]
            ),
            None,  # Pixano's conversion of the box fails, with Python's own words.
            id="tracking-flat-box-of-three-coordinates",
        ),
    ],
)
async def test_a_request_that_the_wire_refuses_is_a_422_request_error(call, build, said):
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("a request that the wire refuses must not be sent")

    provider = _provider_with_transport(handler)
    try:
        with pytest.raises(InferenceRequestError) as excinfo:
            await getattr(provider, call)(build())
    finally:
        await provider.close()

    # INF-30: answered 422, as one that the route's own types refuse, with the reason.
    assert (excinfo.value.status_code, excinfo.value.code) == (422, "invalid_request")
    if said is not None:
        assert said in str(excinfo.value)
