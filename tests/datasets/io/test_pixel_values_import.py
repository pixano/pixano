# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""An import takes the pixel values of a view from its spec (IO-144), refuses unknown keys (IO-133),
and an import that adds to a dataset declares them as the dataset does, or not at all (IO-126)."""

import json
import shutil
from pathlib import Path

import numpy as np
import pytest
import yaml
from lancedb.pydantic import Vector

from pixano.datasets import DatasetInfo
from pixano.datasets.dataset_info import LAYOUT_VERSION
from pixano.datasets.dataset_schema import _serialize_table_schema
from pixano.datasets.io import ImportSpec, SourceRef, SpecValidationError, analyze, export_dataset
from pixano.datasets.io.errors import InvalidPixelValuesError
from pixano.datasets.io.formats.coco import CocoImporter
from pixano.datasets.io.formats.lerobot import LeRobotImporter
from pixano.datasets.io.formats.pixano_jsonl import PixanoJsonlImporter
from pixano.datasets.io.spec import DatasetSpec, SchemaSpec, resolve_dataset_info
from pixano.datasets.io.testing import catalogue_of, create_dataset, import_dataset, open_dataset
from pixano.datasets.utils.errors import DatasetSpecVersionError
from pixano.datasets.workspaces import WorkspaceType
from pixano.schemas import Image, Record, SequenceFrame, Video
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL
from tests.datasets.io._toy_importer import ToyImporter
from tests.datasets.io.formats.test_lerobot_importer import make_v3_dataset
from tests.fixtures.datasets.older import give_layout_version


DEPTH_IMAGES = Path(__file__).parents[2] / "assets" / "depth_images"
COCO_SOURCE = Path(__file__).parents[2] / "assets" / "coco_dataset"

DEPTH = {
    "modality": "depth",
    "dtype": "uint16",
    "unit": "m",
    "scale": 0.001,
    "valid_range": [200, 10000],
    "invalid_values": [0, 65535],
    "default_display_range": [500, 5000],
}


# A view of the largest unsigned type: its invalid value and the end of its range are beyond 2⁵³ − 1.
UINT64 = {
    "modality": "depth",
    "dtype": "uint64",
    "valid_range": [0, 18446744073709551614],
    "invalid_values": [18446744073709551615],
}
# As JSON writes them, and as a spec may give them (DATA-66).
UINT64_IN_JSON = {**UINT64, "valid_range": [0, "18446744073709551614"], "invalid_values": ["18446744073709551615"]}
UINT64_ANSWERED = {**UINT64_IN_JSON, "unit": None, "scale": 1.0, "offset": 0.0, "default_display_range": None}


def _compile(schema: dict, workspace: WorkspaceType = WorkspaceType.IMAGE) -> DatasetInfo:
    return SchemaSpec.model_validate(schema).compile(workspace)


class TestImportSpecReadsPixelValues:
    def test_views_of_images_and_frames(self):
        info = _compile(
            {
                "views": {
                    "rgb": {"kind": "image"},
                    "depth": {"kind": "image", "pixel_values": DEPTH},
                    "thermal": {
                        "kind": "sequence_frames",
                        "pixel_values": {"modality": "thermal", "dtype": "float32"},
                    },
                }
            },
            WorkspaceType.VIDEO,
        )

        assert set(info.pixel_values) == {"depth", "thermal"}
        assert info.pixel_values["depth"].to_declaration() == DEPTH
        assert info.views["thermal"] is SequenceFrame

    def test_written_back_as_they_were_declared(self):
        info = _compile({"views": {"rgb": "image", "depth": {"kind": "image", "pixel_values": DEPTH}}})

        schema = SchemaSpec.from_dataset_info(info).model_dump(exclude_defaults=True, exclude_none=True)

        assert schema["views"] == {"rgb": {"kind": "image"}, "depth": {"kind": "image", "pixel_values": DEPTH}}
        assert SchemaSpec.model_validate(schema).compile(WorkspaceType.IMAGE).pixel_values == info.pixel_values

    @pytest.mark.parametrize("kind", ["video", "text", "point_cloud"])
    def test_refused_on_a_view_that_holds_neither_images_nor_frames(self, kind: str):
        with pytest.raises(InvalidPixelValuesError, match="neither images nor frames"):
            _compile({"views": {"v": {"kind": kind, "pixel_values": DEPTH}}})

    def test_refused_when_data_62_does_not_allow_them(self):
        with pytest.raises(InvalidPixelValuesError, match=r"View 'depth'.*dtype.*uint12"):
            _compile({"views": {"depth": {"kind": "image", "pixel_values": {**DEPTH, "dtype": "uint12"}}}})
        # Each message names its field once, and one about the whole declaration names none.
        with pytest.raises(InvalidPixelValuesError) as refused:
            _compile({"views": {"depth": {"kind": "image", "pixel_values": {**DEPTH, "dtype": "uint12"}}}})
        assert str(refused.value).startswith("View 'depth': invalid pixel values: dtype: must be one of int8, ")
        with pytest.raises(InvalidPixelValuesError) as refused:
            _compile({"views": {"depth": {"kind": "image", "pixel_values": {**DEPTH, "invalid_values": [70000]}}}})
        assert str(refused.value) == "View 'depth': invalid pixel values: uint16 cannot hold the invalid value 70000."
        with pytest.raises(InvalidPixelValuesError, match="colormap"):
            _compile({"views": {"depth": {"kind": "image", "pixel_values": {**DEPTH, "colormap": "viridis"}}}})

    def test_from_schema_manifest(self):
        manifest = {
            "record": _serialize_table_schema(Record),
            "views": {"depth": {**_serialize_table_schema(Image), "pixel_values": DEPTH}},
        }
        info = resolve_dataset_info(ImportSpec.model_validate({"schema_manifest": manifest}))
        assert info.pixel_values["depth"].to_declaration() == DEPTH

        manifest["views"]["depth"]["pixel_values"] = {"modality": "depth"}
        with pytest.raises(InvalidPixelValuesError, match="dtype"):
            resolve_dataset_info(ImportSpec.model_validate({"schema_manifest": manifest}))

        manifest["views"] = {"clip": {**_serialize_table_schema(Video), "pixel_values": DEPTH}}
        with pytest.raises(InvalidPixelValuesError, match="neither images nor frames"):
            resolve_dataset_info(ImportSpec.model_validate({"schema_manifest": manifest}))


class TestExactNumbers:
    """DATA-66: a whole number beyond 2⁵³ − 1 keeps its value, given as a number or as a string of digits."""

    @pytest.mark.parametrize("given", [UINT64, UINT64_IN_JSON], ids=["numbers", "strings"])
    def test_the_import_spec_reads_them(self, tmp_path: Path, given: dict):
        info = _compile({"views": {"depth": {"kind": "image", "pixel_values": given}}})
        assert info.pixel_values["depth"].invalid_values == (18446744073709551615,)
        assert info.pixel_values["depth"].valid_range == (0, 18446744073709551614)

        # From a dataset.yaml, where a plain whole number or a quoted string of digits says it.
        spec = {
            "format": "pixano_jsonl",
            "dataset": {"name": "depth", "workspace": "image"},
            "schema": {"views": {"depth": {"kind": "image", "pixel_values": given}}},
        }
        (tmp_path / "dataset.yaml").write_text(yaml.safe_dump(spec))
        resolved = resolve_dataset_info(ImportSpec.from_yaml(tmp_path / "dataset.yaml"))
        assert resolved.pixel_values == info.pixel_values

        # From schema_manifest, which the export writes when the shorthand cannot say the schema (IO-40).
        manifest = {
            "record": _serialize_table_schema(Record),
            "views": {"depth": {**_serialize_table_schema(Image), "pixel_values": given}},
        }
        from_manifest = resolve_dataset_info(ImportSpec.model_validate({"schema_manifest": manifest}))
        assert from_manifest.pixel_values == info.pixel_values

    @pytest.mark.parametrize("given", [UINT64, UINT64_IN_JSON], ids=["numbers", "strings"])
    def test_the_plan_writes_them_as_strings(self, tmp_path: Path, given: dict):
        plan = analyze(_seed_uint64_folder(tmp_path / "raw"), _depth_spec(pixel_values=given))

        assert plan.report.is_valid
        assert plan.inferred_schema["views"]["depth"]["pixel_values"] == UINT64_ANSWERED
        assert plan.model_dump(mode="json")["inferred_schema"]["views"]["depth"]["pixel_values"] == UINT64_ANSWERED

    def test_the_export_writes_them_as_strings_and_the_round_trip_keeps_them(self, tmp_path: Path):
        first = import_dataset(
            _seed_uint64_folder(tmp_path / "raw"), tmp_path / "data1", _depth_spec(pixel_values=UINT64)
        )
        assert open_dataset(first.dataset_path).info.pixel_values["depth"].to_json() == UINT64_ANSWERED
        exported = export_dataset(open_dataset(first.dataset_path), tmp_path / "exported")

        declared = yaml.safe_load((exported / "dataset.yaml").read_text())
        assert declared["schema"]["views"]["depth"]["pixel_values"] == UINT64_IN_JSON

        second = import_dataset(
            exported,
            tmp_path / "data2",
            ImportSpec.from_yaml(exported / "dataset.yaml"),
            importer=PixanoJsonlImporter(),
        )
        imported_again = open_dataset(second.dataset_path).info.pixel_values["depth"]
        assert imported_again == open_dataset(first.dataset_path).info.pixel_values["depth"]
        assert imported_again.invalid_values == (18446744073709551615,)
        assert imported_again.valid_range == (0, 18446744073709551614)

    @pytest.mark.parametrize("given", [None, UINT64, UINT64_IN_JSON], ids=["none", "numbers", "strings"])
    def test_an_add_import_declaring_the_same_or_none_keeps_them(self, tmp_path: Path, given: dict | None):
        created = _toy_import(tmp_path, _toy_spec(pixel_values=UINT64))

        plan = analyze(
            "unused-source", _toy_spec("add", given), importer=ToyImporter(num_records=3), catalogue=_of(tmp_path)
        )
        assert plan.report.is_valid
        _toy_import(tmp_path, _toy_spec("add", given))

        assert open_dataset(created.dataset_path).info.pixel_values["image"].to_json() == UINT64_ANSWERED


class TestUnknownSchemaKeys:
    """IO-133: inside `schema`, only `kind`, `attrs` and a view's `pixel_values`."""

    @pytest.mark.parametrize(
        "schema,where",
        [
            ({"views": {"image": {"kind": "image", "atrs": {"a": "str"}}}}, "View 'image'"),
            ({"record": {"attrs": {}, "pixel_values": DEPTH}}, "record"),
            ({"entity": {"attr": {"category": "str"}}}, "entity"),
            ({"entity_dynamic_state": {"attrs": {}, "kind": "x", "extra": 1}}, "entity_dynamic_state"),
            ({"annotations": {"bbox": {"attrs": {}, "pixel_values": DEPTH}}}, "Annotation slot 'bbox'"),
        ],
    )
    def test_refused(self, schema: dict, where: str):
        with pytest.raises(SpecValidationError, match=rf"{where}: unknown key"):
            _compile(schema)

    def test_refused_in_the_record_that_lerobot_rebuilds(self, tmp_path: Path):
        spec = ImportSpec.model_validate({"format": "lerobot", "schema": {"record": {"atrs": {"operator": "str"}}}})

        plan = analyze(make_v3_dataset(tmp_path / "ds"), spec, importer=LeRobotImporter())

        assert "record: unknown key(s) atrs" in plan.report.findings["invalid_schema"].suggestion
        assert plan.report.findings["invalid_schema"].count == 1

    def test_an_analysis_that_does_not_read_the_schema_still_reports_them(self):
        """COCO's analyze does not read the schema: analyze resolves it, and reports what fails."""
        spec = ImportSpec.model_validate(
            {"format": "coco", "schema": {"views": {"image": {"kind": "image", "atrs": {}}}, "annotations": ["bbox"]}}
        )

        plan = analyze(COCO_SOURCE, spec, importer=CocoImporter())

        assert not plan.report.is_valid
        assert "View 'image': unknown key(s) atrs" in plan.report.findings["invalid_schema"].suggestion

    def test_refused_in_a_folder_of_media_whose_views_are_found_by_layout(self, tmp_path: Path):
        spec = ImportSpec.model_validate({"format": "pixano_jsonl", "schema": {"record": {"atrs": {"a": "str"}}}})

        plan = analyze(_seed_depth_folder(tmp_path / "raw"), spec)

        assert "record: unknown key(s) atrs" in plan.report.findings["invalid_schema"].suggestion

    def test_refused_as_a_finding_in_the_dataset_yaml_that_a_source_brings(self, tmp_path: Path):
        """The importer of a source with its own `dataset.yaml` reads the schema in its own analyze too."""
        source = tmp_path / "source"
        (source / "train" / "media").mkdir(parents=True)
        shutil.copy(sorted(DEPTH_IMAGES.glob("*.png"))[0], source / "train" / "media" / "depth_1.png")
        record = {"id": "b1", "views": {"depth": "media/depth_1.png"}}
        (source / "train" / "metadata.jsonl").write_text(json.dumps(record) + "\n")
        declared = {
            "pixano": 2,
            "format": "pixano_jsonl",
            "dataset": {"name": "unknown-key", "workspace": "image"},
            "schema": {"views": {"depth": {"kind": "image", "colour": "red"}}},
        }
        (source / "dataset.yaml").write_text(yaml.safe_dump(declared))

        plan = analyze(source, ImportSpec.from_yaml(source / "dataset.yaml"))

        assert not plan.report.is_valid
        assert "View 'depth': unknown key(s) colour" in plan.report.findings["invalid_schema"].suggestion

    def test_a_spec_that_declares_no_schema_may_not_resolve(self, tmp_path: Path):
        """An `--info-py` import declares no schema, and takes its own: analyze does not refuse it."""
        plan = analyze(_seed_depth_folder(tmp_path / "raw"), ImportSpec.model_validate({"format": "pixano_jsonl"}))
        assert plan.report.is_valid

    def test_known_keys_still_read(self):
        info = _compile(
            {
                "views": {"image": {"kind": "image", "attrs": {"reviewed": "bool"}}},
                "record": {"attrs": {"license": "str"}},
                "entity": {"attrs": {"category": "str"}},
                "annotations": {"bbox": {"attrs": {"quality": "float"}}},
            }
        )
        assert "reviewed" in info.views["image"].model_fields and "quality" in info.bbox.model_fields


