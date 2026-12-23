# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Pixano's inference types.

This module defines Pixano's own types for inference operations, independent of any specific
inference backend. Task names use Pixano's vocabulary (``image_mask_generation`` etc.); the
`CAPABILITY_TO_TASK` map bridges the pixano-inference server's capability strings.

A call that sends a value image carries the pixel values that its view declares (`PixelValueSpec`,
DATA-62) and the range to read it on (INF-37). A range is two numbers, the first below the second,
and every number keeps its exact value: a whole number stays an ``int`` (DATA-66). An answer says what
the server read of each image (`MediaRead`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    # Not imported at run time: `import pixano.inference` loads nothing of `pixano.datasets`.
    from pixano.datasets.pixel_values import PixelValueSpec


@dataclass
class ServerInfo:
    """Information about the inference server.

    Attributes:
        version: Server application version string.
        models: List of loaded model names.
        models_to_task: Mapping of model name to its Pixano task value.
    """

    version: str
    models: list[str]
    models_to_task: dict[str, str]


class InferenceTask(str, Enum):
    """Tasks supported by Pixano inference providers (Pixano vocabulary)."""

    MASK_GENERATION = "image_mask_generation"
    VIDEO_MASK_GENERATION = "video_mask_generation"
    DETECTION = "detection"
    VLM = "vlm"
    NER = "ner"
    EMBEDDING = "embedding"


# The pixano-inference server reports a model's ability as a "capability" string; Pixano exposes
# it as a task. These two maps bridge the vocabularies at the provider boundary.
CAPABILITY_TO_TASK: dict[str, InferenceTask] = {
    "segmentation": InferenceTask.MASK_GENERATION,
    "tracking": InferenceTask.VIDEO_MASK_GENERATION,
    "detection": InferenceTask.DETECTION,
    "vlm": InferenceTask.VLM,
    "ner": InferenceTask.NER,
    "embedding": InferenceTask.EMBEDDING,
}
TASK_TO_CAPABILITY: dict[InferenceTask, str] = {task: cap for cap, task in CAPABILITY_TO_TASK.items()}


@dataclass
class ModelInfo:
    """Information about an available model.

    Attributes:
        name: Name of the model.
        task: Pixano task the model performs (an `InferenceTask` value).
        model_path: Path to the model weights (optional).
        model_class: Class name of the model (optional).
        status: Deployment status on the server (optional).
        interface: How the model is called, as the server publishes it (pixano-inference >= 0.7.1):
            for a tracking model, ``prompts``, ``prompt_free``, ``classes``, ``class_names``, ...
            ``None`` when the server does not say.
    """

    name: str
    task: str
    model_path: str | None = None
    model_class: str | None = None
    status: str | None = None
    interface: dict[str, Any] | None = None


# --- Shared array / mask payloads (frontend wire shape — DO NOT change fields) ---


@dataclass
class CompressedRLEData:
    """Compressed RLE mask data.

    Attributes:
        size: Mask size as [height, width].
        counts: Mask RLE encoding as bytes.
    """

    size: list[int]
    counts: bytes

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CompressedRLEData":
        """Create from dictionary."""
        counts = data["counts"]
        if isinstance(counts, str):
            counts = counts.encode("utf-8")
        return cls(size=data["size"], counts=counts)

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "size": self.size,
            "counts": self.counts.decode("utf-8") if isinstance(self.counts, bytes) else self.counts,
        }


@dataclass
class NDArrayData:
    """N-dimensional array data.

    Attributes:
        values: Flat list of values.
        shape: Shape of the array.
    """

    values: list[float]
    shape: list[int]

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NDArrayData":
        """Create from dictionary."""
        return cls(values=data["values"], shape=data["shape"])

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {"values": self.values, "shape": self.shape}


# --- Value images ---


@dataclass
class MediaRead:
    """What the model server read of one image of a call (INF-39, INF-41).

    Every field stays None for an ordinary image.

    Attributes:
        range: The range on which the model read the image, its numbers exact (DATA-66): the range of
            the call, else the automatic range of the image, or for a frame of a video the range of the
            video. None for a value image that the model read as numbers.
        width: The width that the server read, the number of columns of a ``.npy``.
        height: The height that the server read, the number of rows of a ``.npy``.
    """

    range: tuple[int | float, int | float] | None = None
    width: int | None = None
    height: int | None = None


# --- Image mask generation (SAM-style) ---


