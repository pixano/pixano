# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The rows that describe a dataset, on each engine: written and read whole (DATA-33, DATA-43)."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from pydantic import create_model
from sqlalchemy import Connection, event, select

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.dataset_features_values import Constraint, DatasetFeaturesValues
from pixano.datasets.dataset_schema import _serialize_table_schema
from pixano.datasets.description import Description
from pixano.datasets.embedding_spaces import EmbeddingSpace, EmbeddingSpaces
from pixano.datasets.import_record import ImportRecord
from pixano.datasets.utils.errors import DatasetBusyError, DatasetReplacedError
from pixano.datasets.workspaces import WorkspaceType
from pixano.db import Catalogue, Database, set_up_database
from pixano.db.descriptions import read_description
from pixano.db.tables import Base, EmbeddingSpaceRow
from pixano.schemas import BBox, Entity, Image, Record, Video
from pixano.statistics.computed import ComputedStatistic
from pixano.statistics.definitions import StatisticChoices, StatisticLevel, StatisticMeasure, define_statistic


LABELLED = create_model("LabelledEntity", __base__=Entity, category=(str, ""), count=(int, 3))


@pytest.fixture
def database(database_url: str) -> Iterator[Database]:
    made = Database(database_url, create=True)
    set_up_database(made)
    made.close()
    opened = Database(database_url)
    yield opened
    opened.close()


@pytest.fixture
def catalogue(database: Database, tmp_path: Path) -> Catalogue:
    library = tmp_path / "library"
    library.mkdir()
    return Catalogue(database, library)


@pytest.fixture
def dataset(catalogue: Catalogue) -> Dataset:
    info = DatasetInfo(
        id="ds",
        name="pets",
        description="Cats, and « dogs »",
        size="3 GB",
        workspace=WorkspaceType.VIDEO,
        record=Record,
        entity=LABELLED,
        bbox=BBox,
        views={"front": Image, "back": Image, "all": Video},
    )
    built = Dataset.create(catalogue.library_dir / "ds", info)
    with catalogue.adding(built, "ds"):
        pass
    return catalogue.open("ds")


def _space(model: str, dim: int = 8) -> EmbeddingSpace:
    return EmbeddingSpace(f"{model}-1", f"embeddings_{model}-1", model, "ckpt", dim, "l2", "front", "IVF_SQ")


def _computed(element: str, job_id: str = "job-1") -> ComputedStatistic:
    choices = StatisticChoices(level=StatisticLevel.RECORD, element=element, measure=StatisticMeasure.COUNT)
    return ComputedStatistic(
        definition=define_statistic(choices), job_id=job_id, computed_at=datetime(2026, 12, 25, tzinfo=timezone.utc)
    )


def _full(description: Description) -> Description:
    """The description with something of each kind."""
    return replace(
        description,
        info=description.info.model_copy(update={"statistics": [_computed("bbox"), _computed("entity")]}),
        spaces=EmbeddingSpaces((_space("siglip", 16), _space("clip")), "clip-1"),
        constraints=DatasetFeaturesValues(
            records={
                "records": [Constraint("split", False, ["val", "train"]), Constraint("comment", True, ["", "x"])]
            },
            entities={"entities": [Constraint("count", True, [3, 1, 2])]},
        ),
    )


def _said(description: Description) -> dict[str, Any]:
    """All that a description says, but for its revision. A schema that is read again is another class."""
    info = description.info
    texts = {"id", "name", "description", "size", "creation_date", "workspace", "storage_mode", "spec_version"}
    return {
        **info.model_dump(include=texts),
        "tables": {name: _serialize_table_schema(schema) for name, schema in info.tables.items()},
        "views": [(name, schema.__name__) for name, schema in info.views.items()],
        "statistics": info.statistics,
        "spaces": description.spaces,
        "constraints": description.constraints,
    }


def _change(dataset: Dataset, after: Description) -> None:
    with dataset.write_lock():
        dataset._redescribe(info=after.info, spaces=after.spaces, constraints=after.constraints)


def _rows(database: Database) -> dict[str, list[tuple[Any, ...]]]:
    with database.read() as connection:
        return {
            table.name: sorted((tuple(row) for row in connection.execute(select(table))), key=repr)
            for table in Base.metadata.sorted_tables
        }


def test_a_description_is_read_as_it_was_written(catalogue: Catalogue, dataset: Dataset) -> None:
    full = _full(dataset.description)

    _change(dataset, full)

    assert _said(dataset.description) == _said(full)
    assert _said(catalogue.open("ds").description) == _said(full)


