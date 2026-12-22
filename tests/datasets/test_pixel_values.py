# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The pixel values that a view declares (DATA-62), and how the dataset's description keeps them."""

import json
import logging
import math
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.pixel_values import PixelValueSpec, describe_mismatch, mismatched_pixel_values
from pixano.schemas import CalibratedImage, Image, Record, SequenceFrame, Text, Video


DEPTH = {
    "modality": "depth",
    "dtype": "uint16",
    "unit": "m",
    "scale": 0.001,
    "offset": 0,
    "valid_range": [200, 10000],
    "invalid_values": [0, 65535],
    "default_display_range": [500, 5000],
}


# A view of the largest unsigned type, whose invalid value and the end of whose range are beyond 2⁵³ − 1.
UINT64 = {
    "modality": "depth",
    "dtype": "uint64",
    "valid_range": [0, 18446744073709551614],
    "invalid_values": [18446744073709551615],
}
# As JSON writes them, and as a spec may give them (DATA-66).
UINT64_IN_JSON = {**UINT64, "valid_range": [0, "18446744073709551614"], "invalid_values": ["18446744073709551615"]}

# What the refusal of a number written as a text says to write instead.
EXPONENT_ADVICE = "in YAML, an exponent needs a dot and a sign: write 0.001 or 1.0e-3, 1000 or 1.0e+3"
NUMBER_ADVICE = "write a number, or a whole number as the string of its decimal digits"


