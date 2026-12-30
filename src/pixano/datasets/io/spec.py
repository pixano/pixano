# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Declarative import/export specs (spec §4) — the GUI-safe replacement for `--info file.py:attr`.

One Pydantic model built identically from a YAML/JSON file (`dataset.yaml`),
CLI flags, a GUI form (rendered from ``model_json_schema()``), or Python
kwargs. Workspace presets replace the folder builders' ``DEFAULT_INFO``
Python objects with data.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.workspaces import WorkspaceType
from pixano.schemas import (
    STATISTICS_SLOTS,
    BBox,
    CompressedRLE,
    Entity,
    EntityDynamicState,
    Image,
    KeyPoints,
    Message,
    PointCloud,
    Record,
    ReviewStatus,
    SequenceFrame,
    Text,
    TextSpan,
    Tracklet,
    Video,
    View,
)

from .errors import SpecValidationError
from .plan import Provenance, fingerprint


# The slots no import declares as annotations: the record, the objects and their states, which the
# spec declares apart, and the statistics, computed from a dataset and computed again on another
# (backend-processing §22).
_NOT_ANNOTATION_SLOTS = frozenset({"record", "entity", "entity_dynamic_state", *STATISTICS_SLOTS})


class MediaPolicy(BaseModel):
    """How media is stored at import (spec §6): embedded bytes (default) or user-served URIs."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["embed", "uri"] = "embed"
    uri_prefix: str | None = None  # uri mode: prefix rewriting source-relative paths onto a served endpoint


class IdPolicy(BaseModel):
    """How row ids are produced (spec §8)."""

    model_config = ConfigDict(extra="forbid")

    policy: Literal["derive", "explicit"] = "derive"
    namespace: str | None = None  # defaults to source identity (dir name / hub repo id), resolved at analyze


class DatasetSpec(BaseModel):
    """Target-dataset metadata."""

    model_config = ConfigDict(extra="forbid")

    name: str = ""
    description: str = ""
    workspace: WorkspaceType = WorkspaceType.UNDEFINED


_VIEW_KINDS: dict[str, type[View]] = {
    "image": Image,
    "sequence_frames": SequenceFrame,
    "video": Video,
    "text": Text,
    "point_cloud": PointCloud,
}
_KIND_BY_VIEW: dict[type[View], str] = {cls: kind for kind, cls in _VIEW_KINDS.items()}

# Zero-values used when an attr declares neither a default nor required=true.
_ZERO_DEFAULTS: dict[str, Any] = {"str": "", "int": 0, "float": 0.0, "bool": False}


def _attr_field(attr_name: str, value: Any, owner: str = "") -> tuple[Any, Any]:
    """Turn one shorthand attr into a pydantic (annotation, default) pair.

    ``owner`` is the view or the annotation slot that declares the attr, named in the error.

    Raises:
        SpecValidationError: The declaration is neither a type name nor a mapping, its type is not
            declarable in a spec, or its collection default is not a list.
    """
    from pixano.datasets.dataset_schema import _MANIFEST_TYPES

    label = f"Attr '{attr_name}'" + (f" in '{owner}'" if owner else "")
    if value is not None and not isinstance(value, (str, dict)):
        raise SpecValidationError(f"{label}: a declaration is a type name or a mapping, got {value!r}.")
    payload = {"type": value} if isinstance(value, str) else dict(value or {})
    type_name = payload.get("type")
    if not isinstance(type_name, str) or type_name not in _MANIFEST_TYPES:
        known = ", ".join(sorted(_MANIFEST_TYPES))
        raise SpecValidationError(
            f"{label}: type {type_name!r} is not declarable in a spec (known: {known}). "
            "Nested dict/object attrs need a custom Python importer (spec §4)."
        )
    annotation: Any = _MANIFEST_TYPES[type_name]
    if payload.get("collection"):
        annotation = list[annotation]

    if payload.get("required"):
        return annotation, ...
    if "default" in payload:
        if payload.get("collection") and not isinstance(payload["default"], list):
            raise SpecValidationError(f"{label}: a collection default must be a list, got {payload['default']!r}.")
        return annotation, payload["default"]
    if payload.get("collection"):
        # A plain [] default (pydantic v2 deep-copies) — default_factory does not
        # survive the document that a schema is stored as.
        return annotation, []
    if type_name in _ZERO_DEFAULTS:
        return annotation, _ZERO_DEFAULTS[type_name]
    return annotation, ...  # no sensible zero-value: the attr is required


def _synthesize(base: type, attrs: dict[str, Any]) -> type:
    """Create a named subclass carrying the shorthand attrs (manifest-serializable)."""
    from pydantic import create_model

    fields = {name: _attr_field(name, value) for name, value in attrs.items()}
    return create_model(f"Custom{base.__name__}", __base__=base, **fields)


def _attrs_from_schema(schema_cls: type) -> dict[str, Any]:
    """Inverse of `_synthesize`: recover the shorthand attrs of a subclass."""
    from pixano.datasets.dataset_schema import _MANIFEST_TYPES, _serialize_table_schema

    manifest = _serialize_table_schema(schema_cls)
    attrs: dict[str, Any] = {}
    for field_name, payload in manifest.get("fields", {}).items():
        type_name = payload.get("type")
        if type_name == "FixedSizeList" or type_name not in _MANIFEST_TYPES:
            raise SpecValidationError(
                f"Field '{field_name}' of {schema_cls.__name__} ({type_name!r}) is outside the declarative "
                "schema dialect; export it via ImportSpec.schema_manifest instead."
            )
        attr: dict[str, Any] = {"type": type_name}
        if payload.get("collection"):
            attr["collection"] = True
        if payload.get("required"):
            attr["required"] = True
        elif "default" in payload:
            attr["default"] = payload["default"]
        attrs[field_name] = attr
    return attrs


# The keys a mapping inside `schema` takes: a view, an annotation slot, `record`, `entity` and
# `entity_dynamic_state` (IO-133).
_SCHEMA_MAPPING_KEYS = frozenset({"kind", "attrs"})


def _refuse_unknown_schema_keys(mapping: Any, name: str = "") -> None:
    """Refuse a key of a mapping inside `schema` other than `kind` and `attrs` (IO-133).

    ``name`` is the view or the annotation slot the mapping declares, empty for `record`, `entity`
    and `entity_dynamic_state`, which the location of the error already names. A value that is no
    mapping, such as a view written as its kind alone, holds no key to check.
    """
    if not isinstance(mapping, dict):
        return
    unknown = sorted(str(key) for key in mapping if key not in _SCHEMA_MAPPING_KEYS)
    if unknown:
        allowed = ", ".join(sorted(_SCHEMA_MAPPING_KEYS))
        where = f" in '{name}'" if name else ""
        raise ValueError(f"unknown key(s) {unknown}{where} (allowed: {allowed}).")


def _refuse_unknown_view_kind(view_spec: Any, name: str) -> None:
    """Refuse a view whose kind no format takes, before any job starts (IO-115).

    A view that names no kind is left to the format: LeRobot gives each camera its own.
    """
    if isinstance(view_spec, str):
        kind: Any = view_spec
    elif isinstance(view_spec, dict):
        kind = view_spec.get("kind")
    else:
        return  # not a view declaration: the schema compiler refuses it
    if kind is not None and (not isinstance(kind, str) or kind not in _VIEW_KINDS):
        known = ", ".join(sorted(_VIEW_KINDS))
        raise ValueError(f"unknown kind {kind!r} in '{name}' (known: {known}).")


def _refuse_invalid_attrs(mapping: Any, name: str = "") -> None:
    """Refuse the `attrs` of a mapping inside `schema` that the schema compiler would refuse (IO-115).

    Each declaration goes through the parser the compiler uses, without building the class: the
    error names the attr, and the view or the annotation slot ``name`` when there is one. Empty
    `attrs` declare nothing, as for the compiler. A value that is no mapping holds no `attrs`.
    """
    if not isinstance(mapping, dict) or not mapping.get("attrs"):
        return
    attrs = mapping["attrs"]
    if not isinstance(attrs, dict):
        where = f" in '{name}'" if name else ""
        raise ValueError(f"attrs{where} must be a mapping, got {attrs!r}.")
    for attr_name, declaration in attrs.items():
        try:
            _attr_field(str(attr_name), declaration, name)
        except SpecValidationError as error:
            raise ValueError(str(error)) from None


def _annotation_slots() -> frozenset[str]:
    """The slots `schema.annotations` may declare."""
    from pixano.schemas import supported_dataset_info_slots

    return frozenset(supported_dataset_info_slots()) - _NOT_ANNOTATION_SLOTS


def _refuse_unknown_annotation_slots(annotations: list[str] | dict[str, Any]) -> None:
    """Refuse an annotation slot no format takes, before any job starts (IO-115)."""
    slots = _annotation_slots()
    unknown = sorted(str(slot) for slot in annotations if slot not in slots)
    if unknown:
        raise ValueError(f"unknown slot(s) {unknown} (known: {', '.join(sorted(slots))}).")


class SchemaSpec(BaseModel):
    """Hand-authorable schema shorthand (spec §4), compiled onto the manifest dialect."""

    model_config = ConfigDict(extra="forbid")

    views: dict[str, Any] = Field(default_factory=dict)
    record: dict[str, Any] = Field(default_factory=dict)
    entity: dict[str, Any] = Field(default_factory=dict)
    entity_dynamic_state: dict[str, Any] | None = None
    annotations: list[str] | dict[str, Any] = Field(default_factory=list)

    @field_validator("record", "entity", "entity_dynamic_state")
    @classmethod
    def _slot_keys(cls, mapping: dict[str, Any] | None) -> dict[str, Any] | None:
        _refuse_unknown_schema_keys(mapping)
        _refuse_invalid_attrs(mapping)
        return mapping

    @field_validator("views")
    @classmethod
    def _view_keys(cls, views: dict[str, Any]) -> dict[str, Any]:
        for logical_name, view_spec in views.items():
            _refuse_unknown_schema_keys(view_spec, logical_name)
            _refuse_unknown_view_kind(view_spec, logical_name)
            _refuse_invalid_attrs(view_spec, logical_name)
        return views

    @field_validator("annotations")
    @classmethod
    def _annotation_slot_keys(cls, annotations: list[str] | dict[str, Any]) -> list[str] | dict[str, Any]:
        if isinstance(annotations, dict):
            for slot, slot_spec in annotations.items():
                _refuse_unknown_schema_keys(slot_spec, slot)
                _refuse_invalid_attrs(slot_spec, slot)
        _refuse_unknown_annotation_slots(annotations)
        return annotations

    def compile(self, workspace: WorkspaceType = WorkspaceType.UNDEFINED) -> DatasetInfo:
        """Compile the shorthand into a `DatasetInfo` (preset-seeded, spec-overridden)."""
        from pixano.schemas import supported_dataset_info_slots
        from pixano.schemas.table_names import supported_slot_schema

        try:
            info = workspace_preset(workspace)
        except SpecValidationError:
            info = DatasetInfo(workspace=workspace, record=Record, entity=Entity, views={"image": Image})

        payload: dict[str, Any] = {
            "name": info.name,
            "workspace": workspace,
            "record": info.record,
            "entity": info.entity,
            "entity_dynamic_state": info.entity_dynamic_state,
            "views": dict(info.views),
        }
        for slot in supported_dataset_info_slots():
            if slot in _NOT_ANNOTATION_SLOTS:
                continue
            payload[slot] = getattr(info, slot)

        # Attrs extend the preset's classes (e.g. MEL's MelEntity keeps its `name`), not the bare bases.
        if self.record.get("attrs"):
            payload["record"] = _synthesize(info.record or Record, self.record["attrs"])
        if self.entity.get("attrs"):
            payload["entity"] = _synthesize(info.entity or Entity, self.entity["attrs"])
        if self.entity_dynamic_state is not None:
            payload["entity_dynamic_state"] = (
                _synthesize(EntityDynamicState, self.entity_dynamic_state["attrs"])
                if self.entity_dynamic_state.get("attrs")
                else EntityDynamicState
            )

        if self.annotations:
            slot_specs = (
                {slot: {} for slot in self.annotations} if isinstance(self.annotations, list) else self.annotations
            )
            annotation_slots = _annotation_slots()
            for slot in annotation_slots:
                payload[slot] = None  # the spec's annotation list replaces the preset's
            for slot, slot_spec in slot_specs.items():
                if slot not in annotation_slots:
                    known = ", ".join(sorted(annotation_slots))
                    raise SpecValidationError(f"Unknown annotation slot '{slot}' (known: {known}).")
                base = supported_slot_schema(slot)
                attrs = (slot_spec or {}).get("attrs") if isinstance(slot_spec, dict) else None
                payload[slot] = _synthesize(base, attrs) if attrs else base

        if self.views:
            views: dict[str, type[View]] = {}
            kind_classes: dict[str, type[View]] = {}
            for logical_name, view_spec in self.views.items():
                view_payload = {"kind": view_spec} if isinstance(view_spec, str) else dict(view_spec or {})
                kind = view_payload.get("kind")
                if kind not in _VIEW_KINDS:
                    known = ", ".join(sorted(_VIEW_KINDS))
                    raise SpecValidationError(f"View '{logical_name}': unknown kind {kind!r} (known: {known}).")
                raw_attrs = view_payload.get("attrs") or {}
                if not isinstance(raw_attrs, dict):
                    raise SpecValidationError(f"View '{logical_name}': attrs must be a mapping.")
                view_attrs: dict[str, Any] = dict(raw_attrs)
                if kind not in kind_classes:
                    kind_classes[kind] = (
                        _synthesize(_VIEW_KINDS[kind], view_attrs) if view_attrs else _VIEW_KINDS[kind]
                    )
                elif view_attrs and _attrs_from_schema(kind_classes[kind]) != _attrs_from_schema(
                    _synthesize(_VIEW_KINDS[kind], view_attrs)
                ):
                    raise SpecValidationError(
                        f"Views of kind '{kind}' share one table and must declare identical attrs."
                    )
                views[logical_name] = kind_classes[kind]
            payload["views"] = views

        return DatasetInfo.model_validate(payload)

    @classmethod
    def from_dataset_info(cls, info: DatasetInfo) -> "SchemaSpec":
        """Inverse of :meth:`compile`: recover the shorthand from a `DatasetInfo`.

        Raises:
            SpecValidationError: A table is outside the declarative dialect, or the shorthand
                recovered from it is one an import would refuse, such as a collection whose
                default is not a list.
        """
        from pixano.schemas import supported_dataset_info_slots

        views: dict[str, Any] = {}
        for logical_name, view_cls in info.views.items():
            base = next((b for b in view_cls.__mro__ if b in _KIND_BY_VIEW), None)
            if base is None:
                raise SpecValidationError(
                    f"View '{logical_name}' ({view_cls.__name__}) is outside the declarative dialect."
                )
            view_payload: dict[str, Any] = {"kind": _KIND_BY_VIEW[base]}
            if view_cls is not base:
                view_payload["attrs"] = _attrs_from_schema(view_cls)
            views[logical_name] = view_payload

        annotations: dict[str, Any] = {}
        for slot in supported_dataset_info_slots():
            if slot in _NOT_ANNOTATION_SLOTS:
                continue
            schema_cls = getattr(info, slot)
            if schema_cls is None:
                continue
            from pixano.schemas.table_names import supported_slot_schema

            base = supported_slot_schema(slot)
            annotations[slot] = {"attrs": _attrs_from_schema(schema_cls)} if schema_cls is not base else {}

        record = {"attrs": _attrs_from_schema(info.record)} if info.record and info.record is not Record else {}
        entity = {"attrs": _attrs_from_schema(info.entity)} if info.entity and info.entity is not Entity else {}
        entity_dynamic_state = (
            None
            if info.entity_dynamic_state is None
            else (
                {"attrs": _attrs_from_schema(info.entity_dynamic_state)}
                if info.entity_dynamic_state is not EntityDynamicState
                else {}
            )
        )
        try:
            return cls(
                views=views,
                record=record,
                entity=entity,
                entity_dynamic_state=entity_dynamic_state,
                annotations=(
                    sorted(annotations) if all(not payload for payload in annotations.values()) else annotations
                ),
            )
        except ValidationError as error:
            # An import validates the spec it reads (IO-115): a shorthand it would refuse cannot
            # describe this dataset, which then leaves through schema_manifest instead.
            raise SpecValidationError(f"Outside the declarative dialect: {keys_at_fault(error)}") from None


def keys_at_fault(error: ValidationError) -> str:
    """Name each key a validation error refuses, with why: ``media.mode: ...; medai: ...`` (IO-115)."""
    reasons = []
    for item in error.errors():
        where = ".".join(str(part) for part in item["loc"]) or "spec"
        reasons.append(f"{where}: {str(item['msg']).removeprefix('Value error, ')}")
    return "; ".join(reasons)


def _where_yaml_fails(error: yaml.YAMLError) -> str:
    """Where a YAML file fails and why, by line and column (1-based), without quoting its lines."""
    problem = getattr(error, "problem", None)
    mark = getattr(error, "problem_mark", None)
    if problem is None or mark is None:
        return ""
    return f" at line {mark.line + 1}, column {mark.column + 1}: {problem}"


def read_spec_file(path: Path) -> dict[str, Any] | None:
    """Read a `dataset.yaml` file: its mapping, or None when it holds nothing.

    Raises:
        SpecValidationError: The file is missing, is not UTF-8 text, is not valid YAML, or holds
            something other than a mapping.
    """
    provenance = Provenance(file=str(path))
    try:
        payload = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SpecValidationError("Spec file not found.", provenance) from None
    except UnicodeDecodeError:
        raise SpecValidationError("Spec file is not UTF-8 text.", provenance) from None
    except yaml.YAMLError as exc:
        raise SpecValidationError(f"Invalid YAML{_where_yaml_fails(exc)}.", provenance) from None
    if payload is not None and not isinstance(payload, dict):
        raise SpecValidationError("Spec file must contain a YAML mapping.", provenance)
    return payload


class ImportSpec(BaseModel):
    """Declarative description of one import job (spec §4)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    pixano: Literal[2] = 2
    dataset: DatasetSpec = Field(default_factory=DatasetSpec)
    format: str = "auto"
    media: MediaPolicy = Field(default_factory=MediaPolicy)
    schema_: SchemaSpec | None = Field(default=None, alias="schema")
    schema_manifest: dict[str, Any] | None = None
    defaults: dict[str, Any] = Field(default_factory=dict)
    ids: IdPolicy = Field(default_factory=IdPolicy)
    mode: Literal["create", "overwrite", "add"] = "create"
    options: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_yaml(cls, path: Path) -> "ImportSpec":
        """Load a spec from a `dataset.yaml` file with provenance-carrying errors."""
        payload = read_spec_file(path)
        if payload is None:
            raise SpecValidationError("Spec file must contain a YAML mapping.", Provenance(file=str(path)))
        return cls.from_payload(payload, Provenance(file=str(path)))

    @classmethod
    def from_payload(cls, payload: Any, provenance: Provenance | None = None) -> "ImportSpec":
        """Validate an import spec, or refuse it with the keys at fault (IO-115).

        Args:
            payload: The import spec, as a `dataset.yaml` or a request body writes it.
            provenance: Where the payload comes from, such as the file it was read from.

        Raises:
            SpecValidationError: The payload is no mapping, or a key of it is not valid.
        """
        if not isinstance(payload, dict):
            raise SpecValidationError("An import spec must be a mapping.", provenance)
        try:
            return cls.model_validate(payload)
        except ValidationError as error:
            raise SpecValidationError(f"Invalid import spec: {keys_at_fault(error)}", provenance) from None

    def fingerprint(self) -> str:
        """Stable fingerprint of the spec (identity of the import configuration)."""
        return fingerprint(self.model_dump(mode="json", by_alias=True))


