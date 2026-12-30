# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import gc
import weakref
from pathlib import Path

import lancedb
import pyarrow as pa
import pytest
from lancedb.pydantic import LanceModel
from pydantic import create_model

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io.testing import create_dataset, open_dataset
from pixano.datasets.utils.errors import DatasetIntegrityError
from pixano.db import Catalogue
from pixano.schemas import BBox, Entity, Image, PointCloudFrame, Record, SequenceFrame, View
from pixano.schemas.table_names import canonical_table_name_for_schema


def _make_dataset(path: Path) -> Dataset:
    info = DatasetInfo(name="merge_ds", record=Record, entity=Entity, bbox=BBox, views={"image": Image})
    return create_dataset(path, info)


def _payload() -> dict:
    return {
        "records": Record(id="rec1"),
        "images": Image(
            id="img1", record_id="rec1", logical_name="image", uri="images/1.jpg", width=64, height=48, format="JPEG"
        ),
        "entities": Entity(id="ent1", record_id="rec1"),
        "bboxes": BBox(
            id="box1",
            record_id="rec1",
            entity_id="ent1",
            coords=[0.1, 0.1, 0.2, 0.2],
            format="xywh",
            is_normalized=True,
            confidence=1.0,
        ),
    }


def _table_counts(dataset: Dataset) -> dict[str, int]:
    """How many rows each table holds, the empty ones left out."""
    counts = {name: dataset.open_table(name).count_rows() for name in dataset.info.tables}
    return {name: count for name, count in counts.items() if count}


