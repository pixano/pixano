# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The record that the default library was set up."""

import sqlalchemy as sa
from alembic import op


revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create the table, with its row where the deployment was in use before this database had a schema."""
    library = op.create_table(
        "default_library",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("set_up_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("id = 1", name=op.f("ck_default_library_one_row")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_default_library")),
    )
    # A PostgreSQL database where a worker installed its queue served a library already: if its folder
    # is missing, it was lost, and must not be made again.
    connection = op.get_bind()
    if connection.dialect.name == "postgresql" and sa.inspect(connection).has_schema("pixano_jobs"):
        op.bulk_insert(library, [{"id": 1}])
