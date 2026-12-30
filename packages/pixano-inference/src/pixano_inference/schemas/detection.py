# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Detection I/O types."""

from __future__ import annotations

from pathlib import Path

from .base import _BaseModel
from .rle import CompressedRLE
from .value_images import ImageRead, PixelValues, ValueRange


class DetectionInput(_BaseModel):
    """Input for detection.

    When ``classes`` is provided the model runs in **open-vocabulary** mode
    (e.g. GroundingDINO, YOLOE with text prompt).  When ``classes`` is
    ``None`` the model uses its built-in class set (**closed-vocabulary**
    mode, e.g. YOLO, prompt-free YOLOE).

    Attributes:
        image: Image for detection (path, URL, base64, or raw bytes from the binary route).
        classes: Class names to detect.  ``None`` means closed-vocabulary.
        box_threshold: Confidence threshold for boxes.
        text_threshold: Confidence threshold for text matching (open-vocab only).
        pixel_values: The pixel values that the view of the image declares, for a value image.
        range: The range to read a value image on. Without it, the server takes its automatic range.
    """

    image: str | Path | bytes
    classes: list[str] | str | None = None
    box_threshold: float = 0.5
    text_threshold: float = 0.5
    pixel_values: PixelValues | None = None
    range: ValueRange | None = None


class DetectionOutput(_BaseModel):
    """Output for detection.

    ``masks`` is populated when the model performs instance segmentation
    (boxes + masks).  For detection-only models it is ``None``.

    Attributes:
        boxes: List of detected boxes.
        scores: List of confidence scores.
        classes: List of class names associated with each box.
        masks: Optional instance masks in compressed-RLE format.
        media: What the server read of the image: the range taken and the size read of a value image.
            ``None`` from a model that does not say it.
    """

    boxes: list[list[int]]
    scores: list[float]
    classes: list[str]
    masks: list[CompressedRLE] | None = None
    media: list[ImageRead] | None = None
