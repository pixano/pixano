# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The tables of the production database, as the last migration leaves them.

A change here comes with a migration (`migrations/versions/`): nothing creates a table from these
classes. A test holds the two together.
"""

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    CheckConstraint,
    DateTime,
    Dialect,
    ForeignKey,
    ForeignKeyConstraint,
    MetaData,
    TypeDecorator,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, declared_attr, mapped_column


class UtcDateTime(TypeDecorator[datetime]):
    """A moment, to the microsecond, that reads the same on both engines: SQLite keeps no time zone."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        """Write it in UTC. A date without a time zone names no moment."""
        if value is not None and value.tzinfo is None:
            raise ValueError(f"a date of the catalogue needs a time zone: {value.isoformat()}")
        return None if value is None else value.astimezone(timezone.utc)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        """Read it in UTC, which SQLite does not say."""
        if value is None:
            return None
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class Base(DeclarativeBase):
    """The base of every table.

    Each constraint has a name that follows from its table: SQLite gives none of its own, and a
    migration can only change a constraint that it can name.
    """

    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class DefaultLibrary(Base):
    """The record that the default library, `<data_dir>/library`, was set up (ARCH-63).

    One row at most. While there is none, the library's folder is created when it is missing. Once it
    is there, a folder that is missing is storage that was lost.
    """

    __tablename__ = "default_library"
    __table_args__ = (CheckConstraint("id = 1", name="one_row"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    set_up_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class DatasetRow(Base):
    """A dataset of the library (DATA-32). A folder that no row names is no dataset.

    Attributes:
        id: What everything names the dataset by. Pixano chooses it, and it never changes (DATA-67).
        name: What people call it: a label, unique in the library as exact text.
        bookmarks: Those that people put on it, in the order they came. Outside the description: no
            lock of the dataset is needed to change them (DATA-33).
    """

    __tablename__ = "datasets"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    bookmarks: Mapped[list[str]] = mapped_column(JSON, default=list)


class IncarnationRow(Base):
    """A dataset between its creation and its replacement or its deletion, told apart by when it was created.

    One for each dataset so far: an `overwrite` import still makes a dataset with an ID of its own, which
    takes the name. Once it keeps the ID (DATA-70), a dataset has several, one of them current.

    Its description (DATA-33) is what follows `preview_images` here, and the rows of the tables below, all
    but `ImportRow`.

    Attributes:
        dataset_id: The dataset.
        created_at: When it was created.
        rel_path: Its folder, from that of the library. Made from the ID, never from the name, and never
            changed (DATA-67).
        spec_version: The version of its layout (DATA-51). Of a version that this release does not open, the
            description is not read (DATA-65).
        num_records: How many records it holds.
        preview: The mosaic that the library shows, a JPEG. None when it has no image to show.
        preview_images: The images that the mosaic shows (`pixano.datasets.contents.ShownImage`): a write
            that changes one of them makes the mosaic again (DATA-72).
        revision: How many times the description changed. Each change adds one, in its transaction: who keeps
            a dataset open compares it to know that another process changed it (API-2, JOB-93).
        content_revision: How many writes changed a table of the dataset, whatever they changed in it. Each one
            adds one as it ends: who keeps a dataset open compares it to know that another process wrote (ARCH-20).
            Apart from `revision`: a row that a person saves changes nothing of the description.
        description: The text that says what the dataset is.
        size: Its size, as text.
        workspace: The workspace that opens it (`WorkspaceType`).
        storage_mode: Where the bytes of its media are.
        default_space_id: The embedding space that a search uses when it names none. None without a space.
    """

    __tablename__ = "dataset_incarnations"
    __table_args__ = (UniqueConstraint("dataset_id"),)

    dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, primary_key=True)
    rel_path: Mapped[str] = mapped_column(unique=True)
    spec_version: Mapped[int]
    num_records: Mapped[int]
    preview: Mapped[bytes | None]
    preview_images: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list)
    revision: Mapped[int] = mapped_column(server_default="0")
    content_revision: Mapped[int] = mapped_column(server_default="0")
    description: Mapped[str] = mapped_column(server_default="")
    size: Mapped[str] = mapped_column(server_default="")
    workspace: Mapped[str] = mapped_column(server_default="")
    storage_mode: Mapped[str] = mapped_column(server_default="")
    default_space_id: Mapped[str | None]


class _OfIncarnation:
    """A table whose rows belong to an incarnation of a dataset, and leave with it."""

    @declared_attr.directive
    def __table_args__(cls) -> tuple[Any, ...]:  # noqa: N805
        return (
            ForeignKeyConstraint(
                ["dataset_id", "created_at"],
                ["dataset_incarnations.dataset_id", "dataset_incarnations.created_at"],
                ondelete="CASCADE",
            ),
        )

    dataset_id: Mapped[str] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, primary_key=True)


class LanceTableRow(_OfIncarnation, Base):
    """A Lance table of a dataset, but for those of its embedding spaces (DATA-9).

    Attributes:
        name: The table.
        slot: What it holds, as `DatasetInfo` names it. None for a table of views.
        schema: Its columns: the base schema, and the fields that the dataset adds to it.
    """

    __tablename__ = "dataset_tables"

    name: Mapped[str] = mapped_column(primary_key=True)
    slot: Mapped[str | None]
    schema: Mapped[dict[str, Any]] = mapped_column(JSON)


class ViewRow(_OfIncarnation, Base):
    """A logical view of a dataset. Several can be in one table.

    Attributes:
        name: What the rows of the view name it.
        position: Its place among the views.
        table_name: The table that holds it.
        pixel_values: What the view declares of the numbers of its value images (DATA-62), every field
            included, as JSON writes them: a whole number beyond ±(2⁵³ − 1) is the string of its digits
            (DATA-66). None for a view that declares none. Written with the row, by the import that makes
            the dataset: a change of the description that writes the row again keeps them.
    """

    __tablename__ = "dataset_views"

    name: Mapped[str] = mapped_column(primary_key=True)
    position: Mapped[int]
    table_name: Mapped[str]
    pixel_values: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))


class EmbeddingSpaceRow(_OfIncarnation, Base):
    """The embeddings of one model, at one checkpoint, in a dataset (DATA-43): see `EmbeddingSpace`.

    Attributes:
        id: The space.
        position: Its place among the spaces.
        table_name: The Lance table of its vectors.
        model_id: The model.
        checkpoint: Its weights. Empty when nobody told them.
        dim: The dimension of the vectors.
        metric: The distance that a search ranks them by.
        source_view: The views that they were computed from.
        index_type: The vector index of the table.
    """

    __tablename__ = "dataset_embedding_spaces"

    id: Mapped[str] = mapped_column(primary_key=True)
    position: Mapped[int]
    table_name: Mapped[str]
    model_id: Mapped[str]
    checkpoint: Mapped[str]
    dim: Mapped[int]
    metric: Mapped[str]
    source_view: Mapped[str]
    index_type: Mapped[str]


class StatisticRow(_OfIncarnation, Base):
    """A statistic whose values a dataset holds (DATA-45).

    Attributes:
        level: What it measures: a record, or an object.
        name: Its column in the table of its level.
        position: Its place among the statistics.
        computed: Its definition, and the job that computed it last (`ComputedStatistic`).
    """

    __tablename__ = "dataset_statistics"

    level: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(primary_key=True)
    position: Mapped[int]
    computed: Mapped[dict[str, Any]] = mapped_column(JSON)


class ConstraintRow(_OfIncarnation, Base):
    """The values that a field of a table allows (`pixano.datasets.dataset_features_values.Constraint`).

    Attributes:
        table_name: The table.
        field: The field.
        position: Its place among those of the table.
        restricted: Whether the field takes no other value.
        allowed: The values.
    """

    __tablename__ = "dataset_constraints"

    table_name: Mapped[str] = mapped_column(primary_key=True)
    field: Mapped[str] = mapped_column(primary_key=True)
    position: Mapped[int]
    restricted: Mapped[bool]
    allowed: Mapped[list[Any]] = mapped_column(JSON)


class ImportRow(_OfIncarnation, Base):
    """An import that wrote into a dataset (IO-54, IO-60): see `pixano.datasets.import_record.ImportRecord`."""

    __tablename__ = "dataset_imports"

    job_id: Mapped[str] = mapped_column(primary_key=True)
    format: Mapped[str]
    importer_version: Mapped[str]
    spec_fingerprint: Mapped[str]
    plan_fingerprint: Mapped[str]
    named_namespace: Mapped[str]
    id_namespace: Mapped[str]
    table_counts: Mapped[dict[str, int] | None] = mapped_column(JSON(none_as_null=True))
    versions_before: Mapped[dict[str, int] | None] = mapped_column(JSON(none_as_null=True))
    versions_after: Mapped[dict[str, int] | None] = mapped_column(JSON(none_as_null=True))
    revision_after: Mapped[int | None]
    resumed: Mapped[bool]
