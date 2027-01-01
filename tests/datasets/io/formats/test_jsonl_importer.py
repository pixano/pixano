# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import json
import re
import shutil
from pathlib import Path

import numpy as np
import PIL.Image
import pytest

from pixano.datasets.io import FORMATS, AnalyzeLimits, ImportSpec, SourceRef, analyze, ffprobe_available
from pixano.datasets.io.errors import MediaResolutionError
from pixano.datasets.io.formats.pixano_jsonl import PixanoJsonlImporter
from pixano.datasets.io.ids import namespace_prefix
from pixano.datasets.io.testing import DatasetImporterTestCase, import_dataset, open_dataset
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL, IMAGE_PNG_ASSET_URL, VIDEO_MP4_ASSET_URL
from tests.datasets._value_image_files import (
    BROKEN_NPY,
    break_npy,
    pixels_of,
    rewrite_png,
    save_npy,
    write_tiff,
    write_turned_tiff,
)


CORPUS_ROOT = Path(__file__).parents[3] / "assets" / "jsonl_v2"

# Media each corpus references, materialized from the sample assets at test time.
MEDIA: dict[str, dict[str, Path]] = {
    "voc_like": {"train/JPEGImages/000042.jpg": IMAGE_JPG_ASSET_URL},
    "multiview": {"train/rgb/000001.jpg": IMAGE_JPG_ASSET_URL, "train/thermal/000001.jpg": IMAGE_PNG_ASSET_URL},
    "video_track": {"train/videos/bear.mp4": VIDEO_MP4_ASSET_URL},
    "vqa": {"train/000001.jpg": IMAGE_JPG_ASSET_URL},
    "mel": {"train/images/eiffel.jpg": IMAGE_JPG_ASSET_URL},
    "frames_masks": {},
    "lerobot_window": {},
    "mixed_media": {"train/photo.jpg": IMAGE_JPG_ASSET_URL},
}

SPECS: dict[str, dict] = {
    "voc_like": {
        "dataset": {"name": "voc_like", "workspace": "image"},
        "schema": {
            "record": {"attrs": {"license": "str"}},
            "entity": {"attrs": {"category": "str", "is_difficult": {"type": "bool", "default": False}}},
            "annotations": ["bbox", "keypoint", "mask"],
        },
    },
    "multiview": {
        "dataset": {"name": "multiview", "workspace": "image"},
        "schema": {
            "views": {"rgb": {"kind": "image"}, "thermal": {"kind": "image"}},
            "entity": {"attrs": {"category": "str"}},
            "annotations": ["bbox", "multi_path"],
        },
    },
    "video_track": {
        "dataset": {"name": "video_track", "workspace": "video"},
        "schema": {
            "views": {"camera": {"kind": "video"}},
            "entity": {"attrs": {"category": "str"}},
            "entity_dynamic_state": {"attrs": {"occluded": {"type": "bool", "default": False}}},
            "annotations": ["bbox", "tracklet"],
        },
    },
    "frames_masks": {
        "dataset": {"name": "frames_masks", "workspace": "video"},
        "schema": {
            "views": {"camera": {"kind": "sequence_frames"}},
            "annotations": ["mask", "tracklet"],
        },
    },
    "vqa": {
        "dataset": {"name": "vqa", "workspace": "image_vqa"},
        "schema": {"annotations": ["message"]},
    },
    "mel": {
        "dataset": {"name": "mel", "workspace": "image_text_entity_linking"},
        "schema": {
            "views": {"image": {"kind": "image"}, "text": {"kind": "text"}},
            "entity": {"attrs": {"name": "str"}},
            "annotations": {
                "bbox": {"attrs": {"annotator": "str"}},
                "text_span": {"attrs": {"role": "str"}},
            },
        },
    },
    "lerobot_window": {
        "dataset": {"name": "lerobot_window", "workspace": "video"},
        "schema": {
            "views": {"cam_top": {"kind": "video"}, "cam_wrist": {"kind": "video"}},
            "record": {
                "attrs": {
                    "episode_index": "int",
                    "tasks": {"type": "str", "collection": True},
                    "length": "int",
                }
            },
            "annotations": ["bbox"],
        },
    },
    "mixed_media": {
        "dataset": {"name": "mixed_media", "workspace": "image"},
        "schema": {
            "views": {"image": {"kind": "image"}, "clip": {"kind": "video"}},
            "entity": {"attrs": {"category": "str"}},
            "annotations": ["classification"],
        },
    },
}

EXPECTED_COUNTS: dict[str, dict[str, int]] = {
    "voc_like": {"records": 1, "images": 1, "entities": 1, "bboxes": 1, "keypoints": 1, "masks": 1},
    "multiview": {"records": 1, "images": 2, "entities": 1, "bboxes": 1, "multi_paths": 1},
    "video_track": {"records": 1, "videos": 1, "entities": 1, "tracklets": 1, "entity_dynamic_states": 1, "bboxes": 2},
    "frames_masks": {"records": 1, "sequence_frames": 2, "entities": 2, "masks": 3, "tracklets": 2},
    "vqa": {"records": 1, "images": 1, "messages": 2},
    "mel": {"records": 1, "images": 1, "texts": 1, "entities": 1, "bboxes": 1, "text_spans": 1},
    "lerobot_window": {"records": 1, "videos": 2},
    "mixed_media": {"records": 1, "images": 1, "videos": 1, "entities": 1, "classifications": 1},
}

EXPECTED_STORAGE: dict[str, str] = {
    "voc_like": "embedded",
    "multiview": "embedded",
    "video_track": "embedded",
    "frames_masks": "embedded",
    "vqa": "embedded",
    "mel": "embedded",
    "lerobot_window": "filesystem",
    "mixed_media": "mixed",
}

NEEDS_FFPROBE = {"video_track"}


