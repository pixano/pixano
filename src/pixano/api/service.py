# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Generic CRUD service for the API."""

import builtins
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from functools import wraps
from typing import Any

from fastapi import HTTPException
from lancedb.pydantic import LanceModel
from pydantic import BaseModel

from pixano.datasets import Dataset
from pixano.datasets.utils import DatasetAccessError, DatasetPaginationError
from pixano.datasets.utils.errors import DatasetIntegrityError
from pixano.schemas import (
    ReviewStatus,
    SchemaGroup,
    View,
    is_entity_annotation,
    model_score_alignment,
    model_score_fields,
)
from pixano.schemas.entities import ENTITY_SYSTEM_FIELDS
from pixano.utils.python import quote_sql_string

from . import review
from .models import PaginatedResponse, merge_update_payload, serialize_row
from .resources import ResourceSpec


logger = logging.getLogger(__name__)


MAX_QUERY_LIMIT = 1000


@dataclass(frozen=True, slots=True)
class _EntityReferences:
    """The fields through which a row of one schema group may name an entity.

    Attributes:
        ids: Fields holding one entity id.
        id_lists: Fields holding a list of entity ids.
    """

    ids: tuple[str, ...]
    id_lists: tuple[str, ...] = ()


# Every stored row that may name an entity, by schema group. A relation's ends link annotations
# (`pixano.datasets.utils.integrity`), but the Python API stores one whose end names an entity when
# its integrity check only warns or is off, so an end naming the entity counts. A table without a
# field is not asked about it: a message names entities through its list alone.
_ENTITY_REFERENCES: dict[SchemaGroup, _EntityReferences] = {
    SchemaGroup.ANNOTATION: _EntityReferences(ids=("entity_id", "subject_id", "object_id"), id_lists=("entity_ids",)),
    SchemaGroup.ENTITY: _EntityReferences(ids=("parent_id",)),
    SchemaGroup.ENTITY_DYNAMIC_STATE: _EntityReferences(ids=("entity_id",)),
}


def _service_write(method):
    """Hold one lock for a resource operation's reads and writes."""

    @wraps(method)
    def locked(self, *args, **kwargs):
        with self.dataset.write_lock():
            return method(self, *args, **kwargs)

    return locked


