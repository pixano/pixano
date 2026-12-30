# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Inference router, aligned to the pixano-inference `/v1` task vocabulary.

Exposes a single ``/inference`` surface: connect/discovery plus the execution routes
(``image_mask_generation``/``video_mask_generation``/``vlm``/``detection``). App-level request
models resolve dataset media and remap sequence-frame windows; the provider speaks to the server.

A call that sends a value image carries the pixel values of its view and the range that its caller
chose (INF-37). The routes that read a view of a dataset take the pixel values from the dataset, the
others take them from their body, and every route takes the range from its body: two numbers, a whole
number beyond ±(2⁵³ − 1) given as the string of its digits, read exactly (DATA-66). Without a range,
the provider sends the ``default_display_range`` of the view, else none
(`pixano.inference.wire_values.call_range`).
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pixano_inference.schemas import ValueRange
from pixano_inference.schemas.value_images import check_aligned
from pydantic import BaseModel, Field, SecretStr, model_validator
from typing_extensions import Self

from pixano.api.routers._deps import catalogue_dep, get_dataset_dep
from pixano.api.settings import Settings, get_settings
from pixano.datasets import Dataset
from pixano.datasets.pixel_values import PixelValueSpec
from pixano.datasets.utils.errors import DatasetAccessError
from pixano.db import Catalogue
from pixano.inference.exceptions import InferenceRequestError, ProviderConnectionError, ProviderNotFoundError
from pixano.inference.media import bytes_to_data_uri
from pixano.inference.provider import InferenceProvider
from pixano.inference.providers.pixano_inference import PixanoInferenceProvider
from pixano.inference.registry import get_provider
from pixano.inference.types import (
    DetectionInput,
    EmbeddingInput,
    ImageMaskGenerationInput,
    InferenceTask,
    NDArrayData,
    VideoMaskGenerationInput,
    VLMInput,
)


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/inference", tags=["Inference"])
IMAGE_TABLE = "images"
SFRAME_TABLE = "sequence_frames"
TRACKING_JOB_TERMINAL_STATES = {"completed", "failed", "canceled"}
# One tracking run is one request to the inference server: a tracking-by-detection model assigns its track ids
# per request, so a video cannot be split, and the request carries the frames as base64 under the server's body
# limit (100 MB by default).
MAX_TRACKING_FRAMES = 600

# Default URLs for providers that have well-known endpoints.
_DEFAULT_PROVIDER_URLS: dict[str, str] = {
    "openai": "https://api.openai.com",
    "gemini": "https://generativelanguage.googleapis.com",
    "ollama": "http://localhost:11434",
    "litellm": "http://localhost:4000",
}


@dataclass
class TrackingJobRecord:
    """Record of a submitted video mask generation job."""

    provider_name: str
    provider_job_id: str
    resolved_frame_indexes: list[int]
    terminal_payload: dict[str, Any] | None = None


TRACKING_JOB_REGISTRY: dict[str, TrackingJobRecord] = {}


# --- Response / request models ------------------------------------------------


class ConnectedProviderResponse(BaseModel):
    """One connected inference provider."""

    url: str | None = None


class InferenceRegistryResponse(BaseModel):
    """Connected inference providers, keyed by provider name."""

    connected: bool
    providers: dict[str, ConnectedProviderResponse]
    default_provider: str | None = None


class ServerInfoResponse(BaseModel):
    """Inference server info (version + models mapped to tasks)."""

    version: str
    models: list[str]
    models_to_task: dict[str, str]


class ModelInfoResponse(BaseModel):
    """Model information."""

    name: str
    task: str
    provider_name: str
    model_path: str | None = None
    model_class: str | None = None
    # How the model is called, when the server publishes it (pixano-inference >= 0.7.1).
    interface: dict[str, Any] | None = None


class ConnectInferenceServerRequest(BaseModel):
    """Request schema for connecting an inference server.

    The key travels here, in the body, and never in the URL: a URL ends up in access logs, in proxies and in
    browser histories.
    """

    url: str | None = None
    provider_type: str = "pixano-inference"
    api_key: SecretStr | None = None


class VLMRequest(BaseModel):
    """Request schema for VLM inference.

    ``range`` goes with the images that ``image_ids`` names, one per image, null for an image that the
    caller gives none: each value image is read on its own range, else on the ``default_display_range``
    of its view (INF-37). The pixel values come from the views of the dataset.
    """

    model: str
    provider_name: str | None = None
    prompt: str | list[dict[str, Any]]
    dataset_id: str | None = None
    image_ids: list[str] | None = None
    max_new_tokens: int | None = None
    temperature: float = 1.0
    range: list[ValueRange | None] | None = None

    @model_validator(mode="after")
    def _ranges_go_with_the_images(self) -> Self:
        """Refuse ranges that do not go with the images of the call, one per image (API-5).

        The route reads the images only when the request names both the dataset and the images.
        """
        if self.range is None:
            return self
        if not self.dataset_id or not self.image_ids:
            raise ValueError(
                "'range' goes with the images that 'image_ids' names in the dataset 'dataset_id': "
                "give both, or no range."
            )
        if len(self.range) != len(self.image_ids):
            raise ValueError(
                f"'range' has {len(self.range)} values for {len(self.image_ids)} images: give one per image "
                "of 'image_ids', null for an image without one."
            )
        return self