def materialize_corpus(name: str, tmp_path: Path) -> Path:
    """Copy a golden corpus and its media into a temp source directory."""
    source_dir = tmp_path / name
    shutil.copytree(CORPUS_ROOT / name, source_dir)
    for relative, asset in MEDIA[name].items():
        target = source_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(asset, target)
    if name == "frames_masks":
        frames_dir = source_dir / "train" / "frames" / "bear"
        masks_dir = source_dir / "train" / "masks" / "bear"
        frames_dir.mkdir(parents=True)
        masks_dir.mkdir(parents=True)
        for frame_index, values in enumerate([{1}, {1, 2}]):
            shutil.copy(IMAGE_JPG_ASSET_URL, frames_dir / f"{frame_index:05d}.jpg")
            mask = np.zeros((8, 8), dtype=np.uint8)
            for value in values:
                mask[value, :] = value
            PIL.Image.fromarray(mask).save(masks_dir / f"{frame_index:05d}.png")
    return source_dir


def _case(name: str, tmp_path: Path) -> DatasetImporterTestCase:
    return DatasetImporterTestCase(
        importer=PixanoJsonlImporter(),
        source=materialize_corpus(name, tmp_path),
        spec=ImportSpec.model_validate({**SPECS[name], "ids": {"namespace": name}}),
        expected_counts=EXPECTED_COUNTS[name],
    )


class TestGoldenCorporaImport:
    @pytest.mark.parametrize("name", sorted(SPECS))
    def test_corpus_end_to_end(self, name: str, tmp_path: Path):
        if name in NEEDS_FFPROBE and not ffprobe_available():
            pytest.skip("ffprobe not installed")
        case = _case(name, tmp_path / "src")
        case.assert_analyze_clean()
        dataset, result = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        case.assert_storage_mode(dataset, EXPECTED_STORAGE[name])
        case.assert_idempotent_rerun(dataset, tmp_path / "data")

    def test_derived_ids_carry_namespace(self, tmp_path: Path):
        case = _case("multiview", tmp_path / "src")
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_id_prefix(dataset, namespace_prefix("multiview"))

    def test_video_window_row(self, tmp_path: Path):
        case = _case("lerobot_window", tmp_path / "src")
        dataset, _ = case.run_import(tmp_path / "data")
        videos = sorted(dataset.get_data("videos"), key=lambda v: v.logical_name)
        assert [v.logical_name for v in videos] == ["cam_top", "cam_wrist"]
        assert videos[0].from_timestamp == 68.27
        assert videos[0].to_timestamp == 82.0
        assert videos[0].num_frames == round((82.0 - 68.27) * 30)
        assert videos[0].uri.startswith("https://huggingface.co/")

    def test_explicit_id_is_preserved(self, tmp_path: Path):
        case = _case("voc_like", tmp_path / "src")
        dataset, _ = case.run_import(tmp_path / "data")
        assert dataset.get_data("records")[0].id == "voc_000042"
        assert dataset.get_data("records")[0].license == "voc2007"

    def test_vqa_message_numbering(self, tmp_path: Path):
        case = _case("vqa", tmp_path / "src")
        dataset, _ = case.run_import(tmp_path / "data")
        messages = sorted(dataset.get_data("messages"), key=lambda m: m.type)
        answer, question = messages
        assert question.number == 0 and answer.number == 0
        assert question.question_type == "SINGLE_CHOICE"
        assert question.conversation_id == answer.conversation_id

    def test_sidecar_masks_and_tracklets(self, tmp_path: Path):
        case = _case("frames_masks", tmp_path / "src")
        dataset, _ = case.run_import(tmp_path / "data")
        tracklets = {t.entity_id: (t.start_timestep, t.end_timestep) for t in dataset.get_data("tracklets")}
        entities = dataset.get_data("entities")
        assert len(entities) == 2
        spans = sorted(tracklets.values())
        assert spans == [(0, 1), (1, 1)]  # object 1 in both frames, object 2 only in frame 1

    def test_detection(self, tmp_path: Path):
        source_dir = materialize_corpus("voc_like", tmp_path)
        detected = FORMATS.detect(SourceRef.from_string(str(source_dir)))
        assert detected.name == "pixano_jsonl"

    def test_media_only_mode(self, tmp_path: Path):
        source_dir = tmp_path / "raw"
        (source_dir / "train").mkdir(parents=True)
        for stem in ("a", "b", "c"):
            shutil.copy(IMAGE_JPG_ASSET_URL, source_dir / "train" / f"{stem}.jpg")
        spec = ImportSpec.model_validate({"dataset": {"name": "raw_images", "workspace": "image"}})
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(),
            source=source_dir,
            spec=spec,
            expected_counts={"records": 3, "images": 3},
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        case.assert_storage_mode(dataset, "embedded")

    def test_annotation_attrs_are_imported(self, tmp_path: Path):
        case = _case("mel", tmp_path / "src")
        dataset, _ = case.run_import(tmp_path / "data")
        bboxes = dataset.get_data("bboxes")
        text_spans = dataset.get_data("text_spans")
        assert len(bboxes) == 1
        assert len(text_spans) == 1
        assert bboxes[0].annotator == "alice"
        assert text_spans[0].role == "title"