class TestMergeRecords:
    def test_run_twice_is_idempotent(self, tmp_path: Path):
        dataset = _make_dataset(tmp_path / "ds")

        first = dataset.merge_records(_payload(), check_integrity="raise")
        counts_after_first = _table_counts(dataset)
        second = dataset.merge_records(_payload(), check_integrity="raise")

        assert first == second == {"records": 1, "images": 1, "entities": 1, "bboxes": 1}
        assert (
            _table_counts(dataset)
            == counts_after_first
            == {
                "records": 1,
                "images": 1,
                "entities": 1,
                "bboxes": 1,
            }
        )

    def test_upsert_updates_fields_and_preserves_created_at(self, tmp_path: Path):
        dataset = _make_dataset(tmp_path / "ds")
        dataset.merge_records(_payload(), check_integrity="raise")
        record_created_at_before = dataset.get_data("records")[0].created_at

        updated = _payload()
        updated["bboxes"].confidence = 0.5
        dataset.merge_records(updated, check_integrity="raise")

        boxes = dataset.get_data("bboxes")
        assert len(boxes) == 1
        assert boxes[0].confidence == 0.5

        # Timestamps live on the record table: created_at survives the upsert,
        # updated_at moves forward.
        record = dataset.get_data("records")[0]
        assert record.created_at == record_created_at_before
        assert record.updated_at >= record_created_at_before

    @pytest.mark.parametrize("as_arrow", [False, True], ids=["rows", "arrow"])
    def test_large_rows_are_written_in_parts(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, as_arrow: bool
    ) -> None:
        """LanceDB cannot merge more than 100 MB at once."""

        sizes = {name: 900 if name == "c" else 400 for name in "abcdefgh"}

        def images(names: str, content: bytes) -> list[Image]:
            of_record = {"record_id": "rec1", "logical_name": "image"}
            return [Image(id=name, raw_bytes=content * sizes[name], **of_record) for name in names]

        monkeypatch.setattr(Dataset, "_MERGED_AT_ONCE", 1000)
        dataset = _make_dataset(tmp_path / "ds")
        dataset.merge_records({"records": Record(id="rec1"), "images": images("acdf", b"1")})

        for rows in (images("abcdef", b"2"), images("gh", b"2"), images("a", b"3")):
            data = pa.Table.from_pylist([row.model_dump() for row in rows], Image.to_arrow_schema())
            assert dataset.merge_records({"images": data if as_arrow else rows}, check_integrity="none") == {
                "images": len(rows)
            }

        rows = dataset.open_table("images").to_arrow().select(["id", "raw_bytes"]).to_pylist()
        stored = {row["id"]: row["raw_bytes"] for row in rows}
        assert stored == {name: (b"3" if name == "a" else b"2") * size for name, size in sizes.items()}
        assert len(rows) == len(sizes)

    def test_two_rows_of_one_id_are_refused_in_parts_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(Dataset, "_MERGED_AT_ONCE", 100)
        dataset = _make_dataset(tmp_path / "ds")
        image = Image(id="img1", record_id="rec1", logical_name="image", raw_bytes=bytes(400))

        with pytest.raises(ValueError, match="have the same id"):
            dataset.merge_records({"images": [image, image]}, check_integrity="none")

        assert dataset.count_rows_where("images") == 0

    def test_a_row_larger_than_a_merge_can_be_is_added(self, tmp_path: Path) -> None:
        dataset = _make_dataset(tmp_path / "ds")
        dataset.merge_records(_payload())
        dataset.create_scalar_indexes()  # as an import does at its end: LanceDB merges otherwise without them
        image = Image(id="img2", record_id="rec1", logical_name="image", raw_bytes=bytes(110_000_000))

        dataset.merge_records({"images": image}, check_integrity="none")

        assert sorted(dataset.get_all_ids("images")) == ["img1", "img2"]

    def test_dangling_fk_raises(self, tmp_path: Path):
        dataset = _make_dataset(tmp_path / "ds")
        payload = _payload()
        payload["bboxes"].entity_id = "ghost"

        with pytest.raises(DatasetIntegrityError, match="ghost"):
            dataset.merge_records(payload, check_integrity="raise")

    def test_known_ids_ledger_resolves_fks(self, tmp_path: Path):
        dataset = _make_dataset(tmp_path / "ds")
        dataset.merge_records(_payload(), check_integrity="raise")

        # A later flush referencing only already-imported parents, resolved via the ledger.
        late_box = BBox(
            id="box2",
            record_id="rec1",
            entity_id="ent1",
            coords=[0.3, 0.3, 0.1, 0.1],
            format="xywh",
            is_normalized=True,
            confidence=1.0,
        )
        counts = dataset.merge_records(
            {"bboxes": late_box},
            check_integrity="raise",
            known_ids={"records": {"rec1"}, "entities": {"ent1"}},
        )
        assert counts == {"bboxes": 1}
        assert dataset.open_table("bboxes").count_rows() == 2

    def test_arrow_payload_is_validated(self, tmp_path: Path):
        # P3.0 flipped the P0.5 typed refusal: Arrow payloads now validate vectorized.
        dataset = _make_dataset(tmp_path / "ds")
        dangling = pa.record_batch({"id": pa.array(["ent1"]), "record_id": pa.array(["ghost"])})

        with pytest.raises(DatasetIntegrityError, match="ghost"):
            dataset.merge_records({"entities": dangling}, check_integrity="raise")

    def test_arrow_payload_appends_timestamp_columns(self, tmp_path: Path):
        dataset = _make_dataset(tmp_path / "ds")
        arrow_schema = dataset.open_table("records").schema
        subset_schema = pa.schema([f for f in arrow_schema if f.name not in ("created_at", "updated_at")])
        row = Record(id="rec_arrow").model_dump(exclude={"created_at", "updated_at"})
        arrow_table = pa.Table.from_pylist([row], schema=subset_schema)

        counts = dataset.merge_records({"records": arrow_table}, check_integrity="none")

        assert counts == {"records": 1}
        stored = dataset.get_data("records", ids="rec_arrow")
        assert stored is not None
        assert stored.created_at is not None
        assert stored.updated_at is not None

        # Re-merging the same Arrow payload stays idempotent.
        dataset.merge_records({"records": arrow_table}, check_integrity="none")
        assert dataset.open_table("records").count_rows() == 1


