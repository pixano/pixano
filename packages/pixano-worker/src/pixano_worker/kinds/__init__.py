# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The job kinds this worker knows how to run."""

from .base import (
    CONFIRM_MARKER,
    MODEL_TASK_MARKER,
    OWN_FORM_MARKER,
    Chunk,
    JobKind,
    JobParams,
    Outcome,
    QuarantinedItem,
    TransientError,
    media_chunks,
)
from .detection import DetectionKind, DetectionParams
from .embeddings import EmbeddingsKind, EmbeddingsParams
from .registry import Registry
from .segmentation import SegmentationKind, SegmentationParams
from .statistics import StatisticsKind, StatisticsParams
from .tracking import TrackingKind, TrackingParams


def default_registry(inference_url: str = "", api_key: str = "") -> Registry:
    """The registry shipped with this worker.

    The inference URL is handed to the kinds that need it rather than read from the
    environment by each of them: a kind should not have to know about the deployment.

    Args:
        inference_url: The address of the inference server.
        api_key: Its API key, empty if it does not ask for one.
    """
    registry = Registry()
    registry.register(EmbeddingsKind(inference_url, api_key))
    registry.register(DetectionKind(inference_url, api_key))
    registry.register(SegmentationKind(inference_url, api_key))
    registry.register(StatisticsKind())
    registry.register(TrackingKind(inference_url, api_key))
    return registry


__all__ = [
    "CONFIRM_MARKER",
    "MODEL_TASK_MARKER",
    "OWN_FORM_MARKER",
    "Chunk",
    "DetectionKind",
    "DetectionParams",
    "EmbeddingsKind",
    "EmbeddingsParams",
    "JobKind",
    "JobParams",
    "Outcome",
    "QuarantinedItem",
    "Registry",
    "SegmentationKind",
    "SegmentationParams",
    "StatisticsKind",
    "StatisticsParams",
    "TrackingKind",
    "TrackingParams",
    "TransientError",
    "media_chunks",
    "default_registry",
]
