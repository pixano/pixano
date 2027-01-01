# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The ranges of value images, and the gray pictures that Pixano paints of them on these ranges.

A value image holds numbers to read, not colors to show (DATA-59). To show one, Pixano spreads its
numbers between the two ends of a range: black at the minimum, white at the maximum (DATA-61).

- `holds_value` says which pixels hold a value: a pixel holds none when it is NaN, when its number
  is one of the invalid values that its view declares, or when it is outside the valid range that
  its view declares (data-model.md).
- `automatic_range` computes the range of an image from its valid, finite values (DATA-60).
- `effective_range` gives the range of a small picture, which nobody chooses: the default display
  range that the view declares, else the automatic range (DATA-63).
- `paint_gray` paints pixels in gray on a range (DATA-61): each number takes the nearest of 256
  levels, half up, found by comparing it exactly with the thresholds between the levels. The model
  server paints the same grays (INF-38): tests/assets/value_images/gray_levels.json holds cases for
  both. `gray_picture` reads the file of a value image and paints it, for the stored preview, the
  thumbnails and the mosaic; it leaves an ordinary image to them.

The pixel values of a view apply only to a file of the type that the view declares: a file of
another type takes its automatic range, every finite value of it counted (DATA-64).

The numbers keep their exact value (DATA-66). The range of an image of whole numbers is two Python
`int`s, and its numbers compare with the pixels in the pixels' own type, never as 64-bit
floating-point numbers. The range of an image of floating-point numbers is two 64-bit
floating-point numbers.

The pixels are compared and painted by blocks of rows: what is computed on the way, such as the
64-bit numbers that painting compares, takes the memory of one block, not of the image.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING, Union

import numpy as np

from .pixel_values import PixelValueSpec
from .value_images import ImageFileError, ImageHeader, decode, read_header


if TYPE_CHECKING:
    from PIL.Image import Image as PILImage


#: A range: its minimum and its maximum, the first below the second. `int`s for an image of whole
#: numbers, `float`s for an image of floating-point numbers; a declared range keeps its numbers.
ValueRange = tuple[Union[int, float], Union[int, float]]

#: The most pixels of a block of rows, unless a single row holds more. The pixels are compared and
#: painted a block at a time: what painting computes on the way, 8 bytes a pixel for the gray levels
#: that `searchsorted` gives and as many for the 64-bit copy of floating-point numbers, then takes
#: 8 MiB each, and not 8 bytes for each pixel of the image.
_BLOCK_PIXELS = 1 << 20

# Pillow's modes of one number per pixel, and the numpy type of their numbers.
_PIL_MODE_DTYPES = {
    "L": "uint8",
    "I;16": "uint16",
    "I;16L": "uint16",
    "I;16B": "uint16",
    "I;16N": "uint16",
    "I": "int32",
    "F": "float32",
}


def applicable_pixel_values(pixel_values: PixelValueSpec | None, dtype: np.dtype | str) -> PixelValueSpec | None:
    """Return the pixel values of a view that apply to a file of type `dtype` (DATA-64).

    They apply only to a file of the type that they declare, whatever the order of its bytes: `>u2`
    is `uint16`. A file of another type is read without them.

    Args:
        pixel_values: The pixel values that the view declares, None when it declares none.
        dtype: The type of the numbers of the file.

    Returns:
        `pixel_values` when they declare this type, else None.
    """
    if pixel_values is None or np.dtype(dtype).name != pixel_values.dtype:
        return None
    return pixel_values