class TestATimestamp:
    """The rows of a table that has a time are stored by it. An attribute of this name is no time (DATA-80)."""

    @pytest.mark.parametrize("write", ["add_records", "merge_records"])
    def test_that_of_an_attribute_can_have_no_value(self, tmp_path: Path, write: str) -> None:
        entity = create_model("Pet", __base__=Entity, timestamp=(float | None, None))
        info = DatasetInfo(name="pets", record=Record, entity=entity, views={"image": Image})
        dataset = create_dataset(tmp_path / "ds", info)
        values = {"e0": 2.5, "e1": None, "e2": 1.5}
        rows = [entity(id=id, record_id="r", timestamp=value) for id, value in values.items()]

        getattr(dataset, write)({"records": Record(id="r"), "entities": rows})

        stored = dataset.open_table("entities").to_arrow().to_pylist()
        assert {row["id"]: row["timestamp"] for row in stored} == values

    @pytest.mark.parametrize("schema", [SequenceFrame, PointCloudFrame])
    def test_frames_are_stored_by_time(self, tmp_path: Path, schema: type[View]) -> None:
        info = DatasetInfo(name="clips", record=Record, views={"clip": schema})
        dataset = create_dataset(tmp_path / "ds", info)
        size = {"width": 4, "height": 4, "format": "JPEG"} if schema is SequenceFrame else {}
        frames: list[LanceModel] = [
            schema(id=f"f{n}", record_id="r", logical_name="clip", uri="f", timestamp=2.0 - n, frame_index=n, **size)
            for n in range(3)
        ]
        table = canonical_table_name_for_schema(schema)

        dataset.add_records({"records": Record(id="r"), table: frames})

        stored = dataset.open_table(table).to_arrow().to_pylist()
        assert [row["id"] for row in stored] == ["f2", "f1", "f0"]


class TestCreateScalarIndexes:
    def test_idempotent_index_creation(self, tmp_path: Path):
        dataset = _make_dataset(tmp_path / "ds")
        dataset.merge_records(_payload(), check_integrity="none")

        dataset.create_scalar_indexes()
        dataset.create_scalar_indexes()  # second call must be a no-op

        bbox_indices = list(dataset.open_table("bboxes").list_indices())
        indexed_columns = sorted(column for index in bbox_indices for column in index.columns)
        # every standard filter column present in the schema gets an index
        assert "id" in indexed_columns and "record_id" in indexed_columns
        expected = sorted(
            column for column in Dataset.FILTER_INDEX_COLUMNS if column in dataset.open_table("bboxes").schema.names
        )
        assert indexed_columns == expected

        # Records table has no record_id column: absent columns are skipped.
        record_indices = list(dataset.open_table("records").list_indices())
        record_indexed = sorted(column for index in record_indices for column in index.columns)
        assert "id" in record_indexed and "record_id" not in record_indexed


class TestCacheInvalidation:
    def test_hooks_are_called_and_errors_contained(self):
        calls: list[str] = []

        def hook(dataset_id: str) -> None:
            calls.append(dataset_id)

        def broken_hook(dataset_id: str) -> None:
            raise RuntimeError("boom")

        Dataset.register_cache_invalidation_hook(hook)
        Dataset.register_cache_invalidation_hook(broken_hook)
        try:
            Dataset.invalidate_caches("ds42")
        finally:
            Dataset._cache_invalidation_hooks.remove(hook)
            Dataset._cache_invalidation_hooks.remove(broken_hook)

        assert calls == ["ds42"]

    def test_api_dataset_cache_hook(self):
        from pixano.api.routers import _deps

        catalogue = Catalogue(object(), Path("library"))  # type: ignore[arg-type]
        opened = {"ds1": object(), "ds2": object()}
        _deps._dataset_cache[catalogue] = opened  # type: ignore[assignment]
        try:
            Dataset.invalidate_caches("ds1")
            assert set(opened) == {"ds2"}
        finally:
            _deps._dataset_cache.clear()

    def test_the_api_keeps_no_dataset_of_an_app_that_is_gone(self):
        from pixano.api.routers import _deps

        catalogue = Catalogue(object(), Path("library"))  # type: ignore[arg-type]
        _deps._dataset_cache[catalogue] = {}
        gone = weakref.ref(catalogue)
        del catalogue
        gc.collect()

        assert gone() is None


