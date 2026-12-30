# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Schema serialization utilities for table schemas.

This module provides helpers to serialize and deserialize LanceModel-based
table schemas to/from JSON-compatible dicts.  These are used by
:class:`DatasetInfo` to persist the schema of each table in the catalogue.
"""

from base64 import b64decode, b64encode
from datetime import datetime
from types import NoneType, UnionType
from typing import Any, Optional, Union, get_args, get_origin

from lancedb.pydantic import FixedSizeListMixin, LanceModel, Vector
from pydantic import BaseModel, Field, create_model
from pydantic_core import PydanticUndefined

from pixano.features.pyarrow_utils import DESERIALIZE_PYARROW_DATATYPE, SERIALIZE_PYARROW_DATATYPE
from pixano.features.types.nd_array_float import NDArrayFloat
from pixano.schemas import CANONICAL_SCHEMA_MAP


# ---------------------------------------------------------------------------
# Manifest type registry (for annotation serialization/deserialization)
# ---------------------------------------------------------------------------

_MANIFEST_TYPES: dict[str, type] = {
    "bool": bool,
    "bytes": bytes,
    "bytearray": bytearray,
    "complex": complex,
    "datetime": datetime,
    "float": float,
    "int": int,
    "memoryview": memoryview,
    "str": str,
    "NDArrayFloat": NDArrayFloat,
}


_TIMESTAMP_EXCLUDE = {"created_at": True, "updated_at": True}


class DatasetItem(BaseModel):
    """Legacy compatibility model for item-centric tests and fixtures."""

    id: str = ""
    split: str = "default"
    created_at: datetime = Field(default_factory=datetime.now)
    updated_at: datetime = Field(default_factory=datetime.now)
    status: str = "new"
    comment: str = ""

    @classmethod
    def to_dataset_schema(cls):
        """Convert to dataset schema (unsupported legacy method)."""
        raise NotImplementedError("DatasetItem compatibility methods are not supported by the record-based API.")

    @classmethod
    def from_dataset_schema(cls, schema):
        """Build from dataset schema (unsupported legacy method)."""
        raise NotImplementedError("DatasetItem compatibility methods are not supported by the record-based API.")

    def to_schemas_data(self, schema):
        """Convert to schemas data (unsupported legacy method)."""
        raise NotImplementedError("DatasetItem compatibility methods are not supported by the record-based API.")


def build_model_dump_exclude_timestamps(model: BaseModel) -> dict[str, Any]:
    """Build a native Pydantic exclude map that removes timestamps recursively."""
    exclude: dict[str, Any] = dict(_TIMESTAMP_EXCLUDE)
    for field_name in type(model).model_fields:
        value = getattr(model, field_name, None)
        if isinstance(value, BaseModel):
            exclude[field_name] = build_model_dump_exclude_timestamps(value)
        elif isinstance(value, list):
            nested = [item for item in value if isinstance(item, BaseModel)]
            if nested:
                exclude[field_name] = {"__all__": build_model_dump_exclude_timestamps(nested[0])}
    return exclude


# ---------------------------------------------------------------------------
# Field-level helpers
# ---------------------------------------------------------------------------


def _field_definition(annotation: Any, field_info: Any) -> tuple[Any, Any]:
    if field_info.default_factory is not None:
        return annotation, Field(default_factory=field_info.default_factory)
    if field_info.default is not PydanticUndefined:
        return annotation, field_info.default
    return annotation, ...


def _field_definition_from_info(field_info: Any) -> tuple[Any, Any]:
    return _field_definition(field_info.annotation, field_info)


def _encode_manifest_default(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"__bytes__": b64encode(value).decode("ascii")}
    if isinstance(value, BaseModel):
        return value.model_dump()
    if isinstance(value, list):
        return [_encode_manifest_default(item) for item in value]
    if isinstance(value, dict):
        return {key: _encode_manifest_default(item) for key, item in value.items()}
    return value


def _decode_manifest_default(value: Any) -> Any:
    if isinstance(value, dict):
        if "__bytes__" in value:
            return b64decode(value["__bytes__"])
        return {key: _decode_manifest_default(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode_manifest_default(item) for item in value]
    return value


def _field_base_annotation(annotation: Any) -> tuple[bool, Any]:
    origin = get_origin(annotation)
    if origin in (list, tuple):
        args = get_args(annotation)
        if not args:
            raise ValueError(f"Collection annotation '{annotation}' is missing inner type.")
        return True, args[0]
    return False, annotation


def _split_optional(annotation: Any) -> tuple[bool, Any]:
    """Split `X | None` into `(True, X)`; any other annotation is `(False, annotation)`."""
    if get_origin(annotation) in (Union, UnionType):
        args = get_args(annotation)
        if len(args) == 2 and NoneType in args:
            return True, next(arg for arg in args if arg is not NoneType)
    return False, annotation


def _serialize_annotation(annotation: Any) -> dict[str, Any]:
    """Describe an annotation; a nullable one (`X | None`) adds `"nullable": True` to the description of `X`."""
    nullable, value_annotation = _split_optional(annotation)
    payload = _serialize_value_annotation(value_annotation)
    if nullable:
        payload["nullable"] = True
    return payload


def _serialize_value_annotation(annotation: Any) -> dict[str, Any]:
    collection, inner = _field_base_annotation(annotation)
    payload: dict[str, Any] = {
        "collection": collection,
    }

    if get_origin(inner) is None and isinstance(inner, type) and issubclass(inner, FixedSizeListMixin):
        payload["type"] = "FixedSizeList"
        payload["dim"] = inner.dim()  # type: ignore[attr-defined]
        payload["value_type"] = SERIALIZE_PYARROW_DATATYPE[inner.value_arrow_type()]  # type: ignore[attr-defined]
        return payload

    if get_origin(inner) is not None:
        if get_origin(inner).__name__ == "Literal":
            payload["type"] = "str"
            return payload
        raise ValueError(f"Unsupported field annotation '{annotation}'.")

    if not isinstance(inner, type):
        raise ValueError(f"Unsupported field annotation '{annotation}'.")

    payload["type"] = inner.__name__
    return payload


def _deserialize_annotation(payload: dict[str, Any]) -> Any:
    type_name = payload["type"]
    if type_name == "FixedSizeList":
        annotation = Vector(payload["dim"], DESERIALIZE_PYARROW_DATATYPE[payload["value_type"]])
    elif type_name in _MANIFEST_TYPES:
        annotation = _MANIFEST_TYPES[type_name]
    else:
        raise ValueError(f"Type '{type_name}' not registered in schema manifest.")

    if payload["collection"]:
        annotation = list[annotation]  # type: ignore[valid-type]
    if payload.get("nullable"):
        return Optional[annotation]  # noqa: UP045 (`annotation` is a value, not a type expression)
    return annotation


def _serialize_field(field_name: str, field_info: Any) -> dict[str, Any]:
    payload = _serialize_annotation(field_info.annotation)
    payload["required"] = field_info.is_required()

    if not field_info.is_required() and field_info.default is not PydanticUndefined:
        payload["default"] = _encode_manifest_default(field_info.default)

    return payload


def _field_matches_base(field_name: str, field_info: Any, base_field: Any | None) -> bool:
    if base_field is None:
        return False
    return _serialize_field(field_name, field_info) == _serialize_field(field_name, base_field)


def _manifest_field_matches_base(field_name: str, payload: dict[str, Any], base_field: Any | None) -> bool:
    if base_field is None:
        return False
    return payload == _serialize_field(field_name, base_field)


def _coerce_manifest_default(default: Any, annotation: Any, collection: bool) -> Any:
    if collection:
        if not isinstance(default, list):
            return default
        inner = annotation
        if isinstance(inner, type) and issubclass(inner, BaseModel):
            return [inner.model_validate(item) if isinstance(item, dict) else item for item in default]  # type: ignore[attr-defined]
        return default

    if isinstance(annotation, type) and issubclass(annotation, BaseModel) and isinstance(default, dict):
        return annotation.model_validate(default)  # type: ignore[attr-defined]

    return default


def _deserialize_field(base_type: type[LanceModel], field_name: str, payload: dict[str, Any]) -> tuple[Any, Any]:
    annotation = _deserialize_annotation(payload)
    required = payload["required"]
    collection = payload["collection"]
    base_annotation = get_args(annotation)[0] if collection else annotation

    if required:
        return annotation, ...

    if "default" in payload:
        default = _decode_manifest_default(payload["default"])
        default = _coerce_manifest_default(default, base_annotation, collection)
        return annotation, default

    base_field = base_type.model_fields.get(field_name)
    if base_field is None:
        raise ValueError(f"Field '{field_name}' is missing a default in schema manifest.")

    return _field_definition(annotation, base_field)


# ---------------------------------------------------------------------------
# Table-level serialization
# ---------------------------------------------------------------------------


def serialize_all_fields(schema: type[LanceModel]) -> dict[str, dict[str, Any]]:
    """Serialize every field of a schema, including inherited base fields.

    Unlike `_serialize_table_schema`, which emits only the fields that differ
    from the canonical base (so `id`/`split`/`status`/`created_at`/`updated_at`
    are omitted), this returns the full column set with its `{type, collection,
    required, default?}` descriptor for each field. The explorer's filter
    catalogue needs the base fields to expose them as filterable/sortable
    columns.

    Args:
        schema: The schema class to serialize.

    Returns:
        Mapping of field name to its serialized descriptor.
    """
    return {
        field_name: _serialize_field(field_name, field_info)
        for field_name, field_info in schema.model_fields.items()  # type: ignore[attr-defined]
    }


def _serialize_table_schema(schema: type[LanceModel]) -> dict[str, Any]:
    """Serialize a LanceModel schema to a JSON-compatible dict.

    The output contains a ``"base"`` key (the canonical Pixano base type name)
    and a ``"fields"`` dict with only the fields that differ from the base.
    If the schema is a custom subclass, a ``"name"`` key is also included.

    Args:
        schema: The schema class to serialize.

    Returns:
        Serialized schema dict.
    """
    from pixano.utils import get_super_type_from_dict

    base_type = get_super_type_from_dict(schema, CANONICAL_SCHEMA_MAP)
    if base_type is None:
        raise ValueError(f"Schema {schema.__name__} does not have a canonical Pixano base type.")

    payload: dict[str, Any] = {
        "base": base_type.__name__,
        "fields": {
            field_name: _serialize_field(field_name, field_info)
            for field_name, field_info in schema.model_fields.items()  # type: ignore[attr-defined]
            if not _field_matches_base(field_name, field_info, base_type.model_fields.get(field_name))  # type: ignore[attr-defined]
        },
    }

    if schema is not base_type:
        payload["name"] = schema.__name__

    return payload


def serialize_dataset_info_schema(info: Any) -> dict[str, Any]:
    """Serialize a DatasetInfo's resolved schema for display (plan ``inferred_schema``, REST).

    The payload mirrors what ``GET /datasets/{id}/info`` serves per slot: the
    workspace, each logical view with the pixel values it declares, and every non-``None`` schema
    slot but the statistics' as a ``{base, name?, fields}`` manifest dict.

    Args:
        info: The resolved ``DatasetInfo``.

    Returns:
        JSON-compatible schema payload.
    """
    from pixano.schemas import STATISTICS_SLOTS, supported_dataset_info_slots

    pixel_values = getattr(info, "pixel_values", {})
    payload: dict[str, Any] = {
        "workspace": getattr(info.workspace, "value", str(info.workspace)),
        # Each view with the pixel values it declares, or None (IO-144, API-95).
        "views": {
            name: {
                **_serialize_table_schema(cls),
                "pixel_values": pixel_values[name].to_json() if name in pixel_values else None,
            }
            for name, cls in sorted(info.views.items())
        },
    }
    for slot in supported_dataset_info_slots():
        if slot in STATISTICS_SLOTS:
            # Computed from the dataset, never displayed as its schema (backend-processing §22.3).
            continue
        schema_cls = getattr(info, slot, None)
        if schema_cls is not None:
            payload[slot] = _serialize_table_schema(schema_cls)
    return payload


def _deserialize_table_schema(payload: dict[str, Any]) -> type[LanceModel]:
    """Deserialize a JSON dict back into a LanceModel schema class.

    Args:
        payload: Serialized schema dict (from :func:`_serialize_table_schema`).

    Returns:
        The deserialized schema class.
    """
    base_name = payload["base"]
    base_type = CANONICAL_SCHEMA_MAP.get(base_name)
    if base_type is None:
        raise ValueError(f"Base schema '{base_name}' not found in registry.")

    model_name = payload.get("name")
    if model_name is None:
        if payload.get("fields"):
            raise ValueError(
                f"Schema manifest for base '{base_name}' declares custom fields but no subclass 'name'; "
                "refusing to silently drop them."
            )
        return base_type

    fields = {
        field_name: _deserialize_field(base_type, field_name, field_payload)
        for field_name, field_payload in payload["fields"].items()
        if not _manifest_field_matches_base(field_name, field_payload, base_type.model_fields.get(field_name))
    }
    return create_model(model_name, __base__=base_type, **fields)
