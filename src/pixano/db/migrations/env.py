# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What Alembic runs around the migrations. `pixano init` alone applies them, over its connection."""

from alembic import context

from pixano.db.tables import Base


connection = context.config.attributes.get("connection")
if connection is None:
    raise SystemExit("`pixano init <data_dir>` applies the migrations: it alone locks the database and records them.")

context.configure(
    connection=connection,
    target_metadata=Base.metadata,
    # SQLite changes no constraint, and few columns, in place: Alembic then copies the table.
    render_as_batch=True,
)
# In the transaction of `pixano init`, which commits the migration with its record.
context.run_migrations()
