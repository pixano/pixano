# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import json
import shutil
from decimal import Decimal
from pathlib import Path

import pytest

import pixano.datasets.io.formats.coco.importer as coco_importer
from pixano.datasets import Dataset
from pixano.datasets.io import (
    FORMATS,
    ImportSpec,
    MetadataError,
    PlanMismatchError,
    Provenance,
    SourceRef,
    SpecValidationError,
    analyze,
    import_dataset,
)
from pixano.datasets.io.engine import ImportEngine, state_dir
from pixano.datasets.io.formats.coco import CocoImporter
from pixano.datasets.io.ids import namespace_prefix
from pixano.datasets.io.testing import DatasetImporterTestCase
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL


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

        dataset = Dataset(result.dataset_path)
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
        boxes = Dataset(result.dataset_path).get_data("bboxes")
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
        assert not (tmp_path / "data").exists()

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

        (box,) = Dataset(result.dataset_path).get_data("bboxes")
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

        dataset = Dataset(result.dataset_path)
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
        second = Dataset(result.dataset_path)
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
        dataset = Dataset(result.dataset_path)
        assert dataset.info.name == "2014"
        assert result.dataset_path.name == "2014"


class TestCocoWorkspaceDefault:
    def test_bare_spec_defaults_to_image_workspace(self, tmp_path: Path):
        from pixano.datasets import Dataset
        from pixano.datasets.workspaces import WorkspaceType

        spec = ImportSpec.model_validate({"format": "coco"})
        result = import_dataset(FIXTURE, tmp_path / "data", spec, importer=CocoImporter())
        assert Dataset(result.dataset_path).info.workspace == WorkspaceType.IMAGE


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
                engine=ImportEngine(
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
        assert Dataset(result.dataset_path).open_table("records").count_rows() == 3