def test_each_change_makes_a_revision_and_each_reader_sees_that_it_did(catalogue: Catalogue, dataset: Dataset) -> None:
    reader = catalogue.open("ds")
    assert catalogue.current("ds", reader) is reader

    dataset.add_constraint("records", "split", ["train"])
    dataset.add_constraint("records", "split", ["val"])

    again = catalogue.current("ds", reader)
    assert (reader.description.revision, again.description.revision) == (0, 2)
    assert again.features_values.records["records"] == [Constraint("split", True, ["val"])]
    assert catalogue.current("ds", again) is again


def test_a_change_touches_the_rows_that_differ_and_no_other(
    database: Database, catalogue: Catalogue, dataset: Dataset
) -> None:
    _change(dataset, _full(dataset.description))
    before, writes = _rows(database), []
    event.listen(
        database.engine, "before_cursor_execute", lambda *args: writes.append(args[2]) if _is_write(args[2]) else None
    )

    spaces = dataset.description.spaces
    _change(dataset, replace(dataset.description, spaces=spaces.with_space(_space("dino"))))

    after = _rows(database)
    assert len(writes) == 3, writes  # the row of the dataset, that of the space, and the end of the write
    changed = {name for name in after if after[name] != before[name]}
    assert changed == {"dataset_incarnations", EmbeddingSpaceRow.__tablename__}
    assert set(before[EmbeddingSpaceRow.__tablename__]) < set(after[EmbeddingSpaceRow.__tablename__])


def test_what_is_taken_out_is_gone_and_the_rest_keeps_its_order(catalogue: Catalogue, dataset: Dataset) -> None:
    _change(dataset, _full(dataset.description))

    spaces = dataset.description.spaces.without("siglip-1").with_space(_space("dino"))
    views = {"all": Video, "front": Image}
    info = dataset.info.model_copy(update={"views": views, "statistics": [_computed("entity", "job-2")]})
    after = Description(info, spaces, DatasetFeaturesValues(records={"records": [Constraint("split", True, [])]}))
    _change(dataset, after)

    read = catalogue.open("ds").description
    assert [space.model_id for space in read.spaces.spaces] == ["clip", "dino"]
    assert list(read.info.views) == ["all", "front"]
    assert [(computed.definition.name, computed.job_id) for computed in read.info.statistics] == [
        ("entity_count", "job-2")
    ]
    assert read.constraints == after.constraints


def _is_write(statement: str) -> bool:
    return statement.startswith(("INSERT", "UPDATE", "DELETE"))


def test_a_change_that_a_crash_cuts_off_anywhere_is_made_whole_or_not_at_all(
    database: Database, catalogue: Catalogue, dataset: Dataset
) -> None:
    """Whatever the statement it stops at; and after the last one, before the commit."""
    before, old = _rows(database), _said(dataset.description)
    full = _full(dataset.description)

    def crashes_at(nth: int) -> bool:
        """Whether the change was cut off before its write number `nth`, or before the commit that follows it."""
        done = 0

        def before_a_statement(*args: Any) -> None:
            nonlocal done
            if _is_write(args[2]):
                if done == nth:
                    raise KeyboardInterrupt
                done += 1

        def before_a_commit(connection: Connection) -> None:
            if done and done == nth:
                raise KeyboardInterrupt

        event.listen(database.engine, "before_cursor_execute", before_a_statement)
        event.listen(database.engine, "commit", before_a_commit)
        try:
            _change(catalogue.open("ds"), full)
        except KeyboardInterrupt:
            return True
        finally:
            event.remove(database.engine, "before_cursor_execute", before_a_statement)
            event.remove(database.engine, "commit", before_a_commit)
        return False

    crashes = 0
    while crashes_at(crashes) and _rows(database) == before:
        assert _said(catalogue.open("ds").description) == old
        crashes += 1

    assert crashes > 4  # at the dataset, its spaces, its statistics, its constraints, and at the commit
    # It was committed: the last crash came as the end of the write was told, in a transaction of its own.
    assert _said(catalogue.open("ds").description) == _said(full)