class ExportSpec(BaseModel):
    """Declarative description of one export job (spec §10).

    Attributes:
        format: Export format name.
        destination: Destination directory.
        media: ``files`` dumps embedded bytes beside the output; ``uris`` writes stored URIs.
        options: Format options (e.g. ``include_record_fields`` for ``pixano_jsonl``).
        review_statuses: The review statuses of the MODEL annotations to export (spec amendment
            of 2026-10-05). Annotations no model produced are always exported, and a model's
            annotation without a status counts as ``pending``. Empty, the default, means no
            selection: every annotation is exported.
    """

    model_config = ConfigDict(extra="forbid")

    format: str
    destination: str
    media: Literal["files", "uris"] = "files"
    options: dict[str, Any] = Field(default_factory=dict)
    review_statuses: list[ReviewStatus] = Field(default_factory=list)

    @field_validator("review_statuses")
    @classmethod
    def _in_declaration_order(cls, statuses: list[ReviewStatus]) -> list[ReviewStatus]:
        # One order whatever the caller's, without repeats: the selection is recorded in the job
        # spec and in the exported dataset.yaml, where two equal selections must read the same.
        return [status for status in ReviewStatus if status in statuses]

    @field_validator("options")
    @classmethod
    def _selection_is_not_an_option(cls, options: dict[str, Any]) -> dict[str, Any]:
        # An exported dataset.yaml records the selection under `options`; copied back into an
        # export request there, it would select nothing while reading as if it did.
        if "review_statuses" in options:
            raise ValueError("review_statuses is a field of the export itself, not a format option.")
        return options


