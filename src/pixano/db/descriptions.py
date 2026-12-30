# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The rows that describe a dataset (DATA-33), read and written.

Every function works in the transaction of its caller: the description is read whole and changed whole.
"""

import json
import logging
from collections import defaultdict
from collections.abc import Iterable, Mapping
from typing import Any

from lancedb.pydantic import LanceModel
from pydantic import ValidationError
from sqlalchemy import Connection, and_, delete, insert, select, update

from pixano.datasets.contents import Incarnation
from pixano.datasets.dataset_features_values import Constraint, DatasetFeaturesValues
from pixano.datasets.dataset_info import LAYOUT_VERSION, DatasetInfo
from pixano.datasets.dataset_schema import _deserialize_table_schema, _serialize_table_schema
from pixano.datasets.description import Description
from pixano.datasets.embedding_spaces import EmbeddingSpace, EmbeddingSpaces
from pixano.datasets.pixel_values import PixelValueSpec
from pixano.datasets.utils.errors import DatasetSpecVersionError
from pixano.schemas import (
    SchemaGroup,
    canonical_table_name_for_schema,
    canonical_table_name_for_slot,
    is_image,
    is_sequence_frame,
    supported_dataset_info_slots,
)
from pixano.statistics.computed import ComputedStatistic

from .tables import (
    Base,
    ConstraintRow,
    DatasetRow,
    EmbeddingSpaceRow,
    IncarnationRow,
    LanceTableRow,
    StatisticRow,
    ViewRow,
)


logger = logging.getLogger(__name__)

_Rows = dict[tuple[Any, ...], dict[str, Any]]
"""Rows of one table, by what tells them apart within an incarnation."""

_KEYS: dict[type[Base], tuple[str, ...]] = {
    LanceTableRow: ("name",),
    ViewRow: ("name",),
    EmbeddingSpaceRow: ("id",),
    StatisticRow: ("level", "name"),
    ConstraintRow: ("table_name", "field"),
}

_WRITTEN_ONCE: dict[type[Base], frozenset[str]] = {ViewRow: frozenset({"pixel_values"})}
"""The columns that a row gets as it is added, and that no change writes again: the pixel values of a view, which
only the import that makes the dataset gives (DATA-62). Those that this release does not read stay as they are."""

_TEXTS = ("description", "size", "workspace", "storage_mode")
"""The columns of an incarnation that `DatasetInfo` names alike."""

_SPACE = ("id", "model_id", "checkpoint", "dim", "metric", "source_view", "index_type")
"""The columns of a space that `EmbeddingSpace` names alike."""

# What was already logged as unreadable: a dataset is read again at each change, and at each listing.
_unreadable: set[tuple[str, str]] = set()


# ----------------------------------------------------------------------
# Reading
# ----------------------------------------------------------------------


def read_infos(
    connection: Connection, incarnations: Iterable[Incarnation] | None = None
) -> dict[Incarnation, DatasetInfo | Exception]:
    """What the datasets are, without their statistics, embedding spaces and constraints. Three queries.

    Args:
        connection: The transaction of the caller.
        incarnations: Those to read. None for all of them.

    Returns:
        The infos. For a dataset that this release cannot read: why, as `DatasetSpecVersionError` when its
        layout is of another version (DATA-65).
    """
    wanted = None if incarnations is None else set(incarnations)
    only = [incarnation.dataset_id for incarnation in wanted] if wanted is not None else None
    tables = _rows_by_incarnation(connection, LanceTableRow, only)
    views = _rows_by_incarnation(connection, ViewRow, only)
    query = select(IncarnationRow.__table__, DatasetRow.name).join(
        DatasetRow, DatasetRow.id == IncarnationRow.dataset_id
    )
    if only is not None:
        query = query.where(IncarnationRow.dataset_id.in_(only))
    infos: dict[Incarnation, DatasetInfo | Exception] = {}
    for row in connection.execute(query).mappings():
        incarnation = Incarnation(row["dataset_id"], row["created_at"])
        if wanted is not None and incarnation not in wanted:
            continue
        if row["spec_version"] != LAYOUT_VERSION:
            # Before anything else is read of it: opened, it would be read wrong, or broken without a word.
            infos[incarnation] = DatasetSpecVersionError(row["name"], row["spec_version"], LAYOUT_VERSION)
            continue
        try:
            infos[incarnation] = _info(row, tables[incarnation], views[incarnation])
        except Exception as error:  # noqa: BLE001 - one dataset must not hide the others
            infos[incarnation] = error
    return infos


def read_description(connection: Connection, incarnation: Incarnation) -> Description | None:
    """The description of a dataset. None when the catalogue does not name this incarnation.

    A computed statistic that this release does not read, composed under a rule that changed since, is left
    out: its column keeps its values, and its row stays until it is computed again.

    Raises:
        DatasetSpecVersionError: Its layout is of another version than the one that this release opens.
    """
    only = [incarnation.dataset_id]
    read = read_infos(connection, [incarnation]).get(incarnation)
    if read is None:
        return None
    if isinstance(read, Exception):
        raise read
    statistics = []
    for row in _rows_by_incarnation(connection, StatisticRow, only)[incarnation]:
        try:
            statistics.append(ComputedStatistic.model_validate(row["computed"]))
        except (ValidationError, TypeError, ValueError) as error:
            what = (incarnation.dataset_id, json.dumps(row["computed"], sort_keys=True, default=str))
            _log_unreadable(what, "Leaving out a computed statistic that this release does not read", error)
    info = read.model_copy(update={"statistics": statistics})
    revision, default_space_id = connection.execute(
        select(IncarnationRow.revision, IncarnationRow.default_space_id).where(is_row_of(incarnation))
    ).one()
    spaces = EmbeddingSpaces(
        tuple(
            EmbeddingSpace(table=row["table_name"], **{name: row[name] for name in _SPACE})
            for row in _rows_by_incarnation(connection, EmbeddingSpaceRow, only)[incarnation]
        ),
        default_space_id,
    )
    constraints: dict[str, list[Constraint]] = defaultdict(list)
    for row in _rows_by_incarnation(connection, ConstraintRow, only)[incarnation]:
        constraints[row["table_name"]].append(Constraint(row["field"], row["restricted"], row["allowed"]))
    groups = {table: group.value for group, tables in info.groups.items() for table in tables}
    # The spaces declare their tables, and not the info.
    groups |= {space.table: SchemaGroup.EMBEDDING.value for space in spaces.spaces}
    return Description(info, spaces, DatasetFeaturesValues.by_group(constraints, groups), revision)


def _rows_by_incarnation(
    connection: Connection, table: type[Base], dataset_ids: list[str] | None
) -> defaultdict[Incarnation, list[Mapping[str, Any]]]:
    query = select(table.__table__)
    columns = table.__table__.columns
    if dataset_ids is not None:
        query = query.where(columns.dataset_id.in_(dataset_ids))
    query = query.order_by(columns.position if "position" in columns else columns.name)
    found: defaultdict[Incarnation, list[Mapping[str, Any]]] = defaultdict(list)
    for row in connection.execute(query).mappings():
        found[Incarnation(row["dataset_id"], row["created_at"])].append(row)
    return found


def _info(row: Mapping[str, Any], tables: list[Mapping[str, Any]], views: list[Mapping[str, Any]]) -> DatasetInfo:
    """What a dataset is, from its rows.

    A view whose schema this release cannot read, because a field or a base of it is not in this installation, is
    left out, and the rest of the dataset stays usable.
    """
    slots: dict[str, type[LanceModel]] = {}
    of_views: dict[str, type[LanceModel]] = {}
    for table in tables:
        if table["slot"] is not None:
            slots[table["slot"]] = _deserialize_table_schema(table["schema"])
            continue
        try:
            of_views[table["name"]] = _deserialize_table_schema(table["schema"])
        except Exception as error:  # noqa: BLE001
            what = (row["dataset_id"], table["name"])
            _log_unreadable(what, "Leaving out a table of views whose schema this release does not read", error)
    read = {view["name"]: of_views[view["table_name"]] for view in views if view["table_name"] in of_views}
    return DatasetInfo(
        id=row["dataset_id"],
        name=row["name"],
        creation_date=row["created_at"].isoformat(),
        spec_version=row["spec_version"],
        **{name: row[name] for name in _TEXTS},
        **slots,
        views=read,
        pixel_values=_pixel_values(row["dataset_id"], views, read),
    )


def _pixel_values(
    dataset_id: str, views: list[Mapping[str, Any]], read: Mapping[str, type[LanceModel]]
) -> dict[str, PixelValueSpec]:
    """The pixel values that the rows of views hold, by view (DATA-62).

    Those that this release does not read, or that sit on a view of neither images nor frames, are left out: the
    view reads as declaring none, its row keeps them (`_WRITTEN_ONCE`), and the rest of the dataset stays usable.
    """
    pixel_values: dict[str, PixelValueSpec] = {}
    for view in views:
        name, declared = view["name"], view["pixel_values"]
        if declared is None or name not in read:
            continue
        try:
            if not (is_image(read[name]) or is_sequence_frame(read[name])):
                raise ValueError("the view holds neither images nor frames")
            pixel_values[name] = PixelValueSpec.model_validate(declared)
        except (ValidationError, ValueError, TypeError) as error:
            message = "Leaving out the pixel values of the view, which this release does not read"
            _log_unreadable((dataset_id, f"view '{name}'"), message, error)
    return pixel_values


def _log_unreadable(what: tuple[str, str], message: str, error: Exception) -> None:
    if what not in _unreadable:
        _unreadable.add(what)
        logger.warning("Dataset %s: %s (%s): %s", what[0], message, what[1], error)


# ----------------------------------------------------------------------
# Writing
# ----------------------------------------------------------------------


def is_row_of(incarnation: Incarnation, table: type[Base] = IncarnationRow) -> Any:
    """The condition that a row is of an incarnation: its own, or one that belongs to it."""
    columns = table.__table__.columns
    return and_(columns.dataset_id == incarnation.dataset_id, columns.created_at == incarnation.created_at)


def columns_of(description: Description) -> dict[str, Any]:
    """What the row of an incarnation says of a description, but for its revision."""
    info = description.info.model_dump(include=set(_TEXTS))
    return {**info, "default_space_id": description.spaces.default}


def as_document(description: Description) -> dict[str, Any]:
    """All that the rows of a description say, as one JSON value: two that are equal describe one dataset.

    The name of the dataset is not in it, nor what tells its incarnations apart.
    """
    rows = {table.__tablename__: list(of.values()) for table, of in _rows_of(description).items()}
    return {**columns_of(description), **rows}


def write_rows(
    connection: Connection, incarnation: Incarnation, before: Description | None, after: Description
) -> None:
    """Write what differs between two descriptions in the tables that hold them, and nothing else.

    What a description leaves out because this release does not read it is in neither, and stays.

    Args:
        connection: The transaction of the caller, which checked the revision.
        incarnation: The dataset, whose row is there.
        before: The one that the rows hold. None for a dataset that has none yet.
        after: The one that they are to hold.
    """
    held = _rows_of(before) if before is not None else {}
    written = _rows_of(after)
    if before is not None:
        _refuse_other_pixel_values(held[ViewRow], written[ViewRow])
    for table, rows in written.items():
        was = held.get(table, {})
        if list(rows.items()) != list(was.items()):
            _write_table(connection, incarnation, table, was, rows)


def _refuse_other_pixel_values(was: _Rows, rows: _Rows) -> None:
    """Refuse a change of a dataset that gives, changes or takes away the pixel values of a view (DATA-62).

    Raises:
        ValueError: The pixel values of a view would be other than its row holds. Nothing is written.
    """
    for key, row in rows.items():
        if row["pixel_values"] != was.get(key, {}).get("pixel_values"):
            raise ValueError(
                f"The pixel values of the view '{row['name']}' are those that the import which made the dataset "
                "declared: nothing gives, changes or takes them away afterwards (DATA-62). Import the dataset "
                "again to declare others."
            )


def _write_table(connection: Connection, incarnation: Incarnation, table: type[Base], was: _Rows, rows: _Rows) -> None:
    """Make some rows of others, in their order. Those that neither name stay as they are."""
    columns = table.__table__.columns
    keys = [columns[name] for name in _KEYS[table]]
    ordered = "position" in columns
    kept = _WRITTEN_ONCE.get(table, frozenset())
    there = {
        tuple(row[: len(keys)]): row[-1]
        for row in connection.execute(
            select(*keys, *([columns.position] if ordered else [])).where(is_row_of(incarnation, table))
        )
    }

    def this(key: tuple[Any, ...]) -> Any:
        return and_(is_row_of(incarnation, table), *(column == value for column, value in zip(keys, key, strict=True)))

    for key in was.keys() - rows.keys():
        connection.execute(delete(table).where(this(key)))
    added = []
    last = -1
    for key, row in rows.items():
        values = dict(row)
        if ordered:
            # The place that it has, unless what comes before it now is past that: the others are not written again.
            last = values["position"] = max(last + 1, there.get(key, 0))
        if key not in there:
            added.append({"dataset_id": incarnation.dataset_id, "created_at": incarnation.created_at, **values})
        elif row != was.get(key) or (ordered and there[key] != last):
            connection.execute(
                update(table)
                .where(this(key))
                .values({name: value for name, value in values.items() if name not in kept})
            )
    if added:
        connection.execute(insert(table), added)


def _rows_of(description: Description) -> dict[type[Base], _Rows]:
    """The rows of a description, in their order, but for its texts."""
    info = description.info
    tables: list[dict[str, Any]] = [
        {"name": canonical_table_name_for_slot(slot), "slot": slot, "schema": _serialize_table_schema(schema)}
        for slot in supported_dataset_info_slots()
        if (schema := getattr(info, slot)) is not None
    ]
    views: list[dict[str, Any]] = []
    for name, schema in info.views.items():
        table_name = canonical_table_name_for_schema(schema)
        # Every field, as JSON writes them: exact, a whole number beyond ±(2⁵³ − 1) as its digits (DATA-66).
        declared = info.pixel_values.get(name)
        views.append(
            {"name": name, "table_name": table_name, "pixel_values": None if declared is None else declared.to_json()}
        )
        if all(table["name"] != table_name for table in tables):
            tables.append({"name": table_name, "slot": None, "schema": _serialize_table_schema(schema)})
    rows: dict[type[Base], list[dict[str, Any]]] = {
        LanceTableRow: tables,
        ViewRow: views,
        EmbeddingSpaceRow: [
            {"table_name": space.table, **{name: getattr(space, name) for name in _SPACE}}
            for space in description.spaces.spaces
        ],
        StatisticRow: [
            {
                "level": computed.definition.level.value,
                "name": computed.definition.name,
                "computed": computed.model_dump(mode="json"),
            }
            for computed in info.statistics
        ],
        ConstraintRow: [
            {
                "table_name": table_name,
                "field": constraint.name,
                "restricted": constraint.restricted,
                "allowed": constraint.values,
            }
            for table_name, constraints in description.constraints.by_table().items()
            for constraint in constraints
        ],
    }
    return {table: {tuple(row[name] for name in _KEYS[table]): row for row in of} for table, of in rows.items()}
