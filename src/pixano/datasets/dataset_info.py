# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, overload

import PIL.Image
from lancedb.pydantic import LanceModel
from pydantic import BaseModel, Field, PrivateAttr, ValidationError, field_serializer, field_validator, model_validator
from typing_extensions import Self

# ---------------------------------------------------------------------------
# Schema serialization helpers (moved from dataset_schema.py)
# ---------------------------------------------------------------------------
from pixano.datasets.dataset_schema import (
    _deserialize_table_schema,
    _serialize_table_schema,
)
from pixano.datasets.pixel_values import PixelValueSpec
from pixano.datasets.workspaces import WorkspaceType
from pixano.features.utils.image import get_image_thumbnail, image_to_base64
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
from pixano.statistics.computed import ComputedStatistic


BOOKMARK_TYPES: tuple[str, ...] = ("TODO", "NEW", "FAVORITE")

logger = logging.getLogger(__name__)

# The computed statistics already logged as unreadable, by `info.json` and entry.
_UNREADABLE_STATISTICS_LOGGED: set[tuple[str, str]] = set()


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
        preview: Path to a preview thumbnail.
        creation_date: ISO creation date string. Auto-populated if empty.
        bookmarks: List of bookmark labels (e.g. TODO, NEW, FAVORITE).
        workspace: Workspace type.
        storage_mode: How media data is stored.
        spec_version: Version of the on-disk dataset layout this dataset conforms to
            (datasets written before the field existed load as version 1). A dataset of another
            version than this release's is not opened (`Dataset.check_spec_version`, DATA-65).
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
        record_statistics: Schema of the records' statistics table, once a statistic per record
            was computed.
        entity_statistics: Schema of the objects' statistics table, once a statistic per object
            was computed.
        statistics: The statistics the dataset holds the values of, with the job that computed
            them last (backend-processing §22).
        views: Mapping of logical view names to view schema classes.
        pixel_values: The pixel values that a logical view of images or frames declares, by the
            view's logical name (DATA-62). `info.json` keeps them with their view, as
            `views.<name>.pixel_values`.
    """

    id: str = ""
    name: str = ""
    description: str = ""
    size: str = "Unknown"
    preview: str = ""
    creation_date: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    bookmarks: list[str] = Field(default_factory=list)
    workspace: WorkspaceType = WorkspaceType.UNDEFINED
    storage_mode: Literal["filesystem", "embedded", "mixed"] = "filesystem"
    spec_version: int = 5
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
    # The pixel values in info.json that this release cannot read, as they are written there:
    # `to_json` writes them back, so that no rewrite of the file changes them (DATA-62).
    _unread_pixel_values: dict[str, Any] = PrivateAttr(default_factory=dict)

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
        """Dump the computed statistics as JSON values: `info.json` holds their dates as text."""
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

    def to_json(self, json_fp: Path) -> None:
        """Writes the DatasetInfo object to a JSON file.

        The write is atomic: the payload goes to a temporary file in the same
        directory and is then renamed over the target, so a reader never sees a
        half-written file.

        This matters because `BaseService.resolve_table` creates a missing table
        on the fly — including while serving a read — and persists the new slot
        here. A client that lists several absent annotation resources at once
        therefore triggers concurrent writes to this one file. Writing in place
        (`Path.write_text` truncates, then writes) let two of them interleave at
        the byte level and leave a document that is neither version: a shorter
        one followed by the tail of a longer one, which no longer parses. Same
        technique as `Dataset._patch_info_json`.

        The rename removes torn files, not lost updates: concurrent writers
        still race and the last rename wins. That is tolerable here because they
        share the in-memory `DatasetInfo`, so the winner already carries the
        slots the others set.

        Args:
            json_fp: The path to the file where the DatasetInfo object
                will be written.
        """
        model_dumped = self.model_dump(exclude={"tables", *supported_dataset_info_slots(), "views", "pixel_values"})
        for slot_name in supported_dataset_info_slots():
            schema_cls = getattr(self, slot_name)
            model_dumped[slot_name] = _serialize_table_schema(schema_cls) if schema_cls is not None else None
        model_dumped["views"] = {}
        for logical_name, schema_cls in self.views.items():
            view_payload = _serialize_table_schema(schema_cls)
            # Kept with the view, on every write of the file (DATA-62).
            if logical_name in self.pixel_values:
                view_payload["pixel_values"] = self.pixel_values[logical_name].to_json()
            elif logical_name in self._unread_pixel_values:
                view_payload["pixel_values"] = self._unread_pixel_values[logical_name]
            model_dumped["views"][logical_name] = view_payload

        # A unique temporary name per writer: sharing one `.tmp` would just move
        # the race one file along. Same directory, so the rename stays within a
        # single filesystem and keeps its atomicity.
        fd, tmp_name = tempfile.mkstemp(dir=json_fp.parent, prefix=f"{json_fp.name}.", suffix=".tmp")
        tmp_fp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as tmp_file:
                tmp_file.write(json.dumps(model_dumped, indent=4))
            tmp_fp.replace(json_fp)
        except BaseException:
            tmp_fp.unlink(missing_ok=True)
            raise

    @staticmethod
    def _read_document(json_fp: Path) -> dict[str, Any]:
        """Read an `info.json` as the JSON object that it holds, without reading the description in it.

        Raises:
            ValueError: If the file holds no JSON object.
        """
        document = json.loads(json_fp.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise ValueError(f"{json_fp} holds no JSON object")
        return document

    @staticmethod
    def read_spec_version(json_fp: Path) -> int:
        """Read the layout version from an `info.json`, and nothing else of it.

        A layout of another version may hold what this release cannot read: its version is read
        first, to say which it is (DATA-65).

        Args:
            json_fp: JSON file path.

        Returns:
            The version, 1 for a dataset written before the field existed.

        Raises:
            ValueError: If the file holds no JSON object.
        """
        return DatasetInfo._read_document(json_fp).get("spec_version", 1)

    @staticmethod
    def read_id(json_fp: Path) -> str:
        """Read the dataset's ID from an `info.json`, and nothing else of it.

        A dataset is found by its ID before its description is read: a layout of another version
        may hold what this release cannot read, and is refused for its version (DATA-65).

        Args:
            json_fp: JSON file path.

        Returns:
            The ID, empty when the file holds none, as `from_json` reads it.

        Raises:
            ValueError: If the file holds no JSON object.
        """
        return DatasetInfo._read_document(json_fp).get("id", "")

    @staticmethod
    def from_json(
        json_fp: Path,
    ) -> "DatasetInfo":
        """Read DatasetInfo from JSON file.

        Args:
            json_fp: JSON file path.

        Returns:
            the dataset info object.
        """
        info_json = json.loads(json_fp.read_text(encoding="utf-8"))

        info_json["workspace"] = (
            WorkspaceType(info_json["workspace"]) if "workspace" in info_json else WorkspaceType.UNDEFINED
        )
        # Datasets written before spec_version existed are layout version 1.
        info_json.setdefault("spec_version", 1)
        # Datasets written before creation_date existed load a STABLE empty value —
        # never a fabricated load-time date (the fix-creation-dates CLI backfills it).
        info_json.setdefault("creation_date", "")

        for slot_name in supported_dataset_info_slots():
            schema_payload = info_json.get(slot_name)
            if schema_payload is not None:
                info_json[slot_name] = _deserialize_table_schema(schema_payload)
        views_json = info_json.get("views", {})
        deserialized_views: dict[str, type[LanceModel]] = {}
        pixel_values: dict[str, PixelValueSpec] = {}
        unread_pixel_values: dict[str, Any] = {}
        for logical_name, schema_payload in views_json.items():
            try:
                view_payload = dict(schema_payload)
                declared = view_payload.pop("pixel_values", None)
                deserialized_views[logical_name] = _deserialize_table_schema(view_payload)
            except Exception as e:
                # Drop views whose schema cannot be deserialized (e.g. it references a base schema
                # not registered in this build) so the rest of the dataset stays usable instead of
                # making every endpoint that loads this dataset fail.
                logger.warning("Dropping view '%s' from %s with unsupported schema: %s", logical_name, json_fp, e)
                continue
            if declared is None:
                continue
            view_cls = deserialized_views[logical_name]
            try:
                if not (is_image(view_cls) or is_sequence_frame(view_cls)):
                    raise ValueError("the view holds neither images nor frames")
                pixel_values[logical_name] = PixelValueSpec.model_validate(declared)
            except (ValidationError, ValueError) as e:
                # As for a view that no longer reads, the rest of the dataset stays usable: the view
                # reads as declaring none, and info.json keeps them as they are.
                logger.warning(
                    "Leaving out the pixel values of view '%s' from %s, which do not read: %s",
                    logical_name,
                    json_fp,
                    e,
                )
                unread_pixel_values[logical_name] = declared
        info_json["views"] = deserialized_views
        info_json["pixel_values"] = pixel_values

        # Drop the computed statistics that no longer read — composed under a rule changed since —
        # rather than every endpoint that loads the dataset failing: their columns keep their
        # values, and the dataset does not list them until they are computed again.
        readable_statistics = []
        for computed in info_json.get("statistics") or []:
            try:
                readable_statistics.append(ComputedStatistic.model_validate(computed))
            except (ValidationError, TypeError, ValueError) as e:
                # Logged once per entry: a dataset is read again at every write and every listing.
                unreadable = (str(json_fp), json.dumps(computed, sort_keys=True, default=str))
                if unreadable not in _UNREADABLE_STATISTICS_LOGGED:
                    _UNREADABLE_STATISTICS_LOGGED.add(unreadable)
                    logger.warning("Leaving out a computed statistic of %s that no longer reads: %s", json_fp, e)
        info_json["statistics"] = readable_statistics

        info = DatasetInfo.model_validate(info_json)
        info._unread_pixel_values = unread_pixel_values
        return info

    # ------------------------------------------------------------------
    # Directory / ID loading helpers
    # ------------------------------------------------------------------

    @overload
    @staticmethod
    def load_directory(
        directory: Path,
        return_path: Literal[False] = False,
    ) -> list["DatasetInfo"]: ...
    @overload
    @staticmethod
    def load_directory(
        directory: Path,
        return_path: Literal[True],
    ) -> list[tuple["DatasetInfo", Path]]: ...
    @staticmethod
    def load_directory(
        directory: Path,
        return_path: bool = False,
    ) -> list[tuple["DatasetInfo", Path]] | list["DatasetInfo"]:
        """Load list of DatasetInfo from directory.

        Args:
            directory: Directory to load.
            return_path: Return the paths of the datasets.

        Returns:
            The list of DatasetInfo and the paths of the datasets.
        """
        from pixano.datasets.dataset import Dataset
        from pixano.datasets.utils.errors import DatasetSpecVersionError

        library: list[DatasetInfo] | list[tuple[DatasetInfo, Path]] = []

        # Browse directory (dot-directories such as engine staging/trash are not datasets)
        for json_fp in sorted(directory.glob("*/info.json")):
            if json_fp.parent.name.startswith("."):
                continue
            try:
                # Before its description, which this release may not read: a dataset of another layout
                # version is left out, and the log says what to do with it (DATA-65).
                Dataset.check_spec_version(json_fp.parent)
            except DatasetSpecVersionError as error:
                logger.warning("Leaving out %s from the list of datasets: %s", json_fp.parent, error)
                continue
            except (OSError, ValueError):
                pass  # an info.json that does not read is told below
            try:
                info: DatasetInfo = DatasetInfo.from_json(json_fp)
            except Exception as e:
                # Skip datasets whose stored schema cannot be deserialized (e.g. it references a
                # base schema not registered in this build) so one bad dataset does not break the
                # whole library listing.
                logger.warning("Failed to load dataset info from %s, skipping: %s", json_fp, e)
                continue
            try:
                preview_path = json_fp.parent.resolve() / "previews/dataset_preview.jpg"
                if not preview_path.exists():
                    dataset = Dataset(json_fp.parent)
                    info.preview = dataset.generate_preview()
                else:
                    thumb = get_image_thumbnail(PIL.Image.open(preview_path), (350, 150))
                    info.preview = image_to_base64(thumb, "JPEG")
            except Exception:  # TODO: specify exception URL and Value
                info.preview = ""
            if return_path:
                library.append((info, json_fp.parent))  #  type: ignore[arg-type]
            else:
                library.append(info)

        if library == []:
            raise FileNotFoundError(f"No dataset found in {directory}.")

        return library

    @overload
    @staticmethod
    def load_id(
        id: str,
        directory: Path,
        return_path: Literal[False] = False,
    ) -> "DatasetInfo": ...
    @overload
    @staticmethod
    def load_id(
        id: str,
        directory: Path,
        return_path: Literal[True] = True,
    ) -> tuple["DatasetInfo", Path]: ...
    @staticmethod
    def load_id(
        id: str,
        directory: Path,
        return_path: bool = False,
    ) -> tuple["DatasetInfo", Path] | "DatasetInfo":
        """Load a specific DatasetInfo from directory.

        Args:
            id: The ID of the dataset to load.
            directory: Directory to load.
            return_path: Return the path of the dataset.

        Returns:
            The DatasetInfo.

        Raises:
            FileNotFoundError: If no dataset of the directory has this ID.
            DatasetSpecVersionError: If the dataset of this ID is of another layout version than this release's.
        """
        from pixano.datasets.dataset import Dataset

        for json_fp in directory.glob("*/info.json"):
            if json_fp.parent.name.startswith("."):
                continue
            # Found by its ID alone, then refused for its version before its description is read, which
            # this release may not read (DATA-65).
            if DatasetInfo.read_id(json_fp) != id:
                continue
            Dataset.check_spec_version(json_fp.parent)
            info = DatasetInfo.from_json(json_fp)
            try:
                preview_path = json_fp.parent / "previews/dataset_preview.jpg"
                if not preview_path.exists():
                    dataset = Dataset(json_fp.parent)
                    info.preview = dataset.generate_preview()
                else:
                    thumb = get_image_thumbnail(PIL.Image.open(preview_path), (350, 150))
                    info.preview = image_to_base64(thumb, "JPEG")
            except Exception:
                info.preview = ""
            return (info, json_fp.parent) if return_path else info
        raise FileNotFoundError(f"No dataset found with ID {id}")
