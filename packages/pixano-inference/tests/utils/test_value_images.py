# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""The automatic range of a value image (DATA-60), the pixels that hold no value, and its gray image (INF-38).

The cases of the automatic range and those of the gray levels are tables that Pixano's server checks
too, at the root of the repository: ``tests/assets/value_images/automatic_ranges.json`` and
``tests/assets/value_images/gray_levels.json``.
"""

from __future__ import annotations

import json
import math
import tracemalloc
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from pixano_inference.schemas import PixelValues
from pixano_inference.utils import value_images
from pixano_inference.utils.value_images import _float_at_or_above, automatic_range, gray_levels, holds_no_value


CASES_FILE = Path(__file__).resolve().parents[4] / "tests" / "assets" / "value_images" / "automatic_ranges.json"
CASES = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]
GRAY_CASES_FILE = CASES_FILE.with_name("gray_levels.json")
GRAY_CASES = json.loads(GRAY_CASES_FILE.read_text(encoding="utf-8"))["cases"]
NOT_FINITE = ("NaN", "Infinity", "-Infinity")


def _number(written, dtype):
    """A number of the table, for an image of ``dtype``: NaN and the infinities as text, a whole number beyond
    2⁵³ − 1 as its digits."""
    return float(written) if np.dtype(dtype).kind == "f" else int(written)


def _image(case) -> np.ndarray:
    return np.array([[_number(value, case["dtype"]) for value in row] for row in case["pixels"]], dtype=case["dtype"])


def _pixel_values(case) -> PixelValues | None:
    """The pixel values of the view, which apply to no file of another type than they declare (DATA-64)."""
    declared = case["pixel_values"]
    if declared is None or declared["dtype"] != case["dtype"]:
        return None
    return PixelValues.model_validate(declared)


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_automatic_range_of_each_case(case):
    expected = tuple(_number(end, case["dtype"]) for end in case["range"])

    found = automatic_range(_image(case), _pixel_values(case))

    assert found == expected
    # An integer image has whole ends, a floating-point image floating-point ones (DATA-66).
    assert [type(end) for end in found] == [type(end) for end in expected]


@pytest.mark.parametrize("case", GRAY_CASES, ids=[case["name"] for case in GRAY_CASES])
def test_gray_levels_of_each_case(case):
    value_range = tuple(_number(end, case["dtype"]) for end in case["range"])

    found = gray_levels(_image(case), value_range, _pixel_values(case))

    assert found.dtype == np.uint8
    assert found.tolist() == case["grays"]


def test_the_tables_read_back_the_numbers_that_they_write():
    for case in CASES + GRAY_CASES:
        for written in [value for row in case["pixels"] for value in row] + case["range"]:
            if isinstance(written, str) and written not in NOT_FINITE:
                assert abs(int(written)) > 2**53 - 1, f"{case['name']}: {written} would be a JSON number"


@pytest.mark.parametrize("count", [1, 2, 3, 99, 100, 101, 150, 199, 200, 201, 999, 1001])
def test_each_end_is_the_value_of_its_nearest_rank(count):
    rng = np.random.default_rng(count)
    values = rng.integers(0, 2**16, size=count, dtype=np.uint16)

    lowest, highest = automatic_range(values)

    expected = np.percentile(values, [1, 99], method="inverted_cdf")
    if expected[0] != expected[1]:
        assert (lowest, highest) == (int(expected[0]), int(expected[1]))


def test_the_ends_of_a_uint64_image_stay_exact():
    values = np.array([2**64 - 3, 2**64 - 2, 2**64 - 1] * 40, dtype=np.uint64)

    assert automatic_range(values) == (2**64 - 3, 2**64 - 1)


# --- The pixels that hold no value -------------------------------------------------------------


def test_nan_holds_no_value_and_an_infinity_does():
    numbers = np.array([np.nan, np.inf, -np.inf, 1.0], dtype=np.float32)

    assert holds_no_value(numbers).tolist() == [True, False, False, False]


def test_invalid_values_and_the_valid_range_are_compared_exactly():
    numbers = np.array([2**64 - 3, 2**64 - 2, 2**64 - 1], dtype=np.uint64)
    declared = PixelValues(modality="count", dtype="uint64", invalid_values=[str(2**64 - 1)])
    assert holds_no_value(numbers, declared).tolist() == [False, False, True]

    declared = PixelValues(modality="count", dtype="uint64", valid_range=[str(2**64 - 2), str(2**64 - 1)])
    assert holds_no_value(numbers, declared).tolist() == [True, False, False]


def test_a_valid_range_of_fractions_bounds_whole_numbers():
    numbers = np.arange(0, 6, dtype=np.int16)
    declared = PixelValues(modality="depth", dtype="int16", valid_range=[1.5, 4.5])

    assert holds_no_value(numbers, declared).tolist() == [True, True, False, False, False, True]


def test_a_valid_range_beyond_the_type_bounds_nothing():
    numbers = np.array([0, 255], dtype=np.uint8)
    declared = PixelValues(modality="depth", dtype="uint8", valid_range=[-1000, 1000])

    assert not holds_no_value(numbers, declared).any()


# --- The gray image -----------------------------------------------------------------------------


def test_the_range_goes_from_black_to_white():
    numbers = np.array([[0, 200, 5100, 10000, 65535]], dtype=np.uint16)

    gray = gray_levels(numbers, (200, 10000))

    assert gray.dtype == np.uint8
    # Below the minimum black, above the maximum white, the middle on 128 (127.5, half up).
    assert gray.tolist() == [[0, 0, 128, 255, 255]]


def test_a_pixel_that_holds_no_value_is_black():
    numbers = np.array([[np.nan, 0.5, 1.0, 2.0]], dtype=np.float32)
    declared = PixelValues(modality="depth", dtype="float32", invalid_values=[2.0])

    assert gray_levels(numbers, (0.0, 1.0), declared).tolist() == [[0, 128, 255, 0]]


def test_an_infinity_takes_the_nearer_end():
    numbers = np.array([-np.inf, np.inf], dtype=np.float64)

    assert gray_levels(numbers, (0.0, 1.0)).tolist() == [0, 255]


def test_two_uint64_numbers_that_a_float64_makes_one_stay_apart():
    numbers = np.array([2**64 - 2, 2**64 - 1], dtype=np.uint64)

    assert gray_levels(numbers, (2**64 - 2, 2**64 - 1)).tolist() == [0, 255]


def test_a_range_of_identity_keeps_8_bit_numbers():
    numbers = np.arange(256, dtype=np.uint8)

    assert gray_levels(numbers, (0, 255)).tolist() == list(range(256))


def test_a_range_beyond_the_type_paints_on_its_own_scale():
    numbers = np.array([0, 255], dtype=np.uint8)

    assert gray_levels(numbers, (-255, 765)).tolist() == [64, 128]


# --- The gray image, painted by chunks: the same levels as painted whole ---------------------------


def _gray_levels_painted_whole(numbers, value_range, pixel_values=None):
    """``gray_levels`` as it painted the whole image at once, before it painted it by chunks."""
    lowest, highest = Fraction(value_range[0]), Fraction(value_range[1])
    thresholds = [lowest + (highest - lowest) * (2 * level - 1) / 510 for level in range(1, 256)]
    if numbers.dtype.kind in "iu":
        limits = np.iinfo(numbers.dtype)
        ceilings = [math.ceil(threshold) for threshold in thresholds]
        reached = sum(ceiling <= int(limits.min) for ceiling in ceilings)
        between = [ceiling for ceiling in ceilings if int(limits.min) < ceiling <= int(limits.max)]
        levels = reached + np.searchsorted(np.array(between, dtype=numbers.dtype), numbers, side="right")
    else:
        levels = np.searchsorted(
            np.array([_float_at_or_above(threshold) for threshold in thresholds]),
            numbers.astype(np.float64, copy=False),
            side="right",
        )
    gray = levels.astype(np.uint8)
    gray[_holds_no_value_whole(numbers, pixel_values)] = 0
    return gray


def _holds_no_value_whole(numbers, pixel_values=None):
    """``holds_no_value`` as it compared the whole image at once, before it compared it by chunks."""
    empty = np.isnan(numbers) if numbers.dtype.kind == "f" else np.zeros(numbers.shape, dtype=bool)
    if pixel_values is None:
        return empty
    if pixel_values.invalid_values:
        empty |= np.isin(numbers, value_images._as_type(pixel_values.invalid_values, numbers.dtype))
    if pixel_values.valid_range is not None:
        smallest, largest = pixel_values.valid_range
        empty |= value_images._compare(numbers, "<", smallest) | value_images._compare(numbers, ">", largest)
    return empty


def _ranges(numbers, pixel_values):
    """The automatic range of an image, and ranges that cut it, that go beyond it, and of fractions."""
    lowest, highest = automatic_range(numbers, pixel_values)
    if numbers.dtype.kind in "iu":
        ranges = [(lowest, highest), (lowest, lowest + (highest - lowest) // 2), (lowest - 1000, highest + 1000)]
    else:
        ranges = [(lowest, highest), (lowest, lowest + (highest - lowest) / 3), (lowest - 0.5, highest + 0.5)]
    return [(low, high) for low, high in ranges if math.isfinite(low) and math.isfinite(high) and low < high]


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_the_levels_of_each_case_are_the_same_painted_by_chunks(case, monkeypatch):
    monkeypatch.setattr(value_images, "_GRAY_CHUNK", 7)  # many chunks, a short last one
    numbers, pixel_values = _image(case), _pixel_values(case)

    for value_range in _ranges(numbers, pixel_values):
        expected = _gray_levels_painted_whole(numbers, value_range, pixel_values)
        assert np.array_equal(gray_levels(numbers, value_range, pixel_values), expected), value_range
        rows = numbers.reshape(1, -1).repeat(3, axis=0)  # an image of rows, painted by chunks of rows
        assert np.array_equal(gray_levels(rows, value_range, pixel_values), np.tile(expected.reshape(1, -1), (3, 1)))


BOTH_TABLES = [(f"range: {case['name']}", case) for case in CASES] + [
    (f"gray: {case['name']}", case) for case in GRAY_CASES
]


@pytest.mark.parametrize("case", [case for _, case in BOTH_TABLES], ids=[name for name, _ in BOTH_TABLES])
def test_the_pixels_that_hold_no_value_are_the_same_compared_by_chunks(case, monkeypatch):
    numbers, pixel_values = _image(case), _pixel_values(case)
    expected_range = automatic_range(numbers, pixel_values)
    monkeypatch.setattr(value_images, "_GRAY_CHUNK", 7)  # many chunks, a short last one

    assert np.array_equal(holds_no_value(numbers, pixel_values), _holds_no_value_whole(numbers, pixel_values))
    rows = numbers.reshape(1, -1).repeat(3, axis=0)  # an image of rows, compared by chunks of rows
    assert np.array_equal(holds_no_value(rows, pixel_values), _holds_no_value_whole(rows, pixel_values))
    assert automatic_range(numbers, pixel_values) == expected_range


@pytest.mark.parametrize(
    ("dtype", "declared"),
    [
        ("float32", {"valid_range": [0.5, 9.5], "invalid_values": [0.0]}),
        ("uint16", {"valid_range": [10, 60000], "invalid_values": [0, 65535]}),
    ],
)
def test_the_automatic_range_of_a_large_image_takes_no_64_bit_copy_of_it(dtype, declared):
    rng = np.random.default_rng(3)
    shape = (4096, 4096)
    if np.dtype(dtype).kind == "f":
        numbers = (rng.random(shape) * 10).astype(dtype)
    else:
        numbers = rng.integers(0, np.iinfo(dtype).max, shape, dtype=dtype, endpoint=True)
    pixel_values = PixelValues(modality="depth", dtype=dtype, **declared)

    tracemalloc.start()
    try:
        automatic_range(numbers, pixel_values)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    # The valid values, a mask or two of booleans, and one chunk at a time of what the comparisons make:
    # a 64-bit copy of the image, or the indexes of ``isin``, would take 8 bytes a pixel more.
    assert peak < 8 * numbers.size


@pytest.mark.parametrize("dtype", ["uint16", "int32", "uint64", "float32", "float64"])
def test_the_levels_of_a_large_image_are_the_same_painted_by_chunks(dtype):
    rng = np.random.default_rng(7)
    shape = (1031, 2053)  # three chunks of rows, the last one short
    if np.dtype(dtype).kind == "f":
        numbers = rng.normal(1000.0, 300.0, size=shape).astype(dtype)
        numbers.flat[::997] = np.nan
        numbers.flat[1::1009] = np.inf
        numbers.flat[2::1013] = -np.inf
        pixel_values = PixelValues(modality="depth", dtype=dtype, invalid_values=[0.0], valid_range=[0.0, 1800.5])
    else:
        info = np.iinfo(dtype)
        numbers = rng.integers(int(info.min), int(info.max), size=shape, dtype=dtype, endpoint=True)
        numbers.flat[::991] = info.max
        pixel_values = PixelValues(modality="depth", dtype=dtype, invalid_values=[str(int(info.max))])
    assert numbers.size > 2 * value_images._GRAY_CHUNK

    for value_range in _ranges(numbers, pixel_values):
        expected = _gray_levels_painted_whole(numbers, value_range, pixel_values)
        assert np.array_equal(gray_levels(numbers, value_range, pixel_values), expected), value_range
    fortran = np.asfortranarray(numbers)  # the rows of a chunk are a view, whatever the order of the array
    assert np.array_equal(gray_levels(fortran, (500, 1500)), _gray_levels_painted_whole(numbers, (500, 1500)))
