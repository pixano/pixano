# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from lancedb.pydantic import LanceModel
from pydantic import BaseModel, Field, field_serializer, field_validator, model_validator
from typing_extensions import Self

from pixano.datasets.pixel_values import PixelValueSpec
from pixano.datasets.workspaces import WorkspaceType
from pixano.schemas import (
    BBox,
    BBox3D,
    Classification,
    CompressedRLE,
    Entity,
    EntityDynamicState,
    EntityStatistics,
    KeyPoints,
    Message,
    MultiPath,
    Record,
    RecordComponent,
    RecordStatistics,
    Relation,
    TextSpan,
    TimeSeries,
    Tracklet,
    View,
    canonical_table_name_for_schema,
    canonical_table_name_for_slot,
    is_image,
    is_sequence_frame,
    is_supported_view_schema,
    supported_dataset_info_slots,
    validate_canonical_table_map,
)
from pixano.schemas.schema_group import SchemaGroup, schema_to_group
from pixano.schemas.table_names import FAMILIES_OF_EVERY_DATASET
from pixano.statistics.computed import ComputedStatistic


BOOKMARK_TYPES: tuple[str, ...] = ("TODO", "NEW", "FAVORITE")

LAYOUT_VERSION = 7
"""The version of the layout that this release makes, and the only one that it opens (DATA-51, DATA-65).

Version 7 keeps the pixel values of the views in the rows of the views (DATA-62), whether a view declares them
or not.
"""


_DATASET_INFO_SLOT_TYPES: dict[str, type[LanceModel]] = {
    "record": Record,
    "entity": Entity,
    "entity_dynamic_state": EntityDynamicState,
    "bbox": BBox,
    "bbox3d": BBox3D,
    "mask": CompressedRLE,
    "multi_path": MultiPath,
    "keypoint": KeyPoints,
    "classification": Classification,
    "relation": Relation,
    "tracklet": Tracklet,
    "message": Message,
    "timeseries": TimeSeries,
    "text_span": TextSpan,
    "record_statistics": RecordStatistics,
    "entity_statistics": EntityStatistics,
}


