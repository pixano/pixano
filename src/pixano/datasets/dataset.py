# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from __future__ import annotations

import dataclasses
import logging
import os
import re
import threading
from collections import defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, ClassVar, List, Literal, NamedTuple, Sequence, Union, cast, overload

import lancedb
import numpy as np
import polars as pl
import pyarrow as pa
import pyarrow.compute as pc
import shortuuid
from lancedb.common import VECTOR_COLUMN_NAME
from lancedb.pydantic import LanceModel
from lancedb.table import BlobFile, LanceTable
from pydantic import create_model
from s3path import S3Path

from pixano.datasets.contents import Contents, Incarnation, ShownImage, WrittenRows, make_preview
from pixano.datasets.description import Description, Draft, Registration
from pixano.datasets.queries import TableQueryBuilder
from pixano.datasets.queries.table import as_stored, is_array, where_as_read
from pixano.datasets.utils.errors import (
    DatasetAccessError,
    DatasetFilesMissingError,
    DatasetPaginationError,
    DatasetReplacedError,
    LibraryMissingError,
    TableMissingError,
    require_library,
    unless_library_lost,
)
from pixano.datasets.utils.integrity import (
    IntegrityCheck,
    check_table_integrity,
    handle_integrity_errors,
    validate_arrow_batch,
    validate_batch,
)
from pixano.datasets.utils.storage import connect, create_video_table
from pixano.schemas import (
    Conversation,
    Message,
    PointCloudFrame,
    Record,
    SchemaGroup,
    SequenceFrame,
    TimeSeries,
    ViewEmbedding,
    build_record_embedding_schema,
    canonical_table_name_for_slot,
    is_video,
    is_view_embedding,
    media_type_of,
    statistics_slot,
    validate_canonical_table_map,
)
from pixano.schemas.table_names import canonical_base_schema_for_schema, canonical_family_spec_for_slot
from pixano.statistics.computed import ComputedStatistic
from pixano.statistics.definitions import COLUMN_NAME_PATTERN, MAX_COLUMN_NAME_LENGTH, StatisticLevel
from pixano.utils.python import IDS_PER_QUERY, to_sql_list, unique_list

from .dataset_features_values import Constraint, DatasetFeaturesValues, TableName
from .dataset_info import LAYOUT_VERSION, DatasetInfo
from .dataset_stat import SplitStatusCount
from .embedding_spaces import (
    DEFAULT_INDEX_TYPE,
    DEFAULT_METRIC,
    DEFAULT_SOURCE_VIEW,
    AmbiguousModelError,
    EmbeddingSpace,
    EmbeddingSpaces,
    is_embeddings_table,
)
from .locking import dataset_mutation_lock, dataset_write


logger = logging.getLogger(__name__)

#: The schemas whose rows have a time. A `timestamp` elsewhere is an attribute, which says what a dataset wants and
#: may have no value (DATA-80).
_SCHEMAS_WITH_A_TIME = (SequenceFrame, PointCloudFrame, TimeSeries)


def _combine_where_clauses(*clauses: str | None) -> str | None:
    filtered = [clause for clause in clauses if clause]
    return " AND ".join(filtered) if filtered else None


def _validate_ids_record_ids_and_limit_and_skip(
    ids: list[str] | None,
    limit: int | None,
    skip: int,
    record_ids: list[str] | None,
) -> None:
    if ids is not None and (not isinstance(ids, list) or not all(isinstance(item_id, str) for item_id in ids)):
        raise DatasetAccessError("ids must be a list of strings")

    if record_ids is not None and (
        not isinstance(record_ids, list) or not all(isinstance(record_id, str) for record_id in record_ids)
    ):
        raise DatasetAccessError("record_ids must be a list of strings")

    if ids is not None and limit is not None:
        raise DatasetAccessError("ids and limit cannot be set at the same time")

    if not isinstance(skip, int) or skip < 0:
        raise DatasetPaginationError("limit and skip must be non-negative integers")

    if limit is not None and (not isinstance(limit, int) or limit < 1):
        raise DatasetPaginationError("limit and skip must be non-negative integers")


def _validate_raise_or_warn(raise_or_warn: str) -> None:
    """Validate the raise_or_warn argument."""
    if raise_or_warn not in ("raise", "warn", "none"):
        raise ValueError(f"raise_or_warn must be 'raise', 'warn' or 'none', got '{raise_or_warn}'")


class VideoFile(NamedTuple):
    """A file of a video, open to read any part of it.

    Attributes:
        file: The file. Nothing of it is read before it is asked for.
        format: The format of the original, which a playback copy does not have.
        tag: What tells these bytes from those that the video held before, or holds later.
    """

    file: BlobFile
    format: str
    tag: str


class _Held(NamedTuple):
    """What an instance holds of its description, replaced whole: a reader never sees one without the other.

    Attributes:
        description: The description, at its revision.
        info: Its info, whose tables are also those of the embedding spaces.
    """

    description: Description
    info: DatasetInfo


class _Changes:
    """Whether a write changed a table, by the version of each one that it opened.

    So nobody has to say it: a method that forgot to, or a caller who writes through an open table, would leave
    the others with the rows from before the write.
    """

    def __init__(self) -> None:
        """Begin a write."""
        self._opened: list[tuple[LanceTable, int]] = []
        self._made_a_table = False

    def open(self, table: LanceTable) -> None:
        """The write opened a table."""
        self._opened.append((table, table.version))

    def make(self) -> None:
        """The write made a table, empty, maybe in place of another."""
        self._made_a_table = True

    def tell(self) -> None:
        """Whoever holds the dataset is told of the changes so far."""
        self._opened = [(table, table.version) for table, _ in self._opened]
        self._made_a_table = False

    def __bool__(self) -> bool:
        """Whether a table changed that nobody was told of."""
        return self._made_a_table or any(self._is_changed(table, version) for table, version in self._opened)

    @staticmethod
    def _is_changed(table: LanceTable, version: int) -> bool:
        if table.version == version:
            return False
        try:
            table.checkout_latest()  # it may only have looked at an older version, as a rollback does first
        except Exception:  # noqa: BLE001 - the table is gone, or cannot be read: others are to look again
            return True
        return table.version != version


class _Writing(NamedTuple):
    """What the thread that writes a dataset uses for that time, and no other.

    Attributes:
        thread: The thread.
        tables: The tables that it opened.
        rows: The rows that it wrote or deleted, for what the library shows of them.
        changes: Whether it changed a table, for whoever else holds the dataset.
    """

    thread: int
    tables: dict[str, LanceTable]
    rows: WrittenRows
    changes: _Changes


def _is_nested(query: Sequence[float] | Sequence[Sequence[float]]) -> bool:
    """Whether a search query is a list of vectors rather than one vector."""
    return len(query) > 0 and isinstance(query[0], (list, tuple, np.ndarray))


def _is_text_or_whole_number(type: pa.DataType | None) -> bool:
    """Whether a column holds what the standard filter columns do. A column that is missing holds nothing."""
    return type is not None and (pa.types.is_string(type) or pa.types.is_integer(type))