class DetectionRequest(BaseModel):
    """Request schema for object detection inference.

    The image comes with the pixel values of its view, in the JSON form that a dataset's description
    answers them (API-95), and the range to read it on, if it is a value image (INF-37).
    """

    model: str
    provider_name: str | None = None
    image: str
    classes: list[str] | str
    box_threshold: float = 0.5
    text_threshold: float = 0.5
    pixel_values: PixelValueSpec | None = None
    range: ValueRange | None = None


class EmbeddingRequest(BaseModel):
    """Request schema for embedding inference (exactly one of image/text).

    ``pixel_values`` and ``range`` go with the images: one value for one image, and for a list of images
    a list as long, null for an image that has none (INF-37). A call of texts carries neither.
    """

    model: str
    provider_name: str | None = None
    image: list[str] | str | None = None
    text: list[str] | str | None = None
    normalize: bool = True
    pixel_values: list[PixelValueSpec | None] | PixelValueSpec | None = None
    range: list[ValueRange | None] | ValueRange | None = None

    @model_validator(mode="after")
    def _values_go_with_the_images(self) -> Self:
        """Refuse pixel values and ranges that are not one per image (API-5)."""
        check_aligned(self.image, "pixel_values", self.pixel_values)
        check_aligned(self.image, "range", self.range)
        return self


class NDArrayRequest(BaseModel):
    """Request schema for an N-dimensional array."""

    values: list[float]
    shape: list[int]


class ImageMaskGenerationRequest(BaseModel):
    """Request schema for image mask generation inference.

    ``range`` is the range on which the caller shows the image of the view, if it is a value image: the
    pixel values come from the view (INF-37).
    """

    model: str
    provider_name: str | None = None
    dataset_id: str
    view_id: str
    image_embedding: NDArrayRequest | None = None
    high_resolution_features: list[NDArrayRequest] | None = None
    mask_input: NDArrayRequest | None = None
    reset_predictor: bool = True
    points: list[list[list[int]]] | None = None
    labels: list[list[int]] | None = None
    boxes: list[list[int]] | None = None
    num_multimask_outputs: int = 1
    multimask_output: bool = False
    return_image_embedding: bool = False
    return_logits: bool = False
    range: ValueRange | None = None


class VideoTrackingIntervalRequest(BaseModel):
    """Request schema for a video mask generation frame interval."""

    start_frame: int = Field(ge=0)
    end_frame: int = Field(ge=0)
    direction: Literal["forward", "backward"] = "forward"


class VideoTrackingPointPromptRequest(BaseModel):
    """Request schema for a point prompt in video mask generation."""

    x: int
    y: int
    label: int = Field(ge=0, le=1)


class VideoTrackingBoxPromptRequest(BaseModel):
    """Request schema for a bounding box prompt in video mask generation."""

    x: int
    y: int
    width: int
    height: int


class VideoTrackingMaskPromptRequest(BaseModel):
    """Request schema for a mask prompt in video mask generation."""

    size: list[int]
    counts: str | list[int]


class VideoTrackingKeyframeRequest(BaseModel):
    """Request schema for a keyframe with prompts in video mask generation."""

    frame_index: int = Field(ge=0)
    points: list[VideoTrackingPointPromptRequest] | None = None
    box: VideoTrackingBoxPromptRequest | None = None
    mask: VideoTrackingMaskPromptRequest | None = None


class VideoMaskGenerationRequest(BaseModel):
    """Request schema for video mask generation inference.

    A prompted request names the objects (``objects_ids``, with one keyframe or flat prompt each). A
    prompt-free request (tracking by detection) names none; ``classes`` and ``box_threshold`` then
    restrict what the model follows.

    ``range`` is the range of the view, on which the model reads each frame of the window that is a value
    image: the pixel values come from the view (INF-37).
    """

    model: str
    provider_name: str | None = None
    dataset_id: str
    record_id: str
    view_name: str
    start_frame_index: int = Field(ge=0)
    frame_count: int = Field(ge=1)
    objects_ids: list[int] = Field(default_factory=list)
    prompt_frame_indexes: list[int] = Field(default_factory=list)
    points: list[list[list[int]]] | None = None
    labels: list[list[int]] | None = None
    boxes: list[list[int]] | None = None
    propagate: bool = True
    interval: VideoTrackingIntervalRequest | None = None
    keyframes: list[VideoTrackingKeyframeRequest] | None = None
    classes: list[str] | str | None = None
    box_threshold: float | None = None
    range: ValueRange | None = None


