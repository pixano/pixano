# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Value images on the wire: the pixel values of a view, a range, and what the server read of an image.

A value image holds numbers to read, not colors to show: a ``.npy`` array, or a PNG or a TIFF of one
channel whose numbers are whole numbers of more than 8 bits or floating-point numbers (a gray 8-bit
one too, when the call declares that type). A call may carry, with each image or video, the pixel
values that its view declares (:class:`PixelValues`) and the range to read it on (:data:`ValueRange`).
The answer says, for each image, the range that the server read it on and the size that it read
(:class:`ImageRead`).

Every number keeps its exact value: a whole number stays an ``int``, and in JSON one beyond
±(2⁵³ − 1) is written as the string of its decimal digits, which reads back as that ``int``. Any string
of decimal digits reads as the whole number that it writes.
"""

from __future__ import annotations

import math
import re
from typing import Annotated, Any

import numpy as np
from pydantic import (
    AfterValidator,
    BeforeValidator,
    ConfigDict,
    PlainSerializer,
    WithJsonSchema,
    field_validator,
    model_validator,
)
from typing_extensions import Self

from .base import _BaseModel


#: 2⁵³ − 1: beyond it, or below its opposite, a reader of JSON numbers as 64-bit floating-point numbers,
#: a browser for one, may round a whole number. JSON writes such a number as the string of its digits.
MAX_EXACT_JSON_INTEGER = 2**53 - 1

#: The types that a view may declare: numpy's names of the integer and floating-point types of 8 to 64
#: bits, whatever the order of their bytes.
PIXEL_DTYPES: tuple[str, ...] = (
    "int8",
    "int16",
    "int32",
    "int64",
    "uint8",
    "uint16",
    "uint32",
    "uint64",
    "float16",
    "float32",
    "float64",
)

# A whole number written as the string of its decimal digits, a minus sign before them or not.
_WHOLE_NUMBER_TEXT = re.compile(r"-?[0-9]+")


def _read_number(value: Any) -> Any:
    """Read a finite number as it is given, a whole number staying an ``int``.

    A string of decimal digits reads as the whole number that it writes. A numpy number reads as the
    Python number of the same value.
    """
    if isinstance(value, str):
        if not _WHOLE_NUMBER_TEXT.fullmatch(value):
            raise ValueError(f"expected a number, or a whole number as the string of its digits, got {value!r:.40}")
        value = int(value)
    elif isinstance(value, np.integer):
        value = int(value)
    elif isinstance(value, np.floating):
        value = float(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"expected a number, got {value!r:.40}")
    try:
        finite = math.isfinite(value)
    except OverflowError:  # a whole number too large for a float: no range can be computed from it
        raise ValueError(f"the whole number {str(value)[:40]}… is too large") from None
    if not finite:
        raise ValueError(f"expected a finite number, got {value!r}")
    return value


def _write_number(value: int | float) -> int | float | str:
    """Write a whole number beyond ±(2⁵³ − 1) as the string of its digits, any other number as it is."""
    if isinstance(value, int) and abs(value) > MAX_EXACT_JSON_INTEGER:
        return str(value)
    return value


Number = Annotated[
    int | float,
    BeforeValidator(_read_number),
    PlainSerializer(_write_number, when_used="json"),
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "integer"},
                {"type": "number"},
                {"type": "string", "pattern": "^-?[0-9]+$"},
            ],
            "description": (
                "A finite number. A whole number beyond ±9007199254740991 is the string of its decimal digits."
            ),
        }
    ),
]
"""A finite number, exact: an ``int`` stays an ``int``, and JSON writes one beyond ±(2⁵³ − 1) as a string."""


def _check_range(bounds: tuple[int | float, int | float]) -> tuple[int | float, int | float]:
    if not bounds[0] < bounds[1]:
        raise ValueError(f"the first number must be below the second, got {list(bounds)}")
    return bounds


ValueRange = Annotated[tuple[Number, Number], AfterValidator(_check_range)]
"""A range: a minimum and a maximum, two finite numbers, the minimum below the maximum.

