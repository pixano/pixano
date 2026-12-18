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

    def test_a_number_that_yaml_reads_as_a_text_says_how_to_write_it(self):
        with pytest.raises(ValidationError, match="write 0.001 or 1.0e-3"):
            PixelValueSpec.model_validate(yaml.safe_load("{modality: depth, dtype: uint16, scale: 1e-3}"))
        assert (
            PixelValueSpec.model_validate(yaml.safe_load("{modality: d, dtype: uint16, scale: 1.0e-3}")).scale == 0.001
        )

    @pytest.mark.parametrize(
        "changes",
        [{"scale": 10**400}, {"offset": -(10**400)}, {"valid_range": [0, 10**400]}, {"invalid_values": [10**400]}],
    )
    def test_an_integer_too_large_for_a_float_is_not_a_finite_number(self, changes: dict):
        with pytest.raises(ValidationError, match="finite number"):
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
