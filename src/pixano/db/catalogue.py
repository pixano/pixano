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

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar

from sqlalchemy import ColumnElement, RowMapping, Select, and_, delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from pixano.datasets.contents import Contents, Incarnation, Preview, ShownImage, make_preview
from pixano.datasets.dataset import Dataset
from pixano.datasets.utils.errors import (
    DatasetFilesMissingError,
    DatasetNotFoundError,
    DatasetReplacedError,
    NameTakenError,
    require_library,
)

from .engine import Database
from .tables import DatasetRow, IncarnationRow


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
    """

    id: str
    name: str
    bookmarks: list[str]
    created_at: datetime
    rel_path: str
    spec_version: int
    num_records: int

    @property
    def incarnation(self) -> Incarnation:
        """The incarnation that the catalogue names for it."""
        return Incarnation(self.id, self.created_at)


@dataclass(frozen=True)
class ListedDataset(CatalogueEntry):
    """A dataset as the library shows it.

    Attributes:
        description: What its `info.json` says.
        preview: The mosaic of its images, a JPEG, or None.
    """

    description: dict[str, Any]
    preview: bytes | None


_Entry = TypeVar("_Entry", bound=CatalogueEntry)

_COLUMNS = {
    **{column: getattr(DatasetRow, column) for column in ("id", "name", "bookmarks")},
    **{
        column: getattr(IncarnationRow, column)
        for column in ("created_at", "rel_path", "spec_version", "num_records", "description", "preview")
    },
}


def _select(kind: type[_Entry]) -> Select[Any]:
    """The datasets, with the columns that an entry of this kind has, and no other: a preview is large."""
    columns = [_COLUMNS[field.name].label(field.name) for field in fields(kind)]
    return select(*columns).join(IncarnationRow, IncarnationRow.dataset_id == DatasetRow.id)


class Catalogue:
    """The datasets of a library, as the production database knows them.

    Each method is one transaction. Without the database, each one raises `DatabaseUnreachableError`, or
    `DatabaseNotReadyError` when waiting would change nothing.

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

    # ------------------------------------------------------------------
    # Finding a dataset
    # ------------------------------------------------------------------

    def list_datasets(self) -> list[ListedDataset]:
        """Every dataset, in the order of the names. One query, which opens no dataset."""
        with self._database.read() as connection:
            rows = connection.execute(_select(ListedDataset)).mappings().all()
        # Sorted here: PostgreSQL orders a text by the language of its database.
        return sorted((ListedDataset(**row) for row in rows), key=lambda dataset: dataset.name)

    def find(self, dataset_id: str) -> CatalogueEntry | None:
        """The dataset of this ID."""
        return self._first(CatalogueEntry, DatasetRow.id == dataset_id)

    def find_by_name(self, name: str) -> CatalogueEntry | None:
        """The dataset of this name, letter for letter (IO-147)."""
        return self._first(CatalogueEntry, DatasetRow.name == name)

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
        """The dataset of this ID, as the library shows it."""
        return self._first(ListedDataset, DatasetRow.id == dataset_id)

    def _first(self, kind: type[_Entry], condition: ColumnElement[bool]) -> _Entry | None:
        with self._database.read() as connection:
            row: RowMapping | None = connection.execute(_select(kind).where(condition)).mappings().first()
        return None if row is None else kind(**row)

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
            LibraryMissingError: The folder of the library is missing.
            DatasetFilesMissingError: The library is there, without the folder of this dataset.
        """
        entry = self.find(dataset) if isinstance(dataset, str) else dataset
        if entry is None:
            raise DatasetNotFoundError(str(dataset))
        try:
            return Dataset(self.folder_of(entry), registration=_RowOfDataset(self, entry.incarnation))
        except FileNotFoundError as error:
            require_library(self.library_dir)
            now = self.find(entry.id)
            if now is None or now.incarnation != entry.incarnation:
                raise DatasetReplacedError() from error
            raise DatasetFilesMissingError(entry.id) from error

    def current(self, dataset_id: str, opened: Dataset | None) -> Dataset:
        """The dataset of an ID as it is now: the one that was opened before, unless it changed since.

        Args:
            dataset_id: The dataset.
            opened: What a cache holds for it, which this catalogue opened.

        Raises:
            DatasetNotFoundError: The library holds no dataset of this ID.
            LibraryMissingError: The folder of the library is missing.
            DatasetFilesMissingError: The library is there, without the folder of this dataset.
        """
        entry = self.find(dataset_id)
        if entry is None:
            raise DatasetNotFoundError(dataset_id)
        if opened is not None and opened.incarnation == entry.incarnation and not opened.is_stale():
            return opened
        return self.open(entry)

    # ------------------------------------------------------------------
    # Putting a dataset in the library
    # ------------------------------------------------------------------

    @contextmanager
    def adding(self, dataset: Dataset, rel_path: str, *, replacing: Incarnation | None = None) -> Iterator[None]:
        """Put a dataset in the library when the block ends without error: the block puts its folder there.

        Args:
            dataset: The dataset, whole, open where it was built. No other had its ID.
            rel_path: The folder that it is to have, from that of the library.
            replacing: The dataset whose place it takes, which leaves the library.

        Raises:
            NameTakenError: Another dataset has its name. The block may not have begun.
            DatasetReplacedError: The one to replace is not in the library any more.
        """
        new = Incarnation(dataset.id, _moment(dataset.info.creation_date))
        incarnation = {
            "dataset_id": new.dataset_id,
            "created_at": new.created_at,
            "rel_path": rel_path,
            "spec_version": dataset.info.spec_version,
            "num_records": dataset.num_rows,
            "description": dataset.read_description(),
            **_columns_of(make_preview(dataset)),
        }
        is_named = False
        try:
            with self._database.write() as connection:
                if replacing is not None:
                    if not connection.execute(delete(IncarnationRow).where(_is(replacing))).rowcount:
                        raise DatasetReplacedError("The dataset to replace was itself replaced or deleted meanwhile.")
                    connection.execute(delete(DatasetRow).where(DatasetRow.id == replacing.dataset_id))
                connection.execute(insert(DatasetRow).values(id=new.dataset_id, name=dataset.info.name, bookmarks=[]))
                is_named = True
                connection.execute(insert(IncarnationRow).values(incarnation))
                yield
        except IntegrityError as error:
            # Its ID can be the one that is there already, which is a fault of ours, and no name to change.
            holder = None if is_named else self.find_by_name(dataset.info.name)
            if holder is None or (replacing is not None and holder.id == replacing.dataset_id):
                raise
            raise NameTakenError(dataset.info.name) from error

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


class _RowOfDataset:
    """The row of a dataset that the catalogue opened (`pixano.datasets.contents.Registration`)."""

    def __init__(self, catalogue: Catalogue, incarnation: Incarnation) -> None:
        self._database = catalogue._database
        self.incarnation = incarnation

    def preview_images(self) -> tuple[ShownImage, ...]:
        with self._database.read() as connection:
            shown = connection.scalar(select(IncarnationRow.preview_images).where(_is(self.incarnation)))
        if shown is None:
            raise DatasetReplacedError()
        return tuple(ShownImage(**image) for image in shown)

    def update(self, contents: Contents) -> None:
        values: dict[str, Any] = {}
        if contents.num_records is not None:
            values["num_records"] = contents.num_records
        if contents.description is not None:
            values["description"] = contents.description
            values["spec_version"] = contents.description["spec_version"]
        if contents.preview is not None:
            values.update(_columns_of(contents.preview))
        if not values:
            return
        with self._database.write() as connection:
            if not connection.execute(update(IncarnationRow).where(_is(self.incarnation)).values(values)).rowcount:
                raise DatasetReplacedError()


def _moment(written: str) -> datetime:
    """Read a date of RFC 3339 (DATA-10), whose `Z` Python reads from its version 3.11 only."""
    return datetime.fromisoformat(written.removesuffix("Z") + "+00:00" if written.endswith("Z") else written)


def _is(incarnation: Incarnation) -> ColumnElement[bool]:
    """The row of an incarnation."""
    return and_(
        IncarnationRow.dataset_id == incarnation.dataset_id, IncarnationRow.created_at == incarnation.created_at
    )


def _columns_of(preview: Preview) -> Mapping[str, Any]:
    return {"preview": preview.jpeg, "preview_images": [image.to_json() for image in preview.images]}
