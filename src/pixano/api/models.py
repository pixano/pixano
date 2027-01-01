# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Lean API transport models derived from canonical Pixano schemas."""

import base64
from typing import Any, Generic, Literal, TypeVar

from lancedb.pydantic import LanceModel
from pydantic import BaseModel, ConfigDict, Field, create_model, field_serializer

from pixano.datasets import Dataset, DatasetFeaturesValues, DatasetInfo
from pixano.datasets.dataset_schema import _serialize_table_schema
from pixano.datasets.entity_attributes import EntityAttribute
from pixano.db import ListedDataset
from pixano.schemas import (
    BBox,
    BBox3D,
    Classification,
    CompressedRLE,
    Embedding,
    Entity,
    EntityDynamicState,
    EntityStatistics,
    KeyPoints,
    Message,
    MultiPath,
    Record,
    RecordStatistics,
    Relation,
    SchemaGroup,
    TextSpan,
    TimeSeries,
    Tracklet,
    is_statistics,
)
from pixano.statistics.computed import ComputedStatistic


T = TypeVar("T")


class TransportModel(BaseModel):
    """Base class for API request models."""

    model_config = ConfigDict(extra="allow")


class ResponseModel(BaseModel):
    """Base class for API response models."""

    model_config = ConfigDict(extra="allow", from_attributes=True)


class PaginatedResponse(BaseModel, Generic[T]):
    """Paginated list response."""

    items: list[T]
    total: int
    limit: int
    offset: int


def _field_definition(field_name: str, schema: type[LanceModel], optional: bool) -> tuple[Any, Any]:
    field = schema.model_fields[field_name]
    annotation = field.annotation | None if optional else field.annotation

    if optional:
        return annotation, None
    if field.default_factory is not None:
        return annotation, Field(default_factory=field.default_factory)
    if field.is_required():
        return annotation, ...
    return annotation, field.default


def _create_transport_model(
    name: str,
    schema: type[LanceModel],
    *,
    exclude_fields: set[str] | frozenset[str] = frozenset(),
    required_fields: set[str] | frozenset[str] = frozenset(),
    optional: bool = False,
) -> type[BaseModel]:
    field_definitions: dict[str, tuple[Any, Any]] = {}
    for field_name in schema.model_fields:
        if field_name in exclude_fields:
            continue
        if field_name in required_fields:
            field = schema.model_fields[field_name]
            field_definitions[field_name] = (field.annotation, ...)
            continue
        field_definitions[field_name] = _field_definition(field_name, schema, optional)

    base_class = ResponseModel if optional is False and name.endswith("Response") else TransportModel
    return create_model(name, __base__=base_class, **field_definitions)


