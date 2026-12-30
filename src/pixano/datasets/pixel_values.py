# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The pixel values that a logical view of images or frames declares (DATA-62).

A view of value images, whose pixels are numbers that a screen cannot show as they are (a depth, a
temperature, a `.npy` array), may say once what its numbers are: what they measure, their type, the
conversion to a unit, which ones are valid, and the range to show them on. The declaration belongs
to the view, not to a class or a row, and an import gives it (IO-144).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Annotated, Any

import numpy as np
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)
from typing_extensions import Self


#: The fields that two declarations compare, in the order of `PixelValueSpec._comparison_key`.
_COMPARED_FIELDS: tuple[str, ...] = (
    "modality",
    "dtype",
    "unit",
    "scale",
    "offset",
    "valid_range",
    "invalid_values",
    "default_display_range",
)

#: The fields that hold numbers, alone or in a range or a list.
_NUMBER_FIELDS: tuple[str, ...] = ("scale", "offset", "valid_range", "invalid_values", "default_display_range")

#: The types that `dtype` may name: numpy's names of the integer and floating-point types of 8 to
#: 64 bits, whatever the order of their bytes (DATA-62).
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


#: 2⁵³ − 1, JavaScript's `Number.MAX_SAFE_INTEGER`. A reader that reads JSON numbers as 64-bit
#: floating-point numbers, a browser for one, may round a whole number beyond it, or below its
#: opposite: JSON writes such a number as the string of its decimal digits (DATA-66).
MAX_EXACT_JSON_INTEGER = 2**53 - 1

# A whole number written as the string of its decimal digits, a minus sign before them or not (DATA-66).
_WHOLE_NUMBER_TEXT = re.compile(r"-?[0-9]+")

# A number with an exponent, which PyYAML reads as a text without a dot, as `1e-3`, or without a sign
# in its exponent, as `1.0e3`. ASCII digits only: `float` reads others too, such as '٥'.
_EXPONENT_TEXT = re.compile(r"[-+]?([0-9]+\.?[0-9]*|\.[0-9]+)[eE][-+]?[0-9]+")


def _finite_number(value: Any) -> Any:
    """Accept a finite number as it is given, an integer staying an integer.

    A string of decimal digits, a minus sign before them or not, reads as the whole number that it
    writes, whatever the type of the view (DATA-66). Any other text is refused.
    """
    if isinstance(value, str):
        if _WHOLE_NUMBER_TEXT.fullmatch(value):
            return _finite_number(int(value))
        if _EXPONENT_TEXT.fullmatch(value):
            advice = "in YAML, an exponent needs a dot and a sign: write 0.001 or 1.0e-3, 1000 or 1.0e+3"
        else:
            advice = "write a number, or a whole number as the string of its decimal digits"
        raise ValueError(f"expected a number, got the text {value!r}: {advice}")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"expected a number, got {value!r}")
    try:
        finite = math.isfinite(value)
    except OverflowError:  # an integer too large for a float: finite, but no number can be computed from it
        raise ValueError(f"the whole number {value!r:.40}… is too large") from None
    if not finite:
        raise ValueError(f"expected a finite number, got {value!r:.40}")
    return value


#: A finite number, as the files hold it: an integer stays an integer in `info.json` and in the API.
Number = Annotated[int | float, BeforeValidator(_finite_number)]


def _exact_json_number(number: Any, whole_view: bool) -> Any:
    """Write a whole number beyond ±(2⁵³ − 1) as the string of its decimal digits, and leave any other as it is.

    In a view of an integer type, every number is a whole number: a floating-point number that large
    is one, so its digits are exact. In a view of a floating-point type, a number given as a whole
    number stays one, and a floating-point number stays a JSON number.
    """
    whole = isinstance(number, int) and not isinstance(number, bool)
    if (whole or (whole_view and isinstance(number, float))) and abs(number) > MAX_EXACT_JSON_INTEGER:
        return str(int(number))
    return number