@dataclass
class ImageMaskGenerationInput:
    """Input for image mask generation.

    Attributes:
        image: Image as base64 string or URL.
        model: Model name to use.
        image_embedding: Pre-computed image embedding (optional).
        high_resolution_features: Pre-computed high-res features (optional).
        mask_input: Previous low-resolution mask logits for iterative refinement.
        reset_predictor: Whether to reset predictor state for new image.
        points: Points for mask generation [num_prompts, num_points, 2].
        labels: Labels for points [num_prompts, num_points].
        boxes: Bounding boxes [num_prompts, 4].
        num_multimask_outputs: Number of masks to generate per prompt.
        multimask_output: Whether to return multiple masks per prompt.
        return_image_embedding: Whether to return computed embeddings.
        return_logits: Whether to return low-resolution mask logits.
        pixel_values: The pixel values that the view of the image declares, None when it declares none.
        range: The range to read a value image on, chosen by the caller. Without it the call carries the
            ``default_display_range`` of ``pixel_values``, else none, and the server takes the automatic
            range (INF-37, INF-39).
    """

    image: str | bytes
    model: str
    image_embedding: NDArrayData | None = None
    high_resolution_features: list[NDArrayData] | None = None
    mask_input: NDArrayData | None = None
    reset_predictor: bool = True
    points: list[list[list[int]]] | None = None
    labels: list[list[int]] | None = None
    boxes: list[list[int]] | None = None
    num_multimask_outputs: int = 3
    multimask_output: bool = True
    return_image_embedding: bool = False
    return_logits: bool = False
    pixel_values: PixelValueSpec | None = None
    range: tuple[int | float, int | float] | None = None


@dataclass
class ImageMaskGenerationOutput:
    """Output for image mask generation.

    Attributes:
        masks: Generated masks [num_prompts, num_masks].
        scores: Confidence scores.
        image_embedding: Computed image embedding (if requested).
        high_resolution_features: Computed features (if requested).
        mask_logits: Low-resolution logits for iterative refinement (if requested).
        media: What the server read of the image (`MediaRead`). None from a server that does not say it.
    """

    masks: list[list[CompressedRLEData]]
    scores: NDArrayData
    image_embedding: NDArrayData | None = None
    high_resolution_features: list[NDArrayData] | None = None
    mask_logits: NDArrayData | None = None
    media: list[MediaRead] | None = None


@dataclass
class ImageMaskGenerationResult:
    """Complete result of image mask generation.

    Attributes:
        data: The output data.
        timestamp: When the inference completed.
        processing_time: Time taken in seconds.
        metadata: Additional metadata from the model.
        id: Unique identifier for the inference request.
        status: Status of the inference ("SUCCESS", "FAILURE").
    """

    data: ImageMaskGenerationOutput
    timestamp: datetime
    processing_time: float
    metadata: dict[str, Any]
    id: str = ""
    status: str = "SUCCESS"


# --- Video mask generation (video tracking: SAM2-style masks, or boxes from tracking by detection) ---


@dataclass
class VideoMaskGenerationInput:
    """Input for video mask generation.

    A prompted request names the objects to track: ``objects_ids`` with one keyframe (or one flat
    point/box prompt) per object. A prompt-free request (tracking by detection) names no object; the
    model detects what to follow, optionally restricted by ``classes`` and ``box_threshold``.

    Attributes:
        video: List of frame images as base64 or URLs.
        model: Model name to use.
        objects_ids: IDs of the prompted objects. Empty for a prompt-free request.
        frame_indexes: Frame index of each object's prompt. Empty for a prompt-free request.
        points: Points for mask generation.
        labels: Labels for points.
        boxes: Bounding boxes.
        propagate: Whether to propagate masks beyond the prompted frames.
        interval: Optional propagation interval (window-relative).
        keyframes: Optional structured prompt payloads.
        classes: Class names a tracking-by-detection model follows (``None``: the model's own set).
        box_threshold: Minimum detection confidence for tracking by detection (``None``: model default).
        pixel_values: The pixel values that the view of the frames declares, None when it declares none.
        range: The range to read every frame of value images on, chosen by the caller. Without it the call
            carries the ``default_display_range`` of ``pixel_values``, else none, and the server takes the
            range of the video (INF-37, INF-39).
    """

    video: list[str | bytes] | str | bytes
    model: str
    objects_ids: list[int] = field(default_factory=list)
    frame_indexes: list[int] = field(default_factory=list)
    points: list[list[list[int]]] | None = None
    labels: list[list[int]] | None = None
    boxes: list[list[int]] | None = None
    propagate: bool = True
    interval: dict[str, Any] | None = None
    keyframes: list[dict[str, Any]] | None = None
    classes: list[str] | str | None = None
    box_threshold: float | None = None
    pixel_values: PixelValueSpec | None = None
    range: tuple[int | float, int | float] | None = None


