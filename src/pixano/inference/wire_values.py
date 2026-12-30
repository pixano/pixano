# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The value images of a call, between Pixano's types and the wire of `pixano-inference` (INF-37, DATA-66).

A call carries, for each image or video of a dataset that it sends, the pixel values that its view
declares and its effective range: the range that the caller gives, else the view's
``default_display_range``, else none, and the server then takes the automatic range (INF-39,
DATA-63). The answer says what the server read of each image.

Every number keeps its exact value on the way. Pixano keeps a whole number as a Python ``int``. The
wire schemas (`pixano_inference.schemas`) read the digits that `PixelValueSpec.to_json` writes for one
beyond ±(2⁵³ − 1) as that ``int``, their JSON writes the same digits again, and they read the digits of
an answer back as the ``int``. No number goes through a ``float`` here.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import numpy as np
from pixano_inference.schemas import MAX_EXACT_JSON_INTEGER, PixelValues

from .types import MediaRead


if TYPE_CHECKING:
    from pixano_inference.schemas import ImageRead

    # Not imported at run time: `import pixano.inference` loads nothing of `pixano.datasets`.
    from pixano.datasets.pixel_values import PixelValueSpec

    # A range as Pixano's types hold it: two exact numbers, the first below the second.
    _Range = tuple[int | float, int | float]


def wire_pixel_values(spec: PixelValueSpec | None) -> PixelValues | None:
    """Give the pixel values of a view as the wire carries them, every number exact.

    Args:
        spec: The pixel values that the view declares, None when it declares none.

    Returns:
        The wire's pixel values, None for none.

    Raises:
        ValueError: The wire refuses them (a pydantic ``ValidationError``).
    """
    if spec is None:
        return None
    return PixelValues.model_validate(spec.to_json())


def call_range(value_range: _Range | None, spec: PixelValueSpec | None) -> _Range | None:
    """Give the effective range of one image or video of a call (INF-37, DATA-63).

    Args:
        value_range: The range that the caller gives, None when it gives none.
        spec: The pixel values that the view of the image declares, None when it declares none.

    Returns:
        The range given, else the ``default_display_range`` of the view, else None: the server then
        reads a value image on its automatic range (INF-39). Its ends keep their values, a whole
        number of a view of an integer type as an ``int`` (`_whole_ends`).
    """
    if value_range is not None:
        return _whole_ends(value_range, spec)
    if spec is not None:
        return _whole_ends(spec.default_display_range, spec)
    return None


def aligned_pixel_values(
    specs: list[PixelValueSpec | None] | PixelValueSpec | None,
) -> list[PixelValues | None] | PixelValues | None:
    """Give the pixel values of the images of a call, aligned as the caller gives them, for the wire.

    One value goes with one image, and a list with a list of images, one per image. The shape stays the
    caller's, so that the wire refuses one that does not go with the images (`check_aligned`).

    Args:
        specs: The pixel values of each image, or of the one image.

    Returns:
        The wire's pixel values in the same shape. None for a list in which no image has any: the call
        then carries what a call of ordinary images carries.
    """
    if isinstance(specs, list):
        return _none_if_empty([wire_pixel_values(spec) for spec in specs])
    return wire_pixel_values(specs)


def aligned_ranges(
    value_ranges: list[_Range | None] | _Range | None,
    specs: list[PixelValueSpec | None] | PixelValueSpec | None,
) -> list[_Range | None] | _Range | None:
    """Give the effective range of each image of a call, aligned as the caller gives them (INF-37).

    Each image takes `call_range` of its own range and pixel values. Ranges and pixel values that do not
    go together, such as lists of two lengths, pass as they are given, so that the wire refuses the one
    that does not go with the images (`check_aligned`).

    Args:
        value_ranges: The range that the caller gives for each image, or for the one image.
        specs: The pixel values of each image, or of the one image.

    Returns:
        The ranges in the shape of the call. None for a list in which no image has any: the call then
        carries what a call of ordinary images carries.
    """
    if isinstance(specs, list):
        if value_ranges is None:
            value_ranges = [None for _ in specs]
        if isinstance(value_ranges, list) and len(value_ranges) == len(specs):
            return _none_if_empty([call_range(value_range, spec) for value_range, spec in zip(value_ranges, specs)])
    if isinstance(value_ranges, list):
        if not isinstance(specs, list):
            # A range given as a list for one image, whose ends go as `call_range` gives them.
            return _none_if_empty(_whole_ends(value_ranges, specs))
        # Ranges that do not go with the pixel values.
        return _none_if_empty(value_ranges)
    if isinstance(specs, list):
        return value_ranges  # one range for several pixel values: as it is given
    return call_range(value_ranges, specs)


def media_reads(media: list[ImageRead] | None) -> list[MediaRead] | None:
    """Give what the server read of each image of a call, as the wire's answer says it, every number exact.

    Args:
        media: The ``media`` of the answer, None when the server does not say it.

    Returns:
        One `MediaRead` per image, in order, or None.
    """
    if media is None:
        return None
    return [
        MediaRead(
            range=tuple(read.range) if read.range is not None else None,
            width=read.width,
            height=read.height,
        )
        for read in media
    ]


def _none_if_empty(values: list[Any]) -> list[Any] | None:
    """Give None for a list in which no image has a value, the list itself otherwise."""
    return None if all(value is None for value in values) else values


def _whole_ends(value_range: Any, spec: PixelValueSpec | None) -> Any:
    """Give the ends of a range of a view of an integer type that floats hold beyond ±(2⁵³ − 1) as ``int``.

    In such a view, every number is a whole number (DATA-66), as `PixelValueSpec.to_json` writes them,
    and a float beyond ±(2⁵³ − 1) is always one: as the ``int`` that it equals, its value does not change,
    and the wire writes its digits, as it writes them in the pixel values of the same call. Any other
    range, and any other end, goes as it is given, in its own shape, for the wire to read or to refuse.
    """
    if spec is None or np.dtype(spec.dtype).kind not in "iu" or not isinstance(value_range, (tuple, list)):
        return value_range
    ends = [_whole_beyond_exact(end) for end in value_range]
    return ends if isinstance(value_range, list) else tuple(ends)


def _whole_beyond_exact(number: Any) -> Any:
    """Give a finite float beyond ±(2⁵³ − 1) as the ``int`` that it equals, exactly; any other value as it is."""
    if isinstance(number, float) and math.isfinite(number) and abs(number) > MAX_EXACT_JSON_INTEGER:
        return int(number)
    return number
