# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import json
import shutil
from pathlib import Path

import numpy as np
import PIL.Image
import pytest

from pixano.datasets.io import FORMATS, ImportSpec, SourceRef, analyze, ffprobe_available
from pixano.datasets.io.errors import SpecValidationError
from pixano.datasets.io.formats.pixano_jsonl import PixanoJsonlImporter
from pixano.datasets.io.ids import namespace_prefix
from pixano.datasets.io.testing import DatasetImporterTestCase, import_dataset
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL, IMAGE_PNG_ASSET_URL, VIDEO_MP4_ASSET_URL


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


class TestRefusedAtAnalyze:
    """IO-129: what ingest would refuse halfway is an error finding of analyze, before any write."""

    @staticmethod
    def _spec(name: str, **changes: object) -> ImportSpec:
        payload = {**SPECS[name], "ids": {"namespace": name}}
        for key, value in changes.items():
            payload[key] = value
        return ImportSpec.model_validate(payload)

    def test_an_import_with_an_undeclared_kind_writes_nothing(self, tmp_path: Path):
        source = materialize_corpus("voc_like", tmp_path / "src")
        schema = {**SPECS["voc_like"]["schema"], "annotations": ["bbox"]}

        with pytest.raises(SpecValidationError, match="error"):
            import_dataset(source, tmp_path / "data", self._spec("voc_like", schema=schema))

        assert not (tmp_path / "data" / "library" / "voc_like").exists()

    def test_a_local_path_in_media_mode_uri(self, tmp_path: Path):
        source = materialize_corpus("voc_like", tmp_path)

        plan = analyze(source, self._spec("voc_like", media={"mode": "uri"}))

        finding = plan.report.findings["local_path_in_uri_mode"]
        assert finding.severity == "error" and finding.count == 1
        assert finding.samples[0].json_pointer == "/views/image"
        assert "embed" in finding.suggestion

    def test_a_frame_pattern_in_media_mode_uri(self, tmp_path: Path):
        source = materialize_corpus("frames_masks", tmp_path)

        plan = analyze(source, self._spec("frames_masks", media={"mode": "uri"}))

        assert plan.report.findings["local_path_in_uri_mode"].samples[0].json_pointer == "/views/camera"

    @pytest.mark.parametrize(
        "name, media",
        [
            ("voc_like", {"mode": "uri", "uri_prefix": "https://cdn.example.com/voc"}),
            ("lerobot_window", {"mode": "uri"}),
            ("voc_like", {"mode": "embed"}),
        ],
    )
    def test_what_media_mode_uri_takes_is_no_finding(self, tmp_path: Path, name: str, media: dict):
        source = materialize_corpus(name, tmp_path)

        plan = analyze(source, self._spec(name, media=media))

        assert "local_path_in_uri_mode" not in plan.report.findings

    def test_a_text_file_is_read_in_either_mode(self, tmp_path: Path):
        source = materialize_corpus("mel", tmp_path)

        plan = analyze(source, self._spec("mel", media={"mode": "uri"}))

        samples = plan.report.findings["local_path_in_uri_mode"].samples
        assert [sample.json_pointer for sample in samples] == ["/views/image"]

    def test_a_split_without_metadata_in_media_mode_uri(self, tmp_path: Path):
        source = materialize_corpus("voc_like", tmp_path)
        (source / "val").mkdir()
        shutil.copy(IMAGE_JPG_ASSET_URL, source / "val" / "bare.jpg")
        schema = {**SPECS["voc_like"]["schema"], "views": {"image": "image"}}

        plan = analyze(source, self._spec("voc_like", schema=schema, media={"mode": "uri"}))

        files = {sample.file for sample in plan.report.findings["local_path_in_uri_mode"].samples}
        assert str(source / "val" / "bare.jpg") in files

    def test_a_media_only_source_in_media_mode_uri(self, tmp_path: Path):
        source = tmp_path / "raw"
        (source / "train").mkdir(parents=True)
        for stem in ("a", "b"):
            shutil.copy(IMAGE_JPG_ASSET_URL, source / "train" / f"{stem}.jpg")
        spec = ImportSpec.model_validate({"dataset": {"name": "raw", "workspace": "image"}, "media": {"mode": "uri"}})

        plan = analyze(source, spec)

        assert plan.report.findings["local_path_in_uri_mode"].count == 2

    def test_a_media_only_text_source_is_read_in_either_mode(self, tmp_path: Path):
        source = tmp_path / "raw_texts"
        (source / "train").mkdir(parents=True)
        (source / "train" / "a.txt").write_text("hello", encoding="utf-8")
        spec = ImportSpec.model_validate({"dataset": {"name": "texts"}, "media": {"mode": "uri"}})

        plan = analyze(source, spec)

        assert "local_path_in_uri_mode" not in plan.report.findings

    @pytest.mark.parametrize("frames, refused", [("extract", False), ("reference", True)])
    def test_a_media_only_video_whose_frames_are_extracted_is_decoded(
        self, tmp_path: Path, frames: str, refused: bool
    ):
        """IO-23: the refusal does not bind a video whose frames are extracted; a referenced one is refused."""
        source = tmp_path / "raw_videos"
        source.mkdir()
        shutil.copy(VIDEO_MP4_ASSET_URL, source / "clip.mp4")
        spec = ImportSpec.model_validate(
            {"dataset": {"name": "vids"}, "media": {"mode": "uri"}, "options": {"frames": frames}}
        )

        plan = analyze(source, spec)

        assert ("local_path_in_uri_mode" in plan.report.findings) is refused


