# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path

import pytest

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io.testing import create_dataset, open_dataset
from pixano.schemas import BBox, Entity, Image, Record


def _make_bbox_dataset(path: Path) -> Dataset:
    info = DatasetInfo(name="bbox_ds", record=Record, views={"image": Image}, bbox=BBox)
    dataset = create_dataset(path, info)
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

    Rebuilding the rows against the table's schema would drop it instead: a review status sent would
    be answered as stored, and lost.
    """

    def test_update_data_refuses_a_status_the_table_cannot_store(self, tmp_path: Path):
        dataset_path = tmp_path / "bbox_ds"
        _make_bbox_dataset(dataset_path).open_table("bboxes").drop_columns(["review_status"])
        dataset = open_dataset(dataset_path)

        with pytest.raises(ValueError, match="Field 'review_status' not found in target schema"):
            dataset.update_data("bboxes", [_accepted_box()])

        assert dataset.get_data("bboxes", ids=["box1"])[0].coords == [0, 0, 1, 1]

    def test_an_upsert_refuses_a_status_the_table_cannot_store(self, tmp_path: Path):
        """The import engine's upsert path, `merge_records`, shares the reordering."""
        dataset_path = tmp_path / "bbox_ds"
        _make_bbox_dataset(dataset_path).open_table("bboxes").drop_columns(["review_status"])
        dataset = open_dataset(dataset_path)

        with pytest.raises(ValueError, match="Field 'review_status' not found in target schema"):
            dataset.merge_records({"bboxes": [_accepted_box()]})

        assert dataset.get_data("bboxes", ids=["box1"])[0].coords == [0, 0, 1, 1]

    def test_an_upsert_refuses_rows_that_lack_a_column_which_holds_no_null(self, tmp_path: Path):
        """A handle that read the entities before another process gave their table a column does not erase it."""
        dataset_path = tmp_path / "entity_ds"
        stale = create_dataset(dataset_path, DatasetInfo(name="entity_ds", record=Record, entity=Entity))
        stale.add_records(
            {
                "records": Record(id="rec1"),
                "entities": [Entity(id="ent0", record_id="rec1"), Entity(id="ent1", record_id="rec1")],
            }
        )
        open_dataset(dataset_path).open_table("entities").add_columns({"category": "'car'"})

        with pytest.raises(ValueError, match="category"):
            stale.merge_records({"entities": [Entity(id="ent1", record_id="rec1", parent_id="ent0")]})

        stored = open_dataset(dataset_path).open_table("entities").to_arrow().to_pylist()
        assert {(row["id"], row["parent_id"], row["category"]) for row in stored} == {
            ("ent0", "", "car"),
            ("ent1", "", "car"),
        }
