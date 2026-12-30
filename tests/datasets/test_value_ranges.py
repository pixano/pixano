# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The automatic range of a value image (DATA-60), the pixels that hold a value, and the gray pictures that
Pixano paints of a value image on its range (DATA-61, DATA-63, DATA-64), their numbers exact (DATA-66)."""

import json
from pathlib import Path

import numpy as np
import PIL.Image
import pytest

from pixano.datasets import value_ranges
from pixano.datasets.pixel_values import MAX_EXACT_JSON_INTEGER, PixelValueSpec
from pixano.datasets.value_images import ImageFileError, decode
from pixano.datasets.value_ranges import (
    applicable_pixel_values,
    automatic_range,
    effective_range,
    gray_picture,
    gray_picture_of,
    gray_pixels,
    holds_value,
    paint_gray,
)
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL, IMAGE_PNG_ASSET_URL
from tests.datasets._value_image_files import (
    BYTE_ORDERS,
    PIXEL_TYPES,
    peak_allocation,
    pixels_of,
    save_npy,
    write_tiff,
)


ASSETS = Path(__file__).parents[1] / "assets"
DEPTH_IMAGES = ASSETS / "depth_images"
#: TIFFs where 0 is white that libtiff wrote (tests/assets/value_images/tiff/README.md).
WHITE_TIFFS = ASSETS / "value_images" / "tiff"
#: The cases of DATA-60, which the browser and the model server test against too.
TABLE = json.loads((ASSETS / "value_images" / "automatic_ranges.json").read_text(encoding="utf-8"))
#: The cases of DATA-61, shared with the model server, which paints the same grays (INF-38).
GRAY_TABLE = json.loads((ASSETS / "value_images" / "gray_levels.json").read_text(encoding="utf-8"))
#: How the tables write the numbers that JSON has no number for.
NOT_FINITE = ("NaN", "Infinity", "-Infinity")

# 000934.png holds the uint16 numbers 1 to 6, in 2 rows of 3. Of 6 values, the nearest ranks of the 1st
# and the 99th percentiles are 1 and 6: the automatic range goes from 1 to 6, 51 grays apart.
SMALL_DEPTH = DEPTH_IMAGES / "000934.png"
SMALL_DEPTH_GRAYS = [[0, 51, 102], [153, 204, 255]]


def _number(value: int | float | str, dtype: str) -> int | float:
    """A number of the table, as an image of `dtype` holds it: a whole number may be a string of its digits."""
    return float(value) if np.dtype(dtype).kind == "f" else int(value)


def _pixels(case: dict) -> np.ndarray:
    return np.array([[_number(value, case["dtype"]) for value in row] for row in case["pixels"]], dtype=case["dtype"])


def _declared(case: dict) -> PixelValueSpec | None:
    return None if case["pixel_values"] is None else PixelValueSpec.model_validate(case["pixel_values"])


def _range(case: dict) -> tuple[int | float, int | float]:
    low, high = (_number(value, case["dtype"]) for value in case["range"])
    return low, high


def _grays(picture: PIL.Image.Image | None) -> list[list[int]]:
    assert picture is not None and picture.mode == "L"
    return np.asarray(picture).tolist()


def _check_numbers_as_data_66_writes_them(case: dict) -> None:
    """Check that a case of a table writes its numbers as DATA-66 does, and its pixel values as a spec gives them."""
    whole = np.dtype(case["dtype"]).kind in "iu"
    for value in [value for row in case["pixels"] for value in row] + case["range"]:
        if whole and isinstance(value, str):
            assert value.lstrip("-").isdigit() and abs(int(value)) > MAX_EXACT_JSON_INTEGER, (case, value)
        elif whole:
            assert type(value) is int and abs(value) <= MAX_EXACT_JSON_INTEGER, (case, value)
        else:
            assert value in NOT_FINITE or type(value) in (int, float), (case, value)
    if case["pixel_values"] is not None:
        # As the dataset.yaml of an export declares them (IO-40).
        assert PixelValueSpec.model_validate(case["pixel_values"]).to_declaration() == case["pixel_values"]


class TestTheTableOfAutomaticRanges:
    """Each case of tests/assets/value_images/automatic_ranges.json (DATA-60)."""

    @pytest.mark.parametrize("case", TABLE["cases"], ids=[case["name"] for case in TABLE["cases"]])
    def test_case(self, case: dict):
        expected = tuple(_number(value, case["dtype"]) for value in case["range"])

        computed = automatic_range(_pixels(case), _declared(case))

        assert computed == expected
        # Whole numbers for an image of whole numbers, never 64-bit floats (DATA-66).
        number_type = float if np.dtype(case["dtype"]).kind == "f" else int
        assert [type(end) for end in computed] == [number_type, number_type]

    def test_the_table_writes_its_numbers_as_data_66_does(self):
        for case in TABLE["cases"]:
            _check_numbers_as_data_66_writes_them(case)

    def test_it_holds_the_cases_that_the_components_must_agree_on(self):
        names = {case["name"] for case in TABLE["cases"]}
        assert {
            "empty: no finite value",
            "constant",
            "constant at 1e17, float64",
            "constant at 1e17, int64",
            "constant float32 above 2^24",
            "constant uint64 above 2^53",
            "constant uint64 at 2^64 - 1",
            "constant at the largest finite float64",
            "equal 1st and 99th percentiles",
            "NaN",
            "infinities",
            "invalid values",
        } <= names


class TestTheTableOfGrayLevels:
    """Each case of tests/assets/value_images/gray_levels.json (DATA-61): the grays that the server and the
    model server paint."""

    @pytest.mark.parametrize("case", GRAY_TABLE["cases"], ids=[case["name"] for case in GRAY_TABLE["cases"]])
    def test_case(self, case: dict):
        pixels = _pixels(case)

        grays = paint_gray(pixels, _range(case), holds_value(pixels, _declared(case)))

        assert grays.dtype == np.uint8
        assert grays.tolist() == case["grays"]

    def test_the_table_writes_its_numbers_as_data_66_does(self):
        for case in GRAY_TABLE["cases"]:
            _check_numbers_as_data_66_writes_them(case)
            assert [len(row) for row in case["grays"]] == [len(row) for row in case["pixels"]], case["name"]
            for row in case["grays"]:
                assert all(type(gray) is int and 0 <= gray <= 255 for gray in row), case["name"]

    def test_it_holds_the_cases_that_the_components_must_agree_on(self):
        names = {case["name"] for case in GRAY_TABLE["cases"]}
        assert {
            "the ends of the range",
            "below and above the range",
            "a midpoint between two levels goes up: whole numbers",
            "a midpoint between two levels goes up: floating-point numbers",
            "uint64 numbers near 2^64",
            "int64 numbers below -(2^53 - 1)",
            "the whole range of int64",
            "a range wider than the largest 64-bit float",
            "signed 8-bit numbers",
            "signed 16-bit numbers",
            "float16 numbers",
            "float32 numbers",
            "NaN",
            "infinities",
            "infinities outside the valid range",
            "invalid values",
            "valid range",
            "a range beyond the type",
            "a range of two whole numbers one apart",
        } <= names
        assert {np.dtype(case["dtype"]).name for case in GRAY_TABLE["cases"]} == set(PIXEL_TYPES)


class TestPaintingByBlocks:
    """The pixels are compared and painted a block of rows at a time: the grays do not depend on the blocks."""

    @pytest.mark.parametrize("case", GRAY_TABLE["cases"], ids=[case["name"] for case in GRAY_TABLE["cases"]])
    def test_each_case_of_the_table_painted_by_blocks_of_one_row(self, case: dict, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setattr(value_ranges, "_BLOCK_PIXELS", 1, raising=False)
        pixels = np.repeat(_pixels(case), 3, axis=0)  # three rows for each row of the case, one block each

        grays = paint_gray(pixels, _range(case), holds_value(pixels, _declared(case)))

        assert grays.tolist() == np.repeat(np.array(case["grays"]), 3, axis=0).tolist()

    @pytest.mark.parametrize("dtype", PIXEL_TYPES)
    def test_an_image_of_many_blocks_paints_the_grays_of_one_block(self, dtype: str, monkeypatch: pytest.MonkeyPatch):
        rng = np.random.default_rng(7)
        shape = (101, 37)  # blocks of 2 rows of 37 pixels, the last one of a single row
        if np.dtype(dtype).kind == "f":
            pixels = rng.normal(100.0, 30.0, size=shape).astype(dtype)
            pixels.flat[::97] = np.nan
            pixels.flat[1::89] = np.inf
            pixels.flat[2::83] = -np.inf
            pixels.flat[3::79] = 0.0
            declared = PixelValueSpec(modality="depth", dtype=dtype, valid_range=(0.0, 180.5), invalid_values=(0.0,))
        else:
            limits = np.iinfo(dtype)
            pixels = rng.integers(int(limits.min), int(limits.max), size=shape, dtype=dtype, endpoint=True)
            pixels.flat[::97] = limits.max
            middle = (int(limits.min) + int(limits.max)) // 2
            declared = PixelValueSpec(
                modality="depth", dtype=dtype, valid_range=(int(limits.min) + 1, middle), invalid_values=(limits.max,)
            )
        computed = {}
        for block_pixels in (1 << 40, 80):
            monkeypatch.setattr(value_ranges, "_BLOCK_PIXELS", block_pixels, raising=False)
            computed[block_pixels] = [
                holds_value(pixels, declared),
                gray_pixels(pixels),
                gray_pixels(pixels, declared),
                np.asfortranarray(gray_pixels(np.asfortranarray(pixels), declared)),
            ]

        one_block, many_blocks = computed.values()
        assert all(np.array_equal(whole, by_blocks) for whole, by_blocks in zip(one_block, many_blocks))
        assert np.array_equal(one_block[2], one_block[3])  # whatever the order of the array in memory


class TestTheMemoryOfPainting:
    """Painting allocates a few bytes a pixel, the rest by blocks of rows: no 64-bit copy of the image."""

    # Painting keeps, for the whole image, which pixels hold a value (1 byte a pixel), then a copy of their
    # valid, finite values in their own type for the automatic range, with which of them are finite for
    # floating-point numbers (1 byte a pixel), then their gray levels (1 byte a pixel). The bound leaves 1
    # byte a pixel more, less than any 64-bit copy of the image. Painted whole, an image took 28 bytes a pixel.
    @pytest.mark.parametrize(
        ("dtype", "most_bytes_a_pixel"), [("uint16", 4), ("int64", 10), ("float32", 7), ("float64", 11)]
    )
    @pytest.mark.parametrize("declares", [False, True])
    def test_painting_a_value_image(
        self, dtype: str, most_bytes_a_pixel: float, declares: bool, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(value_ranges, "_BLOCK_PIXELS", 1 << 12, raising=False)
        rng = np.random.default_rng(3)
        if np.dtype(dtype).kind == "f":
            pixels = rng.normal(1000.0, 300.0, size=(512, 1024)).astype(dtype)
            declared = PixelValueSpec(modality="depth", dtype=dtype, valid_range=(0.0, 1800.5), invalid_values=(0.0,))
        else:
            pixels = rng.integers(0, 5000, size=(512, 1024), dtype=dtype)
            declared = PixelValueSpec(modality="depth", dtype=dtype, valid_range=(200, 4800), invalid_values=(0,))

        bytes_a_pixel = peak_allocation(gray_pixels, pixels, declared if declares else None) / pixels.size

        assert bytes_a_pixel <= most_bytes_a_pixel


class TestHoldsValue:
    """A pixel holds no value when it is NaN, one of the invalid values, or outside the valid range."""

    def test_nan_holds_none_and_an_infinity_holds_one(self):
        pixels = np.array([[np.nan, np.inf, -np.inf, 1.0]], dtype=np.float32)
        assert holds_value(pixels).tolist() == [[False, True, True, True]]

    def test_an_infinity_is_outside_every_valid_range(self):
        declared = PixelValueSpec(modality="thermal", dtype="float32", valid_range=(0, 10))
        pixels = np.array([[np.inf, -np.inf, 0.0, 10.0, 10.5]], dtype=np.float32)
        assert holds_value(pixels, declared).tolist() == [[False, False, True, True, False]]

    def test_whole_numbers_compare_exactly(self):
        # As 64-bit floats, 2⁶⁴ − 3 to 2⁶⁴ − 1 are one number (DATA-66).
        declared = PixelValueSpec(
            modality="depth", dtype="uint64", valid_range=(1, 2**64 - 2), invalid_values=(2**64 - 3,)
        )
        pixels = np.array([[0, 1, 2**64 - 4, 2**64 - 3, 2**64 - 2, 2**64 - 1]], dtype=np.uint64)
        assert holds_value(pixels, declared).tolist() == [[False, True, True, False, True, False]]

    def test_the_ends_of_int64(self):
        declared = PixelValueSpec(
            modality="depth", dtype="int64", valid_range=(-(2**63) + 1, 2**63 - 2), invalid_values=(-(2**63) + 2,)
        )
        pixels = np.array([[-(2**63), -(2**63) + 1, -(2**63) + 2, 2**63 - 2, 2**63 - 1]], dtype=np.int64)
        assert holds_value(pixels, declared).tolist() == [[False, True, False, True, False]]

    def test_the_valid_range_of_floating_point_numbers_compares_exactly(self):
        # float32's 0.3 is above 0.3: outside a valid range that ends at 0.3. Rounded to float32 first,
        # the end of the range would take it in.
        declared = PixelValueSpec(modality="thermal", dtype="float32", valid_range=(0.1, 0.3))
        pixels = np.array([[0.1, 0.2, 0.3]], dtype=np.float32)
        assert holds_value(pixels, declared).tolist() == [[True, True, False]]

    @pytest.mark.parametrize("dtype", ["float16", "float32", "float64"])
    def test_ends_that_the_floating_point_type_does_not_hold(self, dtype: str):
        # Each end lies between two numbers of the type, which compare in their own type: the one outside
        # holds no value, however close it is. A float64 lies between two float64s only beyond 2⁵³.
        number = np.dtype(dtype).type
        if dtype == "float64":
            low, high = 2**53 + 1, 2**53 + 7
            pixels = np.array([[2**53, 2**53 + 2, 2**53 + 6, 2**53 + 8]], dtype=dtype)
        else:
            one, two = number(1.0), number(2.0)
            above_one, below_two = np.nextafter(one, number(np.inf)), np.nextafter(two, number(-np.inf))
            low, high = (float(one) + float(above_one)) / 2, (float(below_two) + float(two)) / 2
            pixels = np.array([[one, above_one, below_two, two]], dtype=dtype)
        declared = PixelValueSpec(modality="depth", dtype=dtype, valid_range=(low, high))

        assert holds_value(pixels, declared).tolist() == [[False, True, True, False]]

    @pytest.mark.parametrize("dtype", ["float16", "float32"])
    def test_ends_beyond_the_largest_number_of_the_type(self, dtype: str):
        largest = float(np.finfo(dtype).max)
        # Halfway from the largest number of the type to the next power of 2: a number that the type rounds
        # to infinity, 65520 for float16, whose largest number is 65504.
        halfway = (largest + 2.0 ** np.finfo(dtype).maxexp) / 2
        pixels = np.array([[-np.inf, -largest, 0.0, largest, np.inf]], dtype=dtype)
        wide = PixelValueSpec(modality="depth", dtype=dtype, valid_range=(-1e300, 1e300))
        above = PixelValueSpec(modality="depth", dtype=dtype, valid_range=(halfway, 1e300))
        up_to_halfway = PixelValueSpec(modality="depth", dtype=dtype, valid_range=(0, halfway))

        assert holds_value(pixels, wide).tolist() == [[False, True, True, True, False]]
        assert holds_value(pixels, above).tolist() == [[False, False, False, False, False]]
        assert holds_value(pixels, up_to_halfway).tolist() == [[False, False, True, True, False]]

    def test_a_valid_range_of_fractions_in_a_view_of_whole_numbers(self):
        declared = PixelValueSpec(modality="depth", dtype="uint8", valid_range=(0.5, 2.5))
        assert holds_value(np.array([[0, 1, 2, 3]], dtype=np.uint8), declared).tolist() == [[False, True, True, False]]

    def test_a_valid_range_beyond_the_type(self):
        pixels = np.array([[-128, 0, 127]], dtype=np.int8)
        wide = PixelValueSpec(modality="depth", dtype="int8", valid_range=(-1000, 1000))
        above = PixelValueSpec(modality="depth", dtype="int8", valid_range=(200, 1000))
        assert holds_value(pixels, wide).tolist() == [[True, True, True]]
        assert holds_value(pixels, above).tolist() == [[False, False, False]]

    def test_invalid_values_compare_as_numbers_of_the_type(self):
        # The invalid value 0.1 of a float32 view is float32's 0.1 (DATA-62).
        declared = PixelValueSpec(modality="thermal", dtype="float32", invalid_values=(0.1,))
        assert holds_value(np.array([[0.1, 0.25]], dtype=np.float32), declared).tolist() == [[False, True]]

    @pytest.mark.parametrize("byteorder", BYTE_ORDERS)
    def test_whatever_the_byte_order(self, byteorder: str):
        declared = PixelValueSpec(
            modality="depth", dtype="uint16", valid_range=(200, 10000), invalid_values=(0, 65535)
        )
        pixels = np.array([[0, 150, 200, 10000, 10001, 65535]], dtype=np.dtype("uint16").newbyteorder(byteorder))
        assert holds_value(pixels, declared).tolist() == [[False, False, True, True, False, False]]

    def test_the_pixel_values_of_another_type_do_not_apply(self):
        declared = PixelValueSpec(modality="depth", dtype="uint16", valid_range=(1, 2), invalid_values=(0,))
        pixels = np.array([[0.0, 5.0, np.nan]], dtype=np.float32)

        assert applicable_pixel_values(declared, pixels.dtype) is None
        assert applicable_pixel_values(declared, ">u2") is declared
        assert holds_value(pixels, declared).tolist() == [[True, True, False]]


class TestAutomaticRange:
    """DATA-60, beyond the table."""

    def test_the_depth_image_on_all_its_values(self):
        pixels = np.asarray(PIL.Image.open(DEPTH_IMAGES / "000067.png"))
        assert automatic_range(pixels) == (0, 1277)

    def test_the_depth_image_without_the_pixels_that_hold_no_value(self):
        pixels = np.asarray(PIL.Image.open(DEPTH_IMAGES / "000067.png"))
        declared = PixelValueSpec(
            modality="depth", dtype="uint16", valid_range=(200, 10000), invalid_values=(0, 65535)
        )
        assert automatic_range(pixels, declared) == (431, 1280)

    @pytest.mark.parametrize("byteorder", BYTE_ORDERS)
    @pytest.mark.parametrize("dtype", PIXEL_TYPES)
    def test_every_type_in_either_byte_order(self, dtype: str, byteorder: str):
        # 35 values, the smallest and the largest of the type among them: the ranks are 1 and 35.
        pixels = pixels_of(dtype)
        limits = np.finfo(dtype) if np.dtype(dtype).kind == "f" else np.iinfo(dtype)
        number = float if np.dtype(dtype).kind == "f" else int

        computed = automatic_range(pixels.astype(pixels.dtype.newbyteorder(byteorder)))

        assert computed == (number(limits.min), number(limits.max))

    def test_a_few_extreme_pixels_do_not_take_the_grays_of_the_others(self):
        # DATA-60's Why: 0.3 % of the pixels at 900, the others around 40.
        pixels = np.append(np.linspace(20, 60, 997).round(), [900, 900, 900]).astype(np.uint16).reshape(10, 100)
        low, high = automatic_range(pixels)
        assert 20 <= low < high <= 60


class TestEffectiveRange:
    """The range of a small picture, where nobody chooses one (DATA-63)."""

    def test_the_display_range_that_the_view_declares_comes_first(self):
        declared = PixelValueSpec(modality="depth", dtype="uint16", default_display_range=(500, 5000))
        assert effective_range(np.array([[1, 2]], dtype=np.uint16), declared) == (500, 5000)

    def test_else_the_automatic_range_of_the_valid_values(self):
        declared = PixelValueSpec(modality="depth", dtype="uint16", invalid_values=(0,))
        assert effective_range(np.array([[0, 2, 4]], dtype=np.uint16), declared) == (2, 4)

    def test_a_file_of_another_type_takes_only_its_automatic_range(self):
        declared = PixelValueSpec(
            modality="depth", dtype="uint16", default_display_range=(500, 5000), invalid_values=(0,)
        )
        assert effective_range(np.array([[0.0, 1.0, 2.0]], dtype=np.float32), declared) == (0.0, 2.0)


class TestPaintGray:
    """In gray, on a range: the minimum and below black, the maximum and above white (DATA-61)."""

    def test_linear_between_the_ends(self):
        pixels = np.array([[0, 100, 200, 300, 400, 500, 600]], dtype=np.uint16)
        assert paint_gray(pixels, (100, 500)).tolist() == [[0, 0, 64, 128, 191, 255, 255]]

    def test_a_pixel_that_holds_no_value_is_black(self):
        declared = PixelValueSpec(modality="depth", dtype="uint16", valid_range=(200, 10000), invalid_values=(400,))
        pixels = np.array([[150, 300, 400, 20000]], dtype=np.uint16)
        assert paint_gray(pixels, (100, 500), holds_value(pixels, declared)).tolist() == [[0, 128, 0, 0]]

    def test_nan_is_black_and_an_infinity_reads_as_the_nearer_end(self):
        pixels = np.array([[np.nan, -np.inf, np.inf, 2.0]], dtype=np.float32)
        assert paint_gray(pixels, (1.0, 3.0)).tolist() == [[0, 0, 255, 128]]

    def test_two_whole_numbers_one_apart_near_2_64_stay_apart(self):
        pixels = np.array([[2**64 - 3, 2**64 - 2, 2**64 - 1]], dtype=np.uint64)
        assert paint_gray(pixels, (2**64 - 3, 2**64 - 1)).tolist() == [[0, 128, 255]]

    def test_the_range_of_a_constant_image_at_2_64_minus_1(self):
        pixels = np.full((1, 2), 2**64 - 1, dtype=np.uint64)
        assert paint_gray(pixels, automatic_range(pixels)).tolist() == [[0, 0]]

    def test_the_whole_range_of_int64(self):
        pixels = np.array([[-(2**63), -(2**62), 2**62, 2**63 - 1]], dtype=np.int64)
        assert paint_gray(pixels, (-(2**63), 2**63 - 1)).tolist() == [[0, 64, 191, 255]]

    def test_the_largest_64_bit_floats(self):
        largest = float(np.finfo(np.float64).max)
        below = float(np.nextafter(largest, 0))
        assert paint_gray(np.array([[below, largest]]), (below, largest)).tolist() == [[0, 255]]
        # A range wider than the largest 64-bit float.
        pixels = np.array([[-largest, -largest / 2, 0.0, largest / 2, largest]])
        assert paint_gray(pixels, (-largest, largest)).tolist() == [[0, 64, 128, 191, 255]]

    def test_a_declared_range_of_fractions_in_a_view_of_whole_numbers(self):
        assert paint_gray(np.array([[0, 1, 2]], dtype=np.uint8), (-0.5, 1.5)).tolist() == [[64, 191, 255]]

    def test_a_declared_range_beyond_the_type(self):
        assert paint_gray(np.array([[0, 255]], dtype=np.uint8), (-255, 765)).tolist() == [[64, 128]]

    @pytest.mark.parametrize("byteorder", BYTE_ORDERS)
    def test_whatever_the_byte_order(self, byteorder: str):
        pixels = np.array([[100, 300, 500]], dtype=np.dtype("uint16").newbyteorder(byteorder))
        assert paint_gray(pixels, (100, 500)).tolist() == [[0, 128, 255]]

    def test_a_range_goes_up(self):
        with pytest.raises(ValueError, match="greater maximum"):
            paint_gray(np.zeros((1, 1)), (1.0, 1.0))


class TestGrayPicture:
    """The gray picture of the file of a value image, for its small pictures (DATA-61, DATA-64)."""

    def test_a_16_bit_png_on_its_automatic_range(self):
        picture = gray_picture(SMALL_DEPTH)
        assert picture is not None and picture.size == (3, 2)
        assert _grays(picture) == SMALL_DEPTH_GRAYS

    def test_the_bytes_of_a_file(self):
        assert _grays(gray_picture(SMALL_DEPTH.read_bytes())) == SMALL_DEPTH_GRAYS

    def test_on_the_display_range_that_its_view_declares(self):
        declared = PixelValueSpec(modality="depth", dtype="uint16", default_display_range=(2, 4))
        assert _grays(gray_picture(SMALL_DEPTH, declared)) == [[0, 0, 128], [255, 255, 255]]

    def test_its_pixels_that_hold_no_value_are_black(self):
        # The valid values 2 to 5 give the range 2 to 5; 1 is outside the valid range, 6 invalid.
        declared = PixelValueSpec(modality="depth", dtype="uint16", valid_range=(2, 10), invalid_values=(6,))
        assert _grays(gray_picture(SMALL_DEPTH, declared)) == [[0, 0, 85], [170, 255, 0]]

    @pytest.mark.parametrize("suffix", [".npy", ".tif"])
    @pytest.mark.parametrize("byteorder", BYTE_ORDERS)
    @pytest.mark.parametrize("dtype", PIXEL_TYPES)
    def test_every_type_of_npy_and_tiff(self, tmp_path: Path, dtype: str, byteorder: str, suffix: str):
        pixels = pixels_of(dtype)  # its smallest number first, its largest last
        path = tmp_path / f"a{suffix}"
        if suffix == ".npy":
            save_npy(path, pixels, byteorder)
        else:
            write_tiff(path, pixels, byteorder)

        picture = gray_picture(path, PixelValueSpec(modality="depth", dtype=dtype))

        assert picture is not None and picture.size == (7, 5)
        grays = np.asarray(picture)
        assert (grays[0, 0], grays[-1, -1]) == (0, 255)

    def test_an_ordinary_image_is_left_to_the_small_pictures(self):
        assert gray_picture(IMAGE_JPG_ASSET_URL) is None
        assert gray_picture(IMAGE_PNG_ASSET_URL) is None
        assert gray_picture(IMAGE_JPG_ASSET_URL, PixelValueSpec(modality="depth", dtype="uint8")) is None

    def test_a_gray_png_of_8_bits_is_a_value_image_only_in_a_view_that_declares_that_type(self, tmp_path: Path):
        path = tmp_path / "gray.png"
        PIL.Image.fromarray(np.array([[10, 20], [30, 40]], dtype=np.uint8)).save(path)

        assert gray_picture(path) is None
        assert gray_picture(path, PixelValueSpec(modality="intensity", dtype="uint16")) is None
        assert _grays(gray_picture(path, PixelValueSpec(modality="intensity", dtype="uint8"))) == [[0, 85], [170, 255]]

    def test_a_file_of_another_type_takes_its_automatic_range_without_the_views_pixel_values(self, tmp_path: Path):
        declared = PixelValueSpec(
            modality="depth", dtype="uint16", default_display_range=(0, 1000), invalid_values=(0,)
        )
        path = save_npy(tmp_path / "a.npy", np.array([[0.0, 1.0], [2.0, 3.0]], dtype=np.float32))
        # Every finite value counts, 0 too: the range goes from 0 to 3.
        assert _grays(gray_picture(path, declared)) == [[0, 85], [170, 255]]

    def test_a_value_image_that_cannot_be_decoded_is_refused(self, tmp_path: Path):
        path = write_tiff(tmp_path / "a.tif", pixels_of("uint32"), compression=34925)
        with pytest.raises(
            ImageFileError, match=r"^'a\.tif' is a TIFF compressed with LZMA, which cannot be decoded: "
        ):
            gray_picture(path)

    @pytest.mark.parametrize("dtype", ["uint8", "int8"])
    def test_a_compressed_tiff_where_0_is_white_is_painted_as_its_uncompressed_copy(self, tmp_path: Path, dtype: str):
        """On the automatic range of the numbers that it stores, as the browser paints it (DATA-60, DATA-64)."""
        compressed = WHITE_TIFFS / f"white_{dtype}_lzw_strips.tif"
        copy = write_tiff(tmp_path / "copy.tif", pixels_of(dtype, 17, 19), extra_tags={262: (3, [0])})
        declared = PixelValueSpec(modality="intensity", dtype=dtype)

        assert automatic_range(decode(compressed), declared) == automatic_range(decode(copy), declared)
        assert _grays(gray_picture(compressed, declared)) == _grays(gray_picture(copy, declared))

    def test_a_file_that_is_not_an_image_is_left_to_the_small_pictures(self, tmp_path: Path):
        np.save(tmp_path / "features.npy", np.zeros(512, dtype=np.float32))
        assert gray_picture(tmp_path / "features.npy") is None
        assert gray_picture(b"not an image") is None


class TestGrayPictureOf:
    """A Pillow image of a value image, as `Image.from_pil` takes it."""

    def test_a_16_bit_png(self):
        with PIL.Image.open(SMALL_DEPTH) as image:
            assert _grays(gray_picture_of(image)) == SMALL_DEPTH_GRAYS

    def test_a_tiff_of_floating_point_numbers(self, tmp_path: Path):
        write_tiff(tmp_path / "a.tif", np.array([[1, 2, 3], [4, 5, 6]], dtype=np.float32))
        with PIL.Image.open(tmp_path / "a.tif") as image:
            assert image.mode == "F"
            assert _grays(gray_picture_of(image)) == SMALL_DEPTH_GRAYS

    def test_an_ordinary_image(self, tmp_path: Path):
        with PIL.Image.open(IMAGE_JPG_ASSET_URL) as image:
            assert gray_picture_of(image) is None
        PIL.Image.fromarray(np.array([[10, 20]], dtype=np.uint8)).save(tmp_path / "gray.png")
        with PIL.Image.open(tmp_path / "gray.png") as image:
            assert gray_picture_of(image) is None
            assert _grays(gray_picture_of(image, PixelValueSpec(modality="intensity", dtype="uint8"))) == [[0, 255]]