# ---------------------------------------------------------------------------
# Workspace presets — data transcription of the folder builders' DEFAULT_INFOs
# ---------------------------------------------------------------------------


class MelEntity(Entity):
    """Entity used by image-text entity-linking (MEL) datasets."""

    name: str = ""


def workspace_preset(workspace: WorkspaceType) -> DatasetInfo:
    """Return a fresh default `DatasetInfo` for a workspace (spec §4).

    These replace the deleted folder builders' ``DEFAULT_INFO`` objects: they
    pre-fill views and annotation slots so a minimal spec (name + workspace)
    is enough to import the common cases.
    """
    if workspace == WorkspaceType.IMAGE:
        return DatasetInfo(
            workspace=WorkspaceType.IMAGE,
            record=Record,
            entity=Entity,
            bbox=BBox,
            keypoint=KeyPoints,
            views={"image": Image},
        )
    if workspace == WorkspaceType.VIDEO:
        return DatasetInfo(
            workspace=WorkspaceType.VIDEO,
            record=Record,
            entity=Entity,
            entity_dynamic_state=EntityDynamicState,
            bbox=BBox,
            keypoint=KeyPoints,
            tracklet=Tracklet,
            views={"image": SequenceFrame},
        )
    if workspace == WorkspaceType.IMAGE_VQA:
        return DatasetInfo(
            workspace=WorkspaceType.IMAGE_VQA,
            record=Record,
            entity=Entity,
            message=Message,
            views={"image": Image},
        )
    if workspace == WorkspaceType.IMAGE_TEXT_ENTITY_LINKING:
        return DatasetInfo(
            workspace=WorkspaceType.IMAGE_TEXT_ENTITY_LINKING,
            record=Record,
            entity=MelEntity,
            text_span=TextSpan,
            bbox=BBox,
            mask=CompressedRLE,
            views={"image": Image, "text": Text},
        )
    raise SpecValidationError(f"No workspace preset for workspace '{workspace.value}'.")


