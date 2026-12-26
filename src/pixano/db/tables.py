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
    MetaData,
    TypeDecorator,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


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

    Attributes:
        dataset_id: The dataset.
        created_at: When it was created.
        rel_path: Its folder, from that of the library. Made from the ID, never from the name, and never
            changed (DATA-67).
        spec_version: The version of its layout (DATA-51).
        num_records: How many records it holds.
        description: What its `info.json` says, which still describes it: the list of the library is answered
            from here, and opens no dataset. The rows of DATA-33 replace both.
        preview: The mosaic that the library shows, a JPEG. None when it has no image to show.
        preview_images: The images that the mosaic shows (`pixano.datasets.contents.ShownImage`): a write
            that changes one of them makes the mosaic again (DATA-72).
    """

    __tablename__ = "dataset_incarnations"
    __table_args__ = (UniqueConstraint("dataset_id"),)

    dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, primary_key=True)
    rel_path: Mapped[str] = mapped_column(unique=True)
    spec_version: Mapped[int]
    num_records: Mapped[int]
    description: Mapped[dict[str, Any]] = mapped_column(JSON)
    preview: Mapped[bytes | None]
    preview_images: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list)
