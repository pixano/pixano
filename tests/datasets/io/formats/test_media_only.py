# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import base64
import re
import shutil
import struct
from io import BytesIO
from pathlib import Path

import numpy as np
import PIL.Image
import pytest

from pixano.datasets.io import (
    FORMATS,
    AnalyzeLimits,
    ImportSpec,
    SourceRef,
    analyze,
    ffmpeg_available,
    ffprobe_available,
)
from pixano.datasets.io.errors import MediaResolutionError, MetadataError, SpecValidationError
from pixano.datasets.io.formats.pixano_jsonl import PixanoJsonlImporter
from pixano.datasets.io.formats.pixano_jsonl.media_only import discover_layout, is_media_only_source
from pixano.datasets.io.media import MediaProbes
from pixano.datasets.io.plan import PreflightReport
from pixano.datasets.io.testing import DatasetImporterTestCase, catalogue_of, import_dataset, open_dataset
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL, IMAGE_PNG_ASSET_URL, VIDEO_MP4_ASSET_URL
from tests.datasets._today_pictures import plan_thumbnail
from tests.datasets._value_image_files import (
    BROKEN_NPY,
    break_npy,
    pixels_of,
    png_image_data,
    rewrite_png,
    save_npy,
    write_entries,
    write_npy_header,
    write_png_reaching_past_its_window,
    write_tiff,
    write_turned_tiff,
)


needs_ffmpeg = pytest.mark.skipif(
    not (ffmpeg_available() and ffprobe_available()), reason="ffmpeg/ffprobe not installed"
)


def _seed_images(directory: Path, stems: tuple[str, ...], asset: Path = IMAGE_JPG_ASSET_URL) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for stem in stems:
        shutil.copy(asset, directory / f"{stem}{asset.suffix}")


def _seed_frames(directory: Path, names: tuple[str, ...], asset: Path = IMAGE_JPG_ASSET_URL) -> None:
    """Copy the asset to full file NAMES (extension included) — frame folders control their names."""
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copy(asset, directory / name)


def _spec(payload: dict) -> ImportSpec:
    return ImportSpec.model_validate({"format": "pixano_jsonl", **payload})


class TestDiscovery:
    def test_flat_folder_is_media_only(self, tmp_path: Path):
        _seed_images(tmp_path, ("a", "b"))
        assert is_media_only_source(tmp_path)

    def test_jsonl_split_is_not_media_only(self, tmp_path: Path):
        (tmp_path / "train").mkdir()
        (tmp_path / "train" / "metadata.jsonl").write_text("{}\n", encoding="utf-8")
        assert not is_media_only_source(tmp_path)

    def test_split_and_view_dirs_mixed_is_ambiguous(self, tmp_path: Path):
        _seed_images(tmp_path / "train", ("a",))
        _seed_images(tmp_path / "extra", ("b",))
        report = PreflightReport()
        discover_layout(tmp_path, None, report)
        assert "ambiguous_media_layout" in report.findings

    def test_root_files_next_to_view_dirs_is_ambiguous(self, tmp_path: Path):
        _seed_images(tmp_path, ("root",))
        _seed_images(tmp_path / "left", ("a",))
        report = PreflightReport()
        discover_layout(tmp_path, None, report)
        assert "ambiguous_media_layout" in report.findings

    def test_mixed_kinds_in_one_folder(self, tmp_path: Path):
        _seed_images(tmp_path, ("a",))
        shutil.copy(VIDEO_MP4_ASSET_URL, tmp_path / "b.mp4")
        report = PreflightReport()
        discover_layout(tmp_path, None, report)
        assert "mixed_media_kinds" in report.findings

    def test_inconsistent_split_views(self, tmp_path: Path):
        _seed_images(tmp_path / "train" / "left", ("a",))
        _seed_images(tmp_path / "val" / "right", ("a",))
        report = PreflightReport()
        discover_layout(tmp_path, None, report)
        assert "inconsistent_split_views" in report.findings

    def test_declared_view_folder_missing(self, tmp_path: Path):
        _seed_images(tmp_path / "left", ("a",))
        report = PreflightReport()
        layout = discover_layout(tmp_path, {"left": "image", "right": "image"}, report)
        assert "view_folder_missing" in report.findings
        assert layout.total_records == 1  # the present view still imports

    def test_empty_folder_reports_no_media(self, tmp_path: Path):
        (tmp_path / "empty").mkdir()
        report = PreflightReport()
        discover_layout(tmp_path / "empty", None, report)
        assert "no_media_found" in report.findings

    def test_snake_cased_view_folders_match_declared_views(self, tmp_path: Path):
        _seed_images(tmp_path / "My-Left", ("a",))
        _seed_images(tmp_path / "My-Right", ("a",))
        report = PreflightReport()
        layout = discover_layout(tmp_path, {"my_left": "image", "my_right": "image"}, report)
        assert report.is_valid
        assert layout.total_records == 1
        assert set(layout.splits[0].records[0].files) == {"my_left", "my_right"}

    def test_inferred_view_folder_collision_is_reported(self, tmp_path: Path):
        """Two folders snake-casing to the same view must not silently drop one folder's files."""
        _seed_images(tmp_path / "Left Cam", ("a",))
        _seed_images(tmp_path / "left_cam", ("a",))
        report = PreflightReport()
        layout = discover_layout(tmp_path, None, report)
        assert "view_name_collision" in report.findings
        assert layout.total_records == 0  # ambiguous: nothing imports minus a view

    def test_declared_view_matched_by_two_folders_is_reported(self, tmp_path: Path):
        _seed_images(tmp_path / "Left Cam", ("a",))
        _seed_images(tmp_path / "left_cam", ("a",))
        report = PreflightReport()
        layout = discover_layout(tmp_path, {"left_cam": "image", "right": "image"}, report)
        assert "view_name_collision" in report.findings
        assert layout.total_records == 0

    def test_declared_split_named_view_is_rejected(self, tmp_path: Path):
        _seed_images(tmp_path / "train", ("a",))
        report = PreflightReport()
        layout = discover_layout(tmp_path, {"train": "image"}, report)
        assert "view_name_reserved" in report.findings
        assert layout.total_records == 0

    def test_single_declared_view_with_odd_subdirs_warns(self, tmp_path: Path):
        """The legacy every-subdir-is-a-split behavior stays, but stops being silent."""
        _seed_images(tmp_path / "day1", ("a",))
        _seed_images(tmp_path / "day2", ("b",))
        report = PreflightReport()
        layout = discover_layout(tmp_path, {"image": "image"}, report)
        assert report.findings["subdirs_treated_as_splits"].severity == "warning"
        assert report.is_valid  # a warning, not an error: the layout still imports
        assert {split.name for split in layout.splits} == {"day1", "day2"}
        assert layout.total_records == 2

    def test_flat_declared_view_duplicate_stems_are_reported(self, tmp_path: Path):
        """The legacy stem-keyed path detects a.jpg + a.png like inference does."""
        _seed_images(tmp_path, ("a",))
        _seed_images(tmp_path, ("a",), asset=IMAGE_PNG_ASSET_URL)
        report = PreflightReport()
        discover_layout(tmp_path, {"image": "image"}, report)
        assert "duplicate_view_stem" in report.findings