class TestFfprobeRequiredAtAnalyze:
    """IO-130: a local video an import embeds is probed with ffprobe at ingest, so analyze checks the tool."""

    @staticmethod
    def _without_ffprobe(monkeypatch: pytest.MonkeyPatch) -> None:
        import pixano.datasets.io.formats.pixano_jsonl.importer as importer_module

        monkeypatch.setattr(importer_module, "ffprobe_available", lambda: False)

    @staticmethod
    def _spec(name: str, **changes: object) -> ImportSpec:
        return ImportSpec.model_validate({**SPECS[name], "ids": {"namespace": name}, **changes})

    @staticmethod
    def _media_only_videos(tmp_path: Path) -> Path:
        source = tmp_path / "raw_videos"
        source.mkdir()
        shutil.copy(VIDEO_MP4_ASSET_URL, source / "clip.mp4")
        return source

    def test_a_line_that_embeds_a_local_video(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self._without_ffprobe(monkeypatch)
        source = materialize_corpus("video_track", tmp_path)

        plan = analyze(source, self._spec("video_track"))

        finding = plan.report.findings["ffmpeg_required"]
        assert finding.severity == "error" and finding.count == 1
        assert finding.samples[0].json_pointer == "/views/camera"
        assert "ffprobe" in finding.suggestion

    def test_an_import_that_would_probe_without_ffprobe_writes_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        self._without_ffprobe(monkeypatch)
        source = materialize_corpus("video_track", tmp_path / "src")

        with pytest.raises(SpecValidationError, match="error"):
            import_dataset(source, tmp_path / "data", self._spec("video_track"))

        assert not (tmp_path / "data" / "library" / "video_track").exists()

    @pytest.mark.parametrize(
        "name, media",
        [
            ("video_track", {"mode": "uri", "uri_prefix": "https://cdn.example.com/videos"}),
            ("lerobot_window", {"mode": "embed"}),
        ],
    )
    def test_a_video_that_is_not_embedded_needs_no_ffprobe(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, media: dict
    ):
        self._without_ffprobe(monkeypatch)
        source = materialize_corpus(name, tmp_path)

        plan = analyze(source, self._spec(name, media=media))

        assert "ffmpeg_required" not in plan.report.findings

    def test_a_line_video_with_ffprobe_is_no_finding(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        import pixano.datasets.io.formats.pixano_jsonl.importer as importer_module

        monkeypatch.setattr(importer_module, "ffprobe_available", lambda: True)
        source = materialize_corpus("video_track", tmp_path)

        plan = analyze(source, self._spec("video_track"))

        assert "ffmpeg_required" not in plan.report.findings

    def test_a_media_only_source_that_embeds_a_video(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        self._without_ffprobe(monkeypatch)
        source = self._media_only_videos(tmp_path)
        spec = ImportSpec.model_validate({"dataset": {"name": "vids"}, "options": {"frames": "reference"}})

        plan = analyze(source, spec)

        finding = plan.report.findings["ffmpeg_required"]
        assert finding.severity == "error" and "ffprobe" in finding.suggestion

    def test_a_media_only_source_that_extracts_and_embeds_names_both_reasons(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        """A finding keeps one suggestion: switching to `frames: reference` alone would not fix the embedded view."""
        import pixano.datasets.io.formats.pixano_jsonl.importer as importer_module

        self._without_ffprobe(monkeypatch)
        monkeypatch.setattr(importer_module, "ffmpeg_available", lambda: False)
        source = tmp_path / "raw_videos"
        for view in ("front", "back"):
            (source / view).mkdir(parents=True)
            shutil.copy(VIDEO_MP4_ASSET_URL, source / view / "clip.mp4")
        spec = ImportSpec.model_validate(
            {"dataset": {"name": "vids"}, "schema": {"views": {"front": "sequence_frames", "back": "video"}}}
        )

        plan = analyze(source, spec)

        suggestion = plan.report.findings["ffmpeg_required"].suggestion
        assert '"frames": "reference"' in suggestion
        assert "reference the videos by URI" in suggestion

    def test_a_media_only_source_that_references_its_videos_needs_no_ffprobe(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        self._without_ffprobe(monkeypatch)
        source = self._media_only_videos(tmp_path)
        spec = ImportSpec.model_validate(
            {
                "dataset": {"name": "vids"},
                "options": {"frames": "reference"},
                "media": {"mode": "uri", "uri_prefix": "https://cdn.example.com/videos"},
            }
        )

        plan = analyze(source, spec)

        assert "ffmpeg_required" not in plan.report.findings
