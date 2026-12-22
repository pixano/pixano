# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The tables of the production database, as the last migration leaves them.

A change here comes with a migration (`migrations/versions/`): nothing creates a table from these
classes. A test holds the two together.
"""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, MetaData, func
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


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
