# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The catalogue: which datasets the library holds, and what each one is (DATA-32).

It alone says so. A folder of the library that it does not name is no dataset: nothing lists it, opens it
or writes into it. The app, the commands and the worker find a dataset here, by its ID, or by its name where
a person gives one.
"""

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import ColumnElement, Connection, Select, delete, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import InstrumentedAttribute

from pixano.datasets.contents import Contents, Incarnation, Preview, ShownImage, make_preview
from pixano.datasets.dataset import Dataset
from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.description import Description
from pixano.datasets.import_record import ImportRecord
from pixano.datasets.utils.errors import (
    DatasetBusyError,
    DatasetFilesMissingError,
    DatasetNotFoundError,
    DatasetReplacedError,
    NameTakenError,
    require_library,
)

from .descriptions import columns_of, is_row_of, read_description, read_infos, write_rows
from .engine import Database
from .library import is_default_library_set_up, open_default_library
from .tables import DatasetRow, ImportRow, IncarnationRow


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CatalogueEntry:
    """What finds a dataset, without what the library shows of it.

    Attributes:
        id: Its ID.
        name: Its name.
        bookmarks: Those that people put on it.
        created_at: When its current incarnation was created.
        rel_path: Its folder, from that of the library.
        spec_version: The version of its layout.
        num_records: How many records it holds.
        revision: How many times its description changed.
        content_revision: How many writes changed its tables.
    """

    id: str
    name: str
    bookmarks: list[str]
    created_at: datetime
    rel_path: str
    spec_version: int
    num_records: int
    revision: int
    content_revision: int

    @property
    def incarnation(self) -> Incarnation:
        """The incarnation that the catalogue names for it."""
        return Incarnation(self.id, self.created_at)


@dataclass(frozen=True)
class ListedDataset(CatalogueEntry):
    """A dataset as the library shows it.

    Attributes:
        info: What it is, without the statistics that it holds.
        preview: The mosaic of its images, a JPEG, or None.
    """

    info: DatasetInfo
    preview: bytes | None


_COLUMNS = {
    **{column: getattr(DatasetRow, column) for column in ("id", "name", "bookmarks")},
    **{
        column: getattr(IncarnationRow, column)
        for column in ("created_at", "rel_path", "spec_version", "num_records", "revision", "content_revision")
    },
}


def _select(*others: InstrumentedAttribute[Any]) -> Select[Any]:
    """The datasets, with the columns of an entry, and no other that is not asked for: a preview is large."""
    columns = [_COLUMNS[field.name].label(field.name) for field in fields(CatalogueEntry)]
    return select(*columns, *others).join(IncarnationRow, IncarnationRow.dataset_id == DatasetRow.id)


class Catalogue:
    """The datasets of a library, as the production database knows them.

    Each method is one transaction, but `open` and `current`: they find a dataset, then read it. Without the
    database, each one raises `DatabaseUnreachableError`, or `DatabaseNotReadyError` when waiting would change
    nothing.

    Attributes:
        library_dir: The folder of the library, local or on S3.
    """

    def __init__(self, database: Database, library_dir: Path) -> None:
        """Read the catalogue of a library.

        Args:
            database: The production database, at the current schema.
            library_dir: The folder of the library.
        """
        self._database = database
        self.library_dir = library_dir

    def is_library_set_up(self) -> bool:
        """Whether the default library was set up: if its folder is missing, it was lost (ARCH-63)."""
        return is_default_library_set_up(self._database, self.library_dir)

    def set_up_library(self) -> None:
        """Have the folder of the library ready to be written into: made the first time, there afterwards (ARCH-63).

        For the default library of a deployment, `<data_dir>/library`: nothing makes one that the configuration names.

        Raises:
            LibraryMissingError: The library was set up, and its folder is gone.
            OSError: The folder cannot be created.
        """
        open_default_library(self._database, self.library_dir)

    # ------------------------------------------------------------------
    # Finding a dataset
    # ------------------------------------------------------------------

    def list_datasets(self) -> list[ListedDataset]:
        """The datasets that this release can describe, in the order of the names. It opens none of them.

        The others are left out, and the log says why: one must not hide the rest (API-10). Such is a dataset
        whose layout is of another version (DATA-65).
        """
        with self._database.read() as connection:
            rows = connection.execute(_select(IncarnationRow.preview)).mappings().all()
            infos = read_infos(connection)
        listed = []
        # Sorted here: PostgreSQL orders a text by the language of its database.
        for row in sorted(rows, key=lambda row: row["name"]):
            info = infos[Incarnation(row["id"], row["created_at"])]
            if isinstance(info, Exception):
                logger.warning("Leaving out the dataset '%s' from the list: %s", row["id"], info)
            else:
                listed.append(ListedDataset(**row, info=info))
        return listed

    def find(self, dataset_id: str) -> CatalogueEntry | None:
        """The dataset of this ID."""
        return self._first(DatasetRow.id == dataset_id)

    def find_by_name(self, name: str) -> CatalogueEntry | None:
        """The dataset of this name, letter for letter (IO-147)."""
        return self._first(DatasetRow.name == name)

    def resolve(self, name_or_id: str) -> CatalogueEntry:
        """The dataset that a person means: the one of this name, or else of this ID.

        Raises:
            DatasetNotFoundError: The library holds neither.
        """
        found = self.find_by_name(name_or_id) or self.find(name_or_id)
        if found is None:
            raise DatasetNotFoundError(name_or_id)
        return found

    def describe(self, dataset_id: str) -> ListedDataset | None:
        """The dataset of this ID, as the library shows it.

        Raises:
            DatasetSpecVersionError: Its layout is of another version than the one that this release opens.
        """
        with self._database.read() as connection:
            this = _select(IncarnationRow.preview).where(DatasetRow.id == dataset_id)
            row = connection.execute(this).mappings().first()
            if row is None:
                return None
            incarnation = Incarnation(row["id"], row["created_at"])
            info = read_infos(connection, [incarnation])[incarnation]
        if isinstance(info, Exception):
            raise info
        return ListedDataset(**row, info=info)

    def _first(self, condition: ColumnElement[bool]) -> CatalogueEntry | None:
        with self._database.read() as connection:
            row = connection.execute(_select().where(condition)).mappings().first()
        return None if row is None else CatalogueEntry(**row)

    # ------------------------------------------------------------------
    # Opening a dataset
    # ------------------------------------------------------------------

    def folder_of(self, entry: CatalogueEntry) -> Path:
        """The folder of a dataset, which its row names."""
        return self.library_dir / entry.rel_path

    def open(self, dataset: CatalogueEntry | str) -> Dataset:
        """Open a dataset of the library. It then asks its row, before each write, whether it was replaced.

        Args:
            dataset: What `find` returned, or an ID.

        Raises:
            DatasetNotFoundError: The library holds no dataset of this ID.
            DatasetReplacedError: It was replaced or deleted since `find` returned it.
            DatasetSpecVersionError: Its layout is of another version than the one that this release opens.
            LibraryMissingError: The folder of the library is missing.
            DatasetFilesMissingError: The library is there, without the folder of this dataset.
        """
        entry = self.find(dataset) if isinstance(dataset, str) else dataset
        if entry is None:
            raise DatasetNotFoundError(str(dataset))
        try:
            return Dataset(self.folder_of(entry), _RowsOfDataset(self._database, entry.incarnation))
        except FileNotFoundError as error:
            require_library(self.library_dir)
            now = self.find(entry.id)
            if now is None or now.incarnation != entry.incarnation:
                raise DatasetReplacedError() from error
            raise DatasetFilesMissingError(entry.id) from error

    def current(self, dataset_id: str, opened: Dataset | None) -> Dataset:
        """The dataset of an ID as it is now, whichever process changed it (ARCH-20).

        It is the one that was opened before, unless it was replaced or its description changed since. If only
        the rows of its tables changed, that one reads them again: it keeps its connection, and what LanceDB
        remembers of the tables and indexes that did not change.

        Args:
            dataset_id: The dataset.
            opened: What a cache holds for it, which this catalogue opened.

        Raises:
            DatasetNotFoundError: The library holds no dataset of this ID.
            DatasetSpecVersionError: As `open`.
            LibraryMissingError: The folder of the library is missing.
            DatasetFilesMissingError: The library is there, without the folder of this dataset.
        """
        entry = self.find(dataset_id)
        if entry is None:
            raise DatasetNotFoundError(dataset_id)
        if (
            opened is not None
            and opened.incarnation == entry.incarnation
            and opened.description.revision == entry.revision
        ):
            opened.read_from(entry.content_revision)
            return opened
        return self.open(entry)

    # ------------------------------------------------------------------
    # Putting a dataset in the library
    # ------------------------------------------------------------------

    @contextmanager
    def adding(
        self,
        dataset: Dataset,
        rel_path: str,
        *,
        replacing: Incarnation | None = None,
        imported: ImportRecord | None = None,
    ) -> Iterator[None]:
        """Put a dataset in the library when the block ends without error: the block puts its folder there.

        The dataset can be used after it, as one that `open` returned: what it then writes goes to its rows. If the
        block or the commit fails, it stays what it was, and can be added again.

        Args:
            dataset: The dataset, whole, open where it was built. No other had its ID.
            rel_path: The folder that it is to have, from that of the library.
            replacing: The dataset whose place it takes, which leaves the library.
            imported: The import that made it.

        Raises:
            NameTakenError: Another dataset has its name. The block may not have begun.
            DatasetReplacedError: The one to replace is not in the library any more.
        """
        new = dataset.incarnation
        incarnation = {
            "dataset_id": new.dataset_id,
            "created_at": new.created_at,
            "rel_path": rel_path,
            "spec_version": dataset.info.spec_version,
            "num_records": dataset.num_rows,
            "revision": dataset.description.revision,
            **columns_of(dataset.description),
            **_columns_of(make_preview(dataset)),
        }
        is_named = False
        try:
            with self._database.write() as connection:
                if replacing is not None:
                    if not connection.execute(delete(IncarnationRow).where(is_row_of(replacing))).rowcount:
                        raise DatasetReplacedError("The dataset to replace was itself replaced or deleted meanwhile.")
                    connection.execute(delete(DatasetRow).where(DatasetRow.id == replacing.dataset_id))
                connection.execute(insert(DatasetRow).values(id=new.dataset_id, name=dataset.info.name, bookmarks=[]))
                is_named = True
                connection.execute(insert(IncarnationRow).values(incarnation))
                write_rows(connection, new, None, dataset.description)
                if imported is not None:
                    _save_import(connection, new, imported)
                yield
        except IntegrityError as error:
            # Its ID can be the one that is there already, which is a fault of ours, and no name to change.
            holder = None if is_named else self.find_by_name(dataset.info.name)
            if holder is None or (replacing is not None and holder.id == replacing.dataset_id):
                raise
            raise NameTakenError(dataset.info.name) from error
        dataset.enter_library(self.library_dir / rel_path, _RowsOfDataset(self._database, new))

    # ------------------------------------------------------------------
    # Changing the row of a dataset
    # ------------------------------------------------------------------

    def toggle_bookmark(self, dataset_id: str, bookmark: str) -> list[str]:
        """Take a bookmark off a dataset, or put it on when the dataset lacks it.

        One transaction, and no lock of the dataset: an import or a job may hold it meanwhile. Of two
        bookmarks put on at once, both are kept (API-15).

        Args:
            dataset_id: The dataset.
            bookmark: The bookmark.

        Returns:
            Its bookmarks, as they now are.

        Raises:
            DatasetNotFoundError: The library holds no dataset of this ID.
        """
        this = DatasetRow.id == dataset_id
        with self._database.write() as connection:
            # Locked before it is read, or two that toggle at once would each write over the other. SQLite
            # has no such lock, and needs none: one transaction writes at a time.
            before = connection.scalar(select(DatasetRow.bookmarks).where(this).with_for_update())
            if before is None:
                raise DatasetNotFoundError(dataset_id)
            bookmarks = [other for other in before if other != bookmark]
            if bookmarks == before:
                bookmarks.append(bookmark)
            connection.execute(update(DatasetRow).where(this).values(bookmarks=bookmarks))
        return bookmarks

    # ------------------------------------------------------------------
    # The imports of a dataset
    # ------------------------------------------------------------------

    def find_import(self, incarnation: Incarnation, job_id: str) -> ImportRecord | None:
        """What an import left in a dataset. None if it wrote nothing into this incarnation."""
        columns = [getattr(ImportRow, field.name) for field in fields(ImportRecord)]
        query = select(*columns).where(is_row_of(incarnation, ImportRow), ImportRow.job_id == job_id)
        with self._database.read() as connection:
            row = connection.execute(query).mappings().first()
        return None if row is None else ImportRecord(**row)

    def save_import(self, incarnation: Incarnation, record: ImportRecord) -> None:
        """Keep what an import leaves in a dataset, in place of what it left before.

        Raises:
            DatasetReplacedError: The library does not hold this incarnation any more.
        """
        with self._database.write() as connection:
            _lock(connection, incarnation)
            _save_import(connection, incarnation, record)


class _RowsOfDataset:
    """The rows of a dataset that the catalogue opened (`pixano.datasets.description.Registration`)."""

    def __init__(self, database: Database, incarnation: Incarnation) -> None:
        self._database = database
        self.incarnation = incarnation

    def read(self) -> tuple[Description, int]:
        query = select(IncarnationRow.content_revision).where(is_row_of(self.incarnation))
        with self._database.read() as connection:
            return self._read(connection), connection.execute(query).scalar_one()

    def begin_write(self, revision: int) -> tuple[Sequence[ShownImage], Description | None]:
        # The tables are written first, and `update` tells of it after: too late to find that it cannot.
        self._database.require_writable()
        query = select(IncarnationRow.revision, IncarnationRow.preview_images).where(is_row_of(self.incarnation))
        with self._database.read() as connection:
            row = connection.execute(query).first()
            if row is None:
                raise DatasetReplacedError()
            changed = self._read(connection) if row.revision != revision else None
        return tuple(ShownImage(**image) for image in row.preview_images), changed

    def change(self, before: Description, after: Description) -> Description:
        with self._database.write() as connection:
            if _lock(connection, self.incarnation) != before.revision:
                raise DatasetBusyError("Another process changed the description of the dataset meanwhile; retry.")
            changed = replace(after, revision=before.revision + 1)
            connection.execute(
                update(IncarnationRow)
                .where(is_row_of(self.incarnation))
                .values(**columns_of(changed), revision=changed.revision)
            )
            write_rows(connection, self.incarnation, before, changed)
        return changed

    def update(self, contents: Callable[[], Contents]) -> int:
        written = contents()
        values: dict[str, Any] = {"content_revision": IncarnationRow.content_revision + 1}
        if written.num_records is not None:
            values["num_records"] = written.num_records
        if written.preview is not None:
            values.update(_columns_of(written.preview))
        this = is_row_of(self.incarnation)
        with self._database.write() as connection:
            if not connection.execute(update(IncarnationRow).where(this).values(values)).rowcount:
                raise DatasetReplacedError()
            return connection.execute(select(IncarnationRow.content_revision).where(this)).scalar_one()

    def _read(self, connection: Connection) -> Description:
        description = read_description(connection, self.incarnation)
        if description is None:
            raise DatasetReplacedError()
        return description


def _lock(connection: Connection, incarnation: Incarnation) -> int:
    """Keep the rows of a dataset for this transaction, and say at which revision its description is.

    SQLite has no such lock, and needs none: one transaction writes at a time.

    Raises:
        DatasetReplacedError: The library does not hold this incarnation any more.
    """
    revision = connection.scalar(select(IncarnationRow.revision).where(is_row_of(incarnation)).with_for_update())
    if revision is None:
        raise DatasetReplacedError()
    return revision


def _save_import(connection: Connection, incarnation: Incarnation, record: ImportRecord) -> None:
    connection.execute(delete(ImportRow).where(is_row_of(incarnation, ImportRow), ImportRow.job_id == record.job_id))
    connection.execute(
        insert(ImportRow).values(
            dataset_id=incarnation.dataset_id, created_at=incarnation.created_at, **asdict(record)
        )
    )


def _columns_of(preview: Preview) -> Mapping[str, Any]:
    return {"preview": preview.jpeg, "preview_images": [image.to_json() for image in preview.images]}