def serialize_row(
    row: LanceModel,
    *,
    exclude_fields: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Convert a Lance row to a flat API payload."""
    payload: dict[str, Any] = {}
    for key, value in row.model_dump(exclude=set(exclude_fields)).items():
        if isinstance(value, bytes):
            continue
        payload[key] = value
    return payload


def merge_update_payload(existing_row: LanceModel, patch: dict[str, Any]) -> dict[str, Any]:
    """Apply a partial update payload onto an existing row dump."""
    merged = existing_row.model_dump()
    for key, value in patch.items():
        if value is None:
            continue
        merged[key] = value
    return merged


RecordCreate = _create_transport_model(
    "RecordCreate",
    Record,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
RecordUpdate = _create_transport_model(
    "RecordUpdate",
    Record,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
RecordResponse = _create_transport_model("RecordResponse", Record)


class PreviewDescriptor(ResponseModel):
    resource: str
    id: str
    kind: str
    preview_url: str
    excerpt: str | None = None


class RecordListResponse(RecordResponse):  # type: ignore[valid-type, misc]
    view_previews: dict[str, PreviewDescriptor] | None = None
    # The values of the columns the dataset computed per record — its statistics —, by the name the
    # explorer's catalogue gives them, `record_statistics.<name>` (backend-processing §22.5). Named
    # apart from a record's own fields.
    computed_values: dict[str, int | float | None] | None = None


class ColumnDescriptorResponse(ResponseModel):
    """One filterable/sortable column, as published to the explorer UI."""

    name: str
    type: str
    collection: bool
    source: str
    filterable: bool
    sortable: bool
    searchable: bool
    indexed: bool
    operators: list[str]
    values: list[str] | None = None
    values_complete: bool = True
    table: str = SchemaGroup.RECORD.value
    label: str | None = None
    unit: str | None = None


class EmbeddingSpaceStatus(ResponseModel):
    """One embeddings model of a dataset — its space —, as a search can use it.

    Attributes:
        id: The space's identifier, what a search, the default and a deletion name it by.
        model_id: The model's name, as the inference serves it.
        checkpoint: The weights loaded under that name; empty when they were not told.
        dim: The vectors' dimension.
        default: Whether a search that names no model reads this one.
        status: Its health, as `SearchCapabilities.status` words it.
        detail: What is wrong with it, when something is.
        embedded_rows: The media it holds a vector of.
    """

    id: str
    model_id: str
    checkpoint: str
    dim: int
    default: bool
    status: str
    detail: str | None = None
    embedded_rows: int = 0


class SearchCapabilities(ResponseModel):
    """Available search modes for a dataset, with embedding-storage health.

    A dataset holds the embeddings of several models, each a space of its own (`spaces`); `status`,
    `detail` and `embedded_rows` are those of the default one, the one a search naming no model
    reads.
    """

    # "semantic" when the default embeddings — those a search naming no model reads — can be searched.
    modes: list[str] = Field(default_factory=lambda: ["text"])
    # The models a semantic search can name — each name finding embeddings that can be searched —, the
    # default one first.
    models: list[str] = Field(default_factory=list)
    # Embedding health: "absent" (never computed), "ready", "partial" (some records missing),
    # or a degraded state needing recompute ("missing_table" | "empty" | "dim_mismatch" | "corrupt").
    status: str = "absent"
    detail: str | None = None
    embedded_rows: int = 0
    total_records: int = 0
    # Embeddings belong to media: completeness is `embedded_rows` out of `total_media`.
    total_media: int = 0
    spaces: list[EmbeddingSpaceStatus] = Field(default_factory=list)


class FilterSchemaResponse(ResponseModel):
    """Capability document for the explorer's filter/sort/search affordances."""

    table: str
    columns: list[ColumnDescriptorResponse]
    search: SearchCapabilities


class NeighborsResponse(ResponseModel):
    """A record's neighbors within the current filtered, sorted result set."""

    prev: str | None = None
    next: str | None = None
    position: int | None = None
    total: int


class ConditionalDeleteResponse(ResponseModel):
    """What a delete asked only on a condition did.

    Attributes:
        deleted: Whether the row was deleted. False: the condition did not hold, and nothing
            changed.
    """

    deleted: bool


EntityCreate = _create_transport_model(
    "EntityCreate",
    Entity,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
EntityUpdate = _create_transport_model(
    "EntityUpdate",
    Entity,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
EntityResponse = _create_transport_model("EntityResponse", Entity)

EntityDynamicStateCreate = _create_transport_model(
    "EntityDynamicStateCreate",
    EntityDynamicState,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
EntityDynamicStateUpdate = _create_transport_model(
    "EntityDynamicStateUpdate",
    EntityDynamicState,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
EntityDynamicStateResponse = _create_transport_model("EntityDynamicStateResponse", EntityDynamicState)


class ImageResponse(ResponseModel):
    """Response model for an image view row."""

    id: str
    record_id: str
    logical_name: str = ""
    created_at: str = ""
    updated_at: str = ""
    width: int = 0
    height: int = 0
    format: str = ""
    src: str


class CalibratedImageResponse(ImageResponse):
    """Response model for a calibrated image view row.

    Extends ``ImageResponse`` with optional camera intrinsics, extrinsics and
    ego-to-world pose.  Fields are ``None`` when the underlying row comes from
    the plain ``images`` table so that callers always receive this type.
    """

    f: tuple[float, float] | None = None
    c: tuple[float, float] | None = None
    distortion: list[float] | None = None
    extrinsic_matrix: list[float] | None = None
    ego_to_world: list[float] | None = None


class TextResponse(ResponseModel):
    """Response model for a text view row."""

    id: str
    record_id: str
    logical_name: str = ""
    created_at: str = ""
    updated_at: str = ""
    content: str = ""
    uri: str = ""


class SFrameResponse(ResponseModel):
    """Response model for a sequence frame view row."""

    id: str
    record_id: str
    logical_name: str = ""
    created_at: str = ""
    updated_at: str = ""
    width: int = 0
    height: int = 0
    format: str = ""
    timestamp: float = 0
    frame_index: int = 0
    src: str


class VideoItemResponse(ResponseModel):
    """Response model for a video in the list of the videos of a dataset: all but the times of its images.

    Beside these fields, it carries those that the dataset adds to its videos.
    """

    id: str
    record_id: str
    logical_name: str = ""
    created_at: str = ""
    updated_at: str = ""
    src: str
    format: str = ""
    codec: str | None = None
    width: int = 0
    height: int = 0
    fps: float = 0
    num_frames: int = 0
    duration: float = 0
    clock_domain: str
    from_timestamp_ns: int
    to_timestamp_ns: int | None = None


class VideoResponse(VideoItemResponse):
    """Response model for a video. In the file of `src`, the image `n` is at `from_timestamp_ns` + `timestamps_ns[n]`
    or, when that is null, at `from_timestamp_ns` + round(`n` * 1,000,000,000 / `fps`).
    """

    timestamps_ns: list[int] | None = None


class PointCloudResponse(ResponseModel):
    """Response model for a point-cloud view row.

    Carries the sensor pose when the row comes from the ``CalibratedPointCloud``
    table, mirroring what ``CalibratedImageResponse`` does for cameras. Fields
    are ``None`` for a plain ``PointCloud`` row so callers always receive this
    type.

    ``extrinsic_matrix`` is the **world-to-sensor** transform (the builder
    stores ``R = Rᵀ_sensor2world`` and ``t = -R·C``), so applying it to a stored
    point yields that point in the sensor frame — which is what makes its norm
    the range from the lidar.
    """

    id: str
    record_id: str
    logical_name: str = ""
    created_at: str = ""
    updated_at: str = ""
    src: str
    extrinsic_matrix: list[float] | None = None
    ego_to_world: list[float] | None = None


TrackletCreate = _create_transport_model(
    "TrackletCreate",
    Tracklet,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
TrackletUpdate = _create_transport_model(
    "TrackletUpdate",
    Tracklet,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
TrackletResponse = _create_transport_model("TrackletResponse", Tracklet)

BBoxCreate = _create_transport_model(
    "BBoxCreate",
    BBox,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
BBoxUpdate = _create_transport_model(
    "BBoxUpdate",
    BBox,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
BBoxResponse = _create_transport_model("BBoxResponse", BBox)

BBox3DCreate = _create_transport_model(
    "BBox3DCreate",
    BBox3D,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
BBox3DUpdate = _create_transport_model(
    "BBox3DUpdate",
    BBox3D,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
BBox3DResponse = _create_transport_model("BBox3DResponse", BBox3D)

MaskCreate = _create_transport_model(
    "MaskCreate",
    CompressedRLE,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
MaskUpdate = _create_transport_model(
    "MaskUpdate",
    CompressedRLE,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
MaskResponse = _create_transport_model("MaskResponse", CompressedRLE)

MultiPathCreate = _create_transport_model(
    "MultiPathCreate",
    MultiPath,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
MultiPathUpdate = _create_transport_model(
    "MultiPathUpdate",
    MultiPath,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
MultiPathResponse = _create_transport_model("MultiPathResponse", MultiPath)

KeyPointsCreate = _create_transport_model(
    "KeyPointsCreate",
    KeyPoints,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
KeyPointsUpdate = _create_transport_model(
    "KeyPointsUpdate",
    KeyPoints,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
KeyPointsResponse = _create_transport_model("KeyPointsResponse", KeyPoints)

ClassificationCreate = _create_transport_model(
    "ClassificationCreate",
    Classification,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
ClassificationUpdate = _create_transport_model(
    "ClassificationUpdate",
    Classification,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
ClassificationResponse = _create_transport_model("ClassificationResponse", Classification)

RelationCreate = _create_transport_model(
    "RelationCreate",
    Relation,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
RelationUpdate = _create_transport_model(
    "RelationUpdate",
    Relation,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
RelationResponse = _create_transport_model("RelationResponse", Relation)


TextSpanCreate = _create_transport_model(
    "TextSpanCreate",
    TextSpan,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
TextSpanUpdate = _create_transport_model(
    "TextSpanUpdate",
    TextSpan,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
TextSpanResponse = _create_transport_model("TextSpanResponse", TextSpan)

MessageCreate = _create_transport_model(
    "MessageCreate",
    Message,
    exclude_fields={"created_at", "updated_at"},
    required_fields={"id"},
)
MessageUpdate = _create_transport_model(
    "MessageUpdate",
    Message,
    exclude_fields={"id", "created_at", "updated_at"},
    optional=True,
)
MessageResponse = _create_transport_model("MessageResponse", Message)


class ConversationResponse(BaseModel):
    """Read-only conversation aggregate returned by the API."""

    conversation_id: str
    messages: list[MessageResponse]  # type: ignore[valid-type]


EmbeddingCreate = _create_transport_model(
    "EmbeddingCreate",
    Embedding,
    exclude_fields={"created_at", "updated_at", "vector"},
    required_fields={"id"},
)
EmbeddingResponse = _create_transport_model("EmbeddingResponse", Embedding, exclude_fields={"vector"})

TimeSeriesResponse = _create_transport_model("TimeSeriesResponse", TimeSeries)


class DatasetCreate(BaseModel):
    """The empty dataset that a person asks for (API-96)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        description="What people call it, exact: 1 to 128 characters with no control character, unique in the library."
    )
    holds: Literal["images"] = Field(description="What it is for. A dataset of episodes cannot be made yet.")
    description: str = ""
    attributes: list[EntityAttribute] = Field(
        default_factory=list, description="What its objects say of themselves. Each may be null."
    )


class DatasetInfoResponse(DatasetInfo):
    """What the library shows of a dataset: its description, with what the catalogue keeps beside it.

    The statistics are left out: their tables are no table a client reads rows of, and what the
    dataset computed is answered apart (`GET /datasets/{id}/statistics`, backend-processing §22.3).
    """

    num_records: int
    preview: str = Field(default="", description="The mosaic of its images, a `data:` URL. Empty without one.")
    bookmarks: list[str] = Field(default_factory=list)
    collection: None = Field(default=None, description="No dataset takes episodes yet: always null.")
    record_statistics: type[RecordStatistics] | None = Field(default=None, exclude=True)
    entity_statistics: type[EntityStatistics] | None = Field(default=None, exclude=True)
    statistics: list[ComputedStatistic] = Field(default_factory=list, exclude=True)

    @field_serializer(
        "record",
        "entity",
        "entity_dynamic_state",
        "bbox",
        "bbox3d",
        "mask",
        "multi_path",
        "keypoint",
        "classification",
        "relation",
        "tracklet",
        "message",
        "text_span",
        "timeseries",
        when_used="json",
    )
    def serialize_schema_slot(self, schema_cls: type[LanceModel] | None) -> dict[str, Any] | None:
        """Serialize schema slots to JSON-friendly payloads."""
        return _serialize_table_schema(schema_cls) if schema_cls is not None else None

    @field_serializer("views", when_used="json")
    def serialize_views(self, views: dict[str, type[LanceModel]]) -> dict[str, dict[str, Any]]:
        """Serialize logical views to JSON-friendly payloads."""
        return {logical_name: _serialize_table_schema(schema_cls) for logical_name, schema_cls in views.items()}

    @classmethod
    def from_catalogue(cls, listed: ListedDataset) -> "DatasetInfoResponse":
        """Build a response from what the catalogue says of a dataset, which is not opened."""
        preview = ""
        if listed.preview is not None:
            preview = f"data:image/jpeg;base64,{base64.b64encode(listed.preview).decode('ascii')}"
        return cls(
            num_records=listed.num_records,
            preview=preview,
            bookmarks=listed.bookmarks,
            **listed.info.model_dump(exclude={"tables"}),
        )


class DatasetResponse(BaseModel):
    """Full dataset metadata returned by dataset endpoints."""

    id: str
    tables: dict[str, Any]
    feature_values: DatasetFeaturesValues
    info: DatasetInfoResponse

    @classmethod
    def from_dataset(cls, dataset: Dataset, listed: ListedDataset) -> "DatasetResponse":
        """Build a full dataset response from a Dataset instance, its statistics and embeddings tables left out.

        A search reads a model's embeddings, through its space, and no client reads the rows of
        their tables; nor does a client tell such a table, which bears no schema of its own, from a view's.
        Nor does a client read rows of statistics, which are columns of the records.
        """
        embeddings = {space["table"] for space in dataset.record_embedding_spaces()}
        tables = {
            name: schema.__name__
            for name, schema in dataset.info.tables.items()
            if name not in embeddings and not is_statistics(schema)
        }
        return cls(
            id=dataset.info.id,
            tables=tables,
            feature_values=dataset.features_values,
            info=DatasetInfoResponse.from_catalogue(listed),
        )


__all__ = [
    "BBoxCreate",
    "BBoxResponse",
    "BBoxUpdate",
    "BBox3DCreate",
    "BBox3DResponse",
    "BBox3DUpdate",
    "ClassificationCreate",
    "ClassificationResponse",
    "ClassificationUpdate",
    "ConditionalDeleteResponse",
    "DatasetCreate",
    "DatasetInfoResponse",
    "DatasetResponse",
    "EmbeddingCreate",
    "EmbeddingResponse",
    "EntityCreate",
    "EntityDynamicStateCreate",
    "EntityDynamicStateResponse",
    "EntityDynamicStateUpdate",
    "EntityResponse",
    "EntityUpdate",
    "RecordCreate",
    "RecordResponse",
    "RecordUpdate",
    "KeyPointsCreate",
    "KeyPointsResponse",
    "KeyPointsUpdate",
    "MaskCreate",
    "MaskResponse",
    "MaskUpdate",
    "MultiPathCreate",
    "MultiPathResponse",
    "MultiPathUpdate",
    "ConversationResponse",
    "MessageCreate",
    "MessageResponse",
    "MessageUpdate",
    "PaginatedResponse",
    "CalibratedImageResponse",
    "RelationCreate",
    "RelationResponse",
    "RelationUpdate",
    "ImageResponse",
    "PointCloudResponse",
    "SFrameResponse",
    "TextResponse",
    "TextSpanCreate",
    "TextSpanResponse",
    "TextSpanUpdate",
    "TrackletCreate",
    "TrackletResponse",
    "TrackletUpdate",
    "TransportModel",
    "VideoItemResponse",
    "VideoResponse",
    "merge_update_payload",
    "serialize_row",
]
