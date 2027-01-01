# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""An `add` import that declares no schema reads its source with that of its dataset (IO-151)."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterator

import pyarrow as pa
import pytest
from lancedb.query import LanceEmptyQueryBuilder
from PIL import Image as PILImage
from pydantic import create_model

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.creation import create_dataset_of_images
from pixano.datasets.dataset_info import LAYOUT_VERSION
from pixano.datasets.entity_attributes import EntityAttribute
from pixano.datasets.io import (
    AnalyzeLimits,
    BatchBundle,
    ImportPlan,
    ImportSpec,
    PlanMismatchError,
    SourceRef,
    SpecValidationError,
    analyze,
    engine,
)
from pixano.datasets.io.errors import PixanoDataError
from pixano.datasets.io.formats.pixano_jsonl.importer import PixanoJsonlImporter
from pixano.datasets.io.ids import stable_id
from pixano.datasets.io.testing import import_dataset, import_engine
from pixano.datasets.utils.errors import DatasetSpecVersionError
from pixano.db import Catalogue
from pixano.features import NDArrayFloat
from pixano.schemas import CompressedRLE, Entity, Image, Record, SequenceFrame
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL, VIDEO_MP4_ASSET_URL
from tests.datasets.io._toy_importer import ToyImporter
from tests.fixtures.datasets.older import give_layout_version
from tests.fixtures.deployment import catalogue_of


COCO_DATASET = Path(__file__).parents[2] / "assets" / "coco_dataset"


@pytest.fixture
def catalogue(tmp_path: Path) -> Catalogue:
    (tmp_path / "data" / "library").mkdir(parents=True)
    return catalogue_of(tmp_path / "data")


def _folder(root: Path, *files: str) -> Path:
    for file in files:
        path = root / file
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix == ".jpg":
            shutil.copy(IMAGE_JPG_ASSET_URL, path)
        elif path.suffix == ".mp4":
            shutil.copy(VIDEO_MP4_ASSET_URL, path)
        else:
            path.write_text("text")
    return root


def _pictures(root: Path, **widths: int) -> Path:
    """Images that their widths tell apart, each at its name, where `__` stands for a folder and `_1` for `-1`."""
    for name, width in widths.items():
        path = root / f"{name.replace('__', '/').replace('_1', '-1')}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        PILImage.new("RGB", (width, 8)).save(path)
    return root


def _widths(dataset: Dataset) -> dict[str, int]:
    """The width of the image of each view, by the id of its row: people annotate the row."""
    return {image.id: image.width for image in dataset.get_data("images", limit=None)}


def _frames_or_images(dataset: Dataset) -> dict[str, int]:
    tables = [table for table in ("images", "sequence_frames") if table in dataset.info.tables]
    return {row.id: row.width for table in tables for row in dataset.get_data(table, limit=None)}


def _dataset_with_views(catalogue: Catalogue, tmp_path: Path, *views: str) -> None:
    first = _pictures(tmp_path / "first", **{f"{view}__first": 8 for view in views})
    _import(catalogue, first, _spec("create", schema={"views": dict.fromkeys(views, "image")}))


def _spec(mode: str = "add", **fields: Any) -> ImportSpec:
    return ImportSpec.model_validate({"dataset": {"name": "pets"}, "mode": mode, **fields})


def _analyze(catalogue: Catalogue, source: Path, spec: ImportSpec | None = None) -> ImportPlan:
    return analyze(source, spec or _spec(), catalogue=catalogue)


