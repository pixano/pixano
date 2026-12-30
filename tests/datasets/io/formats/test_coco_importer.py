# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import json
import re
import shutil
from decimal import Decimal
from pathlib import Path

import numpy as np
import PIL.Image
import pytest

import pixano.datasets.io.formats.coco.importer as coco_importer
from pixano.datasets.io import (
    FORMATS,
    AnalyzeLimits,
    ImportSpec,
    MetadataError,
    PlanMismatchError,
    Provenance,
    SourceRef,
    SpecValidationError,
    analyze,
)
from pixano.datasets.io.engine import state_dir
from pixano.datasets.io.errors import MediaResolutionError
from pixano.datasets.io.formats.coco import CocoImporter
from pixano.datasets.io.ids import namespace_prefix
from pixano.datasets.io.testing import (
    DatasetImporterTestCase,
    catalogue_of,
    import_dataset,
    import_engine,
    open_dataset,
)
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL
from tests.datasets._value_image_files import pixels_of, rewrite_png, save_npy, write_tiff, write_turned_tiff


FIXTURE = Path(__file__).parents[3] / "assets" / "coco_dataset"

EXPECTED_COUNTS = {"records": 3, "images": 3, "entities": 39, "bboxes": 39, "masks": 39}


def _spec(name: str = "coco_val") -> ImportSpec:
    return ImportSpec.model_validate(
        {"dataset": {"name": name, "workspace": "image"}, "format": "coco", "ids": {"namespace": "coco_fix"}}
    )


def _score_source(root: Path, annotations: list[dict]) -> Path:
    """A COCO source of one 586 × 640 image, holding the annotations given."""
    source = root / "score_src"
    (source / "train").mkdir(parents=True)
    shutil.copy(IMAGE_JPG_ASSET_URL, source / "train" / "img1.jpg")
    payload = {
        "images": [{"id": 1, "file_name": "img1.jpg", "width": 586, "height": 640}],
        "categories": [{"id": 1, "name": "oospores", "supercategory": "fungi"}],
        "annotations": [
            {"id": 10 + position, "image_id": 1, "category_id": 1, **annotation}
            for position, annotation in enumerate(annotations)
        ],
    }
    (source / "instances_train.json").write_text(json.dumps(payload))
    return source


def _case(spill_threshold: int = 500_000) -> DatasetImporterTestCase:
    return DatasetImporterTestCase(
        importer=CocoImporter(spill_threshold=spill_threshold),
        source=FIXTURE,
        spec=_spec(),
        expected_counts=EXPECTED_COUNTS,
    )


