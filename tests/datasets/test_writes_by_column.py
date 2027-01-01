# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path

import pyarrow as pa
import pytest
from pydantic import create_model

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io.testing import create_dataset, open_dataset
from pixano.datasets.queries import TableQueryBuilder
from pixano.datasets.queries.computed_columns import matching_record_ids
from pixano.datasets.queries.table import as_read, where_as_read
from pixano.features import NDArrayFloat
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

    def test_an_upsert_leaves_a_column_its_rows_lack_as_stored(self, tmp_path: Path):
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

        stale.merge_records({"entities": [Entity(id="ent1", record_id="rec1", parent_id="ent0")]})

        stored = open_dataset(dataset_path).open_table("entities").to_arrow().to_pylist()
        assert {(row["id"], row["parent_id"], row["category"]) for row in stored} == {
            ("ent0", "", "car"),
            ("ent1", "ent0", "car"),
        }


class TestUpsertsOfRowsThatLackAColumn:
    """An import whose source gives some of the attributes, repeated: each upsert, then what the end of it does.

    Lance merged the columns that it got into the rows in place. Once the table was optimized, its index of `id` named
    rows that were gone: editing an object failed, and so did the next import.
    """

    @pytest.fixture
    def dataset(self, tmp_path: Path) -> Dataset:
        texts, numbers = (list[str] | None, None), (list[float] | None, None)
        pet = create_model("Pet", __base__=Entity, category=(str | None, None), tags=texts, vector=numbers)
        dataset = create_dataset(tmp_path / "pets", DatasetInfo(name="pets", record=Record, entity=pet))
        entities = [pet(id=id, record_id="r") for id in ("e0", "e1")]
        dataset.add_records({"records": Record(id="r"), "entities": entities})
        return dataset

    @staticmethod
    def _pet(dataset: Dataset, id: str, **attributes: object) -> Entity:
        assert dataset.info.entity is not None
        return dataset.info.entity(id=id, record_id="r", **attributes)

    @staticmethod
    def _values(dataset: Dataset) -> dict[str, tuple]:
        rows = dataset.open_table("entities").to_arrow().to_pylist()
        assert len({row["id"] for row in rows}) == len(rows)
        return {row["id"]: (row["parent_id"], row["category"], row["tags"], row["vector"]) for row in rows}

    @pytest.mark.parametrize("arrow", [False, True], ids=["rows", "Arrow"])
    def test_the_table_still_takes_edits_and_imports(self, dataset: Dataset, arrow: bool) -> None:
        def upsert(*rows: Entity) -> None:
            dataset.create_scalar_indexes()
            data = pa.Table.from_pylist([row.model_dump() for row in rows]) if arrow else list(rows)
            dataset.merge_records({"entities": data}, check_integrity="none")
            dataset.open_table("entities").optimize()

        dataset.update_data("entities", [self._pet(dataset, "e1", category="cat", tags=["a", "b"], vector=[0.5, 1.5])])
        for turn in range(4):
            upsert(*(Entity(id=f"e{n}", record_id="r", parent_id=f"p{turn}") for n in (2, 1, 0)))
            dataset.update_data("entities", [self._pet(dataset, "e0", parent_id="e1", category=f"dog {turn}")])

            assert self._values(dataset) == {
                "e0": ("e1", f"dog {turn}", None, None),
                "e1": (f"p{turn}", "cat", ["a", "b"], [0.5, 1.5]),
                "e2": (f"p{turn}", None, None, None),
            }
            assert [row.id for row in dataset.get_data("entities", ids=["e1"])] == ["e1"]

    @pytest.mark.parametrize(
        ("type_", "value"),
        [(str, "cat"), (NDArrayFloat, NDArrayFloat(values=[1.0], shape=[1]))],
        ids=["text", "array"],
    )
    def test_a_new_row_without_a_required_column_is_refused(self, tmp_path: Path, type_: type, value: object) -> None:
        pet = create_model("Pet", __base__=Entity, trait=(type_, ...))
        dataset = create_dataset(tmp_path / "pets", DatasetInfo(name="pets", record=Record, entity=pet))
        dataset.add_records({"records": Record(id="r"), "entities": pet(id="e0", record_id="r", trait=value)})

        dataset.merge_records({"entities": [Entity(id="e0", record_id="r", parent_id="p")]}, check_integrity="none")
        with pytest.raises(Exception, match="trait.*not provided by the source"):
            dataset.merge_records({"entities": [Entity(id="e1", record_id="r")]}, check_integrity="none")

        assert [(row.id, row.parent_id, row.trait) for row in dataset.get_data("entities")] == [("e0", "p", value)]

    def test_an_array_that_the_rows_lack_has_no_value(self, tmp_path: Path) -> None:
        pet = create_model("Pet", __base__=Entity, embedding=(NDArrayFloat | None, None))
        dataset = create_dataset(tmp_path / "pets", DatasetInfo(name="pets", record=Record, entity=pet))
        array = NDArrayFloat(values=[1.0, 2.0], shape=[2])
        dataset.add_records({"records": Record(id="r"), "entities": pet(id="e0", record_id="r", embedding=array)})

        for turn in range(4):
            dataset.create_scalar_indexes()
            rows = [Entity(id=id, record_id="r", parent_id=f"p{turn}") for id in ("e1", "e0")]
            dataset.merge_records({"entities": rows}, check_integrity="none")
            dataset.open_table("entities").optimize()

            entities = dataset.get_data("entities", ids=["e0", "e1"])
            assert {row.id: (row.parent_id, row.embedding) for row in entities} == {
                "e0": (f"p{turn}", array),
                "e1": (f"p{turn}", None),
            }
            dataset.update_data("entities", entities, raise_or_warn="none")


