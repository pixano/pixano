# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import shortuuid

from pixano.schemas import BBox, Classification, Image
from pixano.schemas.entities.entity import Entity

from .media import designate_view
from .provider import InferenceProvider
from .types import DetectionInput


if TYPE_CHECKING:
    # Not imported at run time: `import pixano.inference` loads nothing of `pixano.datasets`.
    from pixano.datasets.pixel_values import PixelValueSpec


def _resolved_view_id(image: Image) -> str:
    return image.logical_name or "image"


async def detection(
    provider: InferenceProvider,
    image: Image,
    entity: Entity,
    source_name: str,
    source_type: str = "model",
    classes: list[str] | str = "",
    box_threshold: float = 0.5,
    text_threshold: float = 0.5,
    *,
    pixel_values: PixelValueSpec | None = None,
    value_range: tuple[int | float, int | float] | None = None,
    **provider_kwargs: Any,
) -> list[tuple[BBox, Classification]]:
    """Image detection task.

    The image goes as its URI when it is at an ``http(s)://`` or an ``s3://`` one. A value image goes as the file
    that the dataset holds, a ``.npy`` included (INF-36), and any other image as Pillow writes it again
    (`designate_view`). The call carries the pixel values and the range that the caller gives (INF-37).

    Args:
        provider: Inference provider.
        image: Image to detect objects in.
        entity: Entity associated with the image.
        source_name: Name of the model source.
        source_type: Kind of source (default "model").
        classes: List of classes to detect in the image.
        box_threshold: Box threshold for detection in the image.
        text_threshold: Text threshold for detection in the image.
        pixel_values: The pixel values that the view of the image declares, as the dataset gives them
            (``dataset.info.pixel_values.get(image.logical_name)``). None when it declares none.
        value_range: The range to read a value image on, its numbers exact. Without it, the call carries the
            ``default_display_range`` of ``pixel_values``, else none, and the model server reads a value image on its
            automatic range (INF-39).
        provider_kwargs: Additional kwargs for the provider.

    Returns:
        List of BBoxes and Classifications detected in the image with respect to classes and threshold values.
    """
    input_data = DetectionInput(
        image=designate_view(image, pixel_values),
        model=source_name,
        classes=classes,
        box_threshold=box_threshold,
        text_threshold=text_threshold,
        pixel_values=pixel_values,
        range=value_range,
    )

    result = await provider.detection(input_data, **provider_kwargs)

    boxes = result.data.boxes
    scores = result.data.scores
    detected_classes = result.data.classes

    output: list[tuple[BBox, Classification]] = []

    for b, s, c in zip(boxes, scores, detected_classes, strict=True):
        output.append(
            (
                BBox(
                    id=shortuuid.uuid(),
                    record_id=image.record_id,
                    frame_id=image.id,
                    view_id=_resolved_view_id(image),
                    entity_id=entity.id,
                    source_type=source_type,
                    source_name=source_name,
                    coords=b,
                    format="xyxy",
                    is_normalized=False,
                    confidence=s,
                ),
                Classification(
                    id=shortuuid.uuid(),
                    record_id=image.record_id,
                    view_id=_resolved_view_id(image),
                    entity_id=entity.id,
                    source_type=source_type,
                    source_name=source_name,
                    labels=[c],
                    confidences=[s],
                ),
            )
        )

    return output