class TestRawImages:
    def test_flat_folder_inference(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_images(source, ("a", "b", "c"))
        spec = _spec({"dataset": {"name": "flat"}})
        plan = analyze(source, spec)
        assert plan.report.is_valid
        assert plan.splits == {"default": 3}
        assert plan.inferred_schema["workspace"] == "image"
        assert plan.inferred_schema["views"]["image"]["base"] == "Image"
        assert plan.previews and plan.previews[0].thumbnails["image"].startswith("data:image/jpeg;base64,")
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(), source=source, spec=spec, expected_counts={"records": 3, "images": 3}
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        case.assert_idempotent_rerun(dataset, tmp_path / "data")

    def test_multi_view_stem_matching(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_images(source / "left", ("a", "b"))
        _seed_images(source / "right", ("a", "b"))
        _seed_images(source / "right", ("c",), asset=IMAGE_PNG_ASSET_URL)  # missing under left
        spec = _spec(
            {
                "dataset": {"name": "multi", "workspace": "image"},
                "schema": {"entity": {"attrs": {"category": "str"}}, "annotations": ["bbox"]},
            }
        )
        plan = analyze(source, spec)
        assert plan.splits == {"default": 3}
        assert set(plan.inferred_schema["views"]) == {"left", "right"}
        assert plan.inferred_schema["entity"]["fields"]["category"]["type"] == "str"
        assert "bbox" in plan.inferred_schema and "keypoint" not in plan.inferred_schema
        warning = plan.report.findings["missing_view_file"]
        assert warning.severity == "warning"
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(), source=source, spec=spec, expected_counts={"records": 3, "images": 5}
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        case.assert_idempotent_rerun(dataset, tmp_path / "data")
        entities = dataset.open_table("entities").schema
        assert "category" in entities.names

    def test_split_dirs_with_nested_views(self, tmp_path: Path):
        source = tmp_path / "raw"
        for split in ("train", "val"):
            _seed_images(source / split / "left", ("a",))
            _seed_images(source / split / "right", ("a",))
        plan = analyze(source, _spec({"dataset": {"name": "splits"}}))
        assert plan.report.is_valid
        assert plan.splits == {"train": 1, "val": 1}
        assert set(plan.inferred_schema["views"]) == {"left", "right"}

    def test_legacy_split_layout_ids_are_stable(self, tmp_path: Path):
        """The pre-0.8.1 media-only shape (split dirs, single image view) keeps its ids."""
        source = tmp_path / "raw"
        _seed_images(source / "train", ("a", "b", "c"))
        spec = ImportSpec.model_validate({"dataset": {"name": "legacy", "workspace": "image"}})
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(), source=source, spec=spec, expected_counts={"records": 3, "images": 3}
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        records = sorted(row["id"] for row in dataset.open_table("records").search().select(["id"]).to_list())
        from pixano.datasets.io.ids import stable_id

        expected = sorted(
            stable_id("raw", "train", stem, ordinal) for ordinal, stem in enumerate(("a", "b", "c"), start=1)
        )
        assert records == expected

    def test_detection_of_raw_folder(self, tmp_path: Path):
        _seed_images(tmp_path / "raw", ("a",))
        detected = FORMATS.detect(SourceRef.from_string(str(tmp_path / "raw")))
        assert detected.name == "pixano_jsonl"


class TestRawVideos:
    @needs_ffmpeg
    def test_extract_frames_default_with_cap(self, tmp_path: Path):
        source = tmp_path / "vids"
        source.mkdir()
        for stem in ("v1", "v2"):
            shutil.copy(VIDEO_MP4_ASSET_URL, source / f"{stem}.mp4")
        spec = _spec({"dataset": {"name": "vids"}, "options": {"max_frames_per_video": 4}})
        plan = analyze(source, spec)
        assert plan.report.is_valid
        assert plan.inferred_schema["workspace"] == "video"
        assert plan.inferred_schema["views"]["video"]["base"] == "SequenceFrame"
        assert plan.media_size_estimate_bytes and plan.media_size_estimate_bytes > 0
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(),
            source=source,
            spec=spec,
            expected_counts={"records": 2, "sequence_frames": 8},
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        case.assert_idempotent_rerun(dataset, tmp_path / "data")
        frames = dataset.open_table("sequence_frames").search().select(["frame_index", "timestamp"]).to_list()
        assert all(row["timestamp"] >= 0 for row in frames)

    @needs_ffmpeg
    def test_extract_resamples_at_requested_fps(self, tmp_path: Path):
        """options.fps on video FILES is a sampling rate: fewer frames, timestamps on the fps grid."""
        source = tmp_path / "vids"
        source.mkdir()
        shutil.copy(VIDEO_MP4_ASSET_URL, source / "clip.mp4")  # ~30 fps, ~7 s, 209 frames
        spec = _spec({"dataset": {"name": "sampled"}, "options": {"fps": 2}})
        case = DatasetImporterTestCase(importer=PixanoJsonlImporter(), source=source, spec=spec)
        dataset, _ = case.run_import(tmp_path / "data")
        frames = dataset.open_table("sequence_frames").search().select(["frame_index", "timestamp"]).to_list()
        assert 12 <= len(frames) <= 16  # ~7 s at 2 fps, NOT 209 native frames
        for row in frames:
            assert row["timestamp"] == pytest.approx(row["frame_index"] / 2)

    @needs_ffmpeg
    def test_extract_fps_with_cap_keeps_sampling_grid(self, tmp_path: Path):
        source = tmp_path / "vids"
        source.mkdir()
        shutil.copy(VIDEO_MP4_ASSET_URL, source / "clip.mp4")
        spec = _spec({"dataset": {"name": "capped"}, "options": {"fps": 2, "max_frames_per_video": 5}})
        plan = analyze(source, spec)
        assert plan.report.is_valid
        assert plan.media_size_estimate_bytes  # estimate follows the sampled count
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(),
            source=source,
            spec=spec,
            expected_counts={"records": 1, "sequence_frames": 5},
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        frames = dataset.open_table("sequence_frames").search().select(["frame_index", "timestamp"]).to_list()
        for row in frames:
            assert row["timestamp"] == pytest.approx(row["frame_index"] / 2)

    def test_invalid_fps_rejected_for_extract(self, tmp_path: Path):
        from pixano.datasets.io import SpecValidationError

        source = tmp_path / "vids"
        source.mkdir()
        shutil.copy(VIDEO_MP4_ASSET_URL, source / "clip.mp4")
        spec = _spec({"dataset": {"name": "bad"}, "options": {"fps": -1}})
        with pytest.raises(SpecValidationError, match="fps"):
            analyze(source, spec)

    @needs_ffmpeg
    def test_garbage_video_fails_analyze(self, tmp_path: Path):
        """An unprobeable video is an analyze error, not a silent empty record at ingest."""
        source = tmp_path / "vids"
        source.mkdir()
        shutil.copy(VIDEO_MP4_ASSET_URL, source / "ok.mp4")
        (source / "bad.mp4").write_bytes(b"not really a video")
        plan = analyze(source, _spec({"dataset": {"name": "vids"}}))
        assert "unreadable_video" in plan.report.findings
        assert not plan.report.is_valid

    @needs_ffmpeg
    def test_reference_mode_emits_video_rows(self, tmp_path: Path):
        source = tmp_path / "vids"
        source.mkdir()
        shutil.copy(VIDEO_MP4_ASSET_URL, source / "clip.mp4")
        spec = _spec({"dataset": {"name": "vidref"}, "options": {"frames": "reference"}})
        plan = analyze(source, spec)
        assert plan.inferred_schema["views"]["video"]["base"] == "Video"
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(), source=source, spec=spec, expected_counts={"records": 1, "videos": 1}
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        video = dataset.get_data("videos")[0]
        assert video.fps > 0
        assert video.to_timestamp == pytest.approx(video.duration)  # the whole file's end, never -1


def _seed_layout(root: Path, rel_files: list[str]) -> None:
    """Copy assets to relative paths — videos for .mp4 names, images otherwise."""
    for rel in rel_files:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(VIDEO_MP4_ASSET_URL if rel.endswith(".mp4") else IMAGE_JPG_ASSET_URL, target)


class TestVideoLayoutMatrix:
    """The eight acceptable raw-video layouts, pinned exactly as specified.

    Video files:   root/{split}/{views}/*.mp4 · root/{views}/*.mp4 ·
                   root/{split}/*.mp4 · root/*.mp4
    Frame folders: root/{split}/{views}/{video}/*.jpg · root/{views}/{video}/*.jpg ·
                   root/{split}/{video}/*.jpg · root/{video}/*.jpg
    """

    FILES_LAYOUTS = [
        (
            "split_views",
            ["train/front/a.mp4", "train/side/a.mp4", "val/front/b.mp4", "val/side/b.mp4"],
            {"train", "val"},
            2,
        ),
        ("views_only", ["front/a.mp4", "side/a.mp4"], {"default"}, 1),
        ("split_only", ["train/a.mp4", "val/b.mp4"], {"train", "val"}, 2),
        ("flat", ["a.mp4", "b.mp4"], {"default"}, 2),
    ]
    FOLDER_LAYOUTS = [
        (
            "split_views",
            ["train/front/v1/f0.jpg", "train/side/v1/f0.jpg", "val/front/v2/f0.jpg", "val/side/v2/f0.jpg"],
            {"train", "val"},
            2,
        ),
        ("views_only", ["front/v1/f0.jpg", "side/v1/f0.jpg"], {"default"}, 1),
        ("split_only", ["train/v1/f0.jpg", "val/v2/f0.jpg"], {"train", "val"}, 2),
        ("flat", ["v1/f0.jpg", "v2/f0.jpg"], {"default"}, 2),
    ]

    def _check(self, tmp_path: Path, files: list[str], options: dict, splits: set[str], records: int) -> None:
        source = tmp_path / "src"
        _seed_layout(source, files)
        spec = _spec({"dataset": {"name": "layout", "workspace": "video"}, "options": options})
        plan = analyze(source, spec)
        assert plan.report.is_valid, plan.report.findings
        assert set(plan.splits) == splits
        assert plan.totals.records == records
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(), source=source, spec=spec, expected_counts={"records": records}
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        assert dataset.open_table("sequence_frames").count_rows() > 0

    @needs_ffmpeg
    @pytest.mark.parametrize(("name", "files", "splits", "records"), FILES_LAYOUTS)
    def test_video_file_layouts(self, tmp_path: Path, name: str, files: list, splits: set, records: int):
        self._check(tmp_path, files, {"max_frames_per_video": 2}, splits, records)

    @pytest.mark.parametrize(("name", "files", "splits", "records"), FOLDER_LAYOUTS)
    def test_frame_folder_layouts(self, tmp_path: Path, name: str, files: list, splits: set, records: int):
        self._check(tmp_path, files, {"frames": "folders"}, splits, records)


class TestFrameFolders:
    """Pre-extracted frame folders: options {frames: folders} — no ffmpeg involved."""

    def test_single_view_folder_frames(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_frames(source / "clip_a", ("f0.jpg", "f1.jpg", "f2.jpg"))
        _seed_frames(source / "clip_b", ("f0.jpg", "f1.jpg"))
        spec = _spec({"dataset": {"name": "folders"}, "options": {"frames": "folders"}})
        plan = analyze(source, spec)
        assert plan.report.is_valid, plan.report.findings
        assert "ffmpeg_required" not in plan.report.findings
        assert not plan.media_size_estimate_bytes  # frames are already counted in media_bytes
        assert plan.totals.media_bytes and plan.totals.media_bytes > 0
        assert plan.splits == {"default": 2}
        assert plan.inferred_schema["workspace"] == "video"
        assert plan.inferred_schema["views"]["video"]["base"] == "SequenceFrame"
        assert plan.previews and plan.previews[0].thumbnails["video"].startswith("data:image/jpeg;base64,")
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(),
            source=source,
            spec=spec,
            expected_counts={"records": 2, "sequence_frames": 5},
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        case.assert_idempotent_rerun(dataset, tmp_path / "data")
        frames = dataset.open_table("sequence_frames").search().select(["frame_index", "timestamp"]).to_list()
        assert all(row["timestamp"] == 0.0 for row in frames)  # no fps given

    def test_multi_view_split_folder_frames(self, tmp_path: Path):
        source = tmp_path / "vids"
        for split in ("train", "val"):
            for view in ("front", "side"):
                _seed_frames(source / split / view / "v1", ("f0.jpg", "f1.jpg"))
        spec = _spec(
            {
                "dataset": {"name": "mv", "workspace": "video"},
                "schema": {"views": {"front": "sequence_frames", "side": "sequence_frames"}},
                "options": {"frames": "folders"},
            }
        )
        plan = analyze(source, spec)
        assert plan.report.is_valid, plan.report.findings
        assert plan.splits == {"train": 1, "val": 1}
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(),
            source=source,
            spec=spec,
            expected_counts={"records": 2, "sequence_frames": 8},
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        case.assert_idempotent_rerun(dataset, tmp_path / "data")

    def test_missing_video_in_one_view_warns(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_frames(source / "front" / "v1", ("f0.jpg", "f1.jpg"))
        _seed_frames(source / "front" / "v2", ("f0.jpg", "f1.jpg"))
        _seed_frames(source / "side" / "v1", ("f0.jpg", "f1.jpg"))
        spec = _spec({"dataset": {"name": "mv"}, "options": {"frames": "folders"}})
        plan = analyze(source, spec)
        assert plan.report.findings["missing_view_file"].severity == "warning"
        assert plan.report.is_valid
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(),
            source=source,
            spec=spec,
            expected_counts={"records": 2, "sequence_frames": 6},
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)

    def test_folder_frames_cap_keeps_original_indices(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_frames(source / "clip", tuple(f"f{i:02d}.jpg" for i in range(10)))
        spec = _spec({"dataset": {"name": "cap"}, "options": {"frames": "folders", "max_frames_per_video": 4}})
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(),
            source=source,
            spec=spec,
            expected_counts={"records": 1, "sequence_frames": 4},
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        frames = dataset.open_table("sequence_frames").search().select(["frame_index"]).to_list()
        assert sorted(row["frame_index"] for row in frames) == [0, 2, 5, 7]

    def test_folder_frames_lexicographic_order(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_frames(source / "clip", ("b_second.jpg",))
        _seed_frames(source / "clip", ("a_first.png",), asset=IMAGE_PNG_ASSET_URL)
        spec = _spec({"dataset": {"name": "order"}, "options": {"frames": "folders"}})
        case = DatasetImporterTestCase(importer=PixanoJsonlImporter(), source=source, spec=spec)
        dataset, _ = case.run_import(tmp_path / "data")
        frames = dataset.open_table("sequence_frames").search().select(["frame_index", "format"]).to_list()
        by_index = {row["frame_index"]: row["format"] for row in frames}
        assert by_index == {0: "PNG", 1: "JPEG"}  # name order, not pick order

    def test_folder_frames_fps_stamps_timestamps(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_frames(source / "clip", ("f0.jpg", "f1.jpg", "f2.jpg"))
        spec = _spec({"dataset": {"name": "fps"}, "options": {"frames": "folders", "fps": 10}})
        case = DatasetImporterTestCase(importer=PixanoJsonlImporter(), source=source, spec=spec)
        dataset, _ = case.run_import(tmp_path / "data")
        frames = dataset.open_table("sequence_frames").search().select(["frame_index", "timestamp"]).to_list()
        for row in frames:
            assert row["timestamp"] == pytest.approx(row["frame_index"] / 10)

    def test_invalid_fps_rejected(self, tmp_path: Path):
        from pixano.datasets.io import SpecValidationError

        source = tmp_path / "vids"
        _seed_frames(source / "clip", ("f0.jpg",))
        spec = _spec({"dataset": {"name": "bad"}, "options": {"frames": "folders", "fps": 0}})
        with pytest.raises(SpecValidationError, match="fps"):
            analyze(source, spec)

    def test_mixed_videos_and_frame_folders_error(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_frames(source / "clip", ("f0.jpg",))
        shutil.copy(VIDEO_MP4_ASSET_URL, source / "stray.mp4")
        plan = analyze(source, _spec({"dataset": {"name": "mixed"}, "options": {"frames": "folders"}}))
        assert "mixed_media_kinds" in plan.report.findings
        assert not plan.report.is_valid

    def test_images_at_split_root_error(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_images(source, ("loose",))
        plan = analyze(source, _spec({"dataset": {"name": "loose"}, "options": {"frames": "folders"}}))
        assert "frames_folder_required" in plan.report.findings
        assert not plan.report.is_valid

    def test_mixed_depth_error(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_frames(source / "clip_a", ("f0.jpg",))
        _seed_frames(source / "front" / "clip_b", ("f0.jpg",))
        plan = analyze(source, _spec({"dataset": {"name": "depths"}, "options": {"frames": "folders"}}))
        assert "frames_depth_mismatch" in plan.report.findings
        assert not plan.report.is_valid

    def test_folders_mode_never_inferred(self, tmp_path: Path):
        """The same tree WITHOUT the option is plain multi-view images — never guessed as videos."""
        source = tmp_path / "vids"
        _seed_frames(source / "clip_a", ("f0.jpg", "f1.jpg"))
        _seed_frames(source / "clip_b", ("f0.jpg", "f1.jpg"))
        plan = analyze(source, _spec({"dataset": {"name": "plain"}}))
        assert plan.report.is_valid
        assert plan.inferred_schema["workspace"] == "image"
        assert set(plan.inferred_schema["views"]) == {"clip_a", "clip_b"}


class TestRawText:
    def test_text_folder(self, tmp_path: Path):
        source = tmp_path / "notes"
        source.mkdir()
        for stem in ("x", "y"):
            (source / f"{stem}.txt").write_text(f"hello {stem}", encoding="utf-8")
        spec = _spec({"dataset": {"name": "notes"}})
        plan = analyze(source, spec)
        assert plan.report.is_valid
        assert plan.inferred_schema["views"]["text"]["base"] == "Text"
        assert "text_span" in plan.inferred_schema and "classification" in plan.inferred_schema
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(), source=source, spec=spec, expected_counts={"records": 2, "texts": 2}
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        contents = {row.content for row in dataset.get_data("texts")}
        assert contents == {"hello x", "hello y"}

    def test_non_utf8_text_fails_analyze(self, tmp_path: Path):
        source = tmp_path / "notes"
        source.mkdir()
        (source / "ok.txt").write_text("fine", encoding="utf-8")
        (source / "bad.txt").write_bytes(b"\xff\xfe broken \xff")
        plan = analyze(source, _spec({"dataset": {"name": "notes"}}))
        assert "unreadable_text" in plan.report.findings
        assert not plan.report.is_valid

    def test_non_utf8_text_beyond_probe_budget_fails_at_ingest(self, tmp_path: Path):
        """Past the bounded analyze probes, the ingest read still fails loudly, not with a stacktrace-less row."""
        source = tmp_path / "notes"
        source.mkdir()
        for index in range(40):  # AnalyzeLimits.max_media_probes is 32
            (source / f"n{index:03d}.txt").write_text("fine", encoding="utf-8")
        (source / "z_bad.txt").write_bytes(b"\xff\xfe broken")
        spec = _spec({"dataset": {"name": "notes"}})
        plan = analyze(source, spec)
        assert plan.report.is_valid  # the bad file sorts past the probe budget
        case = DatasetImporterTestCase(importer=PixanoJsonlImporter(), source=source, spec=spec)
        with pytest.raises(MetadataError, match="not valid UTF-8"):
            case.run_import(tmp_path / "data")


class TestRequiredRecordAttrs:
    def test_required_record_attr_flagged_in_media_only_analyze(self, tmp_path: Path):
        """Media-only ingest creates records with no attr values: a required record attr can never be satisfied."""
        source = tmp_path / "raw"
        _seed_images(source, ("a",))
        spec = _spec(
            {
                "dataset": {"name": "raw", "workspace": "image"},
                "schema": {"record": {"attrs": {"weather": {"type": "str", "required": True}}}},
            }
        )
        plan = analyze(source, spec)
        assert "required_record_attr" in plan.report.findings
        assert not plan.report.is_valid

    def test_defaulted_record_attr_is_fine(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_images(source, ("a",))
        spec = _spec(
            {"dataset": {"name": "raw", "workspace": "image"}, "schema": {"record": {"attrs": {"weather": "str"}}}}
        )
        plan = analyze(source, spec)
        assert plan.report.is_valid
        assert "required_record_attr" not in plan.report.findings


class TestInferredSchemaStamping:
    def test_user_schema_wins_over_inference(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_images(source / "pictures", ("a",))
        spec = _spec(
            {
                "dataset": {"name": "declared", "workspace": "image"},
                "schema": {"views": {"pictures": "image"}, "annotations": ["classification"]},
            }
        )
        plan = analyze(source, spec)
        assert plan.report.is_valid
        assert set(plan.inferred_schema["views"]) == {"pictures"}
        assert "classification" in plan.inferred_schema and "bbox" not in plan.inferred_schema

    def test_jsonl_corpus_plan_carries_schema(self, tmp_path: Path):
        from tests.datasets.io.formats.test_jsonl_importer import SPECS, materialize_corpus

        source = materialize_corpus("voc_like", tmp_path)
        plan = analyze(source, ImportSpec.model_validate(SPECS["voc_like"]))
        assert plan.inferred_schema is not None
        assert plan.inferred_schema["record"]["fields"]["license"]["type"] == "str"
        assert plan.inferred_schema["entity"]["fields"]["is_difficult"]["type"] == "bool"
        assert plan.inferred_schema["views"]["image"]["base"] == "Image"


class TestEmptySourceGuard:
    def test_stray_metadata_jsonl_next_to_flat_images_is_flagged(self, tmp_path: Path):
        """A raw-image folder with a stray root metadata.jsonl must not import 0 records silently."""
        source = tmp_path / "raw"
        _seed_images(source, ("a", "b", "c"))
        (source / "metadata.jsonl").write_text('{"$pixano": "jsonl/2"}\n', encoding="utf-8")
        assert not is_media_only_source(source)  # the stray file disables media-only mode
        plan = analyze(source, _spec({"dataset": {"name": "raw", "workspace": "image"}}))
        assert plan.totals.records == 0
        assert not plan.report.is_valid
        assert "empty_source" in plan.report.findings

    def test_empty_folder_is_flagged(self, tmp_path: Path):
        source = tmp_path / "empty"
        source.mkdir()
        plan = analyze(source, _spec({"dataset": {"name": "empty", "workspace": "image"}}))
        assert not plan.report.is_valid  # no_media_found or empty_source — either way, loud

    def test_clean_flat_images_do_not_trip_the_guard(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_images(source, ("a", "b"))
        plan = analyze(source, _spec({"dataset": {"name": "raw", "workspace": "image"}}))
        assert plan.totals.records == 2
        assert plan.report.is_valid
        assert "empty_source" not in plan.report.findings


def _seed_arrays(directory: Path, stems: tuple[str, ...], suffix: str = ".npy", dtype: str = "uint16") -> None:
    """Value images of 5 rows of 7 numbers."""
    directory.mkdir(parents=True, exist_ok=True)
    for stem in stems:
        if suffix == ".npy":
            save_npy(directory / f"{stem}.npy", pixels_of(dtype))
        else:
            write_tiff(directory / f"{stem}{suffix}", pixels_of(dtype))


def _seed_features(directory: Path, stems: tuple[str, ...]) -> None:
    """Arrays that are not images: one vector per photo."""
    directory.mkdir(parents=True, exist_ok=True)
    for stem in stems:
        np.save(directory / f"{stem}.npy", np.zeros(512, dtype=np.float32))


def _records(layout) -> dict[str, list[tuple[str, dict[str, str]]]]:
    return {
        split.name: [
            (group.key, {view: path.relative_to(split.root).as_posix() for view, path in group.files.items()})
            for group in split.records
        ]
        for split in layout.splits
    }


def _image_rows(dataset, table: str = "images") -> list[tuple[str, int, int, str, bytes]]:
    """The rows of a table of images, as they are stored."""
    columns = ["logical_name", "width", "height", "format", "raw_bytes"]
    rows = dataset.open_table(table).search().select(columns).limit(1000).to_list()
    return sorted(tuple(row[column] for column in columns) for row in rows)


class TestValueImageFiles:
    """A `.npy` or a TIFF is an image (IO-141), and changes nothing of how the other media import (IO-143)."""

    @pytest.mark.parametrize("suffix", [".npy", ".tif", ".tiff"])
    def test_a_folder_of_arrays_beside_photos_is_a_view(self, tmp_path: Path, suffix: str):
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a", "b"))
        _seed_arrays(source / "depth", ("a", "b"), suffix)
        spec = _spec({"dataset": {"name": "rgbd", "workspace": "image"}})

        plan = analyze(source, spec)

        assert plan.report.is_valid, plan.report.findings
        assert set(plan.inferred_schema["views"]) == {"rgb", "depth"}
        assert "undeclared_value_image" in plan.report.findings  # it declares no pixel values (IO-145)
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(), source=source, spec=spec, expected_counts={"records": 2, "images": 4}
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        # Stored as their files: 5 rows of 7 numbers are 7 wide and 5 high (DATA-59).
        image_format = "NPY" if suffix == ".npy" else "TIFF"
        depth = [row[1:] for row in _image_rows(dataset) if row[0] == "depth"]
        assert depth == [(7, 5, image_format, (source / "depth" / f"{stem}{suffix}").read_bytes()) for stem in "ab"]

    def test_a_folder_of_arrays_alone_imports(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_arrays(source, ("a", "b"), dtype="float32")
        spec = _spec(
            {
                "dataset": {"name": "depth", "workspace": "image"},
                "schema": {
                    "views": {"depth": {"kind": "image", "pixel_values": {"modality": "depth", "dtype": "float32"}}}
                },
            }
        )
        plan = analyze(source, spec)
        assert plan.report.is_valid, plan.report.findings
        assert not plan.report.warnings
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(), source=source, spec=spec, expected_counts={"records": 2, "images": 2}
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)

    def test_arrays_beside_photos_in_one_folder_are_left_out(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_images(source, ("a", "b"))
        _seed_arrays(source, ("a",))
        _seed_features(source, ("b",))
        spec = _spec({"dataset": {"name": "photos"}})

        plan = analyze(source, spec)

        assert plan.report.is_valid, plan.report.findings
        assert plan.splits == {"default": 2}
        warning = plan.report.findings["array_beside_images"]
        assert (warning.severity, warning.count) == ("warning", 2)
        assert "'a.npy' is left out" in warning.suggestion
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(), source=source, spec=spec, expected_counts={"records": 2, "images": 2}
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        assert {row.format for row in dataset.get_data("images", limit=10)} == {"JPEG"}

    def test_a_folder_of_arrays_that_are_not_images_is_left_out(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a", "b"))
        _seed_features(source / "features", ("a", "b"))

        plan = analyze(source, _spec({"dataset": {"name": "photos"}}))

        assert plan.report.is_valid, plan.report.findings
        assert set(plan.inferred_schema["views"]) == {"rgb"}
        warning = plan.report.findings["arrays_not_images"]
        assert warning.severity == "warning" and warning.samples[0].file == str(source / "features")
        assert "'a.npy' holds an array of shape (512,)" in warning.suggestion

    @pytest.mark.parametrize(
        ("media", "arrays"),
        [
            (["a.jpg", "b.jpg"], "depth"),  # files beside a folder: ambiguous
            (["train/a.jpg", "val/b.jpg"], "depth"),  # split names beside another folder
            (["clips/a.mp4"], "clips"),  # arrays among videos: mixed kinds
        ],
        ids=["beside-files", "beside-splits", "among-videos"],
    )
    def test_arrays_that_would_change_the_layout_are_left_out(self, tmp_path: Path, media: list[str], arrays: str):
        source = tmp_path / "raw"
        _seed_layout(source, media)
        _seed_arrays(source / arrays, ("a",))
        without = tmp_path / "without"
        _seed_layout(without, media)
        expected = discover_layout(without, None, PreflightReport())

        report = PreflightReport()
        layout = discover_layout(source, None, report)

        assert report.is_valid, report.findings
        assert _records(layout) == _records(expected)
        warning = report.findings["arrays_change_layout"]
        assert warning.severity == "warning" and warning.samples[0].file == str(source / arrays)

    def test_a_folder_of_frames_keeps_its_pictures_and_leaves_out_its_arrays(self, tmp_path: Path):
        source = tmp_path / "vids"
        for clip in ("clip_a", "clip_b"):
            _seed_frames(source / clip, ("f0.jpg", "f1.jpg"))
            _seed_arrays(source / clip, ("f0", "f1"))
        spec = _spec({"dataset": {"name": "folders"}, "options": {"frames": "folders"}})

        plan = analyze(source, spec)

        assert plan.report.is_valid, plan.report.findings
        assert plan.report.findings["array_beside_images"].count == 4
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(),
            source=source,
            spec=spec,
            expected_counts={"records": 2, "sequence_frames": 4},
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        assert {row.format for row in dataset.get_data("sequence_frames", limit=10)} == {"JPEG"}

    def test_folders_of_frames_of_arrays_are_a_view(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_frames(source / "rgb" / "clip_a", ("f0.jpg", "f1.jpg"))
        _seed_arrays(source / "depth" / "clip_a", ("f0", "f1"), ".tif", dtype="float32")
        spec = _spec({"dataset": {"name": "folders"}, "options": {"frames": "folders"}})

        plan = analyze(source, spec)

        assert plan.report.is_valid, plan.report.findings
        assert set(plan.inferred_schema["views"]) == {"rgb", "depth"}
        case = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(), source=source, spec=spec, expected_counts={"sequence_frames": 4}
        )
        dataset, _ = case.run_import(tmp_path / "data")
        case.assert_counts(dataset)
        depth = [row[1:4] for row in _image_rows(dataset, "sequence_frames") if row[0] == "depth"]
        assert depth == [(7, 5, "TIFF")] * 2

    def test_a_npy_and_a_tif_of_one_name_are_an_error(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a",))
        _seed_arrays(source / "depth", ("a",))
        _seed_arrays(source / "depth", ("a",), ".tif")

        plan = analyze(source, _spec({"dataset": {"name": "rgbd"}}))

        assert plan.report.findings["duplicate_view_stem"].severity == "error"

    def test_a_npy_and_a_tif_of_one_name_are_an_error_in_a_folder_of_frames(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_arrays(source / "clip_a", ("f0", "f1"))
        _seed_arrays(source / "clip_a", ("f1",), ".tif")
        _seed_arrays(source / "clip_b", ("f0",))

        plan = analyze(source, _spec({"dataset": {"name": "folders"}, "options": {"frames": "folders"}}))

        finding = plan.report.findings["duplicate_view_stem"]
        assert finding.severity == "error" and finding.samples[0].file == str(source / "clip_a" / "f1.tif")

    def test_the_discovery_judges_arrays_within_the_bound_of_the_probes(self, tmp_path: Path):
        """Analyze judges the arrays of a folder on the probes of IO-18; a file it does not probe is checked
        at ingest (IO-142, IO-143)."""
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a",))
        _seed_arrays(source / "depth", ("a",))
        _seed_features(source / "features", ("a",))

        probes = MediaProbes(limit=1)
        layout = discover_layout(source, None, PreflightReport(), probes=probes)
        assert set(layout.view_kinds) == {"rgb", "depth", "features"}  # the bound is spent on depth/
        assert probes.spent == 1

        report = PreflightReport()
        layout = discover_layout(source, None, report, probes=MediaProbes(limit=2))
        assert set(layout.view_kinds) == {"rgb", "depth"}
        assert "arrays_not_images" in report.findings

    @pytest.mark.parametrize(
        ("limit", "views"),
        [(1, {"rgb", "depth", "features"}), (2, {"rgb", "depth", "features"}), (3, {"rgb", "depth"})],
    )
    def test_a_broken_first_array_costs_a_probe(self, tmp_path: Path, limit: int, views: set[str]):
        """The discovery reads depth/a.npy, which is broken, then depth/b.npy, then features/a.npy, each read a
        probe; a folder that it does not judge within the bound is kept (IO-18, IO-143)."""
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a",))
        _seed_arrays(source / "depth", ("a", "b"))
        break_npy(source / "depth" / "a.npy", "cut-short")
        _seed_features(source / "features", ("a",))

        probes = MediaProbes(limit=limit)
        report = PreflightReport()
        layout = discover_layout(source, None, report, probes=probes)

        assert set(layout.view_kinds) == views
        assert probes.spent == limit
        assert ("arrays_not_images" in report.findings) == ("features" not in views)

    def test_an_array_that_analyze_does_not_probe_is_refused_at_ingest(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a", "b"))
        _seed_arrays(source / "depth", ("a",))
        _seed_features(source / "depth", ("b",))
        spec = _spec({"dataset": {"name": "rgbd"}})
        assert "array_not_an_image" in analyze(source, spec).report.findings

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(MediaResolutionError, match=r"'depth/b\.npy' holds an array of shape \(512,\)"):
            import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())

    def test_a_npy_whose_header_its_file_does_not_hold_is_refused(self, tmp_path: Path):
        """A negative axis, or more numbers than the file holds: refused from the header (IO-142)."""
        source = tmp_path / "raw"
        _seed_arrays(source, ("a",))
        write_npy_header(source / "b.npy", "<u2", (-6, 8), 96)
        write_npy_header(source / "c.npy", "<u2", (600, 800), 10)
        write_npy_header(source / "d.npy", "<f8", (2000000, 2000000), 16)
        spec = _spec({"dataset": {"name": "depth"}})

        finding = analyze(source, spec).report.findings["array_not_an_image"]
        assert (finding.severity, finding.count) == ("error", 3)
        assert [sample.file for sample in finding.samples] == [
            str(source / name) for name in ("b.npy", "c.npy", "d.npy")
        ]

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(
            MediaResolutionError, match=r"'b\.npy' cannot be read as an image: its header gives the shape"
        ):
            import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())

    @pytest.mark.parametrize("how", BROKEN_NPY)
    def test_a_folder_of_depth_maps_whose_first_file_is_broken_keeps_its_files(self, tmp_path: Path, how: str):
        """A broken file says nothing of the others: the discovery judges the folder on the next file, and
        analyze refuses the broken one, whose header the discovery read (IO-142, IO-143)."""
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a", "b"))
        _seed_arrays(source / "depth", ("a", "b"))
        break_npy(source / "depth" / "a.npy", how)
        spec = _spec({"dataset": {"name": "rgbd"}})

        plan = analyze(source, spec)

        assert set(plan.inferred_schema["views"]) == {"rgb", "depth"}
        assert [finding.code for finding in plan.report.errors] == ["array_not_an_image"]
        assert "arrays_not_images" not in plan.report.findings
        finding = plan.report.findings["array_not_an_image"]
        assert (finding.count, finding.samples[0].file) == (1, str(source / "depth" / "a.npy"))
        assert finding.suggestion.startswith("'a.npy' ") and finding.suggestion.endswith(": the import refuses it.")
        with pytest.raises(SpecValidationError, match="Analysis found 1 error"):
            import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())

    @pytest.mark.parametrize(
        ("kept", "judged"),
        [(2000, "a.npy"), (40, "b.npy")],
        ids=["cut-in-its-numbers", "cut-in-its-header"],
    )
    def test_a_folder_of_features_whose_first_file_is_cut_short_is_left_out(
        self, tmp_path: Path, kept: int, judged: str
    ):
        """A vector cut in its numbers still says that it is no image; one cut in its header says nothing, and the
        next file says it. Either way a source of photos imports as before (IO-143)."""
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a", "b"))
        _seed_features(source / "features", ("a", "b"))
        cut = source / "features" / "a.npy"
        cut.write_bytes(cut.read_bytes()[:kept])  # an interrupted copy

        plan = analyze(source, _spec({"dataset": {"name": "photos"}}))

        assert plan.report.is_valid, plan.report.findings
        assert set(plan.inferred_schema["views"]) == {"rgb"}
        assert plan.report.findings["arrays_not_images"].suggestion == (
            f"The .npy and TIFF files of 'features' are left out: they are not images ('{judged}' holds an array of "
            "shape (512,), and an image holds one number per pixel, in rows and columns: save it as an array of rows "
            "and columns)."
        )
        dataset, _ = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(),
            source=source,
            spec=_spec({"dataset": {"name": "photos"}}),
            expected_counts={"records": 2, "images": 2},
        ).run_import(tmp_path / "data")
        assert [row[0] for row in _image_rows(dataset)] == ["rgb", "rgb"]

    def test_a_folder_of_records_with_long_headers_is_left_out(self, tmp_path: Path):
        """np.save writes a header longer than numpy reads back for a record of hundreds of named fields: such a
        file is no image, not a broken one, and a source of photos imports as before (IO-143)."""
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a", "b"))
        _seed_images(source / "ir", ("a", "b"))
        records = np.zeros(3, dtype=[(f"field_{index}", "<f4") for index in range(600)])
        (source / "tables").mkdir()
        for stem in ("a", "b"):
            np.save(source / "tables" / f"{stem}.npy", records)

        plan = analyze(source, _spec({"dataset": {"name": "photos"}}))

        assert plan.report.is_valid, plan.report.findings
        assert set(plan.inferred_schema["views"]) == {"rgb", "ir"}
        assert plan.report.findings["arrays_not_images"].suggestion.startswith(
            "The .npy and TIFF files of 'tables' are left out: they are not images ('a.npy' has a header of "
        )
        dataset, _ = DatasetImporterTestCase(
            importer=PixanoJsonlImporter(),
            source=source,
            spec=_spec({"dataset": {"name": "photos"}}),
            expected_counts={"records": 2, "images": 4},
        ).run_import(tmp_path / "data")
        assert sorted(row[0] for row in _image_rows(dataset)) == ["ir", "ir", "rgb", "rgb"]

    def test_a_folder_whose_arrays_are_all_broken_is_kept_and_refused(self, tmp_path: Path):
        """No file reads: nothing says that the folder holds no images, and the import refuses each file (IO-142)."""
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a", "b"))
        _seed_arrays(source / "depth", ("a", "b"))
        break_npy(source / "depth" / "a.npy", "cut-short")
        break_npy(source / "depth" / "b.npy", "header-does-not-parse")

        plan = analyze(source, _spec({"dataset": {"name": "rgbd"}}))

        assert set(plan.inferred_schema["views"]) == {"rgb", "depth"}
        finding = plan.report.findings["array_not_an_image"]
        assert [sample.file for sample in finding.samples] == [
            str(source / "depth" / name) for name in ("a.npy", "b.npy")
        ]
        assert "arrays_not_images" not in plan.report.findings

    @pytest.mark.parametrize(
        "pixel_values", [{"modality": "depth", "dtype": "uint32"}, None], ids=["declared", "none"]
    )
    def test_a_tiff_that_nothing_decodes_is_refused_at_analyze_and_at_ingest(
        self, tmp_path: Path, pixel_values: dict | None
    ):
        """A TIFF compressed with LZMA, which no reader of value images decodes: its pixels never show (DATA-61)."""
        source = tmp_path / "raw"
        source.mkdir()
        write_tiff(source / "a.tif", pixels_of("uint32"))
        write_tiff(source / "b.tif", pixels_of("uint32"), compression=34925)
        depth: dict = {"kind": "image"} | ({"pixel_values": pixel_values} if pixel_values else {})
        spec = _spec({"dataset": {"name": "depth"}, "schema": {"views": {"depth": depth}}})
        why = (
            "'b.tif' is a TIFF compressed with LZMA, which cannot be decoded: save it without compression, or with "
            "LZW, Deflate or PackBits."
        )

        finding = analyze(source, spec).report.findings["unreadable_image"]
        assert (finding.severity, finding.suggestion) == ("error", why)
        assert finding.samples[0].file == str(source / "b.tif")

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(MediaResolutionError, match=f"^{re.escape(why)}$"):
            import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())

    def test_a_tiff_of_8_bits_compressed_with_jpeg_is_refused_at_analyze_and_at_ingest(self, tmp_path: Path):
        """In a view that declares numbers of 8 bits, a TIFF compressed with JPEG, which loses numbers, and whose
        damaged data libjpeg fills with numbers that it makes up: no reader of value images decodes it (DATA-64)."""
        source = tmp_path / "raw"
        source.mkdir()
        write_tiff(source / "a.tif", pixels_of("uint8"))
        PIL.Image.fromarray(pixels_of("uint8")).save(source / "b.tif", compression="jpeg")
        depth = {"kind": "image", "pixel_values": {"modality": "depth", "dtype": "uint8"}}
        spec = _spec({"dataset": {"name": "depth"}, "schema": {"views": {"depth": depth}}})
        why = (
            "'b.tif' is a TIFF compressed with JPEG, which cannot be decoded: save it without compression, or with "
            "LZW, Deflate or PackBits."
        )

        finding = analyze(source, spec).report.findings["unreadable_image"]
        assert (finding.severity, finding.suggestion) == ("error", why)
        assert finding.samples[0].file == str(source / "b.tif")

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(MediaResolutionError, match=f"^{re.escape(why)}$"):
            import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())

    @pytest.mark.parametrize(
        "pixel_values", [{"modality": "depth", "dtype": "uint16"}, None], ids=["declared", "none"]
    )
    def test_a_compressed_tiff_of_any_orientation_imports_with_its_rows_and_its_columns(
        self, tmp_path: Path, pixel_values: dict | None
    ):
        """Of the orientation 6, OpenCV would swap its rows and its columns: every reader of value images keeps the
        order that the file stores its numbers in, and the size of its tags (DATA-64)."""
        source = tmp_path / "raw"
        source.mkdir()
        write_tiff(source / "a.tif", pixels_of("uint16"))
        write_turned_tiff(source / "b.tif", pixels_of("uint16"), 6)
        depth: dict = {"kind": "image"} | ({"pixel_values": pixel_values} if pixel_values else {})
        spec = _spec({"dataset": {"name": "depth"}, "schema": {"views": {"depth": depth}}})

        plan = analyze(source, spec)

        assert plan.report.is_valid, plan.report.findings
        assert "unreadable_image" not in plan.report.findings
        result = import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())
        rows = _image_rows(open_dataset(result.dataset_path))
        assert [row[1:] for row in rows] == sorted(
            (7, 5, "TIFF", (source / name).read_bytes()) for name in ("a.tif", "b.tif")
        )

    @pytest.mark.parametrize(
        ("dtype", "pixel_values"),
        [
            ("uint16", {"modality": "depth", "dtype": "uint16"}),
            ("uint16", None),
            ("uint8", {"modality": "depth", "dtype": "uint8"}),
        ],
        ids=["declared", "none", "8-bit-declared"],
    )
    def test_a_png_cut_short_is_refused_at_analyze_and_at_ingest(
        self, tmp_path: Path, dtype: str, pixel_values: dict | None
    ):
        """A header of 3 rows over the data of 2: Pillow would give 0 for the numbers of the third, where the browser
        refuses the file (DATA-64)."""
        source = tmp_path / "raw"
        source.mkdir()
        PIL.Image.fromarray(pixels_of(dtype, 3, 3)).save(source / "a.png")
        PIL.Image.fromarray(pixels_of(dtype, 2, 3)).save(source / "b.png")
        rewrite_png(source / "b.png", rows=3)
        depth: dict = {"kind": "image"} | ({"pixel_values": pixel_values} if pixel_values else {})
        spec = _spec({"dataset": {"name": "depth"}, "schema": {"views": {"depth": depth}}})
        why = "'b.png' is a PNG cut short, whose image data gives 2 of its 3 rows: save it again."

        finding = analyze(source, spec).report.findings["unreadable_image"]
        assert (finding.severity, finding.suggestion) == ("error", why)
        assert finding.samples[0].file == str(source / "b.png")

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(MediaResolutionError, match=f"^{re.escape(why)}$"):
            import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())

    def test_a_png_whose_data_gives_its_rows_imports_whatever_follows_them(self, tmp_path: Path):
        """A chunk of image data after the zlib data of its rows: Pillow and the browser stop before it (DATA-64)."""
        source = tmp_path / "raw"
        source.mkdir()
        PIL.Image.fromarray(pixels_of("uint16", 3, 3)).save(source / "b.png")
        rewrite_png(source / "b.png", data=[png_image_data(source / "b.png"), b"\x01\x02\x03"])
        spec = _spec({"dataset": {"name": "depth"}})

        plan = analyze(source, spec)

        assert "unreadable_image" not in plan.report.findings
        result = import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())
        rows = _image_rows(open_dataset(result.dataset_path))
        assert [row[1:] for row in rows] == [(3, 3, "PNG", (source / "b.png").read_bytes())]

    def test_a_png_whose_data_reaches_past_the_window_of_its_header_imports(self, tmp_path: Path):
        """zlib, Pillow and the browser keep a window of 32 KiB, whatever smaller one the zlib header gives: the import
        reads the data so, at analyze and at ingest, over IDAT chunks and more than 1 MiB of rows (DATA-64)."""
        source = tmp_path / "raw"
        source.mkdir()
        write_png_reaching_past_its_window(source / "b.png")
        spec = _spec({"dataset": {"name": "depth"}})

        plan = analyze(source, spec)

        assert "unreadable_image" not in plan.report.findings
        result = import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())
        rows = _image_rows(open_dataset(result.dataset_path))
        assert [row[1:] for row in rows] == [(513, 1031, "PNG", (source / "b.png").read_bytes())]

    def test_a_png_whose_adler_32_is_wrong_is_refused_at_analyze_and_at_ingest(self, tmp_path: Path):
        """Its Adler-32 lies in an IDAT chunk of its own, past the read that completes the rows, where Pillow does not
        read it: zlib, given the data whole, refuses it, and so does the browser (DATA-64)."""
        source = tmp_path / "raw"
        source.mkdir()
        for stem in ("a", "b"):
            PIL.Image.fromarray(pixels_of("uint16", 3, 3)).save(source / f"{stem}.png")
        data = png_image_data(source / "b.png")
        rewrite_png(source / "b.png", data=[data[:-4], data[-4:-1] + bytes([data[-1] ^ 0xFF])])
        spec = _spec({"dataset": {"name": "depth"}})
        why = (
            "'b.png' is a PNG whose image data cannot be decoded: its Adler-32 checksum does not match the bytes that "
            "it gives, so the file is damaged: save it again."
        )

        finding = analyze(source, spec).report.findings["unreadable_image"]
        assert (finding.severity, finding.suggestion) == ("error", why)
        assert finding.samples[0].file == str(source / "b.png")

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))
        assert plan.report.is_valid, plan.report.findings
        with pytest.raises(MediaResolutionError, match=f"^{re.escape(why)}$"):
            import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())

    def test_an_8_bit_png_cut_short_imports_as_an_ordinary_image(self, tmp_path: Path):
        """In a view that declares no pixel values, an 8-bit gray PNG is an ordinary image: its header alone is read,
        and it imports as before, whatever its data gives (IO-143)."""
        source = tmp_path / "raw"
        source.mkdir()
        PIL.Image.fromarray(pixels_of("uint8", 2, 3)).save(source / "b.png")
        rewrite_png(source / "b.png", rows=3)
        spec = _spec({"dataset": {"name": "photos"}})

        plan = analyze(source, spec)

        assert plan.report.is_valid, plan.report.findings
        result = import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())
        rows = _image_rows(open_dataset(result.dataset_path))
        assert [row[1:] for row in rows] == [(3, 3, "PNG", (source / "b.png").read_bytes())]

    def test_an_ordinary_tiff_whose_orientation_libtiff_ignores_imports(self, tmp_path: Path):
        """An RGB TIFF whose Orientation holds 3 numbers past the end of its file: libtiff ignores it, and no reader
        of value images reads the tag. The import reads the size of the file, at analyze and at ingest."""
        source = tmp_path / "raw"
        source.mkdir()
        rgb = np.arange(13 * 21 * 3, dtype=np.uint8).reshape(13, 21, 3)
        for stem in ("a", "b"):
            PIL.Image.fromarray(rgb).save(source / f"{stem}.tif")
        write_entries(source / "b.tif", 274, (3, 3, struct.pack("<I", 2**32 - 2)))
        spec = _spec({"dataset": {"name": "photos"}})

        assert analyze(source, spec).report.is_valid

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))  # ingest reads b.tif
        assert plan.report.is_valid, plan.report.findings
        result = import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())
        assert [row[1:4] for row in _image_rows(open_dataset(result.dataset_path))] == [(21, 13, "TIFF")] * 2

    @pytest.mark.parametrize(
        "files",
        [["a.jpg", "b.jpg", "feat/x.npy", "feat/y.npy"], ["train/a.jpg", "val/b.jpg", "extra/x.npy"]],
        ids=["beside-files", "beside-splits"],
    )
    def test_an_inferred_layout_imports_the_records_of_its_plan(self, tmp_path: Path, files: list[str]):
        """Ingest discovers the layout as analyze inferred it, not as the views of its schema would read it (IO-9)."""
        source = tmp_path / "raw"
        for name in files:
            (source / name).parent.mkdir(parents=True, exist_ok=True)
            if name.endswith(".npy"):
                save_npy(source / name, pixels_of("uint16"))
            else:
                shutil.copy(IMAGE_JPG_ASSET_URL, source / name)
        spec = _spec({"dataset": {"name": "photos"}})
        plan = analyze(source, spec)
        assert plan.report.is_valid, plan.report.findings
        assert "arrays_change_layout" in plan.report.findings

        result = import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())

        dataset = open_dataset(result.dataset_path)
        splits = [row["split"] for row in dataset.open_table("records").search().select(["split"]).to_list()]
        assert {split: splits.count(split) for split in splits} == plan.splits
        assert [row[3] for row in _image_rows(dataset)] == ["JPEG"] * plan.totals.records

    def test_ordinary_images_import_as_before(self, tmp_path: Path):
        """A JPEG and an 8-bit PNG give the rows that Pillow reads of them, arrays beside them or not."""
        source = tmp_path / "raw"
        _seed_images(source / "photos", ("a",))
        _seed_images(source / "photos", ("b",), asset=IMAGE_PNG_ASSET_URL)
        _seed_arrays(source / "photos", ("a",))
        spec = _spec({"dataset": {"name": "photos"}})
        dataset, _ = DatasetImporterTestCase(importer=PixanoJsonlImporter(), source=source, spec=spec).run_import(
            tmp_path / "data"
        )

        expected = []
        for asset in (IMAGE_JPG_ASSET_URL, IMAGE_PNG_ASSET_URL):
            with PIL.Image.open(asset) as image:
                expected.append(("photos", image.width, image.height, image.format, asset.read_bytes()))
        assert _image_rows(dataset) == sorted(expected)


