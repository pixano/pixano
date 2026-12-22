# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A production database that nothing was done to yet, on each engine."""

from collections.abc import Iterator
from pathlib import Path

import pytest

from pixano.db import default_database_url
from tests.fixtures import deployment
from tests.fixtures.deployment import create_database, drop_database, has_postgresql


@pytest.fixture
def postgresql_url() -> Iterator[str]:
    """The URL of an empty PostgreSQL database, dropped after the test."""
    if not has_postgresql():
        pytest.skip("PIXANO_TEST_DATABASE_URL not set")
    name, url = create_database("pixano_db")
    try:
        yield url
    finally:
        drop_database(name)


@pytest.fixture(params=["sqlite", "postgresql"])
def database_url(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    """The URL of a production database that does not exist yet, or is empty."""
    if request.param == "postgresql":
        return request.getfixturevalue("postgresql_url")
    return default_database_url(tmp_path / "data")


@pytest.fixture
def on_sqlite(monkeypatch: pytest.MonkeyPatch) -> None:
    """The apps of the test run on SQLite, which holds no job queue, whatever PIXANO_TEST_ENGINE says."""
    monkeypatch.setattr(deployment, "ON_POSTGRESQL", False)