class TestAnnotationAttrGuards:
    """Annotation-level attrs get the same preflight + typed-error treatment as record/entity attrs."""

    _SPEC = {
        "format": "pixano_jsonl",
        "dataset": {"name": "guards", "workspace": "image"},
        "schema": {"annotations": {"bbox": {"attrs": {"annotator": "str"}}}},
    }

    def _source(self, tmp_path: Path, attrs_json: str) -> Path:
        split = tmp_path / "src" / "train"
        split.mkdir(parents=True)
        shutil.copy(IMAGE_JPG_ASSET_URL, split / "a.jpg")
        line = (
            '{"id": "r1", "views": {"image": "a.jpg"}, "entities": [{"annotations": '
            '[{"kind": "bbox", "coords": [0.1, 0.1, 0.2, 0.2], "format": "xywh", "is_normalized": true, '
            '"attrs": ' + attrs_json + "}]}]}"
        )
        (split / "metadata.jsonl").write_text(line + "\n", encoding="utf-8")
        return tmp_path / "src"

    def test_unknown_annotation_attr_reported(self, tmp_path: Path):
        from pixano.datasets.io import analyze

        source = self._source(tmp_path, '{"annotatr": "alice"}')  # typo'd attr
        plan = analyze(source, ImportSpec.model_validate(self._SPEC))
        assert "unknown_annotation_attr" in plan.report.findings
        assert not plan.report.is_valid

    def test_colliding_annotation_attr_is_a_metadata_error(self, tmp_path: Path):
        from pixano.datasets.io.errors import MetadataError

        # 'confidence' is a declared BBox field, so analyze passes — the kwarg
        # collision must surface as a MetadataError with provenance, not a raw TypeError.
        source = self._source(tmp_path, '{"confidence": 0.9}')
        with pytest.raises(MetadataError, match="bbox attrs collide"):
            import_dataset(
                source, tmp_path / "data", ImportSpec.model_validate(self._SPEC), importer=PixanoJsonlImporter()
            )

    def test_wrong_typed_annotation_attr_is_a_metadata_error(self, tmp_path: Path):
        from pixano.datasets.io.errors import MetadataError

        source = self._source(tmp_path, '{"annotator": {"nested": true}}')
        with pytest.raises(MetadataError, match="bbox attrs do not match"):
            import_dataset(
                source, tmp_path / "data", ImportSpec.model_validate(self._SPEC), importer=PixanoJsonlImporter()
            )


DEPTH_PNG = Path(__file__).parents[3] / "assets" / "depth_images" / "000067.png"  # 16-bit gray
DEPTH = {"modality": "depth", "dtype": "uint16"}