_UINT16_DEPTH = {"modality": "depth", "dtype": "uint16"}


def _unprobed(plan) -> str | None:
    """The suggestion of the warning that names the views that analyze left unprobed, if it gives one."""
    finding = plan.report.findings.get("views_not_probed")
    return None if finding is None else finding.suggestion


class TestTheBoundOfTheProbes:
    """The discovery and the first probes share one bound, and waste no probe (IO-18, IO-143, IO-145)."""

    @pytest.mark.parametrize("declared", [True, False], ids=["declared", "inferred"])
    def test_a_source_of_33_cameras_names_only_the_view_that_analyze_did_not_read(
        self, tmp_path: Path, declared: bool
    ):
        """The discovery reads the headers of 32 depth folders: their views are checked on them, at no cost."""
        source = tmp_path / "raw"
        views: dict = {}
        for camera in (f"{index:02}" for index in range(33)):
            _seed_images(source / f"rgb{camera}", ("a",))
            _seed_arrays(source / f"depth{camera}", ("a",), dtype="float32")
            views |= {f"rgb{camera}": "image", f"depth{camera}": {"kind": "image", "pixel_values": _UINT16_DEPTH}}
        payload: dict = {"dataset": {"name": "cameras"}} | ({"schema": {"views": views}} if declared else {})

        plan = analyze(source, _spec(payload))

        # Declared, each depth view refuses float32; inferred, each one warns that it declares nothing.
        code = "pixel_type_mismatch" if declared else "undeclared_value_image"
        assert plan.report.findings[code].count == 32
        assert _unprobed(plan) == (
            "Analyze probed no image of the views 'depth32': it makes at most 32 probes. The import checks their "
            "files."
        )

    def test_the_folder_of_a_view_that_declares_pixel_values_is_judged_before_the_others(self, tmp_path: Path):
        """32 folders of features, which the declared views do not read, take no probe from 'zdepth'."""
        source = tmp_path / "raw"
        _seed_images(source / "photos", ("a",))
        _seed_arrays(source / "zdepth", ("a",), dtype="float32")
        for index in range(32):
            _seed_features(source / f"feat{index:02}", ("a",))
        views = {"photos": "image", "zdepth": {"kind": "image", "pixel_values": _UINT16_DEPTH}}

        plan = analyze(source, _spec({"dataset": {"name": "photos"}, "schema": {"views": views}}))

        finding = plan.report.findings["pixel_type_mismatch"]
        assert finding.suggestion == (
            "'zdepth/a.npy' holds float32 numbers, and its view declares uint16: the import refuses it. Save it as "
            "uint16 numbers, or declare float32."
        )
        assert _unprobed(plan) is None

    def test_the_views_that_declare_pixel_values_are_judged_and_probed_first(self, tmp_path: Path):
        """33 declared views of arrays, of which 'd32' alone declares pixel values: the bound leaves out 'd31'."""
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a",))
        views: dict = {"rgb": "image"}
        for index in range(33):
            _seed_arrays(source / f"d{index:02}", ("a",), dtype="float32")
            views[f"d{index:02}"] = "image"
        views["d32"] = {"kind": "image", "pixel_values": _UINT16_DEPTH}

        plan = analyze(source, _spec({"dataset": {"name": "rgbd"}, "schema": {"views": views}}))

        finding = plan.report.findings["pixel_type_mismatch"]
        assert (finding.count, finding.samples[0].file) == (1, str(source / "d32" / "a.npy"))
        assert plan.report.findings["undeclared_value_image"].count == 31
        assert _unprobed(plan) == (
            "Analyze probed no image of the views 'd31': it makes at most 32 probes. The import checks their files."
        )

    @pytest.mark.parametrize("shape", [(512,), (6, 8, 3)], ids=["vectors", "colors"])
    def test_the_plan_its_schema_and_the_import_see_one_layout_whatever_the_bound(
        self, tmp_path: Path, shape: tuple[int, ...]
    ):
        """Analyze judges the arrays on the default bound, as resolve_info and ingest do (IO-9, IO-15)."""
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a",))
        _seed_arrays(source / "depth", ("a",))
        (source / "features").mkdir()
        np.save(source / "features" / "a.npy", np.zeros(shape, dtype=np.float32))
        spec = _spec({"dataset": {"name": "rgbd"}})

        plan = analyze(source, spec, limits=AnalyzeLimits(max_media_probes=1))

        assert plan.report.is_valid, plan.report.findings
        assert plan.report.findings["arrays_not_images"].samples[0].file == str(source / "features")
        # The discovery read the header of depth/a.npy: its probe costs nothing, and no view is left unprobed.
        assert "undeclared_value_image" in plan.report.findings and _unprobed(plan) is None
        assert set(plan.inferred_schema["views"]) == {"rgb", "depth"}
        assert set(plan.previews[0].record) == {"split", "record", "rgb", "depth"}
        result = import_dataset(source, tmp_path / "data", spec, plan=plan, importer=PixanoJsonlImporter())
        assert sorted(row[0] for row in _image_rows(open_dataset(result.dataset_path))) == ["depth", "rgb"]

    def test_the_discovery_reads_count_among_the_probes_of_the_analysis(self, tmp_path: Path):
        probes = MediaProbes(limit=2)
        discovery = probes.for_discovery()
        source = tmp_path / "raw"
        _seed_arrays(source, ("a", "b", "c"))

        for name in ("a", "b", "c"):
            discovery.header(source / f"{name}.npy")
        discovery.header(source / "a.npy")  # read once

        assert (discovery.limit, discovery.spent, discovery.exhausted) == (32, 3, False)
        assert (probes.spent, probes.exhausted) == (3, True)
        assert probes.has_read(source / "c.npy") and not probes.has_read(source / "d.npy")


