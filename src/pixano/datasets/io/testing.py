# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Reusable test harness (spec §7.4) — usable by third-party format authors.

TFDS-dummy-data style: run the real importer end to end into a temporary
data directory and assert per-table row counts, id namespacing, storage
mode, and add-mode idempotency.

Nothing opens a dataset from its folder alone (DATA-36): the catalogue of its library finds it. So each library
of a test gets one, in a SQLite database of its own, and a test names a dataset by its folder all the same:
`create_dataset`, `open_dataset`, `import_dataset`. Never for the library of a deployment.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import insert, select

from pixano.datasets.dataset import Dataset
from pixano.datasets.dataset_info import DatasetInfo
from pixano.db import Catalogue, Database, default_database_url, set_up_database
from pixano.db.tables import Base, DefaultLibrary, IncarnationRow

from . import api
from .engine import ImportEngine, ImportResult
from .importer import DatasetImporter
from .plan import PreflightReport
from .spec import ImportSpec


# The databases kept open: a session has a library for nearly each of its tests.
_OPEN_DATABASES = 16

_lock = threading.RLock()
_databases: OrderedDict[str, Database] = OrderedDict()
_urls: dict[Path, str] = {}


def database_url_of(library_dir: Path) -> str:
    """The database of a library: a SQLite file in its data directory, unless `move_to_database` named another.

    A library that is not the folder `library` of a data directory gets one beside it.
    """
    named = library_dir.name == "library"
    data_dir = library_dir.parent if named else library_dir.with_name(f"{library_dir.name}-data")
    return _urls.get(library_dir) or default_database_url(data_dir)


def catalogue_of(library_dir: Path) -> Catalogue:
    """The catalogue of the library of a test. Its database is made at the first call."""
    url = database_url_of(library_dir)
    with _lock:
        database = _databases.pop(url, None)
        if database is None:
            database = Database(url, create=True)
            set_up_database(database, wait_s=0)
            database.close()
            database = Database(url)
        _databases[url] = database
        while len(_databases) > _OPEN_DATABASES:
            # Closed, it opens again for whoever still has it.
            _databases.popitem(last=False)[1].close()
    return Catalogue(database, library_dir)


def close_databases() -> None:
    """Give back the connections to the database of every library. One that is still used connects again."""
    with _lock:
        for database in _databases.values():
            database.close()


def move_to_database(library_dir: Path, url: str) -> None:
    """Keep the catalogue of a library in another database from now on, with all that it says so far.

    Args:
        library_dir: The library.
        url: The database, at the current schema: the one of the app that a test starts, say.
    """
    if database_url_of(library_dir) == url:
        return
    before = catalogue_of(library_dir)._database  # noqa: SLF001
    _urls[library_dir] = url
    after = catalogue_of(library_dir)._database  # noqa: SLF001
    with before.read() as reading, after.write() as writing:
        for table in Base.metadata.sorted_tables:
            if table is DefaultLibrary.__table__:
                continue
            if rows := [dict(row) for row in reading.execute(select(table)).mappings()]:
                writing.execute(insert(table), rows)


def add_to_library(built: Dataset) -> Dataset:
    """Put a dataset in the library whose folder it was built in; the dataset, open as anything opens it."""
    catalogue = catalogue_of(built.path.parent)
    with catalogue.adding(built, built.path.name):
        pass
    return catalogue.open(built.id)


def create_dataset(path: Path, info: DatasetInfo) -> Dataset:
    """Create an empty dataset in the library whose folder holds `path`.

    Args:
        path: The dataset's folder.
        info: What it is.
    """
    return add_to_library(Dataset.create(path, info))


def open_dataset(path: Path) -> Dataset:
    """Open a dataset of a library again, as another process would.

    Args:
        path: Its library, then its folder, its ID or its name.

    Raises:
        DatasetNotFoundError: The library holds no such dataset.
    """
    catalogue = catalogue_of(path.parent)
    entry = catalogue._first(IncarnationRow.rel_path == path.name)  # noqa: SLF001
    return catalogue.open(entry or catalogue.resolve(path.name))


def is_outdated(dataset: Dataset) -> bool:
    """Whether another process changed or replaced a dataset since it was opened: who keeps it opens it again."""
    return catalogue_of(dataset.path.parent).current(dataset.id, dataset) is not dataset


def import_engine(data_dir: Path, **options: Any) -> ImportEngine:
    """An engine that imports into the library of a data directory, with its catalogue and these other options."""
    return ImportEngine(data_dir, catalogue_of(data_dir / "library"), **options)


def import_dataset(
    source: str | Path,
    data_dir: Path,
    spec: ImportSpec | None = None,
    *,
    engine: ImportEngine | None = None,
    **options: Any,
) -> ImportResult:
    """`pixano.datasets.io.import_dataset`, into a library that has its catalogue."""
    return api.import_dataset(source, data_dir, spec, engine=engine or import_engine(data_dir), **options)


@dataclass
class DatasetImporterTestCase:
    """End-to-end importer exercise: analyze → import → assertions."""

    importer: DatasetImporter
    source: Path | str
    spec: ImportSpec
    expected_counts: dict[str, int] = field(default_factory=dict)

    def run_import(self, data_dir: Path) -> tuple[Dataset, ImportResult]:
        """Import into `data_dir` and return the opened dataset + result."""
        result = import_dataset(self.source, data_dir, self.spec, importer=self.importer)
        return open_dataset(result.dataset_path), result

    def assert_counts(self, dataset: Dataset) -> None:
        """Assert exact per-table row counts."""
        actual = {name: dataset.open_table(name).count_rows() for name in self.expected_counts}
        assert actual == self.expected_counts, f"table counts differ: {actual} != {self.expected_counts}"

    def assert_id_prefix(self, dataset: Dataset, ns8_prefix: str, table: str = "records") -> None:
        """Assert derived ids carry the deterministic source namespace prefix."""
        ids = dataset.open_table(table).search().select(["id"]).limit(5).to_list()
        for row in ids:
            assert row["id"].startswith(f"{ns8_prefix}-"), f"id '{row['id']}' lacks prefix '{ns8_prefix}-'"

    def assert_storage_mode(self, dataset: Dataset, expected: str) -> None:
        """Assert the media census stamped the expected storage mode."""
        assert dataset.info.storage_mode == expected, f"{dataset.info.storage_mode} != {expected}"

    def assert_idempotent_rerun(self, dataset: Dataset, data_dir: Path) -> None:
        """Re-run the same import in add mode and assert no table grew."""
        counts_before = {name: dataset.open_table(name).count_rows() for name in dataset.info.tables}
        add_spec = self.spec.model_copy(update={"mode": "add"})
        import_dataset(self.source, data_dir, add_spec, importer=self.importer)
        counts_after = {name: dataset.open_table(name).count_rows() for name in dataset.info.tables}
        assert counts_after == counts_before, f"add-mode rerun changed counts: {counts_after} != {counts_before}"

    def assert_analyze_clean(self) -> PreflightReport:
        """Analyze the source and assert no error findings; returns the report."""
        from .api import analyze

        plan = analyze(self.source, self.spec, importer=self.importer)
        assert plan.report.is_valid, {code: f.suggestion for code, f in plan.report.findings.items()}
        return plan.report