def _value_source(root: Path, lines: list[dict], files: dict[str, Path | np.ndarray]) -> Path:
    """A JSONL source of one split: its lines, and its files, copied or written as `.npy` or TIFF."""
    split = root / "train"
    for name, content in files.items():
        target = split / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, Path):
            shutil.copy(content, target)
        elif target.suffix == ".npy":
            save_npy(target, content)
        else:
            write_tiff(target, content)
    split.mkdir(parents=True, exist_ok=True)
    (split / "metadata.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    return root


def _value_spec(views: dict, workspace: str = "image") -> ImportSpec:
    return ImportSpec.model_validate(
        {"format": "pixano_jsonl", "dataset": {"name": "values", "workspace": workspace}, "schema": {"views": views}}
    )


def _uri_spec(views: dict) -> ImportSpec:
    """An import that leaves its media at their URIs, below a prefix (IO-23)."""
    return ImportSpec.model_validate(
        {
            "format": "pixano_jsonl",
            "dataset": {"name": "values", "workspace": "video"},
            "schema": {"views": views},
            "media": {"mode": "uri", "uri_prefix": "https://cdn.example.com/values/"},
        }
    )


def _rows(dataset, table: str = "images") -> list[tuple]:
    """The rows of a table of images, as they are stored."""
    columns = ["logical_name", "width", "height", "format", "uri", "raw_bytes"]
    rows = dataset.open_table(table).search().select(columns).limit(1000).to_list()
    return sorted(tuple(row[column] for column in columns) for row in rows)


class TestValueImages:
    """A `.npy` or a TIFF is an image (IO-141), read and checked as its view declares (IO-142, IO-145, IO-146)."""

    def test_a_npy_and_a_tiff_import_as_their_files(self, tmp_path: Path):
        source = _value_source(
            tmp_path / "src",
            # A width given alone is compared alone (IO-145): this one is the file's.
            [{"id": "r1", "views": {"rgb": "a.jpg", "depth": "a.npy", "thermal": {"uri": "a.tif", "width": 4}}}],
            {"a.jpg": IMAGE_JPG_ASSET_URL, "a.npy": pixels_of("uint16"), "a.tif": pixels_of("float32", 3, 4)},
        )
        spec = _value_spec(
            {
                "rgb": "image",
                "depth": {"kind": "image", "pixel_values": DEPTH},
                "thermal": {"kind": "image", "pixel_values": {"modality": "thermal", "dtype": "float32"}},
            }
        )
        plan = analyze(source, spec)
        assert plan.report.is_valid, plan.report.findings
        assert not plan.report.warnings

        dataset = open_dataset(import_dataset(source, tmp_path / "data", spec).dataset_path)
        rows = {row[0]: row[1:4] + (row[5],) for row in _rows(dataset)}
        # Its height is the rows of its array, and its width the columns (DATA-59).
        assert rows["depth"] == (7, 5, "NPY", (source / "train" / "a.npy").read_bytes())
        assert rows["thermal"] == (4, 3, "TIFF", (source / "train" / "a.tif").read_bytes())

    @pytest.mark.parametrize("name", ["a.npy", "a.tif"])
    def test_another_type_is_refused_at_analyze(self, tmp_path: Path, name: str):
        source = _value_source(
            tmp_path / "src", [{"id": "r1", "views": {"depth": name}}], {name: pixels_of("float32")}
        )
        plan = analyze(source, _value_spec({"depth": {"kind": "image", "pixel_values": DEPTH}}))

        finding = plan.report.findings["pixel_type_mismatch"]
        assert finding.severity == "error"
        assert finding.suggestion == (
            f"'{name}' holds float32 numbers, and its view declares uint16: the import refuses it. Save it as uint16 "
            "numbers, or declare float32."
        )
        assert finding.samples[0].json_pointer == "/views/depth"

    @pytest.mark.parametrize(
        ("size", "given"),
        [
            ({"width": 640, "height": 480}, "640 × 480"),
            ({"width": 640}, "a width of 640"),
            ({"height": 480}, "a height of 480"),
            ({"width": 7, "height": 480}, "7 × 480"),
        ],
        ids=["both", "width", "height", "one-of-both"],
    )
    def test_another_size_than_its_source_gives_is_refused_at_analyze(self, tmp_path: Path, size: dict, given: str):
        source = _value_source(
            tmp_path / "src",
            [{"id": "r1", "views": {"depth": {"uri": "a.npy", **size}}}],
            {"a.npy": pixels_of("uint16")},
        )
        plan = analyze(source, _value_spec({"depth": "image"}))

        finding = plan.report.findings["image_size_mismatch"]
        assert finding.severity == "error"
        assert finding.suggestion == (
            f"'a.npy' is 7 × 5, and its source gives {given}: the import refuses it. Save it at the size that its "
            "source gives, or give the file's size in its source."
        )

    @pytest.mark.parametrize(
        "size", [{"width": 7}, {"height": 5}, {"width": 0, "height": 0}], ids=["width", "height", "none"]
    )
    def test_a_size_given_in_part_that_is_the_files_imports(self, tmp_path: Path, size: dict):
        source = _value_source(
            tmp_path / "src",
            [{"id": "r1", "views": {"depth": {"uri": "a.npy", **size}}}],
            {"a.npy": pixels_of("uint16")},
        )
        spec = _value_spec({"depth": {"kind": "image", "pixel_values": DEPTH}})
        plan = analyze(source, spec)
        assert plan.report.is_valid and not plan.report.warnings, plan.report.findings

        dataset = open_dataset(import_dataset(source, tmp_path / "data", spec).dataset_path)
        assert [row[:4] for row in _rows(dataset)] == [("depth", 7, 5, "NPY")]

    def test_a_npy_that_is_not_an_image_is_refused_at_analyze(self, tmp_path: Path):
        source = _value_source(
            tmp_path / "src", [{"id": "r1", "views": {"depth": "a.npy"}}], {"a.npy": np.zeros((2, 5, 7), np.uint16)}
        )
        plan = analyze(source, _value_spec({"depth": "image"}))

        finding = plan.report.findings["array_not_an_image"]
        assert finding.severity == "error" and "'a.npy' holds an array of shape (2, 5, 7)" in finding.suggestion

    def test_a_file_that_analyze_does_not_probe_is_refused_at_ingest(self, tmp_path: Path):
        lines = [{"id": f"r{index}", "views": {"depth": f"{index}.npy"}} for index in range(3)]
        files = {f"{index}.npy": pixels_of("uint16") for index in range(2)} | {"2.npy": pixels_of("int32")}
        source = _value_source(tmp_path / "src", lines, files)
        spec = _value_spec({"depth": {"kind": "image", "pixel_values": DEPTH}})
        assert "pixel_type_mismatch" in analyze(source, spec).report.findings

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=2))
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(
            MediaResolutionError,
            match=r"^'2\.npy' holds int32 numbers, and its view declares uint16: save it as uint16 numbers, or "
            r"declare int32\.$",
        ):
            import_dataset(source, tmp_path / "data", spec, plan=plan)

    @pytest.mark.parametrize(
        ("size", "given"),
        [({"width": 5, "height": 7}, "5 × 7"), ({"width": 5}, "a width of 5"), ({"height": 7}, "a height of 7")],
        ids=["both", "width", "height"],
    )
    def test_another_size_met_at_ingest_is_refused(self, tmp_path: Path, size: dict, given: str):
        lines = [{"id": "r0", "views": {"depth": "0.npy"}}, {"id": "r1", "views": {"depth": {"uri": "1.npy", **size}}}]
        source = _value_source(tmp_path / "src", lines, {"0.npy": pixels_of("uint16"), "1.npy": pixels_of("uint16")})
        spec = _value_spec({"depth": "image"})
        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))
        assert plan.report.is_valid, plan.report.findings

        with pytest.raises(
            MediaResolutionError,
            match=rf"^'1\.npy' is 7 × 5, and its source gives {given}: save it at the size that its source gives, "
            r"or give the file's size in its source\.$",
        ):
            import_dataset(source, tmp_path / "data", spec, plan=plan)

    def test_another_type_and_size_are_both_named_each_with_how_to_save_the_file(self, tmp_path: Path):
        """Each difference comes with how to save the file, or what to give, for the import to take it (IO-145)."""
        lines = [
            {"id": "r0", "views": {"depth": "0.npy"}},
            {"id": "r1", "views": {"depth": {"uri": "1.npy", "width": 640, "height": 480}}},
        ]
        source = _value_source(tmp_path / "src", lines, {"0.npy": pixels_of("uint16"), "1.npy": pixels_of("float32")})
        spec = _value_spec({"depth": {"kind": "image", "pixel_values": DEPTH}})

        findings = analyze(source, spec).report.findings
        assert findings["pixel_type_mismatch"].suggestion == (
            "'1.npy' holds float32 numbers, and its view declares uint16: the import refuses it. Save it as uint16 "
            "numbers, or declare float32."
        )
        assert findings["image_size_mismatch"].suggestion == (
            "'1.npy' is 7 × 5, and its source gives 640 × 480: the import refuses it. Save it at the size that its "
            "source gives, or give the file's size in its source."
        )

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(MediaResolutionError) as refused:
            import_dataset(source, tmp_path / "data", spec, plan=plan)
        assert str(refused.value).startswith(
            "'1.npy' holds float32 numbers, and its view declares uint16 and is 7 × 5, and its source gives 640 × "
            "480: save it as uint16 numbers, or declare float32; save it at the size that its source gives, or give "
            "the file's size in its source."
        )

    def test_warnings_of_images_that_their_view_does_not_say(self, tmp_path: Path):
        source = _value_source(
            tmp_path / "src",
            [
                {
                    "id": "r1",
                    "views": {
                        "photo": "a.jpg",  # an ordinary image, in a view that declares pixel values
                        "depth": "a.png",  # a value image, in a view that declares none
                        "remote": "https://example.com/a.npy",  # a .npy left at its URI, in a view that declares none
                    },
                }
            ],
            {"a.jpg": IMAGE_JPG_ASSET_URL, "a.png": DEPTH_PNG},
        )
        spec = _value_spec(
            {
                "photo": {"kind": "image", "pixel_values": {"modality": "intensity", "dtype": "uint8"}},
                "depth": "image",
                "remote": "image",
            }
        )
        plan = analyze(source, spec)

        assert plan.report.is_valid, plan.report.findings
        findings = plan.report.findings
        assert {code: finding.severity for code, finding in findings.items()} == {
            "ordinary_image_in_value_view": "warning",
            "undeclared_value_image": "warning",
            "undeclared_remote_array": "warning",
        }
        assert "'a.jpg' is an ordinary image in view 'photo'" in findings["ordinary_image_in_value_view"].suggestion
        assert (
            "'a.png' holds one uint16 number per pixel, in view 'depth'"
            in findings["undeclared_value_image"].suggestion
        )
        assert "'https://example.com/a.npy'" in findings["undeclared_remote_array"].suggestion

    def test_the_first_probes_go_to_one_image_of_each_view_declaring_views_first(self, tmp_path: Path):
        views = {"a": "a.jpg", "b": "b.npy", "c": "c.npy", "d": "https://example.com/d.npy"}
        source = _value_source(
            tmp_path / "src",
            [{"id": f"r{index}", "views": views} for index in range(3)],
            {"a.jpg": IMAGE_JPG_ASSET_URL, "b.npy": pixels_of("uint16"), "c.npy": pixels_of("float32")},
        )
        spec = _value_spec(
            {
                "a": "image",
                "b": {"kind": "image", "pixel_values": DEPTH},
                "c": {"kind": "image", "pixel_values": {"modality": "thermal", "dtype": "float32"}},
                "d": {"kind": "image", "pixel_values": DEPTH},
            }
        )

        assert analyze(source, spec, limits=AnalyzeLimits(max_media_probes=3)).report.is_valid
        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))

        # 'b' declares its pixel values, and the source names it first; 'd' stays at its URI.
        finding = plan.report.findings["views_not_probed"]
        assert finding.severity == "warning"
        assert finding.suggestion == (
            "Analyze probed no image of the views 'c', 'a': it makes at most 1 probes. The import checks their files."
        )

    def test_an_image_left_at_its_uri_keeps_the_size_its_source_gives(self, tmp_path: Path):
        lines = [
            {"id": "r1", "views": {"depth": {"uri": "https://example.com/a.npy", "width": 640, "height": 480}}},
            {"id": "r2", "views": {"depth": "https://example.com/b.npy"}},
        ]
        source = _value_source(tmp_path / "src", lines, {})
        spec = _value_spec({"depth": {"kind": "image", "pixel_values": DEPTH}})
        plan = analyze(source, spec)
        assert plan.report.is_valid and not plan.report.warnings

        dataset = open_dataset(import_dataset(source, tmp_path / "data", spec).dataset_path)
        assert _rows(dataset) == [
            ("depth", 0, 0, "NPY", "https://example.com/b.npy", b""),
            ("depth", 640, 480, "NPY", "https://example.com/a.npy", b""),
        ]

    def test_frames_of_arrays(self, tmp_path: Path):
        lines = [
            {
                "id": "r1",
                "views": {
                    "depth": {"frames": [{"uri": "d/0.npy"}, {"uri": "d/1.npy"}]},
                    "thermal": {"frame_pattern": "t/*.tif", "fps": 10},
                },
            }
        ]
        files = {"d/0.npy": pixels_of("uint16"), "d/1.npy": pixels_of("uint16")}
        files |= {"t/0.tif": pixels_of("float32"), "t/1.tif": pixels_of("float32")}
        source = _value_source(tmp_path / "src", lines, files)

        def spec(thermal: str) -> ImportSpec:
            return _value_spec(
                {
                    "depth": {"kind": "sequence_frames", "pixel_values": DEPTH},
                    "thermal": {"kind": "sequence_frames", "pixel_values": {"modality": "thermal", "dtype": thermal}},
                },
                workspace="video",
            )

        finding = analyze(source, spec("uint16")).report.findings["pixel_type_mismatch"]
        assert finding.suggestion == (
            "'t/0.tif' holds float32 numbers, and its view declares uint16: the import refuses it. Save it as uint16 "
            "numbers, or declare float32."
        )

        dataset = open_dataset(import_dataset(source, tmp_path / "data", spec("float32")).dataset_path)
        assert [row[:4] for row in _rows(dataset, "sequence_frames")] == [("depth", 7, 5, "NPY")] * 2 + [
            ("thermal", 7, 5, "TIFF")
        ] * 2

    def test_a_split_without_metadata_leaves_out_arrays_beside_its_images(self, tmp_path: Path):
        """IO-32's split of media alone takes its .npy and TIFF files as a folder of media does (IO-143)."""
        source = _value_source(
            tmp_path / "src", [{"id": "r1", "views": {"image": "a.jpg"}}], {"a.jpg": IMAGE_JPG_ASSET_URL}
        )
        extra = source / "extra"
        extra.mkdir()
        shutil.copy(IMAGE_JPG_ASSET_URL, extra / "x.jpg")
        save_npy(extra / "x.npy", pixels_of("uint16"))
        (extra / "depth").mkdir()
        save_npy(extra / "depth" / "y.npy", pixels_of("uint16"))
        spec = _value_spec({"image": "image"})

        plan = analyze(source, spec)

        assert plan.report.is_valid, plan.report.findings
        assert plan.splits == {"extra": 2, "train": 1}
        assert plan.report.findings["array_beside_images"].samples[0].file == str(extra / "x.npy")
        dataset = open_dataset(import_dataset(source, tmp_path / "data", spec).dataset_path)
        assert sorted(row[3] for row in _rows(dataset)) == ["JPEG", "JPEG", "NPY"]

    @pytest.mark.parametrize(
        ("how", "why"),
        [
            ("cut-short", "is a .npy cut short: "),
            ("negative-axis", "cannot be read as an image: its header gives the shape (-5, 7)"),
            ("header-does-not-parse", "cannot be read as an image: "),
        ],
        ids=BROKEN_NPY,
    )
    def test_a_folder_whose_first_array_is_broken_is_kept_and_the_ingest_refuses_it(
        self, tmp_path: Path, how: str, why: str
    ):
        """A broken file says nothing of the others: the folder is judged on the next one (IO-143).

        Analyze, whose single probe goes to the photo of the split, leaves the broken file to the ingest, which
        refuses it (IO-142).
        """
        source = _value_source(
            tmp_path / "src", [{"id": "r1", "views": {"image": "a.jpg"}}], {"a.jpg": IMAGE_JPG_ASSET_URL}
        )
        extra = source / "extra"
        (extra / "depth").mkdir(parents=True)
        shutil.copy(IMAGE_JPG_ASSET_URL, extra / "a.jpg")
        for stem in ("a", "b"):
            save_npy(extra / "depth" / f"{stem}.npy", pixels_of("uint16"))
        break_npy(extra / "depth" / "a.npy", how)
        spec = _value_spec({"image": "image"})

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))

        assert plan.report.is_valid, plan.report.findings
        assert plan.splits == {"extra": 3, "train": 1}
        assert "arrays_not_images" not in plan.report.findings
        with pytest.raises(MediaResolutionError, match=f"^'depth/a\\.npy' {re.escape(why)}"):
            import_dataset(source, tmp_path / "data", spec, plan=plan)

    @pytest.mark.parametrize(
        "header",
        [
            "{'descr': '<u2, 'fortran_order': False, 'shape': (5, 7), }",
            "{'descr': '<u2', 'fortran_order': False, 'shape': (5, 7), }\x7f",
            "{'descr': '<u2', 'fortran_order': False,\n 'shape': (5, 7), ",
            "if 1:\n    x\n  y",
            "-" * 9000 + "1",
        ],
        ids=[
            "string-left-open",
            "non-printable-character",
            "multi-line-statement-left-open",
            "wrong-indentation",
            "nested-too-deep",
        ],
    )
    def test_a_npy_whose_header_does_not_parse_is_an_error_of_analyze(self, tmp_path: Path, header: str):
        """numpy reads again as Python 2 wrote it a header that Python does not parse, whose tokens fail: analyze
        names the file instead of failing (IO-142)."""
        source = _value_source(
            tmp_path / "src",
            [{"id": "r0", "views": {"depth": "a.npy"}}, {"id": "r1", "views": {"depth": "b.npy"}}],
            {"a.npy": pixels_of("uint16")},
        )
        text = (header + "\n").encode("latin1")
        (source / "train" / "b.npy").write_bytes(b"\x93NUMPY\x01\x00" + len(text).to_bytes(2, "little") + text)

        plan = analyze(source, _value_spec({"depth": "image"}))

        finding = plan.report.findings["array_not_an_image"]
        assert (finding.severity, finding.count, finding.samples[0].line) == ("error", 1, 2)
        assert finding.suggestion.startswith("'b.npy' cannot be read as an image: ")

    def test_ordinary_images_import_as_before(self, tmp_path: Path):
        """A JPEG and an 8-bit PNG are read only when their source gives no size, as Pillow reads them."""
        lines = [
            {"id": "r1", "views": {"image": {"uri": "a.jpg", "width": 10, "height": 20}}},
            {"id": "r2", "views": {"image": "b.png"}},
            {"id": "r3", "views": {"image": "c.jpg"}},
        ]
        files = {"a.jpg": IMAGE_JPG_ASSET_URL, "b.png": IMAGE_PNG_ASSET_URL, "c.jpg": IMAGE_JPG_ASSET_URL}
        source = _value_source(tmp_path / "src", lines, files)
        spec = _value_spec({"image": "image"})
        plan = analyze(source, spec)
        assert plan.report.is_valid and not plan.report.warnings

        dataset = open_dataset(import_dataset(source, tmp_path / "data", spec).dataset_path)
        expected = [("image", 10, 20, "JPG", "", IMAGE_JPG_ASSET_URL.read_bytes())]
        for asset in (IMAGE_PNG_ASSET_URL, IMAGE_JPG_ASSET_URL):
            with PIL.Image.open(asset) as image:
                expected.append(("image", image.width, image.height, image.format, "", asset.read_bytes()))
        assert _rows(dataset) == sorted(expected)

    def test_a_tiff_that_nothing_decodes_is_refused_at_analyze_and_at_ingest(self, tmp_path: Path):
        """A TIFF of uint32 numbers compressed with ZSTD, in a view that declares them, which no reader of value
        images decodes: its pixels never show (DATA-61)."""
        lines = [{"id": "r0", "views": {"depth": "0.tif"}}, {"id": "r1", "views": {"depth": "1.tif"}}]
        source = _value_source(tmp_path / "src", lines, {})
        write_tiff(source / "train" / "0.tif", pixels_of("uint32", 6, 8))
        write_tiff(source / "train" / "1.tif", pixels_of("uint32", 6, 8), compression=50000)
        spec = _value_spec({"depth": {"kind": "image", "pixel_values": {"modality": "depth", "dtype": "uint32"}}})
        why = (
            "'1.tif' is a TIFF compressed with ZSTD, which cannot be decoded: save it without compression, or with "
            "LZW, Deflate or PackBits."
        )

        finding = analyze(source, spec).report.findings["unreadable_image"]
        assert (finding.severity, finding.suggestion, finding.samples[0].line) == ("error", why, 2)

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(MediaResolutionError, match=f"^{re.escape(why)}$"):
            import_dataset(source, tmp_path / "data", spec, plan=plan)

    def test_a_compressed_tiff_of_any_orientation_imports_with_its_rows_and_its_columns(self, tmp_path: Path):
        """Of the orientation 6, OpenCV would swap its rows and its columns: every reader of value images keeps the
        order that the file stores its numbers in, and the size of its tags (DATA-64)."""
        lines = [{"id": "r0", "views": {"depth": "0.tif"}}, {"id": "r1", "views": {"depth": "1.tif"}}]
        source = _value_source(tmp_path / "src", lines, {})
        write_tiff(source / "train" / "0.tif", pixels_of("uint16", 6, 8))
        write_turned_tiff(source / "train" / "1.tif", pixels_of("uint16", 6, 8), 6, "packbits")
        spec = _value_spec({"depth": {"kind": "image", "pixel_values": {"modality": "depth", "dtype": "uint16"}}})

        plan = analyze(source, spec)
        assert plan.report.is_valid, plan.report.findings

        dataset = open_dataset(import_dataset(source, tmp_path / "data", spec, plan=plan).dataset_path)
        assert [row[1:4] + (row[5],) for row in _rows(dataset)] == sorted(
            (8, 6, "TIFF", (source / "train" / name).read_bytes()) for name in ("0.tif", "1.tif")
        )

    @pytest.mark.parametrize("dtype", ["uint8", "uint16"])
    def test_a_png_cut_short_is_refused_at_analyze_and_at_ingest(self, tmp_path: Path, dtype: str):
        """A header of 3 rows over the data of 2, in a view that declares its type: Pillow would give 0 for the
        numbers of the third, where the browser refuses the file (DATA-64)."""
        lines = [{"id": "r0", "views": {"depth": "0.png"}}, {"id": "r1", "views": {"depth": "1.png"}}]
        source = _value_source(tmp_path / "src", lines, {})
        PIL.Image.fromarray(pixels_of(dtype, 3, 3)).save(source / "train" / "0.png")
        PIL.Image.fromarray(pixels_of(dtype, 2, 3)).save(source / "train" / "1.png")
        rewrite_png(source / "train" / "1.png", rows=3)
        spec = _value_spec({"depth": {"kind": "image", "pixel_values": {"modality": "depth", "dtype": dtype}}})
        why = "'1.png' is a PNG cut short, whose image data gives 2 of its 3 rows: save it again."

        finding = analyze(source, spec).report.findings["unreadable_image"]
        assert (finding.severity, finding.suggestion, finding.samples[0].line) == ("error", why, 2)

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(MediaResolutionError, match=f"^{re.escape(why)}$"):
            import_dataset(source, tmp_path / "data", spec, plan=plan)

    def test_a_file_that_the_import_does_not_read_is_not_refused_at_analyze(self, tmp_path: Path):
        """In a view that declares no pixel values, an image whose size its source gives is not read: analyze
        refuses it no more than ingest does, whether it probes it or not (IO-145)."""
        lines = [
            {"id": "r1", "views": {"depth": {"uri": "a.png", "width": 7, "height": 9}}},  # 8 × 6, 16 bits
            {"id": "r2", "views": {"depth": {"uri": "b.png", "width": 7, "height": 9}}},  # no image at all
            {"id": "r3", "views": {"depth": {"uri": "c.tif", "width": 7, "height": 9}}},  # nothing decodes it
        ]
        source = _value_source(tmp_path / "src", lines, {})
        PIL.Image.fromarray(np.arange(48, dtype=np.uint16).reshape(6, 8)).save(source / "train" / "a.png")
        (source / "train" / "b.png").write_bytes(b"not an image")
        write_tiff(source / "train" / "c.tif", pixels_of("uint64", 6, 8), compression=8)
        spec = _value_spec({"depth": "image"})

        plan = analyze(source, spec)

        assert plan.report.is_valid, plan.report.findings
        assert {code: finding.count for code, finding in plan.report.findings.items()} == {"undeclared_value_image": 2}
        dataset = open_dataset(import_dataset(source, tmp_path / "data", spec, plan=plan).dataset_path)
        assert [row[:4] for row in _rows(dataset)] == [("depth", 7, 9, "PNG")] * 2 + [("depth", 7, 9, "TIF")]

    def test_a_npy_and_a_tif_of_one_name_in_a_split_without_metadata_are_an_error(self, tmp_path: Path):
        """IO-32's split of media alone holds them as a folder of media does: they would make two records (IO-143)."""
        source = _value_source(
            tmp_path / "src", [{"id": "r1", "views": {"image": "a.jpg"}}], {"a.jpg": IMAGE_JPG_ASSET_URL}
        )
        test = source / "test"
        test.mkdir()
        save_npy(test / "a.npy", pixels_of("uint16"))
        write_tiff(test / "a.tif", pixels_of("uint16"))
        write_tiff(test / "b.tif", pixels_of("uint16"))
        (test / "c").mkdir()
        save_npy(test / "c" / "a.npy", pixels_of("uint16"))  # another folder: another name

        finding = analyze(source, _value_spec({"image": "image"})).report.findings["duplicate_view_stem"]

        assert (finding.severity, finding.count) == ("error", 1)
        assert finding.samples[0].file == str(test / "a.tif")

    @pytest.mark.parametrize(
        ("frames", "count", "warning"),
        [
            (
                {"frames": [{"uri": "d/0.npy"}, {"uri": "d/1.npy"}]},
                2,
                "'d/0.npy' stays at its URI in view 'depth', which declares no pixel values",
            ),
            (
                {"frame_pattern": "d/*.npy", "fps": 10},
                1,
                "The frames that 'd/*.npy' matches stay at their URIs in view 'depth', which declares no pixel values",
            ),
            # A pattern whose suffix does not say: its probe names its first frame.
            (
                {"frame_pattern": "d/*", "fps": 10},
                1,
                "'d/0.npy' stays at its URI in view 'depth', which declares no pixel values",
            ),
        ],
        ids=["listed", "pattern", "pattern-of-any-suffix"],
    )
    def test_frames_left_at_their_uris_warn_of_their_arrays(
        self, tmp_path: Path, frames: dict, count: int, warning: str
    ):
        files = {"d/0.npy": pixels_of("uint16"), "d/1.npy": pixels_of("uint16")}
        source = _value_source(tmp_path / "src", [{"id": "r1", "views": {"depth": frames}}], files)

        plan = analyze(source, _uri_spec({"depth": "sequence_frames"}))

        assert plan.report.is_valid, plan.report.findings
        finding = plan.report.findings["undeclared_remote_array"]
        assert (finding.severity, finding.count) == ("warning", count)
        assert finding.suggestion.startswith(warning)

    def test_a_frame_pattern_left_at_its_uris_warns_whatever_the_bound(self, tmp_path: Path):
        """The warning of a .npy left at its URI is no probe: a frame pattern gets it as its line is read, as a
        listed frame does, though the probes of the frames of the 39 lines before it spend the bound (IO-145)."""
        lines: list[dict] = [
            {"id": f"r{index:02}", "views": {"rgb": {"frames": [{"uri": f"rgb/{index:02}.jpg"}]}}}
            for index in range(40)
        ]
        for line in (lines[0], lines[-1]):
            line["views"]["depth"] = {"frame_pattern": "d/*.npy", "fps": 10}
        files: dict = {f"rgb/{index:02}.jpg": IMAGE_JPG_ASSET_URL for index in range(40)}
        source = _value_source(tmp_path / "src", lines, files | {"d/0.npy": pixels_of("uint16")})

        plan = analyze(source, _uri_spec({"rgb": "sequence_frames", "depth": "sequence_frames"}))

        assert plan.report.is_valid, plan.report.findings
        finding = plan.report.findings["undeclared_remote_array"]
        assert (finding.severity, finding.count) == ("warning", 2)
        assert [sample.line for sample in finding.samples] == [1, 40]
        assert finding.suggestion.startswith("The frames that 'd/*.npy' matches stay at their URIs in view 'depth'")


