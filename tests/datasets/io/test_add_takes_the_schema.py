# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""An `add` import that declares no schema reads its source with that of its dataset (IO-151)."""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from pixano.datasets import Dataset
from pixano.datasets.creation import create_dataset_of_images
from pixano.datasets.entity_attributes import EntityAttribute
from pixano.datasets.io import ImportPlan, ImportSpec, analyze
from pixano.datasets.io.testing import import_dataset
from pixano.db import Catalogue
from pixano.schemas import CompressedRLE, Entity, Image, Record
from tests.assets.sample_data.metadata import IMAGE_JPG_ASSET_URL, VIDEO_MP4_ASSET_URL
from tests.fixtures.deployment import catalogue_of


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


def _spec(mode: str = "add", **fields: Any) -> ImportSpec:
    return ImportSpec.model_validate({"dataset": {"name": "pets"}, "mode": mode, **fields})


def _analyze(catalogue: Catalogue, source: Path, spec: ImportSpec | None = None) -> ImportPlan:
    return analyze(source, spec or _spec(), catalogue=catalogue)


def _import(catalogue: Catalogue, source: Path, spec: ImportSpec | None = None, **options: Any) -> Dataset:
    import_dataset(source, catalogue.library_dir.parent, spec or _spec(), **options)
    return catalogue.open(catalogue.resolve("pets"))


def _images(dataset: Dataset) -> dict[str, tuple[str, str]]:
    """The view and the split of the image of each record, by the ID of the record."""
    splits = {record.id: record.split for record in dataset.get_data("records", limit=None)}
    images = dataset.get_data("images", limit=None)
    assert len(images) == len(splits)
    return {image.record_id: (image.logical_name, splits[image.record_id]) for image in images}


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
        source = _folder(tmp_path / "source", "image/a.jpg", "dogs/b.jpg", "c.jpg", "clip.mp4", "README.md")

        plan = _analyze(catalogue, source)

        assert plan.report.is_valid
        assert plan.totals.records == 1
        counted = {code: finding.count for code, finding in plan.report.findings.items()}
        assert counted == {"files_outside_views": 2, "files_of_no_view": 2}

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


def test_a_dataset_that_is_not_there_leaves_the_plan_to_the_source(catalogue: Catalogue, tmp_path: Path) -> None:
    plan = _analyze(catalogue, _folder(tmp_path / "source", "left/a.jpg", "right/a.jpg"))

    assert plan.report.is_valid
    assert plan.inferred_schema is not None
    assert set(plan.inferred_schema["views"]) == {"left", "right"}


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


def test_an_empty_dataset_is_whole_from_the_start(catalogue: Catalogue) -> None:
    """Its tables are there before any import, the one of its images included (DATA-54), at the path of its ID."""
    id = create_dataset_of_images(catalogue, "pets")

    dataset = catalogue.open(id)
    assert dataset.path == catalogue.library_dir / id
    assert (dataset.info.record, dataset.info.entity, dataset.info.views) == (Record, Entity, {"image": Image})
    assert dataset.info.mask is CompressedRLE
    assert {"records", "entities", "images", "bboxes", "masks", "multi_paths"} <= set(dataset.info.tables)
    assert all(dataset.open_table(table).count_rows() == 0 for table in dataset.info.tables)