class TestPixelValueSpec:
    def test_reads_every_field_and_keeps_integers(self):
        spec = PixelValueSpec.model_validate(DEPTH)

        assert spec.to_json() == {
            "modality": "depth",
            "dtype": "uint16",
            "unit": "m",
            "scale": 0.001,
            "offset": 0,
            "valid_range": [200, 10000],
            "invalid_values": [0, 65535],
            "default_display_range": [500, 5000],
        }
        assert isinstance(spec.offset, int) and isinstance(spec.valid_range[0], int)

    def test_defaults(self):
        spec = PixelValueSpec(modality="thermal", dtype="float32")

        assert spec.to_json() == {
            "modality": "thermal",
            "dtype": "float32",
            "unit": None,
            "scale": 1.0,
            "offset": 0.0,
            "valid_range": None,
            "invalid_values": [],
            "default_display_range": None,
        }
        assert spec.to_declaration() == {"modality": "thermal", "dtype": "float32"}

    @pytest.mark.parametrize(
        "dtype",
        ["int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64", "float16", "float32", "float64"],
    )
    def test_every_integer_and_floating_type_of_8_to_64_bits(self, dtype: str):
        assert PixelValueSpec(modality="intensity", dtype=dtype).dtype == dtype

    @pytest.mark.parametrize(
        "changes",
        [
            {"modality": None},
            {"dtype": None},
            {"modality": ""},
            {"modality": "depth map"},
            {"dtype": "uint12"},
            {"dtype": ">u2"},
            {"dtype": "bool"},
            {"dtype": "complex64"},
            {"scale": 0},
            {"scale": math.nan},
            {"offset": math.inf},
            {"scale": True},
            {"scale": "0.001"},
            {"valid_range": [10000, 200]},
            {"valid_range": [200, 200]},
            {"valid_range": [200]},
            {"valid_range": [200, math.inf]},
            {"default_display_range": [5000, 500]},
            {"invalid_values": [0.5]},
            {"invalid_values": [-1]},
            {"invalid_values": [65536]},
            {"invalid_values": [math.nan]},
            {"invalid_values": [False]},
            {"colormap": "viridis"},
        ],
    )
    def test_refuses_what_data_62_does_not_allow(self, changes: dict):
        payload = {**DEPTH, **changes}
        payload = {key: value for key, value in payload.items() if value is not None}
        with pytest.raises(ValidationError):
            PixelValueSpec.model_validate(payload)

    @pytest.mark.parametrize("written", ["1e-3", "1.0e3"], ids=["no-dot", "no-sign"])
    def test_a_number_that_yaml_reads_as_a_text_says_how_to_write_it(self, written: str):
        """PyYAML reads an exponent as a number only with a dot and a sign."""
        with pytest.raises(ValidationError, match="an exponent needs a dot and a sign: write 0.001 or 1.0e-3"):
            PixelValueSpec.model_validate(yaml.safe_load(f"{{modality: depth, dtype: uint16, scale: {written}}}"))
        assert (
            PixelValueSpec.model_validate(yaml.safe_load("{modality: d, dtype: uint16, scale: 1.0e-3}")).scale == 0.001
        )
        assert (
            PixelValueSpec.model_validate(yaml.safe_load("{modality: d, dtype: uint16, scale: 1.0e+3}")).scale == 1000
        )

    @pytest.mark.parametrize(
        "changes",
        [
            {"scale": 10**400},
            {"offset": -(10**400)},
            {"valid_range": [0, 10**400]},
            {"valid_range": [0, "1" * 400]},
            {"invalid_values": [10**400]},
        ],
    )
    def test_an_integer_too_large_for_a_float_is_too_large(self, changes: dict):
        # Its first digits shown, not all of them.
        with pytest.raises(ValidationError, match=r"the whole number -?1[0-9]{38,39}… is too large"):
            PixelValueSpec.model_validate({**DEPTH, "dtype": "uint64", **changes})

    def test_invalid_values_fit_a_floating_type(self):
        assert PixelValueSpec(modality="depth", dtype="float16", invalid_values=[-1.5, 65504]).invalid_values
        with pytest.raises(ValidationError, match="cannot hold"):
            PixelValueSpec(modality="depth", dtype="float16", invalid_values=[70000])

    def test_cannot_be_changed_once_read(self):
        spec = PixelValueSpec.model_validate(DEPTH)
        with pytest.raises(ValidationError):
            spec.scale = 1.0  # type: ignore[misc]

    def test_same_declaration(self):
        spec = PixelValueSpec.model_validate(DEPTH)

        assert spec.same_declaration(PixelValueSpec.model_validate({**DEPTH, "invalid_values": [65535, 0, 0]}))
        assert spec.same_declaration(PixelValueSpec.model_validate({**DEPTH, "scale": 0.001, "offset": 0.0}))
        assert PixelValueSpec(modality="depth", dtype="uint16").same_declaration(
            PixelValueSpec(modality="depth", dtype="uint16", scale=1, offset=0, invalid_values=[])
        )
        # Compared as numbers of the declared type.
        assert PixelValueSpec(modality="d", dtype="float32", invalid_values=[0.1]).same_declaration(
            PixelValueSpec(modality="d", dtype="float32", invalid_values=[0.10000000149011612])
        )
        assert not spec.same_declaration(PixelValueSpec.model_validate({**DEPTH, "unit": "mm"}))
        assert not spec.same_declaration(PixelValueSpec.model_validate({**DEPTH, "invalid_values": [0]}))

    def test_mismatched_pixel_values(self):
        held = {"depth": PixelValueSpec.model_validate(DEPTH)}

        assert mismatched_pixel_values(held, {}) == []
        assert mismatched_pixel_values(held, {"depth": PixelValueSpec.model_validate(DEPTH)}) == []
        assert mismatched_pixel_values(held, {"depth": PixelValueSpec(modality="depth", dtype="uint16")}) == ["depth"]
        # A view that declares none cannot be given pixel values afterwards.
        assert mismatched_pixel_values(held, {"rgb": PixelValueSpec(modality="x", dtype="uint8")}) == ["rgb"]

    def test_differing_fields(self):
        spec = PixelValueSpec.model_validate(DEPTH)

        assert spec.differing_fields(PixelValueSpec.model_validate({**DEPTH, "invalid_values": [65535, 0, 0]})) == []
        assert spec.differing_fields(PixelValueSpec.model_validate({**DEPTH, "scale": 0.01, "unit": "cm"})) == [
            "unit",
            "scale",
        ]

    def test_describe_mismatch_names_each_view_and_what_differs(self):
        held = {"depth": PixelValueSpec.model_validate(DEPTH)}
        advice = "Declare them as the dataset does, or declare none to take the dataset's."

        assert describe_mismatch(held, {"depth": PixelValueSpec.model_validate({**DEPTH, "unit": "cm"})}) == (
            "The import declares pixel values otherwise than the dataset: "
            f"view 'depth' has unit 'cm' here and 'm' in the dataset. {advice}"
        )
        # A field left out counts as its default.
        assert describe_mismatch(held, {"depth": PixelValueSpec(modality="depth", dtype="uint16")}) == (
            "The import declares pixel values otherwise than the dataset: view 'depth' has "
            "unit none here and 'm' in the dataset, scale 1.0 here and 0.001 in the dataset, "
            "valid_range none here and [200, 10000] in the dataset, invalid_values [] here and [0, 65535] in the "
            f"dataset, default_display_range none here and [500, 5000] in the dataset. {advice}"
        )
        # Each view, in the order of their names, the one that the dataset declares nothing for included.
        assert describe_mismatch(
            held,
            {
                "rgb": PixelValueSpec(modality="x", dtype="uint8"),
                "depth": PixelValueSpec.model_validate({**DEPTH, "dtype": "uint32"}),
            },
        ) == (
            "The import declares pixel values otherwise than the dataset: "
            "view 'depth' has dtype 'uint32' here and 'uint16' in the dataset; "
            f"view 'rgb' declares them, and the dataset declares none for it. {advice}"
        )


