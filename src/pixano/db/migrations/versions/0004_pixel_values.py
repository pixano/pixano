# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The pixel values of each view of a dataset, in the row of the view (DATA-62).

A view that is there already holds none: its dataset is at layout version 6, which this release refuses, and an
import replaces it (DATA-65).
"""

import sqlalchemy as sa
from alembic import op


revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the column, NULL for every row there."""
    with op.batch_alter_table("dataset_views") as views:
        views.add_column(sa.Column("pixel_values", sa.JSON(), nullable=True))