class VideoTrackingObjectResponse(BaseModel):
    """Response schema for one tracked object in one frame: a mask, or a box with its score and class."""

    track_id: int
    box: list[float] | None = None
    score: float | None = None
    class_name: str | None = None
    mask: VideoTrackingMaskPromptRequest | None = None


class VideoTrackingFrameResponse(BaseModel):
    """Response schema for the objects tracked in one frame (``frame_index`` is a dataset frame index)."""

    frame_index: int
    objects: list[VideoTrackingObjectResponse] = Field(default_factory=list)


class VideoTrackingTaskOutputResponse(BaseModel):
    """Response schema for video mask generation task output: for each frame, the objects tracked in it."""

    frames: list[VideoTrackingFrameResponse]


class VideoTrackingJobStatusResponse(BaseModel):
    """Response schema for video mask generation job status."""

    job_id: str
    status: Literal["queued", "running", "completed", "failed", "canceled"]
    detail: str | None = None
    data: VideoTrackingTaskOutputResponse | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    timestamp: str | None = None
    processing_time: float = 0.0


# --- Provider helpers ---------------------------------------------------------


def _normalize_provider_url(url: str) -> str:
    normalized_url = url.strip()
    parsed = urlparse(normalized_url)
    if not normalized_url or parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Invalid inference server URL")
    try:
        parsed.port
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid inference server URL") from exc
    return normalized_url


def _build_provider_name(provider_type: str, url: str) -> str:
    parsed = urlparse(url)
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    return f"{provider_type}@{parsed.hostname}:{port}"


def _get_default_provider(settings: Settings) -> InferenceProvider:
    if not settings.inference_providers or not settings.default_inference_provider:
        raise HTTPException(status_code=404, detail="No inference provider connected")
    provider = settings.inference_providers.get(settings.default_inference_provider)
    if provider is None:
        raise HTTPException(status_code=404, detail="No inference provider connected")
    return provider


def _get_provider(settings: Settings, provider_name: str | None = None) -> InferenceProvider:
    if provider_name:
        provider = settings.inference_providers.get(provider_name)
        if provider is None:
            raise HTTPException(status_code=404, detail=f"Unknown inference provider '{provider_name}'")
        return provider
    return _get_default_provider(settings)


def _get_provider_name(settings: Settings, provider_name: str | None = None) -> str:
    if provider_name:
        return provider_name
    if not settings.default_inference_provider:
        raise HTTPException(status_code=404, detail="No inference provider connected")
    return settings.default_inference_provider


def _resolve_view_media(dataset: Dataset, view_id: str) -> tuple[bytes, PixelValueSpec | None]:
    """Read the file that a view row embeds, with the pixel values that its view declares (INF-37).

    Args:
        dataset: The dataset of the view.
        view_id: The ID of the row, an image or a frame.

    Returns:
        The bytes that the row embeds, the file that the dataset holds (INF-36), and the pixel values of
        its logical view, None when the view declares none.

    Raises:
        HTTPException: 400 when a view table cannot be read, 404 when no row of that ID embeds its bytes.
    """
    for table_name in (IMAGE_TABLE, SFRAME_TABLE):
        try:
            media = dataset.get_view_media(table_name, view_id)
        except DatasetAccessError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if media is not None:
            return media.raw_bytes, dataset.info.pixel_values.get(media.logical_name)
    raise HTTPException(
        status_code=404,
        detail=f"View '{view_id}' was not found or has no embedded binary content.",
    )


def _resolve_tracking_frames(
    dataset: Dataset,
    record_id: str,
    view_name: str,
    start_frame_index: int,
    frame_count: int,
) -> list[tuple[int, bytes]]:
    try:
        frames = dataset.get_temporal_view_batch(
            SFRAME_TABLE,
            record_id=record_id,
            view_name=view_name,
            start_frame=start_frame_index,
            batch_size=frame_count,
        )
    except DatasetAccessError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not frames:
        raise HTTPException(status_code=404, detail="No sequence frames found for the requested window.")
    resolved_frames = [(frame_index, blob_data) for frame_index, blob_data, _ in frames]
    if not all(blob_data for _, blob_data in resolved_frames):
        raise HTTPException(status_code=404, detail="One or more sequence frames have no embedded binary content.")
    return resolved_frames


def _to_window_relative_indexes(prompt_frame_indexes: list[int], resolved_frame_indexes: list[int]) -> list[int]:
    index_lookup = {frame_index: offset for offset, frame_index in enumerate(resolved_frame_indexes)}
    missing = [frame_index for frame_index in prompt_frame_indexes if frame_index not in index_lookup]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Prompt frame indexes are outside the requested frame window: {missing}",
        )
    return [index_lookup[frame_index] for frame_index in prompt_frame_indexes]