class TestAnArrayWithoutAValue:
    """The files of LanceDB have no null for a structure: they keep an array without values nor shape."""

    ARRAY = NDArrayFloat(values=[1.0, 2.0], shape=[2])

    @pytest.fixture
    def dataset(self, tmp_path: Path) -> Dataset:
        optional = (NDArrayFloat | None, None)
        site = create_model("Site", __base__=Record, embedding=optional)
        pet = create_model("Pet", __base__=Entity, embedding=optional)
        dataset = create_dataset(tmp_path / "pets", DatasetInfo(name="pets", record=site, entity=pet))
        dataset.add_records(
            {
                "records": [site(id="r0"), site(id="r1", embedding=self.ARRAY)],
                "entities": [pet(id="e0", record_id="r0"), pet(id="e1", record_id="r1", embedding=self.ARRAY)],
            }
        )
        return dataset

    @pytest.mark.parametrize("table", ["records", "entities"])
    def test_it_is_read_as_null(self, dataset: Dataset, table: str) -> None:
        def query() -> TableQueryBuilder:
            return TableQueryBuilder(dataset.open_table(table))

        array = self.ARRAY.model_dump()
        assert [row.embedding for row in dataset.get_data(table)] == [None, self.ARRAY]
        assert [row["embedding"] for row in query().select(["embedding"]).to_list()] == [None, array]
        assert [row["embedding"] for row in query().order_by("id", descending=True).to_list()] == [array, None]
        assert query().select(["embedding"]).to_arrow().column("embedding").null_count == 1

    @pytest.mark.parametrize("write", ["add_data", "add_records", "merge_records", "update_data", "arrow", "no type"])
    def test_every_write_takes_it(self, dataset: Dataset, write: str) -> None:
        """LanceDB refuses a null array in the format of its files."""
        assert dataset.info.entity is not None
        rows = [dataset.info.entity(id="e1", record_id="r1"), dataset.info.entity(id="e2", record_id="r1")]
        if write in ("add_data", "add_records"):
            del rows[0]  # it is stored
        if write in ("add_data", "update_data"):
            getattr(dataset, write)("entities", rows)
        elif write in ("arrow", "no type"):
            schema = dataset.open_table("entities").schema if write == "arrow" else None
            data = pa.Table.from_pylist([row.model_dump() for row in rows], schema)
            dataset.merge_records({"entities": data}, check_integrity="none")
        else:
            getattr(dataset, write)({"entities": rows})

        of_first = self.ARRAY if write in ("add_data", "add_records") else None
        assert {row.id: row.embedding for row in dataset.get_data("entities")} == {
            "e0": None,
            "e1": of_first,
            "e2": None,
        }

    @pytest.mark.parametrize("attribute", ["embedding", "vector"])
    def test_rows_with_a_field_that_the_table_lacks_are_refused(self, tmp_path: Path, attribute: str) -> None:
        kind = NDArrayFloat | None if attribute == "embedding" else list[float] | None
        pet = create_model("Pet", __base__=Entity, **{attribute: (kind, None)})
        dataset = create_dataset(tmp_path / "other", DatasetInfo(name="other", record=Record, entity=pet))
        row = create_model("More", __base__=pet, extra=(str, "x"))(id="e", record_id="r")

        for write in (dataset.add_records, dataset.merge_records):
            with pytest.raises(ValueError, match="extra"):
                write({"entities": [row]}, check_integrity="none")

        assert dataset.count_rows_where("entities") == 0

    @pytest.mark.parametrize(
        ("where", "ids"),
        [
            ("embedding IS NULL", ["0"]),
            ("embedding IS NOT NULL", ["1"]),
            ("NOT(embedding)is  null", ["1"]),
            ("Embedding IS /* it's */ NOT -- )\n NULL", ["1"]),
            ("((`embedding` )) IS NULL AND id LIKE '%0'", ["0"]),
            ("id LIKE '%1' OR(embedding IS NULL)", ["0", "1"]),
            ("(embedding.shape) IS NULL", ["0"]),
            ("embedding['values'] IS NOT NULL", ["1"]),
            ("NOT ((EMBEDDING).values) IS NULL", ["1"]),
            ('"embedding" IS NULL', ["0"]),
            ('embedding."shape" IS NULL', ["0"]),
            ("NULL IS DISTINCT FROM embedding", ["1"]),
            ("embedding.`shape` IS NULL", ["0"]),
            ("array_length(embedding.values) IS NULL", ["0"]),
            ("array_length( embedding . values ) = 2", ["1"]),
            ("array_length(`embedding`['values']) = 0 OR id LIKE '%1'", ["1"]),
            ("coalesce(embedding, embedding) IS NULL", ["0"]),
            ("embedding.shape[1] IS NULL", ["0"]),
            (
                "coalesce(CASE WHEN id LIKE '%0' THEN embedding WHEN id LIKE '%1' THEN embedding END, NULL) IS NULL",
                ["0"],
            ),
            ("embedding.shape[1] = 2 AND embedding.values[2] > 1.5", ["1"]),
            ("2 IN (embedding.shape[1], 9)", ["1"]),
            ("embedding.shape[1]=2or embedding IS NULL", ["0", "1"]),
            ("array_contains(ARRAY[embedding.values[2], 9], embedding.values[2])", ["1"]),
            ("id != 'embedding IS NULL'", ["0", "1"]),
            ("id = 'it''s' OR embedding IS NULL", ["0"]),
        ],
    )
    def test_a_condition_takes_it_as_null(self, dataset: Dataset, where: str, ids: list[str]) -> None:
        for table in ("records", "entities"):
            of_table = [f"{table[0]}{number}" for number in ids]
            assert [row.id for row in dataset.get_data(table, where=where)] == of_table
            assert dataset.count_rows_where(table, where) == len(ids)
            assert sorted(dataset.get_all_ids(table, where=where)) == of_table
        assert matching_record_ids(dataset, where, None) == [f"r{number}" for number in ids]
        assert dataset.get_neighbors(f"r{ids[0]}", where=where)["total"] == len(ids)

    @pytest.mark.parametrize("table", ["records", "entities"])
    def test_a_condition_takes_a_column_that_the_files_lack_as_null(self, dataset: Dataset, table: str) -> None:
        """As an import leaves it, when it gives no value to the attribute."""
        held = dataset.open_table(table)
        row = held.search(None).limit(1).to_arrow().drop_columns(["embedding"])
        held.add(row.set_column(row.schema.get_field_index("id"), held.schema.field("id"), [["without"]]))

        assert [row.id for row in dataset.get_data(table, where="embedding IS NULL")] == [f"{table[0]}0", "without"]
        assert dataset.count_rows_where(table, "embedding IS NULL") == 2
        assert dataset.count_rows_where(table, "embedding IS NOT NULL") == 1

    def test_a_condition_can_name_a_column_in_another_case(self, tmp_path: Path) -> None:
        pet = create_model("Pet", __base__=Entity, Vec=(NDArrayFloat | None, None))
        dataset = create_dataset(tmp_path / "pets", DatasetInfo(name="pets", record=Record, entity=pet))
        dataset.add_records({"records": Record(id="r"), "entities": [pet(id="none", record_id="r")]})
        dataset.add_records({"entities": [pet(id="some", record_id="r", Vec=self.ARRAY)]})

        for where in ("vec IS NULL", "VEC IS NULL", "`Vec` IS NULL"):
            assert [row.id for row in dataset.get_data("entities", where=where)] == ["none"]

    def test_it_is_kept_where_the_files_of_the_table_lack_it(self, dataset: Dataset) -> None:
        """An import of an earlier release wrote the columns of its rows only."""
        table, kind = dataset.open_table("entities"), dataset.info.entity
        others = [name for name in table.schema.names if name != "embedding"]
        row = table.search(None).select(others).limit(1).to_arrow()
        row = row.set_column(row.schema.get_field_index("id"), table.schema.field("id"), [["e2"]])
        table.add(row)
        assert table.to_arrow().column("embedding").null_count == 1
        record_id = row.column("record_id")[0].as_py()

        dataset.merge_records(
            {"entities": [kind(id=id, record_id=record_id) for id in ("e1", "e2")]}, keep_attributes=True
        )

        assert {row.id: row.embedding for row in dataset.get_data("entities")} == {
            "e0": None,
            "e1": self.ARRAY,
            "e2": None,
        }

    @staticmethod
    def _where_a_column_is(name: str) -> list[tuple[str, list[str]]]:
        return [
            (f"{name} IS NULL", ["e0"]),
            (f"{name.upper()} is not null", ["e1"]),
            (f"not {name} is null", ["e1"]),
            (f"not ({name} is null) or size is null and {name} is null", ["e0", "e1"]),
            (f"size >= 2 and array_length({name}.values) = 2", ["e1"]),
            (f"coalesce(case when {name} is null then true else {name}.shape[1] = 3 end, false)", ["e0"]),
        ]

    @pytest.mark.parametrize(
        "name", ["or", "null", "Is", "double", "bigint", "date", "case", "unsigned", "in", "Array"]
    )
    def test_an_array_can_have_the_name_of_a_word_of_sql(self, tmp_path: Path, name: str) -> None:
        """As in LanceDB, its place tells the column from the word. For `null`, only the quotes do."""
        pet = create_model("Pet", __base__=Entity, size=(float | None, None), **{name: (NDArrayFloat | None, None)})
        dataset = create_dataset(tmp_path / "pets", DatasetInfo(name="pets", record=Record, entity=pet))
        rows = [pet(id="e0", record_id="r"), pet(id="e1", record_id="r", size=2.0, **{name: self.ARRAY})]
        dataset.add_records({"records": Record(id="r"), "entities": rows})

        for where, ids in (
            ("id = 'e0' or id = 'e1'", ["e0", "e1"]),
            ("size is null", ["e0"]),
            ("cast(size as double) = 2", ["e1"]),
            ("cast(size as bigint unsigned) = 2", ["e1"]),
            ("size::bigint = 2", ["e1"]),
            ("size in (2) and size != -1 and not size is null", ["e1"]),
            ("coalesce(case when size is null then id = 'e0' else false end, false)", ["e0"]),
            ("date '2020-01-02' > date '2020-01-01'", ["e0", "e1"]),
            (f"id = '{name}'", []),
            ("coalesce(size, null) is null", ["e0"]),
            ("array_contains(ARRAY['e0', 'e2'], id) and array_length(array[1, 2]) = 2", ["e0"]),
            (f"`{name}` IS NULL", ["e0"]),
            (f'"{name}" IS NULL', ["e0"]),
            *([] if name == "null" else self._where_a_column_is(name)),
        ):
            assert [row.id for row in dataset.get_data("entities", where=where)] == ids

    @pytest.mark.parametrize("half", [{"values": [3.0], "shape": []}, {"values": [], "shape": [0]}])
    def test_a_condition_does_not_take_half_an_array_as_null(self, dataset: Dataset, half: dict[str, list]) -> None:
        held = dataset.open_table("entities")
        row = held.search(None).limit(1).to_arrow()
        broken = pa.array([half], held.schema.field("embedding").type)
        row = row.set_column(row.schema.get_field_index("id"), held.schema.field("id"), [["broken"]])
        held.add(row.set_column(row.schema.get_field_index("embedding"), held.schema.field("embedding"), broken))

        assert dataset.get_all_ids("entities", where="embedding IS NULL") == ["e0"]
        assert sorted(dataset.get_all_ids("entities", where="embedding IS NOT NULL")) == ["broken", "e1"]

    @pytest.mark.parametrize(
        "where",
        [
            "id IS NULL",
            "id = 'embedding' -- embedding",
            "other.embedding IS NULL",
            "embedding(id) IS NULL",
            "shape IS NULL",
            "`Embedding` IS NULL",
            '"Embedding" IS NULL',
            "IS NULL",
        ],
    )
    def test_no_other_condition_is_changed(self, dataset: Dataset, where: str) -> None:
        assert where_as_read(where, dataset.open_table("entities").schema) == where

    def test_values_without_a_shape_are_not_null(self) -> None:
        """No array is like this either, but it says something: its reader fails, and nothing hides it."""
        broken = {"values": [1.0], "shape": []}
        rows = pa.table({"embedding": [broken, {"values": [], "shape": []}, None]})

        assert as_read(rows).column("embedding").to_pylist() == [broken, None, None]

    def test_an_edit_takes_and_gives_a_value(self, dataset: Dataset) -> None:
        first, second = dataset.get_data("entities")
        first.embedding, second.embedding = self.ARRAY, None

        dataset.update_data("entities", [first, second])

        assert {row.id: row.embedding for row in dataset.get_data("entities")} == {"e0": self.ARRAY, "e1": None}