# Four flat quadrants of 100, 200, 300 and 500, 40 × 60 pixels, whose grays a JPEG keeps.
_QUADRANTS = (100, 200, 300, 500)


def _seed_quadrants(path: Path, dtype: str = "uint16") -> Path:
    pixels = np.empty((40, 60), dtype=dtype)
    pixels[:20, :30], pixels[:20, 30:], pixels[20:, :30], pixels[20:, 30:] = _QUADRANTS
    path.parent.mkdir(parents=True, exist_ok=True)
    np.save(path, pixels)
    return path


def _thumbnail_grays(url: str) -> list[int]:
    """The gray of the center of each quadrant of a plan thumbnail."""
    assert url.startswith("data:image/jpeg;base64,")
    image = PIL.Image.open(BytesIO(base64.b64decode(url.split(",", 1)[1])))
    assert image.size == (60, 40)
    grays = np.asarray(image.convert("L")).astype(int)
    return [int(grays[y, x]) for y, x in ((10, 15), (10, 45), (30, 15), (30, 45))]


class TestPlanThumbnailsOfValueImages:
    """The plan's thumbnail of a value image is painted in gray on the range of its view (DATA-61, DATA-63)."""

    DEPTH = {"modality": "depth", "dtype": "uint16", "default_display_range": [0, 400]}

    def _spec(self, mode: str = "create", pixel_values: dict | None = DEPTH, workspace: str = "image") -> ImportSpec:
        depth: dict = {"kind": "image"}
        if pixel_values is not None:
            depth["pixel_values"] = pixel_values
        return _spec(
            {
                "dataset": {"name": "rgbd", "workspace": workspace},
                "mode": mode,
                "schema": {"views": {"rgb": {"kind": "image"}, "depth": depth}},
            }
        )

    def _source(self, root: Path, stems: tuple[str, ...] = ("a",)) -> Path:
        _seed_images(root / "rgb", stems)
        for stem in stems:
            _seed_quadrants(root / "depth" / f"{stem}.npy")
        return root

    def test_on_the_display_range_that_its_view_declares(self, tmp_path: Path):
        plan = analyze(self._source(tmp_path / "raw"), self._spec())

        assert plan.report.is_valid, plan.report.findings
        # 100, 200, 300 and 500 on 0 to 400.
        assert _thumbnail_grays(plan.previews[0].thumbnails["depth"]) == pytest.approx([64, 128, 191, 255], abs=2)

    def test_on_its_automatic_range_in_a_view_that_declares_none(self, tmp_path: Path):
        plan = analyze(self._source(tmp_path / "raw"), _spec({"dataset": {"name": "rgbd"}}))

        # 100 to 500.
        assert _thumbnail_grays(plan.previews[0].thumbnails["depth"]) == pytest.approx([0, 64, 128, 255], abs=2)

    def test_a_file_of_another_type_on_its_automatic_range(self, tmp_path: Path):
        source = tmp_path / "raw"
        _seed_images(source / "rgb", ("a",))
        _seed_quadrants(source / "depth" / "a.npy", "float32")

        plan = analyze(source, self._spec())

        assert "pixel_type_mismatch" in plan.report.findings  # the import refuses it (IO-145)
        assert _thumbnail_grays(plan.previews[0].thumbnails["depth"]) == pytest.approx([0, 64, 128, 255], abs=2)

    def test_an_add_import_that_declares_none_paints_on_the_datasets(self, tmp_path: Path):
        import_dataset(self._source(tmp_path / "first"), tmp_path / "data", self._spec())

        plan = analyze(
            self._source(tmp_path / "second", ("b",)),
            self._spec("add", None),
            catalogue=catalogue_of(tmp_path / "data" / "library"),
        )

        assert plan.report.is_valid, plan.report.findings
        assert _thumbnail_grays(plan.previews[0].thumbnails["depth"]) == pytest.approx([64, 128, 191, 255], abs=2)

    def test_the_first_frame_of_a_folder_of_frames(self, tmp_path: Path):
        source = tmp_path / "vids"
        _seed_frames(source / "rgb" / "clip_a", ("f0.jpg", "f1.jpg"))
        for name in ("f0", "f1"):
            _seed_quadrants(source / "depth" / "clip_a" / f"{name}.npy")
        spec = _spec(
            {
                "dataset": {"name": "clips", "workspace": "video"},
                "options": {"frames": "folders"},
                "schema": {
                    "views": {
                        "rgb": {"kind": "sequence_frames"},
                        "depth": {"kind": "sequence_frames", "pixel_values": self.DEPTH},
                    }
                },
            }
        )

        plan = analyze(source, spec)

        assert plan.report.is_valid, plan.report.findings
        assert _thumbnail_grays(plan.previews[0].thumbnails["depth"]) == pytest.approx([64, 128, 191, 255], abs=2)

    def test_an_ordinary_image_keeps_its_thumbnail(self, tmp_path: Path):
        source = self._source(tmp_path / "raw")  # rgb/a.jpg
        _seed_images(source / "rgb", ("b",), asset=IMAGE_PNG_ASSET_URL)
        _seed_quadrants(source / "depth" / "b.npy")

        plan = analyze(source, self._spec())

        thumbnails = {preview.record["record"]: preview.thumbnails["rgb"] for preview in plan.previews}
        assert thumbnails == {
            "a": plan_thumbnail(source / "rgb" / "a.jpg"),
            "b": plan_thumbnail(source / "rgb" / "b.png"),
        }