def _to_absolute_frame_indexes(provider_frame_indexes: list[int], resolved_frame_indexes: list[int]) -> list[int]:
    if all(0 <= frame_index < len(resolved_frame_indexes) for frame_index in provider_frame_indexes):
        return [resolved_frame_indexes[frame_index] for frame_index in provider_frame_indexes]
    if all(frame_index in resolved_frame_indexes for frame_index in provider_frame_indexes):
        return provider_frame_indexes
    raise HTTPException(
        status_code=500,
        detail=f"Tracking provider returned frame indexes outside the resolved window: {provider_frame_indexes}",
    )


def _serialize_tracking_keyframes(
    keyframes: list[VideoTrackingKeyframeRequest] | None, resolved_frame_indexes: list[int]
) -> tuple[list[int], list[dict[str, Any]] | None]:
    """Convert structured keyframes to window-relative dicts (box already x,y,w,h).

    Returns the keyframes' absolute frame indexes and the serialized payloads (which carry
    point/box/mask prompts through to the provider — the only path that supports mask prompts).
    """
    if not keyframes:
        return [], None
    absolute_indexes = [keyframe.frame_index for keyframe in keyframes]
    relative_indexes = _to_window_relative_indexes(absolute_indexes, resolved_frame_indexes)
    serialized: list[dict[str, Any]] = []
    for keyframe, relative_index in zip(keyframes, relative_indexes, strict=False):
        payload: dict[str, Any] = {"frame_index": relative_index}
        if keyframe.points is not None:
            payload["points"] = [point.model_dump() for point in keyframe.points]
        if keyframe.box is not None:
            payload["box"] = keyframe.box.model_dump()
        if keyframe.mask is not None:
            payload["mask"] = keyframe.mask.model_dump()
        serialized.append(payload)
    return absolute_indexes, serialized


def _serialize_tracking_interval(
    interval: VideoTrackingIntervalRequest | None, resolved_frame_indexes: list[int]
) -> dict[str, Any] | None:
    if interval is None:
        return None
    relative_start, relative_end = _to_window_relative_indexes(
        [interval.start_frame, interval.end_frame], resolved_frame_indexes
    )
    return {"start_frame": relative_start, "end_frame": relative_end, "direction": interval.direction}


def _parse_ndarray_request(array: NDArrayRequest | None) -> NDArrayData | None:
    if array is None:
        return None
    return NDArrayData(values=array.values, shape=array.shape)


def _parse_ndarray_request_list(arrays: list[NDArrayRequest] | None) -> list[NDArrayData] | None:
    if arrays is None:
        return None
    return [NDArrayData(values=array.values, shape=array.shape) for array in arrays if array is not None]


def _serialize_model_info(model: Any, provider_name: str) -> dict[str, Any]:
    return {
        "name": model.name,
        "task": model.task,
        "provider_name": provider_name,
        "model_path": model.model_path,
        "model_class": model.model_class,
        "interface": getattr(model, "interface", None),
    }


async def _get_model_task(provider: InferenceProvider, model_name: str) -> str | None:
    try:
        models = await provider.list_models()
    except Exception:
        models = []
    for model in models:
        if getattr(model, "name", None) == model_name:
            return getattr(model, "task", None)
    try:
        server_info = await provider.get_server_info()
    except Exception:
        return None
    return server_info.models_to_task.get(model_name)


async def _ensure_model_task(provider: InferenceProvider, model_name: str, expected_task: InferenceTask) -> None:
    actual_task = await _get_model_task(provider, model_name)
    if actual_task is None or actual_task == expected_task.value:
        return
    raise HTTPException(
        status_code=400,
        detail=f"Model '{model_name}' is a {actual_task} model; use /inference/{actual_task}",
    )


def _serialize_image_mask_generation_result(result: Any) -> dict[str, Any]:
    return {
        "data": {
            "masks": [[mask.to_dict() for mask in prompt_masks] for prompt_masks in result.data.masks],
            "scores": result.data.scores.to_dict(),
            "image_embedding": result.data.image_embedding.to_dict()
            if result.data.image_embedding is not None
            else None,
            "high_resolution_features": [feature.to_dict() for feature in result.data.high_resolution_features]
            if result.data.high_resolution_features is not None
            else None,
            "mask_logits": result.data.mask_logits.to_dict() if result.data.mask_logits is not None else None,
        },
        "timestamp": result.timestamp.isoformat(),
        "processing_time": result.processing_time,
        "metadata": result.metadata,
        "id": result.id,
        "status": result.status,
    }