def holds_value(pixels: np.ndarray, pixel_values: PixelValueSpec | None = None) -> np.ndarray:
    """Say which pixels hold a value (data-model.md).

    A pixel holds no value when it is NaN, when its number is one of the invalid values that its view
    declares, or when its number is outside the valid range that its view declares. An infinity
    holds one, unless the view declares a valid range. The invalid values compare as numbers of the
    pixels' type (DATA-62), and the ends of the valid range compare exactly: never as 64-bit
    floating-point numbers for whole numbers (DATA-66). The pixels compare in their own type, a
    block of rows at a time.

    Args:
        pixels: The pixels, of the type that their file gives.
        pixel_values: The pixel values of their view. They count only for pixels of the declared type
            (`applicable_pixel_values`).

    Returns:
        A boolean array of the shape of `pixels`.
    """
    pixels = _native(pixels)
    declared = applicable_pixel_values(pixel_values, pixels.dtype)
    invalid = None
    if declared is not None and declared.invalid_values:
        values = declared.invalid_values
        if pixels.dtype.kind in "iu":
            values = tuple(int(value) for value in values)  # whole numbers that the type holds (DATA-62)
        invalid = np.asarray(values, dtype=pixels.dtype)
    valid_range = declared.valid_range if declared is not None else None
    image = _with_rows(pixels)
    holds = np.empty(image.shape, dtype=bool)
    for rows in _blocks_of_rows(image):
        block, holding = image[rows], holds[rows]
        if block.dtype.kind == "f":
            np.isnan(block, out=holding)
            np.logical_not(holding, out=holding)
        else:
            holding.fill(True)
        if invalid is not None:
            holding &= np.isin(block, invalid, invert=True)
        if valid_range is not None:
            holding &= _at_least(block, valid_range[0])
            holding &= _at_most(block, valid_range[1])
    return holds.reshape(pixels.shape)


def automatic_range(pixels: np.ndarray, pixel_values: PixelValueSpec | None = None) -> ValueRange:
    """Compute the automatic range of a value image (DATA-60).

    The range goes from the 1st to the 99th percentile of the valid, finite values, each taken by the
    nearest rank: of the N values in increasing order, the ⌈N/100⌉-th and the ⌈99N/100⌉-th, so that
    each end is one of these values, in their own type. When the two are equal, it goes from the
    smallest of these values to the largest. When they all equal `v`, it goes from `v` to `v + 1`:
    exactly for whole numbers, so that 2⁶⁴ − 1 gives 2⁶⁴; in 64-bit floating-point numbers otherwise,
    to the next one above `v` where adding 1 gives `v` again, and from the next one below `v` to `v`
    where that one is not finite. With no valid, finite value, it goes from 0 to 1.

    Args:
        pixels: The pixels, of the type that their file gives.
        pixel_values: The pixel values of their view: its invalid values and its valid range leave out
            the pixels that hold no value, for pixels of the declared type only (DATA-64).

    Returns:
        The minimum and the maximum: Python `int`s for an image of whole numbers, 64-bit
        floating-point numbers for an image of floating-point numbers.
    """
    pixels = _native(pixels)
    return _automatic_range(pixels, holds_value(pixels, pixel_values))


def effective_range(pixels: np.ndarray, pixel_values: PixelValueSpec | None = None) -> ValueRange:
    """Return the range of a small picture of a value image (DATA-63).

    Nobody chooses the range of a small picture: it is the `default_display_range` that the view
    declares, else the automatic range. A file of another type than the declared one takes only its
    automatic range (DATA-64).

    Args:
        pixels: The pixels, of the type that their file gives.
        pixel_values: The pixel values of their view, None when it declares none.

    Returns:
        The range, its numbers as the view declares them or as `automatic_range` gives them.
    """
    pixels = _native(pixels)
    declared = applicable_pixel_values(pixel_values, pixels.dtype)
    if declared is not None and declared.default_display_range is not None:
        return declared.default_display_range
    return _automatic_range(pixels, holds_value(pixels, declared))