def test_the_values_that_a_field_of_an_embeddings_table_allows_are_kept(
    catalogue: Catalogue, dataset: Dataset
) -> None:
    """Its space declares that table, which is not among those of the info."""
    dataset.ensure_record_embedding_space("clip", "v1", dim=8)
    (space,) = dataset.description.spaces.spaces
    dataset.add_constraint(space.table, "view_id", ["a", "b"])

    kept = catalogue.open("ds")
    assert kept.features_values == dataset.features_values
    assert kept.features_values.by_table()[space.table] == [Constraint("view_id", True, ["a", "b"])]

    kept.drop_record_embeddings(space.id)
    assert kept.features_values.by_table() == {} == catalogue.open("ds").features_values.by_table()


def test_a_change_of_a_description_that_changed_meanwhile_is_refused_whole(
    database: Database, catalogue: Catalogue, dataset: Dataset
) -> None:
    """The write lock keeps two processes of one machine apart. On S3, there is none."""
    late = catalogue.open("ds")
    dataset.add_constraint("records", "split", ["train"])
    before = _rows(database)

    with pytest.raises(DatasetBusyError, match="retry"):
        late._registration.change(late.description, _full(late.description))

    assert _rows(database) == before
    late.add_constraint("records", "comment", ["x"])  # a write begins from what the rows say
    assert [each.name for each in catalogue.open("ds").features_values.records["records"]] == ["split", "comment"]


def test_a_description_that_changes_while_it_is_read_is_read_as_one_state(
    database: Database, catalogue: Catalogue, dataset: Dataset
) -> None:
    """It takes several queries. Read half before the change and half after, it would be kept at the new revision."""
    old, full = _said(dataset.description), _full(dataset.description)
    changes = []

    def change_after_the_first_query(_connection: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if statement.startswith("SELECT") and not changes:
            changes.append(None)  # the queries of the change come here too
            changes[0] = pool.submit(_change, dataset, full)
            # SQLite makes the change wait for the end of the read. PostgreSQL does not.
            wait(changes, timeout=0.2 if database.is_sqlite else 30)

    with ThreadPoolExecutor() as pool:
        event.listen(database.engine, "after_cursor_execute", change_after_the_first_query)
        with database.read() as connection:
            read = read_description(connection, dataset.incarnation)
        event.remove(database.engine, "after_cursor_execute", change_after_the_first_query)
        changes[0].result()

    assert read is not None
    assert (read.revision, _said(read)) == (0, old)
    now = catalogue.open("ds").description
    assert (now.revision, _said(now)) == (1, _said(full))


def test_of_two_changes_made_at_once_one_is_refused(catalogue: Catalogue, dataset: Dataset) -> None:
    held = dataset.description

    def change(name: str) -> str:
        after = replace(held, constraints=DatasetFeaturesValues(records={"records": [Constraint(name, True, [])]}))
        try:
            catalogue.open("ds")._registration.change(held, after)
        except DatasetBusyError:
            return "refused"
        return name

    with ThreadPoolExecutor() as pool:
        results = list(pool.map(change, ["split", "comment"]))

    assert "refused" in results
    (made,) = [name for name in results if name != "refused"]
    description = catalogue.open("ds").description
    assert (description.revision, description.constraints.by_table()["records"][0].name) == (1, made)


def test_what_an_import_left_is_kept_with_the_dataset_it_filled(catalogue: Catalogue, dataset: Dataset) -> None:
    began = ImportRecord("job-1", "coco", "2", "spec", "plan", "", "ns", versions_before={"records": 3})
    ended = replace(began, table_counts={"records": 5}, versions_after={"records": 4}, revision_after=1, resumed=True)

    assert catalogue.find_import(dataset.incarnation, "job-1") is None
    catalogue.save_import(dataset.incarnation, began)
    assert catalogue.find_import(dataset.incarnation, "job-1") == began
    catalogue.save_import(dataset.incarnation, ended)
    assert catalogue.find_import(dataset.incarnation, "job-1") == ended

    new = Dataset.create(catalogue.library_dir / "new", DatasetInfo(id="ds", name="pets", record=Record))
    with catalogue.adding(new, "new", replacing=dataset.incarnation):
        pass
    assert catalogue.find_import(new.incarnation, "job-1") is None
    with pytest.raises(DatasetReplacedError):
        catalogue.save_import(dataset.incarnation, ended)


def test_a_dataset_that_is_replaced_leaves_no_row(database: Database, catalogue: Catalogue, dataset: Dataset) -> None:
    _change(dataset, _full(dataset.description))
    new = Dataset.create(catalogue.library_dir / "new", DatasetInfo(id="other", name="pets", record=Record))

    with catalogue.adding(new, "new", replacing=dataset.incarnation):
        pass

    assert not [name for name, rows in _rows(database).items() if any("ds" in row for row in rows)]