def resolve_dataset_info(spec: ImportSpec) -> DatasetInfo:
    """Resolve the target `DatasetInfo` for a spec (spec §4).

    Priority: verbatim ``schema_manifest`` payloads (the round-trip escape for
    schemas outside the authoring dialect) > the ``schema`` shorthand compiled
    onto the workspace preset > the bare workspace preset.
    """
    if spec.schema_manifest is not None:
        from pixano.datasets.dataset_schema import _deserialize_table_schema

        statistics = sorted(set(spec.schema_manifest) & set(STATISTICS_SLOTS))
        if statistics:
            # Computed from a dataset, and computed again on another (backend-processing §22.3).
            raise SpecValidationError(f"Invalid schema_manifest: an import takes no statistics table ({statistics}).")
        payload: dict[str, Any] = {"workspace": spec.dataset.workspace}
        try:
            for slot_name, manifest in spec.schema_manifest.items():
                if slot_name == "views":
                    payload["views"] = {
                        logical_name: _deserialize_table_schema(view_manifest)
                        for logical_name, view_manifest in manifest.items()
                    }
                else:
                    payload[slot_name] = _deserialize_table_schema(manifest)
            return DatasetInfo.model_validate(payload)
        except Exception as exc:
            raise SpecValidationError(f"Invalid schema_manifest: {exc}") from None
    if spec.schema_ is not None:
        return spec.schema_.compile(spec.dataset.workspace)
    return workspace_preset(spec.dataset.workspace)