def _serialize_tracked_frames(frames: list[Any], resolved_frame_indexes: list[int] | None) -> list[dict[str, Any]]:
    """Serialize tracked frames, remapping their window-relative indexes to dataset frame indexes."""
    frame_indexes = [frame.frame_index for frame in frames]
    if resolved_frame_indexes is not None:
        frame_indexes = _to_absolute_frame_indexes(frame_indexes, resolved_frame_indexes)
    return [
        {"frame_index": frame_index, "objects": [tracked.to_dict() for tracked in frame.objects]}
        for frame, frame_index in zip(frames, frame_indexes, strict=True)
    ]


def _serialize_video_mask_generation_result(result: Any, resolved_frame_indexes: list[int]) -> dict[str, Any]:
    return {
        "data": {"frames": _serialize_tracked_frames(result.data.frames, resolved_frame_indexes)},
        "timestamp": result.timestamp.isoformat(),
        "processing_time": result.processing_time,
        "metadata": result.metadata,
        "id": result.id,
        "status": result.status,
    }


def _serialize_tracking_job_status(
    result: Any, *, job_id: str, resolved_frame_indexes: list[int] | None = None
) -> dict[str, Any]:
    data = None
    if getattr(result, "data", None) is not None:
        data = {"frames": _serialize_tracked_frames(result.data.frames, resolved_frame_indexes)}
    timestamp = getattr(result, "timestamp", None)
    return {
        "job_id": job_id,
        "status": result.status,
        "detail": getattr(result, "detail", None),
        "data": data,
        "metadata": getattr(result, "metadata", {}) or {},
        "timestamp": timestamp.isoformat() if isinstance(timestamp, datetime) else None,
        "processing_time": getattr(result, "processing_time", 0.0),
    }


def _serialize_vlm_result(result: Any) -> dict[str, Any]:
    return {
        "data": {
            "generated_text": result.data.generated_text,
            "usage": {
                "prompt_tokens": result.data.usage.prompt_tokens,
                "completion_tokens": result.data.usage.completion_tokens,
                "total_tokens": result.data.usage.total_tokens,
            },
            "generation_config": result.data.generation_config,
        },
        "timestamp": result.timestamp.isoformat(),
        "processing_time": result.processing_time,
        "metadata": result.metadata,
        "id": result.id,
        "status": result.status,
    }


def _serialize_detection_result(result: Any) -> dict[str, Any]:
    return {
        "data": {"boxes": result.data.boxes, "scores": result.data.scores, "classes": result.data.classes},
        "timestamp": result.timestamp.isoformat(),
        "processing_time": result.processing_time,
        "metadata": result.metadata,
        "id": result.id,
        "status": result.status,
    }


def _raise_http_from_request_error(exc: InferenceRequestError) -> None:
    status = exc.status_code if exc.status_code and exc.status_code >= 400 else 502
    raise HTTPException(status_code=status, detail=str(exc)) from exc


def _build_video_mask_generation_input(
    request: VideoMaskGenerationRequest, catalogue: Catalogue
) -> tuple[VideoMaskGenerationInput, list[int]]:
    if request.frame_count > MAX_TRACKING_FRAMES:
        raise HTTPException(
            status_code=400,
            detail=(
                f"A tracking run covers at most {MAX_TRACKING_FRAMES} frames; narrow the frame range "
                f"(requested {request.frame_count})."
            ),
        )
    dataset = get_dataset_dep(request.dataset_id, catalogue)
    resolved_frames = _resolve_tracking_frames(
        dataset,
        record_id=request.record_id,
        view_name=request.view_name,
        start_frame_index=request.start_frame_index,
        frame_count=request.frame_count,
    )
    resolved_frame_indexes = [frame_index for frame_index, _ in resolved_frames]

    # Structured keyframes carry point/box/mask prompts through verbatim (window-relative); the
    # flat points/labels/boxes fields are the legacy path (boxes xyxy, converted by the provider).
    points = labels = boxes = None
    serialized_keyframes: list[dict[str, Any]] | None = None
    if request.keyframes:
        prompt_frame_indexes, serialized_keyframes = _serialize_tracking_keyframes(
            request.keyframes, resolved_frame_indexes
        )
    else:
        prompt_frame_indexes = request.prompt_frame_indexes
        points, labels, boxes = request.points, request.labels, request.boxes

    input_data = VideoMaskGenerationInput(
        model=request.model,
        video=[blob_data for _, blob_data in resolved_frames],
        objects_ids=request.objects_ids,
        frame_indexes=_to_window_relative_indexes(prompt_frame_indexes, resolved_frame_indexes),
        points=points,
        labels=labels,
        boxes=boxes,
        propagate=request.propagate,
        interval=_serialize_tracking_interval(request.interval, resolved_frame_indexes),
        keyframes=serialized_keyframes,
        classes=request.classes,
        box_threshold=request.box_threshold,
        # The frames are the rows of the logical view that the request names (INF-37).
        pixel_values=dataset.info.pixel_values.get(request.view_name),
        range=request.range,
    )
    return input_data, resolved_frame_indexes