The values between the two are told apart, a value outside them reads as the nearer one.
"""


class PixelValues(_BaseModel):
    """The pixel values that the view of an image declares: what the numbers of its files are.

    ``valid_range``, ``invalid_values`` and ``default_display_range`` are numbers as the files hold
    them, before the conversion ``number × scale + offset``.

    Attributes:
        modality: What the numbers measure, such as ``depth``, ``thermal`` or ``intensity``. One word.
        dtype: The type of the numbers in the files, one of :data:`PIXEL_DTYPES`, whatever the order of
            their bytes.
        unit: The unit of the converted values, such as ``m`` or ``°C``.
        scale: The factor of the conversion, not 0.
        offset: The term of the conversion.
        valid_range: The smallest and the largest valid numbers, both included.
        invalid_values: The numbers that stand for a missing or a bad measure, which the type can hold.
        default_display_range: The range to read the view on when nobody chose one. The server reads
            an image on the range of the call: a caller that wants this one sends it as the range.
    """

    model_config = ConfigDict(extra="forbid")

    modality: str
    dtype: str
    unit: str | None = None
    scale: Number = 1.0
    offset: Number = 0.0
    valid_range: ValueRange | None = None
    invalid_values: list[Number] = []
    default_display_range: ValueRange | None = None

    @field_validator("modality")
    @classmethod
    def _one_word(cls, modality: str) -> str:
        if not modality or any(character.isspace() for character in modality):
            raise ValueError(f"must be one word, such as 'depth', got {modality!r}")
        return modality

    @field_validator("dtype")
    @classmethod
    def _known_dtype(cls, dtype: str) -> str:
        if dtype not in PIXEL_DTYPES:
            raise ValueError(f"must be one of {', '.join(PIXEL_DTYPES)}, got {dtype!r}")
        return dtype

    @field_validator("scale")
    @classmethod
    def _scale_not_zero(cls, scale: int | float) -> int | float:
        if scale == 0:
            raise ValueError("must not be 0")
        return scale

    @model_validator(mode="after")
    def _invalid_values_fit_the_type(self) -> Self:
        dtype = np.dtype(self.dtype)
        for value in self.invalid_values:
            if dtype.kind in "iu":
                limits = np.iinfo(dtype)
                whole = isinstance(value, int) or value.is_integer()
                if not whole or not int(limits.min) <= value <= int(limits.max):
                    raise ValueError(f"{self.dtype} cannot hold the invalid value {value!r}")
            elif abs(value) > float(np.finfo(dtype).max):
                raise ValueError(f"{self.dtype} cannot hold the invalid value {value!r}")
        return self


class ImageRead(_BaseModel):
    """What the server read of one image of a call, for its answer.

    Every field stays empty for an ordinary image.

    Attributes:
        range: The range on which the model read the image: the range of the call, else the automatic
            range of the image, or for a frame of a video the range of the video. Empty for a value
            image that the model read as numbers.
        width: The width that the server read, the number of columns of a ``.npy``.
        height: The height that the server read, the number of rows of a ``.npy``.
    """

    range: ValueRange | None = None
    width: int | None = None
    height: int | None = None


def check_aligned(images: Any, name: str, values: Any) -> None:
    """Check that a per-image field goes with the images of a call: one value per image, or none.

    Args:
        images: The image or the images of the call, ``None`` when it has none.
        name: The name of the field, for the message.
        values: The value of the field: one for one image, a list as long as the images for a list.

    Raises:
        ValueError: If the field does not go with the images.
    """
    if values is None:
        return
    if images is None:
        raise ValueError(f"'{name}' goes with the images of the call, and the call has none.")
    if isinstance(images, list) != isinstance(values, list):
        shape = "a list, one per image" if isinstance(images, list) else "one value, as the call has one image"
        raise ValueError(f"'{name}' must be {shape}.")
    if isinstance(values, list) and len(values) != len(images):
        raise ValueError(f"'{name}' has {len(values)} values for {len(images)} images.")
