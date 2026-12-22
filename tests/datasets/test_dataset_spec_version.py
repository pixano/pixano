# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A dataset is at the layout version of the release that makes it, and a release opens no other (DATA-65).

Below them, the writes into a table that stores a column at its end, or lacks one.
"""

import json
from pathlib import Path

import pytest

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.utils.errors import DatasetSpecVersionError
from pixano.schemas import BBox, Entity, Image, Record
from tests.fixtures.spec_version import OTHER_LAYOUTS, files_of, refusal, set_spec_version


def _make_bbox_dataset(path: Path, dataset_id: str = "") -> Dataset:
    info = DatasetInfo(id=dataset_id, name="bbox_ds", record=Record, views={"image": Image}, bbox=BBox)
    dataset = Dataset.create(path, info)
    dataset.add_records(
        {
            "records": Record(id="rec1"),
            "images": Image(id="img1", record_id="rec1", logical_name="image", uri="a.jpg", width=8, height=8),
            "bboxes": BBox(
                id="box1", record_id="rec1", view_id="img1", coords=[0, 0, 1, 1], format="xyxy", is_normalized=True
            ),
        },
        check_integrity="none",
    )
    return dataset


class TestANewDataset:
    def test_is_at_the_layout_of_this_release_whatever_its_info_says(self, tmp_path: Path):
        info = DatasetInfo(name="bbox_ds", record=Record, views={"image": Image}, bbox=BBox, spec_version=4)

        dataset = Dataset.create(tmp_path / "bbox_ds", info)

        assert Dataset._CURRENT_SPEC_VERSION == 5
        assert dataset.info.spec_version == 5
        assert json.loads((dataset.path / Dataset._INFO_FILE).read_text(encoding="utf-8"))["spec_version"] == 5


class TestADatasetOfAnotherLayout:
    """Older or newer, it is neither opened, written nor migrated, and the error says what to do.

    A newer layout may describe what this release knows nothing of: it is refused for its version alone.
    """

    @pytest.mark.parametrize("spec_version,readable", OTHER_LAYOUTS)
    def test_is_refused_and_nothing_is_written(self, tmp_path: Path, spec_version: int | None, readable: bool):
        library = tmp_path / "library"
        dataset_dir = _make_bbox_dataset(library / "bbox_ds").path
        set_spec_version(dataset_dir, spec_version, readable)
        before = files_of(library)

        with pytest.raises(DatasetSpecVersionError) as refused:
            Dataset(dataset_dir)

        assert str(refused.value) == refusal(dataset_dir, spec_version)
        assert refused.value.spec_version == (1 if spec_version is None else spec_version)
        assert refused.value.expected == Dataset._CURRENT_SPEC_VERSION
        # Its lock file included: the refusal comes before any lock.
        assert files_of(library) == before

    @pytest.mark.parametrize("spec_version,readable", OTHER_LAYOUTS)
    @pytest.mark.parametrize("named_after_its_folder", [True, False], ids=["by-folder", "by-scan"])
    def test_finding_it_refuses_it_and_still_finds_the_others(
        self, tmp_path: Path, spec_version: int | None, readable: bool, named_after_its_folder: bool
    ):
        """By its folder, or by a scan of the library, as for a real ID, which no folder is named after."""
        library = tmp_path / "library"
        current_id, other_id = ("current", "other") if named_after_its_folder else ("id-of-current", "id-of-other")
        _make_bbox_dataset(library / "current", dataset_id=current_id)
        other = _make_bbox_dataset(library / "other", dataset_id=other_id).path
        set_spec_version(other, spec_version, readable)

        for find in (Dataset.find, DatasetInfo.load_id):
            with pytest.raises(DatasetSpecVersionError) as refused:
                find(other_id, library)
            assert str(refused.value) == refusal(other, spec_version)

        assert Dataset.find(current_id, library).info.spec_version == Dataset._CURRENT_SPEC_VERSION
        assert DatasetInfo.load_id(current_id, library).spec_version == Dataset._CURRENT_SPEC_VERSION
        # A scan that meets it on the way is not refused for it.
        for find in (Dataset.find, DatasetInfo.load_id):
            with pytest.raises(FileNotFoundError):
                find("unknown", library)


class TestUpsertsIntoATableThatStoresAColumnAtItsEnd:
    def test_survive_an_index_rebuilt_after_the_column_was_added(self, tmp_path: Path):
        """A column added to a table that exists sits at the end of the Lance schema.

        The pydantic schema declares ``review_status`` after ``view_id``; once the ``id`` index
        covers fragments written in pydantic order, ``merge_insert`` failed with "fragment id
        does not exist". Seen on a dataset whose boxes gained the column after their import
        (imports build the index), opened, edited, then compacted — which the worker's writer
        does every 64 writes.
        """
        dataset_path = tmp_path / "bbox_ds"
        _make_bbox_dataset(dataset_path)
        table = Dataset(dataset_path).open_table("bboxes")
        table.drop_columns(["review_status"])
        table.add_columns({"review_status": "''"})
        dataset = Dataset(dataset_path)
        assert dataset.open_table("bboxes").schema.names[-1] == "review_status"
        dataset.create_scalar_indexes()

        def edit(box_id: str, size: float) -> None:
            box = dataset.get_data("bboxes", ids=[box_id])[0]
            box.coords = [0, 0, size, size]
            dataset.update_data("bboxes", [box], raise_or_warn="none")

        edit("box1", 0.5)
        dataset.update_data(
            "bboxes",
            [
                BBox(
                    id="box2", record_id="rec1", view_id="img1", coords=[0, 0, 1, 1], format="xyxy", is_normalized=True
                )
            ],
            raise_or_warn="none",
        )
        dataset.open_table("bboxes").optimize()
        edit("box1", 0.6)
        edit("box2", 0.7)

        sizes = {box.id: box.coords[2] for box in dataset.get_data("bboxes")}
        assert sizes == pytest.approx({"box1": 0.6, "box2": 0.7})


def _without_the_review_status_column(path: Path) -> Dataset:
    """The dataset opened once its boxes' table lost the review status column that their schema declares."""
    Dataset(path).open_table("bboxes").drop_columns(["review_status"])
    dataset = Dataset(path)
    assert "review_status" not in dataset.open_table("bboxes").schema.names
    return dataset


