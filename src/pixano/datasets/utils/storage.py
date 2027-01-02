# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from datetime import timedelta
from pathlib import Path

import lancedb
import pyarrow as pa
from lancedb.pydantic import LanceModel
from lancedb.schema import blob
from lancedb.table import CompactionOptions, LanceTable
from s3path import S3Path


_FORMAT = "new_table_data_storage_version"

#: Each fragment is large enough, so none is written again.
_NO_COMPACTION = CompactionOptions(target_rows_per_fragment=1, materialize_deletions=False)


def connect(folder: Path | S3Path) -> lancedb.DBConnection:
    """Connect to a LanceDB database, local or on S3. LanceDB makes a local folder that is missing: the caller
    checks it (ARCH-63).

    A new table gets the format 2.0, which every table has but the videos (`create_video_table`), and not the 2.2
    that LanceDB gives by default. A table keeps the format that it was made in.
    """
    # An `S3Path` is a `Path`, which LanceDB takes for a local one.
    uri = folder.as_uri() if isinstance(folder, S3Path) else folder
    return lancedb.connect(uri, storage_options={_FORMAT: "2.0"})


def create_video_table(db: lancedb.DBConnection, name: str, schema: type[LanceModel]) -> None:
    """Make the table of the videos, whose files are in Lance Blob v2: any part of one is read without the rest
    (DATA-22). That needs the format 2.2, for this table alone.

    Args:
        db: The database.
        name: The name of the table.
        schema: The schema of the videos.
    """
    arrow_schema = schema.to_arrow_schema()
    for field in (
        blob("raw_bytes", nullable=False),
        blob("playback_bytes"),
        pa.field("keyframe_distance", pa.int32()),
    ):
        arrow_schema = arrow_schema.set(arrow_schema.get_field_index(field.name), field)
    db.create_table(name, schema=arrow_schema, storage_options={_FORMAT: "2.2"})


def optimize(table: LanceTable, cleanup_older_than: timedelta | None = None) -> None:
    """Refresh the indexes of a table, remove its old versions, and compact it unless it holds blobs, as the videos
    do: Lance would write each of them again (DATA-83).

    Args:
        table: The table.
        cleanup_older_than: The age from which a version is removed. None takes LanceDB's own.
    """
    table.optimize(
        cleanup_older_than=cleanup_older_than,
        compaction_options=_NO_COMPACTION if table.blob_columns() else None,
    )