def _seed_depth_folder(directory: Path) -> Path:
    directory.mkdir(parents=True)
    for image in sorted(DEPTH_IMAGES.glob("*.png")):
        shutil.copy(image, directory / image.name)
    return directory


def _seed_uint64_folder(directory: Path) -> Path:
    """Arrays of the type that the uint64 view declares: an import refuses a file of another type (IO-145)."""
    directory.mkdir(parents=True)
    for name, largest in (("near", 1500), ("far", 2**64 - 1)):
        np.save(directory / f"{name}.npy", np.array([[0, 1], [largest - 1, largest]], dtype=np.uint64))
    return directory


def _depth_spec(name: str = "depth", pixel_values: dict | None = DEPTH, **payload) -> ImportSpec:
    view: dict = {"kind": "image"}
    if pixel_values is not None:
        view["pixel_values"] = pixel_values
    return ImportSpec.model_validate(
        {
            "format": "pixano_jsonl",
            "dataset": {"name": name, "workspace": "image"},
            "schema": {"views": {"depth": view}},
            **payload,
        }
    )


class TestAnalyze:
    def test_the_plan_shows_them_with_the_schema(self, tmp_path: Path):
        plan = analyze(_seed_depth_folder(tmp_path / "raw"), _depth_spec())

        assert plan.report.is_valid
        assert plan.inferred_schema["views"]["depth"]["pixel_values"] == {"offset": 0.0, **DEPTH}

    def test_a_view_that_declares_none_shows_null(self, tmp_path: Path):
        plan = analyze(_seed_depth_folder(tmp_path / "raw"), _depth_spec(pixel_values=None))
        assert plan.inferred_schema["views"]["depth"]["pixel_values"] is None

    def test_invalid_pixel_values_are_an_error_finding_of_a_folder_of_media(self, tmp_path: Path):
        plan = analyze(_seed_depth_folder(tmp_path / "raw"), _depth_spec(pixel_values={**DEPTH, "scale": 0}))

        assert not plan.report.is_valid
        finding = plan.report.findings["invalid_pixel_values"]
        assert finding.count == 1 and "scale" in finding.suggestion
        assert "invalid_spec" not in plan.report.findings

    def test_invalid_pixel_values_are_an_error_finding_of_a_metadata_source(self, tmp_path: Path):
        source = tmp_path / "jsonl"
        (source / "train").mkdir(parents=True)
        shutil.copy(IMAGE_JPG_ASSET_URL, source / "train" / "a.jpg")
        (source / "train" / "metadata.jsonl").write_text(json.dumps({"views": {"image": "a.jpg"}}) + "\n")
        spec = ImportSpec.model_validate(
            {
                "format": "pixano_jsonl",
                "dataset": {"name": "jsonl", "workspace": "image"},
                "schema": {"views": {"image": {"kind": "image", "pixel_values": {"modality": "depth"}}}},
            }
        )

        plan = analyze(source, spec)

        assert not plan.report.is_valid
        assert "dtype" in plan.report.findings["invalid_pixel_values"].suggestion

    def test_invalid_pixel_values_are_an_error_finding_of_coco(self):
        spec = ImportSpec.model_validate(
            {
                "format": "coco",
                "schema": {
                    "views": {"image": {"kind": "image", "pixel_values": {**DEPTH, "dtype": "uint12"}}},
                    "annotations": ["bbox", "mask"],
                },
            }
        )

        plan = analyze(COCO_SOURCE, spec, importer=CocoImporter())

        assert not plan.report.is_valid
        assert "uint12" in plan.report.findings["invalid_pixel_values"].suggestion

    def test_an_integer_too_large_is_an_error_finding_not_a_crash(self, tmp_path: Path):
        plan = analyze(_seed_depth_folder(tmp_path / "raw"), _depth_spec(pixel_values={**DEPTH, "scale": 10**400}))
        assert f"scale: the whole number 1{'0' * 39}… is too large" in (
            plan.report.findings["invalid_pixel_values"].suggestion
        )

    def test_invalid_pixel_values_are_an_error_finding_of_lerobot(self, tmp_path: Path):
        spec = ImportSpec.model_validate(
            {"format": "lerobot", "schema": {"views": {"top": {"pixel_values": {**DEPTH, "dtype": "bool"}}}}}
        )

        plan = analyze(make_v3_dataset(tmp_path / "ds"), spec, importer=LeRobotImporter())

        assert plan.report.findings["invalid_pixel_values"].count == 1
        assert "invalid_schema" not in plan.report.findings

    def test_lerobot_keeps_them_beside_its_state_vectors(self, tmp_path: Path):
        spec = ImportSpec.model_validate({"format": "lerobot", "schema": {"views": {"top": {"pixel_values": DEPTH}}}})

        info = LeRobotImporter().resolve_info(spec, SourceRef.from_string(str(make_v3_dataset(tmp_path / "ds"))))

        assert info.timeseries is not None
        assert info.pixel_values["top"].to_declaration() == DEPTH