def paint_gray(pixels: np.ndarray, value_range: ValueRange, holds: np.ndarray | None = None) -> np.ndarray:
    """Paint pixels in gray on a range (DATA-61).

    The gray goes linearly from black at the minimum to white at the maximum, each number taking the
    nearest of 256 levels, half up. A number takes the level j, from 0 to 255, that is the number of
    the 255 thresholds `minimum + (k − 1/2) × (maximum − minimum) / 255`, k from 1 to 255, that it
    reaches. The minimum, a number below it and a pixel that holds no value are black; the maximum
    and a number above it, an infinity included, are white.

    The thresholds are exact fractions, and the pixels compare with them exactly (DATA-66): whole
    numbers in their own type, with the least whole number not below each threshold; floating-point
    numbers as 64-bit floats, with the least 64-bit float not below each threshold. The pixels are
    painted a block of rows at a time.

    Args:
        pixels: The pixels, of the type that their file gives.
        value_range: The minimum and the maximum, the first below the second.
        holds: Which pixels hold a value (`holds_value`); every pixel but NaN when omitted.

    Returns:
        The gray levels, 0 for black and 255 for white, an array of `uint8` of the shape of `pixels`.

    Raises:
        ValueError: The minimum is not below the maximum.
    """
    pixels = _native(pixels)
    low, high = value_range
    if not low < high:
        raise ValueError(f"a range goes from a minimum to a greater maximum, got {low!r} to {high!r}")
    steps, reached = _gray_thresholds(pixels.dtype, low, high)
    image = _with_rows(pixels)
    holding = None if holds is None else _with_rows(holds)
    floating = image.dtype.kind == "f"
    gray = np.empty(image.shape, dtype=np.uint8)
    for rows in _blocks_of_rows(image):
        block, painted = image[rows], gray[rows]
        levels = np.searchsorted(steps, block.astype(np.float64, copy=False) if floating else block, side="right")
        np.add(levels, reached, out=painted, casting="unsafe")  # from 0 to 255
        if floating:
            painted[np.isnan(block)] = 0
        if holding is not None:
            painted[~holding[rows]] = 0
    return gray.reshape(pixels.shape)


def gray_pixels(pixels: np.ndarray, pixel_values: PixelValueSpec | None = None) -> np.ndarray:
    """Paint the pixels of a value image in gray, on the range of a small picture (DATA-61, DATA-63).

    Args:
        pixels: The pixels, of the type that their file gives.
        pixel_values: The pixel values of their view, None when it declares none. They count only
            for pixels of the declared type (DATA-64).

    Returns:
        The gray levels, an array of `uint8` of the shape of `pixels`.
    """
    pixels = _native(pixels)
    declared = applicable_pixel_values(pixel_values, pixels.dtype)
    holds = holds_value(pixels, declared)
    if declared is not None and declared.default_display_range is not None:
        value_range = declared.default_display_range
    else:
        value_range = _automatic_range(pixels, holds)
    return paint_gray(pixels, value_range, holds)


def gray_picture(
    source: Path | bytes, pixel_values: PixelValueSpec | None = None, name: str | None = None
) -> PILImage | None:
    """Paint the file of a value image in gray, at its size, for a small picture of it (DATA-61).

    The file is decoded by the type and the size that it gives (DATA-64), and painted on the range of
    a small picture (`effective_range`). Whether it is a value image depends on its view: a gray PNG
    or TIFF of 8 bits is one only in a view that declares that type (data-model.md).

    Args:
        source: The file, or its bytes.
        pixel_values: The pixel values of its view, None when it declares none.
        name: The file's name in messages.

    Returns:
        A Pillow image of mode `L`; None for a file that is not a value image in its view, or whose
        header does not read, which the small pictures make as they always have.

    Raises:
        ImageFileError: The file is a value image that cannot be decoded. The message names it.
    """
    try:
        header = read_header(source, name)
    except ImageFileError:
        return None
    if not header.is_value_image(pixel_values.dtype if pixel_values is not None else None):
        return None
    return _picture(gray_pixels(decode(source, name), pixel_values))


