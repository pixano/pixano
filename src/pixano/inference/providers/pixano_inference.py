# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Provider backed by a pixano-inference `/v1` server, through the client shipped in `pixano-inference`.

Translates between Pixano's inference types and the wire schemas (`pixano_inference.schemas`). The
ML models run on the pixano-inference server; this process only speaks HTTP through the client.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
import numpy as np
from pixano_inference.client import PixanoInferenceClient, PixanoInferenceError
from pixano_inference.schemas import (
    CompressedRLE,
    DetectionRequest,
    EmbeddingRequest,
    JobStatus,
    NDArrayFloat,
    SegmentationRequest,
    TrackingBoxPrompt,
    TrackingInterval,
    TrackingKeyframeV1,
    TrackingOutput,
    TrackingPointPrompt,
    TrackingPrompts,
    TrackingRequestV1,
    VLMRequest,
)
from pydantic import ValidationError

from ..exceptions import InferenceRequestError, ProviderConnectionError
from ..media import bytes_to_data_uri
from ..provider import InferenceProvider
from ..registry import register_provider
from ..types import (
    CAPABILITY_TO_TASK,
    CompressedRLEData,
    DetectionInput,
    DetectionOutput,
    DetectionResult,
    EmbeddingInput,
    EmbeddingOutput,
    EmbeddingResult,
    ImageMaskGenerationInput,
    ImageMaskGenerationOutput,
    ImageMaskGenerationResult,
    InferenceTask,
    ModelInfo,
    NDArrayData,
    ServerInfo,
    TrackedFrameData,
    TrackedObjectData,
    UsageInfo,
    VideoMaskGenerationInput,
    VideoMaskGenerationJobStatus,
    VideoMaskGenerationOutput,
    VideoMaskGenerationResult,
    VLMInput,
    VLMOutput,
    VLMResult,
)


# A flat point prompt is (x, y); a flat box prompt is (x1, y1, x2, y2).
POINT_COORDINATES = 2
BOX_COORDINATES = 4


# --- Boundary converters -----------------------------------------------------


def _ndarray_to_data(array: NDArrayFloat) -> NDArrayData:
    arr = array.to_numpy()
    return NDArrayData(values=arr.ravel().tolist(), shape=list(arr.shape))


def _data_to_ndarray(data: NDArrayData) -> NDArrayFloat:
    arr = np.asarray(data.values, dtype=np.float32).reshape(data.shape)
    return NDArrayFloat.from_numpy(arr)


def _rle_to_data(rle: CompressedRLE) -> CompressedRLEData:
    counts = rle.counts
    if isinstance(counts, str):
        counts = counts.encode("utf-8")
    elif not isinstance(counts, bytes):
        # A numeric-array RLE is compressed to bytes by CompressedRLE's validator, so this
        # is defensive only.
        counts = str(counts).encode("utf-8")
    return CompressedRLEData(size=list(rle.size), counts=counts)


def _frame_to_str(frame: str | bytes) -> str:
    return bytes_to_data_uri(frame) if isinstance(frame, bytes) else frame


def _output_from_tracking(output: TrackingOutput) -> VideoMaskGenerationOutput:
    return VideoMaskGenerationOutput(
        frames=[
            TrackedFrameData(
                frame_index=frame.frame_index,
                objects=[
                    TrackedObjectData(
                        track_id=tracked.track_id,
                        box=list(tracked.box) if tracked.box is not None else None,
                        score=tracked.score,
                        class_name=tracked.class_name,
                        mask=_rle_to_data(tracked.mask) if tracked.mask is not None else None,
                    )
                    for tracked in frame.objects
                ],
            )
            for frame in output.frames
        ]
    )


def _validation_message(exc: ValidationError) -> str:
    """Summarize a pydantic error on one line (its ``str`` spans many lines and echoes the input)."""
    parts = []
    for error in exc.errors():
        location = ".".join(str(item) for item in error.get("loc", ()))
        message = str(error.get("msg", ""))
        parts.append(f"{location}: {message}" if location else message)
    return "; ".join(parts)


@contextmanager
def _wire_request() -> Iterator[None]:
    """Build a wire request from Pixano's input; nothing is sent when it fails.

    Raises:
        InferenceRequestError: 422 ``invalid_request`` when the wire schema refuses the request, or when Pixano
            cannot convert the input to it: the caller sent a request that cannot be valid (INF-30).
    """
    try:
        yield
    except ValidationError as exc:
        raise InferenceRequestError(status_code=422, code="invalid_request", message=_validation_message(exc)) from exc
    except ValueError as exc:
        raise InferenceRequestError(status_code=422, code="invalid_request", message=str(exc)) from exc