def _toy_spec(mode: str = "create", pixel_values: dict | None = None, schema_views: dict | None = None) -> ImportSpec:
    payload: dict = {
        "dataset": {"name": "toy_ds", "workspace": "image"},
        "format": "toy",
        "mode": mode,
        "ids": {"namespace": "toy"},
    }
    if pixel_values is not None:
        schema_views = {"image": {"kind": "image", "pixel_values": pixel_values}}
    if schema_views is not None:
        payload["schema"] = {"views": schema_views}
    return ImportSpec.model_validate(payload)


def _toy_import(data_dir: Path, spec: ImportSpec, **kwargs):
    return import_dataset("unused-source", data_dir, spec, importer=ToyImporter(num_records=3), **kwargs)


def _of(data_dir: Path):
    """The catalogue of the library of a data directory, which an analysis reads the dataset of an add from."""
    return catalogue_of(data_dir / "library")


class TestAddMode:
    def test_an_import_that_declares_none_takes_the_datasets(self, tmp_path: Path):
        created = _toy_import(tmp_path, _toy_spec(pixel_values=DEPTH))

        _toy_import(tmp_path, _toy_spec(mode="add"))

        dataset = open_dataset(created.dataset_path)
        assert dataset.info.pixel_values["image"].to_json() == {"offset": 0.0, **DEPTH}
        assert dataset.open_table("records").count_rows() == 3

    def test_the_same_declaration_written_otherwise_is_accepted(self, tmp_path: Path):
        _toy_import(tmp_path, _toy_spec(pixel_values=DEPTH))
        same = {**DEPTH, "offset": 0, "invalid_values": [65535, 0]}

        plan = analyze(
            "unused-source", _toy_spec("add", same), importer=ToyImporter(num_records=3), catalogue=_of(tmp_path)
        )

        assert plan.report.is_valid
        _toy_import(tmp_path, _toy_spec("add", same))

    def test_another_declaration_is_an_error_finding(self, tmp_path: Path):
        _toy_import(tmp_path, _toy_spec(pixel_values=DEPTH))
        other = _toy_spec("add", {**DEPTH, "unit": "mm"})

        plan = analyze("unused-source", other, importer=ToyImporter(num_records=3), catalogue=_of(tmp_path))

        finding = plan.report.findings["pixel_values_mismatch"]
        assert finding.count == 1
        assert finding.samples[0].json_pointer == "/schema/views/image/pixel_values"
        assert finding.suggestion == (
            "The import declares pixel values otherwise than the dataset: view 'image' has unit 'mm' here and 'm' "
            "in the dataset. Declare them as the dataset does, or declare none to take the dataset's."
        )
        with pytest.raises(SpecValidationError, match="Analysis found 1 error"):
            _toy_import(tmp_path, other)

    def test_each_view_declared_otherwise_is_a_finding(self, tmp_path: Path):
        both = {"image": {"kind": "image", "pixel_values": DEPTH}, "depth": {"kind": "image", "pixel_values": DEPTH}}
        _toy_import(tmp_path, _toy_spec(schema_views=both))
        other = {name: {**view, "pixel_values": {**DEPTH, "unit": "mm"}} for name, view in both.items()}

        plan = analyze(
            "unused-source",
            _toy_spec("add", schema_views=other),
            importer=ToyImporter(num_records=3),
            catalogue=_of(tmp_path),
        )

        finding = plan.report.findings["pixel_values_mismatch"]
        assert finding.count == 2
        assert {sample.json_pointer for sample in finding.samples} == {
            "/schema/views/image/pixel_values",
            "/schema/views/depth/pixel_values",
        }
        # One finding keeps one suggestion: it names both views.
        assert "view 'depth' has unit 'mm' here and 'm' in the dataset; view 'image' has unit 'mm'" in (
            finding.suggestion
        )

    def test_the_finding_points_at_schema_manifest_when_the_import_declares_them_there(self, tmp_path: Path):
        _toy_import(tmp_path, _toy_spec(pixel_values=DEPTH))
        manifest = {
            "record": _serialize_table_schema(Record),
            "views": {"image": {**_serialize_table_schema(Image), "pixel_values": {**DEPTH, "unit": "mm"}}},
        }
        spec = ImportSpec.model_validate(
            {
                "dataset": {"name": "toy_ds", "workspace": "image"},
                "format": "toy",
                "mode": "add",
                "schema_manifest": manifest,
            }
        )

        plan = analyze("unused-source", spec, importer=ToyImporter(num_records=3), catalogue=_of(tmp_path))

        sample = plan.report.findings["pixel_values_mismatch"].samples[0]
        assert sample.json_pointer == "/schema_manifest/views/image/pixel_values"

    def test_no_pixel_values_for_a_view_that_declares_none(self, tmp_path: Path):
        _toy_import(tmp_path, _toy_spec())

        plan = analyze(
            "unused-source", _toy_spec("add", DEPTH), importer=ToyImporter(num_records=3), catalogue=_of(tmp_path)
        )

        assert "pixel_values_mismatch" in plan.report.findings

    def test_the_import_refuses_a_plan_analyzed_without_the_dataset(self, tmp_path: Path):
        created = _toy_import(tmp_path, _toy_spec(pixel_values=DEPTH))
        dataset = open_dataset(created.dataset_path)
        versions = {name: dataset.open_table(name).version for name in dataset.info.tables}
        other = _toy_spec("add", {**DEPTH, "unit": "mm"})
        plan = analyze("unused-source", other, importer=ToyImporter(num_records=3))
        assert plan.report.is_valid

        with pytest.raises(SpecValidationError, match="view 'image' has unit 'mm' here and 'm' in the dataset"):
            _toy_import(tmp_path, other, plan=plan, job_id="adds-otherwise")

        # Refused before anything is written: no row, and no record of the import (IO-54).
        after = open_dataset(created.dataset_path)
        assert after.description == dataset.description
        assert {name: after.open_table(name).version for name in after.info.tables} == versions
        assert _of(tmp_path).find_import(after.incarnation, "adds-otherwise") is None

    def test_no_dataset_of_the_name_is_no_finding_of_analyze(self, tmp_path: Path):
        """The import says that it is missing, as for any add."""
        _toy_import(tmp_path, _toy_spec(pixel_values=DEPTH))
        spec = _toy_spec("add", {**DEPTH, "unit": "mm"}).model_copy(update={"dataset": DatasetSpec(name="other")})

        plan = analyze("unused-source", spec, importer=ToyImporter(num_records=3), catalogue=_of(tmp_path))

        assert plan.report.is_valid

    def test_a_dataset_of_another_layout_is_not_compared_and_the_import_refuses_it(self, tmp_path: Path):
        created = _toy_import(tmp_path, _toy_spec(pixel_values=DEPTH))
        give_layout_version(created.dataset_path, LAYOUT_VERSION - 1)
        other = _toy_spec("add", {**DEPTH, "unit": "mm"})

        plan = analyze("unused-source", other, importer=ToyImporter(num_records=3), catalogue=_of(tmp_path))

        assert plan.report.is_valid
        with pytest.raises(DatasetSpecVersionError, match="Import it again"):
            _toy_import(tmp_path, other, plan=plan)

    def test_an_overwrite_makes_the_dataset_again_and_may_declare_others(self, tmp_path: Path):
        created = _toy_import(tmp_path, _toy_spec(pixel_values=DEPTH))
        other = _toy_spec("overwrite", {**DEPTH, "unit": "mm"})

        plan = analyze("unused-source", other, importer=ToyImporter(num_records=3), catalogue=_of(tmp_path))
        assert plan.report.is_valid

        replaced = _toy_import(tmp_path, other)
        assert open_dataset(replaced.dataset_path).info.pixel_values["image"].unit == "mm"
        assert not created.dataset_path.exists()