def _info(**pixel_values) -> DatasetInfo:
    return DatasetInfo(
        id="value_images",
        name="value_images",
        record=Record,
        views={"rgb": Image, "depth": Image},
        pixel_values=pixel_values,
    )


class TestExactNumbers:
    """DATA-66: a number keeps its exact value, and JSON writes a whole number beyond ±(2⁵³ − 1) as its digits."""

    @pytest.mark.parametrize("given", [UINT64, UINT64_IN_JSON], ids=["numbers", "strings"])
    def test_read_from_numbers_or_from_strings_of_digits(self, given: dict):
        spec = PixelValueSpec.model_validate(given)

        assert spec.valid_range == (0, 18446744073709551614)
        assert spec.invalid_values == (18446744073709551615,)
        assert all(type(number) is int for number in (*spec.valid_range, *spec.invalid_values))
        assert spec.to_declaration() == UINT64_IN_JSON
        assert spec.to_json() == {
            **UINT64_IN_JSON,
            "unit": None,
            "scale": 1.0,
            "offset": 0.0,
            "default_display_range": None,
        }
        assert PixelValueSpec.model_validate(json.loads(json.dumps(spec.to_json()))) == spec

    @pytest.mark.parametrize(
        "number,written",
        [
            (9007199254740991, 9007199254740991),
            (9007199254740992, "9007199254740992"),
            (-9007199254740991, -9007199254740991),
            (-9007199254740992, "-9007199254740992"),
        ],
    )
    def test_a_whole_number_beyond_2_53_minus_1_is_written_as_a_string(self, number: int, written: int | str):
        spec = PixelValueSpec(
            modality="intensity",
            dtype="int64",
            offset=number,
            valid_range=sorted([0, number]),
            invalid_values=[number],
            default_display_range=sorted([0, number]),
        )

        in_json = spec.to_json()

        bounds = [0, written] if number > 0 else [written, 0]
        assert in_json["offset"] == written
        assert in_json["valid_range"] == in_json["default_display_range"] == bounds
        assert in_json["invalid_values"] == [written]
        assert PixelValueSpec.model_validate(json.loads(json.dumps(in_json))) == spec

    def test_a_view_of_a_floating_type_writes_its_whole_numbers_as_digits_and_keeps_its_floats(self):
        spec = PixelValueSpec(
            modality="intensity",
            dtype="float64",
            valid_range=[9007199254740993, 1e20],
            invalid_values=[2**60, 5],
            default_display_range=[-1e20, 9007199254740995],
        )

        in_json = spec.to_json()

        # A number given as a whole number stays one: no 64-bit float equals 9007199254740993.
        assert in_json["valid_range"] == ["9007199254740993", 1e20]
        assert in_json["invalid_values"] == ["1152921504606846976", 5]
        assert in_json["default_display_range"] == [-1e20, "9007199254740995"]
        assert spec.to_declaration()["valid_range"] == ["9007199254740993", 1e20]
        assert PixelValueSpec.model_validate(json.loads(json.dumps(in_json))) == spec
        # A string of digits still reads as the whole number it writes.
        assert PixelValueSpec(modality="intensity", dtype="float32", invalid_values=["-5"]).invalid_values == (-5,)

    @staticmethod
    def _refusal(text: str) -> str:
        with pytest.raises(ValidationError) as refused:
            PixelValueSpec(modality="intensity", dtype="uint64", invalid_values=[text])
        return refused.value.errors()[0]["msg"]

    @pytest.mark.parametrize("text", ["1e-3", "1.0e3"])
    def test_an_exponent_is_refused_and_says_how_yaml_reads_one(self, text: str):
        """PyYAML reads an exponent as a text without a dot, or without a sign."""
        assert self._refusal(text) == f"Value error, expected a number, got the text {text!r}: {EXPONENT_ADVICE}"

    # Arabic-Indic and full-width digits, which `float` reads too, are no decimal digits.
    @pytest.mark.parametrize("text", ["5.0", "+5", " 5", "0x10", "5_000", "", "NaN", "inf", "٥", "５"])
    def test_any_other_text_is_refused(self, text: str):
        assert self._refusal(text) == f"Value error, expected a number, got the text {text!r}: {NUMBER_ADVICE}"

    def test_kept_exact_in_info_json(self, tmp_path: Path):
        dataset = Dataset.create(tmp_path / "value_images", _info(depth=UINT64))

        written = json.loads((dataset.path / "info.json").read_text())

        assert written["views"]["depth"]["pixel_values"] == {
            **UINT64_IN_JSON,
            "unit": None,
            "scale": 1.0,
            "offset": 0.0,
            "default_display_range": None,
        }
        assert Dataset(dataset.path).info.pixel_values["depth"] == PixelValueSpec.model_validate(UINT64)

    def test_a_mismatch_shows_them_as_numbers(self):
        held = {"depth": PixelValueSpec.model_validate(UINT64)}
        declared = {"depth": PixelValueSpec.model_validate({**UINT64, "valid_range": [0, 18446744073709551613]})}

        assert "valid_range [0, 18446744073709551613] here and [0, 18446744073709551614] in the dataset" in (
            describe_mismatch(held, declared)
        )


