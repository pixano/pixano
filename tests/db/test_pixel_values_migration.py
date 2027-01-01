# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Migration 0004: the rows of views get the column of their pixel values (DATA-62), on each engine."""

import shutil
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import insert, inspect, select

from pixano.db import Database, check_schema, expected_version, schema, set_up_database
from pixano.db.tables import DatasetRow, IncarnationRow, ViewRow


CREATED_AT = datetime(2026, 12, 26, 9, 30, tzinfo=timezone.utc)


@pytest.fixture
def database(database_url: str) -> Iterator[Database]:
    opened = Database(database_url, create=True)
    yield opened
    opened.close()


@pytest.fixture
def up_to_0003(tmp_path: Path) -> Path:
    """The migrations of this release that come before 0004, in a folder of their own."""
    folder = tmp_path / "migrations_up_to_0003"
    (folder / "versions").mkdir(parents=True)
    shutil.copy(schema.MIGRATIONS / "env.py", folder / "env.py")
    for script in sorted((schema.MIGRATIONS / "versions").glob("000[123]_*.py")):
        shutil.copy(script, folder / "versions" / script.name)
    return folder


def _columns(database: Database, table: str) -> dict[str, dict]:
    with database.read() as connection:
        return {column["name"]: column for column in inspect(connection).get_columns(table)}


def test_it_is_the_last_one() -> None:
    assert expected_version() == "0004"


def test_it_adds_the_column_and_the_rows_there_hold_null(database: Database, up_to_0003: Path) -> None:
    assert set_up_database(database, migrations=up_to_0003) == ["0001", "0002", "0003"]
    assert "pixel_values" not in _columns(database, "dataset_views")
    # A view of a dataset of a release before this one: its layout is of version 6, which this release refuses
    # (DATA-65). Only the columns that 0003 made are written.
    with database.write() as connection:
        connection.execute(insert(DatasetRow).values(id="ds", name="older", bookmarks=[]))
        connection.execute(
            insert(IncarnationRow).values(
                dataset_id="ds", created_at=CREATED_AT, rel_path="ds", spec_version=6, num_records=0, preview=None
            )
        )
        connection.execute(
            insert(ViewRow).values(
                dataset_id="ds", created_at=CREATED_AT, name="image", position=0, table_name="images"
            )
        )

    assert set_up_database(database) == ["0004"]

    column = _columns(database, "dataset_views")["pixel_values"]
    assert column["nullable"]
    with database.read() as connection:
        rows = connection.execute(select(ViewRow.name, ViewRow.position, ViewRow.table_name, ViewRow.pixel_values))
        assert [tuple(row) for row in rows] == [("image", 0, "images", None)]
        assert connection.scalars(select(ViewRow.name).where(ViewRow.pixel_values.is_(None))).all() == ["image"]
    check_schema(database)


def test_a_new_database_gets_it_at_once(database: Database) -> None:
    assert set_up_database(database)[-1] == "0004"

    assert "pixel_values" in _columns(database, "dataset_views")
