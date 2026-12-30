# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The description of each dataset, as rows.

They take the place of the copy of its `info.json`. A dataset that is there already gets none: its layout is of
an older version, which this release refuses, and an import replaces it (DATA-65).
"""

import sqlalchemy as sa
from alembic import op


revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _create_table_of_incarnations(name: str, *columns: sa.Column, key: tuple[str, ...]) -> None:
    """Create a table whose rows belong to an incarnation of a dataset, and leave with it."""
    op.create_table(
        name,
        sa.Column("dataset_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        *columns,
        sa.ForeignKeyConstraint(
            ["dataset_id", "created_at"],
            ["dataset_incarnations.dataset_id", "dataset_incarnations.created_at"],
            name=op.f(f"fk_{name}_dataset_id_dataset_incarnations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("dataset_id", "created_at", *key, name=op.f(f"pk_{name}")),
    )


def upgrade() -> None:
    """Replace the copy of `info.json`, and create the tables."""
    with op.batch_alter_table("dataset_incarnations") as incarnations:
        incarnations.drop_column("description")
    with op.batch_alter_table("dataset_incarnations") as incarnations:
        incarnations.add_column(sa.Column("revision", sa.Integer(), server_default="0", nullable=False))
        incarnations.add_column(sa.Column("content_revision", sa.Integer(), server_default="0", nullable=False))
        incarnations.add_column(sa.Column("description", sa.String(), server_default="", nullable=False))
        incarnations.add_column(sa.Column("size", sa.String(), server_default="", nullable=False))
        incarnations.add_column(sa.Column("workspace", sa.String(), server_default="", nullable=False))
        incarnations.add_column(sa.Column("storage_mode", sa.String(), server_default="", nullable=False))
        incarnations.add_column(sa.Column("default_space_id", sa.String(), nullable=True))
    _create_table_of_incarnations(
        "dataset_tables",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("slot", sa.String(), nullable=True),
        sa.Column("schema", sa.JSON(), nullable=False),
        key=("name",),
    )
    _create_table_of_incarnations(
        "dataset_views",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("table_name", sa.String(), nullable=False),
        key=("name",),
    )
    _create_table_of_incarnations(
        "dataset_embedding_spaces",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("table_name", sa.String(), nullable=False),
        sa.Column("model_id", sa.String(), nullable=False),
        sa.Column("checkpoint", sa.String(), nullable=False),
        sa.Column("dim", sa.Integer(), nullable=False),
        sa.Column("metric", sa.String(), nullable=False),
        sa.Column("source_view", sa.String(), nullable=False),
        sa.Column("index_type", sa.String(), nullable=False),
        key=("id",),
    )
    _create_table_of_incarnations(
        "dataset_statistics",
        sa.Column("level", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("computed", sa.JSON(), nullable=False),
        key=("level", "name"),
    )
    _create_table_of_incarnations(
        "dataset_constraints",
        sa.Column("table_name", sa.String(), nullable=False),
        sa.Column("field", sa.String(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("restricted", sa.Boolean(), nullable=False),
        sa.Column("allowed", sa.JSON(), nullable=False),
        key=("table_name", "field"),
    )
    _create_table_of_incarnations(
        "dataset_imports",
        sa.Column("job_id", sa.String(), nullable=False),
        sa.Column("format", sa.String(), nullable=False),
        sa.Column("importer_version", sa.String(), nullable=False),
        sa.Column("spec_fingerprint", sa.String(), nullable=False),
        sa.Column("plan_fingerprint", sa.String(), nullable=False),
        sa.Column("named_namespace", sa.String(), nullable=False),
        sa.Column("id_namespace", sa.String(), nullable=False),
        sa.Column("table_counts", sa.JSON(), nullable=True),
        sa.Column("versions_before", sa.JSON(), nullable=True),
        sa.Column("versions_after", sa.JSON(), nullable=True),
        sa.Column("revision_after", sa.Integer(), nullable=True),
        sa.Column("resumed", sa.Boolean(), nullable=False),
        key=("job_id",),
    )