class TestValidateBatchFkLookup:
    def test_fk_lookup_override(self, tmp_path: Path):
        from pixano.datasets.utils.integrity import validate_batch

        dataset = _make_dataset(tmp_path / "ds")
        ghost_box = BBox(
            id="boxg",
            record_id="recg",
            entity_id="entg",
            coords=[0.1, 0.1, 0.2, 0.2],
            format="xywh",
            is_normalized=True,
            confidence=1.0,
        )

        # Ledger says the parents exist: no error despite an empty DB.
        validate_batch(
            "bboxes",
            [ghost_box],
            {},
            dataset,
            raise_or_warn="raise",
            fk_lookup=lambda table, values: dict.fromkeys(values, True),
        )

        # Ledger says they don't: same call fails.
        with pytest.raises(DatasetIntegrityError):
            validate_batch(
                "bboxes",
                [ghost_box],
                {},
                dataset,
                raise_or_warn="raise",
                fk_lookup=lambda table, values: dict.fromkeys(values, False),
            )


class TestFeaturesValuesBridges:
    def test_add_constraint_on_records_table(self, tmp_path: Path):
        dataset = _make_dataset(tmp_path / "ds")
        dataset.add_constraint("records", "status", ["new", "validated"])

        constraints = dataset.features_values.records["records"]
        assert constraints[0].name == "status"
        reopened = open_dataset(tmp_path / "ds")
        assert reopened.features_values.records["records"][0].values == ["new", "validated"]


class TestAListNamedVector:
    """LanceDB takes a column of this name for an embedding. An attribute can have it (DATA-80)."""

    ROWS: dict[str, list[float] | None] = {"none": None, "one": [0.5], "empty": [], "nan": [float("nan"), 2.0]}

    @pytest.fixture
    def dataset(self, tmp_path: Path) -> Dataset:
        entity = create_model("Thing", __base__=Entity, vector=(list[float] | None, None))
        info = DatasetInfo(name="lists", record=Record, entity=entity, views={"image": Image})
        dataset = create_dataset(tmp_path / "ds", info)
        dataset.add_records({"records": [Record(id="rec1")]})
        return dataset

    @pytest.mark.parametrize("write", ["add_data", "add_records", "merge_records", "update_data", "arrow"])
    @pytest.mark.parametrize("extended", [False, True], ids=["as made", "with a column added since"])
    def test_every_write_stores_it_as_given(self, dataset: Dataset, write: str, extended: bool) -> None:
        if extended:
            dataset.ensure_entity_text_field("category")
        rows = [dataset.info.entity(id=id, record_id="rec1", vector=value) for id, value in self.ROWS.items()]

        if write in ("add_data", "update_data"):
            getattr(dataset, write)("entities", rows)
        elif write == "arrow":
            schema = dataset.open_table("entities").schema
            # A slice, as a reader of batches gives: its first list does not begin at the first number.
            before = dataset.info.entity(id="before", record_id="rec1", vector=[9.0, 9.0])
            table = pa.Table.from_pylist([row.model_dump() for row in [before, *rows]], schema=schema)
            dataset.merge_records({"entities": table.slice(1)})
        else:
            getattr(dataset, write)({"entities": rows})

        stored = {row.id: row.vector for row in dataset.get_data("entities", limit=None)}
        assert repr(stored) == repr({id: self.ROWS[id] for id in stored}) and set(stored) == set(self.ROWS)

    def test_an_embedding_is_still_checked(self, tmp_path: Path) -> None:
        """Its vectors all have the length of its table."""
        table = lancedb.connect(tmp_path).create_table("e", schema=pa.schema([("vector", pa.list_(pa.float32(), 2))]))
        rows = pa.table({"vector": pa.array([[1.0]], pa.list_(pa.float32()))})

        assert Dataset.as_plain_lists(table, rows) is rows
