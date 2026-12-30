# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The geometry of boxes: where a detection lands, and the corners of a stored box.

Pure functions, no dataset and no inference: a kind decides what to do, these say where things are.
"""

from typing import Any, Sequence


#: A box as normalised corners: left, top, right, bottom, each in [0, 1].
Box = tuple[float, float, float, float]

#: The layout the boxes are written in: the one the annotation interface draws from.
BOX_FORMAT = "xywh"


def placed(
    corners: Sequence[Sequence[float]],
    scores: Sequence[float],
    classes: Sequence[str],
    size: tuple[int, int],
    wanted: Sequence[str] = (),
) -> tuple[list[list[float]], list[float], list[str]]:
    """Detections placed as the dataset stores them: normalised, top-left and size.

    The server answers in pixels, corners. A box is cut at the image's edges, and one those
    edges reduce to nothing is not one. Only the classes asked for are kept, when some are, case
    aside.

    Args:
        corners: Each box as left, top, right, bottom, in pixels.
        scores: Each box's score.
        classes: Each box's class.
        size: The image's width and height, in pixels.
        wanted: The classes to keep; all when empty.

    Returns:
        The kept boxes as normalised `xywh`, their scores, their classes.
    """
    width, height = size
    kept = {name.casefold() for name in wanted}
    boxes, kept_scores, kept_classes = [], [], []
    for (x1, y1, x2, y2), score, name in zip(corners, scores, classes, strict=True):
        if kept and str(name).casefold() not in kept:
            continue
        left, top = min(max(x1, 0), width), min(max(y1, 0), height)
        right, bottom = min(max(x2, 0), width), min(max(y2, 0), height)
        if right <= left or bottom <= top:
            continue
        boxes.append([left / width, top / height, (right - left) / width, (bottom - top) / height])
        kept_scores.append(float(score))
        kept_classes.append(str(name))
    return boxes, kept_scores, kept_classes


def drawn(row: Any) -> list[Any]:
    """Where a stored box is, as it is stored: what tells a box a person moved from the one a job asked about."""
    return [*row.coords, row.format, row.is_normalized]


def normalized_corners(row: Any, width: int, height: int) -> Box:
    """A stored box as normalised corners, whatever layout it was stored in."""
    x, y, a, b = row.coords
    if row.format == BOX_FORMAT:
        a, b = x + a, y + b
    if not row.is_normalized:
        x, a = x / width, a / width
        y, b = y / height, b / height
    return x, y, a, b