class DatasetInfo(BaseModel):
    """Information and schema definition of a dataset.

    Users declare schemas by role and Pixano derives canonical physical table
    names internally. Multiple logical views may share the same physical table
    and are distinguished by the view ``logical_name`` field.

    Attributes:
        id: Dataset ID. Must be unique.
        name: Dataset name.
        description: Dataset description.
        size: Dataset estimated size.
        creation_date: ISO creation date string. Auto-populated if empty.
        workspace: Workspace type.
        storage_mode: How media data is stored.
        spec_version: Version of the layout of the dataset (DATA-51). `Dataset.create` gives it
            this release's.
        record: Main record schema.
        entity: Entity schema.
        entity_dynamic_state: Entity dynamic state schema.
        bbox: Bounding box schema.
        bbox3d: 3D bounding box schema.
        mask: Mask schema.
        keypoint: Keypoint schema.
        classification: Classification schema.
        relation: Relation schema.
        tracklet: Tracklet schema.
        message: Message schema.
        text_span: Text span schema.
        record_statistics: Schema of the records' statistics table, which gains a column per
            statistic computed.
        entity_statistics: Schema of the objects' statistics table, which gains a column per
            statistic computed.
        statistics: The statistics the dataset holds the values of, with the job that computed
            them last (backend-processing §22).
        views: Mapping of logical view names to view schema classes.
        pixel_values: The pixel values that a logical view of images or frames declares, by the view's
            logical name (DATA-62). The catalogue keeps them in the row of their view. Only the import that
            makes the dataset gives them: no change of the description changes them afterwards.
    """

    id: str = ""
    name: str = ""
    description: str = ""
    size: str = "Unknown"
    creation_date: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    workspace: WorkspaceType = WorkspaceType.UNDEFINED
    storage_mode: Literal["filesystem", "embedded", "mixed"] = "filesystem"
    spec_version: int = LAYOUT_VERSION
    record: type[Record] | None = None
    entity: type[Entity] | None = None
    entity_dynamic_state: type[EntityDynamicState] | None = None
    bbox: type[BBox] | None = None
    bbox3d: type[BBox3D] | None = None
    mask: type[CompressedRLE] | None = None
    multi_path: type[MultiPath] | None = None
    keypoint: type[KeyPoints] | None = None
    classification: type[Classification] | None = None
    relation: type[Relation] | None = None
    tracklet: type[Tracklet] | None = None
    message: type[Message] | None = None
    timeseries: type[TimeSeries] | None = None
    text_span: type[TextSpan] | None = None
    record_statistics: type[RecordStatistics] | None = None
    entity_statistics: type[EntityStatistics] | None = None
    statistics: list[ComputedStatistic] = Field(default_factory=list)
    views: dict[str, type[View]] = Field(default_factory=dict)
    pixel_values: dict[str, PixelValueSpec] = Field(default_factory=dict)
    tables: dict[str, type[LanceModel]] = Field(default_factory=dict, exclude=True)

    model_config = {"arbitrary_types_allowed": True}

    # ------------------------------------------------------------------
    # Validators
    # ------------------------------------------------------------------

    @field_serializer("workspace")
    def serialize_workspace(self, workspace: WorkspaceType):
        """Dump workspace as string value, not enum."""
        return workspace.value

    @field_serializer("statistics")
    def serialize_statistics(self, statistics: list[ComputedStatistic]) -> list[dict]:
        """Dump the computed statistics as JSON values, their dates as text."""
        return [computed.model_dump(mode="json") for computed in statistics]

    @field_validator("id", mode="after")
    @classmethod
    def _id_validator(cls, v: str) -> str:
        if " " in v:
            raise ValueError("id must not contain spaces")
        return v

    @model_validator(mode="before")
    @classmethod
    def _normalize_input(cls, data: object) -> object:
        if not isinstance(data, dict):
            return data

        normalized = dict(data)
        if normalized.get("tables"):
            raise ValueError("DatasetInfo no longer accepts a 'tables' mapping. Use fixed schema slots and 'views'.")
        return normalized

    @model_validator(mode="after")
    def _validate_tables(self) -> Self:
        """Validate schema slots and derive canonical physical tables."""
        slot_values: dict[str, type[LanceModel] | None] = {
            slot_name: getattr(self, slot_name) for slot_name in supported_dataset_info_slots()
        }

        for slot_name, schema_cls in slot_values.items():
            if schema_cls is None:
                continue
            expected_schema = _DATASET_INFO_SLOT_TYPES[slot_name]
            if not (isinstance(schema_cls, type) and issubclass(schema_cls, expected_schema)):
                raise ValueError(
                    f"DatasetInfo.{slot_name} must be a subclass of {expected_schema.__name__}, got {schema_cls}."
                )

        derived_tables: dict[str, type[LanceModel]] = {}
        for slot_name, schema_cls in slot_values.items():
            if schema_cls is None:
                continue
            table_name = canonical_table_name_for_slot(slot_name)
            derived_tables[table_name] = schema_cls

        for logical_name, schema_cls in self.views.items():
            if not logical_name.strip():
                raise ValueError("View logical names must be non-empty.")
            if not (
                isinstance(schema_cls, type) and issubclass(schema_cls, View) and is_supported_view_schema(schema_cls)
            ):
                raise ValueError(
                    "DatasetInfo.views values must be supported canonical View subclasses. "
                    f"Got {schema_cls} for logical view '{logical_name}'."
                )
            table_name = canonical_table_name_for_schema(schema_cls)
            existing_schema = derived_tables.get(table_name)
            if existing_schema is not None and existing_schema is not schema_cls:
                raise ValueError(
                    f"Logical views sharing table '{table_name}' must use the same schema class. "
                    f"Got {existing_schema} and {schema_cls}."
                )
            derived_tables[table_name] = schema_cls

        for logical_name in self.pixel_values:
            view_cls = self.views.get(logical_name)
            if view_cls is None:
                raise ValueError(f"Pixel values are declared for '{logical_name}', which is no view of the dataset.")
            if not (is_image(view_cls) or is_sequence_frame(view_cls)):
                raise ValueError(
                    f"View '{logical_name}' declares pixel values, but it holds neither images nor frames (DATA-62)."
                )

        if derived_tables:
            if "records" not in derived_tables:
                raise ValueError("A record schema is required when defining dataset tables.")
            for table_name, schema_cls in derived_tables.items():
                if not (isinstance(schema_cls, type) and issubclass(schema_cls, LanceModel)):
                    raise ValueError(f"Table '{table_name}' schema must be a LanceModel subclass, got {schema_cls}.")
                if table_name != "records" and not issubclass(schema_cls, RecordComponent):
                    raise ValueError(
                        f"Table '{table_name}' schema must be a RecordComponent subclass, got {schema_cls}."
                    )

        validate_canonical_table_map(derived_tables)

        self.tables = derived_tables
        return self

    # ------------------------------------------------------------------
    # Derived properties
    # ------------------------------------------------------------------

    @property
    def groups(self) -> dict[SchemaGroup, set[str]]:
        """Compute schema groups dynamically from the tables mapping."""
        groups: dict[SchemaGroup, set[str]] = {g: set() for g in SchemaGroup}
        for table_name, schema_cls in self.tables.items():
            try:
                group = schema_to_group(schema_cls)
                if group in groups:
                    groups[group].add(table_name)
            except ValueError:
                pass
        return groups

    def with_tables_of_every_dataset(self) -> Self:
        """A copy that also declares the tables every dataset holds (DATA-54).

        A slot declared keeps its schema, and one left undeclared takes its family's base schema. This
        description itself does not change: an import reads the kinds its own schema declares, not
        those its dataset holds a table for.

        Returns:
            The completed copy.
        """
        missing = [family for family in FAMILIES_OF_EVERY_DATASET if getattr(self, family.slot_name) is None]
        return self.model_copy(
            update={
                **{family.slot_name: family.base_schema for family in missing},
                "tables": {**self.tables, **{family.table_name: family.base_schema for family in missing}},
            }
        )

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    _SCHEMA_FIELDS: set[str] = {"tables", "views", "pixel_values", *_DATASET_INFO_SLOT_TYPES.keys()}

    def json_info_dump(self) -> dict:
        """Return a JSON-serializable dict of the dataset metadata, as an export carries it.

        This excludes all schema-type fields (``tables``, ``views``, and schema
        slot fields like ``record``, ``entity``, etc.) that contain Python class
        objects which cannot be serialized to JSON, the ``pixel_values`` that belong
        to the views, and the statistics the dataset computed: no export carries them
        (backend-processing §22.3).
        """
        return self.model_dump(exclude={*self._SCHEMA_FIELDS, "statistics"})
