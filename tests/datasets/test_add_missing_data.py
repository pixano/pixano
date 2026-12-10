# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A write that only adds: the rows whose id a table does not hold yet.

A job that may run a chunk twice writes through it. Whatever the second run says, what the first one
wrote, and what a person did to it since, stays as it is.
"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.locking import mutation_token
from pixano.datasets.utils.errors import DatasetAccessError, DatasetBusyError, DatasetIntegrityError
from pixano.schemas import BBox, Entity, Image, Record


@pytest.fixture
def dataset(tmp_path: Path) -> Dataset:
    created = Dataset.create(
        tmp_path / "ds", DatasetInfo(name="ds", record=Record, entity=Entity, bbox=BBox, views={"image": Image})
    )
    created.add_records({"records": Record(id="rec1"), "entities": Entity(id="ent1", record_id="rec1")})
    return created


def _box(box_id: str, size: float = 1.0, **fields: Any) -> BBox:
    return BBox(
        id=box_id,
        coords=[0.0, 0.0, size, size],
        format="xywh",
        is_normalized=True,
        **{"record_id": "rec1", "entity_id": "ent1", **fields},
    )


def _sizes(dataset: Dataset) -> dict[str, float]:
    """The boxes the dataset holds, read through an instance opened now, with the size that tells them apart."""
    return {box.id: box.coords[2] for box in Dataset(dataset.path).get_data("bboxes")}


class TestOnlyAdds:
    def test_a_table_gains_the_rows_it_does_not_hold(self, dataset: Dataset):
        dataset.add_missing_data("bboxes", [_box("a", 0.5)])

        added = dataset.add_missing_data("bboxes", [_box("a", 0.9), _box("b", 0.25)])

        assert [box.id for box in added] == ["b"]
        assert _sizes(dataset) == {"a": 0.5, "b": 0.25}

    def test_a_row_a_person_changed_since_stays_as_they_left_it(self, dataset: Dataset):
        dataset.add_missing_data("bboxes", [_box("a", source_type="model", review_status="pending")])
        (box,) = dataset.get_data("bboxes", ids=["a"])
        dataset.update_data("bboxes", [box.model_copy(update={"review_status": "accepted", "coords": [0, 0, 0.5, 1]})])
        (accepted,) = Dataset(dataset.path).get_data("bboxes", ids=["a"])

        dataset.add_missing_data("bboxes", [_box("a", source_type="model", review_status="pending")])

        assert Dataset(dataset.path).get_data("bboxes", ids=["a"]) == [accepted]

    def test_the_same_data_twice_adds_nothing_not_even_a_version(self, dataset: Dataset):
        dataset.add_missing_data("bboxes", [_box("a"), _box("b")])
        version = Dataset(dataset.path).open_table("bboxes").version

        assert dataset.add_missing_data("bboxes", [_box("a"), _box("b")]) == []

        assert Dataset(dataset.path).open_table("bboxes").version == version

    def test_nothing_to_add_is_nothing_to_do(self, dataset: Dataset):
        assert dataset.add_missing_data("bboxes", []) == []

    def test_a_row_is_found_through_an_index_and_past_it(self, dataset: Dataset):
        """An import indexes `id`; the rows written since are in no index."""
        dataset.add_missing_data("bboxes", [_box(f"a{n}", 0.5) for n in range(20)])
        dataset.create_scalar_indexes()
        dataset.add_missing_data("bboxes", [_box("b", 0.5)])

        added = dataset.add_missing_data("bboxes", [_box("a7"), _box("b"), _box("c")])

        assert [box.id for box in added] == ["c"]
        assert _sizes(dataset) == {**{f"a{n}": 0.5 for n in range(20)}, "b": 0.5, "c": 1.0}

    def test_the_timestamps_are_those_of_the_addition(self, dataset: Dataset):
        dataset.add_missing_data("records", [Record(id="rec2")])
        (stored,) = dataset.get_data("records", ids=["rec2"])

        dataset.add_missing_data("records", [Record(id="rec2")])

        assert dataset.get_data("records", ids=["rec2"]) == [stored]
        assert stored.created_at == stored.updated_at


class TestWhatItRefuses:
    """The checks `update_data` makes, on the rows to add."""

    @pytest.mark.parametrize(
        ("rows", "refusal"),
        [
            pytest.param([_box("a", entity_id="gone")], "'entity_id'='gone'", id="an entity that does not exist"),
            pytest.param([_box("a", record_id="gone")], "'record_id'='gone'", id="a record that does not exist"),
            pytest.param([_box("a"), _box("a", 0.5)], "Duplicate id 'a'", id="one id for two rows"),
            pytest.param([_box("")], "Missing id", id="no id"),
        ],
    )
    def test_nothing_is_written_when_a_row_to_add_is_wrong(
        self, dataset: Dataset, rows: list[BBox], refusal: str
    ) -> None:
        with pytest.raises(DatasetIntegrityError, match=refusal):
            dataset.add_missing_data("bboxes", [_box("right"), *rows])

        assert _sizes(dataset) == {}

    def test_a_row_held_already_is_not_checked(self, dataset: Dataset):
        """Its entity was deleted since: the row is not written, so it has nothing to answer for."""
        dataset.add_missing_data("bboxes", [_box("a", 0.5)])
        dataset.delete_data("entities", ["ent1"])

        assert dataset.add_missing_data("bboxes", [_box("a")]) == []

        assert _sizes(dataset) == {"a": 0.5}

    def test_rows_of_another_type_are_refused(self, dataset: Dataset):
        with pytest.raises(DatasetAccessError, match="table type"):
            dataset.add_missing_data("bboxes", [Entity(id="a", record_id="rec1")])


class TestAsAnyOtherWrite:
    """The lock, the handles and the caches of every mutation of a dataset."""

    def test_what_another_instance_wrote_since_is_seen(self, dataset: Dataset):
        """The worker keeps its dataset open: its handles stay on the version they opened."""
        worker = Dataset(dataset.path)
        assert worker.get_data("bboxes") == []
        dataset.add_missing_data("bboxes", [_box("a", 0.5)])

        assert worker.add_missing_data("bboxes", [_box("a")]) == []

        assert _sizes(dataset) == {"a": 0.5}

    def test_a_dataset_someone_else_writes_refuses_it(self, dataset: Dataset):
        with dataset.write_lock(), ThreadPoolExecutor(max_workers=1) as elsewhere:
            write = elsewhere.submit(Dataset(dataset.path).add_missing_data, "bboxes", [_box("a")])
            with pytest.raises(DatasetBusyError):
                write.result(timeout=10)

        assert _sizes(dataset) == {}

    def test_it_ends_the_rollback_of_an_earlier_import(self, dataset: Dataset):
        before = mutation_token(dataset.path)

        dataset.add_missing_data("bboxes", [_box("a")])

        assert mutation_token(dataset.path) != before

    def test_the_records_added_are_counted(self, dataset: Dataset):
        assert dataset.num_rows == 1

        dataset.add_missing_data("records", [Record(id="rec1"), Record(id="rec2")])

        assert dataset.num_rows == 2