class TestDatasetInfoPixelValues:
    def test_kept_with_their_view_in_info_json(self, tmp_path: Path):
        info = _info(depth=DEPTH)
        info.to_json(tmp_path / "info.json")
        written = json.loads((tmp_path / "info.json").read_text())

        assert written["views"]["depth"] == {"base": "Image", "fields": {}, "pixel_values": DEPTH}
        assert "pixel_values" not in written["views"]["rgb"]
        assert "pixel_values" not in written
        assert written["spec_version"] == DatasetInfo.model_fields["spec_version"].default
        assert "pixel_values" not in info.json_info_dump()

        read = DatasetInfo.from_json(tmp_path / "info.json")
        assert read.pixel_values == info.pixel_values
        assert read.pixel_values["depth"].to_json() == DEPTH

    def test_a_dataset_that_declares_none_writes_info_json_as_before(self, tmp_path: Path):
        _info().to_json(tmp_path / "info.json")
        written = json.loads((tmp_path / "info.json").read_text())

        assert written["views"] == {"rgb": {"base": "Image", "fields": {}}, "depth": {"base": "Image", "fields": {}}}
        assert DatasetInfo.from_json(tmp_path / "info.json").pixel_values == {}

    @pytest.mark.parametrize("view_cls", [Image, CalibratedImage, SequenceFrame])
    def test_a_view_of_images_or_frames_may_declare_them(self, view_cls):
        info = DatasetInfo(record=Record, views={"cam": view_cls}, pixel_values={"cam": DEPTH})
        assert info.pixel_values["cam"].modality == "depth"

    @pytest.mark.parametrize("view_cls", [Video, Text])
    def test_another_view_may_not(self, view_cls):
        with pytest.raises(ValidationError, match="neither images nor frames"):
            DatasetInfo(record=Record, views={"cam": view_cls}, pixel_values={"cam": DEPTH})

    def test_no_pixel_values_without_their_view(self):
        with pytest.raises(ValidationError, match="no view of the dataset"):
            _info(thermal={"modality": "thermal", "dtype": "float32"})

    @pytest.mark.parametrize(
        "unreadable",
        [
            {**DEPTH, "dtype": "uint12"},
            {**DEPTH, "colormap": "viridis"},  # a field of a later release
            {**DEPTH, "scale": 10**400},
        ],
    )
    def test_a_declaration_that_does_not_read_is_left_out_and_kept_in_info_json(
        self, tmp_path: Path, caplog, unreadable: dict
    ):
        _info(depth=DEPTH).to_json(tmp_path / "info.json")
        written = json.loads((tmp_path / "info.json").read_text())
        written["views"]["depth"]["pixel_values"] = unreadable
        (tmp_path / "info.json").write_text(json.dumps(written))

        with caplog.at_level(logging.WARNING):
            read = DatasetInfo.from_json(tmp_path / "info.json")

        assert set(read.views) == {"rgb", "depth"}
        assert read.pixel_values == {}
        assert "pixel values of view 'depth'" in caplog.text
        # No rewrite of the file changes them (DATA-62).
        read.bookmarks.append("TODO")
        read.to_json(tmp_path / "info.json")
        assert json.loads((tmp_path / "info.json").read_text())["views"]["depth"]["pixel_values"] == unreadable

    def test_a_declaration_on_a_view_of_another_kind_is_dropped(self, tmp_path: Path, caplog):
        DatasetInfo(record=Record, views={"clip": Video}).to_json(tmp_path / "info.json")
        written = json.loads((tmp_path / "info.json").read_text())
        written["views"]["clip"]["pixel_values"] = DEPTH
        (tmp_path / "info.json").write_text(json.dumps(written))

        with caplog.at_level(logging.WARNING):
            read = DatasetInfo.from_json(tmp_path / "info.json")

        assert set(read.views) == {"clip"} and read.pixel_values == {}
        read.to_json(tmp_path / "info.json")
        assert json.loads((tmp_path / "info.json").read_text())["views"]["clip"]["pixel_values"] == DEPTH

    def test_every_rewrite_of_info_json_keeps_them(self, tmp_path: Path):
        """Creating a table rewrites the whole file, as a bookmark or an add import does."""
        dataset = Dataset.create(tmp_path / "value_images", _info(depth=DEPTH))
        dataset.info.storage_mode = "embedded"
        dataset.info.to_json(dataset.path / "info.json")

        reopened = Dataset(tmp_path / "value_images")
        assert reopened.info.pixel_values["depth"].to_json() == DEPTH