def gray_picture_of(image: PILImage, pixel_values: PixelValueSpec | None = None) -> PILImage | None:
    """Paint in gray a Pillow image that holds a value image, as `gray_picture` paints its file.

    Args:
        image: The image, of one of Pillow's modes of one number per pixel, opened from a PNG or a TIFF.
        pixel_values: The pixel values of its view, None when it declares none.

    Returns:
        A Pillow image of mode `L`; None for an image that is not a value image in its view.
    """
    dtype = _PIL_MODE_DTYPES.get(image.mode)
    if dtype is None:
        return None
    header = ImageHeader(format=str(image.format or ""), width=image.width, height=image.height, dtype=np.dtype(dtype))
    if not header.is_value_image(pixel_values.dtype if pixel_values is not None else None):
        return None
    return _picture(gray_pixels(np.asarray(image), pixel_values))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _native(pixels: np.ndarray) -> np.ndarray:
    """The pixels with their numbers in the byte order of this machine."""
    return pixels if pixels.dtype.isnative else pixels.astype(pixels.dtype.newbyteorder("="))


def _with_rows(array: np.ndarray) -> np.ndarray:
    """The array, with one axis if it has none: the blocks of rows are slices of its first axis."""
    return array.reshape(1) if array.ndim == 0 else array


def _blocks_of_rows(image: np.ndarray) -> Iterator[slice]:
    """Cut the first axis of an image into blocks of rows of about `_BLOCK_PIXELS` pixels, one row at least."""
    rows = image.shape[0]
    row_pixels = image.size // rows if rows else 0
    step = max(1, _BLOCK_PIXELS // max(1, row_pixels))
    return (slice(start, start + step) for start in range(0, rows, step))


def _automatic_range(pixels: np.ndarray, holds: np.ndarray) -> ValueRange:
    """`automatic_range`, of the pixels that hold a value."""
    whole = pixels.dtype.kind in "iu"
    if whole:
        values = pixels[holds]
    else:
        finite = np.isfinite(pixels)
        finite &= holds
        values = pixels[finite]
    count = values.size
    if count == 0:
        return (0, 1) if whole else (0.0, 1.0)
    # The nearest ranks ⌈N/100⌉ and ⌈99N/100⌉, counted from 1, computed with whole numbers.
    low_index, high_index = (count + 99) // 100 - 1, (99 * count + 99) // 100 - 1
    values.partition((low_index, high_index))  # the values at these ranks in increasing order, as a sort
    low, high = values[low_index], values[high_index]
    if low == high:
        low, high = values.min(), values.max()
    if whole:
        smallest, largest = int(low), int(high)
        return (smallest, largest) if smallest < largest else (smallest, smallest + 1)
    # In 64-bit floats, whatever the type: in float32, v + 1 gives v again from 2²⁴ on. `+ 0.0`
    # writes −0.0 as 0.0.
    minimum, maximum = float(low) + 0.0, float(high) + 0.0
    if minimum < maximum:
        return minimum, maximum
    above = minimum + 1.0
    if above == minimum:
        above = math.nextafter(minimum, math.inf)
    if not math.isfinite(above):
        return math.nextafter(minimum, -math.inf), minimum
    return minimum, above


def _gray_thresholds(dtype: np.dtype, low: int | float, high: int | float) -> tuple[np.ndarray, int]:
    """The thresholds of the gray levels of a range, as the numbers of a type compare with them (DATA-61).

    The level of a number is the count of the 255 thresholds `low + (k − 1/2) × (high − low) / 255`,
    k from 1 to 255, that it reaches, each threshold an exact fraction. A whole number reaches one
    when it reaches its ceiling, which compares in the pixels' own type. A floating-point number,
    which is a 64-bit float too, reaches one when it reaches the least 64-bit float not below it.

    Args:
        dtype: The type of the pixels.
        low: The minimum of the range.
        high: The maximum of the range, above `low`.

    Returns:
        The thresholds that some numbers of the type reach and others do not, in increasing order:
        of the type of the pixels for whole numbers, 64-bit floats for floating-point numbers. And
        the count of the thresholds that every number of the type reaches.
    """
    lowest, highest = Fraction(low), Fraction(high)
    thresholds = [lowest + (highest - lowest) * (2 * level - 1) / 510 for level in range(1, 256)]
    if dtype.kind in "iu":
        limits = np.iinfo(dtype)
        smallest, largest = int(limits.min), int(limits.max)
        ceilings = [math.ceil(threshold) for threshold in thresholds]
        reached = sum(ceiling <= smallest for ceiling in ceilings)
        return np.array([ceiling for ceiling in ceilings if smallest < ceiling <= largest], dtype=dtype), reached
    return np.array([_float_at_least(threshold) for threshold in thresholds], dtype=np.float64), 0


def _at_least(pixels: np.ndarray, bound: int | float) -> np.ndarray:
    """Say exactly which pixels are at least `bound`, comparing them in their own type."""
    if pixels.dtype.kind in "iu":
        limits = np.iinfo(pixels.dtype)
        least = math.ceil(bound)  # the least whole number not below `bound`, exactly
        if least <= limits.min:
            return np.ones(pixels.shape, dtype=bool)
        if least > limits.max:
            return np.zeros(pixels.shape, dtype=bool)
        return pixels >= np.array(least, dtype=pixels.dtype)
    # A Python float compared with an array of float32 would be rounded to the nearest float32 first.
    # The bound is rounded up instead, to the least number of the type not below it, which a pixel
    # reaches exactly when it reaches the bound: the pixels need no 64-bit copy.
    return pixels >= _typed_float_at_least(bound, pixels.dtype)


def _at_most(pixels: np.ndarray, bound: int | float) -> np.ndarray:
    """Say exactly which pixels are at most `bound`, comparing them in their own type."""
    if pixels.dtype.kind in "iu":
        limits = np.iinfo(pixels.dtype)
        most = math.floor(bound)  # the greatest whole number not above `bound`, exactly
        if most >= limits.max:
            return np.ones(pixels.shape, dtype=bool)
        if most < limits.min:
            return np.zeros(pixels.shape, dtype=bool)
        return pixels <= np.array(most, dtype=pixels.dtype)
    return pixels <= _typed_float_at_most(bound, pixels.dtype)


def _typed_float_at_least(bound: int | float, dtype: np.dtype) -> np.floating:
    """The least number of the floating-point type `dtype` not below `bound`, its infinities included.

    The numbers of the type are 64-bit floats too: the least of them not below `bound` is the least
    of them not below the least 64-bit float not below `bound`.
    """
    least = _float_at_least(bound)
    largest = float(np.finfo(dtype).max)
    if least > largest:
        return dtype.type(math.inf)
    if least < -largest:
        return dtype.type(-largest)
    nearest = dtype.type(least)
    return nearest if float(nearest) >= least else np.nextafter(nearest, dtype.type(math.inf))


def _typed_float_at_most(bound: int | float, dtype: np.dtype) -> np.floating:
    """The greatest number of the floating-point type `dtype` not above `bound`, its infinities included."""
    most = _float_at_most(bound)
    largest = float(np.finfo(dtype).max)
    if most < -largest:
        return dtype.type(-math.inf)
    if most > largest:
        return dtype.type(largest)
    nearest = dtype.type(most)
    return nearest if float(nearest) <= most else np.nextafter(nearest, dtype.type(-math.inf))


def _float_at_least(bound: int | float | Fraction) -> float:
    """The least 64-bit floating-point number not below `bound`: `bound` itself when it is one."""
    value = float(bound)
    return math.nextafter(value, math.inf) if value < bound else value


def _float_at_most(bound: int | float | Fraction) -> float:
    """The greatest 64-bit floating-point number not above `bound`: `bound` itself when it is one."""
    value = float(bound)
    return math.nextafter(value, -math.inf) if value > bound else value


def _picture(gray: np.ndarray) -> PILImage:
    """A Pillow image of mode `L` of gray levels."""
    import PIL.Image

    return PIL.Image.fromarray(gray)