@dataclass
class TrackedObjectData:
    """One tracked object in one frame.

    A mask-based tracker (SAM2) fills ``mask``; a detection-based tracker (ByteTrack) fills ``box``,
    ``score`` and ``class_name``. At least one of ``box`` and ``mask`` is set.

    Attributes:
        track_id: Identity of the object across frames: the prompted object ID, or one the model assigned.
        box: Bounding box ``[x1, y1, x2, y2]`` in frame pixels, if any.
        score: Confidence of the object in this frame, if any.
        class_name: Class name of the object, if any.
        mask: Mask of the object, if any.
    """

    track_id: int
    box: list[float] | None = None
    score: float | None = None
    class_name: str | None = None
    mask: CompressedRLEData | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "track_id": self.track_id,
            "box": self.box,
            "score": self.score,
            "class_name": self.class_name,
            "mask": self.mask.to_dict() if self.mask is not None else None,
        }


@dataclass
class TrackedFrameData:
    """The objects tracked in one frame.

    Attributes:
        frame_index: Index of the frame: relative to the submitted window as the provider returns it,
            absolute once the API router has remapped it.
        objects: Objects tracked in the frame.
    """

    frame_index: int
    objects: list[TrackedObjectData] = field(default_factory=list)


@dataclass
class VideoMaskGenerationOutput:
    """Output for video mask generation: for each frame, the objects tracked in it.

    Attributes:
        frames: Tracked frames, in the order the model processed them.
        range: The range of the video, its numbers exact (DATA-66): the range of the call, else the
            automatic range of its first frame that holds two different valid, finite values (INF-39).
            None when no frame holds two such values, and from a server that does not say it. A later
            call on the same video sends it back as its range, so that every frame is read alike.
        media: What the server read of each frame, in order (`MediaRead`). None from a server that does
            not say it.
    """

    frames: list[TrackedFrameData]
    range: tuple[int | float, int | float] | None = None
    media: list[MediaRead] | None = None


@dataclass
class VideoMaskGenerationResult:
    """Complete result of video mask generation.

    Attributes:
        data: The output data.
        status: Status of the inference ("SUCCESS", "FAILURE").
        timestamp: When the inference completed.
        processing_time: Time taken in seconds.
        metadata: Additional metadata from the model.
        id: Unique identifier for the inference request.
    """

    data: VideoMaskGenerationOutput
    status: str
    timestamp: datetime
    processing_time: float
    metadata: dict[str, Any]
    id: str = ""


@dataclass
class VideoMaskGenerationJobStatus:
    """Status of an asynchronous video mask generation job."""

    job_id: str
    status: str
    detail: str | None = None
    data: VideoMaskGenerationOutput | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime | None = None
    processing_time: float = 0.0


# --- Detection ---


@dataclass
class DetectionInput:
    """Input for zero-shot object detection.

    Attributes:
        image: Image as base64 string or URL.
        model: Model name to use.
        classes: List of class names to detect.
        box_threshold: Confidence threshold for boxes.
        text_threshold: Confidence threshold for text matching.
        pixel_values: The pixel values that the view of the image declares, None when it declares none.
        range: The range to read a value image on, chosen by the caller. Without it the call carries the
            ``default_display_range`` of ``pixel_values``, else none, and the server takes the automatic
            range (INF-37, INF-39).
    """

    image: str
    model: str
    classes: list[str] | str
    box_threshold: float = 0.5
    text_threshold: float = 0.5
    pixel_values: PixelValueSpec | None = None
    range: tuple[int | float, int | float] | None = None


@dataclass
class DetectionOutput:
    """Output for zero-shot object detection.

    Attributes:
        boxes: Detected bounding boxes as [x1, y1, x2, y2].
        scores: Confidence scores for each detection.
        classes: Class names for each detection.
        media: What the server read of the image (`MediaRead`). None from a server that does not say it.
    """

    boxes: list[list[int]]
    scores: list[float]
    classes: list[str]
    media: list[MediaRead] | None = None