#: An annotation of each kind, by the slot of the schema it fills.
ANNOTATIONS = {
    "bbox": {"kind": "bbox", "coords": [0, 0, 1, 1], "format": "xywh", "is_normalized": True},
    "mask": {"kind": "mask", "rle": {"size": [2, 2], "counts": "04"}},
    "keypoint": {"kind": "keypoints", "template_id": "t", "coords": [0, 0], "states": ["visible"]},
    "multi_path": {"kind": "multi_path", "coords": [0, 0], "num_points": [1], "is_closed": False},
    "text_span": {"kind": "text_span", "mention": "a", "spans_start": [0], "spans_end": [1]},
    "classification": {"kind": "classification", "labels": ["cat"]},
}
TRACKLET = {"view": "clip", "start_timestep": 0, "end_timestep": 1}
CONVERSATION = {"messages": [{"type": "ANSWER", "content": "a"}]}
MASK_FILES = {"kind": "mask", "view": "clip", "pattern": "*.png", "encoding": "index_png"}
BOX_FILES = {"kind": "bbox", "view": "clip", "pattern": "*.json", "encoding": "track_json"}


class TestUndeclaredKinds:
    """What a line holds and its schema does not declare is refused at analysis: ingest would stop halfway (IO-129)."""

    @staticmethod
    def _findings(tmp_path: Path, held: dict, annotations: tuple[str, ...] = ("relation",), **spec: object) -> dict:
        """The findings on a line that holds this, its schema declaring a kind that no line can hold, and no other."""
        (tmp_path / "train").mkdir()
        line = {"views": {"clip": {"frames": [{"uri": "https://media/0.jpg"}]}}, **held}
        (tmp_path / "train" / "metadata.jsonl").write_text(json.dumps(line), encoding="utf-8")
        schema = {"views": {"clip": {"kind": "sequence_frames"}}, "annotations": list(annotations)}
        spec = {"format": "pixano_jsonl", "schema": schema, **spec}
        return analyze(tmp_path, ImportSpec.model_validate(spec)).report.findings

    @pytest.mark.parametrize(
        ("slot", "pointer", "held"),
        [
            *(
                (slot, "/entities/0/annotations/0", {"entities": [{"annotations": [annotation]}]})
                for slot, annotation in ANNOTATIONS.items()
            ),
            ("tracklet", "/entities/0/tracklets/0", {"entities": [{"tracklets": [TRACKLET]}]}),
            ("message", "/conversations/0", {"conversations": [CONVERSATION]}),
            ("mask", "/annotation_files/0", {"annotation_files": [MASK_FILES]}),
            ("bbox", "/annotation_files/0", {"annotation_files": [BOX_FILES]}),
        ],
    )
    def test_each_kind(self, slot: str, pointer: str, held: dict, tmp_path: Path):
        finding = self._findings(tmp_path, held)["undeclared_kind"]

        assert (finding.severity, finding.samples[0].json_pointer) == ("error", pointer)
        assert finding.suggestion.startswith(f"The schema does not declare {slot}: ")

    def test_several_kinds_are_told_at_once(self, tmp_path: Path):
        held = {"entities": [{"annotations": [ANNOTATIONS["mask"]], "tracklets": [TRACKLET]}]}

        finding = self._findings(tmp_path, held)["undeclared_kind"]

        assert finding.suggestion == (
            "The schema does not declare mask, tracklet: add to its annotations what is missing."
        )

    def test_a_schema_that_lists_no_kind_is_told_the_whole_list(self, tmp_path: Path):
        """One written there replaces the kinds of the workspace."""
        held = {"entities": [{"annotations": [ANNOTATIONS["mask"]]}]}

        findings = self._findings(tmp_path, held, annotations=(), dataset={"workspace": "video"})

        assert findings["undeclared_kind"].suggestion == (
            "The schema does not declare mask: list bbox, keypoint, mask, tracklet in its annotations."
        )

    @pytest.mark.parametrize(
        "held", [{"entities": [{"annotations": [ANNOTATIONS["mask"]]}]}, {"annotation_files": [MASK_FILES]}]
    )
    def test_in_a_schema_manifest(self, held: dict, tmp_path: Path):
        """Which the export of a schema that the shorthand cannot write holds."""
        manifest = {
            "record": {"base": "Record", "fields": {}},
            "views": {"clip": {"base": "SequenceFrame", "fields": {}}},
        }

        findings = self._findings(tmp_path, held, schema_manifest=manifest)

        assert findings["undeclared_kind"].suggestion == (
            "The schema_manifest does not declare entity, mask: add to it what is missing."
        )

    def test_the_states_of_the_entities(self, tmp_path: Path):
        assert "undeclared_states" in self._findings(tmp_path, {"entities": [{"states": [{"frame_index": 0}]}]})