class Dataset:
    """The Pixano Dataset.

    It is a collection of tables that can be queried and manipulated with LanceDB. What they are is in the
    catalogue (DATA-33), which alone opens a dataset: `pixano.db.Catalogue.open`.

    Tables are defined by the :class:`DatasetInfo` ``tables`` mapping, which maps
    table names to :class:`LanceModel` schema classes. The main table is always
    named ``"records"`` and its schema must inherit from :class:`Record`.  All
    auxiliary tables must have schemas that inherit from :class:`RecordComponent`.

    Attributes:
        path: Path to the dataset.
    """

    _DB_PATH: str = "db"

    path: Path

    def __init__(self, path: Path, registration: Registration):
        """Open the dataset of a folder.

        Args:
            path: Path to the dataset.
            registration: Its rows in the catalogue (`pixano.db.Catalogue.open`), which describe it. They then say,
                before each write, whether the dataset was replaced, and get what the write changed of them.

        Raises:
            DatasetSpecVersionError: Its layout is of another version than the one that this release opens.
            DatasetReplacedError: It was replaced or deleted since it was found.
            FileNotFoundError: Its folder is missing.
        """
        self.path = path
        self._registration = registration
        self._db_path = self.path / self._DB_PATH
        self._tables: dict[str, LanceTable] = {}
        self._writing: _Writing | None = None
        self._write_depth = 0
        self._remote_writers = threading.RLock()
        # A space's schema, built once per table and dimension rather than at every change.
        self._embedding_schemas: dict[tuple[str, int], type[LanceModel]] = {}
        # Read before any table is opened: a handle is never older than the revision that this instance says.
        description, self._content_revision = registration.read()
        self._hold(description)
        self._db_connection = self._connect()

    @property
    def info(self) -> DatasetInfo:
        """What the dataset is, with the schema of each of its tables. Changed only by the methods that say so."""
        return self._held.info

    @property
    def features_values(self) -> DatasetFeaturesValues:
        """The values that some fields of the dataset allow."""
        return self._held.description.constraints

    @property
    def _embedding_spaces(self) -> EmbeddingSpaces:
        return self._held.description.spaces

    @property
    def description(self) -> Description:
        """The description that this instance holds."""
        return self._held.description

    @property
    def incarnation(self) -> Incarnation:
        """Which dataset the catalogue named when it opened this one."""
        return self._registration.incarnation

    def read_from(self, content_revision: int) -> None:
        """Read the rows of the tables as they now are, if this instance knows an older revision of them only.

        Args:
            content_revision: The revision that the catalogue says. One that this instance passed changes nothing:
                whoever read it was late.
        """
        if content_revision > self._content_revision:
            self._forget_tables(content_revision)

    def _forget_tables(self, content_revision: int) -> None:
        """Open each table again at its next read, at this revision of the rows or a later one."""
        # Another dict, not this one emptied: a reader that is still opening a table keeps the older one. And before
        # the revision, or a request in between would find the older tables at the new revision.
        self._tables = {}
        self._content_revision = content_revision

    def enter_library(self, path: Path, registration: Registration) -> None:
        """Go on as the dataset that the catalogue now names: what this instance writes from now on goes to its rows.

        Args:
            path: Its folder in the library, where it may have been moved.
            registration: Its rows, which hold the description of this instance, at its revision.

        Raises:
            FileNotFoundError: Its folder is not there.
        """
        moved, self.path = path != self.path, path
        self._registration = registration
        self._db_path = path / self._DB_PATH
        if moved:
            self._db_connection = self._connect()
            self._tables = {}

    def open_again(self) -> "Dataset":
        """Open this very dataset another time, for a job that goes on beside the requests that read this one."""
        return type(self)(self.path, self._registration)

    def _hold(self, description: Description) -> None:
        """Hold this description from now on.

        The embeddings tables are internal to the search engine, and no part of the public schema of the dataset:
        its spaces declare them, and `info.tables` lists them after the others.
        """
        tables = dict(description.info.tables)
        for space in description.spaces.spaces:
            key = (space.table, space.dim)
            if key not in self._embedding_schemas:
                self._embedding_schemas[key] = build_record_embedding_schema(space.dim)
            tables[space.table] = self._embedding_schemas[key]
        for gone in self._table_handles.keys() - tables.keys():
            self._table_handles.pop(gone, None)
        self._held = _Held(description, description.info.model_copy(update={"tables": tables}))

    def _redescribe(self, **changes: Any) -> None:
        """Change the description, in one transaction. The caller holds the write lock.

        Args:
            **changes: The new `info`, `spaces` or `constraints`, made from those of `self.description`.

        Raises:
            DatasetReplacedError: The dataset was replaced since it was opened.
            DatasetBusyError: Another process changed the description meanwhile, which only S3 allows.
        """
        before = self.description
        with self._forgotten_if_replaced():
            after = self._registration.change(before, before.changed(**changes))
        self._hold(after)
        if (writing := self._own_write()) is not None:
            writing.changes.tell()  # who holds the dataset opens it again, for its new description

    @contextmanager
    def _forgotten_if_replaced(self) -> Iterator[None]:
        """Tell whoever keeps the dataset open to open it again, if the block finds that it was replaced (DATA-67)."""
        try:
            yield
        except DatasetReplacedError:
            self.invalidate_caches(self.info.id)
            raise

    @contextmanager
    def write_lock(self):
        """Protect a mutation and refresh cached handles before its integrity reads.

        Callers performing read/modify/write operations may hold this context
        around several Dataset methods; nesting in the same thread is safe.

        When the outermost one ends, the catalogue gets what the write changed of what the library
        shows beside the description: how many records there are, the preview. It then says to every
        process that holds the dataset open that its rows changed (ARCH-20). A write that changed no
        table, or only the description, ends there: a transaction more could fail, and say of a
        change that was made that it was not (DATA-33).

        Raises:
            DatasetBusyError: Another writer holds the dataset.
            DatasetReplacedError: The catalogue names another incarnation of this dataset, or none. Nothing
                is written.
        """
        if isinstance(self.path, S3Path):
            # A filesystem lock cannot protect S3 writers: two processes that change the description at once are
            # told apart by its revision (`_redescribe`), and nothing does for the rows of a table. The threads of
            # this process take turns all the same: what each one wrote goes to the rows of the dataset.
            with self._remote_writers:
                if self._write_depth:
                    yield
                    return
                with self._write_alone():
                    yield
            return
        with unless_library_lost(self.path.parent), dataset_mutation_lock(self.path):
            if self._write_depth:
                yield
                return
            with self._write_alone():
                yield

    @contextmanager
    def _write_alone(self) -> Iterator[None]:
        """Write from the state that others left, and tell the catalogue."""
        shown = self._refresh()
        self._require_files()
        writing = _Writing(threading.get_ident(), {}, WrittenRows(shown), _Changes())
        self._writing, self._write_depth = writing, 1
        try:
            yield
        except BaseException:
            # What it wrote before it failed is written: the library shows it. Why it failed says more than this.
            try:
                self._tell_catalogue(writing)
            except Exception:  # noqa: BLE001
                logger.warning("Dataset %s: the catalogue was not told of a write that failed", self.id, exc_info=True)
            raise
        else:
            self._tell_catalogue(writing)
        finally:
            # The tables once more, for a write of which the catalogue could not be told.
            self._writing, self._write_depth, self._tables = None, 0, {}

    def _refresh(self) -> Sequence[ShownImage]:
        """Refuse a dataset that was replaced since it was opened, and hold its description as it now is.

        Returns:
            The images that its preview shows.
        """
        with self._forgotten_if_replaced():
            shown, changed = self._registration.begin_write(self.description.revision)
        if changed is not None:
            self._hold(changed)
        return shown

    def _require_current(self) -> None:
        """Refuse a dataset that was replaced. What a writer on another thread holds stays as it is."""
        with self._forgotten_if_replaced():
            self._registration.begin_write(self.description.revision)

    def _require_files(self) -> None:
        """Refuse a dataset whose files are not there: LanceDB makes the folders that a write lacks (ARCH-63).

        Raises:
            LibraryMissingError: The folder of the library is missing.
            DatasetReplacedError: The dataset was replaced or deleted, and its files with it.
            DatasetFilesMissingError: The library is there, without the files of this dataset.
        """
        if self._has_database():
            return
        require_library(self.path.parent)
        self._require_current()
        raise DatasetFilesMissingError(self.id)

    def _tell_catalogue(self, writing: _Writing) -> None:
        """Say in the row of the dataset that a write changed its tables, and what the library shows of them."""
        if not (writing.rows.change_the_records or writing.rows.change_the_preview or writing.changes):
            return
        with self._forgotten_if_replaced():
            content_revision = self._registration.update(
                lambda: Contents(
                    num_records=self.num_rows if writing.rows.change_the_records else None,
                    preview=make_preview(self) if writing.rows.change_the_preview else None,
                )
            )
        self._forget_tables(content_revision)

    def wrote(self, table_name: str, rows: Sequence[LanceModel] | pa.Table | None = None) -> None:
        """Say which rows of a table a write added or changed, for what the library shows of them.

        The methods of this class say it themselves: this is for who writes through an open table, under
        `write_lock`.

        Args:
            table_name: The table.
            rows: The rows. None when any of them may have changed.
        """
        if self._writing is not None:
            self._writing.rows.write(table_name, self.info.tables.get(table_name), rows)

    def _deleted(self, table_name: str, ids: Iterable[str]) -> None:
        """Say which rows of a table a write deleted."""
        if self._writing is not None:
            self._writing.rows.delete(table_name, self.info.tables.get(table_name), ids)

    def _own_write(self) -> _Writing | None:
        """What this thread writes with, when it is the one that writes."""
        writing = self._writing
        return writing if writing and writing.thread == threading.get_ident() else None

    @property
    def _table_handles(self) -> dict[str, LanceTable]:
        """The tables that this thread has open. A reader's may be older than what this thread wrote."""
        writing = self._own_write()
        return writing.tables if writing else self._tables

    # ------------------------------------------------------------------
    # Changing the description
    # ------------------------------------------------------------------

    @dataset_write
    def set_storage_mode(self, storage_mode: Literal["filesystem", "embedded", "mixed"]) -> None:
        """Say where the bytes of the media of the dataset are."""
        if storage_mode != self.info.storage_mode:
            self._redescribe(info=self.description.info.model_copy(update={"storage_mode": storage_mode}))

    @dataset_write
    def ensure_entity_text_field(self, name: str) -> None:
        """Give the dataset's entities a text field, empty for the entities already there.

        For a job that writes a class on the objects it detects, on a dataset whose entities
        have nowhere to hold one — nuScenes as imported, a dataset of plain images. The table gains
        the column, and the schema that the description declares gains the field, so the interface
        offers it like any other. Idempotent: a field already declared, with its column, is left as it
        is and nothing is written — a change of the description would make every other holder of the
        dataset open it again, and a job calls this once per chunk.

        Args:
            name: The field to add, typed as text.

        Raises:
            DatasetAccessError: The dataset declares no entities.
        """
        schema = self.info.entity
        if schema is None:
            raise DatasetAccessError(f"Dataset {self.id} declares no entities.")
        table_name = canonical_table_name_for_slot("entity")
        # The column before its declaration: a crash in between leaves one that nobody reads, which the next
        # call finds, rather than a field that every read asks for and that is missing.
        self._add_missing_columns(table_name, {name: "''"})
        if name in schema.model_fields:
            return
        extended = create_model(schema.__name__, __base__=schema, **{name: (str, "")})  # type: ignore[call-overload]
        info = self.description.info
        tables = {**info.tables, table_name: extended}
        self._redescribe(info=info.model_copy(update={"entity": extended, "tables": tables}))

    def _add_missing_columns(self, table_name: str, columns: dict[str, str]) -> None:
        """Add those of these columns that a table lacks.

        Args:
            table_name: The table.
            columns: Column name to the SQL expression of its value in the rows already there.
        """
        table = self.open_table(table_name)
        missing = {column: value for column, value in columns.items() if column not in table.schema.names}
        if not missing:
            return
        try:
            table.add_columns(missing)
        except Exception:
            self._table_handles.pop(table_name, None)  # the live schema, not that of a cached handle
            # Another process may have added them meanwhile: only those still missing are an error.
            if set(missing) - set(self.open_table(table_name).schema.names):
                raise
        finally:
            self._table_handles.pop(table_name, None)

    #: The Arrow type of a statistic's values, by the statistic's value type, and its null as LanceDB
    #: adds a column filled with it.
    _STATISTIC_ARROW_TYPES: ClassVar[dict[str, pa.DataType]] = {"int": pa.int64(), "float": pa.float64()}
    _STATISTIC_NULLS: ClassVar[dict[str, str]] = {"int": "CAST(NULL AS BIGINT)", "float": "CAST(NULL AS DOUBLE)"}

    @staticmethod
    def _statistics_family(level: StatisticLevel) -> Any:
        """The canonical family of a level's statistics table: its slot, table and base schema."""
        return canonical_family_spec_for_slot(statistics_slot(level.value))

    def _check_statistic_columns(self, columns: dict[str, str], reserved: set[str]) -> None:
        """Refuse a column that is no statistic's: a name a table would misread, or values of no type.

        A statistic's column is to come from a job's parameters, which anybody can send: only a name
        of the statistics' own pattern reaches a table (`COLUMN_NAME_PATTERN`).
        """
        for column, value_type in columns.items():
            if len(column) > MAX_COLUMN_NAME_LENGTH or re.fullmatch(COLUMN_NAME_PATTERN, column) is None:
                raise ValueError(f"'{column}' is no statistic's column name.")
            if value_type not in self._STATISTIC_ARROW_TYPES:
                raise ValueError(f"The values of '{column}' are int or float, not {value_type}.")
        if reserved & set(columns):
            raise ValueError(
                f"A statistic cannot be named after a column every row carries: {sorted(reserved & set(columns))}."
            )

    @dataset_write
    def ensure_statistic_columns(self, level: StatisticLevel, columns: dict[str, str]) -> str:
        """Give the statistics table of a level a column per statistic.

        For a job computing statistics (backend-processing §22). Each column missing is added, null for
        every row already there, typed as its statistic's values. Idempotent: what is there already is
        left as it is. The description does not change: it says which statistics were computed, once they are
        (`record_computed_statistics`).

        Args:
            level: The level of the statistics, which picks the table.
            columns: Each statistic's column, with the type of its values, `int` or `float`.

        Returns:
            The table's name.

        Raises:
            ValueError: A column is no statistic's, holds values of another type, or is one every row
                carries.
            DatasetAccessError: The dataset has no such table: it is made with the dataset only (DATA-54).
        """
        family = self._statistics_family(level)
        table_name = family.table_name
        self._check_statistic_columns(columns, set(family.base_schema.model_fields))
        self._check_statistic_types(table_name, self.open_table(table_name).schema, columns)
        self._add_missing_columns(
            table_name, {column: self._STATISTIC_NULLS[value_type] for column, value_type in columns.items()}
        )
        return table_name

    @dataset_write
    def write_statistic_values(
        self, level: StatisticLevel, rows: list[dict[str, Any]], columns: dict[str, str]
    ) -> list[str]:
        """Write the values of statistics, one row per record or per object.

        A row's identifier is its record's, or its object's: given, it is replaced by it. Only the
        columns given change: the other statistics of a row are written back as they were read,
        under the write lock, and a row not there yet gets none for them. The columns must be there
        already (`ensure_statistic_columns`). Under the write lock, the rows of a record or an object
        deleted since it was measured are not written: they would name nothing.

        Args:
            level: The level of the statistics, which picks the table.
            rows: The rows: the record's identifier, plus the object's for an object, and the value
                of each column given.
            columns: The columns written, with the type of their values, `int` or `float`.

        Returns:
            The identifiers of the rows written: those of records and objects still there.

        Raises:
            ValueError: A column is not there or holds values of another type, a row names no record
                or no object, or a record or an object has two rows.
        """
        if not rows:
            return []
        family = self._statistics_family(level)
        table = self.open_table(family.table_name)
        schema = table.schema
        self._check_statistic_columns(columns, set(family.base_schema.model_fields))
        missing = set(columns) - set(schema.names)
        if missing:
            raise ValueError(f"The statistics table has no column {sorted(missing)}: ensure them first.")
        self._check_statistic_types(family.table_name, schema, columns)
        own = "entity_id" if level is StatisticLevel.ENTITY else "record_id"
        if any(not row.get(own) or not row.get("record_id") for row in rows):
            raise ValueError(f"A row of statistics per {level.value} names no {own}.")
        identified = [{**row, "id": row[own]} for row in rows]
        if len({row["id"] for row in identified}) != len(identified):
            raise ValueError("A record or an object has two rows of statistics in one write.")
        owners = (
            canonical_table_name_for_slot("entity") if level is StatisticLevel.ENTITY else SchemaGroup.RECORD.value
        )
        existing = self._existing_ids(owners, [row["id"] for row in identified])
        identified = [row for row in identified if row["id"] in existing]
        if not identified:
            return []
        # Every column of the table, in its order. Lance merges some columns only, or columns in
        # another order, by rewriting them in place; once `id` is indexed, as an import indexes it,
        # on a table where a merge replaced rows before (a statistic computed again), that leaves
        # the next merge failing ("Ambiguous merge insert", "Missing too many rows in merge"; Lance
        # 2.0.0, as lancedb 0.29 bundles it). `_in_table_order` met the same with an upsert in
        # another order. The columns not written keep the values read here: under the write lock,
        # no other local writer changes them in between. Remote storage has no such lock: there,
        # two jobs writing the same rows at once may undo each other's columns.
        written = [*family.base_schema.model_fields, *columns]
        kept = [name for name in schema.names if name not in written]
        records = unique_list([row["record_id"] for row in identified])
        current = self._values_of_records(table, records, kept) if kept else {}
        values = pa.Table.from_pylist(
            [{**current.get(row["id"], {}), **{name: row.get(name) for name in written}} for row in identified],
            schema=schema,
        )
        table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(values)
        return [row["id"] for row in identified]

    def _check_statistic_types(self, table_name: str, schema: pa.Schema, columns: dict[str, str]) -> None:
        """Refuse a column a table holds already with values of another type than its statistic's."""
        for column, value_type in columns.items():
            if column in schema.names and schema.field(column).type != self._STATISTIC_ARROW_TYPES[value_type]:
                raise ValueError(
                    f"The column '{column}' of '{table_name}' holds {schema.field(column).type}, not {value_type}."
                )

    @staticmethod
    def _values_of_records(table: LanceTable, record_ids: list[str], columns: list[str]) -> dict[str, dict[str, Any]]:
        """The values of these columns in a table's rows of these records, by the rows' identifiers.

        Read by record rather than by row: the objects of a record come in one query, not one each.
        """
        values: dict[str, dict[str, Any]] = {}
        for start in range(0, len(record_ids), IDS_PER_QUERY):
            batch = record_ids[start : start + IDS_PER_QUERY]
            rows = (
                table.search(None)
                .select(["id", *columns])
                .where(f"record_id IN {to_sql_list(batch)}")
                .limit(None)
                .to_arrow()
            )
            for row in rows.to_pylist():
                values[row.pop("id")] = row
        return values

    def _existing_ids(self, table_name: str, ids: list[str]) -> set[str]:
        """Those of these identifiers a table holds a row of."""
        table = self.open_table(table_name)
        existing: set[str] = set()
        for start in range(0, len(ids), IDS_PER_QUERY):
            batch = ids[start : start + IDS_PER_QUERY]
            rows = table.search(None).select(["id"]).where(f"id IN {to_sql_list(batch)}").limit(len(batch)).to_arrow()
            existing.update(rows.column("id").to_pylist())
        return existing

    @dataset_write
    def record_computed_statistics(self, computed: list[ComputedStatistic]) -> None:
        """Keep what a job computed: each statistic replaces the one of the same level and name.

        Those that this release does not read, composed under a rule changed since and left out of
        `info.statistics`, keep their rows: their columns may hold values still, and the rows say what
        those are.

        Args:
            computed: The statistics whose values the job computed; of two of the same level and
                name, the last.
        """

        def key(statistic: ComputedStatistic) -> tuple[StatisticLevel, str]:
            return statistic.definition.level, statistic.definition.name

        latest = {key(statistic): statistic for statistic in computed}
        info = self.description.info
        kept = [statistic for statistic in info.statistics if key(statistic) not in latest]
        self._redescribe(info=info.model_copy(update={"statistics": [*kept, *latest.values()]}))

    # ------------------------------------------------------------------
    # Factory
    # ------------------------------------------------------------------

    @classmethod
    def create(
        cls,
        path: Path,
        info: DatasetInfo,
    ) -> "Dataset":
        """Create a new dataset on disk, which no catalogue names yet.

        This makes its folder and its LanceDB database, and returns the opened :class:`Dataset`. Its
        description is only in memory until `pixano.db.Catalogue.adding` puts the dataset in the library,
        with its rows: nothing can open it before that, but `open_draft`.

        The database gets an empty table for every entry in ``info.tables``,
        and for every other family a person or a job may write into (DATA-54):
        the entities and their dynamic states, each annotation kind, the
        statistics. Those take their family's base schema.

        Args:
            path: Directory where the dataset will be stored.  The directory
                is created (with parents) and **must not already exist**.
            info: Dataset information including the ``tables`` mapping, left
                as it is but for its ``id``: when empty, a random ID is
                generated. Whatever layout version it says, the dataset is at
                the one of this release.

        Returns:
            The newly created dataset.

        Raises:
            FileExistsError: If ``path`` already exists.
            ValueError: If ``info.tables`` is empty or invalid.
        """
        if not isinstance(path, S3Path):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        with dataset_mutation_lock(path):
            return cls._create_locked(path, info)

    @classmethod
    def _create_locked(cls, path: Path, info: DatasetInfo) -> "Dataset":
        """Create storage while the target path is reserved by the caller."""
        path = Path(path)
        if path.exists():
            raise FileExistsError(f"Dataset path already exists: {path}")

        if not info.tables:
            raise ValueError("info.tables must not be empty.")
        validate_canonical_table_map(info.tables)

        # Auto-generate ID if not provided
        if not info.id:
            info.id = shortuuid.uuid()
        info = cls._as_created(info)

        # In the library that the lock found, and never with another one.
        path.mkdir()

        # Create LanceDB database and tables
        db = connect(path / cls._DB_PATH)

        for table_name, schema in info.tables.items():
            if is_video(schema):
                create_video_table(db, table_name, schema)
                continue
            # Override blob/raw_bytes columns to large_binary
            arrow_schema = schema.to_arrow_schema()
            modified = False
            for i, field in enumerate(arrow_schema):
                if field.name in ("blob", "raw_bytes") and pa.types.is_binary(field.type):
                    arrow_schema = arrow_schema.set(i, pa.field(field.name, pa.large_binary()))
                    modified = True
            if modified:
                db.create_table(table_name, schema=arrow_schema)
            else:
                db.create_table(table_name, schema=schema)

        return cls(path, Draft(Description(info)))

    @staticmethod
    def _as_created(info: DatasetInfo) -> DatasetInfo:
        """What a dataset created from this info is: with the tables of every dataset, at this release's layout."""
        return info.with_tables_of_every_dataset().model_copy(update={"spec_version": LAYOUT_VERSION})

    @classmethod
    def open_draft(cls, path: Path, info: DatasetInfo) -> "Dataset":
        """Open again a dataset that `create` made and that no catalogue names yet, for an import that resumes.

        Args:
            path: Its directory.
            info: The information that it was created with, which nothing on disk tells.

        Returns:
            The dataset, as `create` returned it.

        Raises:
            FileNotFoundError: The directory, or a table that the dataset declares, is missing.
        """
        dataset = cls(path, Draft(Description(cls._as_created(info))))
        if missing := dataset.info.tables.keys() - set(dataset._db_connection.list_tables()):
            raise FileNotFoundError(f"The dataset being built lacks the tables {sorted(missing)}.")
        return dataset

    @property
    def id(self) -> str:
        """Return the dataset ID."""
        return self.info.id

    @property
    def num_rows(self) -> int:
        """Return the number of rows in the record table.

        Returns:
            Number of rows.
        """
        # Not kept: a count that is read during a write would outlive the table that it was read from.
        return self.open_table(SchemaGroup.RECORD.value).count_rows()

    def count_rows_where(self, table_name: str = SchemaGroup.RECORD.value, where: str | None = None) -> int:
        """Count rows in a table, optionally filtered by a WHERE clause.

        Uses LanceDB native count_rows() which avoids full table materialization.

        Args:
            table_name: Table name.
            where: Optional WHERE clause to filter rows.

        Returns:
            Number of matching rows.
        """
        table = self.open_table(table_name)
        return table.count_rows(where if where is None else where_as_read(where, table.schema))

    def get_splits_count(self) -> list[SplitStatusCount]:
        """Get record counts grouped by split and status.

        Opens the record table as PyArrow, groups by ``["split", "status"]``
        and aggregates counts.  If the ``status`` column does not exist the
        table is old-schema and an empty list is returned for backward
        compatibility.

        Returns:
            List of SplitStatusCount sorted by split asc then status asc.
        """
        try:
            arrow_table = self.open_table(SchemaGroup.RECORD.value).to_arrow()
        except Exception:
            return []

        if "status" not in arrow_table.column_names:
            return []

        grouped = arrow_table.group_by(["split", "status"]).aggregate([("id", "count")])
        grouped = grouped.rename_columns(["split", "status", "count"])
        grouped = grouped.sort_by([("split", "ascending"), ("status", "ascending")])

        result: list[SplitStatusCount] = []
        splits = grouped.column("split").to_pylist()
        statuses = grouped.column("status").to_pylist()
        counts = grouped.column("count").to_pylist()
        for split, status, count in zip(splits, statuses, counts):
            result.append(SplitStatusCount(split=split, status=status, count=count))
        return result

    def _connect(self) -> lancedb.DBConnection:
        """Connect to the database of the dataset, which must be there: LanceDB makes the folder that it opens.

        Raises:
            FileNotFoundError: Its folder is missing.
        """
        if not self._has_database():
            raise FileNotFoundError(f"there is no database {self._db_path}")
        return connect(self._db_path)

    def _has_database(self) -> bool:
        """Whether the folder of the database is there. One on S3 is not a folder, and is believed."""
        # Not `Path.is_dir`, which raises when the storage does not answer.
        return isinstance(self.path, S3Path) or os.path.isdir(self._db_path)

    def _get_blob_columns(self, table_name: str, schema: type[LanceModel] | None = None) -> set[str]:
        """Get blob column names for a table.

        Args:
            table_name: The table name.
            schema: Optional schema class (looked up from info.tables if not provided).

        Returns:
            Set of blob column names.
        """
        if schema is None:
            schema = self.info.tables.get(table_name)
        if schema is None:
            return set()
        names = ("blob", "raw_bytes", "playback_bytes") if is_video(schema) else ("blob", "raw_bytes")
        return {
            column
            for column in names
            # An attribute of the entities can have this name, and hold a text (DATA-80).
            if column in schema.model_fields and schema.model_fields[column].annotation in (bytes, bytes | None)
        }

    def open_tables(self, names: list[str] | None = None, exclude_embeddings: bool = True) -> dict[str, LanceTable]:
        """Open the dataset tables with LanceDB.

        Args:
            names: Table names to open. If None, open all tables.
            exclude_embeddings: Whether to exclude embedding tables from the list.

        Returns:
            Dataset tables.
        """
        tables: dict[str, LanceTable] = defaultdict(dict)
        embedding_tables = self.info.groups.get(SchemaGroup.EMBEDDING, set())

        for name in names if names is not None else self.info.tables.keys():
            if exclude_embeddings and name in embedding_tables:
                continue
            tables[name] = self.open_table(name)

        return tables

    def open_table(self, name: str) -> LanceTable:
        """Open a dataset table with LanceDB.

        Hold :meth:`write_lock` when mutating the returned LanceDB handle so
        local imports and rollback cannot run concurrently with that mutation.

        Args:
            name: Name of the table to open.

        Returns:
            Dataset table.

        Raises:
            DatasetAccessError: The dataset declares no such table.
            TableMissingError: It declares the table, whose files are missing.
            LibraryMissingError: The files of the whole dataset are missing, or the library is.
            DatasetReplacedError: The dataset was replaced or deleted, and its files with it.
        """
        if name not in self.info.tables:
            raise DatasetAccessError(f"Table {name} not found in dataset")

        # Those of now, and before the table is opened: the end of a write replaces them, and must not find there a
        # table that was opened before it.
        handles = self._table_handles
        cached = handles.get(name)
        if cached is not None and self._has_files(name):
            return cached
        table = self._open(name)

        schema_table = self.info.tables[name]
        if is_view_embedding(schema_table):
            schema_table = cast(type[ViewEmbedding], schema_table)
            try:
                schema_table.get_embedding_fn_from_table(self, name, table.schema.metadata)
            except TypeError:  # no embedding function
                pass
        # A cached handle stays on the table version it opened, since the connection sets no
        # read consistency interval: what another instance or process writes (the worker, a command)
        # is not seen through it, until `Catalogue.current` finds that there was a write and drops it
        # (`read_from`). `write_lock` begins and ends with none, so this instance's own writes and the
        # reads made under the lock see the latest version.
        handles[name] = table
        if (writing := self._own_write()) is not None:
            writing.changes.open(table)
        return table

    def open_latest_table(self, name: str) -> LanceTable:
        """Open a dataset table at its latest version, through a handle of its own, never kept.

        For a table another process writes and compacts while this instance reads it — the
        statistics (backend-processing §22.5): a kept handle stays on the version it opened, and a
        compaction may since have removed that version's files.

        Args:
            name: Name of the table to open.

        Returns:
            Dataset table.
        """
        if name not in self.info.tables:
            raise DatasetAccessError(f"Table {name} not found in dataset")
        return self._open(name)

    def _has_files(self, name: str) -> bool:
        """Whether a table that is open still has its files. On S3, which would be asked each time, it is believed."""
        if isinstance(self.path, S3Path):
            return True
        return os.path.isdir(self._db_path / f"{name}.lance")

    def _open(self, name: str) -> LanceTable:
        """Open a table.

        Raises:
            LibraryMissingError: The files of the dataset are missing, which is why the table cannot be opened.
            DatasetReplacedError: They went away with the dataset, which was replaced or deleted.
            TableMissingError: Those of the table alone are missing.
        """
        try:
            return self._db_connection.open_table(name)
        except Exception as error:
            self._require_files()
            if isinstance(error, ValueError):  # what LanceDB raises of a table that is not there, and of no other
                raise TableMissingError(self.id, name) from error
            raise

    @contextmanager
    def table_to_maintain(self, name: str) -> Iterator[LanceTable]:
        """Open a dataset table to compact it or to index it without the write lock, through a handle of its own.

        Args:
            name: Name of the table to open.

        Yields:
            Dataset table, at its latest version.

        Raises:
            DatasetAccessError: The dataset has no such table.
            LibraryMissingError: Its files are missing, or the library is.
            DatasetReplacedError: The dataset was replaced, before or meanwhile.
        """
        self._require_current()
        self._require_files()
        try:
            with unless_library_lost(self.path.parent):
                yield self.open_latest_table(name)
        except LibraryMissingError:
            raise
        except Exception:
            self._require_current()  # if it was replaced meanwhile, that is why the block failed
            raise
        self._require_current()

    @overload
    def get_data(
        self,
        table_name: str,
        ids: list[str] | None = None,
        limit: int | None = None,
        skip: int = 0,
        where: str | None = None,
        record_ids: list[str] | None = None,
        sortcol: str | None = None,
        order: str | None = None,
        force_full_scan: bool = False,
    ) -> list[LanceModel]: ...
    @overload
    def get_data(
        self,
        table_name: str,
        ids: str,
        limit: int | None = None,
        skip: int = 0,
        where: str | None = None,
        record_ids: None = None,
        sortcol: str | None = None,
        order: str | None = None,
        force_full_scan: bool = False,
    ) -> LanceModel | None: ...

    def get_data(
        self,
        table_name: str,
        ids: list[str] | str | None = None,
        limit: int | None = None,
        skip: int = 0,
        where: str | None = None,
        record_ids: list[str] | None = None,
        sortcol: str | None = None,
        order: str | None = None,
        force_full_scan: bool = False,
    ) -> list[LanceModel] | LanceModel | None:
        """Read data from a table.

        Data can be filtered by ids, record ids, where clause, or limit and skip.

        Args:
            table_name: Table name.
            ids: ids to read.
            limit: Amount of rows to read. If not set, will default to table size.
            skip: The number of rows to skip.
            where: Where clause.
            record_ids: Record ids to filter by (filters on ``record_id`` column).
            sortcol: column to order by.
            order: sort order (asc or desc).
            force_full_scan: Force the safe full-scan-then-slice path (for a
                ``where`` using an operator a scalar index can't serve, e.g. ``!=``
                or ``LIKE``). See `TableQueryBuilder.force_full_scan`.

        Returns:
            List of values.
        """
        # For the record table, record_ids is equivalent to ids
        if table_name == SchemaGroup.RECORD.value:
            if record_ids is not None:
                if ids is None:
                    ids = record_ids
                else:
                    raise DatasetAccessError("ids and record_ids cannot be set at the same time")
                record_ids = None

        return_list = not isinstance(ids, str)
        ids = [ids] if isinstance(ids, str) else ids

        _validate_ids_record_ids_and_limit_and_skip(ids, limit, skip, record_ids)

        if record_ids is not None:
            sql_record_ids = to_sql_list(record_ids)
        table = self.open_table(table_name)
        blob_cols = self._get_blob_columns(table_name)

        if ids is None and record_ids is None and limit is None:
            limit = table.count_rows()

        if ids is None:
            if record_ids is None:
                if where is not None:
                    query = (
                        TableQueryBuilder(table, self._db_connection, blob_columns=blob_cols)
                        .where(where)
                        .force_full_scan(force_full_scan)
                        .limit(limit)
                        .offset(skip)
                    )
                else:
                    query = (
                        TableQueryBuilder(table, self._db_connection, blob_columns=blob_cols).limit(limit).offset(skip)
                    )
            else:
                sql_record_ids = to_sql_list(record_ids)
                if where is not None:
                    where += f" AND record_id IN {sql_record_ids}"
                else:
                    where = f"record_id IN {sql_record_ids}"
                query = (
                    TableQueryBuilder(table, self._db_connection, blob_columns=blob_cols)
                    .where(where)
                    .force_full_scan(force_full_scan)
                    .limit(limit)
                    .offset(skip)
                )
            if sortcol is not None and order is not None:
                descending = order == "desc"
                # Append `id` as a stable final tie-break so pagination over a
                # non-unique sort column is deterministic — rows that are equal
                # on `sortcol` keep a fixed order across pages. `id` is unique
                # and BTREE-indexed. Skip when already sorting by `id`, or for
                # the `#count-join` ordering (which requires a single order key).
                if sortcol == "id" or sortcol.startswith("#"):
                    query = query.order_by(sortcol, descending)
                else:
                    query = query.order_by([sortcol, "id"], [descending, False])
        else:
            sql_ids = to_sql_list(ids)
            if where is not None:
                where += f" AND id IN {sql_ids}"
            else:
                where = f"id IN {sql_ids}"
            query = TableQueryBuilder(table, self._db_connection, blob_columns=blob_cols).where(where)

        schema = self.info.tables[table_name]

        query_models: list[LanceModel] = query.to_pydantic(schema)

        return query_models if return_list else (query_models[0] if query_models != [] else None)

    def get_view_binary(self, table_name: str, row_id: str) -> tuple[bytes, str] | None:
        """Load binary content for a single view row.

        Returns the embedded blob data and inferred format.

        Args:
            table_name: View table name.
            row_id: The row ID.

        Returns:
            Tuple of (blob_bytes, format_string) or None if not found.
        """
        table = self.open_table(table_name)
        columns = ["id"]
        for column_name in ("raw_bytes", "format"):
            if column_name in table.schema.names:
                columns.append(column_name)

        where = f"id IN {to_sql_list(row_id)}"

        rows = TableQueryBuilder(table, self._db_connection).select(columns).where(where).limit(1).to_list()
        if not rows:
            return None

        row = rows[0]
        blob = row.get("raw_bytes", b"")
        if not blob:
            return None
        fmt = row.get("format", "")
        return blob, fmt

    def open_video_file(
        self, table_name: str, video_id: str, column: Literal["raw_bytes", "playback_bytes"] = "raw_bytes"
    ) -> VideoFile | None:
        """Open a file that a video holds, to read any part of it without the rest (DATA-23).

        Args:
            table_name: The table of the videos.
            video_id: The ID of the video.
            column: The original, or its playback copy (DATA-82).

        Returns:
            The file, for the caller to close. None when there is no such video, or when it holds no such file.
        """
        table = self.open_table(table_name)
        rows = (
            table.search(None)
            .select(["format"])
            .where(f"id IN {to_sql_list(video_id)}")
            .with_row_id(True)
            .limit(None)
            .to_arrow()
        )
        if not rows.num_rows:
            return None
        row = rows.slice(0, 1).to_pylist()[0]
        # No read-ahead: what is read is what is asked for.
        [file] = table.fetch_blob_files(column, [row["_rowid"]], buffer_size=0)
        if file is None or not file.size():
            return None
        # Each write of a row gives it an address that no row had before.
        return VideoFile(file, row["format"], f"{row['_rowid']:x}-{file.size():x}")

    def videos_with_a_playback_copy(self, table_name: str, video_ids: list[str]) -> set[str]:
        """Those of these videos that have a playback copy (DATA-82), without reading one.

        Args:
            table_name: The table of the videos.
            video_ids: The IDs of the videos.

        Returns:
            Their IDs.
        """
        if not video_ids:
            return set()
        # Where Lance keeps each copy, and not its bytes.
        rows = (
            self.open_table(table_name)
            .search(None)
            .select(["id", "playback_bytes"])
            .where(f"id IN {to_sql_list(video_ids)}")
            .limit(None)
            .to_arrow()
        )
        return {row["id"] for row in rows.to_pylist() if row["playback_bytes"] and row["playback_bytes"]["size"]}

    def get_temporal_view_batch(
        self,
        table_name: str,
        record_id: str,
        view_name: str | None = None,
        start_frame: int = 0,
        batch_size: int = 100,
    ) -> list[tuple[int, bytes, str]]:
        """Load one ordered batch of temporal view frames with their binary payloads.

        Returns a list of ``(frame_index, blob_bytes, format_string)`` tuples,
        reading from the embedded ``raw_bytes`` column.

        Args:
            table_name: View table name containing temporal frames.
            record_id: The record ID to filter by.
            view_name: Optional logical view name to filter by.
            start_frame: Starting frame index.
            batch_size: Number of frames to load.

        Returns:
            List of (frame_index, blob_bytes, format) tuples.
        """
        table = self.open_table(table_name)
        if "frame_index" not in table.schema.names:
            raise DatasetAccessError(f"Table '{table_name}' is not a temporal view table.")

        end_frame = start_frame + batch_size
        columns = ["frame_index"]
        for column_name in ("raw_bytes", "format"):
            if column_name in table.schema.names:
                columns.append(column_name)

        where = _combine_where_clauses(
            f"record_id IN {to_sql_list(record_id)}",
            f"logical_name IN {to_sql_list(view_name)}" if view_name is not None else None,
            f"frame_index >= {start_frame}",
            f"frame_index < {end_frame}",
        )
        assert where is not None

        rows = TableQueryBuilder(table).select(columns).where(where).limit(batch_size).to_list()
        rows.sort(key=lambda row: int(row.get("frame_index", -1)))

        result = []
        for row in rows:
            blob = row.get("raw_bytes", b"")
            if blob:
                result.append((int(row["frame_index"]), blob, row.get("format", "")))
        return result

    @overload
    def get_records(self, ids: list[str] | None = None, limit: int | None = None, skip: int = 0) -> list[Record]: ...
    @overload
    def get_records(self, ids: str, limit: int | None = None, skip: int = 0) -> Record | None: ...
    def get_records(
        self,
        ids: list[str] | str | None = None,
        limit: int | None = None,
        skip: int = 0,
    ) -> list[Record] | Record | None:
        """Read records from the record table.

        Args:
            ids: Record ids to read.
            limit: Amount of records to read.
            skip: The number of records to skip.

        Returns:
            List of records, a single record, or None.
        """
        return self.get_data(table_name=SchemaGroup.RECORD.value, ids=ids, limit=limit, skip=skip)

    def get_conversation(self, table_name: str, conversation_id: str) -> Conversation | None:
        """Read one conversation aggregate from a messages table.

        Args:
            table_name: The messages table name.
            conversation_id: The conversation ID.

        Returns:
            The conversation or None if not found.
        """
        where = f"conversation_id IN {to_sql_list(conversation_id)}"
        messages = (
            TableQueryBuilder(
                self.open_table(table_name), self._db_connection, blob_columns=self._get_blob_columns(table_name)
            )
            .where(where)
            .order_by("number")
            .to_pydantic(Message)
        )
        if not messages:
            return None
        return Conversation.from_messages(messages)

    def get_conversations(
        self,
        table_name: str,
        record_id: str | None = None,
        entity_id: str | None = None,
        view_id: str | None = None,
        source_type: str | None = None,
        where: str | None = None,
        limit: int | None = 100,
        skip: int = 0,
    ) -> tuple[list[Conversation], int]:
        """Read paginated conversation aggregates from a messages table.

        Args:
            table_name: The messages table name.
            record_id: Filter by record ID.
            entity_id: Filter by entity ID.
            view_id: Filter by view ID.
            source_type: Filter by source type.
            where: Additional WHERE clause.
            limit: Maximum conversations to return.
            skip: Number of conversations to skip.

        Returns:
            Tuple of (conversations, total_count).
        """
        table = self.open_table(table_name)
        blob_columns = self._get_blob_columns(table_name)
        combined_where = _combine_where_clauses(
            f"record_id = '{record_id}'" if record_id else None,
            f"entity_id = '{entity_id}'" if entity_id else None,
            f"view_id = '{view_id}'" if view_id else None,
            f"source_type = '{source_type}'" if source_type else None,
            f"({where})" if where else None,
        )

        conversation_query = TableQueryBuilder(table, self._db_connection, blob_columns=blob_columns).select(
            ["conversation_id"]
        )
        if combined_where is not None:
            conversation_query = conversation_query.where(combined_where)
        conversation_rows = conversation_query.order_by("conversation_id").to_list()
        conversation_ids = unique_list(
            [
                row["conversation_id"]
                for row in conversation_rows
                if isinstance(row.get("conversation_id"), str) and row["conversation_id"]
            ]
        )

        total = len(conversation_ids)
        page_ids = conversation_ids[skip:] if limit is None else conversation_ids[skip : skip + limit]
        if not page_ids:
            return [], total

        messages_where = _combine_where_clauses(
            combined_where,
            f"conversation_id IN {to_sql_list(page_ids)}",
        )
        assert messages_where is not None

        messages = (
            TableQueryBuilder(table, self._db_connection, blob_columns=blob_columns)
            .where(messages_where)
            .order_by(["conversation_id", "number"])
            .to_pydantic(Message)
        )

        grouped_messages: dict[str, list[Message]] = {conversation_id: [] for conversation_id in page_ids}
        for message in messages:
            grouped_messages.setdefault(message.conversation_id, []).append(message)

        conversations = [
            Conversation.from_messages(grouped_messages[conversation_id])
            for conversation_id in page_ids
            if grouped_messages.get(conversation_id)
        ]
        return conversations, total

    def find_ids_in_table(self, table_name: str, ids: set[str]) -> dict[str, bool]:
        """Search ids in a table.

        Args:
            table_name: Table name.
            ids: Ids to find.

        Returns:
            Dictionary of ids found. Keys are the ids and values are True if found.
        """
        if len(ids) == 0:
            return {}
        table = self.open_table(table_name)
        ids_found = list(
            TableQueryBuilder(table, self._db_connection)
            .select(["id"])
            .where(f"id in {to_sql_list(ids)}")
            .to_polars()["id"]
        )
        return {id: id in ids_found for id in ids}

    def get_all_ids(
        self,
        table_name: str = SchemaGroup.RECORD.value,
        sortcol: str | None = None,
        order: str | None = None,
        where: str | None = None,
    ) -> list[str]:
        """Get all the ids from a table.

        Args:
            table_name: table to look for ids.
            sortcol: column to order by.
            order: sort order (asc or desc).
            where: where clause to filter ids.

        Returns:
            list of the ids.
        """
        query = TableQueryBuilder(self.open_table(table_name), self._db_connection).select(["id"])
        if where is not None:
            query = query.where(where)
        if sortcol is not None and order is not None:
            query = query.order_by(order_by=sortcol, descending=order == "desc")
        return [row["id"] for row in query.to_list()]

    def get_neighbors(
        self,
        record_id: str,
        table_name: str = SchemaGroup.RECORD.value,
        where: str | None = None,
        sortcol: str | None = None,
        order: str | None = None,
    ) -> dict[str, Any]:
        """Locate a record within a filtered, sorted result set and its neighbors.

        Powers item-to-item navigation in the explorer: given the same filter and
        sort the table view uses, return the ids immediately before and after
        ``record_id`` and its 1-based position, so previous/next stay inside the
        current result set instead of walking the whole dataset.

        The scan projects only ``id`` and the column sorted on (ordered with an
        ``id`` tie-break for a stable order) and returns a tiny payload. For a
        record that is not in the filtered set, ``prev``/``next``/``position``
        are ``None``.

        Args:
            record_id: The record to locate.
            table_name: Table to navigate (defaults to the record table).
            where: Where clause matching the explorer's active filter.
            sortcol: Column to order by (defaults to ``id``).
            order: Sort order, ``"asc"`` or ``"desc"`` (defaults to ``"asc"``).

        Returns:
            ``{"prev": str | None, "next": str | None, "position": int | None,
            "total": int}``.
        """
        table = self.open_table(table_name)
        total = self.count_rows_where(table_name, where or None)

        sortcol = sortcol or "id"
        descending = order == "desc"
        # The column sorted on is read too: the query orders only on what it selects.
        query = TableQueryBuilder(table, self._db_connection).select(["id"] if sortcol == "id" else ["id", sortcol])
        if where is not None:
            query = query.where(where)
        if sortcol == "id":
            query = query.order_by("id", descending)
        else:
            query = query.order_by([sortcol, "id"], [descending, False])
        ordered_ids = [row["id"] for row in query.to_list()]

        try:
            index = ordered_ids.index(record_id)
        except ValueError:
            return {"prev": None, "next": None, "position": None, "total": total}

        return {
            "prev": ordered_ids[index - 1] if index > 0 else None,
            "next": ordered_ids[index + 1] if index < len(ordered_ids) - 1 else None,
            "position": index + 1,
            "total": total,
        }

    @dataset_write
    def compute_view_embeddings(self, table_name: str, data: list[dict]) -> None:
        """Compute the view embeddings via the embedding function stored in the table metadata.

        Args:
            table_name: Table name containing the view embeddings.
            data: Data to compute. Dictionary representing a view embedding without the vector field.
        """
        table_schema = self.info.tables[table_name]
        if not issubclass(table_schema, ViewEmbedding):
            raise DatasetAccessError(f"Table {table_name} is not a view embedding table")
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise DatasetAccessError("Data must be a list of dictionaries")
        for item in data:
            if "shape" not in item:
                item["shape"] = []
        table = self.open_table(table_name)
        data = pa.Table.from_pylist(
            data, schema=table_schema.to_arrow_schema(remove_vector=True, remove_metadata=True)
        )
        table.add(data)
        return None

    @dataset_write
    def add_data(
        self,
        table_name: str,
        data: list[LanceModel],
        ignore_integrity_checks: list[IntegrityCheck] | None = None,
        raise_or_warn: Literal["raise", "warn", "none"] = "raise",
    ) -> list[LanceModel]:
        """Add data to a table.

        Args:
            table_name: Table name.
            data: Data to add.
            ignore_integrity_checks: List of integrity checks to ignore.
            raise_or_warn: Whether to raise or warn on integrity errors.

        Returns:
            The added data.
        """
        actual_table_name = table_name

        if not all((isinstance(item, type(data[0])) for item in data)) or not set(
            type(data[0]).model_fields.keys()
        ) == set(self.info.tables[actual_table_name].model_fields.keys()):
            raise DatasetAccessError(
                f"All data must be instances of the table type {self.info.tables[actual_table_name]}."
            )
        _validate_raise_or_warn(raise_or_warn)

        table = self.open_table(actual_table_name)
        if raise_or_warn != "none":
            handle_integrity_errors(
                check_table_integrity(actual_table_name, self, data, False, ignore_integrity_checks), raise_or_warn
            )
        for d in data:
            if hasattr(d, "created_at"):
                d.created_at = datetime.now()
            if hasattr(d, "updated_at"):
                d.updated_at = d.created_at if hasattr(d, "created_at") else datetime.now()
        table.add(self.with_empty_arrays(table, data))
        self.wrote(actual_table_name, data)

        return data

    # ------------------------------------------------------------------
    # Dependency order for multi-table inserts
    # ------------------------------------------------------------------

    _INSERT_ORDER: list[SchemaGroup] = [
        SchemaGroup.RECORD,
        SchemaGroup.VIEW,
        SchemaGroup.TIMESERIES,
        SchemaGroup.ENTITY,
        SchemaGroup.ENTITY_DYNAMIC_STATE,
        SchemaGroup.ANNOTATION,
        SchemaGroup.EMBEDDING,
    ]

    def _table_insert_order(self, table_names: list[str]) -> list[str]:
        """Return *table_names* sorted by FK dependency (parents first)."""
        group_index = {g: i for i, g in enumerate(self._INSERT_ORDER)}

        def _sort_key(name: str) -> int:
            for group, tables in self.info.groups.items():
                if name in tables:
                    return group_index.get(group, len(self._INSERT_ORDER))
            return len(self._INSERT_ORDER)

        return sorted(table_names, key=_sort_key)

    # ------------------------------------------------------------------
    # Multi-table insert
    # ------------------------------------------------------------------

    @dataset_write
    def add_records(
        self,
        data: dict[str, LanceModel | list[LanceModel]],
        check_integrity: Literal["raise", "warn", "none"] = "raise",
        stamp_timestamps: bool = True,
    ) -> None:
        """Insert rows into multiple tables in a single call.

        Accepts the same ``dict[str, LanceModel | list[LanceModel]]``
        format yielded by :meth:`DatasetBuilder.generate_data`.  Tables
        are flushed in dependency order (source -> record -> view ->
        entity -> entity_dynamic_state -> annotation -> embedding) so
        that foreign-key constraints are satisfied.

        Args:
            data: Mapping of table name to one or more rows to insert.
                ``None`` or empty-list values are silently skipped.
            check_integrity: Integrity-check mode.
                ``"raise"`` (default) aborts on the first error,
                ``"warn"`` emits warnings, ``"none"`` skips validation.
            stamp_timestamps: Overwrite ``created_at``/``updated_at`` with
                now (default). Importers pass ``False`` so explicitly
                provided timestamps (e.g. a re-imported export) survive;
                rows without explicit values keep their construction-time
                defaults, which are equally "now".
        """
        # Normalize values to lists and filter empties
        normalized: dict[str, list[LanceModel]] = {}
        for table_name, value in data.items():
            if value is None:
                continue
            rows = value if isinstance(value, list) else [value]
            if not rows:
                continue
            normalized[table_name] = rows

        if not normalized:
            return

        # Determine insertion order
        ordered_tables = self._table_insert_order(list(normalized.keys()))

        for table_name, rows in normalized.items():
            normalized[table_name] = self._in_time_order(table_name, rows)

        # Integrity checks: build pending_ids so that sibling tables in
        # the same batch can resolve each other's FKs
        if check_integrity != "none":
            pending_ids: dict[str, set[str]] = {
                tname: {row.id for row in rows if row.id} for tname, rows in normalized.items() if rows
            }
            known_ids: dict[str, set[str]] = {tname: set() for tname in normalized}

            for table_name in ordered_tables:
                rows = normalized[table_name]
                validate_batch(
                    table_name,
                    rows,
                    known_ids,
                    self,
                    raise_or_warn=check_integrity,
                    pending_ids=pending_ids,
                )
                # After validation, promote to known_ids so downstream
                # tables can reference them
                for row in rows:
                    if row.id:
                        known_ids[table_name].add(row.id)

        # Insert into LanceDB in dependency order
        for table_name in ordered_tables:
            rows = normalized[table_name]
            if stamp_timestamps:
                for row in rows:
                    if hasattr(row, "created_at"):
                        row.created_at = datetime.now()
                    if hasattr(row, "updated_at"):
                        row.updated_at = row.created_at if hasattr(row, "created_at") else datetime.now()
            table = self.open_table(table_name)
            table.add(self.with_empty_arrays(table, rows))
            self.wrote(table_name, rows)

    @dataset_write
    def merge_records(
        self,
        data: dict[str, LanceModel | list[LanceModel] | pa.RecordBatch | pa.Table],
        check_integrity: Literal["raise", "warn", "none"] = "raise",
        known_ids: dict[str, set[str]] | None = None,
        keep_attributes: bool = False,
    ) -> dict[str, int]:
        """Upsert rows into multiple tables in a single call.

        The multi-table counterpart of :meth:`update_data` and the idempotent
        counterpart of :meth:`add_records`: rows whose ``id`` already exists
        are updated, new ids are inserted, so re-running the same payload
        converges instead of duplicating. Tables are processed in FK
        dependency order (record → view → entity → … → annotation).

        Args:
            data: Mapping of table name to one or more rows, or to an Arrow
                ``RecordBatch``/``Table``. Arrow payloads currently require
                ``check_integrity="none"`` — vectorized Arrow integrity checks
                land with the import engine (spec §8); missing
                ``created_at``/``updated_at`` columns are appended to Arrow
                payloads so the LanceDB schema cast cannot fail on them.
            check_integrity: Integrity-check mode for row payloads. Uniqueness
                against already-stored ids is intentionally not enforced
                (existing ids are updates by design); in-batch duplicates,
                missing ids, and foreign keys are checked.
            known_ids: Optional ``table → ids`` mapping (e.g. an import
                engine's id ledger) used to resolve foreign keys without DB
                lookups.
            keep_attributes: Whether a stored row keeps its value of each attribute, and a
                record its status and its comment, when the new row was built without it. So
                does an image keep its size, when the new row has its address and no size.
                The default writes the default of the column over it.

        Returns:
            Mapping of table name to number of rows upserted.
        """
        row_payloads: dict[str, list[LanceModel]] = {}
        arrow_payloads: dict[str, pa.Table] = {}
        for table_name, value in data.items():
            if value is None:
                continue
            if isinstance(value, pa.RecordBatch):
                value = pa.Table.from_batches([value])
            if isinstance(value, pa.Table):
                if value.num_rows:
                    arrow_payloads[table_name] = value
                continue
            rows = value if isinstance(value, list) else [value]
            if rows:
                row_payloads[table_name] = rows

        if not row_payloads and not arrow_payloads:
            return {}

        ordered_tables = self._table_insert_order([*row_payloads.keys(), *arrow_payloads.keys()])

        for table_name, rows in row_payloads.items():
            row_payloads[table_name] = self._in_time_order(table_name, rows)

        if check_integrity != "none":
            pending_ids: dict[str, set[str]] = {
                tname: {row.id for row in rows if row.id} for tname, rows in row_payloads.items()
            }
            accumulated: dict[str, set[str]] = {tname: set(ids) for tname, ids in (known_ids or {}).items()}
            for table_name in ordered_tables:
                rows_to_check = row_payloads.get(table_name)
                if rows_to_check is None:
                    continue
                # Upsert semantics: ids already known for the target table are
                # legal (they are updates), so uniqueness applies only inside
                # the batch; other tables' known ids still resolve FKs.
                upsert_known = {tname: ids for tname, ids in accumulated.items() if tname != table_name}
                validate_batch(
                    table_name,
                    rows_to_check,
                    upsert_known,
                    self,
                    raise_or_warn=check_integrity,
                    pending_ids=pending_ids,
                )
                accumulated.setdefault(table_name, set()).update(row.id for row in rows_to_check if row.id)
            for table_name in ordered_tables:
                arrow_batch = arrow_payloads.get(table_name)
                if arrow_batch is None:
                    continue
                upsert_known = {tname: ids for tname, ids in accumulated.items() if tname != table_name}
                validate_arrow_batch(
                    table_name,
                    arrow_batch,
                    upsert_known,
                    self,
                    raise_or_warn=check_integrity,
                    pending_ids=pending_ids,
                )
                if "id" in arrow_batch.schema.names:
                    accumulated.setdefault(table_name, set()).update(
                        value.as_py() for value in arrow_batch.column("id") if value.as_py()
                    )

        counts: dict[str, int] = {}
        for table_name in ordered_tables:
            table = self.open_table(table_name)
            if table_name in row_payloads:
                rows = row_payloads[table_name]
                self._stamp_upsert_timestamps(table, rows)
                if keep_attributes:
                    self._keep_known_sizes(table, rows)
                self._upsert(table, self._with_stored_attributes(table, rows) if keep_attributes else rows)
                self.wrote(table_name, rows)
                counts[table_name] = len(rows)
            else:
                arrow_table = self._with_timestamp_columns(table, arrow_payloads[table_name])
                self._upsert(table, arrow_table)
                self.wrote(table_name, arrow_table)
                counts[table_name] = arrow_table.num_rows

        return counts

    def _upsert(self, table: LanceTable, data: list[LanceModel] | pa.Table) -> None:
        """Write rows over those that have their ids, and add the others."""
        data = self.with_empty_arrays(table, self._in_table_order(table, data))
        data = self._as_plain_lists(table, data)
        table.merge_insert("id").when_matched_update_all().when_not_matched_insert_all().execute(data)

    @staticmethod
    def with_empty_arrays(table: LanceTable, data: list[LanceModel] | pa.Table) -> list[LanceModel] | pa.Table:
        """Give LanceDB what it stores for an array (`NDArray`) that has no value: it refuses a null (`as_stored`).

        Args:
            table: The table that is written.
            data: The rows.

        Returns:
            The rows as they came, or as an Arrow table when one of them has an array without a value.
        """
        arrays = [field.name for field in table.schema if field.nullable and is_array(field.type)]
        if not isinstance(data, pa.Table):
            if not any(getattr(row, name, data) is None for name in arrays for row in data):
                return data
            data = Dataset._as_arrow(data, list(type(data[0]).model_fields))
        for name in set(arrays) & set(data.schema.names):
            values = data.column(name)
            if pa.types.is_null(values.type):  # no row has a value
                values = pa.chunked_array([pa.nulls(len(values), table.schema.field(name).type)])
            data = data.set_column(data.schema.get_field_index(name), name, as_stored(values))
        return data

    @staticmethod
    def _as_plain_lists(table: LanceTable, data: list[LanceModel] | pa.Table) -> list[LanceModel] | pa.Table:
        """Have a merge take lists of decimal numbers as a plain write does, where it takes them for embeddings.

        It refuses lists named `vector` that differ in length, hold a NaN or are all null, and a null among lists of a
        fixed length (`Vector`). An attribute can be either (DATA-80). LanceDB does not look into a list view, which it
        casts to the type of the table: no value changes. Vectors of a fixed length without a null are left alone.
        """
        vectors = [
            field
            for field in table.schema
            if (pa.types.is_list(field.type) and field.name == VECTOR_COLUMN_NAME)
            or pa.types.is_fixed_size_list(field.type)
            if pa.types.is_floating(field.type.value_type)
        ]
        if not vectors or not data:
            return data
        if not isinstance(data, pa.Table):
            data = Dataset._as_arrow(data, list(type(data[0]).model_fields))
        for field in vectors:
            position = data.schema.get_field_index(field.name)
            if position < 0 or (pa.types.is_fixed_size_list(field.type) and not data.column(position).null_count):
                continue
            lists = pa.concat_arrays(data.column(position).cast(pa.list_(field.type.value_type)).chunks)
            sizes = pc.fill_null(pc.list_value_length(lists), 0)
            view = pa.ListViewArray.from_arrays(lists.offsets[:-1], sizes, lists.values, mask=lists.is_null())
            data = data.set_column(position, field.name, view)
        return data

    @staticmethod
    def _in_table_order(table: LanceTable, data: list[LanceModel] | pa.Table) -> list[LanceModel] | pa.Table:
        """Give an upsert every column of the table, in the order the table stores them.

        A column added to a table lands at the end of the Lance schema, while the pydantic schema
        may declare it elsewhere, and the rows of an import may lack a column of the table. Lance's
        ``merge_insert`` does not match columns by name once the ``id`` index covers fragments
        written in the other order: the upsert then fails, or corrupts the match ("fragment id does
        not exist", "ambiguous merge insert"). It refuses rows that lack a column which cannot be
        null, even for an id that it knows, and new rows that lack an array. Rows whose schema
        already matches the table are passed through untouched.

        A column that the rows lack keeps the value that is stored for a known id, and is null for
        a new one. Rows that name a column the table does not store reach Lance as they came, which
        refuses them: rebuilding them against the table's schema would drop it, and the write would
        be answered as stored. So does a new row that lacks a column which cannot be null.
        """
        if not isinstance(data, pa.Table) and not data:
            return data
        names = table.schema.names
        fields = data.schema.names if isinstance(data, pa.Table) else list(type(data[0]).model_fields)
        if fields != names and set(fields) <= set(names) and "id" in fields:
            if not isinstance(data, pa.Table):
                data = Dataset._as_arrow(data, [name for name in names if name in fields])
            data = Dataset._with_stored_columns(table, data, [name for name in names if name not in fields])
            if len(data.schema.names) == len(names):
                data = data.select(names)
        return data

    @staticmethod
    def _as_arrow(rows: list[LanceModel], columns: list[str]) -> pa.Table:
        """These columns of the rows, with the types of their own class: Lance casts them to those of the table.

        It refuses a value that the table cannot hold, where PyArrow, given the types of the table, stores 7 for 7.5.
        """
        types = type(rows[0]).to_arrow_schema()
        schema = pa.schema([types.field(name) for name in columns])
        return pa.Table.from_pylist([row.model_dump(include=set(columns)) for row in rows], schema=schema)

    @staticmethod
    def _with_stored_columns(table: LanceTable, data: pa.Table, columns: list[str]) -> pa.Table:
        """Add columns to rows: the values that the table stores for their ids, and null for the ids it lacks.

        The rows come back as they were when one of these columns cannot be null: Lance then says that they lack it.
        A video that gets other bytes loses the playback copy of those that it had (DATA-82).
        """
        if not columns:
            return data
        blobs = table.blob_columns()
        ids = data.column("id").to_pylist()
        known = unique_list([id for id in ids if id is not None])
        found = [
            table.search(None)
            .select(["id", *columns])
            .where(f"id IN {to_sql_list(known[start : start + IDS_PER_QUERY])}")
            .limit(None)
            .to_arrow(blob_mode="bytes")
            for start in range(0, len(known), IDS_PER_QUERY)
        ]
        stored = pa.concat_tables(found) if found else table.schema.empty_table()
        position = {id: index for index, id in enumerate(stored.column("id").to_pylist())}
        rows = pa.array([position.get(id) for id in ids], pa.int64())
        whole = data
        for name in columns:
            field, values = table.schema.field(name), stored.column(name).take(rows)
            if values.null_count and not field.nullable:
                return data
            if name in blobs:
                if name == "playback_bytes" and "raw_bytes" in data.schema.names:
                    values = pa.nulls(len(ids), pa.large_binary())
                field = pa.field(name, values.type)  # Lance makes a blob of the bytes
            whole = whole.append_column(field, values)
        return whole

    def _in_time_order(self, table_name: str, rows: list[LanceModel]) -> list[LanceModel]:
        """Sort the rows of a table that has a time by it, so that it stores together what is read together."""
        schema = self.info.tables.get(table_name)
        if schema is None or not issubclass(schema, _SCHEMAS_WITH_A_TIME):
            return rows
        return sorted(rows, key=lambda row: getattr(row, "timestamp", 0))

    def _stamp_upsert_timestamps(self, table: LanceTable, rows: list[LanceModel]) -> None:
        """Stamp ``updated_at`` and preserve stored ``created_at`` for existing rows."""
        if not rows or not (hasattr(rows[0], "created_at") or hasattr(rows[0], "updated_at")):
            return

        stored_created_at: dict[str, datetime | None] = {}
        if hasattr(rows[0], "created_at"):
            row_ids = {row.id for row in rows if row.id}
            if row_ids:
                stored_created_at = {
                    stored["id"]: stored["created_at"]
                    for stored in TableQueryBuilder(table, self._db_connection)
                    .select(["id", "created_at"])
                    .where(f"id in {to_sql_list(row_ids)}")
                    .to_list()
                }

        for row in rows:
            now = datetime.now()
            if hasattr(row, "updated_at"):
                row.updated_at = now
            if hasattr(row, "created_at"):
                existing = stored_created_at.get(row.id)
                row.created_at = existing if existing is not None else now

    def _keep_known_sizes(self, table: LanceTable, rows: list[LanceModel]) -> None:
        """Give the rows of images that have an address and no size the size that is stored with this address."""
        if not {"uri", "width", "height"} <= canonical_base_schema_for_schema(type(rows[0])).model_fields.keys():
            return
        unsized = {row.id: row for row in rows if row.uri and not (row.width and row.height)}
        ids = list(unsized)
        for start in range(0, len(ids), IDS_PER_QUERY):
            stored = table.search(None).select(["id", "uri", "width", "height"])
            of_ids = f"id IN {to_sql_list(ids[start : start + IDS_PER_QUERY])}"
            for known in stored.where(of_ids).limit(None).to_list():
                if unsized[known["id"]].uri == known["uri"]:
                    unsized[known["id"]].width, unsized[known["id"]].height = known["width"], known["height"]

    def _with_stored_attributes(self, table: LanceTable, rows: list[LanceModel]) -> list[LanceModel] | pa.Table:
        """Rows to write, where those that are stored already keep each attribute that they were built without.

        It is kept as the table holds it: the class of the rows can give it another type.
        """
        base = canonical_base_schema_for_schema(type(rows[0]))
        # A person sets the status and the comment of a record too.
        attributes = type(rows[0]).model_fields.keys() - (set() if base is Record else base.model_fields.keys())
        unset = {row.id: attributes - row.model_fields_set for row in rows if row.id}
        columns = sorted(set().union(*unset.values()) & set(table.schema.names))
        if not columns:
            return rows
        ids = list(unset)
        found = [
            table.search(None)
            .select(["id", *columns])
            .where(f"id IN {to_sql_list(ids[start : start + IDS_PER_QUERY])}")
            .limit(None)
            .to_arrow()
            for start in range(0, len(ids), IDS_PER_QUERY)
        ]
        stored = pa.concat_tables(found)
        if not stored.num_rows:
            return rows
        position = {id: index for index, id in enumerate(stored.column("id").to_pylist())}
        data = self._as_arrow(rows, list(type(rows[0]).model_fields))
        for name in columns:
            field = table.schema.field(name)
            kept = [position.get(row.id) if name in unset.get(row.id, ()) else None for row in rows]
            # The value that a row does not write may have no place in the table.
            written = [index for index, of_table in enumerate(kept) if of_table is None]
            values = data.column(name).take(pa.array(written, pa.int64())).cast(field.type)
            both = pa.chunked_array([*values.chunks, *stored.column(name).chunks])
            rank = iter(range(len(written)))
            taken = [next(rank) if of_table is None else len(written) + of_table for of_table in kept]
            column = both.take(pa.array(taken, pa.int64()))
            data = data.set_column(data.schema.get_field_index(name), field, column)
        return data

    def _with_timestamp_columns(self, table: LanceTable, arrow_table: pa.Table) -> pa.Table:
        """Append missing ``created_at``/``updated_at`` columns to an Arrow payload."""
        table_schema = table.schema
        present = set(arrow_table.schema.names)
        now = datetime.now()
        for column in ("created_at", "updated_at"):
            if column in table_schema.names and column not in present:
                field = table_schema.field(column)
                arrow_table = arrow_table.append_column(field, pa.array([now] * arrow_table.num_rows, type=field.type))
        return arrow_table

    # Standard filter columns the REST/query layers put in where clauses, with
    # the index type suited to their cardinality. When EVERY predicate column
    # of a query is index-covered, lancedb applies limit/offset after the
    # filter — TableQueryBuilder's fast path depends on this census.
    FILTER_INDEX_COLUMNS: ClassVar[dict[str, str]] = {
        "id": "BTREE",
        "record_id": "BTREE",
        "entity_id": "BTREE",
        "view_id": "BTREE",
        "frame_id": "BTREE",
        "tracklet_id": "BTREE",
        "frame_index": "BTREE",
        "logical_name": "BITMAP",
        "split": "BITMAP",
        "status": "BITMAP",
        "source_type": "BITMAP",
    }

    @dataset_write
    def create_scalar_indexes(
        self,
        columns: Sequence[str] | None = None,
        tables: Sequence[str] | None = None,
    ) -> None:
        """Create scalar indexes on the given columns of the given tables.

        Idempotent: columns that are already indexed or absent from a table's
        schema are skipped, and so is an attribute that has the name of a standard
        filter column and another type (DATA-80). Indexes make ``merge_insert``, foreign-key lookups,
        export paging, and filtered pagination scale past full-table scans.

        Args:
            columns: Column names to index where present. Defaults to the
                standard filter columns (``FILTER_INDEX_COLUMNS``).
            tables: Table names to index. Defaults to every dataset table.
        """
        wanted = list(columns) if columns is not None else list(self.FILTER_INDEX_COLUMNS)
        table_names = list(tables) if tables is not None else list(self.info.tables.keys())
        with self.write_lock():
            for table_name in table_names:
                table = self.open_table(table_name)
                indexed_columns: set[str] = set()
                for index in table.list_indices():
                    indexed_columns.update(getattr(index, "columns", None) or [])
                types = {field.name: field.type for field in table.schema}
                for column in wanted:
                    if column in self.FILTER_INDEX_COLUMNS and not _is_text_or_whole_number(types.get(column)):
                        continue
                    if column in types and column not in indexed_columns:
                        table.create_scalar_index(column, index_type=self.FILTER_INDEX_COLUMNS.get(column, "BTREE"))

    # ------------------------------------------------------------------
    # Cross-process cache invalidation
    # ------------------------------------------------------------------

    _cache_invalidation_hooks: ClassVar[list[Callable[[str], None]]] = []

    @classmethod
    def register_cache_invalidation_hook(cls, hook: Callable[[str], None]) -> None:
        """Register a callable invoked with a dataset id when its caches must be dropped."""
        if hook not in cls._cache_invalidation_hooks:
            cls._cache_invalidation_hooks.append(hook)

    @classmethod
    def invalidate_caches(cls, dataset_id: str) -> None:
        """Notify registered caches that a dataset changed on disk (e.g. after an import)."""
        for hook in cls._cache_invalidation_hooks:
            try:
                hook(dataset_id)
            except Exception as exc:
                logger.warning("Cache invalidation hook %r failed for dataset %s: %s", hook, dataset_id, exc)

    @dataset_write
    def delete_data(self, table_name: str, ids: list[str]) -> list[str]:
        """Delete data from a table.

        Args:
            table_name: Table name.
            ids: Ids to delete.

        Returns:
            The list of ids not found.
        """
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise DatasetAccessError("ids must be a list of strings")

        set_ids = set(ids)

        table = self.open_table(table_name)
        sql_ids = to_sql_list(set_ids)

        ids_found = {
            row["id"]
            for row in TableQueryBuilder(table, self._db_connection)
            .select(["id"])
            .where(f"id in {to_sql_list(ids)}")
            .to_list()
        }
        ids_not_found = [id for id in set_ids if id not in ids_found]

        table.delete(where=f"id in {sql_ids}")
        self._deleted(table_name, ids)

        return ids_not_found

    @dataset_write
    def delete_records(self, ids: list[str]) -> list[str]:
        """Delete records and all associated data across all tables.

        Cascading deletion: deletes from the record table first, then from all
        auxiliary tables where ``record_id`` matches the given ids.

        Args:
            ids: Record ids to delete.

        Returns:
            The list of ids not found in the record table.
        """
        sql_ids = to_sql_list(ids)

        ids_not_found = []
        for table_name in self.info.tables.keys():
            if table_name == SchemaGroup.RECORD.value:
                ids_not_found = self.delete_data(table_name, ids)
            else:
                table = self.open_table(table_name)
                table_ids = (
                    table.search()
                    .select(["id"])
                    .where(f"record_id in {sql_ids}")
                    .limit(None)
                    .to_arrow()["id"]
                    .to_pylist()
                )
                if table_ids == []:
                    continue
                table_sql_ids = to_sql_list(table_ids)
                table.delete(where=f"id in {table_sql_ids}")
                self._deleted(table_name, table_ids)
        return ids_not_found

    @overload
    def update_data(
        self,
        table_name: str,
        data: list[LanceModel],
        return_separately: Literal[False] = False,
        ignore_integrity_checks: list[IntegrityCheck] | None = None,
        raise_or_warn: Literal["raise", "warn", "none"] = "raise",
    ) -> list[LanceModel]: ...
    @overload
    def update_data(
        self,
        table_name: str,
        data: list[LanceModel],
        return_separately: Literal[True],
        ignore_integrity_checks: list[IntegrityCheck] | None = None,
        raise_or_warn: Literal["raise", "warn", "none"] = "raise",
    ) -> tuple[list[LanceModel], list[LanceModel]]: ...
    @dataset_write
    def update_data(
        self,
        table_name: str,
        data: list[LanceModel],
        return_separately: bool = False,
        ignore_integrity_checks: list[IntegrityCheck] | None = None,
        raise_or_warn: Literal["raise", "warn", "none"] = "raise",
    ) -> list[LanceModel] | tuple[list[LanceModel], list[LanceModel]]:
        """Update data in a table (upsert).

        Args:
            table_name: Table name.
            data: Data to update.
            return_separately: Whether to return separately added and updated data.
            ignore_integrity_checks: List of integrity checks to ignore.
            raise_or_warn: Whether to raise or warn on integrity errors.

        Returns:
            If ``return_separately`` is True, returns (updated_data, added_data).
            Otherwise, returns the full data list.
        """
        actual_table_name = table_name

        if not all((isinstance(item, type(data[0])) for item in data)) or not set(
            type(data[0]).model_fields.keys()
        ) == set(self.info.tables[actual_table_name].model_fields.keys()):
            raise DatasetAccessError(
                f"All data must be instances of the table type {self.info.tables[actual_table_name]}."
            )
        _validate_raise_or_warn(raise_or_warn)

        table = self.open_table(actual_table_name)
        if raise_or_warn != "none":
            handle_integrity_errors(
                check_table_integrity(actual_table_name, self, data, True, ignore_integrity_checks), raise_or_warn
            )
        set_ids = {item.id for item in data}
        has_timestamps = hasattr(data[0], "created_at") if data else False

        if has_timestamps:
            ids_found: dict[str, datetime | None] = {
                row["id"]: row["created_at"]
                for row in TableQueryBuilder(table, self._db_connection)
                .select(["id", "created_at"])
                .where(f"id in {to_sql_list(set_ids)}")
                .to_list()
            }
        else:
            ids_found = {
                row["id"]: None
                for row in TableQueryBuilder(table, self._db_connection)
                .select(["id"])
                .where(f"id in {to_sql_list(set_ids)}")
                .to_list()
            }

        for d in data:
            if hasattr(d, "updated_at"):
                d.updated_at = datetime.now()
            if d.id not in ids_found and hasattr(d, "created_at"):
                d.created_at = d.updated_at if hasattr(d, "updated_at") else datetime.now()
        self._upsert(table, data)
        self.wrote(actual_table_name, data)

        if not return_separately:
            return data

        updated_data, added_data = [], []
        for d in data:
            if d.id not in ids_found:
                added_data.append(d)
            else:
                updated_data.append(d)

        return updated_data, added_data

    # ------------------------------------------------------------------
    # Record-level embeddings & semantic search
    # ------------------------------------------------------------------

    def _embedding_space(self, model: str | None) -> EmbeddingSpace:
        """The space a reader names — its id or its model's name —, the default one when none is named.

        Raises:
            DatasetAccessError: The dataset has no embeddings, or none of that model.
        """
        space = self._embedding_spaces.find(model)
        if space is None:
            if model:
                raise DatasetAccessError(f"Dataset {self.id} has no embeddings of model '{model}'.")
            raise DatasetAccessError(f"Dataset {self.id} has no record embeddings.")
        return space

    def _space_written(self, space_id: str | None) -> EmbeddingSpace:
        """The space a writer names, by its id only — a name two checkpoints share names no single one —;
        the default one when None.

        Raises:
            ValueError: The id is empty: the default one is None, not an empty name.
            DatasetAccessError: The dataset has no space of this id, or none at all.
        """
        if space_id is None:
            return self._embedding_space(None)
        if not space_id:
            raise ValueError("An embedding space is named by its id; None names the default one.")
        space = self._embedding_spaces.get(space_id)
        if space is None:
            raise DatasetAccessError(f"Dataset {self.id} has no embedding space '{space_id}'.")
        return space

    def record_embedding_spaces(self) -> list[dict[str, Any]]:
        """Every embedding space of the dataset, one per model, in the order they were created — a model
        recomputed from nothing last.

        Returns:
            Each space's description (`EmbeddingSpace.as_document`), with `default` saying whether
            a search uses it when no model is named.
        """
        return [
            {**space.as_document(), "default": space.id == self._embedding_spaces.default}
            for space in self._embedding_spaces.spaces
        ]

    def has_record_embeddings(self, model: str | None = None) -> bool:
        """Whether this dataset has embeddings: of the model named — its space's id or its name —, or any."""
        return self._embedding_spaces.find(model) is not None

    def record_embedding_space(self, model: str | None = None) -> dict[str, Any] | None:
        """One model's embedding space — its id, table, model, checkpoint, dimension, metric —, or None.

        Args:
            model: The model — its space's id or its name —; the default one when None.
        """
        space = self._embedding_spaces.find(model)
        return space.as_document() if space is not None else None

    def matching_record_embedding_space(
        self, model_id: str, checkpoint: str = "", dim: int | None = None
    ) -> dict[str, Any] | None:
        """The space of a model known by its name and checkpoint (`EmbeddingSpace.is_model`), or None.

        For a writer that knows the model it runs rather than its space: the space to index, or to
        empty before computing the model again.

        Args:
            model_id: The model's name.
            checkpoint: The weights loaded under that name; empty when the caller cannot tell.
            dim: The vectors' dimension, when known: it tells apart two checkpoints a space or the
                caller does not name.
        """
        space = self._embedding_spaces.matching(model_id, checkpoint or "", dim)
        return space.as_document() if space is not None else None

    def record_embedding_health(self, model: str | None = None, media: int | None = None) -> dict[str, Any]:
        """Health check of one model's embedding storage.

        The description alone advertises semantic search; the physical LanceDB table is only
        touched at query time, so a crashed job or external deletion can leave the feature
        advertised but broken. This reads no vector, but it is not metadata only: it reads the
        `view_id` of every row of the space's table to count the media embedded, and counts
        the rows of each image table. Its cost grows with the number of vectors, and it runs
        before every semantic search and every request for the explorer's filter schema;
        keeping it cheap is an open question (`docs/OPEN_QUESTIONS.md`).

        An embedding belongs to a medium, so completeness is counted in media: ``partial``
        means some still image has no vector. Counting records instead said "complete" for a
        record with one camera embedded out of six, and "partial" forever on a dataset whose
        records hold no image at all, such as nuScenes' lidar sweeps.

        Args:
            model: The model — its space's id or its name —; the default one when None.
            media: The still images the dataset holds, when the caller counted them already — for
                the health of several spaces —; counted when None.

        Returns:
            ``{"status", "id", "model_id", "checkpoint", "dim", "rows", "records", "media",
            "embedded_media", "detail"}`` where status is one of ``absent`` (no such space),
            ``missing_table``, ``empty``, ``dim_mismatch``, ``corrupt`` (a table that cannot be read),
            ``partial`` (fewer media embedded than media) or ``ready``.
        """
        space = self._embedding_spaces.find(model)
        base: dict[str, Any] = {
            "status": "absent",
            "id": None,
            "model_id": None,
            "checkpoint": None,
            "dim": None,
            "rows": 0,
            "records": self.num_rows,
            "media": self._still_image_count() if media is None else media,
            "embedded_media": 0,
            "detail": None,
        }
        if space is None:
            return base
        base.update(id=space.id, model_id=space.model_id, checkpoint=space.checkpoint, dim=space.dim)

        try:
            if space.table not in self._db_connection:
                return {**base, "status": "missing_table", "detail": "The embeddings table is missing."}
            table = self.open_table(space.table)
        except Exception as exc:  # noqa: BLE001 - corrupt storage must degrade, not raise
            return self._unreadable_embeddings(base, exc)

        try:
            rows = table.count_rows()
            vector_field = table.schema.field("vector")
            stored_dim = getattr(vector_field.type, "list_size", None)
        except Exception as exc:  # noqa: BLE001
            return self._unreadable_embeddings(base, exc)

        base["rows"] = rows
        if rows == 0:
            return {**base, "status": "empty", "detail": "The embeddings table has no vectors."}
        if stored_dim is not None and space.dim != int(stored_dim):
            return {
                **base,
                "status": "dim_mismatch",
                "detail": f"Stored vectors have dim {stored_dim} but the descriptor says {space.dim}.",
            }
        # Counted in distinct media rather than rows: a table can hold rows that name no medium
        # (written per record before embeddings were per medium) or two rows for one medium
        # (the application's in-process path next to the worker's), and neither makes a medium
        # embedded.
        try:
            view_ids = table.search().select(["view_id"]).limit(rows).to_arrow().column("view_id").to_pylist()
        except Exception as exc:  # noqa: BLE001
            return self._unreadable_embeddings(base, exc)
        base["embedded_media"] = len({view_id for view_id in view_ids if view_id})
        if base["embedded_media"] < base["media"]:
            return {
                **base,
                "status": "partial",
                "detail": f"{base['embedded_media']} of {base['media']} media embedded.",
            }
        return {**base, "status": "ready"}

    def _unreadable_embeddings(self, health: dict[str, Any], error: Exception) -> dict[str, Any]:
        """The health of a space whose table cannot be read. Why is for the log: the error names files (API-100)."""
        logger.warning("The embeddings of model %s of dataset %s: %s", health["model_id"], self.id, error)
        return {**health, "status": "corrupt", "detail": "The embeddings table cannot be read."}

    def _still_image_count(self) -> int:
        """How many still images the dataset holds — the media an embedding job covers today.

        Video frames are images to the schemas but belong to their video, which no embedding
        job covers yet.
        """
        total = 0
        for table_name, schema in self.info.tables.items():
            if media_type_of(schema) == "image":
                try:
                    total += self.open_table(table_name).count_rows()
                except Exception:  # noqa: BLE001 - a health check must degrade, not raise
                    continue
        return total

    @dataset_write
    def drop_record_embeddings(self, space_id: str | None = None) -> None:
        """Delete one model's embeddings — its space and its table —, or every model's.

        Safe on missing or corrupt tables: used to recompute a model from nothing, or to escape
        a state where the description advertises embeddings whose table is broken. The description
        is written first, the table dropped next: a drop that fails leaves a table no description
        names — which the deletion of every model's collects —, never a description naming no table.
        When the default model goes, the first one left becomes the default.

        Args:
            space_id: The space's id; every model's when None, with the embeddings tables that no space
                names any more. A space the dataset does not hold leaves it as it is.

        Raises:
            ValueError: The id is empty: every model's is None, not an empty name.
        """
        if space_id is None:
            listed = set(self._db_connection.list_tables())
            if self._embedding_spaces.spaces:
                self._redescribe(spaces=EmbeddingSpaces())
            self._drop_embedding_tables({name for name in listed if is_embeddings_table(name)})
            return
        if not space_id:
            raise ValueError("An embedding space is named by its id; every model's is None.")
        spaces = self._embedding_spaces
        space = spaces.get(space_id)
        if space is None:
            return
        self._redescribe(spaces=spaces.without(space.id))
        self._drop_embedding_tables({space.table})

    @dataset_write
    def empty_model_record_embeddings(
        self, model_id: str, checkpoint: str = "", index_type: str | None = None, dim: int | None = None
    ) -> dict[str, Any] | None:
        """Empty the embeddings of a model known by its name and checkpoint, keeping its space.

        For a writer about to compute its model again from nothing: before it knows its vectors'
        dimension — the model's own, unchanged —, or after, its first vectors in hand (`dim`), which
        repairs a space that records another. The space keeps its id, its place and the default a
        search uses; its table is created again, empty, and the space records the checkpoint, the
        vector index and the dimension told. It is looked for and emptied under one lock, the description read
        again under it, so that a space another process recorded meanwhile is found. The other
        models' embeddings are left as they are.

        A caller that does not tell its checkpoint empties only a space recorded without one: a
        space of a checkpoint told may hold another weights' vectors than those the caller runs.

        Args:
            model_id: The model's name.
            checkpoint: The weights loaded under that name; empty when the caller cannot tell.
            index_type: The vector index the table is to get once filled; the space's when None.
            dim: The vectors' dimension, when the caller knows it; the space's when None.

        Returns:
            The space emptied, or None when the dataset holds none of that model.

        Raises:
            AmbiguousModelError: No checkpoint told, and a space of that name records one; or several
                spaces match.
        """
        checkpoint = checkpoint or ""
        spaces = self._embedding_spaces
        if not checkpoint:
            told = [space.checkpoint for space in spaces.spaces if space.model_id == model_id and space.checkpoint]
            if told:
                raise AmbiguousModelError(
                    f"model '{model_id}' holds the embeddings of the checkpoints {', '.join(told)}: the weights "
                    "served now must be told, to know whether they are those"
                )
        space = spaces.matching(model_id, checkpoint, strict=True)
        if space is None:
            return None
        emptied = dataclasses.replace(
            space,
            checkpoint=checkpoint or space.checkpoint,
            index_type=index_type or space.index_type,
            dim=int(dim) if dim else space.dim,
        )
        self._create_embedding_table(emptied, mode="overwrite")
        if emptied != space:
            self._redescribe(spaces=spaces.replacing(emptied))
        return emptied.as_document()

    def _drop_embedding_tables(self, names: set[str]) -> None:
        """Drop these embeddings tables, each as far as it goes: a corrupt one must not block a repair."""
        for table_name in sorted(names):
            try:
                self._db_connection.drop_table(table_name, ignore_missing=True)
            except Exception as exc:  # noqa: BLE001 - dropping a corrupt table must not block repair
                logger.warning("Dataset %s: dropping the embeddings table %s failed: %s", self.path, table_name, exc)
            self._table_handles.pop(table_name, None)

    @dataset_write
    def ensure_record_embedding_space(
        self,
        model_id: str,
        checkpoint: str,
        dim: int,
        metric: str = DEFAULT_METRIC,
        source_view: str = DEFAULT_SOURCE_VIEW,
        index_type: str = DEFAULT_INDEX_TYPE,
    ) -> dict[str, Any]:
        """The space of a model, created with its table when the dataset holds none of it.

        A model is its name and its checkpoint (`EmbeddingSpace.is_model`): another checkpoint is
        another space, and so is a space of that name that does not say its checkpoint at another
        dimension. One that does not say it at this dimension is the model's, and learns it. The
        first space a dataset holds becomes its default. A space whose table went missing gets an
        empty one back. Idempotent: a space there already is left as it is.

        Args:
            model_id: The model's name.
            checkpoint: The weights loaded under that name; empty when the caller cannot tell.
            dim: The vectors' dimension.
            metric: The distance a search ranks them by, for a new space.
            source_view: The views the vectors are computed from, for a new space.
            index_type: The vector index the table gets once filled, for a new space.

        Returns:
            The space's description (`EmbeddingSpace.as_document`).

        Raises:
            DatasetAccessError: The dataset holds that very model — name and checkpoint — at another
                dimension.
            AmbiguousModelError: No checkpoint told, and several spaces of that name at that dimension.
        """
        checkpoint = checkpoint or ""
        dim = int(dim)
        spaces = self._embedding_spaces
        space = spaces.matching(model_id, checkpoint, dim, strict=True)
        if space is None:
            space = spaces.new_space(model_id, checkpoint, dim, metric, source_view, index_type)
            # A table of that name no description names holds nothing to keep: one a run created before
            # failing to record its space, or one a deletion could not drop.
            self._create_embedding_table(space, mode="overwrite")
            self._redescribe(spaces=spaces.with_space(space))
            return space.as_document()
        if space.dim != dim:
            raise DatasetAccessError(
                f"Dataset {self.id} holds embeddings of model '{model_id}' ({checkpoint}) of dimension "
                f"{space.dim}, not {dim}."
            )
        if checkpoint and not space.checkpoint:
            spaces = spaces.with_checkpoint(space, checkpoint)
            space = spaces.get(space.id) or space
            self._redescribe(spaces=spaces)
        if space.table not in self._db_connection:
            self._create_embedding_table(space, mode="create")
        return space.as_document()

    def _create_embedding_table(self, space: EmbeddingSpace, mode: str) -> None:
        """Create a space's table, empty. The space, in the description, declares it."""
        self._db_connection.create_table(
            name=space.table, schema=build_record_embedding_schema(space.dim), mode=mode, embedding_functions=None
        )
        self._table_handles.pop(space.table, None)
        if (writing := self._own_write()) is not None:
            writing.changes.make()

    @dataset_write
    def set_default_record_embedding_space(self, space_id: str) -> dict[str, Any]:
        """Make a space the one a search uses when none is named.

        Args:
            space_id: The space's id.

        Returns:
            The space's description.

        Raises:
            ValueError: The id is empty.
            DatasetAccessError: The dataset has no space of this id.
        """
        if not space_id:
            raise ValueError("An embedding space is named by its id.")
        spaces = self._embedding_spaces
        space = spaces.get(space_id)
        if space is None:
            raise DatasetAccessError(f"Dataset {self.id} has no embedding space '{space_id}'.")
        if spaces.default != space.id:
            self._redescribe(spaces=spaces.with_default(space.id))
        return space.as_document()

    @dataset_write
    def create_record_embedding_table(
        self,
        dim: int,
        model_id: str,
        metric: str = DEFAULT_METRIC,
        source_view: str = DEFAULT_SOURCE_VIEW,
        index_type: str = DEFAULT_INDEX_TYPE,
        checkpoint: str = "",
    ) -> dict[str, Any]:
        """Create a model's embeddings anew — its table empty —, in place of the space it had.

        The other models' embeddings are left as they are, and so is the default model: the new
        space is the default if the one it replaces was, or if it is the dataset's first. For a
        caller that recomputes a model from nothing; `ensure_record_embedding_space` keeps what the
        model wrote. The description is written once, the new table created before and the old one
        dropped after.

        Args:
            dim: Embedding dimensionality.
            model_id: Identifier of the model that produced the vectors.
            metric: Distance metric (``cosine``/``l2``/``dot``).
            source_view: Logical view the embeddings were computed from.
            index_type: LanceDB vector index type to build once populated.
            checkpoint: The weights loaded under that name; empty when the caller cannot tell.

        Returns:
            The new space's description: the table to write the vectors to is its own.

        Raises:
            AmbiguousModelError: No checkpoint told, and several spaces of that name at that dimension.
        """
        checkpoint = checkpoint or ""
        dim = int(dim)
        spaces = self._embedding_spaces
        replaced = spaces.matching(model_id, checkpoint, dim, strict=True)
        kept = spaces.without(replaced.id) if replaced is not None else spaces
        # A space of its own, not `ensure_record_embedding_space`'s: a caller that does not tell its
        # checkpoint would be handed the space of another checkpoint of that name, vectors included.
        space = kept.new_space(model_id, checkpoint, dim, metric, source_view, index_type)
        updated = kept.with_space(space)
        if replaced is not None and replaced.id == spaces.default:
            updated = updated.with_default(space.id)
        self._create_embedding_table(space, mode="overwrite")
        self._redescribe(spaces=updated)
        if replaced is not None and replaced.table != space.table:
            self._drop_embedding_tables({replaced.table})
        return space.as_document()

    @dataset_write
    def upsert_record_embeddings(
        self,
        model_id: str,
        checkpoint: str,
        rows: list[dict[str, Any]],
        metric: str = DEFAULT_METRIC,
        source_view: str = DEFAULT_SOURCE_VIEW,
        index_type: str = DEFAULT_INDEX_TYPE,
    ) -> dict[str, Any]:
        """Write a model's vectors into its space, created when the dataset holds none, replacing rows by id.

        The space is found or created, and the rows written, under one acquisition of the write
        lock, which reads the description again: a space another process created meanwhile is
        found, not created twice, and one it deleted is created again, never written into from
        what this instance last read.

        Args:
            model_id: The model's name.
            checkpoint: The weights loaded under that name; empty when the caller cannot tell.
            rows: Dicts with ``id``, ``record_id``, ``view_id`` and ``vector``, all of one dimension.
            metric: The distance a search ranks them by, for a new space.
            source_view: The views the vectors are computed from, for a new space.
            index_type: The vector index the table gets once filled, for a new space.

        Returns:
            The space's description (`EmbeddingSpace.as_document`).

        Raises:
            ValueError: No row.
            DatasetAccessError: The dataset holds that very model at another dimension.
            AmbiguousModelError: No checkpoint told, and several spaces of that name at that dimension.
        """
        if not rows:
            raise ValueError("No vector to write.")
        space = self.ensure_record_embedding_space(
            model_id, checkpoint, len(rows[0]["vector"]), metric, source_view, index_type
        )
        schema = self.info.tables[space["table"]]
        instances = [
            schema(
                id=row["id"],
                record_id=row["record_id"],
                view_id=row.get("view_id", ""),
                frame_id=row.get("frame_id", ""),
                vector=row["vector"],
            )
            for row in rows
        ]
        self.update_data(space["table"], instances)
        return space

    @dataset_write
    def add_record_embeddings(self, rows: list[dict[str, Any]], space_id: str | None = None) -> None:
        """Append rows to one space's embeddings table (plain float vectors, no model run here).

        Args:
            rows: Dicts with at least ``record_id`` and ``vector``; ``id``/``view_id`` optional.
            space_id: The space's id; the default one when None.

        Raises:
            ValueError: The id is empty.
            DatasetAccessError: The dataset has no such space; `ensure_record_embedding_space` makes one.
        """
        space = self._space_written(space_id)
        schema = self.info.tables[space.table]
        instances = [
            schema(
                id=row.get("id") or shortuuid.uuid(),
                record_id=row["record_id"],
                view_id=row.get("view_id", ""),
                frame_id=row.get("frame_id", ""),
                vector=row["vector"],
            )
            for row in rows
        ]
        self.add_data(space.table, instances, raise_or_warn="none")

    @dataset_write
    def build_record_embedding_index(self, space_id: str | None = None) -> None:
        """Build the vector + record_id indexes on one space's embeddings table.

        The vector (ANN) index needs enough rows to train; when there are too few, it is skipped
        and search falls back to an exact brute-force scan (still correct).

        Args:
            space_id: The space's id; the default one when None.

        Raises:
            ValueError: The id is empty.
            DatasetAccessError: The dataset has no such space.
        """
        space = self._space_written(space_id)
        table = self.open_table(space.table)
        try:
            table.create_scalar_index("record_id", index_type="BTREE")
        except Exception:  # pragma: no cover - already indexed / lancedb quirk
            logger.debug("record_id scalar index already present or unavailable", exc_info=True)
        try:
            table.create_index(metric=space.metric, index_type=space.index_type, vector_column_name="vector")
        except Exception as exc:
            # Typically "not enough rows to train IVF"; brute-force search remains exact.
            logger.info("Skipping record-embedding vector index (%s): %s", space.index_type, exc)

    # How much further a vector search looks when the vectors it found belong to too few
    # records: an embedding belongs to a medium, and a record may hold several — nuScenes has
    # six cameras — so k vectors can cover far fewer than k records.
    _SEARCH_WIDENING_FACTOR = 4

    # Through a vector index, a search reads this many times the candidates it was asked for
    # and ranks them on their full vectors: quantised, an index ranks them only roughly.
    # Measured on 50,000 to 300,000 vectors of 512 dimensions (pixano-worker's
    # scripts/measure_vector_index.py, backend-processing §12): it brings back 99.9% to 100% of
    # the exact nearest records through IVF_SQ, and 97% to 100% through IVF_PQ, where an IVF_PQ
    # index read without it found 32% to 90%, for 4 to 7 ms more. Without an index the search is
    # exact already, and LanceDB ignores it.
    _SEARCH_REFINE_FACTOR = 10

    def search_records(
        self,
        query_vector: Sequence[float] | Sequence[Sequence[float]],
        k: int,
        record_id_filter: list[str] | None = None,
        model: str | None = None,
    ) -> tuple[list[LanceModel], list[float]]:
        """Rank records by similarity of their media's embeddings to a query, in one model's space.

        An embedding belongs to a medium, not to a record: a record's distance is that of its
        closest medium. The query is one vector — a text, an image — or several: the media of
        a record searched "similar to", each searched and the best match kept per record.

        Args:
            query_vector: The query embedding, or a list of them, computed by that model (same
                space and dimension as the stored vectors).
            k: Maximum number of records to return.
            record_id_filter: Optional record-id allowlist applied as a vector-search prefilter.
            model: The model — its space's id or its name —; the default one when None.

        Returns:
            A tuple of ``(records, distances)`` ordered by increasing distance.

        Raises:
            DatasetAccessError: The dataset has no embeddings of that model, or ``k`` is not positive.
        """
        space = self._embedding_space(model)
        if not isinstance(k, int) or k < 1:
            raise DatasetAccessError("k must be a strictly positive integer.")
        if record_id_filter is not None and len(record_id_filter) == 0:
            return [], []

        vectors = cast(list[Sequence[float]], list(query_vector) if _is_nested(query_vector) else [query_vector])
        table = self.open_table(space.table)
        metric = space.metric
        stored = table.count_rows()
        best: dict[str, float] = {}
        for vector in vectors:
            for record_id, distance in self._closest_records(table, vector, metric, k, stored, record_id_filter):
                best[record_id] = min(distance, best.get(record_id, distance))
        if not best:
            return [], []
        ranked = sorted(best.items(), key=lambda item: item[1])[:k]
        record_ids = [record_id for record_id, _ in ranked]

        records = self.get_data(SchemaGroup.RECORD.value, ids=record_ids)
        records = sorted(records, key=lambda record: record_ids.index(record.id))
        return records, [best[record.id] for record in records]

    def _closest_records(
        self,
        table: LanceTable,
        vector: Sequence[float],
        metric: str,
        k: int,
        stored: int,
        record_id_filter: list[str] | None,
    ) -> list[tuple[str, float]]:
        """The closest record of each medium near ``vector``, widening until ``k`` records are found."""
        limit = k
        while True:
            query = (
                table.search(list(vector))
                .metric(metric)
                .refine_factor(self._SEARCH_REFINE_FACTOR)
                # `_distance` named: LanceDB adds it on its own today, and warns it will stop.
                .select(["record_id", "_distance"])
            )
            if record_id_filter is not None:
                query = query.where(f"record_id IN {to_sql_list(record_id_filter)}", prefilter=True)
            results: pl.DataFrame = query.limit(limit).to_polars()
            if results.is_empty():
                return []
            ranked = results.group_by("record_id").agg(pl.min("_distance"))
            # Fewer vectors than asked for means there are no more to find — a prefilter that
            # keeps fewer than k records would otherwise widen up to the whole table.
            if ranked.height >= k or limit >= stored or results.height < limit:
                return list(zip(ranked["record_id"].to_list(), ranked["_distance"].to_list(), strict=True))
            limit *= self._SEARCH_WIDENING_FACTOR

    def semantic_search(
        self, query: str, table_name: str, limit: int, skip: int = 0
    ) -> tuple[list[LanceModel], list[float], list[str]]:
        """Perform a semantic search.

        It searches for the closest records to the query in the table embeddings.

        Args:
            query: Text query for semantic search.
            table_name: Table name for embeddings.
            limit: Limit number of records.
            skip: Skip number of records.

        Returns:
            Tuple of records, distances, and full sorted list of record ids.
        """
        if not isinstance(query, str):
            raise DatasetAccessError("query must be a string.")
        elif not isinstance(table_name, str):
            raise DatasetAccessError("table_name must be a string.")
        elif not isinstance(limit, int) or limit < 1:
            raise DatasetAccessError("limit must be a strictly positive integer.")
        elif not isinstance(skip, int) or skip < 0:
            raise DatasetAccessError("skip must be a positive integer.")
        elif table_name not in self.info.tables:
            raise DatasetAccessError(f"Table {table_name} not found in dataset {self.id}.")
        elif table_name not in self.info.groups.get(SchemaGroup.EMBEDDING, set()) or not is_view_embedding(
            self.info.tables[table_name]
        ):
            raise DatasetAccessError(f"Table {table_name} is not a view embedding table.")

        table = self.open_table(table_name)
        semantic_results: pl.DataFrame = (
            table.search(query).select(["record_id"]).limit(table.count_rows()).to_polars()
        )
        record_results = semantic_results.group_by("record_id").agg(pl.min("_distance")).sort("_distance")
        full_record_ids = record_results["record_id"].to_list()
        record_ids = full_record_ids[skip : skip + limit]

        record_rows = self.get_data(SchemaGroup.RECORD.value, ids=record_ids)
        record_rows = sorted(record_rows, key=lambda x: record_ids.index(x.id))
        distances = [
            record_results.row(by_predicate=(pl.col("record_id") == record.id), named=True)["_distance"]
            for record in record_rows
        ]
        return record_rows, distances, full_record_ids

    @dataset_write
    def add_constraint(
        self,
        table: TableName,
        field_name: str,
        values: List[Union[int, float, str, bool]],
        restricted: bool = True,
    ):
        """Add or replace a constraint.

        Args:
            table: Table name.
            field_name: Name of the field to constrain.
            values: List of allowed values.
            restricted: True if no other values are allowed.
        """
        kinds = [group.value for group, tables in self.info.groups.items() if table in tables]
        if len(kinds) != 1:
            raise ValueError(f"Table {table} does not exist in schema")

        constraint = Constraint(name=field_name, restricted=restricted, values=values)
        self._redescribe(constraints=self.features_values.constraining(kinds[0], table, constraint))