class BaseService:
    """Shared CRUD operations for API resources."""

    def __init__(self, dataset: Dataset, resource: ResourceSpec):
        """Initialize the service with a dataset and resource spec."""
        self.dataset = dataset
        self.resource = resource

    def resolve_table(self) -> str:
        """Resolve the backing table for this resource.

        For annotation and entity resources, if the canonical table does not
        exist yet it is created on the fly with the base schema.  This lets
        users start annotating immediately even when the ``DatasetInfo`` did
        not originally declare the slot (e.g. a 3D-only dataset that gains 2D
        bbox annotations).  To use a **custom** schema with extra fields,
        recreate the dataset with ``DatasetInfo(<slot>=YourCustomSchema)``.
        """
        resolved_table = self.resource.canonical_table_name
        schema_type = self.dataset.info.tables.get(resolved_table)
        if schema_type is None:
            if self.resource.schema_group in (SchemaGroup.ANNOTATION, SchemaGroup.ENTITY):
                with self.dataset.write_lock():
                    if resolved_table in self.dataset.info.tables:
                        return self.resolve_table()
                    logger.warning(
                        "Table '%s' does not exist in dataset '%s'. Auto-creating with base schema '%s'.",
                        resolved_table,
                        self.dataset.info.id,
                        self.resource.schema_cls.__name__,
                    )
                    self.dataset.create_table(resolved_table, self.resource.schema_cls, exist_ok=True)
                    # Update the in-memory tables dict so that subsequent
                    # validate_entity_exists / validate_tracklet_exists calls
                    # can find the newly created table within the same request
                    # chain without requiring a full reload from disk.
                    self.dataset.info.tables[resolved_table] = self.resource.schema_cls
                    # Persist the slot as well as the physical table.
                    slot_name = self.resource.name
                    if hasattr(self.dataset.info, slot_name) and getattr(self.dataset.info, slot_name) is None:
                        setattr(self.dataset.info, slot_name, self.resource.schema_cls)
                        self.dataset.info.to_json(self.dataset._info_file)
                    return resolved_table
            raise HTTPException(status_code=404, detail=f"No table found for resource '{self.resource.path}'.")
        if not issubclass(schema_type, self.resource.schema_cls):
            raise HTTPException(
                status_code=500,
                detail=(
                    f"Dataset integrity error: table '{resolved_table}' uses schema {schema_type.__name__}, "
                    f"expected subclass of {self.resource.schema_cls.__name__}."
                ),
            )
        return resolved_table

    def validate_fk_exists(self, table: str, fk_id: str, label: str) -> None:
        """Ensure a foreign key target exists."""
        if not fk_id:
            return
        row = self.dataset.get_data(table, ids=fk_id)
        if row is None:
            raise HTTPException(
                status_code=400,
                detail=f"Foreign key violation: {label}='{fk_id}' not found in '{table}'.",
            )

    def validate_record_exists(self, record_id: str) -> None:
        """Validate that the referenced record exists."""
        self.validate_fk_exists(SchemaGroup.RECORD.value, record_id, "record_id")

    def validate_entity_exists(self, entity_id: str) -> str | None:
        """Validate that the referenced entity exists and return its table name."""
        if not entity_id:
            return None
        tables: list[str] = list(self.dataset.info.groups.get(SchemaGroup.ENTITY, []))
        for table in tables:
            row = self.dataset.get_data(table, ids=entity_id)
            if row is not None:
                return table
        raise HTTPException(
            status_code=400,
            detail=f"Foreign key violation: entity_id='{entity_id}' not found in any entity table.",
        )

    def validate_tracklet_exists(self, tracklet_id: str, expected_entity_id: str | None = None) -> None:
        """Validate that the referenced tracklet exists and belongs to the expected entity."""
        if not tracklet_id:
            return
        tables: list[str] = list(self.dataset.info.groups.get(SchemaGroup.ANNOTATION, []))
        for table in tables:
            row = self.dataset.get_data(table, ids=tracklet_id)
            if row is None:
                continue
            if expected_entity_id and hasattr(row, "entity_id") and row.entity_id != expected_entity_id:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Cross-entity check failed: tracklet '{tracklet_id}' belongs to "
                        f"entity '{row.entity_id}', not '{expected_entity_id}'."
                    ),
                )
            return
        raise HTTPException(status_code=400, detail=f"Foreign key violation: tracklet_id='{tracklet_id}' not found.")

    def validate_eds_exists(self, eds_id: str, expected_entity_id: str | None = None) -> None:
        """Validate that the referenced entity dynamic state exists."""
        if not eds_id:
            return
        tables: list[str] = list(self.dataset.info.groups.get(SchemaGroup.ENTITY_DYNAMIC_STATE, []))
        for table in tables:
            row = self.dataset.get_data(table, ids=eds_id)
            if row is None:
                continue
            if expected_entity_id and hasattr(row, "entity_id") and row.entity_id != expected_entity_id:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Cross-entity check failed: EDS '{eds_id}' belongs to "
                        f"entity '{row.entity_id}', not '{expected_entity_id}'."
                    ),
                )
            return
        raise HTTPException(
            status_code=400,
            detail=f"Foreign key violation: entity_dynamic_state_id='{eds_id}' not found.",
        )

    def _response(self, row: LanceModel) -> BaseModel:
        payload = serialize_row(row, exclude_fields=self.resource.response_exclude_fields)
        return self.resource.response_model.model_validate(payload)

    def list(
        self,
        record_id: str | None = None,
        entity_id: str | None = None,
        view_name: str | None = None,
        source_type: str | None = None,
        tracklet_id: str | None = None,
        frame_index: int | None = None,
        where: str | None = None,
        limit: int = 100,
        offset: int = 0,
        sortcol: str | None = None,
        order: str | None = None,
        force_full_scan: bool = False,
        raw_where: bool = False,
    ) -> PaginatedResponse:
        """List resources with filtering, sorting and pagination.

        Args:
            record_id: Equality filter on ``record_id`` (auxiliary resources).
            entity_id: Equality filter on ``entity_id`` (auxiliary resources).
            view_name: Equality filter on the view's logical name / view id.
            source_type: Equality filter on ``source_type``.
            tracklet_id: Equality filter on ``tracklet_id``.
            frame_index: Equality filter on ``frame_index``.
            where: A ready-to-use SQL where clause (e.g. compiled by the explorer
                filter compiler, or a deprecated raw clause).
            limit: Page size (clamped to ``MAX_QUERY_LIMIT``).
            offset: Rows to skip.
            sortcol: Column to order by (``get_data`` adds an ``id`` tie-break).
            order: Sort order, ``asc`` or ``desc``.
            force_full_scan: Force the safe full-scan path for a non-index-servable
                ``where`` (see `TableQueryBuilder.force_full_scan`).
            raw_where: True when ``where`` includes a user-supplied raw clause, so a
                query-engine error is reported as 400 (bad input) rather than 500.
        """
        resolved_table = self.resolve_table()
        limit = min(limit, MAX_QUERY_LIMIT)

        clauses = []
        if record_id:
            clauses.append(f"record_id = '{record_id}'")
        if entity_id:
            clauses.append(f"entity_id = '{entity_id}'")
        if view_name:
            view_field = "logical_name" if issubclass(self.resource.schema_cls, View) else "view_id"
            clauses.append(f"{view_field} = '{view_name}'")
        if source_type:
            clauses.append(f"source_type = '{source_type}'")
        if tracklet_id:
            clauses.append(f"tracklet_id = '{tracklet_id}'")
        if frame_index is not None:
            clauses.append(f"frame_index = {frame_index}")
        if where:
            clauses.append(f"({where})")
        combined_where = " AND ".join(clauses) if clauses else None

        try:
            lance_table = self.dataset.open_table(resolved_table)
            total = lance_table.count_rows(combined_where) if combined_where else lance_table.count_rows()
            rows = self.dataset.get_data(
                table_name=resolved_table,
                where=combined_where,
                limit=limit,
                skip=offset,
                sortcol=sortcol,
                order=order,
                force_full_scan=force_full_scan,
            )
        except DatasetPaginationError as err:
            raise HTTPException(status_code=400, detail=f"Invalid query parameters. {err}")
        except RuntimeError as err:
            # A malformed user-supplied `where` reaches LanceDB as a query-engine
            # error (a bare RuntimeError). Report it as bad input, not a server
            # fault — but only when a raw clause was actually supplied; the
            # compiled filter path is allowlisted and can't be malformed.
            if raw_where:
                raise HTTPException(status_code=400, detail=f"Invalid filter. {err}")
            raise HTTPException(status_code=500, detail=f"Internal server error. {err}")
        except DatasetAccessError as err:
            raise HTTPException(status_code=500, detail=f"Internal server error. {err}")

        items = [self._response(row) for row in (rows or [])]
        return PaginatedResponse(items=items, total=total, limit=limit, offset=offset)

    # `list` names the method above in the class: the type is the builtin's.
    def get_many(self, ids: Sequence[str]) -> builtins.list[BaseModel]:
        """Fetch resources by ID, in the order given; an ID no row holds is left out.

        Args:
            ids: The resources' identifiers, in the order to answer them in.

        Returns:
            The resources found.
        """
        if not ids:
            return []
        rows = self.dataset.get_data(self.resolve_table(), ids=builtins.list(ids)) or []
        by_id = {row.id: row for row in rows}
        return [self._response(by_id[resource_id]) for resource_id in ids if resource_id in by_id]

    def get(self, id: str) -> BaseModel:
        """Fetch one resource by ID."""
        resolved_table = self.resolve_table()
        row = self.dataset.get_data(resolved_table, ids=id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"Resource '{id}' not found in '{resolved_table}'.")
        return self._response(row)

    @_service_write
    def create(self, data: dict[str, Any]) -> BaseModel:
        """Create a new resource row."""
        resolved_table = self.resolve_table()
        payload = dict(data)

        if self.resource.validate_create is not None:
            self.resource.validate_create(self, payload)

        schema = self.dataset.info.tables[resolved_table]
        if self.resource.pad_payload is not None:
            payload = self.resource.pad_payload(schema, payload)

        try:
            row = schema.model_validate(payload)
        except Exception as err:
            raise HTTPException(status_code=400, detail=f"Invalid data: {err}")

        if self.resource.schema_group == SchemaGroup.ANNOTATION:
            try:
                review.check_new_row(row)
            except review.ReviewRuleError as err:
                raise HTTPException(status_code=400, detail=str(err))

        # A client-generated id makes a POST safe to retry after a lost response.
        # Compare validated defaults and values, excluding only server timestamps.
        if data.get("id"):
            existing = self.dataset.get_data(resolved_table, ids=row.id)
            if existing is not None:
                ignored = {"created_at", "updated_at"}
                if existing.model_dump(exclude=ignored) == row.model_dump(exclude=ignored):
                    return self._response(existing)
                raise HTTPException(
                    status_code=409,
                    detail={"code": "id_conflict", "message": "A different resource already exists with this id."},
                )

        try:
            created_rows = self.dataset.add_data(resolved_table, [row])
        except DatasetIntegrityError as err:
            raise HTTPException(status_code=400, detail=f"Integrity error: {err}")
        except ValueError as err:
            raise HTTPException(status_code=400, detail=f"Invalid data: {err}")

        return self._response(created_rows[0])

    @_service_write
    def update(self, id: str, data: dict[str, Any], prune_orphan_entity: bool = False) -> BaseModel:
        """Update an existing resource row.

        When ``prune_orphan_entity`` is set and an annotation's ``entity_id``
        changes, the previously attached entity is deleted if no stored row names
        it any more — the check of the conditional delete (`_entity_is_named`),
        shared with delete.

        A person's edit of what an entity says (a field other than its links and timestamps)
        accepts the model's pending annotations that name it (`review.acceptances_of_entity_edit`).
        They are stored after the entity, each table's in one write.
        """
        body_id = data.get("id")
        if body_id is not None and body_id != id:
            # The rules below are checked on the row the path names, and the merged row is
            # written under the body's id: another row would be overwritten without them.
            raise HTTPException(
                status_code=400,
                detail=f"The body's id '{body_id}' is not the id of the resource it updates, '{id}'.",
            )
        resolved_table = self.resolve_table()
        existing = self.dataset.get_data(resolved_table, ids=id)
        if existing is None:
            raise HTTPException(status_code=404, detail=f"Resource '{id}' not found in '{resolved_table}'.")

        prune_old_entity = prune_orphan_entity and self.resource.schema_group == SchemaGroup.ANNOTATION
        old_entity_id = getattr(existing, "entity_id", None) if prune_old_entity else None

        if self.resource.schema_group == SchemaGroup.ANNOTATION:
            try:
                data = _as_human_edit_of(existing, data)
            except review.ReviewRuleError as err:
                raise HTTPException(status_code=400, detail=str(err))
        merged = merge_update_payload(existing, data)
        schema = self.dataset.info.tables[resolved_table]
        try:
            row = schema.model_validate(merged)
        except Exception as err:
            raise HTTPException(status_code=400, detail=f"Invalid data: {err}")

        # Reassigning an annotation to a different entity must reference an
        # existing one — the create path validates this, so update does too
        # (raises 400). Only checked when entity_id actually changes, so plain
        # geometry edits skip it.
        if self.resource.schema_group == SchemaGroup.ANNOTATION:
            new_entity_id = getattr(row, "entity_id", None)
            if new_entity_id and new_entity_id != getattr(existing, "entity_id", None):
                self.validate_entity_exists(new_entity_id)

        acceptances: dict[str, list[LanceModel]] = {}
        if self.resource.schema_group == SchemaGroup.ENTITY and _describes_differently(existing, row):
            acceptances = review.acceptances_of_entity_edit(self.dataset, id)

        try:
            updated_rows = self.dataset.update_data(resolved_table, [row])
            # LanceDB has no transaction across tables: the entity is stored first, then each
            # table's acceptances in one write. An acceptance changes the status alone, so it cannot
            # break a reference: the per-row reference checks are skipped. They cost lookups per row
            # and per reference, seconds for a tracked object, and a reference some other edit left
            # dangling on one of the rows would fail the whole request after the entity was stored.
            for table_name, accepted in acceptances.items():
                self.dataset.update_data(table_name, accepted, raise_or_warn="none")
        except DatasetIntegrityError as err:
            raise HTTPException(status_code=400, detail=f"Integrity error: {err}")
        except ValueError as err:
            raise HTTPException(status_code=400, detail=f"Invalid data: {err}")

        # The annotation now points at the new entity, so the check no longer finds it naming
        # the old one: nothing left naming it means the reassignment orphaned it.
        new_entity_id = getattr(updated_rows[0], "entity_id", None)
        if old_entity_id and old_entity_id != new_entity_id and not self._entity_is_named(old_entity_id):
            self._delete_orphan_entity(old_entity_id)

        return self._response(updated_rows[0])

    @_service_write
    def delete(self, id: str, prune_orphan_entity: bool = False) -> None:
        """Delete a resource by ID.

        When ``prune_orphan_entity`` is set and this resource is an annotation,
        the parent entity is also deleted if no stored row names it once the
        annotation is gone: no annotation of any table, no child entity and no
        entity dynamic state (`_entity_is_named`, the conditional delete's check).
        The check runs server-side because only the backend sees every row naming
        the entity (the front-end loads one record at a time), and under this
        request's write lock, so no write naming the entity lands between the
        check and the delete — on a local dataset only: a dataset on S3 has no
        lock, and there the check and the delete are two steps another write can
        come between. Kind-agnostic: works for any annotation resource.

        No review rule applies: deleting a model's annotation is how a person
        rejects it.
        """
        resolved_table = self.resolve_table()

        entity_id: str | None = None
        if prune_orphan_entity and self.resource.schema_group == SchemaGroup.ANNOTATION:
            row = self.dataset.get_data(resolved_table, ids=id)
            if row is not None and hasattr(row, "entity_id"):
                entity_id = row.entity_id

        ids_not_found = self.dataset.delete_data(resolved_table, [id])
        if ids_not_found:
            raise HTTPException(status_code=404, detail=f"Resource '{id}' not found in '{resolved_table}'.")

        # The annotation row is gone now, so nothing left naming the entity means it was the last.
        if entity_id and not self._entity_is_named(entity_id):
            self._delete_orphan_entity(entity_id)

    @_service_write
    def delete_if_unnamed(self, id: str) -> bool:
        """Delete an entity unless a stored row names it.

        For a client that sees one record at a time, such as the annotation interface: a write it
        lost the answer to may have been stored, so it cannot tell whether an entity it created is
        still named, and only the server sees every table. The check and the delete hold one write lock, so no
        write naming the entity lands between them — on a local dataset only: a dataset on S3
        has no lock, and another write can land between the two there.

        Args:
            id: The entity's id.

        Returns:
            Whether the entity was deleted. False: an annotation of any table, a child entity or
            an entity dynamic state names it, and nothing changed.

        Raises:
            HTTPException: 404 when the entity does not exist.
        """
        resolved_table = self.resolve_table()
        if self.dataset.get_data(resolved_table, ids=id) is None:
            raise HTTPException(status_code=404, detail=f"Resource '{id}' not found in '{resolved_table}'.")
        if self._entity_is_named(id):
            return False
        self.dataset.delete_data(resolved_table, [id])
        return True

    def _entity_is_named(self, entity_id: str) -> bool:
        """Whether any stored row names the entity (`_ENTITY_REFERENCES`)."""
        literal = quote_sql_string(entity_id)
        for group, references in _ENTITY_REFERENCES.items():
            for table in self.dataset.info.groups.get(group, []):
                columns = self.dataset.info.tables[table].model_fields
                clauses = [f"{field} = {literal}" for field in references.ids if field in columns]
                clauses += [f"array_has({field}, {literal})" for field in references.id_lists if field in columns]
                if clauses and self.dataset.open_table(table).count_rows(" OR ".join(clauses)) > 0:
                    return True
        return False

    def _delete_orphan_entity(self, entity_id: str) -> None:
        """Delete the entity row from whichever entity table holds it (idempotent)."""
        for table in self.dataset.info.groups.get(SchemaGroup.ENTITY, []):
            if self.dataset.get_data(table, ids=entity_id) is not None:
                self.dataset.delete_data(table, [entity_id])
                return


