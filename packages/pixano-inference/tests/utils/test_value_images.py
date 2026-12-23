# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""The automatic range of a value image (DATA-60), the pixels that hold no value, and its gray image (INF-38).

The cases of the automatic range and those of the gray levels are tables that Pixano's server checks
too, at the root of the repository: ``tests/assets/value_images/automatic_ranges.json`` and
``tests/assets/value_images/gray_levels.json``.

The numbers of a TIFF are those that its file stores, in the order that it stores them, as every
reader of Pixano gives them (DATA-64), whatever its orientation and its photometric interpretation
say: its tags are read as the browser reads them, and its strips or its tiles from the bytes that
their byte counts give, cut at the end of the file. Compressed with LZW, Deflate or PackBits, they
are decompressed through libtiff from a copy that holds nothing else, and their predictor and their
byte order are read here; the references are the numbers written, those of ``tiffcp -c none`` and
those of the browser. A TIFF that the server cannot read so is refused, with a message that says how
to save it so that it is read. So are the numbers of a PNG, those of its first IHDR chunk, checked as
libpng checks it, and of its IDAT chunks, whatever its other chunks hold, as the browser reads them.
Its image data is checked as zlib reads a whole stream given to it in one call: one whose data stops
before the rows that its header says, which Pillow gives as 0, breaks, or ends with a wrong Adler-32,
wherever its bytes lie, is refused with a message that says to save it again.
"""

from __future__ import annotations

import itertools
import json
import math
import re
import struct
import sys
import time
import tracemalloc
import zlib
from fractions import Fraction
from io import BytesIO
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageFile

from pixano_inference.schemas import PIXEL_DTYPES, PixelValues
from pixano_inference.utils import value_images
from pixano_inference.utils.value_images import _float_at_or_above, automatic_range, gray_levels, holds_no_value
from tests.value_image_files import (
    chunked_png_bytes,
    lzw,
    packbits,
    pillow_tiff_bytes,
    png_chunk,
    png_header,
    png_rows,
    tiff_bytes,
)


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


# --- The numbers of a TIFF, as its file stores them, in the order that it stores them (DATA-64) ------


# The compressions that every reader of value images decodes, as the files of these tests write them.
_CODECS = {
    "LZW": {"compression": 5, "encode": lzw},
    "Deflate": {"compression": 8, "encode": zlib.compress},
    "Deflate of the first TIFFs": {"compression": 32946, "encode": zlib.compress},
    "PackBits": {"compression": 32773, "encode": packbits},
}
_ENCODINGS = {"uncompressed": {}, **_CODECS}
_LAYOUTS = {"one strip": {}, "strips of 2 rows": {"rows_per_strip": 2}, "tiles of 16": {"tile": (16, 16)}}
# The predictors that libtiff undoes after LZW and Deflate: horizontal differencing of any number, and the
# floating-point predictor of floating-point numbers.
_PREDICTED = [
    (dtype, codec, predictor)
    for dtype in PIXEL_DTYPES
    for codec in sorted(_CODECS)
    for predictor in [None, 2, 3]
    if (predictor is None or codec != "PackBits") and (predictor != 3 or np.dtype(dtype).kind == "f")
]
# The byte order of the machine.
_NATIVE = "<" if sys.byteorder == "little" else ">"
# An XMP packet that gives an orientation, as image editors write one in a TIFF.
_XMP = (
    '<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    '<rdf:Description xmlns:tiff="http://ns.adobe.com/tiff/1.0/" tiff:Orientation="{}"/></rdf:RDF></x:xmpmeta>'
)
_SAVE_ANOTHER_COMPRESSION = "save it without compression, or with LZW, Deflate or PackBits."


def _counting(dtype: str, shape: tuple[int, int] = (19, 23)) -> np.ndarray:
    """Numbers that tell their place, in an image of an odd size: 19 rows by 23 columns make 2 tiles of 16 each way.

    The 8-bit ones take every byte, so that an inverted one differs from them in every pixel. The first ones are the
    smallest and the largest numbers of the type, then 0, whose bytes a wrong byte order or predictor changes.
    """
    places = np.arange(shape[0] * shape[1]).reshape(shape)
    if np.dtype(dtype).itemsize == 1:
        return ((places * 7 + 3) % 256 - (128 if dtype == "int8" else 0)).astype(dtype)
    if np.dtype(dtype).kind == "f":
        numbers = ((places * 3 + 1) / 4 - 100).astype(dtype)
        info = np.finfo(dtype)
        numbers.flat[:4] = [info.max, -info.max, info.tiny, 0]
        return numbers
    numbers = (places * 3 + 1).astype(dtype)
    info = np.iinfo(dtype)
    numbers.flat[:3] = [info.min, info.max, 0]
    return numbers


def _read(payload: bytes, dtype: str) -> np.ndarray:
    """The numbers that the server reads in a file, for a call that declares their type."""
    stream = BytesIO(payload)
    header = value_images.probe_value_image(stream, dtype)
    assert header is not None and header.dtype.name == dtype
    return value_images.read_numbers(stream, header)


@pytest.mark.parametrize(("dtype", "codec", "predictor"), _PREDICTED)
def test_a_compressed_tiff_keeps_its_numbers_whatever_their_type_and_their_layout(dtype, codec, predictor):
    """Each strip or tile is decompressed by libtiff, its predictor undone and its byte order read by the server.

    Every type of DATA-62, in one strip, in strips or in tiles, in either byte order, classic or BigTIFF, of either
    fill order: no mode of Pillow decides which the server reads.
    """
    stored = _counting(dtype)
    for (layout, options), byte_order, big, fill_order in itertools.product(
        _LAYOUTS.items(), "<>", [False, True], [None, 2]
    ):
        payload = tiff_bytes(
            stored,
            byte_order=byte_order,
            big=big,
            fill_order=fill_order,
            predictor=predictor,
            **options,
            **_CODECS[codec],
        )

        numbers = _read(payload, dtype)

        assert numbers.dtype == np.dtype(dtype) and np.array_equal(numbers, stored), (layout, byte_order, big)


@pytest.mark.parametrize("encoding", ["uncompressed", "PackBits"])
@pytest.mark.parametrize("dtype", ["uint16", "float32"])
def test_a_tiff_that_libtiff_reads_past_the_predictor_of_keeps_its_numbers_as_it_stores_them(dtype, encoding):
    """libtiff undoes no predictor after PackBits or on numbers stored without compression: neither does the server."""
    stored = _counting(dtype)
    payload = tiff_bytes(stored, extra_entries=[(317, 3, [2])], **_ENCODINGS[encoding])  # stored as they are

    assert np.array_equal(_read(payload, dtype), stored)


@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_a_tiff_of_fill_order_2_stored_without_compression_keeps_its_bytes(layout):
    """The browser reverses the bits of compressed data alone, which libtiff decodes: the server reads them so."""
    stored = _counting("uint16")
    payload = tiff_bytes(stored, extra_entries=[(266, 3, [2])], **_LAYOUTS[layout])  # its bytes as they are

    assert np.array_equal(_read(payload, "uint16"), stored)


@pytest.mark.parametrize("encoding", ["Deflate", "PackBits"])
@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_a_compressed_8_bit_tiff_where_0_is_white_keeps_its_numbers(encoding, layout):
    """Pillow would invert them, as it shows such a file in gray: libtiff decodes them for the server as 0 is black."""
    stored = _counting("uint8")
    payload = tiff_bytes(stored, photometric=0, **_CODECS[encoding], **_LAYOUTS[layout])

    numbers = _read(payload, "uint8")

    assert np.array_equal(numbers, stored)
    # Those of the uncompressed copy, which the server reads itself: the same automatic range (DATA-60).
    uncompressed = _read(tiff_bytes(stored, photometric=0), "uint8")
    assert np.array_equal(uncompressed, stored) and automatic_range(numbers) == automatic_range(uncompressed)


def test_an_lzw_tiff_that_pillow_writes_where_0_is_white_keeps_its_numbers():
    shown = _counting("uint8")
    # Pillow stores the gray image that it is given where 0 is white: each level n as the number 255 - n.
    payload = pillow_tiff_bytes(shown, compression="tiff_lzw", tiffinfo={262: 0, 317: 2})  # predictor 2

    assert np.array_equal(_read(payload, "uint8"), 255 - shown)


@pytest.mark.parametrize("encoding", sorted(_ENCODINGS))
@pytest.mark.parametrize("dtype", ["uint8", "int16", "uint32", "float32", "float64"])
@pytest.mark.parametrize("orientation", range(1, 9))
def test_a_tiff_keeps_the_order_of_its_numbers_whatever_its_orientation(orientation, dtype, encoding):
    """Pillow turns a TIFF as its Orientation tag says: the server reads the numbers in the order that they lie."""
    for shape in [(5, 7), (7, 7)]:  # a quarter turn changes the size of the one, not of the other
        stored = _counting(dtype, shape)
        payload = tiff_bytes(stored, rows_per_strip=2, orientation=orientation, **_ENCODINGS[encoding])

        numbers = _read(payload, dtype)

        assert np.array_equal(numbers, stored) and numbers.flags.c_contiguous, shape


@pytest.mark.parametrize("dtype", ["uint16", "int32", "float32"])
@pytest.mark.parametrize("orientation", [3, 6])
def test_an_lzw_tiff_that_pillow_writes_with_an_orientation_keeps_the_order_of_its_numbers(orientation, dtype):
    stored = _counting(dtype, (5, 7))
    payload = pillow_tiff_bytes(stored, compression="tiff_lzw", tiffinfo={274: orientation, 317: 2})  # predictor 2

    assert np.array_equal(_read(payload, dtype), stored)


# Tags that the server reads as the browser does, whatever Pillow or libtiff would make of them, each with what the
# file of the test writes: its numbers are stored as uint16 numbers of one channel, uncompressed or compressed.
_TAGS_AS_THE_BROWSER_READS_THEM = {
    "a tag named twice, read by its first entry": {"extra_entries": [(258, 3, [8]), (339, 3, [3]), (259, 3, [7])]},
    "a predictor of two values, read by its first": {"drop_tags": {317}, "extra_entries": [(317, 3, [1, 2])]},
    "an orientation whose values lie past the end of the file": {
        "extra_entries": [(274, 3, [6, 6, 6])],
        "past_the_end": {274},
    },
    "an XMP packet stored as text, which says a quarter turn": {"xmp": _XMP.format(6)},
    "an XMP packet stored as bytes, which says a half turn": {"xmp": _XMP.format(3).encode()},
    "a photometric interpretation stored as a byte": {"drop_tags": {262}, "extra_entries": [(262, 1, [1])]},
    "no photometric interpretation": {"photometric": None},
    "0 white": {"photometric": 0},
    "a color map in an image that is no palette": {"photometric": 1, "extra_entries": [(320, 3, [0] * 6)]},
}


@pytest.mark.parametrize("encoding", ["uncompressed", "LZW", "Deflate"])
@pytest.mark.parametrize("how", sorted(_TAGS_AS_THE_BROWSER_READS_THEM))
def test_a_tiff_is_read_by_its_tags_as_the_browser_reads_them(how, encoding):
    """The tags of a value TIFF give its type, its size and its layout alone: libtiff only decompresses its data."""
    stored = _counting("uint16", (5, 7))
    payload = tiff_bytes(stored, byte_order=_NATIVE, **_TAGS_AS_THE_BROWSER_READS_THEM[how], **_ENCODINGS[encoding])

    assert np.array_equal(_read(payload, "uint16"), stored)


# Compressions that no reader of value images decodes, as a file names them. JPEG gives other numbers than it was
# given, and libjpeg makes up numbers for damaged data. The strips of these files hold Deflate data.
_OTHER_COMPRESSIONS = {
    "CCITT Group 4": 4,
    "the JPEG of the first TIFFs": 6,
    "JPEG": 7,
    "LERC": 34887,
    "LZMA": 34925,
    "ZSTD": 50000,
    "WebP": 50001,
    "a number of no compression": 12345,
}


@pytest.mark.parametrize("dtype", ["uint8", "uint16", "float32"])
@pytest.mark.parametrize("name", sorted(_OTHER_COMPRESSIONS))
def test_a_tiff_of_another_compression_is_refused_with_how_to_save_it(name, dtype):
    stored = _counting(dtype)
    code = _OTHER_COMPRESSIONS[name]
    payload = tiff_bytes(stored, photometric=0, compression=code, encode=zlib.compress)
    compressed = f"the compression {code}" if name.startswith("a number") else f"{name} (compression {code})"
    refusal = f"this TIFF of {dtype} numbers, which is compressed with {compressed}: {_SAVE_ANOTHER_COMPRESSION}"

    with pytest.raises(ValueError, match=re.escape(refusal)):
        _read(payload, dtype)
    # Saved as the message says, it is read.
    for encoding in _ENCODINGS:
        assert np.array_equal(_read(tiff_bytes(stored, photometric=0, **_ENCODINGS[encoding]), dtype), stored)


@pytest.mark.parametrize("fill_order", [None, 2])
def test_a_tiff_of_the_lzw_of_the_first_tiffs_is_refused_with_how_to_save_it(fill_order):
    """libtiff reads the LZW of the TIFFs before TIFF 5.0, which starts with 0 then an odd byte; no other reader."""
    stored = _counting("uint16")
    old = bytes([0, 1]) + bytes(64)  # its bits reversed for fill order 2: the bytes 0 and 0x80
    payload = tiff_bytes(stored, compression=5, encode=lambda data: old, fill_order=fill_order)
    refusal = "holds the codes of the LZW of the TIFFs before TIFF 5.0: save it again with LZW or Deflate."

    with pytest.raises(ValueError, match=re.escape(refusal)):
        _read(payload, "uint16")


# Where a byte count says that a strip or a tile ends past the end of any file of these tests.
_PAST_ANY_FILE = 1 << 31


def _parts(layout: str, shape: tuple[int, int]) -> int:
    """The strips or the tiles that an image of ``shape`` takes in ``layout``."""
    rows, columns = shape
    if layout == "one strip":
        return 1
    if layout == "strips of 2 rows":
        return -(-rows // 2)
    return -(-rows // 16) * -(-columns // 16)


@pytest.mark.parametrize("encoding", sorted(_ENCODINGS))
@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_a_tiff_whose_byte_counts_run_past_the_end_of_the_file_is_read_with_the_bytes_that_it_holds(layout, encoding):
    """Each strip or tile holds the bytes that its byte count gives, cut at the end of the file, as every reader of
    value images cuts them: the bytes of a whole one give its numbers, whatever follows them."""
    stored = _counting("uint16")
    counts = [_PAST_ANY_FILE] * _parts(layout, stored.shape)
    payload = tiff_bytes(stored, byte_counts=counts, **_LAYOUTS[layout], **_ENCODINGS[encoding])

    assert np.array_equal(_read(payload, "uint16"), stored)


@pytest.mark.parametrize("encoding", sorted(_ENCODINGS))
def test_a_tiff_whose_strip_holds_too_few_bytes_for_its_numbers_is_refused_with_how_to_save_it(encoding):
    """Its byte count gives half of the bytes of its data: they cannot give its numbers."""
    stored = _counting("uint16")
    options = _ENCODINGS[encoding]
    data = stored.astype("<u2").tobytes()
    held = len(options["encode"](data) if options else data) // 2
    payload = tiff_bytes(stored, byte_counts=[held], **options)

    with pytest.raises(
        ValueError, match=r"^The server cannot read this TIFF of uint16 numbers, whose .*: save it again\.$"
    ):
        _read(payload, "uint16")


@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_a_tiff_stored_without_compression_and_without_byte_counts_holds_the_bytes_of_its_rows(layout):
    stored = _counting("float32")

    assert np.array_equal(_read(tiff_bytes(stored, byte_counts=False, **_LAYOUTS[layout]), "float32"), stored)


@pytest.mark.parametrize("encoding", sorted(_CODECS))
@pytest.mark.parametrize("layout", sorted(_LAYOUTS))
def test_a_compressed_tiff_without_byte_counts_is_refused_with_how_to_save_it(layout, encoding):
    """Nothing else says where the data of a compressed strip or tile ends."""
    payload = tiff_bytes(_counting("uint16"), byte_counts=False, **_LAYOUTS[layout], **_CODECS[encoding])

    with pytest.raises(ValueError, match=r"whose compressed (strips|tiles) do not say .*: save it again\.$"):
        _read(payload, "uint16")


# Predictors that libtiff does not undo on the numbers of the file, as each refusal names it.
_UNDONE_BY_NO_READER = {"3 on whole numbers": ("int32", 3), "4": ("float32", 4), "0": ("uint16", 0)}


@pytest.mark.parametrize("encoding", ["LZW", "Deflate"])
@pytest.mark.parametrize("which", sorted(_UNDONE_BY_NO_READER))
def test_a_tiff_of_a_predictor_that_libtiff_does_not_undo_is_refused_with_how_to_save_it(which, encoding):
    dtype, predictor = _UNDONE_BY_NO_READER[which]
    stored = _counting(dtype)
    payload = tiff_bytes(stored, extra_entries=[(317, 3, [predictor])], **_CODECS[encoding])
    refusal = f"stored with the predictor {predictor}, which it does not undo on them: save it without a predictor."

    with pytest.raises(ValueError, match=re.escape(refusal)):
        _read(payload, dtype)
    # Saved as the message says, it is read.
    assert np.array_equal(_read(tiff_bytes(stored, **_CODECS[encoding]), dtype), stored)


# The browser refuses a TIFF whose header it cannot read, each with what its file writes: a value TIFF, of numbers
# stored as uint16 numbers of one channel in strips of 2 rows, whose 10 offsets do not fit in their entry.
_TAGS_THAT_THE_BROWSER_CANNOT_READ = {
    "whose tag 279 lies past the end of the file": {"past_the_end": {279}},
    "whose first image names 4107 tags, more than the 4096 that libtiff reads": {
        "extra_entries": [(40000 + tag, 3, [0]) for tag in range(4097)]
    },
    "which does not give its width or its height": {"drop_tags": {256}},
}


@pytest.mark.parametrize("encoding", ["uncompressed", "Deflate"])
@pytest.mark.parametrize("why", sorted(_TAGS_THAT_THE_BROWSER_CANNOT_READ))
def test_a_value_tiff_whose_header_the_browser_cannot_read_is_refused_with_how_to_save_it(why, encoding):
    """Its other tags tell a value image, which Pillow would read as an ordinary image, or not identify: it is refused
    as soon as its header is read, whatever type the call declares, as the browser refuses it."""
    payload = tiff_bytes(
        _counting("uint16"), rows_per_strip=2, **_TAGS_THAT_THE_BROWSER_CANNOT_READ[why], **_ENCODINGS[encoding]
    )

    for declared in ["uint16", "float32", None]:
        with pytest.raises(ValueError, match=re.escape(f"this TIFF of uint16 numbers, {why}: save it again.")):
            value_images.probe_value_image(BytesIO(payload), declared)


@pytest.mark.parametrize("why", sorted(_TAGS_THAT_THE_BROWSER_CANNOT_READ))
def test_a_tiff_whose_header_the_browser_cannot_read_stays_ordinary_where_its_tags_tell_no_value_image(why):
    """An 8-bit one where the call declares no such type, and one of three channels: Pillow reads it as any."""
    written = _TAGS_THAT_THE_BROWSER_CANNOT_READ[why]
    gray = tiff_bytes(_counting("uint8"), rows_per_strip=2, **written)
    three_samples = {
        **written,
        "drop_tags": {*written.get("drop_tags", ()), 277},
        "extra_entries": [*written.get("extra_entries", []), (277, 3, [3])],
    }
    three = tiff_bytes(_counting("uint16"), rows_per_strip=2, **three_samples)

    assert value_images.probe_value_image(BytesIO(gray), None) is None
    assert value_images.probe_value_image(BytesIO(three), "uint16") is None


def _deflated(data: bytes, before: bytes = b"", after: bytes = b"", adler_32: int | None = None) -> bytes:
    """A zlib stream of ``data``: Deflate blocks ``before`` its own and ``after`` them, then its Adler-32."""
    deflate = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    blocks = deflate.compress(data) + deflate.flush(zlib.Z_SYNC_FLUSH)
    check = zlib.adler32(data) if adler_32 is None else adler_32
    return _ZLIB_HEADER + before + blocks + after + _stored(b"", final=True) + struct.pack(">I", check)


# Data of more than 1 MiB, of which libtiff reads 10 times the bytes of the numbers and 4096 more, where the browser
# reads it whole (``_LIBTIFF_LARGE_DATA``): each with whether it gives the numbers, and how it is written. A stored
# block of Deflate that holds no byte, a PackBits header that stands for nothing and the LZW code that clears the
# table give no byte of the numbers.
_MORE_THAN_1_MIB = (1 << 20) + 1
_EIGHT_CLEARS = int("100000000" * 8, 2).to_bytes(9, "big")  # 8 LZW codes of 9 bits, 256 each
_CLEARS_OF_1_MIB = _EIGHT_CLEARS * -(-_MORE_THAN_1_MIB // len(_EIGHT_CLEARS))
_DATA_THAT_LIBTIFF_READS_IN_PART = {
    "Deflate data that gives the numbers after 1 MiB of empty blocks": (
        True,
        8,
        lambda data: _deflated(data, before=_stored(b"", final=False) * (_MORE_THAN_1_MIB // 5)),
    ),
    "Deflate data whose wrong Adler-32 lies 1 MiB after the numbers": (
        False,
        8,
        lambda data: _deflated(data, after=_stored(b"", final=False) * (_MORE_THAN_1_MIB // 5), adler_32=0),
    ),
    "Deflate data whose right Adler-32 lies 1 MiB after the numbers": (
        True,
        8,
        lambda data: _deflated(data, after=_stored(b"", final=False) * (_MORE_THAN_1_MIB // 5)),
    ),
    "PackBits data that gives the numbers after 1 MiB of headers that stand for nothing": (
        True,
        32773,
        lambda data: b"\x80" * _MORE_THAN_1_MIB + packbits(data),
    ),
    "LZW data that gives the numbers after 1 MiB of clear codes": (
        True,
        5,
        lambda data: _CLEARS_OF_1_MIB + lzw(data),
    ),
    "LZW data that gives the numbers, then 1 MiB of zeros": (
        True,
        5,
        lambda data: lzw(data) + bytes(_MORE_THAN_1_MIB),
    ),
    "LZW data cut short, then 1 MiB of clear codes": (
        False,
        5,
        lambda data: lzw(data)[:-64] + _CLEARS_OF_1_MIB,
    ),
    "LZW data that does not start by clearing its table, then 1 MiB of zeros": (
        False,
        5,
        lambda data: _lzw_codes(65, 66) + bytes(_MORE_THAN_1_MIB),
    ),
    "LZW data that uses a code not yet in its table after 1 MiB of clear codes": (
        False,
        5,
        lambda data: _CLEARS_OF_1_MIB + _lzw_codes(256, 65, 300),
    ),
    "LZW data that uses a code past 257 after a clear, after 1 MiB of clear codes": (
        False,
        5,
        lambda data: _CLEARS_OF_1_MIB + _lzw_codes(256, 258),
    ),
    "PackBits data cut short after 1 MiB of headers that stand for nothing": (
        False,
        32773,
        lambda data: b"\x80" * _MORE_THAN_1_MIB + packbits(data)[:-50],
    ),
    "PackBits data of runs after 1 MiB of headers that stand for nothing": (
        True,
        32773,
        lambda data: b"\x80" * _MORE_THAN_1_MIB + _packbits_runs(data),
    ),
}


def _lzw_codes(*codes: int) -> bytes:
    """LZW codes of 9 bits each, the most significant bit first, as the LZW of TIFF writes them after a clear."""
    written = "".join(f"{code:09b}" for code in codes)
    written += "0" * (-len(written) % 8)
    return int(written, 2).to_bytes(len(written) // 8, "big")


def _packbits_runs(data: bytes) -> bytes:
    """``data`` compressed with PackBits as runs of one byte repeated, each of 2 bytes at least, else as literals."""
    written = b""
    at = 0
    while at < len(data):
        run = 1
        while at + run < len(data) and run < 128 and data[at + run] == data[at]:
            run += 1
        written += bytes([257 - run, data[at]]) if run > 1 else bytes([0, data[at]])
        at += run
    return written


@pytest.mark.parametrize(
    ("fill_order", "layout"), [(None, "one strip"), (2, "tiles of 16")], ids=["one strip", "tiles of fill order 2"]
)
@pytest.mark.parametrize("how", sorted(_DATA_THAT_LIBTIFF_READS_IN_PART))
def test_a_strip_of_which_libtiff_reads_part_of_the_data_is_read_whole_as_the_browser_reads_it(
    how, fill_order, layout
):
    readable, compression, encode = _DATA_THAT_LIBTIFF_READS_IN_PART[how]
    stored = _counting("uint16")
    if "runs" in how:
        stored[:] = np.repeat(np.arange(19, dtype=np.uint16) * 257, 23).reshape(19, 23)  # rows of one byte
    payload = tiff_bytes(stored, compression=compression, encode=encode, fill_order=fill_order, **_LAYOUTS[layout])

    if readable:
        assert np.array_equal(_read(payload, "uint16"), stored)
    else:
        with pytest.raises(ValueError, match=r"this TIFF of uint16 numbers, whose .*: save it again\.$"):
            _read(payload, "uint16")


@pytest.mark.parametrize("encoding", sorted(_CODECS))
@pytest.mark.parametrize("layout", ["strips of 2 rows", "tiles of 16"])
def test_strips_or_tiles_that_lie_apart_are_read_each_from_where_it_lies(layout, encoding):
    """Each is followed by bytes that its byte count leaves out, as a writer that aligns them writes them."""
    stored = _counting("uint16")
    options = dict(_CODECS[encoding])
    encode = options.pop("encode")
    counts: list[int] = []

    def apart(data: bytes) -> bytes:
        counts.append(len(encode(data)))
        return encode(data) + b"\xff" * 999  # what no strip or tile holds

    tiff_bytes(stored, encode=apart, **options, **_LAYOUTS[layout])  # the counts of its strips or tiles
    payload = tiff_bytes(stored, encode=apart, byte_counts=list(counts), **options, **_LAYOUTS[layout])

    assert np.array_equal(_read(payload, "uint16"), stored)


# TIFFs that do not say where their numbers lie, or say it wrong, each with what its file writes: its numbers are
# stored uncompressed.
_NOT_SAID = {
    "which does not say where its strips or its tiles lie": {"drop_tags": {273}},
    "whose tiles do not give their size": {"tile": (16, 16), "drop_tags": {322}},
    "whose strips hold -5 rows each": {"drop_tags": {278}, "extra_entries": [(278, 9, [-5])]},
    "with 5 strips, where it needs 10": {"rows_per_strip": 2, "offsets": [8] * 5},
    "whose strip 0 lies at byte -8, of 874 bytes": {"drop_tags": {273}, "extra_entries": [(273, 9, [-8])]},
    "whose tiles of 2147483648 rows of 2147483648 numbers are larger than any file": {
        "tile": (16, 16),
        "drop_tags": {322, 323},
        "extra_entries": [(322, 4, [1 << 31]), (323, 4, [1 << 31])],
    },
}


@pytest.mark.parametrize("why", sorted(_NOT_SAID))
def test_a_tiff_that_does_not_say_where_its_numbers_lie_is_refused_with_how_to_save_it(why):
    payload = tiff_bytes(_counting("uint16"), **_NOT_SAID[why])

    with pytest.raises(ValueError, match=re.escape(f"this TIFF of uint16 numbers, {why}: save it again.")):
        _read(payload, "uint16")


def test_lzw_strips_that_share_a_run_of_clear_codes_are_read_each_at_the_speed_of_its_bytes():
    """Each of 40 strips of one row says that its data is 2 MiB of codes that clear the table, then its row, which
    libtiff does not reach: the server decodes each whole, as the browser does, and skips a run of clear codes at
    once. It took 0.4 s a strip when it read them a code at a time, and takes a few milliseconds."""
    row = _counting("uint16", (1, 23))
    region = _CLEARS_OF_1_MIB * 2 + lzw(row.astype("<u2").tobytes())

    def payload(offset: int) -> bytes:
        held = [(65000, 1, list(region))]  # the file holds the region once, as the value of a tag
        return tiff_bytes(
            np.tile(row, (40, 1)),
            rows_per_strip=1,
            offsets=[offset] * 40,
            byte_counts=[len(region)] * 40,
            extra_entries=held,
            compression=5,
            encode=lambda data: b"",
        )

    shared = payload(payload(0).find(region))  # every strip says that its data is the region
    started = time.perf_counter()
    numbers = _read(shared, "uint16")

    assert time.perf_counter() - started < 4
    assert np.array_equal(numbers, np.tile(row, (40, 1)))


def test_strips_that_share_their_data_take_the_memory_of_the_file_once():
    """Each of the 400 strips of one row says that its data is the 1 MiB from the first: libtiff gets them once."""
    stored = np.tile(_counting("uint16", (1, 23)), (400, 1))  # each strip holds the numbers of the first
    padding = [(65000, 1, [0] * (1 << 20))]  # the file holds the 1 MiB that each says
    payload = tiff_bytes(
        stored,
        rows_per_strip=1,
        offsets=[8] * 400,
        byte_counts=[1 << 20] * 400,
        extra_entries=padding,
        **_CODECS["Deflate"],
    )

    tracemalloc.start()
    try:
        numbers = _read(payload, "uint16")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert np.array_equal(numbers, stored)
    assert peak < 8 << 20, peak  # not 400 copies of 1 MiB


@pytest.mark.parametrize("encoding", sorted(_ENCODINGS))
def test_no_global_of_pillow_decides_what_the_server_reads_of_a_tiff_or_changes(monkeypatch, encoding):
    """Pillow's decompression-bomb check would refuse the image; ``LOAD_TRUNCATED_IMAGES`` would let damaged data
    through: neither decides anything, and neither changes."""
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 16)  # Pillow refuses an image of more than 32 pixels
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", True)
    stored = _counting("float64")  # 437 pixels
    options = _ENCODINGS[encoding]
    data = stored.astype("<f8").tobytes()
    held = len(options["encode"](data) if options else data) // 2

    assert np.array_equal(_read(tiff_bytes(stored, **options), "float64"), stored)
    with pytest.raises(ValueError, match=r"save it again\.$"):
        _read(tiff_bytes(stored, byte_counts=[held], **options), "float64")
    assert Image.MAX_IMAGE_PIXELS == 16 and ImageFile.LOAD_TRUNCATED_IMAGES is True


@pytest.mark.parametrize("dtype", ["uint8", "uint16", "int16", "int32", "float32"])
def test_an_uncompressed_tiff_is_read_without_pillow(monkeypatch, dtype):
    """The server reads an uncompressed TIFF itself, so that no library changes its numbers or their order."""
    stored = _counting(dtype)
    # Turned by its orientation, and where 0 is white for the type that Pillow would invert.
    payload = tiff_bytes(stored, photometric=0 if dtype == "uint8" else 1, orientation=8)
    monkeypatch.setitem(sys.modules, "PIL", None)  # ``import PIL`` fails

    assert np.array_equal(_read(payload, dtype), stored)


# --- The numbers of a PNG, as its image data stores them (DATA-64) ------


# Of an odd size: interlaced, its 26 rows lie in the seven passes of Adam7, some of them of fewer than 8 columns.
_PNG_SHAPE = (13, 11)
# The rows of the passes that the image data of a short PNG gives: interlaced, it stops inside the fourth pass.
_PNG_GIVEN = 9
_INTERLACED = pytest.mark.parametrize("interlaced", [False, True], ids=["not interlaced", "interlaced"])
_PNG_TYPES = pytest.mark.parametrize("dtype", ["uint8", "uint16"])
_DAMAGED_PNG = "this PNG of {} numbers, which is damaged: save it again."


@pytest.fixture(params=[1, 5, value_images._PNG_INFLATE_PIECE], ids=["pieces of 1 byte", "of 5 bytes", "of 1 MiB"])
def inflate_piece(request, monkeypatch):
    """The bytes that the check of the image data of a PNG inflates at a time: the answer is the same for each."""
    monkeypatch.setattr(value_images, "_PNG_INFLATE_PIECE", request.param)


def _stops_after(dtype: str, given: int, rows: int, interlaced: bool) -> str:
    """The refusal of a PNG whose image data gives ``given`` of its ``rows`` whole."""
    if interlaced:
        stops = f"interlaced PNG of {dtype} numbers, whose data stops after {given} of the {rows} rows of its passes"
    else:
        stops = f"PNG of {dtype} numbers, whose data stops after {given} of its {rows} rows"
    return f"this {stops}: save it again."


def _deflated_in_two(first: bytes, second: bytes) -> tuple[bytes, bytes]:
    """A zlib stream of ``first`` then ``second``, in two parts: the first gives all of ``first``, and needs more."""
    deflate = zlib.compressobj()
    return deflate.compress(first) + deflate.flush(zlib.Z_SYNC_FLUSH), deflate.compress(second) + deflate.flush()


def _stored(data: bytes, *, final: bool) -> bytes:
    """A stored block of Deflate: whether it is the last, the length of ``data`` and its complement, ``data``."""
    return bytes([int(final)]) + struct.pack("<HH", len(data), len(data) ^ 0xFFFF) + data


# The header of a zlib stream: Deflate with a window of 32 KiB, no preset dictionary, its check.
_ZLIB_HEADER = b"\x78\x01"
# A last block of Deflate of type 3, which Deflate does not have: zlib breaks on it.
_NO_BLOCK_TYPE = b"\x07"
# A stored block that is not the last and holds no byte: what a sync flush writes.
_EMPTY_STORED = _stored(b"", final=False)


# How the image data of a short PNG stops. Pillow gives the rows after a stream that ends after a row in one IDAT chunk
# as 0, raises its own error where the data stops otherwise, and reads on into a DDAT chunk, where the PNG
# specification and the browser end the image data.
_STOPS = (
    "the stream ends after a row",
    "the stream ends after a row, in IDAT chunks of 1 byte",
    "the stream ends inside a row",
    "the data runs out after a row",
    "the file ends inside its IDAT chunk",
    "the data goes on in a DDAT chunk",
)


def _short_png(how: str, stored: np.ndarray, interlaced: bool) -> bytes:
    """A PNG of ``stored`` whose image data gives the first ``_PNG_GIVEN`` rows of its passes, and stops as ``how``."""
    rows = png_rows(stored, interlaced=interlaced)
    given, rest = b"".join(rows[:_PNG_GIVEN]), b"".join(rows[_PNG_GIVEN:])
    head, tail = _deflated_in_two(given, rest)
    written = {
        "the stream ends after a row": {"stream": zlib.compress(given)},
        "the stream ends after a row, in IDAT chunks of 1 byte": {"stream": zlib.compress(given), "idat_size": 1},
        "the stream ends inside a row": {"stream": zlib.compress(given + rest[:2])},
        "the data runs out after a row": {"stream": head},
        "the file ends inside its IDAT chunk": {"stream": head + tail},
        "the data goes on in a DDAT chunk": {"stream": head, "after": png_chunk(b"DDAT", tail)},
    }[how]
    payload = chunked_png_bytes(stored, interlaced=interlaced, **written)
    if how == "the file ends inside its IDAT chunk":
        return payload[: payload.index(b"IDAT") + len(b"IDAT") + len(head)]
    return payload


@_INTERLACED
@_PNG_TYPES
def test_a_png_whose_header_says_a_row_more_than_its_data_gives_is_refused(dtype, interlaced):
    """Pillow gives the row that the file does not store as 0, where the browser refuses the file.

    Interlaced, the rows of an odd height are those of the next height but the last one of the seventh pass.
    """
    stored = _counting(dtype, _PNG_SHAPE)
    rows = len(png_rows(stored, interlaced=interlaced))
    payload = chunked_png_bytes(stored, interlaced=interlaced, height=_PNG_SHAPE[0] + 1)

    with pytest.raises(ValueError, match=re.escape(_stops_after(dtype, rows, rows + 1, interlaced))):
        _read(payload, dtype)
    # Saved again, whole, it is read.
    assert np.array_equal(_read(chunked_png_bytes(stored, interlaced=interlaced), dtype), stored)


@pytest.mark.parametrize("how", _STOPS)
@_INTERLACED
@_PNG_TYPES
def test_a_png_whose_image_data_stops_before_its_rows_is_refused_however_it_stops(
    dtype, interlaced, how, inflate_piece
):
    stored = _counting(dtype, _PNG_SHAPE)
    rows = len(png_rows(stored, interlaced=interlaced))

    with pytest.raises(ValueError, match=re.escape(_stops_after(dtype, _PNG_GIVEN, rows, interlaced))):
        _read(_short_png(how, stored, interlaced), dtype)


@_PNG_TYPES
def test_an_animated_png_whose_image_data_lies_in_an_fdat_chunk_alone_is_refused(dtype):
    """Pillow reads the frame of an fdAT chunk where the file has no IDAT one, which the browser does not."""
    stored = _counting(dtype, _PNG_SHAPE)
    rows, columns = _PNG_SHAPE
    animation = png_chunk(b"acTL", struct.pack(">II", 1, 0))  # one frame, played without end
    # The frame: its sequence number, its size, where it lies, its delay, how it is disposed of and blended.
    frame = png_chunk(b"fcTL", struct.pack(">IIIIIHHBB", 0, columns, rows, 0, 0, 1, 1, 0, 0))
    frame += png_chunk(b"fdAT", struct.pack(">I", 1) + zlib.compress(b"".join(png_rows(stored))))
    payload = chunked_png_bytes(stored, before=animation + frame, stream=b"")  # no IDAT chunk
    with Image.open(BytesIO(payload)) as image:
        assert np.array_equal(np.asarray(image), stored)

    with pytest.raises(ValueError, match=re.escape(_stops_after(dtype, 0, rows, interlaced=False))):
        _read(payload, dtype)


@_INTERLACED
def test_pillow_still_gives_0_for_the_rows_that_a_png_does_not_store(interlaced):
    """Why the server counts the rows of a PNG: once Pillow refuses such a file itself, this test changes."""
    stored = _counting("uint16", _PNG_SHAPE)

    with Image.open(BytesIO(_short_png("the stream ends after a row", stored, interlaced))) as image:
        numbers = np.asarray(image)

    missing = numbers != stored
    assert missing.any() and not numbers[missing].any()


# --- The Adler-32 and the data after the rows, as zlib reads a whole stream given to it in one call ------


def _deflate_and_adler_32(stored: np.ndarray, interlaced: bool) -> tuple[bytes, bytes]:
    """The zlib stream of the rows of a PNG of ``stored``, as two parts: its header and Deflate data, its Adler-32."""
    stream = zlib.compress(b"".join(png_rows(stored, interlaced=interlaced)))
    return stream[:-4], stream[-4:]


# Where the 4 bytes of the Adler-32 lie among the IDAT chunks of a PNG, as the data of each IDAT chunk, given the zlib
# header and the Deflate data, then the Adler-32. Pillow checks it only where it lies in the read that completes the
# rows, which ends at the end of an IDAT chunk; zlib, given the whole stream, checks it wherever it lies.
_ADLER_32_PLACES = {
    "in the IDAT chunk of the data": lambda data, adler: [data + adler],
    "in an IDAT chunk of its own": lambda data, adler: [data, adler],
    "split 1 and 3 over two IDAT chunks": lambda data, adler: [data + adler[:1], adler[1:]],
    "split 2 and 2 over two IDAT chunks": lambda data, adler: [data + adler[:2], adler[2:]],
    "split 3 and 1 over two IDAT chunks": lambda data, adler: [data + adler[:3], adler[3:]],
    "after an empty IDAT chunk": lambda data, adler: [data, b"", adler],
    "with the end of the data, in an IDAT chunk of their own": lambda data, adler: [data[:-2], data[-2:] + adler],
    "a byte in each IDAT chunk": lambda data, adler: [data, *(adler[at : at + 1] for at in range(4))],
}


@pytest.mark.parametrize("place", _ADLER_32_PLACES)
@_INTERLACED
@_PNG_TYPES
def test_a_png_whose_adler_32_is_wrong_is_refused_wherever_it_lies(dtype, interlaced, place, inflate_piece):
    """zlib reads on past the rows to the Adler-32 and checks it, as the browser does: the server checks it itself."""
    stored = _counting(dtype, _PNG_SHAPE)
    data, adler = _deflate_and_adler_32(stored, interlaced)
    wrong = bytes(byte ^ 0xFF for byte in adler)
    payload = chunked_png_bytes(stored, interlaced=interlaced, idat=_ADLER_32_PLACES[place](data, wrong))

    with pytest.raises(ValueError, match=re.escape(_DAMAGED_PNG.format(dtype))) as refused:
        _read(payload, dtype)
    assert isinstance(refused.value.__cause__, zlib.error)
    # With its right Adler-32, the same chunks are read.
    whole = chunked_png_bytes(stored, interlaced=interlaced, idat=_ADLER_32_PLACES[place](data, adler))
    assert np.array_equal(_read(whole, dtype), stored)


@pytest.mark.parametrize("kept", [0, 1, 2, 3], ids=["no byte", "1 byte", "2 bytes", "3 bytes"])
@pytest.mark.parametrize("place", ["in the IDAT chunk of the data", "in an IDAT chunk of its own", "the file ends"])
@_INTERLACED
@_PNG_TYPES
def test_a_png_whose_adler_32_is_cut_short_is_read(dtype, interlaced, place, kept, inflate_piece):
    """zlib takes a stream that ends before its Adler-32 or inside it, once it has given the rows."""
    stored = _counting(dtype, _PNG_SHAPE)
    data, adler = _deflate_and_adler_32(stored, interlaced)
    if place == "the file ends":  # inside its one IDAT chunk, which holds the whole stream: no CRC, no IEND chunk
        payload = chunked_png_bytes(stored, interlaced=interlaced, idat=[data + adler])
        payload = payload[: payload.index(b"IDAT") + len(b"IDAT") + len(data) + kept]
    else:
        idat = [data + adler[:kept]] if place == "in the IDAT chunk of the data" else [data, adler[:kept]]
        payload = chunked_png_bytes(stored, interlaced=interlaced, idat=idat)

    assert np.array_equal(_read(payload, dtype), stored)


@pytest.mark.parametrize(
    "after", [b"\x12\x34\x56", zlib.compress(b"\0" * 40), b"\0\0\0\0"], ids=["bytes", "a second stream", "an Adler-32"]
)
@pytest.mark.parametrize("own", [False, True], ids=["in the IDAT chunk of the data", "in an IDAT chunk of their own"])
@_PNG_TYPES
def test_a_png_whose_right_adler_32_has_bytes_after_it_is_read(dtype, own, after, inflate_piece):
    """zlib ends the stream at its Adler-32: what comes after it is not read, a wrong Adler-32 of its own included."""
    stored = _counting(dtype, _PNG_SHAPE)
    stream = b"".join(_deflate_and_adler_32(stored, interlaced=False))

    payload = chunked_png_bytes(stored, idat=[stream, after] if own else [stream + after])

    assert np.array_equal(_read(payload, dtype), stored)


# Image data that gives every byte that the rows need, then breaks: zlib reads on past them through the end of the
# Deflate blocks, and breaks on data there that does not decode. Each is a stored block of all the rows, not the last.
_BREAKS_AFTER_THE_ROWS = {
    "a block of a type that Deflate does not have": lambda rows: [_ZLIB_HEADER + rows + _NO_BLOCK_TYPE],
    "that block, in an IDAT chunk of its own": lambda rows: [_ZLIB_HEADER + rows, _NO_BLOCK_TYPE],
    "a stored block whose lengths do not match": lambda rows: [_ZLIB_HEADER + rows + b"\x01\x05\x00\x00\x00"],
    "that block, after an empty one, in IDAT chunks of their own": lambda rows: [
        _ZLIB_HEADER + rows,
        _EMPTY_STORED,
        b"\x01\x05\x00\x00\x00",
    ],
}


@pytest.mark.parametrize("how", _BREAKS_AFTER_THE_ROWS)
@_INTERLACED
@_PNG_TYPES
def test_a_png_whose_data_breaks_after_its_rows_is_refused(dtype, interlaced, how, inflate_piece):
    stored = _counting(dtype, _PNG_SHAPE)
    rows = _stored(b"".join(png_rows(stored, interlaced=interlaced)), final=False)
    payload = chunked_png_bytes(stored, interlaced=interlaced, idat=_BREAKS_AFTER_THE_ROWS[how](rows))

    with pytest.raises(ValueError, match=re.escape(_DAMAGED_PNG.format(dtype))) as refused:
        _read(payload, dtype)
    assert isinstance(refused.value.__cause__, zlib.error)


@_INTERLACED
@_PNG_TYPES
def test_a_png_whose_data_breaks_at_the_last_byte_of_its_rows_is_refused(dtype, interlaced, inflate_piece):
    """The last byte lies in a stored block whose lengths do not match: zlib breaks before it gives it."""
    stored = _counting(dtype, _PNG_SHAPE)
    data = b"".join(png_rows(stored, interlaced=interlaced))
    broken = bytes([1]) + struct.pack("<HH", 1, 1) + data[-1:]  # its complement is not that of its length
    idat = [_ZLIB_HEADER + _stored(data[:-1], final=False) + broken]
    payload = chunked_png_bytes(stored, interlaced=interlaced, idat=idat)

    with pytest.raises(ValueError, match=re.escape(_DAMAGED_PNG.format(dtype))) as refused:
        _read(payload, dtype)
    assert isinstance(refused.value.__cause__, zlib.error)


# Image data that gives more bytes than the rows need: zlib stops at the first byte past them, and reads nothing after.
_MORE_THAN_THE_ROWS = {
    "then a wrong Adler-32": lambda rows, more: [zlib.compress(rows + more)[:-4] + b"\0\0\0\0"],
    "then a wrong Adler-32, in an IDAT chunk of its own": lambda rows, more: [
        zlib.compress(rows + more)[:-4],
        b"\0\0\0\0",
    ],
    "by one byte, then a block of a type that Deflate does not have": lambda rows, more: [
        _ZLIB_HEADER + _stored(rows + more[:1], final=False) + _NO_BLOCK_TYPE
    ],
}


@pytest.mark.parametrize("how", _MORE_THAN_THE_ROWS)
@_INTERLACED
@_PNG_TYPES
def test_a_png_whose_data_gives_more_bytes_than_its_rows_is_read_whatever_follows_them(
    dtype, interlaced, how, inflate_piece
):
    stored = _counting(dtype, _PNG_SHAPE)
    rows = png_rows(stored, interlaced=interlaced)
    payload = chunked_png_bytes(stored, interlaced=interlaced, idat=_MORE_THAN_THE_ROWS[how](b"".join(rows), rows[-1]))

    assert np.array_equal(_read(payload, dtype), stored)


def test_data_that_inflates_far_past_the_rows_is_inflated_no_further_than_them():
    """zlib stops at the first byte past the rows: 64 MiB of bytes after them cost no memory."""
    stored = _counting("uint16", _PNG_SHAPE)
    deflate = zlib.compressobj()
    stream = deflate.compress(b"".join(png_rows(stored)) + bytes(64 << 20)) + deflate.flush()
    payload = chunked_png_bytes(stored, stream=stream)

    tracemalloc.start()
    try:
        numbers = _read(payload, "uint16")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert np.array_equal(numbers, stored)
    assert peak < 8 * len(payload) + (1 << 20)


@pytest.mark.parametrize("chunk", ["IHDR", "IDAT"])
def test_a_chunk_that_says_a_length_past_the_end_of_the_file_costs_no_memory(tmp_path, chunk):
    """A file object takes the memory of what a read asks for before it reads: the server asks for what the file holds.

    The file ends inside the chunk, which says a length of almost 2 GiB. Its IDAT chunk gives the rows whole and is
    read, as the browser reads it; its IHDR chunk is not one of 13 bytes, and the PNG is refused, as libpng refuses
    it. Pillow, which skips what is left of an IDAT chunk by reading it, decodes the PNG that the server rebuilds,
    whose IDAT chunk says the length of its data.
    """
    stored = _counting("uint16", _PNG_SHAPE)
    stream = zlib.compress(b"".join(png_rows(stored)))
    payload = chunked_png_bytes(stored, stream=stream)
    at = payload.index(chunk.encode()) - 4  # its length, before its type
    path = tmp_path / "depth.png"
    path.write_bytes(payload[:at] + struct.pack(">I", (1 << 31) - 1) + payload[at + 4 : -12 - 4])  # no CRC, no IEND

    tracemalloc.start()
    try:
        with path.open("rb") as file:
            header = value_images.probe_value_image(file, "uint16")
            if chunk == "IDAT":
                assert np.array_equal(value_images.read_numbers(file, header), stored)
            else:
                with pytest.raises(ValueError, match=re.escape("whose IHDR chunk holds 2147483647 bytes, where it")):
                    value_images.read_numbers(file, header)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert peak < 8 << 20


def _reaching_far_back(dtype: str, window_info: int) -> tuple[np.ndarray, bytes]:
    """Numbers whose rows each repeat the one before, and their zlib stream, whose header gives a window too small.

    The window of a zlib header is 2 to the power of ``window_info + 8`` bytes, 256 bytes for 0 and 512 bytes for 1:
    smaller than the distance from a row to the one before, which the data reaches.
    """
    # A row of more than twice 512 bytes, its filter byte included: a repeat reaches back past a window of 512 bytes,
    # whatever the call that inflates it gave before it.
    columns = 601 if dtype == "uint16" else 1201
    row = np.random.default_rng(218).integers(1, 200, size=(1, columns), dtype=dtype)
    stored = np.repeat(row, 7, axis=0)
    stream = zlib.compress(b"".join(png_rows(stored)))
    method = (window_info << 4) | (stream[0] & 0x0F)
    flags = stream[1] & 0xE0
    flags |= (31 - ((method << 8 | flags) % 31)) % 31  # the check of the header
    return stored, bytes([method, flags]) + stream[2:]


@pytest.mark.parametrize("idat_size", [64, None], ids=["IDAT chunks of 64 bytes", "one IDAT chunk"])
@pytest.mark.parametrize("window_info", [0, 1], ids=["window of 256 bytes", "window of 512 bytes"])
@_PNG_TYPES
def test_a_png_whose_zlib_header_gives_a_smaller_window_than_its_data_reaches_is_read(
    dtype, window_info, idat_size, inflate_piece
):
    """zlib inflates with its default window of 32 KiB, as Pillow and the browser do, whatever the header says."""
    stored, stream = _reaching_far_back(dtype, window_info)
    # Inflated with the window of its header, it breaks once it is inflated in more than one call: zlib reaches back
    # into the output of the call, and into its window only for what came before.
    inflater = zlib.decompressobj(window_info + 8)
    with pytest.raises(zlib.error, match="too far back"):
        for at in range(0, len(stream), 64):
            inflater.decompress(stream[at : at + 64])

    payload = chunked_png_bytes(stored, stream=stream, idat_size=idat_size)

    assert np.array_equal(_read(payload, dtype), stored)


@pytest.mark.parametrize("place", ["in an IDAT chunk of its own", "split 2 and 2 over two IDAT chunks"])
def test_pillow_still_checks_an_adler_32_only_in_the_read_that_completes_the_rows(place):
    """Why the server checks the image data of a PNG itself: once Pillow checks it there too, this test changes."""
    stored = _counting("uint16", _PNG_SHAPE)
    data, adler = _deflate_and_adler_32(stored, interlaced=False)
    wrong = bytes(byte ^ 0xFF for byte in adler)

    with Image.open(BytesIO(chunked_png_bytes(stored, idat=_ADLER_32_PLACES[place](data, wrong)))) as image:
        assert np.array_equal(np.asarray(image), stored)


# --- The chunks that hold no numbers, and the IHDR chunk ------


# A text inflated to 2 MiB, past the 1 MiB that Pillow inflates of a text or an ICC chunk (``MAX_TEXT_CHUNK``).
_TEXT_PAST_1_MIB = zlib.compress(b"x" * (2 << 20), 9)
# Chunks that hold no numbers and that Pillow refuses, each as it comes before or after the image data.
_CHUNKS_THAT_PILLOW_REFUSES = {
    "a zTXt chunk that inflates past 1 MiB, before the image data": {
        "before": png_chunk(b"zTXt", b"Comment\0\0" + _TEXT_PAST_1_MIB)
    },
    "a zTXt chunk that inflates past 1 MiB, after the image data": {
        "after": png_chunk(b"zTXt", b"Comment\0\0" + _TEXT_PAST_1_MIB)
    },
    "a compressed iTXt chunk that inflates past 1 MiB": {
        "before": png_chunk(b"iTXt", b"Comment\0\1\0\0\0" + _TEXT_PAST_1_MIB)
    },
    "an iCCP chunk that inflates past 1 MiB": {"before": png_chunk(b"iCCP", b"profile\0\0" + _TEXT_PAST_1_MIB)},
    "a pHYs chunk too short, before the image data": {"before": png_chunk(b"pHYs", b"\0\1")},
    "a tEXt chunk whose CRC is wrong, before the image data": {
        "before": png_chunk(b"tEXt", b"Comment\0text")[:-4] + b"\0\0\0\0"
    },
    "a gAMA chunk too short, after the image data": {"after": png_chunk(b"gAMA", b"\0\1")},
    "an iCCP chunk that ends after its name, after the image data": {"after": png_chunk(b"iCCP", b"name\0")},
    "an fdAT chunk out of sequence, after the image data": {"after": png_chunk(b"fdAT", struct.pack(">I", 7))},
    "an fdAT chunk too short, after the image data": {"after": png_chunk(b"fdAT", b"\0\1")},
}


@pytest.mark.parametrize("chunk", _CHUNKS_THAT_PILLOW_REFUSES)
@_PNG_TYPES
def test_a_png_whose_other_chunks_pillow_refuses_is_read_with_its_numbers(dtype, chunk):
    """The numbers are those of the IHDR chunk and of the IDAT chunks, whatever the others hold, as for the browser."""
    stored = _counting(dtype, _PNG_SHAPE)

    assert np.array_equal(_read(chunked_png_bytes(stored, **_CHUNKS_THAT_PILLOW_REFUSES[chunk]), dtype), stored)


@pytest.mark.parametrize("chunk", _CHUNKS_THAT_PILLOW_REFUSES)
def test_pillow_still_refuses_the_chunks_that_the_server_does_not_hand_it(chunk):
    """Why the server hands Pillow the IHDR chunk and the image data alone: once Pillow reads these, this changes."""
    payload = chunked_png_bytes(_counting("uint16", _PNG_SHAPE), **_CHUNKS_THAT_PILLOW_REFUSES[chunk])

    with pytest.raises((OSError, SyntaxError, ValueError, struct.error, IndexError)):
        with Image.open(BytesIO(payload)) as image:
            image.load()


# A second IHDR chunk, before the image data, as it differs from the first. Pillow decodes the image of the last.
_SECOND_HEADERS = {
    "of the other depth": lambda stored: png_header(stored.astype("uint8" if stored.itemsize == 2 else "uint16")),
    "of another size": lambda stored: png_header(stored[1:, 2:]),
    "interlaced": lambda stored: png_header(stored, interlaced=True),
}


@pytest.mark.parametrize("second", _SECOND_HEADERS)
@_PNG_TYPES
def test_a_png_of_two_ihdr_chunks_gives_the_numbers_of_the_first(dtype, second):
    """The type and the size come from the first IHDR chunk, as the server probes it and the browser reads it."""
    stored = _counting(dtype, _PNG_SHAPE)
    payload = chunked_png_bytes(stored, before=png_chunk(b"IHDR", _SECOND_HEADERS[second](stored)))

    assert np.array_equal(_read(payload, dtype), stored)


# PNGs whose image data is damaged, and the error that finds what is wrong in each: zlib, which checks the image data
# before Pillow decodes it, or the server, which checks the filter of each row, as Pillow and the browser check it.
_DAMAGED = {
    "a wrong Adler-32": zlib.error,
    "a deflate block of no type": zlib.error,
    "a row of a filter that PNG does not have": None,
}


def _damaged_png(how: str, stored: np.ndarray, interlaced: bool) -> bytes:
    """A PNG of ``stored`` whose image data gives all its rows, damaged as ``how`` says."""
    rows = png_rows(stored, interlaced=interlaced)
    stream = zlib.compress(b"".join(rows))
    written = {
        "a wrong Adler-32": {"stream": stream[:-4] + bytes(byte ^ 0xFF for byte in stream[-4:])},
        "a deflate block of no type": {"stream": _ZLIB_HEADER + _NO_BLOCK_TYPE + bytes(8)},
        "a row of a filter that PNG does not have": {"stream": zlib.compress(b"\x05" + b"".join(rows)[1:])},
    }[how]
    return chunked_png_bytes(stored, interlaced=interlaced, **written)


@pytest.mark.parametrize("how", _DAMAGED)
@_INTERLACED
@_PNG_TYPES
def test_a_damaged_png_is_refused_with_how_to_save_it(dtype, interlaced, how):
    """A ``ValueError`` raised from the error that finds what is wrong, as ``read_numbers`` says, which says to save it
    again."""
    with pytest.raises(ValueError, match=re.escape(_DAMAGED_PNG.format(dtype))) as refused:
        _read(_damaged_png(how, _counting(dtype, _PNG_SHAPE), interlaced), dtype)
    cause = _DAMAGED[how]
    assert refused.value.__cause__ is None if cause is None else isinstance(refused.value.__cause__, cause)


# IHDR chunks that libpng refuses, and so does every reader of value images, each as what is wrong in it, then what the
# refusal says of it. Pillow reads a longer chunk and checks no compression method, nor the CRC of the IHDR chunk where
# it is the last before the image data.
_IHDR_THAT_LIBPNG_REFUSES = {
    "a wrong CRC": "has a CRC that is not that of its bytes, which are damaged",
    "the compression method 1": "says the compression method 1, which PNG does not have",
    "the filter method 1": "says the filter method 1, which PNG does not have",
    "the interlace method 2": "says the interlace method 2, which PNG does not have",
    "14 bytes": "holds 14 bytes, where it must hold 13",
    "the end of the file inside its CRC": "is cut short by the end of the file",
}


def _png_of_ihdr(how: str, stored: np.ndarray) -> bytes:
    """A PNG of ``stored`` whose IHDR chunk is as ``how`` says."""
    rows, columns = stored.shape
    depth = stored.dtype.itemsize * 8
    compression, filtering, interlace = {"the compression method 1": (1, 0, 0), "the filter method 1": (0, 1, 0)}.get(
        how, (0, 0, 2 if how == "the interlace method 2" else 0)
    )
    fields = struct.pack(">IIBBBBB", columns, rows, depth, 0, compression, filtering, interlace)
    header = png_chunk(b"IHDR", fields + (b"\0" if how == "14 bytes" else b""))
    if how == "a wrong CRC":
        header = header[:-4] + bytes(byte ^ 0xFF for byte in header[-4:])
    payload = chunked_png_bytes(stored)
    whole = payload[:8] + header + payload[8 + 8 + 13 + 4 :]  # in place of the IHDR chunk, after the signature
    return whole[: 8 + 8 + 13 + 2] if how == "the end of the file inside its CRC" else whole


@pytest.mark.parametrize("how", sorted(_IHDR_THAT_LIBPNG_REFUSES))
@_PNG_TYPES
def test_a_png_whose_ihdr_chunk_libpng_refuses_is_refused_with_how_to_save_it(dtype, how):
    stored = _counting(dtype, _PNG_SHAPE)
    refusal = f"this PNG of {dtype} numbers, whose IHDR chunk {_IHDR_THAT_LIBPNG_REFUSES[how]}: save it again."

    with pytest.raises(ValueError, match=re.escape(refusal)):
        _read(_png_of_ihdr(how, stored), dtype)
    # Saved again, it is read.
    assert np.array_equal(_read(chunked_png_bytes(stored), dtype), stored)


def test_no_global_of_pillow_decides_what_the_server_reads_of_a_png_or_changes(monkeypatch):
    """Pillow's decompression-bomb check would refuse the image; ``LOAD_TRUNCATED_IMAGES`` would let rows that the data
    does not give through, as 0: neither decides anything, and neither changes."""
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 16)  # Pillow refuses an image of more than 32 pixels
    monkeypatch.setattr(ImageFile, "LOAD_TRUNCATED_IMAGES", True)
    stored = _counting("uint16", _PNG_SHAPE)  # 143 pixels
    rows = b"".join(png_rows(stored))

    assert np.array_equal(_read(chunked_png_bytes(stored), "uint16"), stored)
    with pytest.raises(ValueError, match=re.escape(_stops_after("uint16", 12, 13, False))):
        _read(chunked_png_bytes(stored, stream=zlib.compress(rows[: -len(rows) // 13])), "uint16")
    assert Image.MAX_IMAGE_PIXELS == 16 and ImageFile.LOAD_TRUNCATED_IMAGES is True


# Whole PNGs, which the server reads with their numbers, as Pillow and the browser do, each as what changes in it.
_WHOLE = (
    "in one IDAT chunk",
    "in IDAT chunks of 1 byte",
    "without the Adler-32 of its stream",
    "with rows after those of its header",
    "with a DDAT chunk after its image data",
    "whose last rows hold 0 alone",
)


@pytest.mark.parametrize("how", _WHOLE)
@_INTERLACED
@_PNG_TYPES
def test_a_whole_png_is_read_with_its_numbers(dtype, interlaced, how):
    """Its image data is checked whatever its last rows hold, and ends where a DDAT chunk follows it."""
    stored = _counting(dtype, _PNG_SHAPE)
    if how == "whose last rows hold 0 alone":  # the last one of the image, and the last one of the seventh pass
        stored[-2:] = 0
    rows = png_rows(stored, interlaced=interlaced)
    data = b"".join(rows)
    written = {
        "in one IDAT chunk": {},
        "in IDAT chunks of 1 byte": {"idat_size": 1},
        "without the Adler-32 of its stream": {"stream": zlib.compress(data)[:-4]},
        "with rows after those of its header": {"stream": zlib.compress(data + rows[-1] + rows[-1])},
        "with a DDAT chunk after its image data": {"after": png_chunk(b"DDAT", b"\0")},
        "whose last rows hold 0 alone": {},
    }[how]

    assert np.array_equal(_read(chunked_png_bytes(stored, interlaced=interlaced, **written), dtype), stored)