@dataclass
class DetectionResult:
    """Complete result of zero-shot object detection.

    Attributes:
        data: The output data.
        timestamp: When the inference completed.
        processing_time: Time taken in seconds.
        metadata: Additional metadata from the model.
        id: Unique identifier for the inference request.
        status: Status of the inference ("SUCCESS", "FAILURE").
    """

    data: DetectionOutput
    timestamp: datetime
    processing_time: float
    metadata: dict[str, Any]
    id: str = ""
    status: str = "SUCCESS"


# --- Embedding (CLIP-style, image XOR text into a shared space) ---


@dataclass
class EmbeddingInput:
    """Input for embedding computation.

    Exactly one of ``image`` or ``text`` must be provided (single value or a batch list).

    ``pixel_values`` and ``range`` go with each image, as the wire has them: one value for one image,
    and for a list of images a list as long, None for an image that has none.

    Attributes:
        model: Model name to use.
        image: Image(s) to embed (path, URL, or base64).
        text: Text(s) to embed.
        normalize: Whether to L2-normalize the output vectors.
        pixel_values: The pixel values that the view of each image declares.
        range: The range to read each value image on, chosen by the caller. Without it each image goes
            with the ``default_display_range`` of its pixel values, else none (INF-37).
    """

    model: str
    image: list[str] | str | None = None
    text: list[str] | str | None = None
    normalize: bool = True
    pixel_values: list[PixelValueSpec | None] | PixelValueSpec | None = None
    range: list[tuple[int | float, int | float] | None] | tuple[int | float, int | float] | None = None


@dataclass
class EmbeddingOutput:
    """Output for embedding computation.

    Attributes:
        embedding: Embedding vectors as an ``[num_inputs, dim]`` array.
        dim: Dimensionality of each embedding vector.
        media: What the server read of each image, in order (`MediaRead`). None for a text call, and from
            a server that does not say it.
    """

    embedding: NDArrayData
    dim: int
    media: list[MediaRead] | None = None


@dataclass
class EmbeddingResult:
    """Complete result of embedding computation.

    Attributes:
        data: The output data.
        timestamp: When the inference completed.
        processing_time: Time taken in seconds.
        metadata: Additional metadata from the model.
        id: Unique identifier for the inference request.
        status: Status of the inference ("SUCCESS", "FAILURE").
    """

    data: EmbeddingOutput
    timestamp: datetime
    processing_time: float
    metadata: dict[str, Any]
    id: str = ""
    status: str = "SUCCESS"


# --- VLM ---


@dataclass
class UsageInfo:
    """Token usage information.

    Attributes:
        prompt_tokens: Number of tokens in the prompt.
        completion_tokens: Number of tokens generated.
        total_tokens: Total tokens used.
    """

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


@dataclass
class VLMInput:
    """Input for VLM (vision-language model) inference.

    ``pixel_values`` and ``range`` go with each image of ``images``: lists as long, None for an image
    that has none. An image in a message of the prompt carries its own, as the keys ``pixel_values`` and
    ``range`` of its content part.

    Attributes:
        model: Model name to use.
        prompt: Prompt as string or list of message dicts.
        images: Optional list of image paths/base64 strings.
        max_new_tokens: Maximum tokens to generate.
        temperature: Sampling temperature.
        pixel_values: The pixel values that the view of each image declares.
        range: The range to read each value image on, chosen by the caller. Without it each image goes
            with the ``default_display_range`` of its pixel values, else none (INF-37).
    """

    model: str
    prompt: str | list[dict[str, Any]]
    images: list[str | Path] | None = None
    max_new_tokens: int | None = None
    temperature: float = 1.0
    pixel_values: list[PixelValueSpec | None] | None = None
    range: list[tuple[int | float, int | float] | None] | None = None


@dataclass
class VLMOutput:
    """Output for VLM inference.

    Attributes:
        generated_text: The generated text response.
        usage: Token usage information.
        generation_config: Generation configuration used.
        media: What the server read of each image, those of ``images`` and then those of the messages, in
            order (`MediaRead`). None from a provider that does not say it.
    """

    generated_text: str
    usage: UsageInfo
    generation_config: dict[str, Any] = field(default_factory=dict)
    media: list[MediaRead] | None = None


@dataclass
class VLMResult:
    """Complete result of VLM inference.

    Attributes:
        data: The output data.
        timestamp: When the inference completed.
        processing_time: Time taken in seconds.
        metadata: Additional metadata from the model.
        id: Unique identifier for the inference request.
        status: Status of the inference ("SUCCESS", "FAILURE").
    """

    data: VLMOutput
    timestamp: datetime
    processing_time: float
    metadata: dict[str, Any]
    id: str = ""
    status: str = "SUCCESS"