__all__ = ["BaseService"]


# What a person never edits on a model's row, with its score (`_model_owned_fields`): which
# model produced it, in which run. The annotation interface sends its own source with every edit.
_PROVENANCE_FIELDS = ("source_type", "source_name", "source_metadata")
# Stamped by the server on every write. Not a person's edit.
_SERVER_STAMPS = ("created_at", "updated_at")
_STATUS_FIELD = "review_status"


def _model_owned_fields(schema: type) -> tuple[str, ...]:
    """What only the model writes on a row of this schema: its provenance and its score.

    The score is each schema's own declaration (`pixano.schemas.model_score_fields`): a box's
    ``confidence``, a classification's ``confidences``. The annotation interface sends a score of
    1 with every edit, whatever the kind.
    """
    return (*_PROVENANCE_FIELDS, *model_score_fields(schema))


def _keeping_what_the_model_owns(existing: LanceModel, data: dict[str, Any]) -> dict[str, Any]:
    """A person's update of a model's row, without what only the model writes.

    The model's scores follow what they score: realigned when the update changes it.
    """
    return {**_without(data, _model_owned_fields(type(existing))), **_model_scores_realigned(existing, data)}


def _model_scores_realigned(existing: LanceModel, data: dict[str, Any]) -> dict[str, list[Any]]:
    """The model's scores of a row, moved with the values they score when an update changes them.

    A list of scores can score another list field, position by position
    (`pixano.schemas.model_score_alignment`). Kept as stored while that field changes, the scores
    would score other values, or no longer match their number and fail the schema's validation.
    So each value the model gave keeps the model's score, and a value the person adds takes the
    score the client sent at its position. The client must send its scores aligned with the
    field, as the schema requires of any row.

    Args:
        existing: The model's row as stored.
        data: The update the client sent.

    Returns:
        The realigned scores, by score field. A score whose scored field the update leaves as
        stored is absent: the model's scores stay as they are.

    Raises:
        review.ReviewRuleError: The update adds a value to the scored field without a score for
            it, aligned with the field.
    """
    realigned: dict[str, list[Any]] = {}
    for score_field, scored_field in model_score_alignment(type(existing)).items():
        edited = data.get(scored_field)
        stored = list(getattr(existing, scored_field))
        if not isinstance(edited, list) or edited == stored:
            # Left as stored, or not a list, which the schema's validation refuses.
            continue
        sent = data.get(score_field)
        sent_aligned: list[Any] | None = sent if isinstance(sent, list) and len(sent) == len(edited) else None
        # A value the model gave twice keeps both scores, in the model's order.
        unclaimed = list(zip(stored, getattr(existing, score_field)))
        scores = []
        for position, value in enumerate(edited):
            given = next((index for index, (scored, _) in enumerate(unclaimed) if scored == value), None)
            if given is not None:
                scores.append(unclaimed.pop(given)[1])
            elif sent_aligned is not None:
                scores.append(sent_aligned[position])
            else:
                raise review.ReviewRuleError(
                    f"'{scored_field}' gains a value the model did not give, {value!r}: send "
                    f"'{score_field}' with one score per value of '{scored_field}', in its order."
                )
        realigned[score_field] = scores
    return realigned