class TestValuesOfAnotherType:
    """The rows of an import can have other types than the table. What it stores does not depend on their columns."""

    #: The attributes of the table beside `value`, and those of the rows, `value` last.
    COLUMNS = [
        pytest.param({}, {}, id="the same"),
        pytest.param({"note": (str | None, None)}, {"note": (str | None, None)}, id="in another order"),
        pytest.param({"note": (str | None, None)}, {}, id="one missing"),
        pytest.param({"vector": (list[float] | None, None)}, {"vector": (list[float] | None, None)}, id="a vector"),
    ]

    @pytest.mark.parametrize(("stored", "given"), COLUMNS)
    @pytest.mark.parametrize(
        ("column", "value", "result"),
        [(int, 7.5, None), (list[str], "cat", None), (int, 7.0, 7), (str, 12, "12"), (int, True, 1)],
    )
    def test_they_are_cast_or_refused(
        self, tmp_path: Path, stored: dict, given: dict, column: type, value: object, result: object
    ) -> None:
        pet = create_model("Pet", __base__=Entity, value=(column | None, None), **stored)
        row = create_model("Row", __base__=Entity, **given, value=(type(value) | None, None))
        dataset = create_dataset(tmp_path / "pets", DatasetInfo(name="pets", record=Record, entity=pet))
        dataset.add_records({"records": Record(id="r")})

        def upsert() -> None:
            dataset.merge_records({"entities": [row(id="e", record_id="r", value=value)]}, check_integrity="none")

        if result is None:
            with pytest.raises(Exception, match="lance|pyarrow"):  # each in its own words
                upsert()
        else:
            upsert()
        rows = dataset.open_table("entities").to_arrow().to_pylist()
        assert [item["value"] for item in rows] == ([] if result is None else [result])