def _resolve_dataset_images(
    dataset_id: str, image_ids: list[str], catalogue: Catalogue
) -> tuple[list[str | Path], list[PixelValueSpec | None]]:
    """Read the files of views of a dataset as ``data:`` URIs, each with the pixel values of its view.

    Each URI names its file by its own type, a TIFF and a ``.npy`` included (INF-36), and the images of
    one call may belong to several views, each declaring its own pixel values (INF-37).

    Returns:
        The URIs, in the order of the IDs, and the pixel values of the view of each, None for a view that
        declares none.
    """
    dataset = get_dataset_dep(dataset_id, catalogue)
    images: list[str | Path] = []
    pixel_values: list[PixelValueSpec | None] = []
    for image_id in image_ids:
        blob_data, view_pixel_values = _resolve_view_media(dataset, image_id)
        images.append(bytes_to_data_uri(blob_data))
        pixel_values.append(view_pixel_values)
    return images, pixel_values


# --- Connection & discovery routes -------------------------------------------


@router.get("/connected", response_model=InferenceRegistryResponse, operation_id="list_connected_providers")
def list_connected_providers(settings: Annotated[Settings, Depends(get_settings)]) -> InferenceRegistryResponse:
    """List connected inference providers."""
    providers = {
        name: ConnectedProviderResponse(url=getattr(provider, "url", None))
        for name, provider in settings.inference_providers.items()
    }
    return InferenceRegistryResponse(
        connected=len(providers) > 0,
        providers=providers,
        default_provider=settings.default_inference_provider,
    )


def _refuse_api_key_in_query(http_request: Request) -> None:
    """Refuse a key sent in the query string, where this route took it before.

    A dependency runs before the body is validated. A request in the old shape has no body: it is told where
    the key goes now, not that its body is missing.
    """
    if "api_key" in http_request.query_params:
        raise HTTPException(
            status_code=422,
            detail=(
                "The API key must not be sent in the query string. Send it in the JSON body of the request, "
                "as 'api_key', next to 'url' and 'provider_type'."
            ),
        )


@router.post(
    "/connect",
    operation_id="connect_inference_server",
    dependencies=[Depends(_refuse_api_key_in_query)],
)
async def connect_inference_server(
    request: ConnectInferenceServerRequest,
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict[str, Any]:
    """Connect to an inference server and register it as the default provider.

    The address, the provider type and the key all travel in the JSON body.
    """
    url = request.url
    provider_type = request.provider_type
    api_key = request.api_key.get_secret_value() if request.api_key is not None else None
    if url:
        resolved_url = _normalize_provider_url(url)
    elif provider_type in _DEFAULT_PROVIDER_URLS:
        resolved_url = _DEFAULT_PROVIDER_URLS[provider_type]
    else:
        raise HTTPException(status_code=400, detail=f"URL is required for provider type '{provider_type}'")

    provider: InferenceProvider
    if provider_type == "pixano-inference":
        try:
            provider = await PixanoInferenceProvider.connect(resolved_url, api_key=api_key)
        except ProviderConnectionError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        provider_name = "pixano-inference"
        # Singleton: replace any previously connected pixano-inference provider.
        previous = settings.inference_providers.get(provider_name)
        if previous is not None:
            try:
                await previous.close()
            except Exception:
                logger.warning("Failed to close previous pixano-inference provider", exc_info=True)
    else:
        kwargs: dict[str, Any] = {"url": resolved_url}
        if api_key is not None:
            kwargs["api_key"] = api_key
        try:
            provider = get_provider(provider_type, **kwargs)
            await provider.list_models()
        except ProviderNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ProviderConnectionError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=404, detail=f"Failed to connect to {provider_type} provider: {exc}"
            ) from exc
        provider_name = _build_provider_name(provider_type, resolved_url)

    settings.inference_providers[provider_name] = provider
    settings.default_inference_provider = provider_name
    return {"status": "connected", "provider": provider_name, "url": resolved_url}


@router.get("/models/list", response_model=list[ModelInfoResponse], operation_id="list_inference_models")
async def list_inference_models(
    settings: Annotated[Settings, Depends(get_settings)],
    task: Annotated[str | None, Query()] = None,
) -> list[dict[str, Any]]:
    """List available inference models across all connected providers."""
    if not settings.inference_providers:
        return []
    try:
        inference_task = InferenceTask(task) if task else None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Unsupported inference task '{task}'") from exc
    result: list[dict[str, Any]] = []
    for provider_name, provider in settings.inference_providers.items():
        try:
            models = await provider.list_models(task=inference_task)
            result.extend(_serialize_model_info(model, provider_name) for model in models)
        except Exception:
            logger.warning("Failed to list models from provider %s", provider_name, exc_info=True)
    return result