# --- Provider ----------------------------------------------------------------


@register_provider("pixano-inference")
class PixanoInferenceProvider(InferenceProvider):
    """Provider for a pixano-inference `/v1` server.

    Example:
        ```python
        provider = await PixanoInferenceProvider.connect("http://localhost:7463")
        models = await provider.list_models()
        await provider.close()
        ```
    """

    def __init__(self, url: str, *, api_key: str | None = None) -> None:
        """Create the provider (does not connect).

        Args:
            url: Base URL of the pixano-inference server.
            api_key: Optional API key.
        """
        self.url = url.rstrip("/")
        self._api_key = api_key
        self._client = PixanoInferenceClient(self.url, api_key=api_key)

    @property
    def name(self) -> str:
        """Provider name."""
        return "pixano-inference"

    @classmethod
    async def connect(cls, url: str, *, api_key: str | None = None) -> "PixanoInferenceProvider":
        """Connect to a pixano-inference server, verifying readiness.

        Args:
            url: The URL of the pixano-inference server.
            api_key: Optional API key.

        Returns:
            A connected `PixanoInferenceProvider`.

        Raises:
            ProviderConnectionError: If the server is unreachable or not ready.
        """
        provider = cls(url, api_key=api_key)
        try:
            await provider._client.ready()
        except Exception as exc:
            await provider.close()
            raise ProviderConnectionError(f"Failed to connect to pixano-inference at {url}: {exc}") from exc
        return provider

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        await self._client.aclose()

    # --- Discovery ---

    async def list_models(self, task: InferenceTask | None = None) -> list[ModelInfo]:
        """List available models, optionally filtered by Pixano task."""
        with self._server_call():
            models = await self._client.list_models()
        infos: list[ModelInfo] = []
        for model in models:
            model_task = CAPABILITY_TO_TASK.get(model.capability)
            if model_task is None:
                continue
            if task is not None and model_task != task:
                continue
            infos.append(
                ModelInfo(
                    name=model.name,
                    task=model_task.value,
                    model_class=model.model_class,
                    model_path=model.model_path,
                    status=model.status,
                    # How the model is called, published from 0.7.1; snake_case like the rest of Pixano's API.
                    interface=model.interface.model_dump(mode="json") if model.interface is not None else None,
                )
            )
        return infos

    async def get_server_info(self) -> ServerInfo:
        """Get server version + loaded models mapped to Pixano tasks.

        Raises:
            InferenceRequestError: 502 ``invalid_response`` when the answer to ``GET /v1/info`` is not a JSON
                object (INF-35), and as `_server_call` says otherwise.
        """
        with self._server_call():
            try:
                info = await self._client.info()
            except ValueError:
                # The client reads this answer without a schema: a body that is not JSON reaches us as is.
                info = None
        if not isinstance(info, dict):
            raise InferenceRequestError(
                status_code=502,
                code="invalid_response",
                message="The pixano-inference server's answer to GET /v1/info is not a JSON object.",
            )
        version = str(info.get("appVersion") or info.get("version") or "unknown")
        models = await self.list_models()
        return ServerInfo(
            version=version,
            models=[model.name for model in models],
            models_to_task={model.name: model.task for model in models},
        )

    # --- Image mask generation ---

    async def image_mask_generation(
        self,
        input_data: ImageMaskGenerationInput,
        timeout: float = 60.0,
    ) -> ImageMaskGenerationResult:
        """Generate masks for an image.

        Raises:
            InferenceRequestError: 422 when the request cannot become a valid wire request (`_wire_request`).
        """
        with _wire_request():
            request = SegmentationRequest(
                model=input_data.model,
                image=_frame_to_str(input_data.image),
                image_embedding=(
                    _data_to_ndarray(input_data.image_embedding) if input_data.image_embedding is not None else None
                ),
                high_resolution_features=(
                    [_data_to_ndarray(f) for f in input_data.high_resolution_features]
                    if input_data.high_resolution_features is not None
                    else None
                ),
                mask_input=_data_to_ndarray(input_data.mask_input) if input_data.mask_input is not None else None,
                reset_predictor=input_data.reset_predictor,
                points=input_data.points,
                labels=input_data.labels,
                boxes=input_data.boxes,
                num_multimask_outputs=input_data.num_multimask_outputs,
                multimask_output=input_data.multimask_output,
                return_image_embedding=input_data.return_image_embedding,
                return_logits=input_data.return_logits,
            )
        with self._server_call():
            response = await self._client.segmentation(request, timeout=timeout)

        data = response.data
        output = ImageMaskGenerationOutput(
            masks=[[_rle_to_data(m) for m in prompt_masks] for prompt_masks in data.masks],
            scores=_ndarray_to_data(data.scores),
            image_embedding=_ndarray_to_data(data.image_embedding) if data.image_embedding is not None else None,
            high_resolution_features=(
                [_ndarray_to_data(f) for f in data.high_resolution_features]
                if data.high_resolution_features is not None
                else None
            ),
            mask_logits=_ndarray_to_data(data.mask_logits) if data.mask_logits is not None else None,
        )
        return ImageMaskGenerationResult(
            data=output,
            timestamp=response.timestamp,
            processing_time=response.processing_time,
            metadata=response.metadata,
            id=response.id,
            status=response.status.upper(),
        )

    # --- Video mask generation ---

    def _build_tracking_request(self, input_data: VideoMaskGenerationInput) -> TrackingRequestV1:
        """Build a `/v1` tracking request.

        Structured ``keyframes`` (dicts carrying point/box/mask prompts, box already x,y,width,height)
        pass through; otherwise flat points/boxes become one keyframe per object (keyframe i ↔
        ``objects_ids[i]``/``frame_indexes[i]``, boxes xyxy→x,y,width,height). With no object ID the
        request is prompt-free (tracking by detection): ``keyframes`` is omitted and ``classes`` /
        ``box_threshold`` tell the model what to follow.

        Raises:
            InferenceRequestError: 422 when the prompts are inconsistent. The request validates them
                before anything is sent: prompts without object IDs, not one keyframe per object, a
                keyframe carrying no prompt; and a flat prompt that cannot be converted to a keyframe
                (`_keyframes_from_flat_prompts`).
        """
        video = (
            [_frame_to_str(f) for f in input_data.video]
            if isinstance(input_data.video, list)
            else _frame_to_str(input_data.video)
        )

        with _wire_request():
            interval = TrackingInterval(**input_data.interval) if input_data.interval is not None else None
            keyframes: list[TrackingKeyframeV1] | None
            if input_data.keyframes:
                keyframes = [self._keyframe_from_dict(kf) for kf in input_data.keyframes]
            elif input_data.objects_ids:
                keyframes = self._keyframes_from_flat_prompts(input_data)
            else:
                # An empty list would count as prompts, and prompts without object IDs are rejected.
                keyframes = None
            return TrackingRequestV1(
                model=input_data.model,
                video=video,
                objects_ids=list(input_data.objects_ids),
                frame_indexes=list(input_data.frame_indexes),
                propagate=input_data.propagate,
                interval=interval,
                keyframes=keyframes,
                classes=input_data.classes,
                box_threshold=input_data.box_threshold,
            )

    @staticmethod
    def _keyframes_from_flat_prompts(input_data: VideoMaskGenerationInput) -> list[TrackingKeyframeV1]:
        """Build one keyframe per object from the flat ``points``/``labels``/``boxes`` prompts.

        Raises:
            ValueError: When a box does not have 4 coordinates, a point has fewer than 2, or the labels sent
                with an object's points leave one without a label.
        """
        keyframes = []
        for i, _obj_id in enumerate(input_data.objects_ids):
            frame_index = input_data.frame_indexes[i] if i < len(input_data.frame_indexes) else 0

            point_prompts: list[TrackingPointPrompt] | None = None
            if input_data.points is not None and i < len(input_data.points):
                obj_points = input_data.points[i]
                obj_labels = (
                    input_data.labels[i]
                    if input_data.labels is not None and i < len(input_data.labels)
                    else [1] * len(obj_points)
                )
                for j, point in enumerate(obj_points):
                    if len(point) < POINT_COORDINATES:
                        raise ValueError(
                            f"points[{i}][{j}]: a point has {POINT_COORDINATES} coordinates (x, y), got {len(point)}."
                        )
                    if j >= len(obj_labels):
                        raise ValueError(f"labels[{i}]: point {j} of this object has no label.")
                point_prompts = [
                    TrackingPointPrompt(x=int(p[0]), y=int(p[1]), label=int(obj_labels[j]))
                    for j, p in enumerate(obj_points)
                ]

            box_prompt: TrackingBoxPrompt | None = None
            if input_data.boxes is not None and i < len(input_data.boxes):
                box = input_data.boxes[i]
                if len(box) != BOX_COORDINATES:
                    raise ValueError(
                        f"boxes[{i}]: a box has {BOX_COORDINATES} coordinates (x1, y1, x2, y2), got {len(box)}."
                    )
                x1, y1, x2, y2 = (int(c) for c in box)
                box_prompt = TrackingBoxPrompt(x=x1, y=y1, width=x2 - x1, height=y2 - y1)

            keyframes.append(
                TrackingKeyframeV1(
                    frame_index=frame_index,
                    prompts=TrackingPrompts(points=point_prompts, box=box_prompt),
                )
            )
        return keyframes

    @staticmethod
    def _keyframe_from_dict(keyframe: dict[str, Any]) -> TrackingKeyframeV1:
        """Build a `/v1` keyframe from a router-serialized keyframe dict (box already x,y,w,h)."""
        points = keyframe.get("points")
        point_prompts = (
            [TrackingPointPrompt(x=int(p["x"]), y=int(p["y"]), label=int(p["label"])) for p in points]
            if points
            else None
        )
        box = keyframe.get("box")
        box_prompt = (
            TrackingBoxPrompt(x=int(box["x"]), y=int(box["y"]), width=int(box["width"]), height=int(box["height"]))
            if box
            else None
        )
        mask = keyframe.get("mask")
        mask_prompt = CompressedRLE(size=mask["size"], counts=mask["counts"]) if mask else None
        return TrackingKeyframeV1(
            frame_index=int(keyframe["frame_index"]),
            prompts=TrackingPrompts(points=point_prompts, box=box_prompt, mask=mask_prompt),
        )

    async def video_mask_generation(
        self,
        input_data: VideoMaskGenerationInput,
        timeout: float = 120.0,
    ) -> VideoMaskGenerationResult:
        """Generate masks for video frames (synchronous)."""
        request = self._build_tracking_request(input_data)
        with self._server_call():
            response = await self._client.tracking(request, timeout=timeout)
        return VideoMaskGenerationResult(
            data=_output_from_tracking(response.data),
            status=response.status.upper(),
            timestamp=response.timestamp,
            processing_time=response.processing_time,
            metadata=response.metadata,
            id=response.id,
        )

    async def submit_video_mask_generation_job(
        self,
        input_data: VideoMaskGenerationInput,
        timeout: float = 30.0,
    ) -> VideoMaskGenerationJobStatus:
        """Submit an asynchronous video mask generation job."""
        request = self._build_tracking_request(input_data)
        with self._server_call():
            job = await self._client.submit_tracking_job(request, timeout=timeout)
        return self._job_status(job)

    async def get_video_mask_generation_job(
        self,
        job_id: str,
        timeout: float = 30.0,
    ) -> VideoMaskGenerationJobStatus:
        """Fetch the status of a video mask generation job."""
        with self._server_call():
            job = await self._client.get_job(job_id)
        return self._job_status(job)

    async def cancel_video_mask_generation_job(
        self,
        job_id: str,
        timeout: float = 30.0,
    ) -> VideoMaskGenerationJobStatus:
        """Cancel a video mask generation job."""
        with self._server_call():
            job = await self._client.cancel_job(job_id)
        return self._job_status(job)

    @staticmethod
    def _job_status(job: JobStatus) -> VideoMaskGenerationJobStatus:
        """Convert a client `JobStatus` to Pixano's type.

        The job ``data`` is a `TrackingOutput`, only present once the job completed; the client
        refuses a payload that does not match the schema, so a shape drift is an error rather than
        an empty result.

        Raises:
            InferenceRequestError: 502 when a completed job carries no result.
        """
        output: VideoMaskGenerationOutput | None = None
        if job.data is not None:
            output = _output_from_tracking(job.data)
        elif job.status == "completed":
            raise InferenceRequestError(
                status_code=502,
                code="invalid_response",
                message=f"Tracking job '{job.job_id}' completed without a result.",
            )
        return VideoMaskGenerationJobStatus(
            job_id=job.job_id,
            status=job.status,
            detail=job.detail,
            data=output,
            metadata=job.metadata,
            processing_time=job.processing_time,
        )

    # --- Detection ---

    async def detection(
        self,
        input_data: DetectionInput,
        timeout: float = 60.0,
    ) -> DetectionResult:
        """Detect objects in an image using zero-shot detection.

        Raises:
            InferenceRequestError: 422 when the request cannot become a valid wire request (`_wire_request`).
        """
        with _wire_request():
            request = DetectionRequest(
                model=input_data.model,
                image=_frame_to_str(input_data.image),
                classes=input_data.classes,
                box_threshold=input_data.box_threshold,
                text_threshold=input_data.text_threshold,
            )
        with self._server_call():
            response = await self._client.detection(request, timeout=timeout)
        data = response.data
        output = DetectionOutput(boxes=data.boxes, scores=data.scores, classes=data.classes)
        return DetectionResult(
            data=output,
            timestamp=response.timestamp,
            processing_time=response.processing_time,
            metadata=response.metadata,
            id=response.id,
            status=response.status.upper(),
        )

    # --- VLM ---

    async def vlm(
        self,
        input_data: VLMInput,
        timeout: float = 60.0,
    ) -> VLMResult:
        """Generate text conditioned on images.

        Raises:
            InferenceRequestError: 422 when the request cannot become a valid wire request (`_wire_request`).
        """
        with _wire_request():
            request = VLMRequest(
                model=input_data.model,
                prompt=input_data.prompt,
                images=input_data.images,
                max_new_tokens=input_data.max_new_tokens if input_data.max_new_tokens is not None else 512,
                temperature=input_data.temperature,
            )
        with self._server_call():
            response = await self._client.vlm(request, timeout=timeout)
        data = response.data
        usage = data.usage
        output = VLMOutput(
            generated_text=data.generated_text,
            usage=UsageInfo(
                prompt_tokens=usage.prompt_tokens,
                completion_tokens=usage.completion_tokens,
                total_tokens=usage.total_tokens,
            ),
            generation_config=data.generation_config,
        )
        return VLMResult(
            data=output,
            timestamp=response.timestamp,
            processing_time=response.processing_time,
            metadata=response.metadata,
            id=response.id,
            status=response.status.upper(),
        )

    # --- Embedding ---

    async def embedding(
        self,
        input_data: EmbeddingInput,
        timeout: float = 60.0,
    ) -> EmbeddingResult:
        """Embed an image or text into a shared vector space (CLIP-style).

        Raises:
            InferenceRequestError: 422 when the request does not carry exactly one of an image and a text, or
                otherwise cannot become a valid wire request (`_wire_request`).
        """
        with _wire_request():
            request = EmbeddingRequest(
                model=input_data.model,
                image=input_data.image,
                text=input_data.text,
                normalize=input_data.normalize,
            )
        with self._server_call():
            response = await self._client.embedding(request, timeout=timeout)
        data = response.data
        return EmbeddingResult(
            data=EmbeddingOutput(embedding=_ndarray_to_data(data.embeddings), dim=data.dim),
            timestamp=response.timestamp,
            processing_time=response.processing_time,
            metadata=response.metadata,
            id=response.id,
            status=response.status.upper(),
        )

    # --- Errors ---

    @contextmanager
    def _server_call(self) -> Iterator[None]:
        """Call the server through the client, and translate its failures into Pixano's exceptions.

        Raises:
            InferenceRequestError: When the client raises its own error: an error status of the server, no
                answer (status 0), or an answer it cannot read against its schema.
            ProviderConnectionError: When the client lets a transport error through, such as a connection
                dropped before the answer: the server gave no answer.
        """
        try:
            yield
        except PixanoInferenceError as exc:
            raise self._request_error(exc) from exc
        except httpx.TransportError as exc:
            raise ProviderConnectionError(f"pixano-inference at {self.url} gave no answer: {exc}") from exc

    @staticmethod
    def _request_error(exc: PixanoInferenceError) -> InferenceRequestError:
        code = getattr(exc, "code", "")
        status_code = exc.status_code
        # The client reports a body it cannot parse as "invalid_response", with the status the server
        # used (a 200, typically). For Pixano that answer is unusable whatever its status: a bad gateway.
        if code == "invalid_response":
            status_code = 502
        return InferenceRequestError(
            status_code=status_code,
            code=code,
            message=str(exc),
            request_id=getattr(exc, "request_id", None),
        )