class TestExport:
    def test_dataset_yaml_declares_them_and_the_round_trip_keeps_them(self, tmp_path: Path):
        """IO-40: import, export, import again gives the same ids and the same pixel values."""
        spec = _depth_spec(ids={"namespace": "depth"})
        first = import_dataset(_seed_depth_folder(tmp_path / "raw"), tmp_path / "data1", spec)
        exported = export_dataset(open_dataset(first.dataset_path), tmp_path / "exported")

        declared = yaml.safe_load((exported / "dataset.yaml").read_text())
        assert declared["schema"]["views"]["depth"]["pixel_values"] == DEPTH

        second = import_dataset(
            exported,
            tmp_path / "data2",
            ImportSpec.from_yaml(exported / "dataset.yaml"),
            importer=PixanoJsonlImporter(),
        )
        first_dataset, second_dataset = open_dataset(first.dataset_path), open_dataset(second.dataset_path)
        assert second_dataset.info.pixel_values == first_dataset.info.pixel_values
        assert sorted(row.id for row in second_dataset.get_data("images")) == sorted(
            row.id for row in first_dataset.get_data("images")
        )

    def test_schema_manifest_declares_them_when_the_shorthand_cannot(self, tmp_path: Path):
        # A vector is outside the shorthand: the exporter writes schema_manifest.
        exotic_record = type(
            "ExoticRecord", (Record,), {"__annotations__": {"embedding": Vector(4)}, "embedding": [0.0] * 4}
        )
        info = DatasetInfo(
            id="exotic",
            name="exotic",
            workspace=WorkspaceType.IMAGE,
            record=exotic_record,
            views={"depth": Image},
            pixel_values={"depth": DEPTH},
        )
        dataset = create_dataset(tmp_path / "library" / "exotic", info)

        exported = export_dataset(dataset, tmp_path / "exported")

        declared = yaml.safe_load((exported / "dataset.yaml").read_text())
        assert "schema" not in declared
        assert declared["schema_manifest"]["views"]["depth"]["pixel_values"] == DEPTH
        assert resolve_dataset_info(ImportSpec.from_yaml(exported / "dataset.yaml")).pixel_values == info.pixel_values
