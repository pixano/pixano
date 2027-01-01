# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import json
import shutil
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import PIL.Image
import pytest

from pixano.datasets.io import FORMATS, ImportSpec, SourceRef, analyze, ffmpeg_available, ffprobe_available
from pixano.datasets.io.errors import MetadataError
from pixano.datasets.io.formats.pixano_jsonl import PixanoJsonlImporter, media_only
from pixano.datasets.io.formats.pixano_jsonl.media_only import discover_layout, is_media_only_source
from pixano.datasets.io.media import probe_video
from pixano.datasets.io.plan import AnalyzeLimits, PreflightReport
from pixano.datasets.io.testing import DatasetImporterTestCase, import_dataset, open_dataset
from pixano.schemas import BBox, Entity
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL, IMAGE_PNG_ASSET_URL, VIDEO_MP4_ASSET_URL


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

    @pytest.mark.parametrize(
        ("spec", "files", "left_out"),
        [
            ({"views": {"image": "image"}}, ["a.jpg", "b.jpg"], {}),
            ({"views": {"image": "image"}}, ["cats/a.jpg", "dogs/deep/b.jpg"], {}),
            ({"views": {"image": "image"}}, ["cats/a.jpg", "cats/clips/b.mp4"], {"files_of_no_view": 1}),
            ({"views": {"image": "image"}}, ["image/a.jpg", "README.md", "clip.mp4"], {"files_of_no_view": 2}),
            ({"views": {"image": "image"}}, ["image/a.jpg", "dogs/b.jpg", "c.jpg"], {"files_outside_splits": 1}),
            ({"views": {"image": "image"}}, ["image/a.jpg", "c.jpg"], {"files_outside_views": 1}),
            ({"views": {"image": "image"}}, ["image/a.jpg", "clips/b.mp4"], {"files_of_no_view": 1}),
            ({"views": {"image": "image"}}, ["cats/a.jpg", "b.jpg"], {"files_outside_splits": 1}),
            ({"views": {"image": "image"}}, ["cats/a.jpg", "default/b.jpg"], {}),
            (
                {"views": {"left": "image", "right": "image"}},
                ["train/left/a.jpg", "train/right/a.jpg", "train/top/a.jpg", "train/b.jpg"],
                {"files_outside_views": 2},
            ),
            (None, ["left/a.jpg", "right/a.jpg"], {}),
        ],
        ids=lambda value: "+".join(value) if isinstance(value, list) else None,
    )
    def test_each_file_gives_a_record_or_is_counted(
        self, tmp_path: Path, spec: dict | None, files: list[str], left_out: dict[str, int]
    ) -> None:
        """IO-152."""
        for file in files:
            (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(IMAGE_JPG_ASSET_URL, tmp_path / file)

        plan = analyze(tmp_path, _spec({"schema": spec} if spec else {}))

        assert plan.report.is_valid, plan.report.findings
        findings = {finding.code: finding.count for finding in plan.report.warnings}
        assert {code: count for code, count in findings.items() if code.startswith("files_")} == left_out

    def test_a_folder_beside_the_one_of_the_only_view_is_a_split(self, tmp_path: Path) -> None:
        """IO-152: nothing beside the folder of the view changes how it is read, nor the ids of its records."""
        _seed_images(tmp_path / "image", ("a", "b"))
        alone = discover_layout(tmp_path, {"image": "image"}, PreflightReport())
        _seed_images(tmp_path / "cats" / "image", ("a",))
        _seed_images(tmp_path / "dogs" / "deep", ("a",))
        (tmp_path / "default").mkdir()
        shutil.copy(VIDEO_MP4_ASSET_URL, tmp_path / "default" / "clip.mp4")  # no file that the view takes
        report = PreflightReport()

        layout = discover_layout(tmp_path, {"image": "image"}, report)

        assert report.is_valid
        assert {code: finding.count for code, finding in report.findings.items()} == {"subdirs_treated_as_splits": 2}
        assert [(split.name, len(split.records)) for split in layout.splits] == [
            ("cats", 1),
            ("default", 2),
            ("dogs", 1),
        ]
        assert layout.splits[1] == alone.splits[0]

    def test_an_interrupted_import_of_such_folders_resumes(self, tmp_path: Path) -> None:
        for folder in ("image", "cats", "dogs"):
            _seed_images(tmp_path / folder, ("a", "b"))
        source, spec = SourceRef.from_string(str(tmp_path)), _spec({"schema": {"views": {"image": "image"}}})
        importer = PixanoJsonlImporter()
        plan = importer.analyze(source, spec, AnalyzeLimits())
        records = [bundle.tables["records"][0].id for bundle in importer.iter_batches(source, spec, plan)]
        assert len(set(records)) == 6

        for done, bundle in enumerate(importer.iter_batches(source, spec, plan), start=1):
            resumed = importer.iter_batches(source, spec, plan, bundle.cursor)
            assert [other.tables["records"][0].id for other in resumed] == records[done:]

    def test_the_frames_of_a_folder_are_not_said_to_be_left_out(self, tmp_path: Path) -> None:
        _seed_frames(tmp_path / "clip1", ("0.jpg", "1.jpg"))

        plan = analyze(tmp_path, _spec({"options": {"frames": "folders"}}))

        assert (plan.totals.records, plan.report.findings) == (1, {})

    @pytest.mark.parametrize(
        ("views", "files", "code", "count"),
        [
            ({"image": "image"}, ["a.jpg", "clip.mp4", "notes.txt"], "mixed_media_kinds", 2),
            ({"image": "image"}, ["cats/a.jpg", "cats/clip.mp4", "dogs/b.jpg"], "mixed_media_kinds", 1),
            ({"image": "image", "text": "text"}, ["image/a.jpg", "image/b.txt", "text/a.txt"], "mixed_media_kinds", 1),
            ({"image": "image"}, ["image/a.jpg", "train/b.jpg"], "ambiguous_media_layout", 1),
            ({"image": "image"}, ["image/a.jpg", "default/b.jpg", "dogs/c.jpg"], "ambiguous_media_layout", 1),
            ({"image": "image"}, ["image/a.jpg", "train/image/b.jpg"], "ambiguous_media_layout", 1),
            (
                {"left": "image", "right": "image"},
                ["left/a.jpg", "right/a.jpg", "val/left/b.jpg"],
                "ambiguous_media_layout",
                1,
            ),
        ],
        ids=lambda value: "+".join(value) if isinstance(value, (list, dict)) else None,
    )
    def test_a_declared_view_makes_no_guess_of_an_ambiguous_folder(
        self, tmp_path: Path, views: dict[str, str], files: list[str], code: str, count: int
    ) -> None:
        """IO-37: an error, as when the views are inferred."""
        for file in files:
            (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
            if file.endswith(".txt"):
                (tmp_path / file).write_text("text")
            else:
                shutil.copy(VIDEO_MP4_ASSET_URL if file.endswith(".mp4") else IMAGE_JPG_ASSET_URL, tmp_path / file)

        plan = analyze(tmp_path, _spec({"schema": {"views": views}}))

        assert not plan.report.is_valid
        assert {error.code: error.count for error in plan.report.errors} == {code: count}

    @pytest.mark.parametrize(
        "views", [{"image": "image"}, {"photo": "image"}, None], ids=["image", "photo", "inferred"]
    )
    @pytest.mark.parametrize(
        ("files", "read"),
        [
            (["image/.cache/x.jpg", "train/a.jpg"], ["train/a.jpg"]),
            (["image/a.jpg", "train/.cache/x.jpg"], ["image/a.jpg"]),
            (["image/._a.jpg", "dogs/a.jpg"], ["dogs/a.jpg"]),
            (["image/a.jpg", "image/._a.jpg", "image/.cache/a.jpg"], ["image/a.jpg"]),
            (["image/b.jpg", "image/.t/a.jpg", "image/.t/a.png"], ["image/b.jpg"]),
            (["train/a.jpg", "train/.thumbs/a.jpg", ".hidden.jpg"], ["train/a.jpg"]),
            (["a.jpg", "._a.jpg", ".cache/x.mp4"], ["a.jpg"]),
            (["image/a.jpg", ".b.jpg"], ["image/a.jpg"]),
        ],
        ids=lambda files: files[0],
    )
    def test_a_hidden_file_decides_nothing_and_is_counted(
        self, tmp_path: Path, views: dict[str, str] | None, files: list[str], read: list[str]
    ) -> None:
        for file in files:
            _seed_frames((tmp_path / "source" / file).parent, (Path(file).name,))
        spec = _spec({} if views is None else {"schema": {"views": views}})

        plan = analyze(tmp_path / "source", spec)
        layout = discover_layout(tmp_path / "source", views, PreflightReport())

        assert plan.report.is_valid
        assert plan.report.findings["hidden_files"].count == len(files) - len(read)
        found = [path for split in layout.splits for group in split.records for path in group.files.values()]
        assert [path.relative_to(tmp_path / "source").as_posix() for path in found] == read
        assert plan.totals.records == len(read)
        (tmp_path / "data" / "library").mkdir(parents=True)
        result = import_dataset(tmp_path / "source", tmp_path / "data", spec, plan=plan)
        assert result.table_counts["images"] == len(read)

    def test_two_folders_of_one_name_are_one_view_when_one_holds_hidden_files_alone(self, tmp_path: Path) -> None:
        """The import reads the views that the plan inferred as if they were declared: both must agree."""
        for file in ("Left Cam/._a.jpg", "left_cam/a.jpg", "right/a.jpg"):
            _seed_frames((tmp_path / "source" / file).parent, (Path(file).name,))
        (tmp_path / "data" / "library").mkdir(parents=True)

        plan = analyze(tmp_path / "source", _spec({}))
        result = import_dataset(tmp_path / "source", tmp_path / "data", _spec({}), plan=plan)

        assert (plan.report.is_valid, result.table_counts) == (True, {"records": 1, "images": 2})

    @pytest.mark.parametrize(
        ("files", "views"),
        [
            pytest.param(
                {
                    "train/.cache/thumbnail.jpg": "tii5qtpC-vIoqKTRfPF9Tjsmscex7j",
                    "train/cats/a.jpg": "tii5qtpC-6mMYnuaknogcSbMEiGORf1",
                    "train/dogs/a.jpg": "tii5qtpC-3c8pZgBJSZTsA4FNUnkAxy",
                    "val/b.jpg": "tii5qtpC-3ATNHRW6rkdJKwcSwNkqKM",
                },
                {"image": "image"},
                id="beside a split with metadata",
            ),
            pytest.param(
                {
                    "train/.cache/thumbnail.jpg": "tii5qtpC-vIoqKTRfPF9Tjsmscex7j",
                    "train/a.jpg": "tii5qtpC-6mMYnuaknogcSbMEiGORf1",
                    "train/b.jpg": "tii5qtpC-4gkF27ujRIfh4F9nLQDr6H",
                },
                {"image": "image"},
                id="splits",
            ),
            pytest.param(
                {
                    "image/.t.jpg": "tii5qtpC-1fdp79WCoOJz7Z6Fa1lp1W",
                    "image/a.jpg": "tii5qtpC-5qzUNEVQevsITdtTqPilqN",
                    "image/b.jpg": "tii5qtpC-2S0k6ZmZPJiYVIihvsJRcH",
                },
                None,
                id="one view",
            ),
            pytest.param(
                {
                    "cats/.cache/thumbnail.jpg": "tii5qtpC-1AiTLusKBmPqAxJXINljUL",
                    "cats/a.jpg": "tii5qtpC-5qzUNEVQevsITdtTqPilqN",
                    "dogs/a.jpg": "tii5qtpC-5qzUNEVQevsITdtTqPilqN",
                    "dogs/b.jpg": "tii5qtpC-2S0k6ZmZPJiYVIihvsJRcH",
                },
                None,
                id="several views",
            ),
        ],
    )
    def test_the_ids_are_those_of_an_import_that_read_hidden_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, files: dict[str, str], views: dict[str, str] | None
    ) -> None:
        """Repeated after an upgrade, an import adds no record and gives no annotation another image (IO-35, IO-54).

        The ids are those that commit 59bd5fd9, which read the hidden files, gives to these sources.
        """
        source = tmp_path / "source"
        for width, file in enumerate(files, start=100):  # the width of an image tells its file
            (source / file).parent.mkdir(parents=True, exist_ok=True)
            PIL.Image.new("RGB", (width, 50)).save(source / file)
        if "val/b.jpg" in files:
            (source / "val" / "metadata.jsonl").write_text(json.dumps({"views": {"image": "b.jpg"}}))
        payload: dict = {"dataset": {"name": "pets", "workspace": "image"}, "ids": {"namespace": "pets"}}
        payload["schema"] = {"annotations": ["bbox"], **({"views": views} if views else {})}
        (tmp_path / "data" / "library").mkdir(parents=True)

        with monkeypatch.context() as before:
            before.setattr(media_only, "_is_hidden", lambda relative: False)
            result = import_dataset(source, tmp_path / "data", _spec(payload))
        dataset = open_dataset(result.dataset_path)
        images = {image.width: image for image in dataset.get_data("images")}
        assert {file: images[width].record_id for width, file in enumerate(files, start=100)} == files
        annotated = images[101]
        at = {"record_id": annotated.record_id, "view_id": annotated.id}
        dataset.add_data("entities", [Entity(id="cat", record_id=annotated.record_id)])
        box = BBox(id="box", entity_id="cat", coords=[0.1, 0.1, 0.2, 0.2], format="xywh", is_normalized=True, **at)
        dataset.add_data("bboxes", [box])

        visible = {record_id for file, record_id in files.items() if "/." not in file}
        assert analyze(source, _spec(payload)).totals.records == len(visible)
        import_dataset(source, tmp_path / "data", _spec({**payload, "mode": "add"}))

        dataset = open_dataset(result.dataset_path)
        assert {record.id for record in dataset.get_data("records")} == set(files.values())
        assert {image.id: image.width for image in dataset.get_data("images")} == {
            image.id: width for width, image in images.items()
        }
        (kept,) = dataset.get_data("bboxes")
        assert (kept.record_id, kept.view_id) == (annotated.record_id, annotated.id)

    def test_a_split_without_metadata_leaves_its_hidden_files_out(self, tmp_path: Path) -> None:
        """Beside a split that has some, in a source that is not media-only."""
        _seed_frames(tmp_path / "cats", ("a.jpg", "._a.jpg"))
        (tmp_path / "birds").mkdir()
        (tmp_path / "birds" / "metadata.jsonl").write_text("")

        plan = analyze(tmp_path, _spec({"schema": {"views": {"image": "image"}}}))

        assert plan.splits == {"birds": 0, "cats": 1}
        assert plan.report.findings["hidden_files"].count == 1

    def test_a_source_of_hidden_files_alone_holds_nothing(self, tmp_path: Path) -> None:
        _seed_frames(tmp_path / "image" / ".cache", ("x.jpg",))

        plan = analyze(tmp_path, _spec({"schema": {"views": {"image": "image"}}}))

        assert (plan.report.is_valid, plan.totals.records) == (False, 0)

    def test_an_empty_split_folder_beside_the_view_is_no_split(self, tmp_path: Path) -> None:
        (tmp_path / "image").mkdir()
        (tmp_path / "train" / ".cache").mkdir(parents=True)
        shutil.copy(IMAGE_JPG_ASSET_URL, tmp_path / "train" / ".cache" / "x.jpg")
        shutil.copy(IMAGE_JPG_ASSET_URL, tmp_path / "image" / "a.jpg")

        plan = analyze(tmp_path, _spec({"schema": {"views": {"image": "image"}}}))

        assert (plan.report.is_valid, plan.totals.records) == (True, 1)

    @pytest.mark.parametrize("described", [False, True], ids=["no metadata", "metadata in another split"])
    @pytest.mark.parametrize(
        "files",
        [["cats/a.jpg", "dogs/a.jpg"], ["train/image/a.jpg", "val/image/a.jpg"], ["cats#1/a.jpg", "cats#2/a b.jpg"]],
    )
    def test_a_uri_holds_the_path_of_the_file_in_its_source(
        self, tmp_path: Path, files: list[str], described: bool
    ) -> None:
        """Two splits can hold files of one name (IO-23)."""
        if described:
            (tmp_path / "source" / "birds").mkdir(parents=True)
            (tmp_path / "source" / "birds" / "metadata.jsonl").write_text("")
        for file in files:
            (tmp_path / "source" / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(IMAGE_JPG_ASSET_URL, tmp_path / "source" / file)
        (tmp_path / "data" / "library").mkdir(parents=True)
        media = {"mode": "uri", "uri_prefix": "https://media.example.com/pets/"}

        result = import_dataset(
            tmp_path / "source", tmp_path / "data", _spec({"schema": {"views": {"image": "image"}}, "media": media})
        )

        images = open_dataset(result.dataset_path).get_data("images")
        paths = [urlsplit(image.uri).path for image in images]
        assert sorted(unquote(path) for path in paths) == [f"/pets/{file}" for file in files]

    def test_a_folder_of_frames_beside_the_view_is_counted(self, tmp_path: Path) -> None:
        """IO-152."""
        _seed_frames(tmp_path / "video" / "clip1", ("0.jpg", "1.jpg"))
        _seed_frames(tmp_path / "dogs" / "clip2", ("0.jpg", "1.jpg", "2.jpg"))

        plan = analyze(
            tmp_path, _spec({"options": {"frames": "folders"}, "schema": {"views": {"video": "sequence_frames"}}})
        )

        assert plan.report.is_valid, plan.report.findings
        assert plan.totals.records == 1
        assert plan.report.findings["files_outside_views"].count == 3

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
        for folder in ("day1", "day2", "train"):
            _seed_images(tmp_path / folder, ("a",))
        report = PreflightReport()
        layout = discover_layout(tmp_path, {"image": "image"}, report)
        finding = report.findings["subdirs_treated_as_splits"]
        assert (finding.severity, finding.count) == ("warning", 2)  # `train` is a name of split
        assert report.is_valid  # a warning, not an error: the layout still imports
        assert {split.name for split in layout.splits} == {"day1", "day2", "train"}
        assert layout.total_records == 3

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
    def test_the_size_estimate_reads_no_video_past_the_limit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """IO-18: it takes the videos that the analysis probed for a sample of them all."""
        source = tmp_path / "vids"
        for split in ("train", "val", "test"):
            (source / split).mkdir(parents=True)
            shutil.copy(VIDEO_MP4_ASSET_URL, source / split / f"{split}.mp4")
        probed: list[Path] = []

        def probe(path: Path) -> Any:
            probed.append(path)
            return probe_video(path)

        monkeypatch.setattr("pixano.datasets.io.formats.pixano_jsonl.importer.probe_video", probe)
        estimates = {}
        for most in (0, 1, 32):
            probed.clear()
            plan = analyze(source, _spec({"dataset": {"name": "vids"}}), AnalyzeLimits(max_media_probes=most))
            assert plan.report.is_valid and len(probed) == min(most, 3)
            estimates[most] = plan.media_size_estimate_bytes

        assert estimates[0] is None and estimates[1] == estimates[32] > 0
        capped = analyze(source, _spec({"dataset": {"name": "vids"}, "options": {"max_frames_per_video": 4}}))
        assert 0 < capped.media_size_estimate_bytes < estimates[32]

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