def _as_human_edit_of(existing: LanceModel, data: dict[str, Any]) -> dict[str, Any]:
    """Read an update of an annotation as what it is: a person's edit, or a review decision.

    A model's row keeps what the model owns. The interface sends its own source ("Pixano",
    "other") and a confidence of 1 with every edit. Without this rule, the edit would erase
    which model produced the row and with what score. A score follows what it scores: a
    relabelled classification keeps the model's score of each label the model gave
    (`_model_scores_realigned`).

    The review status follows the step 2 rules, whatever the kind of annotation (see `review`):

    - an echo is not a decision. A status equal to the row's current one is dropped, and so is
      ``pending``, which no person gives. A client that edits by sending back every field of the
      row it read sends the status back too.
    - a person saving a change of a model row's content accepts it, from pending or accepted:
      the person chose to store that annotation. Left pending, it would stay in the review queue
      as if nobody had looked at it, and out of an export of the accepted rows. A body that
      changes nothing accepts nothing.
    - a request carrying a change and ``accepted`` stores both. The empty status and any value
      other than ``pending`` and ``accepted`` are refused.
    - a person's row takes no status.

    Args:
        existing: The row as stored.
        data: The update the client sent.

    Returns:
        The update to apply.

    Raises:
        review.ReviewRuleError: The request asks for a status that the rules refuse.
    """
    is_model = review.is_model_row(existing)
    if not is_entity_annotation(type(existing)):
        # A row with no review status, such as a message: only what the model owns is kept.
        return _keeping_what_the_model_owns(existing, data) if is_model else data
    requested = data.get(_STATUS_FIELD)
    if not is_model:
        review.check_human_update(existing, requested)
        return data

    edit = _without(_keeping_what_the_model_owns(existing, data), (_STATUS_FIELD,))
    decision = review.decision_of(existing, requested)
    if decision is None and _changes_content(existing, edit):
        decision = ReviewStatus.ACCEPTED
    if decision is not None:
        edit[_STATUS_FIELD] = decision.value
    return edit


def _without(data: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {key: value for key, value in data.items() if key not in fields}


def _changes_content(existing: LanceModel, edit: dict[str, Any]) -> bool:
    """Whether applying the edit changes a field that a person may change.

    The edited row is compared after validation, as the create path compares a retried row. A
    value that the schema normalises, such as a mask's counts sent as text, is not a change.
    """
    schema = type(existing)
    try:
        edited = schema.model_validate(merge_update_payload(existing, edit))
    except ValueError:
        # The update's own validation refuses it with a 400. Nothing to compare.
        return True
    ignored = {*_model_owned_fields(schema), *_SERVER_STAMPS, _STATUS_FIELD}
    return edited.model_dump(exclude=ignored) != existing.model_dump(exclude=ignored)


def _describes_differently(existing: LanceModel, edited: LanceModel) -> bool:
    """Whether an entity's edit changes what the entity says, such as its class.

    Its links (record, parent) and the server's timestamps are not what it says: re-parenting an
    object is no edit of what a model found.
    """
    return edited.model_dump(exclude=ENTITY_SYSTEM_FIELDS) != existing.model_dump(exclude=ENTITY_SYSTEM_FIELDS)