@router.get("/models/server-info", response_model=ServerInfoResponse, operation_id="get_inference_server_info")
async def get_inference_server_info(settings: Annotated[Settings, Depends(get_settings)]) -> ServerInfoResponse:
    """Return server info (version + models mapped to tasks) for the default provider."""
    provider = _get_default_provider(settings)
    try:
        info = await provider.get_server_info()
    except InferenceRequestError as exc:
        _raise_http_from_request_error(exc)
    return ServerInfoResponse(version=info.version, models=info.models, models_to_task=info.models_to_task)


# --- Execution routes --------------------------------------------------------


@router.post("/vlm", operation_id="vlm")
async def vlm(
    request: VLMRequest,
    settings: Annotated[Settings, Depends(get_settings)],
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> dict[str, Any]:
    """Run vision-language model inference.

    Each image of the dataset goes with the pixel values of its own view and the range that the request
    gives it (INF-37).
    """
    provider = _get_provider(settings, request.provider_name)
    resolved_images: list[str | Path] | None = None
    pixel_values: list[PixelValueSpec | None] | None = None
    if request.dataset_id and request.image_ids:
        resolved_images, views_pixel_values = await run_in_threadpool(
            _resolve_dataset_images, request.dataset_id, request.image_ids, catalogue
        )
        # A call whose views declare none carries none, as a call of ordinary images did before.
        if any(spec is not None for spec in views_pixel_values):
            pixel_values = views_pixel_values
    input_data = VLMInput(
        model=request.model,
        prompt=request.prompt,
        images=resolved_images,
        max_new_tokens=request.max_new_tokens,
        temperature=request.temperature,
        pixel_values=pixel_values,
        range=request.range,
    )
    try:
        result = await provider.vlm(input_data=input_data)
    except InferenceRequestError as exc:
        _raise_http_from_request_error(exc)
    return _serialize_vlm_result(result)


@router.post("/detection", operation_id="detect")
async def detect(request: DetectionRequest, settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, Any]:
    """Run object detection inference, on the pixel values and the range that the request gives (INF-37)."""
    provider = _get_provider(settings, request.provider_name)
    input_data = DetectionInput(
        model=request.model,
        image=request.image,
        classes=request.classes,
        box_threshold=request.box_threshold,
        text_threshold=request.text_threshold,
        pixel_values=request.pixel_values,
        range=request.range,
    )
    try:
        result = await provider.detection(input_data=input_data)
    except InferenceRequestError as exc:
        _raise_http_from_request_error(exc)
    return _serialize_detection_result(result)


@router.post("/embedding", operation_id="embedding")
async def embedding(request: EmbeddingRequest, settings: Annotated[Settings, Depends(get_settings)]) -> dict[str, Any]:
    """Embed an image or text into a shared vector space (CLIP-style).

    Each image goes with the pixel values and the range that the request gives it (INF-37).
    """
    provider = _get_provider(settings, request.provider_name)
    input_data = EmbeddingInput(
        model=request.model,
        image=request.image,
        text=request.text,
        normalize=request.normalize,
        pixel_values=request.pixel_values,
        range=request.range,
    )
    try:
        result = await provider.embedding(input_data=input_data)
    except InferenceRequestError as exc:
        _raise_http_from_request_error(exc)
    return {
        "data": {"embedding": result.data.embedding.to_dict(), "dim": result.data.dim},
        "timestamp": result.timestamp.isoformat(),
        "processing_time": result.processing_time,
        "metadata": result.metadata,
        "id": result.id,
        "status": result.status,
    }


@router.post("/image_mask_generation", operation_id="image_mask_generation")
async def image_mask_generation(
    request: ImageMaskGenerationRequest,
    settings: Annotated[Settings, Depends(get_settings)],
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> dict[str, Any]:
    """Run image mask generation inference.

    The image goes with the pixel values of its view and the range that the request gives (INF-37).
    """
    provider = _get_provider(settings, request.provider_name)
    await _ensure_model_task(provider, request.model, InferenceTask.MASK_GENERATION)
    dataset = await run_in_threadpool(get_dataset_dep, request.dataset_id, catalogue)
    image_bytes, pixel_values = await run_in_threadpool(_resolve_view_media, dataset, request.view_id)
    input_data = ImageMaskGenerationInput(
        model=request.model,
        image=image_bytes,
        image_embedding=_parse_ndarray_request(request.image_embedding),
        high_resolution_features=_parse_ndarray_request_list(request.high_resolution_features),
        mask_input=_parse_ndarray_request(request.mask_input),
        reset_predictor=request.reset_predictor,
        points=request.points,
        labels=request.labels,
        boxes=request.boxes,
        num_multimask_outputs=request.num_multimask_outputs,
        multimask_output=request.multimask_output,
        return_image_embedding=request.return_image_embedding,
        return_logits=request.return_logits,
        pixel_values=pixel_values,
        range=request.range,
    )
    try:
        result = await provider.image_mask_generation(input_data=input_data)
    except InferenceRequestError as exc:
        _raise_http_from_request_error(exc)
    return _serialize_image_mask_generation_result(result)


@router.post("/video_mask_generation", operation_id="video_mask_generation")
async def video_mask_generation(
    request: VideoMaskGenerationRequest,
    settings: Annotated[Settings, Depends(get_settings)],
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> dict[str, Any]:
    """Run video mask generation inference."""
    provider = _get_provider(settings, request.provider_name)
    await _ensure_model_task(provider, request.model, InferenceTask.VIDEO_MASK_GENERATION)
    input_data, resolved_frame_indexes = await run_in_threadpool(
        _build_video_mask_generation_input, request, catalogue
    )
    try:
        result = await provider.video_mask_generation(input_data=input_data)
    except InferenceRequestError as exc:
        _raise_http_from_request_error(exc)
    return _serialize_video_mask_generation_result(result, resolved_frame_indexes)


@router.post(
    "/video_mask_generation/jobs",
    response_model=VideoTrackingJobStatusResponse,
    operation_id="submit_video_mask_generation_job",
)
async def submit_video_mask_generation_job(
    request: VideoMaskGenerationRequest,
    settings: Annotated[Settings, Depends(get_settings)],
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> dict[str, Any]:
    """Submit a new video mask generation job."""
    provider_name = _get_provider_name(settings, request.provider_name)
    provider = _get_provider(settings, provider_name)
    await _ensure_model_task(provider, request.model, InferenceTask.VIDEO_MASK_GENERATION)
    input_data, resolved_frame_indexes = await run_in_threadpool(
        _build_video_mask_generation_input, request, catalogue
    )
    try:
        provider_status = await provider.submit_video_mask_generation_job(input_data=input_data)
    except InferenceRequestError as exc:
        _raise_http_from_request_error(exc)
    job_id = f"video-mask-generation-job-{uuid4().hex}"
    payload = _serialize_tracking_job_status(
        provider_status, job_id=job_id, resolved_frame_indexes=resolved_frame_indexes
    )
    record = TrackingJobRecord(
        provider_name=provider_name,
        provider_job_id=provider_status.job_id,
        resolved_frame_indexes=resolved_frame_indexes,
        terminal_payload=payload if provider_status.status in TRACKING_JOB_TERMINAL_STATES else None,
    )
    TRACKING_JOB_REGISTRY[job_id] = record
    return payload


@router.get(
    "/video_mask_generation/jobs/{job_id}",
    response_model=VideoTrackingJobStatusResponse,
    operation_id="get_video_mask_generation_job",
)
async def get_video_mask_generation_job_status(
    job_id: str, settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, Any]:
    """Get the status of a video mask generation job."""
    record = TRACKING_JOB_REGISTRY.get(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Video mask generation job '{job_id}' was not found.")
    if record.terminal_payload is not None:
        return record.terminal_payload
    provider = _get_provider(settings, record.provider_name)
    try:
        provider_status = await provider.get_video_mask_generation_job(record.provider_job_id)
    except InferenceRequestError as exc:
        _raise_http_from_request_error(exc)
    payload = _serialize_tracking_job_status(
        provider_status, job_id=job_id, resolved_frame_indexes=record.resolved_frame_indexes
    )
    if provider_status.status in TRACKING_JOB_TERMINAL_STATES:
        record.terminal_payload = payload
    return payload


@router.delete(
    "/video_mask_generation/jobs/{job_id}",
    response_model=VideoTrackingJobStatusResponse,
    operation_id="cancel_video_mask_generation_job",
)
async def cancel_video_mask_generation_job_status(
    job_id: str, settings: Annotated[Settings, Depends(get_settings)]
) -> dict[str, Any]:
    """Cancel a video mask generation job."""
    record = TRACKING_JOB_REGISTRY.get(job_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Video mask generation job '{job_id}' was not found.")
    if record.terminal_payload is not None:
        return record.terminal_payload
    provider = _get_provider(settings, record.provider_name)
    canceled_payload: dict[str, Any] = {
        "job_id": job_id,
        "status": "canceled",
        "detail": "Video mask generation job canceled.",
        "data": None,
        "metadata": {},
        "timestamp": None,
        "processing_time": 0.0,
    }
    try:
        provider_status = await provider.cancel_video_mask_generation_job(record.provider_job_id)
    except InferenceRequestError:
        logger.warning("Failed to cancel provider job %s", record.provider_job_id, exc_info=True)
    else:
        canceled_payload = _serialize_tracking_job_status(provider_status, job_id=job_id)
        canceled_payload["status"] = "canceled"
        canceled_payload["data"] = None
    record.terminal_payload = canceled_payload
    return canceled_payload