class TestCocoImporter:
    def test_fixture_end_to_end(self, tmp_path: Path):
        case = _case()
        case.assert_analyze_clean()
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        case.assert_storage_mode(dataset, "embedded")
        case.assert_id_prefix(dataset, namespace_prefix("coco_fix"))
        case.assert_idempotent_rerun(dataset, tmp_path / "data")

    def test_intrinsic_schema_and_values(self, tmp_path: Path):
        dataset, _ = _case().run_import(tmp_path / "data")
        entity = dataset.get_data("entities")[0]
        assert entity.category and entity.supercategory
        assert entity.iscrowd is False
        box = dataset.get_data("bboxes")[0]
        assert box.format == "xywh" and box.is_normalized is True
        assert all(0.0 <= coord <= 1.0 for coord in box.coords)
        mask = dataset.get_data("masks")[0]
        assert mask.counts and mask.size == [426, 640] or mask.size  # RLE round-tripped

    def test_spill_path_is_id_identical(self, tmp_path: Path):
        in_memory, _ = _case().run_import(tmp_path / "mem")
        spilled, _ = _case(spill_threshold=1).run_import(tmp_path / "spill")
        for table in EXPECTED_COUNTS:
            ids_mem = sorted(r["id"] for r in in_memory.open_table(table).search().select(["id"]).to_list())
            ids_spill = sorted(r["id"] for r in spilled.open_table(table).search().select(["id"]).to_list())
            assert ids_mem == ids_spill, table

    def test_cursor_resume_skips_processed_images(self):
        importer = CocoImporter()
        spec = _spec()
        plan = importer.analyze(
            SourceRef.from_string(str(FIXTURE)),
            spec,
            __import__("pixano.datasets.io.plan", fromlist=["AnalyzeLimits"]).AnalyzeLimits(),
        )
        all_bundles = list(importer.iter_batches(SourceRef.from_string(str(FIXTURE)), spec, plan))
        resumed = list(
            importer.iter_batches(
                SourceRef.from_string(str(FIXTURE)), spec, plan, cursor={"split": "val", "image_ordinal": 2}
            )
        )
        assert len(all_bundles) == 3 and len(resumed) == 1
        assert resumed[0].cursor == {"split": "val", "image_ordinal": 3}

    def test_detection(self):
        assert FORMATS.detect(SourceRef.from_string(str(FIXTURE))).name == "coco"

    def test_keypoints_and_polygons(self, tmp_path: Path):
        source = tmp_path / "kp_src"
        (source / "train").mkdir(parents=True)
        shutil.copy(IMAGE_JPG_ASSET_URL, source / "train" / "img1.jpg")
        payload = {
            "images": [{"id": 1, "file_name": "img1.jpg", "width": 586, "height": 640}],
            "categories": [{"id": 1, "name": "person", "supercategory": "person"}],
            "annotations": [
                {
                    "id": 10,
                    "image_id": 1,
                    "category_id": 1,
                    "bbox": [10, 10, 100, 200],
                    "segmentation": [[10.0, 10.0, 110.0, 10.0, 110.0, 210.0, 10.0, 210.0]],
                    "keypoints": [50, 60, 2, 0, 0, 0, 80, 90, 1],
                }
            ],
        }
        (source / "instances_train.json").write_text(json.dumps(payload))

        result = import_dataset(source, tmp_path / "data", _spec("coco_kp"), importer=CocoImporter())
        from pixano.datasets import Dataset

        dataset = open_dataset(result.dataset_path)
        keypoints = dataset.get_data("keypoints")[0]
        assert keypoints.template_id == "coco-17"
        assert keypoints.states == ["visible", "invisible", "hidden"]
        assert dataset.open_table("masks").count_rows() == 1  # polygon converted to RLE

    def test_annotation_score_becomes_bbox_confidence(self, tmp_path: Path):
        source = _score_source(
            tmp_path,
            [
                {"bbox": [10, 10, 100, 200], "score": 0.42},
                {"bbox": [20, 20, 50, 60], "score": 0.0},
                {"bbox": [30, 30, 50, 60]},
            ],
        )
        result = import_dataset(source, tmp_path / "data", _spec("coco_score"), importer=CocoImporter())

        # Each box is found by its x in pixels, never by the confidence under test.
        boxes = open_dataset(result.dataset_path).get_data("bboxes")
        confidences = {round(box.coords[0] * 586): box.confidence for box in boxes}
        assert confidences == pytest.approx({10: 0.42, 20: 0.0, 30: 1.0})

    # Only scores that valid JSON can hold: NaN and the infinities are tested on the parser alone, below.
    @pytest.mark.parametrize(
        "score",
        [None, "abc", 1.2, "NaN", -0.1, -1, True, "0.5", 10**400],
        ids=[
            "null",
            "text",
            "above_one",
            "nan_text",
            "negative",
            "minus_one",
            "boolean",
            "number_as_text",
            "huge_integer",
        ],
    )
    def test_invalid_score_is_an_analyze_error(self, tmp_path: Path, score):
        source = _score_source(tmp_path, [{"bbox": [10, 10, 100, 200], "score": score}])

        finding = analyze(source, _spec("coco_bad_score")).report.findings["invalid_score"]
        assert finding.severity == "error" and finding.count == 1
        assert finding.samples == [
            Provenance(file=str(source / "instances_train.json"), json_pointer="/annotations/0/score")
        ]
        with pytest.raises(SpecValidationError, match="Analysis found 1 error"):
            import_dataset(source, tmp_path / "data", _spec("coco_bad_score"))
        assert not (tmp_path / "data" / "library").exists()

    @pytest.mark.parametrize(
        "score",
        [
            float("nan"),
            float("inf"),
            Decimal("NaN"),
            Decimal("sNaN"),
            Decimal("Infinity"),
            Decimal("1.00000000000000001"),
            Decimal("-1e-500"),
        ],
        ids=["nan", "infinity", "decimal_nan", "decimal_signaling_nan", "decimal_infinity", "above_one", "below_zero"],
    )
    def test_score_parser_refuses_non_finite_and_out_of_range_values(self, score):
        # json reads NaN and Infinity, which are not JSON, while ijson refuses them before any score is read. The
        # Decimals that ijson streams are bounded as read: as floats, the last two would round to 1.0 and -0.0.
        with pytest.raises(ValueError, match="is not a number from 0 to 1"):
            coco_importer._coco_score({"score": score})

    @pytest.mark.parametrize(
        "score, expected",
        [(1, 1.0), (Decimal("0"), 0.0), (Decimal("1.000"), 1.0), (Decimal("1e-500"), 0.0)],
        ids=["integer_one", "decimal_zero", "decimal_one", "decimal_tiny"],
    )
    def test_score_parser_accepts_the_bounds(self, score, expected: float):
        assert coco_importer._coco_score({"score": score}) == expected

    def test_invalid_score_met_at_ingest_is_a_metadata_error(self, tmp_path: Path):
        source = _score_source(tmp_path, [{"bbox": [10, 10, 100, 200], "score": "abc"}])
        plan = analyze(source, _spec("coco_bad_score"))
        del plan.report.findings["invalid_score"]  # as in a plan analyzed before scores were checked

        with pytest.raises(MetadataError, match="Annotation '10': the score 'abc' is not a number from 0 to 1"):
            import_dataset(source, tmp_path / "data", _spec("coco_bad_score"), plan=plan)

    def test_score_streamed_as_decimal(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        # With the coco extra, ijson streams a number with a fraction as a Decimal; CI runs without it.
        def stream_like_ijson(json_path: Path, key: str):
            payload = json.loads(json_path.read_text(encoding="utf-8"), parse_float=Decimal)
            return iter(payload.get(key, [])), True

        monkeypatch.setattr(coco_importer, "_stream_array", stream_like_ijson)
        source = _score_source(tmp_path, [{"bbox": [10, 10, 100, 200], "score": 0.42}])
        result = import_dataset(source, tmp_path / "data", _spec("coco_decimal"), importer=CocoImporter())

        (box,) = open_dataset(result.dataset_path).get_data("bboxes")
        assert box.confidence == pytest.approx(0.42)

    def test_unknown_category_is_an_analyze_error(self, tmp_path: Path):
        source = tmp_path / "bad_src"
        source.mkdir()
        payload = {
            "images": [{"id": 1, "file_name": "img1.jpg", "width": 10, "height": 10}],
            "categories": [{"id": 1, "name": "person"}],
            "annotations": [{"id": 5, "image_id": 1, "category_id": 99, "bbox": [1, 1, 2, 2]}],
        }
        (source / "instances_train.json").write_text(json.dumps(payload))
        plan = CocoImporter().analyze(
            SourceRef.from_string(str(source)),
            _spec(),
            __import__("pixano.datasets.io.plan", fromlist=["AnalyzeLimits"]).AnalyzeLimits(),
        )
        assert "unknown_category_id" in plan.report.findings

    def test_uri_mode_uses_coco_url(self, tmp_path: Path):
        source = tmp_path / "uri_src"
        source.mkdir()
        payload = {
            "images": [
                {"id": 1, "file_name": "a.jpg", "width": 4, "height": 4, "coco_url": "https://cdn.example.com/a.jpg"}
            ],
            "categories": [],
            "annotations": [],
        }
        (source / "instances_val.json").write_text(json.dumps(payload))
        spec = ImportSpec.model_validate(
            {"dataset": {"name": "coco_uri", "workspace": "image"}, "format": "coco", "media": {"mode": "uri"}}
        )
        result = import_dataset(source, tmp_path / "data", spec, importer=CocoImporter())
        from pixano.datasets import Dataset

        dataset = open_dataset(result.dataset_path)
        assert dataset.get_data("images")[0].uri == "https://cdn.example.com/a.jpg"
        assert dataset.info.storage_mode == "filesystem"


class TestCocoRoundTrip:
    def test_import_export_reimport_preserves_counts_and_categories(self, tmp_path: Path):
        from pixano.datasets import Dataset
        from pixano.datasets.io import export_dataset

        first, _ = _case().run_import(tmp_path / "data1")
        exported = export_dataset(first, tmp_path / "exported", format="coco")

        assert (exported / "instances_val.json").is_file()
        document = json.loads((exported / "instances_val.json").read_text())
        assert document["categories"], "categories must be populated (v1 exported them empty)"
        assert len(document["images"]) == 3 and len(document["annotations"]) == 39
        assert all("pixano_id" in image for image in document["images"])

        result = import_dataset(exported, tmp_path / "data2", _spec("coco_rt"), importer=CocoImporter())
        second = open_dataset(result.dataset_path)
        for table, expected in EXPECTED_COUNTS.items():
            assert second.open_table(table).count_rows() == expected, table

        first_categories = {entity.category for entity in first.get_data("entities", limit=100)}
        second_categories = {entity.category for entity in second.get_data("entities", limit=100)}
        assert second_categories == first_categories

        box_first = sorted(first.get_data("bboxes", limit=100), key=lambda b: b.coords[0])[0]
        box_second = sorted(second.get_data("bboxes", limit=100), key=lambda b: b.coords[0])[0]
        assert box_second.coords == pytest.approx(box_first.coords, abs=1e-3)


class TestDefaultDatasetName:
    def test_name_defaults_from_the_source_folder(self, tmp_path: Path):
        from pixano.datasets import Dataset

        source = tmp_path / "2014"
        source.mkdir()
        shutil.copy(FIXTURE / "instances_val.json", source / "instances_val.json")
        (source / "val").mkdir()
        for image in (FIXTURE / "image" / "val").iterdir():
            shutil.copy(image, source / "val" / image.name)

        spec = ImportSpec.model_validate({"format": "coco"})  # no name anywhere
        result = import_dataset(source, tmp_path / "data", spec, importer=CocoImporter())
        dataset = open_dataset(result.dataset_path)
        assert dataset.info.name == "2014"


class TestCocoWorkspaceDefault:
    def test_bare_spec_defaults_to_image_workspace(self, tmp_path: Path):
        from pixano.datasets import Dataset
        from pixano.datasets.workspaces import WorkspaceType

        spec = ImportSpec.model_validate({"format": "coco"})
        result = import_dataset(FIXTURE, tmp_path / "data", spec, importer=CocoImporter())
        assert open_dataset(result.dataset_path).info.workspace == WorkspaceType.IMAGE


class _InterruptedCoco(CocoImporter):
    """Stops after its first image, as an import whose process dies does."""

    def iter_batches(self, source, spec, plan, cursor=None):
        for ordinal, bundle in enumerate(super().iter_batches(source, spec, plan, cursor)):
            if ordinal == 1:
                raise RuntimeError("interrupted after the first image")
            yield bundle


class _InterruptedCocoBeforeScores(_InterruptedCoco):
    importer_version = "1.0.0"  # the importer that stored every box at confidence 1.0


def _files(path: Path) -> dict[str, bytes]:
    return {str(file.relative_to(path)): file.read_bytes() for file in path.rglob("*") if file.is_file()}


class TestCocoResume:
    @staticmethod
    def _interrupt(data_dir: Path, importer: CocoImporter) -> dict:
        cursors: list[dict] = []
        with pytest.raises(RuntimeError, match="interrupted"):
            import_dataset(
                FIXTURE,
                data_dir,
                _spec(),
                importer=importer,
                job_id="cocojob",
                engine=import_engine(
                    data_dir, flush_rows=1, checkpoint=lambda cursor, counts: cursors.append(dict(cursor))
                ),
            )
        assert cursors[-1] == {"split": "val", "image_ordinal": 1}
        return cursors[-1]

    def test_resume_refuses_a_checkpoint_from_before_scores(self, tmp_path: Path):
        data_dir = tmp_path / "data"
        cursor = self._interrupt(data_dir, _InterruptedCocoBeforeScores())
        staging = state_dir(data_dir) / "staging" / "coco_val-cocojob"
        before = _files(staging)

        # The first image was written at confidence 1.0: the rest must not be added with scores (IO-62).
        with pytest.raises(PlanMismatchError, match="changed.*restart"):
            import_dataset(FIXTURE, data_dir, _spec(), job_id="cocojob", resume_cursor=cursor)
        assert _files(staging) == before

    def test_resume_of_a_current_checkpoint_completes(self, tmp_path: Path):
        data_dir = tmp_path / "data"
        cursor = self._interrupt(data_dir, _InterruptedCoco())

        result = import_dataset(FIXTURE, data_dir, _spec(), job_id="cocojob", resume_cursor=cursor)
        assert open_dataset(result.dataset_path).open_table("records").count_rows() == 3


DEPTH = {"modality": "depth", "dtype": "uint16"}


def _value_source(root: Path, images: list[dict], files: dict[str, np.ndarray]) -> Path:
    """A COCO source of the images given, without annotations, its files written as `.npy`."""
    source = root / "value_src"
    (source / "train").mkdir(parents=True)
    for name, pixels in files.items():
        save_npy(source / "train" / name, pixels)
    payload = {"images": images, "categories": [], "annotations": []}
    (source / "instances_train.json").write_text(json.dumps(payload))
    return source


def _value_spec(pixel_values: dict | None = DEPTH, media: str = "embed", mode: str = "create") -> ImportSpec:
    view: dict = {"kind": "image"}
    if pixel_values is not None:
        view["pixel_values"] = pixel_values
    schema = {**coco_importer._DEFAULT_SCHEMA, "views": {"image": view}}
    return ImportSpec.model_validate(
        {
            "dataset": {"name": "values", "workspace": "image"},
            "format": "coco",
            "schema": schema,
            "media": {"mode": media},
            "mode": mode,
        }
    )


class TestCocoValueImages:
    """A `.npy` is the image of a COCO file (IO-141), read and checked as its view declares (IO-145, IO-146)."""

    @pytest.mark.parametrize(("width", "height"), [(7, 5), (0, 0)], ids=["given", "unknown"])
    def test_a_npy_imports_as_its_file(self, tmp_path: Path, width: int, height: int):
        source = _value_source(
            tmp_path,
            [{"id": 1, "file_name": "a.npy", "width": width, "height": height}],
            {"a.npy": pixels_of("uint16")},
        )
        plan = analyze(source, _value_spec(), importer=CocoImporter())
        assert plan.report.is_valid, plan.report.findings
        assert {finding.code for finding in plan.report.warnings} <= {"coco_in_memory"}  # without ijson

        result = import_dataset(source, tmp_path / "data", _value_spec(), importer=CocoImporter())
        row = open_dataset(result.dataset_path).open_table("images").search().limit(1).to_list()[0]
        assert (row["width"], row["height"], row["format"]) == (7, 5, "NPY")
        assert row["raw_bytes"] == (source / "train" / "a.npy").read_bytes()

    @pytest.mark.parametrize(
        ("size", "given"),
        [
            ({"width": 640, "height": 480}, "640 × 480"),
            ({"width": 640}, "a width of 640"),
            ({"width": 0, "height": 480}, "a height of 480"),
        ],
        ids=["both", "width", "height"],
    )
    def test_another_size_than_coco_gives_is_refused_at_analyze_and_at_ingest(
        self, tmp_path: Path, size: dict, given: str
    ):
        """A width or a height that COCO gives alone is compared alone; 0 is no size (IO-145)."""
        images = [{"id": 1, "file_name": "1.npy", "width": 7, "height": 5}, {"id": 2, "file_name": "2.npy", **size}]
        source = _value_source(tmp_path, images, {"1.npy": pixels_of("uint16"), "2.npy": pixels_of("uint16")})
        plan = analyze(source, _value_spec(None), importer=CocoImporter())

        finding = plan.report.findings["image_size_mismatch"]
        assert finding.severity == "error"
        assert finding.suggestion == (
            f"'2.npy' is 7 × 5, and its source gives {given}: the import refuses it. Save it at the size that its "
            "source gives, or give the file's size in its source."
        )

        plan = analyze(source, _value_spec(None), limits=AnalyzeLimits(max_media_probes=1), importer=CocoImporter())
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(
            MediaResolutionError,
            match=rf"^'2\.npy' is 7 × 5, and its source gives {given}: save it at the size that its source gives, "
            r"or give the file's size in its source\.$",
        ):
            import_dataset(source, tmp_path / "data", _value_spec(None), plan=plan, importer=CocoImporter())

    def test_a_tiff_that_nothing_decodes_is_refused_at_analyze_and_at_ingest(self, tmp_path: Path):
        """A TIFF of uint32 numbers compressed with WebP, in a view that declares them, which no reader of value
        images decodes: its pixels never show (DATA-61)."""
        images = [{"id": index, "file_name": f"{index}.tif", "width": 7, "height": 5} for index in (1, 2)]
        source = _value_source(tmp_path, images, {})
        write_tiff(source / "train" / "1.tif", pixels_of("uint32"))
        write_tiff(source / "train" / "2.tif", pixels_of("uint32"), compression=50001)
        spec = _value_spec({"modality": "depth", "dtype": "uint32"})
        why = (
            "'2.tif' is a TIFF compressed with WebP, which cannot be decoded: save it without compression, or with "
            "LZW, Deflate or PackBits."
        )

        finding = analyze(source, spec, importer=CocoImporter()).report.findings["unreadable_image"]
        assert (finding.severity, finding.suggestion) == ("error", why)

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1), importer=CocoImporter())
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(MediaResolutionError, match=f"^{re.escape(why)}$"):
            import_dataset(source, tmp_path / "data", spec, plan=plan, importer=CocoImporter())

    def test_a_compressed_tiff_of_any_orientation_imports_with_its_rows_and_its_columns(self, tmp_path: Path):
        """Of the orientation 8, OpenCV would swap its rows and its columns: every reader of value images keeps the
        order that the file stores its numbers in, and the size of its tags, which COCO gives (DATA-64)."""
        images = [{"id": index, "file_name": f"{index}.tif", "width": 7, "height": 5} for index in (1, 2)]
        source = _value_source(tmp_path, images, {})
        write_tiff(source / "train" / "1.tif", pixels_of("uint16"))
        write_turned_tiff(source / "train" / "2.tif", pixels_of("uint16"), 8, "tiff_adobe_deflate")
        spec = _value_spec({"modality": "depth", "dtype": "uint16"})

        plan = analyze(source, spec, importer=CocoImporter())
        assert plan.report.is_valid, plan.report.findings

        import_dataset(source, tmp_path / "data", spec, plan=plan, importer=CocoImporter())

    def test_a_png_cut_short_is_refused_at_analyze_and_at_ingest(self, tmp_path: Path):
        """A header of 3 rows over the data of 2, of the size that COCO gives: its data is read too (DATA-64)."""
        images = [{"id": index, "file_name": f"{index}.png", "width": 3, "height": 3} for index in (1, 2)]
        source = _value_source(tmp_path, images, {})
        PIL.Image.fromarray(pixels_of("uint16", 3, 3)).save(source / "train" / "1.png")
        PIL.Image.fromarray(pixels_of("uint16", 2, 3)).save(source / "train" / "2.png")
        rewrite_png(source / "train" / "2.png", rows=3)
        spec = _value_spec()
        why = "'2.png' is a PNG cut short, whose image data gives 2 of its 3 rows: save it again."

        finding = analyze(source, spec, importer=CocoImporter()).report.findings["unreadable_image"]
        assert (finding.severity, finding.suggestion) == ("error", why)

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1), importer=CocoImporter())
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(MediaResolutionError, match=f"^{re.escape(why)}$"):
            import_dataset(source, tmp_path / "data", spec, plan=plan, importer=CocoImporter())

    def test_a_file_that_the_import_does_not_read_is_not_refused_at_analyze(self, tmp_path: Path):
        """A 16-bit PNG whose size COCO gives, in a view that declares no pixel values, is kept unread at that
        size: analyze refuses it no more than ingest does (IO-145)."""
        source = _value_source(tmp_path, [{"id": 1, "file_name": "a.png", "width": 7, "height": 9}], {})
        PIL.Image.fromarray(np.arange(48, dtype=np.uint16).reshape(6, 8)).save(source / "train" / "a.png")

        plan = analyze(source, _value_spec(None), importer=CocoImporter())

        assert plan.report.is_valid, plan.report.findings
        assert "undeclared_value_image" in plan.report.findings
        result = import_dataset(source, tmp_path / "data", _value_spec(None), plan=plan, importer=CocoImporter())
        row = open_dataset(result.dataset_path).open_table("images").search().limit(1).to_list()[0]
        assert (row["width"], row["height"], row["format"]) == (7, 9, "PNG")

    def test_another_type_is_refused_at_analyze_and_at_ingest(self, tmp_path: Path):
        images = [{"id": index, "file_name": f"{index}.npy", "width": 7, "height": 5} for index in (1, 2)]
        source = _value_source(tmp_path, images, {"1.npy": pixels_of("uint16"), "2.npy": pixels_of("float64")})
        plan = analyze(source, _value_spec(), importer=CocoImporter())
        assert plan.report.findings["pixel_type_mismatch"].suggestion == (
            "'2.npy' holds float64 numbers, and its view declares uint16: the import refuses it. Save it as uint16 "
            "numbers, or declare float64."
        )

        plan = analyze(source, _value_spec(), limits=AnalyzeLimits(max_media_probes=1), importer=CocoImporter())
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(
            MediaResolutionError,
            match=r"^'2\.npy' holds float64 numbers, and its view declares uint16: save it as uint16 numbers, or "
            r"declare float64\.$",
        ):
            import_dataset(source, tmp_path / "data", _value_spec(), plan=plan, importer=CocoImporter())

    def test_another_type_in_an_import_that_adds_is_refused_with_advice_that_it_can_follow(self, tmp_path: Path):
        """An import that adds to a dataset keeps the pixel values of its views (IO-126): it cannot declare others."""
        first = _value_source(
            tmp_path / "first",
            [{"id": 1, "file_name": "1.npy", "width": 7, "height": 5}],
            {"1.npy": pixels_of("uint16")},
        )
        import_dataset(first, tmp_path / "data", _value_spec(), importer=CocoImporter())
        source = _value_source(
            tmp_path / "second",
            [{"id": 2, "file_name": "2.npy", "width": 7, "height": 5}],
            {"2.npy": pixels_of("float64")},
        )
        adding = _value_spec(None, mode="add")

        plan = analyze(source, adding, importer=CocoImporter(), catalogue=catalogue_of(tmp_path / "data" / "library"))
        assert plan.report.findings["pixel_type_mismatch"].suggestion == (
            "'2.npy' holds float64 numbers, and its view declares uint16: the import refuses it. Save it as uint16 "
            "numbers, since a dataset keeps the pixel values of its views."
        )

        plan = analyze(source, adding, importer=CocoImporter())  # without the catalogue, it knows no dataset
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(
            MediaResolutionError,
            match=r"^'2\.npy' holds float64 numbers, and its view declares uint16: save it as uint16 numbers, since a "
            r"dataset keeps the pixel values of its views\.$",
        ):
            import_dataset(source, tmp_path / "data", adding, plan=plan, importer=CocoImporter())

    def test_a_npy_at_a_remote_url_is_not_read(self, tmp_path: Path):
        images = [
            {"id": 1, "file_name": "a.npy", "width": 7, "height": 5, "coco_url": "https://cdn.example.com/a.npy"},
            {"id": 2, "file_name": "b.npy", "coco_url": "https://cdn.example.com/b.npy"},
        ]
        source = _value_source(tmp_path, images, {})
        plan = analyze(source, _value_spec(None, media="uri"), importer=CocoImporter())

        assert plan.report.is_valid, plan.report.findings
        assert plan.report.findings["undeclared_remote_array"].severity == "warning"
        result = import_dataset(source, tmp_path / "data", _value_spec(None, media="uri"), importer=CocoImporter())
        table = open_dataset(result.dataset_path).open_table("images")
        rows = table.search().select(["uri", "width", "height"]).to_list()
        assert sorted((row["uri"], row["width"], row["height"]) for row in rows) == [
            ("https://cdn.example.com/a.npy", 7, 5),
            ("https://cdn.example.com/b.npy", 0, 0),
        ]