def _accepted_box() -> BBox:
    """The box the dataset holds, with a review status and new coordinates that show whether it was written."""
    return BBox(
        id="box1",
        record_id="rec1",
        view_id="img1",
        coords=[0, 0, 0.5, 0.5],
        format="xyxy",
        is_normalized=True,
        source_type="model",
        review_status="accepted",
    )


class TestWritesNamingAColumnTheTableLacks:
    """A write is refused, not trimmed, when the table lacks a column.

    Rebuilding the rows against the table's schema would drop it instead: a review status sent
    would be answered as stored, and lost.
    """

    def test_update_data_refuses_a_status_the_table_cannot_store(self, tmp_path: Path):
        dataset_path = tmp_path / "bbox_ds"
        _make_bbox_dataset(dataset_path)
        dataset = _without_the_review_status_column(dataset_path)

        with pytest.raises(ValueError, match="Field 'review_status' not found in target schema"):
            dataset.update_data("bboxes", [_accepted_box()])

        assert dataset.get_data("bboxes", ids=["box1"])[0].coords == [0, 0, 1, 1]

    def test_an_upsert_refuses_a_status_the_table_cannot_store(self, tmp_path: Path):
        """The import engine's upsert path, `merge_records`, shares the reordering."""
        dataset_path = tmp_path / "bbox_ds"
        _make_bbox_dataset(dataset_path)
        dataset = _without_the_review_status_column(dataset_path)

        with pytest.raises(ValueError, match="Field 'review_status' not found in target schema"):
            dataset.merge_records({"bboxes": [_accepted_box()]})

        assert dataset.get_data("bboxes", ids=["box1"])[0].coords == [0, 0, 1, 1]

    def test_an_upsert_leaves_a_column_its_rows_lack_as_stored(self, tmp_path: Path):
        """A handle that read the entities before another process gave their table a column does not erase it."""
        dataset_path = tmp_path / "entity_ds"
        stale = Dataset.create(dataset_path, DatasetInfo(name="entity_ds", record=Record, entity=Entity))
        stale.add_records(
            {
                "records": Record(id="rec1"),
                "entities": [Entity(id="ent0", record_id="rec1"), Entity(id="ent1", record_id="rec1")],
            }
        )
        Dataset(dataset_path).open_table("entities").add_columns({"category": "'car'"})

        stale.merge_records({"entities": [Entity(id="ent1", record_id="rec1", parent_id="ent0")]})

        stored = Dataset(dataset_path).open_table("entities").to_arrow().to_pylist()
        assert {(row["id"], row["parent_id"], row["category"]) for row in stored} == {
            ("ent0", "", "car"),
            ("ent1", "ent0", "car"),
        }