class PixelValueSpec(BaseModel):
    """The pixel values of a logical view of images or frames (DATA-62).

    `valid_range`, `invalid_values` and `default_display_range` are numbers as the files hold them,
    before the conversion `number × scale + offset`. Each number keeps its exact value: in JSON, a
    whole number beyond ±(2⁵³ − 1) is the string of its decimal digits, and such a string reads as
    the number (DATA-66). Every number of a view of an integer type is a whole number; in a view of a
    floating-point type, a number given as a whole number is one.

    Attributes:
        modality: What the numbers measure, such as `depth`, `thermal` or `intensity`. Pixano shows
            it and gives it to the models, and decides nothing from it.
        dtype: The type of the numbers in the files, one of `PIXEL_DTYPES`.
        unit: The unit of the converted values, such as `m` or `°C`.
        scale: The factor of the conversion, not 0.
        offset: The term of the conversion.
        valid_range: The smallest and the largest valid numbers, both included.
        invalid_values: The numbers that stand for a missing or a bad measure.
        default_display_range: The range to read the view on when nobody chose one.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    modality: str
    dtype: str
    unit: str | None = None
    scale: Number = 1.0
    offset: Number = 0.0
    valid_range: tuple[Number, Number] | None = None
    invalid_values: tuple[Number, ...] = ()
    default_display_range: tuple[Number, Number] | None = None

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

    @field_validator("valid_range", "default_display_range")
    @classmethod
    def _ordered(cls, bounds: tuple[int | float, int | float] | None) -> tuple[int | float, int | float] | None:
        if bounds is not None and not bounds[0] < bounds[1]:
            raise ValueError(f"the first number must be below the second, got {list(bounds)}")
        return bounds

    # On the model and not on its fields: pydantic leaves a default in a dump that excludes them
    # when the field has a serializer of its own, and `to_declaration` excludes them.
    @model_serializer(mode="wrap", when_used="json")
    def _exact_in_json(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Write a whole number beyond ±(2⁵³ − 1) as the string of its digits (DATA-66).

        A view of an integer type holds whole numbers, and so do its ranges. In a view of a
        floating-point type, a number given as a whole number stays one, such as a bound of a valid
        range that no 64-bit float equals, and a reader of JSON numbers as 64-bit floats would round
        it.
        """
        serialized = handler(self)
        whole_view = np.dtype(self.dtype).kind in "iu"
        for field in _NUMBER_FIELDS:
            value = serialized.get(field)
            if isinstance(value, list):
                serialized[field] = [_exact_json_number(number, whole_view) for number in value]
            elif value is not None:
                serialized[field] = _exact_json_number(value, whole_view)
        return serialized

    @model_validator(mode="after")
    def _invalid_values_fit_the_type(self) -> Self:
        dtype = np.dtype(self.dtype)
        for value in self.invalid_values:
            if dtype.kind in "iu":
                limits = np.iinfo(dtype)
                integral = isinstance(value, int) or value.is_integer()
                if not integral or not limits.min <= value <= limits.max:
                    raise ValueError(f"{self.dtype} cannot hold the invalid value {value!r}")
            elif abs(value) > float(np.finfo(dtype).max):
                raise ValueError(f"{self.dtype} cannot hold the invalid value {value!r}")
        return self

    def same_declaration(self, other: PixelValueSpec) -> bool:
        """Whether two declarations of a view say the same (IO-126).

        A field left out counts as its default, and the invalid values compare as a set of numbers
        of the declared type (DATA-62).
        """
        return self._comparison_key() == other._comparison_key()

    def differing_fields(self, other: PixelValueSpec) -> list[str]:
        """Name the fields in which two declarations of a view differ, compared as `same_declaration` does."""
        pairs = zip(_COMPARED_FIELDS, self._comparison_key(), other._comparison_key())
        return [field for field, mine, theirs in pairs if mine != theirs]

    def _comparison_key(self) -> tuple[Any, ...]:
        invalid = sorted(set(np.asarray(self.invalid_values, dtype=self.dtype).tolist()))
        return (
            self.modality,
            self.dtype,
            self.unit,
            self.scale,
            self.offset,
            self.valid_range,
            tuple(invalid),
            self.default_display_range,
        )

    def to_json(self) -> dict[str, Any]:
        """Return every field, the defaults included, as JSON values (API-95, DATA-66)."""
        return self.model_dump(mode="json")

    def to_declaration(self) -> dict[str, Any]:
        """Return the fields that differ from their defaults: what an import spec declares (IO-144, DATA-66)."""
        return self.model_dump(mode="json", exclude_defaults=True)


def mismatched_pixel_values(held: Mapping[str, PixelValueSpec], declared: Mapping[str, PixelValueSpec]) -> list[str]:
    """Name the views whose pixel values an import that adds to a dataset declares otherwise (IO-126).

    A view that the import declares nothing for takes the dataset's. A view that the dataset declares
    nothing for cannot be given pixel values afterwards (DATA-62).

    Args:
        held: The pixel values of the dataset's views.
        declared: The pixel values that the import declares.

    Returns:
        The names of the views, sorted.
    """
    return sorted(name for name, spec in declared.items() if name not in held or not held[name].same_declaration(spec))


def describe_mismatch(held: Mapping[str, PixelValueSpec], declared: Mapping[str, PixelValueSpec]) -> str:
    """Say how an import that adds to a dataset declares the pixel values of its views otherwise (IO-126).

    Args:
        held: The pixel values of the dataset's views.
        declared: The pixel values that the import declares.

    Returns:
        A message that names each view of `mismatched_pixel_values` and what differs, such as
        "view 'depth' has unit 'cm' here and 'm' in the dataset", and says what to do.
    """
    parts = []
    for name in mismatched_pixel_values(held, declared):
        if name not in held:
            parts.append(f"view '{name}' declares them, and the dataset declares none for it")
            continue
        # Not their JSON values: a number written as a string there would show as a text here.
        here, there = declared[name].model_dump(), held[name].model_dump()
        differences = [
            f"{field} {_shown(here[field])} here and {_shown(there[field])} in the dataset"
            for field in held[name].differing_fields(declared[name])
        ]
        parts.append(f"view '{name}' has {', '.join(differences)}")
    return (
        f"The import declares pixel values otherwise than the dataset: {'; '.join(parts)}. "
        "Declare them as the dataset does, or declare none to take the dataset's."
    )


def _shown(value: Any) -> str:
    """Write a field's value as a message shows it."""
    if value is None:
        return "none"
    if isinstance(value, str):
        return repr(value)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_shown(item) for item in value) + "]"
    return str(value)