@pytest.fixture
def media_read(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """How many media the last analysis compared with the dataset, and how many its importer could still probe.

    And how many it took from the dataset to compare them.
    """
    read = {"compared": 0, "fetched": 0, "left": 0}
    comparison_with, analyze_with = PixanoJsonlImporter.comparison_with, PixanoJsonlImporter.analyze
    to_batches = LanceEmptyQueryBuilder.to_batches

    def fetch(self: LanceEmptyQueryBuilder, *args: Any, **options: Any) -> pa.RecordBatchReader:
        rows = to_batches(self, *args, **options)

        def count() -> Iterator[pa.RecordBatch]:
            for batch in rows:
                read["fetched"] += batch.num_rows if "raw_bytes" in batch.schema.names else 0
                yield batch

        return pa.RecordBatchReader.from_batches(rows.schema, count())

    def compare(self: PixanoJsonlImporter, *args: Any) -> Any:
        is_stored = comparison_with(self, *args)

        def count(row: dict[str, Any]) -> bool:
            read["compared"] += 1
            return is_stored(row)

        return count

    def probe(self: PixanoJsonlImporter, source: SourceRef, spec: ImportSpec, limits: AnalyzeLimits) -> ImportPlan:
        read["left"] = limits.max_media_probes
        return analyze_with(self, source, spec, limits)

    monkeypatch.setattr(LanceEmptyQueryBuilder, "to_batches", fetch)
    monkeypatch.setattr(PixanoJsonlImporter, "comparison_with", compare)
    monkeypatch.setattr(PixanoJsonlImporter, "analyze", probe)
    return read


def _analyze_reading(catalogue: Catalogue, source: Path, probes: int) -> ImportPlan:
    """A plan that reads so many media at most, half of them to compare them with the dataset."""
    limits = AnalyzeLimits(max_media_probes=probes, max_previews=0)
    return analyze(source, _spec(), limits, catalogue=catalogue)


def _views_before(reason: str) -> list[str]:
    """The views with which a refusal says that the source was read. Empty for another refusal."""
    said = re.search(r" already, read with other views: (.*?)\. ", reason)
    return said[1].split(", ") if said else []


def _import(catalogue: Catalogue, source: Path, spec: ImportSpec | None = None, **options: Any) -> Dataset:
    import_dataset(source, catalogue.library_dir.parent, spec or _spec(), **options)
    return catalogue.open(catalogue.resolve("pets"))


def _images(dataset: Dataset) -> dict[str, tuple[str, str]]:
    """The view and the split of the image of each record, by the ID of the record."""
    splits = {record.id: record.split for record in dataset.get_data("records", limit=None)}
    images = dataset.get_data("images", limit=None)
    assert len(images) == len(splits)
    return {image.record_id: (image.logical_name, splits[image.record_id]) for image in images}


def _stop_after_an_image(catalogue: Catalogue, source: Path) -> dict[str, Any]:
    """Interrupt the import `stopped` once its first image is written; return its cursor."""
    cursors: list[dict[str, Any]] = []

    def stop(cursor: Any, counts: Any) -> None:
        cursors.append(dict(cursor))
        raise RuntimeError("interrupted")

    interrupted = import_engine(catalogue.library_dir.parent, checkpoint=stop, flush_rows=1)
    with pytest.raises(RuntimeError, match="interrupted"):
        _import(catalogue, source, engine=interrupted, job_id="stopped")
    return cursors[0]


def _clip(root: Path, *tracks: dict[str, Any]) -> Path:
    """A video of one frame, whose file of boxes holds these tracks."""
    source = _folder(root, "train/frames/0.jpg")
    header = {"$pixano": "jsonl/2", "defaults": {"bbox": {"format": "xywh", "is_normalized": True}}}
    line = {
        "views": {"clip": {"frames": [{"uri": "frames/0.jpg"}]}},
        "annotation_files": [{"kind": "bbox", "view": "clip", "pattern": "boxes/*.json", "encoding": "track_json"}],
    }
    (source / "train" / "metadata.jsonl").write_text(f"{json.dumps(header)}\n{json.dumps(line)}\n")
    (source / "train" / "boxes").mkdir()
    objects = [{"bbox": [0.1, 0.1, 0.2, 0.2], **track} for track in tracks]
    (source / "train" / "boxes" / "0.json").write_text(json.dumps({"objects": objects}))
    return source


class TestAnEmptyDatasetOfImages:
    @pytest.fixture
    def catalogue(self, catalogue: Catalogue) -> Catalogue:
        category = EntityAttribute(name="category", type="str")
        create_dataset_of_images(catalogue, "pets", attributes=[category])
        return catalogue

    @pytest.mark.parametrize(
        ("files", "splits"),
        [
            (["a.jpg", "b.jpg"], {"default"}),
            (["cats/a.jpg", "dogs/a.jpg"], {"cats", "dogs"}),
            (["train/a.jpg", "val/a.jpg"], {"train", "val"}),
            (["photos/a.jpg", "photos/b.jpg"], {"photos"}),
            (["image/a.jpg", "image/b.jpg"], {"default"}),
        ],
        ids=["flat", "folders", "splits", "one folder", "the folder of the view"],
    )
    def test_the_images_of_any_folder_land_in_its_view(
        self, catalogue: Catalogue, tmp_path: Path, files: list[str], splits: set[str]
    ) -> None:
        source = _folder(tmp_path / "source", *files)

        plan = _analyze(catalogue, source)
        assert plan.report.is_valid
        assert (plan.totals.records, set(plan.splits)) == (2, splits)
        dataset = _import(catalogue, source, plan=plan)

        images = _images(dataset)
        assert len(images) == 2
        assert {view for view, _ in images.values()} == {"image"}
        assert {split for _, split in images.values()} == splits
        assert set(dataset.info.views) == {"image"}

    def test_the_plan_shows_the_schema_of_the_dataset(self, catalogue: Catalogue, tmp_path: Path) -> None:
        plan = _analyze(catalogue, _folder(tmp_path / "source", "cats/a.jpg", "dogs/b.jpg"))

        schema = plan.inferred_schema
        assert schema is not None
        assert schema["workspace"] == "image"
        assert set(schema["views"]) == {"image"}
        assert set(schema["entity"]["fields"]) == {"category"}
        assert {"bbox", "mask", "multi_path", "keypoint", "classification"} <= set(schema)

    def test_the_objects_of_a_source_take_any_kind_and_the_attributes_of_the_dataset(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """No one declares a kind: neither the person who made the dataset nor the source."""
        source = _folder(tmp_path / "source", "train/a.jpg")
        box = {"kind": "bbox", "coords": [0.1, 0.1, 0.2, 0.2], "format": "xywh", "is_normalized": True}
        pet = {"kind": "classification", "labels": ["pet"], "confidences": [1.0]}
        entities = [{"attrs": {"category": "cat"}, "annotations": [box]}, {"annotations": [pet]}]
        line = {"views": {"image": "a.jpg"}, "entities": entities}
        (source / "train" / "metadata.jsonl").write_text(json.dumps(line) + "\n")

        plan = _analyze(catalogue, source)
        assert plan.report.is_valid, plan.report.findings
        dataset = _import(catalogue, source, plan=plan)

        assert {entity.category for entity in dataset.get_data("entities", limit=None)} == {"cat", None}
        assert dataset.open_table("bboxes").count_rows() == 1
        assert dataset.open_table("classifications").count_rows() == 1

    def test_an_attribute_that_the_dataset_does_not_have_is_refused(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        source = _folder(tmp_path / "source", "train/a.jpg")
        line = {"views": {"image": "a.jpg"}, "entities": [{"attrs": {"colour": "red"}}]}
        (source / "train" / "metadata.jsonl").write_text(json.dumps(line) + "\n")

        assert [finding.code for finding in _analyze(catalogue, source).report.errors] == ["unknown_entity_attr"]

    def test_the_files_that_give_no_record_are_counted(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """Read by its folders alone, such a source was refused, or brought more views: nothing hid them."""
        source = _folder(tmp_path / "source", "image/a.jpg", "c.jpg", "clip.mp4", "README.md")

        plan = _analyze(catalogue, source)

        assert plan.report.is_valid
        assert plan.totals.records == 1
        counted = {code: finding.count for code, finding in plan.report.findings.items()}
        assert counted == {"files_outside_views": 1, "files_of_no_view": 2}

    def test_a_folder_without_any_media_is_still_an_error(self, catalogue: Catalogue, tmp_path: Path) -> None:
        (tmp_path / "source").mkdir()

        plan = _analyze(catalogue, tmp_path / "source", _spec(format="pixano_jsonl"))

        assert not plan.report.is_valid
        assert "empty_source" in plan.report.findings

    def test_the_schema_that_a_spec_declares_wins(self, catalogue: Catalogue, tmp_path: Path) -> None:
        source = _folder(tmp_path / "source", "left/a.jpg", "right/a.jpg")
        views = {name: {"kind": "image"} for name in ("left", "right")}

        plan = _analyze(catalogue, source, _spec(schema={"views": views}))

        assert plan.inferred_schema is not None
        assert set(plan.inferred_schema["views"]) == {"left", "right"}

    @pytest.mark.parametrize("fields", [{"schema": {}}, {"dataset": {"name": "pets", "workspace": "video"}}])
    def test_an_empty_schema_or_a_workspace_alone_declares_none(
        self, catalogue: Catalogue, tmp_path: Path, fields: dict[str, Any]
    ) -> None:
        plan = _analyze(catalogue, _folder(tmp_path / "source", "cats/a.jpg", "dogs/b.jpg"), _spec(**fields))

        assert plan.inferred_schema is not None
        assert (plan.inferred_schema["workspace"], set(plan.inferred_schema["views"])) == ("image", {"image"})

    def test_the_import_keeps_the_fingerprint_of_its_own_spec(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """What tells whether the settings changed, for a plan as for a resume, are those that a person gave."""
        source = _folder(tmp_path / "source", "a.jpg")
        plan = _analyze(catalogue, source)
        assert plan.spec_fingerprint == _spec().fingerprint()

        dataset = _import(catalogue, source, plan=plan, job_id="job1")

        record = catalogue.find_import(dataset.incarnation, "job1")
        assert record is not None
        assert record.spec_fingerprint == _spec().fingerprint()


class TestTheDatasetOfThePlan:
    """The plan of an `add` import carries the ID of its dataset, and the import goes to no other (IO-150)."""

    def test_the_plan_carries_the_id_of_the_dataset_that_has_the_name(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        dataset_id = create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "source", "a.jpg")

        assert _analyze(catalogue, source).dataset_id == dataset_id
        assert _analyze(catalogue, source, _spec(schema={"views": {"image": "image"}})).dataset_id == dataset_id
        assert _analyze(catalogue, source, _spec("create")).dataset_id == ""

    def test_without_such_a_dataset_the_plan_says_so_beside_what_else_is_wrong(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        plan = _analyze(catalogue, _folder(tmp_path / "source", "a.jpg", "cats/b.jpg"))

        assert plan.dataset_id == ""
        assert [finding.code for finding in plan.report.errors] == ["ambiguous_media_layout", "dataset_not_found"]
        assert "'pets'" in plan.report.findings["dataset_not_found"].suggestion

    @pytest.mark.parametrize("fields", [{}, {"schema": {"views": {"image": "image"}}}])
    def test_another_dataset_that_took_the_name_gets_nothing(
        self, catalogue: Catalogue, tmp_path: Path, fields: dict[str, Any]
    ) -> None:
        """Of the same schema: nothing else tells the two apart."""
        source, spec = _folder(tmp_path / "source", "a.jpg"), _spec(**fields)
        create_dataset_of_images(catalogue, "pets")
        plan = _analyze(catalogue, source, spec)
        _import(catalogue, _folder(tmp_path / "other", "b.jpg"), _spec("overwrite"))
        other = catalogue.open(catalogue.resolve("pets"))
        assert other.id != plan.dataset_id
        before = other.open_table("records").version

        with pytest.raises(PlanMismatchError, match="'pets'.*Analyze again"):
            _import(catalogue, source, spec, plan=plan, job_id="late")

        assert other.open_table("records").version == before
        assert catalogue.find_import(other.incarnation, "late") is None

    def test_a_plan_that_names_no_dataset_is_refused(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """Python can analyze a source without the catalogue, which alone says which dataset has the name."""
        source, spec = _folder(tmp_path / "source", "a.jpg"), _spec(schema={"views": {"image": "image"}})
        create_dataset_of_images(catalogue, "pets")

        with pytest.raises(PlanMismatchError, match="Analyze again"):
            _import(catalogue, source, spec, plan=analyze(source, spec))


class TestADatasetThatHoldsRecords:
    def test_it_keeps_its_views(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """Two views, that the folders of the first import gave; the second source holds one of them."""
        _import(catalogue, _folder(tmp_path / "one", "left/a.jpg", "right/a.jpg"), _spec("create"))
        more = _folder(tmp_path / "more", "left/b.jpg", "right/b.jpg", "top/b.jpg")

        plan = _analyze(catalogue, more)

        assert plan.inferred_schema is not None
        assert set(plan.inferred_schema["views"]) == {"left", "right"}
        assert plan.report.findings["files_outside_views"].count == 1
        dataset = _import(catalogue, more, plan=plan)
        assert sorted(image.logical_name for image in dataset.get_data("images", limit=None)) == [
            "left",
            "left",
            "right",
            "right",
        ]

    def test_two_views_of_one_class_of_its_own_are_read(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """They share a Lance table, and so one class, which the description of the dataset spells out once a view."""
        views = {name: {"kind": "image", "attrs": {"lens": "str"}} for name in ("left", "right")}
        files = ("left/a.jpg", "right/a.jpg")
        _import(catalogue, _folder(tmp_path / "one", *files), _spec("create", schema={"views": views}))

        dataset = _import(catalogue, _folder(tmp_path / "more", *files))

        assert dataset.open_table("images").count_rows() == 4

    @pytest.mark.parametrize(
        "files",
        [
            ["cat.jpg", "cat-2.jpg", "cat (1).jpg", "dog.jpg"],
            ["train/cat.jpg", "train/cat-2.jpg", "val/cat.jpg"],
            ["image/tabby/1.jpg", "image/siamese/1.jpg"],
        ],
        ids=["flat", "splits", "the folder of the view"],
    )
    def test_the_folder_that_made_it_adds_nothing_twice(
        self, catalogue: Catalogue, tmp_path: Path, files: list[str]
    ) -> None:
        """Its first import inferred the view, and the second is told it: both give the same ids (IO-35, IO-54)."""
        source = _folder(tmp_path / "source", *files)
        made = _images(_import(catalogue, source, _spec("create")))
        assert len(made) == len(files)

        assert _images(_import(catalogue, source)) == made


class TestTheStorageOfTheMedia:
    """That of the media which the dataset holds, and not of those which it could have held."""

    URI = {"mode": "uri", "uri_prefix": "https://media.example.com"}

    def test_an_empty_dataset_has_that_of_its_first_import(self, catalogue: Catalogue, tmp_path: Path) -> None:
        source = _folder(tmp_path / "source", "a.jpg")
        for name, media, storage in (("inside", {"mode": "embed"}, "embedded"), ("outside", self.URI, "filesystem")):
            create_dataset_of_images(catalogue, name)
            spec = ImportSpec.model_validate({"dataset": {"name": name}, "mode": "add", "media": media})

            result = import_dataset(source, catalogue.library_dir.parent, spec)

            assert result.storage_mode == storage
            assert catalogue.open(catalogue.resolve(name)).info.storage_mode == storage

    def test_media_of_both_kinds_are_mixed(self, catalogue: Catalogue, tmp_path: Path) -> None:
        create_dataset_of_images(catalogue, "pets")
        _import(catalogue, _folder(tmp_path / "one", "a.jpg"))

        dataset = _import(catalogue, _folder(tmp_path / "two", "b.jpg"), _spec(media=self.URI))

        assert dataset.info.storage_mode == "mixed"


class TestTheSizeOfAnImage:
    """A repeated import never loses it: the boxes of a COCO export are in pixels."""

    WEB = "https://media.example.com/a.png"
    BY_ADDRESS = {"mode": "uri", "uri_prefix": "https://media.example.com"}

    @staticmethod
    def _add_line(catalogue: Catalogue, tmp_path: Path, view: Any, **fields: Any) -> tuple[str, int, int]:
        split = tmp_path / "pets" / "train"
        split.mkdir(parents=True, exist_ok=True)
        line = {"id": "r", "views": {"image": view}}
        (split / "metadata.jsonl").write_text(f'{{"$pixano": "jsonl/2"}}\n{json.dumps(line)}\n')
        [image] = _import(catalogue, tmp_path / "pets", _spec(**fields)).get_data("images")
        return image.uri, image.width, image.height

    def test_it_is_kept_when_the_source_gives_it_no_more(self, catalogue: Catalogue, tmp_path: Path) -> None:
        create_dataset_of_images(catalogue, "pets")

        sized = self._add_line(catalogue, tmp_path, {"uri": self.WEB, "width": 640, "height": 480})

        assert sized == (self.WEB, 640, 480)
        assert self._add_line(catalogue, tmp_path, self.WEB) == sized
        assert self._add_line(catalogue, tmp_path, {"uri": self.WEB, "width": 64}) == sized
        assert self._add_line(catalogue, tmp_path, {"uri": self.WEB, "width": 6, "height": 4}) == (self.WEB, 6, 4)

    def test_the_one_of_another_image_is_not_kept(self, catalogue: Catalogue, tmp_path: Path) -> None:
        create_dataset_of_images(catalogue, "pets")
        self._add_line(catalogue, tmp_path, {"uri": self.WEB, "width": 640, "height": 480})

        assert self._add_line(catalogue, tmp_path, f"{self.WEB}?v=2") == (f"{self.WEB}?v=2", 0, 0)
        alone = {"uri": f"{self.WEB}?v=3", "width": 64}
        assert self._add_line(catalogue, tmp_path, alone) == (f"{self.WEB}?v=3", 64, 0)

    @pytest.mark.parametrize("media", [{"mode": "embed"}, BY_ADDRESS], ids=["embed", "uri"])
    def test_an_address_can_be_longer_than_the_path_of_a_file(
        self, catalogue: Catalogue, tmp_path: Path, media: dict[str, str]
    ) -> None:
        """Such as a signed one: nothing looks for a file of that name."""
        create_dataset_of_images(catalogue, "pets")
        signed = f"{self.WEB}?token={'a' * 5000}"

        assert self._add_line(catalogue, tmp_path, signed, media=media) == (signed, 0, 0)

    def test_a_file_that_is_no_image_has_none(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """It is an error only when it is embedded."""
        create_dataset_of_images(catalogue, "pets")
        (tmp_path / "pets" / "train").mkdir(parents=True)
        (tmp_path / "pets" / "train" / "a.png").write_text("text")

        with pytest.raises(PixanoDataError, match="a.png"):
            self._add_line(catalogue, tmp_path, "a.png")
        assert self._add_line(catalogue, tmp_path, "a.png", media=self.BY_ADDRESS) == (self.WEB, 0, 0)

    def test_it_is_read_when_the_source_holds_the_file(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """Also for an image that was embedded, and becomes an address."""
        create_dataset_of_images(catalogue, "pets")
        _pictures(tmp_path / "pets" / "train", a=64)

        assert self._add_line(catalogue, tmp_path, "a.png") == ("", 64, 8)
        assert self._add_line(catalogue, tmp_path, "a.png", media=self.BY_ADDRESS) == (self.WEB, 64, 8)

    def test_it_is_read_in_a_folder(self, catalogue: Catalogue, tmp_path: Path) -> None:
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "pets", a=64)

        for _ in range(2):
            [image] = _import(catalogue, source, _spec(media=self.BY_ADDRESS)).get_data("images")
            assert (image.uri, image.width, image.height) == (self.WEB, 64, 8)

    @pytest.mark.parametrize("has_metadata", [True, False], ids=["metadata", "folders"])
    def test_it_is_read_for_the_frames_of_a_video(
        self, catalogue: Catalogue, tmp_path: Path, has_metadata: bool
    ) -> None:
        source = _pictures(tmp_path / "pets", train__clip__0=64, train__clip__1=65)
        if has_metadata:
            frames = [{"uri": f"clip/{number}.png"} for number in range(2)]
            line = {"id": "r", "views": {"video": {"frames": frames, "fps": 1}}}
            (source / "train" / "metadata.jsonl").write_text(f'{{"$pixano": "jsonl/2"}}\n{json.dumps(line)}\n')
        options = {} if has_metadata else {"options": {"frames": "folders"}}
        schema = {"views": {"video": "sequence_frames"}}

        dataset = _import(catalogue, source, _spec("create", schema=schema, media=self.BY_ADDRESS, **options))

        frames = dataset.get_data("sequence_frames")
        assert [(bool(frame.uri), frame.width, frame.height) for frame in frames] == [(True, 64, 8), (True, 65, 8)]


class TestARepeatedImport:
    """The same `add` again, once people worked in the dataset, or after a release that read its source otherwise."""

    def test_it_leaves_the_values_of_the_records_that_its_source_does_not_give(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        source = _folder(tmp_path / "source", "a.jpg", "b.jpg")
        attributes = {"site": "str", "tags": {"type": "str", "collection": True}, "vector": "float"}
        dataset = _import(catalogue, source, _spec("create", schema={"record": {"attrs": attributes}}))
        records = dataset.get_data("records", limit=None)
        for record in records:
            record.site, record.tags, record.vector = "paris", ["rain", "night"], 1.5
        dataset.update_data("records", records)
        _folder(source, "c.jpg")

        dataset = _import(catalogue, source)

        values = [(record.site, record.tags, record.vector) for record in dataset.get_data("records", limit=None)]
        assert values.count(("paris", ["rain", "night"], 1.5)) == 2
        assert values.count(("", [], 0.0)) == len(values) - 2 == 1

    def test_it_writes_the_values_that_its_source_gives_and_no_other(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        attributes = [EntityAttribute(name=name, type="str") for name in ("category", "note")]
        attributes.append(EntityAttribute(name="vector", type="float", collection=True))
        create_dataset_of_images(catalogue, "pets", attributes=attributes)
        source = _folder(tmp_path / "source", "train/a.jpg")
        given: list[dict[str, Any]] = [{"category": "cat"}, {"category": "dog"}, {"category": None}, {}]
        line = {"views": {"image": "a.jpg"}, "entities": [{"id": f"e{n}", "attrs": a} for n, a in enumerate(given)]}
        (source / "train" / "metadata.jsonl").write_text(json.dumps(line))
        dataset = _import(catalogue, source)
        entities = dataset.get_data("entities", limit=None)
        for entity in entities:
            entity.category, entity.note, entity.vector = "bird", f"of {entity.id}", [0.5, 1.5]
        dataset.update_data("entities", entities)

        dataset = _import(catalogue, source)

        values = {e.id: (e.category, e.note, e.vector) for e in dataset.get_data("entities", limit=None)}
        assert values == {
            "e0": ("cat", "of e0", [0.5, 1.5]),
            "e1": ("dog", "of e1", [0.5, 1.5]),
            "e2": (None, "of e2", [0.5, 1.5]),
            "e3": ("bird", "of e3", [0.5, 1.5]),
        }

    @pytest.mark.parametrize("schema", [None, {"views": {"image": "image"}, "record": {"attrs": {"place": "str"}}}])
    def test_it_leaves_the_status_and_the_comment_of_a_record(
        self, catalogue: Catalogue, tmp_path: Path, schema: dict[str, Any] | None
    ) -> None:
        """A person sets them, and the import gives none, with a schema of its own too."""
        source = _pictures(tmp_path / "batch", a=10)
        views = {"views": {"image": "image"}, "record": {"attrs": {"place": "str"}}}
        dataset = _import(catalogue, source, _spec("create", schema=views))
        (record,) = dataset.get_data("records")
        given = {"status": "validated", "comment": "ask Ann", "place": "Paris"}
        dataset.update_data("records", [record.model_copy(update=given)])
        _pictures(source, b=11)

        records = _import(catalogue, source, _spec(schema=schema) if schema else None).get_data("records")

        (first,) = [row for row in records if row.id == record.id]
        assert {name: getattr(first, name) for name in given} == given and first.created_at == record.created_at
        assert [(row.status, row.comment, row.place) for row in records if row.id != record.id] == [("new", "", "")]

    @pytest.mark.parametrize("table", ["records", "entities", "images"])
    @pytest.mark.parametrize(
        ("stored", "declared", "value", "of_a_new_row"),
        [
            ("float", "int", 7.5, 0.0),
            ("str", "int", "Paris", "0"),
            ("int", "float", 7, 0),
            ("str", "bool", "Paris", "false"),
        ],
    )
    def test_a_value_is_kept_as_the_dataset_holds_it(
        self,
        catalogue: Catalogue,
        tmp_path: Path,
        table: str,
        stored: str,
        declared: str,
        value: Any,
        of_a_new_row: Any,
    ) -> None:
        """Whatever the type that the import declares for the attribute, whose values its source does not give."""

        def schema(type_: str) -> dict[str, Any]:
            attribute = {"attrs": {"score": {"type": type_, "nullable": False}}}
            if table == "images":
                return {"views": {"image": {"kind": "image", **attribute}}}
            return {"views": {"image": "image"}, "record" if table == "records" else "entity": attribute}

        source = _pictures(tmp_path / "batch", train__a=10)
        lines = [{"views": {"image": "a.png"}, "entities": [{"id": f"e{number}"}]} for number in range(2)]
        (source / "train" / "metadata.jsonl").write_text(json.dumps(lines[0]))
        dataset = _import(catalogue, source, _spec("create", schema=schema(stored)))
        (row,) = dataset.get_data(table)
        dataset.update_data(table, [row.model_copy(update={"score": value})])
        (source / "train" / "metadata.jsonl").write_text("\n".join(map(json.dumps, lines)))

        rows = _import(catalogue, source, _spec(schema=schema(declared))).get_data(table)

        assert {held.id == row.id: held.score for held in rows} == {True: value, False: of_a_new_row}

    @pytest.mark.parametrize("default", [None, NDArrayFloat(values=[0.0], shape=[1])], ids=["null", "an array"])
    @pytest.mark.parametrize("table", ["records", "entities", "images"])
    def test_an_array_is_kept(self, catalogue: Catalogue, tmp_path: Path, table: str, default: Any) -> None:
        """Arrow does not read the null of an array as it reads the others."""
        optional = (NDArrayFloat | None, default)
        bases = {"records": Record, "entities": Entity, "images": Image}
        bases[table] = create_model("WithArray", __base__=bases[table], embedding=optional)
        info = DatasetInfo(
            name="pets", record=bases["records"], entity=bases["entities"], views={"image": bases["images"]}
        )
        source = _pictures(tmp_path / "batch", train__a=10)
        lines = [{"views": {"image": "a.png"}, "entities": [{"id": f"e{number}"}]} for number in range(3)]
        (source / "train" / "metadata.jsonl").write_text("\n".join(map(json.dumps, lines[:2])))
        dataset = _import(catalogue, source, _spec("create").with_schema_of(info))
        (first, second) = dataset.get_data(table)
        given = NDArrayFloat(values=[1.0, 2.0], shape=[2])
        dataset.update_data(table, [first.model_copy(update={"embedding": given})])
        (source / "train" / "metadata.jsonl").write_text("\n".join(map(json.dumps, lines)))

        for _ in range(2):
            rows = {row.id: row.embedding for row in _import(catalogue, source).get_data(table)}

            assert rows.pop(first.id) == given
            assert list(rows.values()) == [default, default] and second.id in rows

    def test_a_value_is_kept_when_the_declared_type_has_no_room_for_it(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """The empty text of the rows of the import is not a number, and no row writes it."""

        def spec(mode: str, type_: str) -> ImportSpec:
            return _spec(mode, schema={"views": {"image": "image"}, "record": {"attrs": {"score": type_}}})

        source = _pictures(tmp_path / "batch", a=10)
        dataset = _import(catalogue, source, spec("create", "float"))
        (record,) = dataset.get_data("records")
        dataset.update_data("records", [record.model_copy(update={"score": 7.5})])

        (record,) = _import(catalogue, source, spec("add", "str")).get_data("records")

        assert record.score == 7.5

    @pytest.mark.parametrize("files", [["cats/a.jpg", "dogs/a.jpg", "dogs/b.jpg"], ["photos/a.jpg", "photos/b.jpg"]])
    def test_a_source_that_was_added_with_the_views_of_its_folders_is_refused(
        self, catalogue: Catalogue, tmp_path: Path, files: list[str]
    ) -> None:
        """Before IO-151, an `add` took them for views: read as splits, each record would be added again (IO-54)."""
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", *files)
        views = {file.split("/")[0]: "image" for file in files}
        dataset = _import(catalogue, source, _spec(schema={"views": views}))
        tables = ("records", "images")
        added = {table: {row.id for row in dataset.get_data(table, limit=None)} for table in tables}

        plan = _analyze(catalogue, source)

        assert [finding.code for finding in plan.report.errors] == ["source_added_with_other_views"]
        assert ", ".join(sorted(views)) in plan.report.errors[0].suggestion
        with pytest.raises(SpecValidationError, match="added a second time"):
            _import(catalogue, source)
        # What the message says to do adds nothing twice.
        dataset = _import(catalogue, source, _spec(schema={"views": views}))
        assert {table: {row.id for row in dataset.get_data(table, limit=None)} for table in tables} == added
        # Another source with folders of these names is not that one.
        other = _folder(tmp_path / "other", *files)
        assert _analyze(catalogue, other).report.is_valid

    @pytest.mark.parametrize("folders", [["猫"], ["📷"], ["cats", "猫"], ["猫", "犬"]])
    def test_folders_whose_names_give_no_view_are_read_as_splits(
        self, catalogue: Catalogue, tmp_path: Path, folders: list[str]
    ) -> None:
        """The name of such a folder leaves nothing for that of a view."""
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", *(f"{folder}/a.jpg" for folder in folders))

        plan = _analyze(catalogue, source)
        assert plan.report.is_valid, plan.report.findings
        for _ in range(2):
            images = _images(_import(catalogue, source))
            assert sorted(images.values()) == sorted(("image", folder) for folder in folders)

    def test_a_view_without_a_name_is_not_another_view(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """A plug-in may leave the name out."""
        dataset_id = create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", "a.jpg")
        _import(catalogue, source)
        catalogue.open(dataset_id).open_table("images").update(values={"logical_name": ""})

        assert _import(catalogue, source).num_rows == 1

    @pytest.mark.parametrize("new", ["猫/9.jpg", "train/9.jpg", "9.jpg", "birds/9.jpg", "cats/z.jpg"])
    def test_such_a_source_is_refused_whatever_it_got_since(
        self, catalogue: Catalogue, tmp_path: Path, new: str
    ) -> None:
        """Its folders of today may not say with which views it was added. The rows of the dataset do."""
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", "cats/a.jpg", "dogs/b.jpg")
        _import(catalogue, source, _spec(schema={"views": {"cats": "image", "dogs": "image"}}))
        _folder(source, new)

        findings = _analyze(catalogue, source).report.errors

        assert [finding.code for finding in findings] == ["source_added_with_other_views"]
        assert _views_before(findings[0].suggestion) == ["cats", "dogs"]

    def test_the_refusal_names_every_view_of_the_source(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """One of them is a view of the dataset, and decides the ids of the records as the other does.

        The view of another source is none of them.
        """
        create_dataset_of_images(catalogue, "pets")
        other = _folder(tmp_path / "other", "birds/a.jpg")
        _import(catalogue, other, _spec(schema={"views": {"birds": "image"}}))
        source = _folder(tmp_path / "batch", "train/image/a.jpg", "train/cats/b.jpg")
        views = {"cats": "image", "image": "image"}
        before = _images(_import(catalogue, source, _spec(schema={"views": views})))

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert _views_before(reason) == sorted(views)
        assert _images(_import(catalogue, source, _spec(schema={"views": views}))) == before

    def test_a_source_that_would_add_nothing_is_not_refused(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """It was added with one more view, whose folder is no longer there."""
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", "image/a.jpg", "cats/b.jpg")
        views = {"cats": "image", "image": "image"}
        before = _images(_import(catalogue, source, _spec(schema={"views": views})))
        shutil.rmtree(source / "cats")

        assert _images(_import(catalogue, source)) == before

    def test_a_view_that_would_become_a_split_is_not_added_again(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """Beside the folder of the view of the dataset, `cats/` is a split (IO-152)."""
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", "image/a.jpg", "cats/b.jpg")
        views = {"cats": "image", "image": "image"}
        before = _images(_import(catalogue, source, _spec(schema={"views": views})))

        assert _views_before(_analyze(catalogue, source).report.errors[0].suggestion) == ["cats", "image"]
        assert _images(_import(catalogue, source, _spec(schema={"views": views}))) == before

    def test_a_folder_that_was_left_out_is_added(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """Releases before read the folder of the view alone. Its records keep their ids."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", image__a=20, image__b=30)
        before = _widths(_import(catalogue, source))
        _pictures(source, cats__a=40)

        after = _widths(_import(catalogue, source))

        assert sorted(after.values()) == [20, 30, 40]
        assert {id: after[id] for id in before} == before

    def test_two_sources_of_one_name_are_told_apart(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """Their records have one id namespace: a camera names each month's folder alike.

        A file beside the folders of the views is in no view, even where the flat source has one of its kind.
        """
        create_dataset_of_images(catalogue, "pets")
        flat = _folder(tmp_path / "may" / "photos", "m1.jpg", "m2.jpg")
        sides = _folder(tmp_path / "june" / "photos", "train/left/j1.jpg", "train/right/j2.jpg", "j3.jpg")
        pets = _folder(tmp_path / "july" / "photos", "cats/y1.jpg", "dogs/y2.jpg", "y3.jpg")
        declared = {}
        _import(catalogue, flat)
        for source, *names in ((sides, "left", "right"), (pets, "cats", "dogs")):
            declared[source] = {"views": dict.fromkeys(names, "image")}
            dataset = _import(catalogue, source, _spec(schema=declared[source]))
        before = _images(dataset)

        assert _images(_import(catalogue, flat)) == before
        for source, schema in declared.items():
            assert _views_before(_analyze(catalogue, source).report.errors[0].suggestion) == sorted(schema["views"])
            assert _images(_import(catalogue, source, _spec(schema=schema))) == before

    def test_a_source_whose_records_would_all_get_other_ids_is_refused(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """A file that comes first moves the others. Another source with folders of the same names looks the same."""
        create_dataset_of_images(catalogue, "pets")
        may = _folder(tmp_path / "may" / "photos", "cats/m1.jpg", "dogs/m2.jpg")
        june = _folder(tmp_path / "june" / "photos", "cats/j1.jpg", "dogs/j2.jpg")
        _import(catalogue, may, _spec(schema={"views": {"cats": "image", "dogs": "image"}}))
        _folder(may, "cats/a.jpg")

        for source in (may, june):
            reason = _analyze(catalogue, source).report.errors[0].suggestion
            assert _views_before(reason) == ["cats", "dogs"]
        assert _import(catalogue, june, _spec(ids={"namespace": "june"})).num_rows == 4

    @pytest.mark.parametrize(
        ("moves", "new"),
        [
            ({"cats": "felines", "dogs": "hounds"}, "z.jpg"),
            ({"cats": "felines", "dogs": "hounds"}, "train/z.jpg"),
            ({"cats": "Left Cam", "dogs": "left_cam"}, None),
            ({"cats": "猫", "dogs": "犬"}, None),
            ({"cats": "猫", "dogs": "hounds"}, None),
        ],
        ids=["a file at the root", "a split", "names alike", "no name for the views", "no name for one"],
    )
    def test_a_source_whose_folders_give_no_views_any_more_is_refused(
        self, catalogue: Catalogue, tmp_path: Path, moves: dict[str, str], new: str | None
    ) -> None:
        """Nothing tells whether it was added: a refusal can be answered, and records added twice cannot."""
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", "cats/a.jpg", "dogs/b.jpg")
        _import(catalogue, source, _spec(schema={"views": {"cats": "image", "dogs": "image"}}))
        for old, name in moves.items():
            (source / old).rename(source / name)
        if new:
            _folder(source, new)

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert _views_before(reason) == ["cats", "dogs"]

    def test_a_folder_whose_name_gives_no_view_is_added_beside_a_source_of_its_name(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        create_dataset_of_images(catalogue, "pets")
        june = _folder(tmp_path / "june" / "photos", "cats/a.jpg", "dogs/b.jpg")
        _import(catalogue, june, _spec(schema={"views": {"cats": "image", "dogs": "image"}}))

        assert _import(catalogue, _folder(tmp_path / "may" / "photos", "猫/c.jpg")).num_rows == 3

    def test_an_importer_that_extends_a_format_of_pixano_repeats_its_source(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """Its ids are those of the format, as long as it reads the source in the same way."""
        create_dataset_of_images(catalogue, "pets")

        class Importer(PixanoJsonlImporter):
            format_name = "mine"

        flat = _folder(tmp_path / "may" / "photos", "m1.jpg")
        _import(catalogue, flat, importer=Importer())
        pets = _folder(tmp_path / "june" / "photos", "cats/a.jpg", "dogs/b.jpg")
        _import(catalogue, pets, _spec(schema={"views": {"cats": "image", "dogs": "image"}}), importer=Importer())

        assert _import(catalogue, flat, importer=Importer()).num_rows == 3

    @pytest.mark.parametrize(
        ("views", "files", "moves"),
        [
            (["cats", "dogs"], ["cats/a.jpg", "dogs/b.jpg"], {"cats": "felines", "dogs": "hounds"}),
            (["cats"], ["cats/a.jpg", "cats/b.jpg"], {"cats": "felines"}),
            (["front"], ["a.jpg", "b.jpg"], {"a.jpg": "all/a.jpg", "b.jpg": "all/b.jpg"}),
            (
                ["cats", "dogs"],
                ["train/cats/a.jpg", "train/dogs/b.jpg"],
                {"train/cats": "train/felines", "train/dogs": "train/hounds"},
            ),
        ],
        ids=["all folders", "the only folder", "put in a folder", "in splits"],
    )
    def test_a_source_whose_folders_all_have_new_names_is_refused(
        self, catalogue: Catalogue, tmp_path: Path, views: list[str], files: list[str], moves: dict[str, str]
    ) -> None:
        """No name tells it any more, and the ids of its records do."""
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", *files)
        before = _images(_import(catalogue, source, _spec(schema={"views": dict.fromkeys(views, "image")})))
        for old, new in moves.items():
            (source / new).parent.mkdir(exist_ok=True)
            (source / old).rename(source / new)

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert _views_before(reason) == views
        with pytest.raises(SpecValidationError):
            _import(catalogue, source)
        assert _images(catalogue.open(catalogue.resolve("pets"))) == before

    def test_the_records_of_another_source_do_not_let_one_be_added_twice(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """One id of June is stored for May, and June cannot be read as before: `train/` came beside its views."""
        create_dataset_of_images(catalogue, "pets")
        _import(catalogue, _folder(tmp_path / "may" / "photos", "cats/a.jpg"))
        june = _folder(tmp_path / "june" / "photos", "cats/a.jpg", "dogs/b.jpg")
        _import(catalogue, june, _spec(schema={"views": {"cats": "image", "dogs": "image"}}))
        _folder(june, "train/c.jpg")

        assert _views_before(_analyze(catalogue, june).report.errors[0].suggestion) == ["cats", "dogs"]

    def test_another_source_of_the_same_name_is_added_with_a_namespace(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """With the views of the first one, it would replace its images."""
        create_dataset_of_images(catalogue, "pets")
        june = _folder(tmp_path / "june" / "photos", "cats/a.jpg", "dogs/b.jpg")
        _import(catalogue, june, _spec(schema={"views": {"cats": "image", "dogs": "image"}}))

        for month, files in (("may", ["cats/a.jpg"]), ("july", ["a.jpg", "b.jpg"])):
            source = _folder(tmp_path / month / "photos", *files)
            assert (
                "another source of the same name needs one too"
                in _analyze(catalogue, source).report.errors[0].suggestion
            )
            dataset = _import(catalogue, source, _spec(ids={"namespace": month}))
        assert len(_images(dataset)) == 5

    def test_a_source_added_in_both_ways_is_repeated(self, catalogue: Catalogue, tmp_path: Path) -> None:
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", "cats/a.jpg", "dogs/b.jpg")
        _import(catalogue, source)
        before = _images(_import(catalogue, source, _spec(schema={"views": {"cats": "image", "dogs": "image"}})))

        assert _images(_import(catalogue, source)) == before

        _folder(source, "birds/c.jpg")
        assert _views_before(_analyze(catalogue, source).report.errors[0].suggestion) == ["cats", "dogs"]

    def test_a_flat_folder_added_with_a_view_of_another_name_is_refused(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """Its records keep their ids: each would get its image a second time, in the view of the dataset."""
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", "a.jpg", "b.jpg")
        declared = {"views": {"front": "image"}}
        before = _images(_import(catalogue, source, _spec(schema=declared)))

        assert _views_before(_analyze(catalogue, source).report.errors[0].suggestion) == ["front"]
        assert _images(_import(catalogue, source, _spec(schema=declared))) == before

    @pytest.mark.parametrize(
        "files",
        [
            ["a.jpg", "b.jpg"],
            ["cats/a.jpg", "dogs/b.jpg", "dogs/a.jpg"],
            ["image/a.jpg", "cats/b.jpg"],
            ["train/a.jpg", "train/.b.jpg", "train/c.jpg", "val/a.jpg"],
            ["train/metadata.jsonl", "val/a.jpg", "val/b.jpg"],
        ],
    )
    def test_an_importer_says_the_record_and_the_view_of_each_file(
        self, catalogue: Catalogue, tmp_path: Path, files: list[str]
    ) -> None:
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", *files)
        lines = source / "train" / "metadata.jsonl"
        if lines.exists():
            _folder(source, "train/a.jpg")
            lines.write_text(json.dumps({"id": "of its line", "views": {"image": "a.jpg"}}) + "\n")
        dataset = _import(catalogue, source)

        read = PixanoJsonlImporter().files_read(
            SourceRef.from_string(str(source)), _spec().with_schema_of(dataset.info)
        )

        assert read is not None and read.keys() <= set(files)
        assert dict(read.values()) == {id: view for id, (view, _) in _images(dataset).items() if id != "of its line"}

    def test_a_file_does_not_take_the_place_of_the_image_of_another_view(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """Both folders gave a view to one record. Without the first one, the dataset reads the other in its place."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", train__image__a=640, train__cats__a=586)
        declared = {"views": {"cats": "image", "image": "image"}}
        before = _widths(_import(catalogue, source, _spec(schema=declared)))
        assert sorted(before.values()) == [586, 640]
        (source / "train" / "image" / "a.png").unlink()

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        with pytest.raises(SpecValidationError):
            _import(catalogue, source)
        assert "'train/cats/a.png' is not what the view 'image' of its record" in reason
        assert _widths(_import(catalogue, source, _spec(schema=declared))) == before

    @pytest.mark.parametrize("is_another", [True, False], ids=["another file", "the same file"])
    def test_a_file_of_another_folder_does_not_replace_the_one_of_its_record(
        self, catalogue: Catalogue, tmp_path: Path, is_another: bool
    ) -> None:
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", train__image__a=640)
        before = _widths(_import(catalogue, source))
        shutil.rmtree(source / "train" / "image")
        _pictures(source, train__cats__a=586 if is_another else 640)

        errors = _analyze(catalogue, source).report.errors

        if is_another:
            assert "'train/cats/a.png' is not what the view 'image' of its record" in errors[0].suggestion
            with pytest.raises(SpecValidationError):
                _import(catalogue, source)
        else:
            assert not errors
            _import(catalogue, source)
        assert _widths(catalogue.open(catalogue.resolve("pets"))) == before

    @pytest.mark.parametrize(
        ("kind", "file", "moved", "options"),
        [
            ("text", "front/a.txt", "back/a.txt", {}),
            ("text", "front/a.txt", "back/a.txt", {"media": TestTheStorageOfTheMedia.URI}),
            ("image", "front/a é.png", "back/a é.png", {"media": TestTheStorageOfTheMedia.URI}),
            ("sequence_frames", "clip/0.png", "clip/0.png", {"options": {"frames": "folders"}}),
        ],
        ids=["text", "text beside addresses", "address of an image", "folder of frames"],
    )
    def test_a_medium_of_each_kind_is_compared(
        self, catalogue: Catalogue, tmp_path: Path, kind: str, file: str, moved: str, options: dict[str, Any]
    ) -> None:
        def write(path: Path, width: int) -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.suffix == ".txt":
                path.write_text(f"é {width}", encoding="utf-8")
            else:
                PILImage.new("RGB", (width, 8)).save(path)

        source = tmp_path / "batch"
        split = source / "train"
        write(split / file, 100)
        _import(catalogue, source, _spec("create", schema={"views": {"front": kind}}, **options))
        assert _analyze(catalogue, source, _spec(**options)).report.is_valid
        (split / file).parent.rename((split / moved).parent)
        is_address = kind == "image"  # the row holds no more: a file elsewhere is another one
        assert _analyze(catalogue, source, _spec(**options)).report.is_valid != is_address

        write(split / moved, 101)

        errors = _analyze(catalogue, source, _spec(**options)).report.errors
        assert " is not what the view 'front' of its record" in errors[0].suggestion

    @pytest.mark.parametrize(
        "new",
        [{"train__cats__b": 20, "train__dogs__a": 21}, {"train__cats__b": 20, "train__dogs__c": 21}, {"train__b": 20}],
        ids=["names in another order", "names in order", "no folder"],
    )
    @pytest.mark.parametrize("media", [{"mode": "embed"}, TestTheStorageOfTheMedia.URI], ids=["images", "addresses"])
    def test_a_file_that_comes_does_not_replace_one_that_is_gone(
        self, catalogue: Catalogue, tmp_path: Path, new: dict[str, int], media: dict[str, str]
    ) -> None:
        """Read by folders, the files beside it can move its rank, and so its id."""
        _dataset_with_views(catalogue, tmp_path, "photo")
        source = _pictures(tmp_path / "batch", train__photo__b=11)
        _import(catalogue, source, _spec(media=media))
        shutil.rmtree(source / "train" / "photo")
        _pictures(source, **new)

        reason = _analyze(catalogue, source, _spec(media=media)).report.errors[0].suggestion

        assert "The import would replace it, under what people annotated" in reason

    def test_each_file_of_several_folders_is_compared(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """The names are in no order across the folders, as those of a dataset of classes."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", train__cats__b=11, train__cats__c=12, train__dogs__a=13)
        before = _widths(_import(catalogue, source))
        assert _widths(_import(catalogue, source)) == before
        _pictures(source, train__cats__b=20)

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert "'train/cats/b.png' is not what the view 'image' of its record" in reason

    @pytest.mark.parametrize("media", [{"mode": "embed"}, TestTheStorageOfTheMedia.URI], ids=["images", "addresses"])
    def test_each_frame_of_a_folder_is_compared(
        self, catalogue: Catalogue, tmp_path: Path, media: dict[str, str]
    ) -> None:
        spec = {"media": media, "options": {"frames": "folders"}}
        source = _pictures(tmp_path / "batch", clip__1=11, clip__2=12)
        views = {"views": {"front": "sequence_frames"}}
        _import(catalogue, source, _spec("create", schema=views, **spec))
        assert _import(catalogue, source, _spec(**spec)).open_table("sequence_frames").count_rows() == 2
        _pictures(source, clip__3=13)  # after the others, it replaces none
        assert _import(catalogue, source, _spec(**spec)).open_table("sequence_frames").count_rows() == 3
        (source / "clip" / "3.png").unlink()  # the import leaves the frame that no file gives any more
        assert _analyze(catalogue, source, _spec(**spec)).report.is_valid
        (source / "clip" / "2.png").rename(source / "clip" / "20.png")

        assert _analyze(catalogue, source, _spec(**spec)).report.is_valid != (media["mode"] == "uri")
        _pictures(source, clip__0=10)
        reason = _analyze(catalogue, source, _spec(**spec)).report.errors[0].suggestion
        assert "'clip' is not what the view 'front' of its record" in reason

    def test_the_first_frame_of_a_video_is_compared(self, catalogue: Catalogue, tmp_path: Path) -> None:
        source = _folder(tmp_path / "batch", "train/cam/clip.mp4")
        dataset = _import(catalogue, source, _spec("create", schema={"views": {"front": "sequence_frames"}}))
        frames = dataset.open_table("sequence_frames")
        by_another_version = frames.search(None).limit(None).to_arrow().to_pylist()
        for frame in by_another_version:
            assert b"Lavc" in frame["raw_bytes"]
            frame["raw_bytes"] = frame["raw_bytes"].replace(b"Lavc", b"lavC")
        frames.merge_insert("id").when_matched_update_all().execute(
            pa.Table.from_pylist(by_another_version, frames.schema)
        )
        assert _analyze(catalogue, source).report.is_valid
        clip = source / "train" / "cam" / "clip.mp4"
        command = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=64x64:rate=5:duration=1", "-y"]
        subprocess.run([*command, str(clip)], check=True)

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert "'train/cam/clip.mp4' is not what the view 'front' of its record" in reason

    @pytest.mark.parametrize("prefix", ["https://media.example.com", "https://media.example.com/my%20data/", "s3://b"])
    def test_the_address_of_a_file_tells_that_it_did_not_change(
        self, catalogue: Catalogue, tmp_path: Path, prefix: str
    ) -> None:
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", "train/cats/a é.jpg")
        media = {"mode": "uri", "uri_prefix": prefix}
        (image,) = _import(catalogue, source, _spec(media=media)).get_data("images")
        address = image.uri
        assert [image.uri for image in _import(catalogue, source, _spec(media=media)).get_data("images")] == [address]
        # An earlier release left out the split, and encoded nothing: it can be the address of another file.
        image.uri = f"{prefix.rstrip('/')}/cats/a é.jpg"
        catalogue.open(catalogue.resolve("pets")).update_data("images", [image])

        reason = _analyze(catalogue, source, _spec(media=media)).report.errors[0].suggestion

        assert "an earlier release of Pixano" in reason
        dataset = _import(catalogue, source, _spec(media=media, schema={"views": {"image": "image"}}))
        assert [image.uri for image in dataset.get_data("images")] == [address]

    def test_a_folder_of_the_name_of_its_split_gives_another_address(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        _dataset_with_views(catalogue, tmp_path, "photo")
        spec = _spec(media=TestTheStorageOfTheMedia.URI)
        source = _pictures(tmp_path / "batch", train__a=11)
        _import(catalogue, source, spec)
        (source / "train" / "a.png").unlink()
        _pictures(source, train__train__a=20)

        assert not _analyze(catalogue, source, spec).report.is_valid

    def test_a_file_that_went_into_a_folder_is_not_added_twice(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """The folder is another split, which gives its record another id."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", a=11)
        _import(catalogue, source)
        (source / "cats").mkdir()
        (source / "a.png").rename(source / "cats" / "a.png")

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert _views_before(reason) == ["image"]

    def test_a_text_that_cannot_be_read_any_more_is_another_one(self, catalogue: Catalogue, tmp_path: Path) -> None:
        source = _folder(tmp_path / "batch", "train/notes/a.txt")
        _import(catalogue, source, _spec("create", schema={"views": {"front": "text"}}))
        (source / "train" / "notes" / "a.txt").write_bytes(b"text" * 100_000 + b"\xff")

        reason = _analyze(catalogue, source).report.errors[-1].suggestion

        assert "'train/notes/a.txt' is not what the view 'front' of its record" in reason

    def test_a_source_with_an_empty_folder_of_a_view_is_refused(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """The dataset does not tell that `image` was declared too: with `cats` alone, two records get other ids."""
        _dataset_with_views(catalogue, tmp_path, "photo")
        source = _pictures(tmp_path / "batch", train__cats__a=100, train__cats__a_1=101, train__cats__b=102)
        (source / "train" / "image").mkdir()
        _import(catalogue, source, _spec(schema={"views": {"cats": "image", "image": "image"}}))

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert _views_before(reason) == ["cats"]

    @pytest.mark.parametrize(
        ("views", "files"),
        [
            pytest.param(["left", "right"], ["left/a", "left/a-1", "left/b", "left/d"], id="a view without a file"),
            pytest.param(["image"], ["image/a", "zebra/b", "zebra/d"], id="a folder with the name of the view"),
        ],
    )
    def test_a_source_that_lost_a_file_and_got_another_is_refused(
        self, catalogue: Catalogue, tmp_path: Path, views: list[str], files: list[str]
    ) -> None:
        """Some files still have the record that holds them, and the others would get a new one."""
        _dataset_with_views(catalogue, tmp_path, *views)
        source = tmp_path / "batch"
        for width, file in enumerate(files, start=20):
            _pictures(source, **{f"train/{file}".replace("/", "__"): width})
        for view in views:
            (source / "train" / view).mkdir(exist_ok=True)
        folders = {"schema": {"views": {file.split("/")[0]: "image" for file in files}}}
        widths = _widths(_import(catalogue, source, _spec(**folders)))
        last = source / "train" / f"{files[-1]}.png"
        last.unlink()
        _pictures(source, **{f"train/{files[-1][:-1]}e".replace("/", "__"): 50})

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert _views_before(reason)
        assert _widths(catalogue.open(catalogue.resolve("pets"))) == widths

    @pytest.mark.parametrize("before", ["train__cats__a", "train__image__a"], ids=["another folder", "the same one"])
    def test_a_file_in_the_folder_of_its_view_does_not_replace_another(
        self, catalogue: Catalogue, tmp_path: Path, before: str
    ) -> None:
        """The dataset does not tell in which folder the first one was: it can be another photograph."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", **{before: 640})
        widths = _widths(_import(catalogue, source))
        shutil.rmtree(source / "train")
        _pictures(source, train__image__a=586)

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert "'train/image/a.png' is not what the view 'image' of its record" in reason
        with pytest.raises(SpecValidationError):
            _import(catalogue, source)
        assert _widths(catalogue.open(catalogue.resolve("pets"))) == widths

    @pytest.mark.parametrize("folder", ["left", "right"], ids=["in place", "moved"])
    @pytest.mark.parametrize("probes", [0, 2, 4, 6])
    def test_a_source_of_other_views_is_refused_however_many_files_the_plan_compares(
        self, catalogue: Catalogue, tmp_path: Path, folder: str, probes: int
    ) -> None:
        """By the plan, or by the import. It gives no schema: one file changed, and would replace another one."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", train__left__a=20, train__left__b=21, train__left__c=22)
        _import(catalogue, source, _spec(schema={"views": {"left": "image"}}))
        assert _views_before(_analyze(catalogue, source).report.errors[0].suggestion) == ["left"]
        (source / "train" / "left").rename(source / "train" / folder)
        _pictures(source, **{f"train__{folder}__c": 50})
        before = _widths(catalogue.open(catalogue.resolve("pets")))

        with pytest.raises((SpecValidationError, PlanMismatchError)) as refused:
            _import(catalogue, source, plan=_analyze_reading(catalogue, source, probes))

        reason = str(refused.value)
        assert _views_before(reason) == ["left"] and "{" not in reason
        assert "replaces what the dataset holds of each file that changed since" in reason
        assert _widths(catalogue.open(catalogue.resolve("pets"))) == before

    @pytest.mark.parametrize("probes", [0, 1, 7, 32])
    def test_a_plan_reads_a_bounded_number_of_media(
        self, catalogue: Catalogue, tmp_path: Path, media_read: dict[str, int], probes: int
    ) -> None:
        """IO-18: whatever the number of ways to read the source. Its importer probes what the comparison leaves."""
        create_dataset_of_images(catalogue, "pets")
        views = [f"v{number}" for number in range(3)]
        files = [f"{view}__{number:02}" for view in views for number in range(8)]
        source = _pictures(tmp_path / "batch", **dict.fromkeys(files, 20))
        _analyze_reading(catalogue, source, probes)
        assert media_read == {"compared": 0, "fetched": 0, "left": probes}
        _import(catalogue, source, _spec(schema={"views": dict.fromkeys(views, "image")}))
        _pictures(source, **dict.fromkeys(files, 50))  # none is what the dataset holds, so one way is not enough
        media_read.update(compared=0, fetched=0)

        _analyze_reading(catalogue, source, probes)

        assert media_read == {"compared": probes // 2, "fetched": probes // 2, "left": probes - probes // 2}

    def test_a_plan_without_a_limit_compares_every_file(self, catalogue: Catalogue, tmp_path: Path) -> None:
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", a=20, b=30)
        _import(catalogue, source)
        _pictures(source, b=40)

        errors = _analyze_reading(catalogue, source, sys.maxsize).report.errors

        assert [error.code for error in errors] == ["source_added_with_other_views"]

    def test_the_images_of_another_view_do_not_count(
        self, catalogue: Catalogue, tmp_path: Path, media_read: dict[str, int]
    ) -> None:
        """Those of `cats`, of which the source has no file any more: none is read in the place of one to compare."""
        create_dataset_of_images(catalogue, "pets")
        files = [f"{view}__{number}" for view in ("cats", "image") for number in range(8)]
        source = _pictures(tmp_path / "batch", **dict.fromkeys(files, 20))
        _import(catalogue, source, _spec(schema={"views": {"cats": "image", "image": "image"}}))
        shutil.rmtree(source / "cats")
        media_read.update(compared=0, fetched=0)

        assert _analyze_reading(catalogue, source, 8).report.is_valid

        assert media_read == {"compared": 4, "fetched": 4, "left": 4}

    @pytest.mark.parametrize("options", [{}, {"frames": "folders"}], ids=["images", "frames"])
    def test_a_folder_that_two_views_can_take_is_refused(
        self, catalogue: Catalogue, tmp_path: Path, options: dict[str, str]
    ) -> None:
        """Each view would get its files, and one of them holds another image, under what people annotated."""
        kind, file = ("sequence_frames", "clip__a") if options else ("image", "a")
        both = _pictures(tmp_path / "first", front__clip__z=8)
        held = {"frames": [{"uri": "z.png"}]} if options else "z.png"
        line = {"views": {"Left Cam": held, "left_cam": held}}
        (both / "front" / "clip" / "metadata.jsonl").write_text(json.dumps(line))
        views = {"Left Cam": kind, "left_cam": kind}
        _import(catalogue, both / "front", _spec("create", schema={"views": views}))
        source = _pictures(tmp_path / "batch", **{f"train__Left Cam__{file}": 640})
        alone = _spec(schema={"views": {"Left Cam": kind}}, options=options)
        before = _frames_or_images(_import(catalogue, source, alone))
        _pictures(source, **{f"train__Left Cam__{file}": 586})

        errors = _analyze(catalogue, source, _spec(options=options)).report.errors

        assert [error.code for error in errors] == ["view_name_collision"]
        assert "'Left Cam' matches the declared views 'Left Cam', 'left_cam'" in errors[0].suggestion
        with pytest.raises(SpecValidationError, match="view_name_collision"):
            _import(catalogue, source, _spec(options=options))
        assert _frames_or_images(catalogue.open(catalogue.resolve("pets"))) == before

    def test_a_source_that_would_write_what_is_there_is_accepted(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """It was added in both ways: read as the dataset is, each file has its record."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", val__cats__a=10)
        _import(catalogue, source)
        before = _widths(_import(catalogue, source, _spec(schema={"views": {"cats": "image"}})))

        assert _widths(_import(catalogue, source)) == before and len(before) == 2

    def test_a_source_added_with_a_view_that_no_folder_names_is_refused(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """Read as the dataset is, `image/` gives other records, and `dogs/` none."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", image__a=10, dogs__b=11)
        _import(catalogue, source, _spec(schema={"views": {"photo": "image"}}))

        assert _views_before(_analyze(catalogue, source).report.errors[0].suggestion) == ["photo"]

    def test_a_source_that_changed_in_part_is_not_added_twice(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """With its views again, an image would be replaced. Without them, the other one would get a second record."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", train__a=10)
        _import(catalogue, source)
        _pictures(source, train__front__b=20, train__side__c=21)
        _import(catalogue, source, _spec(schema={"views": {"front": "image", "side": "image"}}))
        _pictures(source, train__side__c=50)

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert _views_before(reason) == ["front", "side"]

    @pytest.mark.parametrize("is_embedded_first", [True, False], ids=["an image", "an address"])
    def test_an_image_and_an_address_do_not_replace_each_other(
        self, catalogue: Catalogue, tmp_path: Path, is_embedded_first: bool
    ) -> None:
        """An address gives no size, which the export of an annotation needs, and may lead nowhere."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", a=10)
        media = [{"mode": "embed"}, TestTheStorageOfTheMedia.URI]
        first, second = media if is_embedded_first else reversed(media)
        _import(catalogue, source, _spec(media=first))
        assert _analyze(catalogue, source, _spec(media=first)).report.is_valid

        reason = _analyze(catalogue, source, _spec(media=second)).report.errors[0].suggestion

        assert "'a.png' is not what the view" in reason and "an import with other options" in reason

    def test_the_frames_of_a_video_are_stored_in_each_media_mode(self, catalogue: Catalogue, tmp_path: Path) -> None:
        source = _folder(tmp_path / "batch", "train/cam/clip.mp4")
        _import(catalogue, source, _spec("create", schema={"views": {"front": "sequence_frames"}}))

        assert _analyze(catalogue, source, _spec(media=TestTheStorageOfTheMedia.URI)).report.is_valid

    def test_a_video_does_not_replace_the_addresses_of_frames(self, catalogue: Catalogue, tmp_path: Path) -> None:
        source = _pictures(tmp_path / "batch", train__clip__0=10)
        spec = {"media": TestTheStorageOfTheMedia.URI, "schema": {"views": {"front": "sequence_frames"}}}
        _import(catalogue, source, _spec("create", options={"frames": "folders"}, **spec))
        shutil.rmtree(source / "train" / "clip")
        _folder(source, "train/clip.mp4")

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert "'train/clip.mp4' is not what the view 'front' of its record" in reason

    @pytest.mark.parametrize("name", ["frame_index", "content"])
    def test_an_attribute_of_the_images_is_not_taken_for_a_column_of_other_media(
        self, catalogue: Catalogue, tmp_path: Path, name: str
    ) -> None:
        front = {"kind": "image", "attrs": {name: {"type": "int", "default": 7}}}
        source = _pictures(tmp_path / "batch", train__cats__a=640)
        dataset = _import(catalogue, source, _spec("create", schema={"views": {"front": front}}))
        assert getattr(dataset.get_data("images")[0], name) == 7
        assert _analyze(catalogue, source).report.is_valid
        _pictures(source, train__cats__a=586)

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert "'train/cats/a.png' is not what the view 'front' of its record" in reason

    @pytest.mark.parametrize(
        ("before", "after"),
        [
            ("train/Left Cam/a.png", "train/Left%20Cam/a.png"),
            ("a.png", "image/a.png"),
        ],
        ids=["what encodes a space", "a folder in place of none"],
    )
    def test_the_address_of_another_file_is_not_that_of_a_file(
        self, catalogue: Catalogue, tmp_path: Path, before: str, after: str
    ) -> None:
        create_dataset_of_images(catalogue, "pets")
        source = tmp_path / "batch"
        spec = _spec(media=TestTheStorageOfTheMedia.URI)
        for file, width in ((before, 640), (after, 586)):
            shutil.rmtree(source, ignore_errors=True)
            (source / file).parent.mkdir(parents=True)
            PILImage.new("RGB", (width, 8)).save(source / file)
            if file == before:
                _import(catalogue, source, spec)

        reason = _analyze(catalogue, source, spec).report.errors[0].suggestion

        assert f"'{after}' is not what the view 'image' of its record" in reason

    def test_a_second_view_can_come_after_the_first(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """Even without the files of the first one, which are other images of the same names."""
        _dataset_with_views(catalogue, tmp_path, "left", "right")
        source = _pictures(tmp_path / "batch", train__left__a=100, train__left__b=101)
        before = _widths(_import(catalogue, source, _spec(schema={"views": {"left": "image"}})))
        for file in (source / "train" / "left").iterdir():
            file.unlink()
        _pictures(source, train__right__a=102, train__right__b=103)

        dataset = _import(catalogue, source)

        assert before.items() < _widths(dataset).items()
        assert sorted(_widths(dataset).values()) == [8, 8, 100, 101, 102, 103]

    def test_a_new_version_of_a_file_replaces_it_once_the_views_are_declared(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """An import updates the rows that it finds (IO-54), and the refusal says how, since it cannot tell."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", train__cats__a=640, train__cats__b=641)
        before = _widths(_import(catalogue, source))
        _pictures(source, train__cats__b=586)
        reason = _analyze(catalogue, source).report.errors[0].suggestion
        assert "is a new version of the same file" in reason

        after = _widths(_import(catalogue, source, _spec(schema={"views": {"image": "image"}})))

        assert after == {id: 586 if width == 641 else width for id, width in before.items()}

    def test_an_import_compares_the_files_that_its_plan_left_out(
        self, catalogue: Catalogue, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """All of them, whatever an analysis can read: the one that changed comes last."""
        compared: list[str] = []
        comparison_with = PixanoJsonlImporter.comparison_with

        def note(self: PixanoJsonlImporter, *args: Any) -> Any:
            compared.append(args[-1])
            return comparison_with(self, *args)

        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", **{f"n{number}": 640 for number in range(40)})
        _import(catalogue, source)
        monkeypatch.setattr(PixanoJsonlImporter, "comparison_with", note)
        before = _widths(_import(catalogue, source))
        assert len(set(compared[-40:])) == 40
        _pictures(source, **{compared[-1].removesuffix(".png"): 586})
        plan = _analyze_reading(catalogue, source, 0)
        assert plan.report.is_valid

        with pytest.raises(PlanMismatchError, match=f"'{compared[-1]}' is not what the view 'image' of its record"):
            _import(catalogue, source, plan=plan)

        assert _widths(catalogue.open(catalogue.resolve("pets"))) == before

    def test_a_source_that_cannot_be_read_is_refused_for_that_alone(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        """Its files cannot tell what the import before did of them."""
        create_dataset_of_images(catalogue, "pets")
        source = _pictures(tmp_path / "batch", cats__a=10)
        _import(catalogue, source, _spec(schema={"views": {"cats": "image"}}))
        _pictures(source, train__b=11, image__c=12)

        errors = _analyze(catalogue, source).report.errors

        assert [error.code for error in errors] == ["ambiguous_media_layout"]

    @pytest.mark.parametrize(
        "widths",
        [{"train__left__a": 100, "train__left__a_1": 101}, {"train__left__scene__a": 100}],
        ids=["files in another order", "a folder in the one of the view"],
    )
    def test_a_source_added_with_some_views_of_the_dataset_is_refused(
        self, catalogue: Catalogue, tmp_path: Path, widths: dict[str, int]
    ) -> None:
        """With one view, a split is read as a whole. With all of them, the ids of its records are not the same."""
        _dataset_with_views(catalogue, tmp_path, "left", "right")
        source = _pictures(tmp_path / "batch", **widths)
        (source / "train" / "right").mkdir()
        declared = {"views": {"left": "image"}}
        before = _widths(_import(catalogue, source, _spec(schema=declared)))

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert _views_before(reason) == ["left"]
        assert _widths(_import(catalogue, source, _spec(schema=declared))) == before

    def test_a_source_whose_files_moved_and_changed_is_refused(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """Declared again, its one view would take the files that are now in another folder of the split."""
        _dataset_with_views(catalogue, tmp_path, "cats")
        source = _pictures(tmp_path / "batch", train__left__a=100, train__left__b=101)
        _import(catalogue, source, _spec(schema={"views": {"left": "image"}}))
        shutil.rmtree(source / "train" / "left")
        _pictures(source, train__right__a=102, train__right__b=103)

        reason = _analyze(catalogue, source).report.errors[0].suggestion

        assert _views_before(reason) == ["left"]

    @pytest.mark.parametrize("required", [False, True], ids=["optional", "required"])
    def test_a_track_leaves_the_category_that_its_file_does_not_give(
        self, catalogue: Catalogue, tmp_path: Path, required: bool
    ) -> None:
        source = _clip(tmp_path / "source", {"track_id": 1}, {"track_id": 2, "category": "dog"})
        category = {"type": "str", "required": required}
        schema = {
            "views": {"clip": "sequence_frames"},
            "entity": {"attrs": {"category": category}},
            "annotations": ["bbox"],
        }
        dataset = _import(catalogue, source, _spec("create", schema=schema))
        entities = dataset.get_data("entities", limit=None)
        assert sorted(entity.category for entity in entities) == ["", "dog"]
        for entity in entities:
            entity.category = "picked"
        dataset.update_data("entities", entities)

        dataset = _import(catalogue, source)

        values = sorted(entity.category for entity in dataset.get_data("entities", limit=None))
        assert values == ["dog", "picked"]


def test_a_dataset_that_is_not_there_leaves_the_plan_to_the_source(catalogue: Catalogue, tmp_path: Path) -> None:
    plan = _analyze(catalogue, _folder(tmp_path / "source", "left/a.jpg", "right/a.jpg"))

    assert [finding.code for finding in plan.report.errors] == ["dataset_not_found"]
    assert plan.inferred_schema is not None
    assert set(plan.inferred_schema["views"]) == {"left", "right"}


def test_a_format_that_gives_some_of_the_attributes_can_be_added_again(catalogue: Catalogue, tmp_path: Path) -> None:
    """The others keep what people gave, and the objects can still be edited."""
    given = [("category", "str"), ("supercategory", "str"), ("iscrowd", "bool"), ("colour", "str")]
    attributes = [EntityAttribute.model_validate({"name": name, "type": type_name}) for name, type_name in given]
    create_dataset_of_images(catalogue, "pets", attributes=attributes)
    colours: dict[str, str] = {}
    for turn in range(3):
        dataset = _import(catalogue, COCO_DATASET, _spec(format="coco"))
        entities = dataset.get_data("entities", limit=None)
        assert {entity.id: entity.colour for entity in entities if entity.colour} == colours
        edited = entities[turn]
        edited.colour = colours[edited.id] = f"red {turn}"
        dataset.update_data("entities", [edited])


def test_a_format_that_has_a_schema_keeps_it(catalogue: Catalogue, tmp_path: Path) -> None:
    create_dataset_of_images(catalogue, "pets")
    source = _folder(tmp_path / "source", "train/a.jpg")
    coco = {
        "images": [{"id": 1, "file_name": "a.jpg", "width": 4, "height": 4}],
        "annotations": [],
        "categories": [{"id": 1, "name": "cat"}],
    }
    (source / "annotations").mkdir()
    (source / "annotations" / "instances_train.json").write_text(json.dumps(coco))

    plan = _analyze(catalogue, source, _spec(format="coco"))

    assert plan.inferred_schema is not None
    assert "category" in plan.inferred_schema["entity"]["fields"]


class TestThePlanIsWhatIsImported:
    """IO-19: a person reviewed the plan, and the schema of the dataset is a part of what it says."""

    @pytest.mark.parametrize("resumed", [False, True], ids=["started", "resumed"])
    def test_a_source_added_with_other_views_since_the_analysis_is_refused(
        self, catalogue: Catalogue, tmp_path: Path, resumed: bool
    ) -> None:
        """The plan, valid when it was made, would now add each record a second time (IO-54)."""
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "batch", "cats/a.jpg", "dogs/a.jpg", "dogs/b.jpg")
        plan = _analyze(catalogue, source)
        cursor = _stop_after_an_image(catalogue, source) if resumed else None
        dataset = _import(catalogue, source, _spec(schema={"views": {"cats": "image", "dogs": "image"}}))
        added = {image.id for image in dataset.get_data("images", limit=None)}

        with pytest.raises(PlanMismatchError, match="cats, dogs.*added a second time"):
            _import(catalogue, source, plan=plan, job_id="stopped", resume_cursor=cursor)

        dataset = catalogue.open(catalogue.resolve("pets"))
        assert {image.id for image in dataset.get_data("images", limit=None)} == added
        assert (catalogue.find_import(dataset.incarnation, "stopped") is not None) == resumed

    def test_a_dataset_made_since_the_analysis_is_another_plan(self, catalogue: Catalogue, tmp_path: Path) -> None:
        """Read without a dataset, two folders are two views of the same records. In this one they are splits."""
        source = _folder(tmp_path / "source", "cats/a.jpg", "cats/b.jpg", "dogs/a.jpg", "dogs/b.jpg")
        plan = _analyze(catalogue, source)
        assert plan.totals.records == 2
        create_dataset_of_images(catalogue, "pets")

        with pytest.raises(SpecValidationError, match="dataset_not_found"):
            _import(catalogue, source, plan=plan, job_id="reviewed")

        dataset = catalogue.open(catalogue.resolve("pets"))
        assert dataset.num_rows == 0
        assert catalogue.find_import(dataset.incarnation, "reviewed") is None
        assert len(_images(_import(catalogue, source, plan=_analyze(catalogue, source)))) == 4

    def test_a_dataset_replaced_since_the_analysis_is_another_plan(self, catalogue: Catalogue, tmp_path: Path) -> None:
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "source", "left/a.jpg", "right/a.jpg")
        plan = _analyze(catalogue, source)
        assert plan.totals.records == 2
        _import(catalogue, source, _spec("overwrite", schema={"views": {"left": "image", "right": "image"}}))

        with pytest.raises(PlanMismatchError, match="Analyze again"):
            _import(catalogue, source, plan=plan)

    def test_it_is_checked_again_once_nobody_else_writes(
        self, catalogue: Catalogue, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The dataset takes another attribute after the first check, and before the import holds its lock."""
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "source", "a.jpg")
        plan = _analyze(catalogue, source)
        find_target = engine.find_target

        def change_then_find(*args: Any) -> Any:
            catalogue.open(catalogue.resolve("pets")).ensure_entity_text_field("category")
            return find_target(*args)

        monkeypatch.setattr(engine, "find_target", change_then_find)
        with pytest.raises(PlanMismatchError, match="Analyze again"):
            _import(catalogue, source, plan=plan)

        assert catalogue.open(catalogue.resolve("pets")).num_rows == 0

    @pytest.mark.parametrize("default", [float("nan"), float("inf"), "half a character \ud83d"])
    def test_a_default_that_json_cannot_hold_changes_no_plan(
        self, catalogue: Catalogue, tmp_path: Path, default: float | str
    ) -> None:
        source = _folder(tmp_path / "source", "a.jpg")
        score = {"type": type(default).__name__, "default": default}
        schema = {"views": {"image": "image"}, "entity": {"attrs": {"score": score}}}
        _import(catalogue, source, _spec("create", schema=schema))

        plan = _analyze(catalogue, source)
        if isinstance(default, float):  # as it is saved
            plan = ImportPlan.model_validate_json(plan.model_dump_json())

        assert _import(catalogue, source, plan=plan).num_rows == 1

    @pytest.mark.parametrize("other", [float("-inf"), float("nan"), None])
    def test_a_saved_plan_tells_such_defaults_apart(
        self, catalogue: Catalogue, tmp_path: Path, other: float | None
    ) -> None:
        """Its JSON gives null for each of them."""
        source = _folder(tmp_path / "source", "a.jpg")

        def make(mode: str, default: float | None) -> None:
            attributes = {"score": {"type": "float", "default": default}}
            schema = {"views": {"image": "image"}, "entity": {"attrs": attributes}}
            _import(catalogue, source, _spec(mode, schema=schema))

        make("create", float("inf"))
        plan = ImportPlan.model_validate_json(_analyze(catalogue, source).model_dump_json())
        make("overwrite", other)

        with pytest.raises(PlanMismatchError, match="changed after analysis"):
            _import(catalogue, source, plan=plan)

    def test_a_dataset_that_cannot_be_opened_leaves_the_plan_to_its_import(
        self, catalogue: Catalogue, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "source", "cats/a.jpg")

        def refuse(*args: Any) -> Any:
            raise PermissionError("the folder cannot be read")

        monkeypatch.setattr(type(catalogue), "open", refuse)
        assert _analyze(catalogue, source).report.is_valid

    def test_a_plan_made_without_the_library_is_refused_when_it_differs(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        create_dataset_of_images(catalogue, "pets")
        source = _folder(tmp_path / "source", "cats/a.jpg", "dogs/a.jpg")

        with pytest.raises(PlanMismatchError, match="made without it.*with the `catalogue`"):
            _import(catalogue, source, plan=analyze(source, _spec()))


class TestAResume:
    """An import goes on with the schema that it began with, or not at all (IO-19, IO-62)."""

    @pytest.fixture
    def source(self, tmp_path: Path) -> Path:
        return _folder(tmp_path / "source", "a.jpg", "b.jpg", "c.jpg")

    @pytest.fixture
    def cursor(self, catalogue: Catalogue, source: Path) -> dict[str, Any]:
        """That of an import into an empty dataset, which stopped once its first image was written."""
        create_dataset_of_images(catalogue, "pets")
        return _stop_after_an_image(catalogue, source)

    def test_it_ends_the_import_of_a_dataset_that_did_not_change(
        self, catalogue: Catalogue, source: Path, cursor: dict[str, Any]
    ) -> None:
        dataset = _import(catalogue, source, job_id="stopped", resume_cursor=cursor)

        assert len(_images(dataset)) == 3
        assert dataset.info.storage_mode == "embedded"

    def test_one_that_an_earlier_release_began_is_refused_with_its_reason(
        self, catalogue: Catalogue, source: Path, cursor: dict[str, Any]
    ) -> None:
        """That release recorded nothing of the dataset. It neither was replaced nor changed."""
        began = catalogue.library_dir.parent / ".pixano" / "sources" / "stopped.json"
        began.write_text(json.dumps({**json.loads(began.read_text()), "dataset_fingerprint": ""}))

        with pytest.raises(PlanMismatchError, match="earlier release began this import.*Restart the import"):
            _import(catalogue, source, job_id="stopped", resume_cursor=cursor)

        assert catalogue.open(catalogue.resolve("pets")).num_rows == 1

    def test_one_whose_settings_changed_says_so(
        self, catalogue: Catalogue, source: Path, cursor: dict[str, Any]
    ) -> None:
        """It declares a schema now, and takes that of its dataset no more. The dataset is as it was."""
        declared = _spec(schema={"views": {"image": "image"}})

        with pytest.raises(PlanMismatchError, match="import settings changed"):
            _import(catalogue, source, declared, job_id="stopped", resume_cursor=cursor)

    @pytest.mark.parametrize("reviewed", [True, False], ids=["with its plan", "analyzed again"])
    def test_it_is_refused_when_the_dataset_got_another_attribute(
        self, catalogue: Catalogue, source: Path, cursor: dict[str, Any], reviewed: bool
    ) -> None:
        """A detection job adds one. The objects written before it, and after it, would not say the same."""
        plan = _analyze(catalogue, source) if reviewed else None
        catalogue.open(catalogue.resolve("pets")).ensure_entity_text_field("category")

        with pytest.raises(PlanMismatchError, match="replaced, or got another schema.*Restart the import"):
            _import(catalogue, source, plan=plan, job_id="stopped", resume_cursor=cursor)

        assert catalogue.open(catalogue.resolve("pets")).num_rows == 1
        restarted = _import(catalogue, source)  # the image that was written is not added twice
        assert (restarted.num_rows, len(_images(restarted))) == (3, 3)

    def test_it_is_checked_again_once_nobody_else_writes(
        self, catalogue: Catalogue, source: Path, cursor: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        find_target = engine.find_target

        def change_then_find(*args: Any) -> Any:
            catalogue.open(catalogue.resolve("pets")).ensure_entity_text_field("category")
            return find_target(*args)

        monkeypatch.setattr(engine, "find_target", change_then_find)
        with pytest.raises(PlanMismatchError, match="Analyze again"):
            _import(catalogue, source, job_id="stopped", resume_cursor=cursor)

        assert catalogue.open(catalogue.resolve("pets")).num_rows == 1


@pytest.mark.parametrize("type_name", ["float", "str"])
def test_an_attribute_named_timestamp_is_no_time(catalogue: Catalogue, tmp_path: Path, type_name: str) -> None:
    """An object can have no value of it (DATA-80)."""
    timestamp = EntityAttribute.model_validate({"name": "timestamp", "type": type_name})
    create_dataset_of_images(catalogue, "pets", attributes=[timestamp])
    source = _folder(tmp_path / "source", "train/a.jpg")
    values = {"e0": 2.5, "e1": None, "e2": 1.5} if type_name == "float" else {"e0": "b", "e1": None, "e2": "a"}
    entities = [{"id": id, "attrs": {} if value is None else {"timestamp": value}} for id, value in values.items()]
    (source / "train" / "metadata.jsonl").write_text(json.dumps({"views": {"image": "a.jpg"}, "entities": entities}))

    dataset = _import(catalogue, source)

    assert {entity.id: entity.timestamp for entity in dataset.get_data("entities", limit=None)} == values


def test_lists_of_numbers_named_vector_are_imported(catalogue: Catalogue, tmp_path: Path) -> None:
    """LanceDB takes a column of this name for an embedding, whose lists all have one length."""
    create_dataset_of_images(
        catalogue, "pets", attributes=[EntityAttribute(name="vector", type="float", collection=True)]
    )
    source = _folder(tmp_path / "source", "train/a.jpg", "train/b.jpg", "train/c.jpg", "train/d.jpg")
    given = {"a.jpg": [1.5], "b.jpg": [1.0, 2.0], "c.jpg": [], "d.jpg": None}
    lines = [
        {"views": {"image": file}, "entities": [{"attrs": {} if vector is None else {"vector": vector}}]}
        for file, vector in given.items()
    ]
    (source / "train" / "metadata.jsonl").write_text("\n".join(json.dumps(line) for line in lines))

    dataset = _import(catalogue, source)

    vectors = [entity.vector for entity in dataset.get_data("entities", limit=None)]
    assert sorted(vectors, key=str) == sorted(given.values(), key=str)


class TestAnImporterOfAPlugIn:
    def test_one_without_a_schema_is_given_that_of_the_dataset(self, catalogue: Catalogue, tmp_path: Path) -> None:
        create_dataset_of_images(catalogue, "pets", attributes=[EntityAttribute(name="category", type="str")])
        given = []

        class Importer(ToyImporter):
            def iter_batches(self, source: Any, spec: ImportSpec, plan: ImportPlan, cursor: Any = None) -> Any:
                given.append(self.resolve_info(spec, source))
                return super().iter_batches(source, spec, plan, cursor)

        dataset = _import(catalogue, _folder(tmp_path / "source", "a.jpg"), importer=Importer(num_records=2))

        assert dataset.num_rows == 2
        assert set(given[0].views) == {"image"}
        assert "category" in given[0].entity.model_fields

    @pytest.mark.parametrize("is_remote", [True, False], ids=["remote", "local"])
    def test_one_that_compares_its_files_replaces_no_image(
        self, catalogue: Catalogue, tmp_path: Path, is_remote: bool
    ) -> None:
        """A source without a local folder too: the importer knows how to read its files."""

        class Importer(ToyImporter):
            def files_read(self, source: SourceRef, spec: ImportSpec) -> dict[str, tuple[str, str]]:
                return {f"{number}.png": (stable_id("toy", "record", number), "image") for number in range(2)}

            def comparison_with(self, source: SourceRef, spec: ImportSpec, path: str) -> Any:
                return lambda row: row["raw_bytes"] == self.image_bytes

        create_dataset_of_images(catalogue, "pets")
        source = "hub://org/repo" if is_remote else str(_folder(tmp_path / "toy", "notes.txt"))

        def add(image: bytes) -> None:
            importer = Importer(num_records=2, image_bytes=image)
            import_dataset(source, catalogue.library_dir.parent, _spec(ids={"namespace": "toy"}), importer=importer)

        add(b"red")
        add(b"red")
        with pytest.raises(SpecValidationError, match="source_added_with_other_views"):
            add(b"blue")

        images = catalogue.open(catalogue.resolve("pets")).open_table("images").to_arrow()
        assert images.column("raw_bytes").to_pylist() == [b"red", b"red"]

    def test_one_that_gives_the_frames_of_a_remote_video_replaces_none(self, catalogue: Catalogue) -> None:
        """Nothing says whether it is the file of a video, whose first frame tells the others: each one is compared."""
        id = stable_id("toy", "record", 0)

        class Importer(ToyImporter):
            """One frame for each byte."""

            def files_read(self, source: SourceRef, spec: ImportSpec) -> dict[str, tuple[str, str]]:
                return {"clip": (id, "clip")}

            def comparison_with(self, source: SourceRef, spec: ImportSpec, path: str) -> Any:
                return lambda row: row["raw_bytes"][0] == self.image_bytes[row["frame_index"]]

            def iter_batches(self, *args: Any, **options: Any) -> Iterator[BatchBundle]:
                clip = {"record_id": id, "logical_name": "clip"}
                frames = [
                    SequenceFrame(id=f"f{index}", raw_bytes=bytes([byte]), frame_index=index, timestamp=index, **clip)
                    for index, byte in enumerate(self.image_bytes)
                ]
                yield BatchBundle(
                    tables={"records": [Record(id=id)], "sequence_frames": frames}, cursor={"ordinal": 1}
                )

        def add(frames: bytes, **fields: Any) -> None:
            spec = _spec(ids={"namespace": "toy"}, **fields)
            importer = Importer(num_records=1, image_bytes=frames)
            import_dataset("hub://org/repo", catalogue.library_dir.parent, spec, importer=importer)

        add(b"abc", mode="create", schema={"views": {"clip": "sequence_frames"}})
        add(b"abc")
        with pytest.raises(SpecValidationError, match="source_added_with_other_views"):
            add(b"abd")

        stored = catalogue.open(catalogue.resolve("pets")).open_table("sequence_frames").to_arrow()
        assert sorted(stored.column("raw_bytes").to_pylist()) == [b"a", b"b", b"c"]

    def test_one_that_extends_a_format_of_pixano_keeps_the_schema_it_supplies(
        self, catalogue: Catalogue, tmp_path: Path
    ) -> None:
        create_dataset_of_images(catalogue, "pets")

        class Importer(PixanoJsonlImporter):
            def resolve_info(self, spec: ImportSpec, source: Any = None) -> DatasetInfo:
                if spec.declares_schema:
                    return super().resolve_info(spec, source)
                return DatasetInfo(record=Record, entity=Entity, views={"mine": Image})

        source = _folder(tmp_path / "source", "a.jpg")
        plan = analyze(source, _spec(), importer=Importer(), catalogue=catalogue)

        assert plan.inferred_schema is not None
        assert set(plan.inferred_schema["views"]) == {"mine"}


def test_the_name_that_the_caller_describes_is_the_one_looked_for(catalogue: Catalogue, tmp_path: Path) -> None:
    create_dataset_of_images(catalogue, "pets")
    source = _folder(tmp_path / "source", "cats/a.jpg", "dogs/a.jpg")
    info = DatasetInfo(name="pets", record=Record, entity=Entity, views={"image": Image})

    assert len(_images(_import(catalogue, source, ImportSpec(mode="add"), info=info))) == 2


def test_the_schema_of_another_layout_is_not_read(catalogue: Catalogue, tmp_path: Path) -> None:
    """The plan is that of the source, and the import says why it is refused."""
    id = create_dataset_of_images(catalogue, "pets")
    give_layout_version(catalogue.library_dir / id, LAYOUT_VERSION - 1)
    source = _folder(tmp_path / "source", "left/a.jpg", "right/a.jpg")

    plan = _analyze(catalogue, source)

    assert plan.inferred_schema is not None
    assert set(plan.inferred_schema["views"]) == {"left", "right"}
    with pytest.raises(DatasetSpecVersionError):
        _import(catalogue, source, plan=plan)


@pytest.mark.parametrize("name", ["a\x00b", "cut \ud83d", "two\nlines", " "])
def test_a_name_that_no_dataset_has_leaves_the_plan_to_the_source(
    catalogue: Catalogue, tmp_path: Path, name: str
) -> None:
    source = _folder(tmp_path / "source", "a.jpg")
    spec = ImportSpec.model_validate({"mode": "add"})
    spec.dataset.name = name

    assert analyze(source, spec, catalogue=catalogue).totals.records == 1


def test_an_empty_dataset_is_whole_from_the_start(catalogue: Catalogue) -> None:
    """Its tables are there before any import, the one of its images included (DATA-54), at the path of its ID."""
    id = create_dataset_of_images(catalogue, "pets")

    dataset = catalogue.open(id)
    assert dataset.path == catalogue.library_dir / id
    assert (dataset.info.record, dataset.info.entity, dataset.info.views) == (Record, Entity, {"image": Image})
    assert dataset.info.mask is CompressedRLE
    assert {"records", "entities", "images", "bboxes", "masks", "multi_paths"} <= set(dataset.info.tables)
    assert all(dataset.open_table(table).count_rows() == 0 for table in dataset.info.tables)
