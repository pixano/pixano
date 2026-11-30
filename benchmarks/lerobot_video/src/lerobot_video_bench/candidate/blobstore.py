# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The candidate's table: one row per episode and camera, the clip in a Lance Blob v2 column.

This is the shape DATA-22 and DATA-23 describe as the target: the compressed clip in
``lance.blob.v2`` (Lance format 2.2), the window in nanoseconds next to the float seconds the
product uses today, the codec, and a poster for explorer grids (DATA-24). It is a prototype: the
product's ``videos`` table is not changed (#105 owns that).

Range reads go through ``take_blobs``, which returns a file-like ``BlobFile`` per row: ``seek``
and ``readinto`` read only the bytes asked for. pylance has no ``fetch_blob_ranges``, the name
DATA-22 uses.
"""

from typing import Any

import pyarrow as pa


#: The Lance data format Blob v2 needs. Lance 2.0 (pylance 2.0, bundled by lancedb 0.29) calls it
#: unstable and logs a warning on every write; later Lance versions call it stable.
DATA_STORAGE_VERSION = "2.2"

_METADATA_FIELDS = [
    pa.field("id", pa.string()),
    pa.field("episode_index", pa.int64()),
    pa.field("logical_name", pa.string()),
    pa.field("codec", pa.string()),
    pa.field("profile", pa.string()),
    pa.field("fps", pa.float64()),
    pa.field("width", pa.int32()),
    pa.field("height", pa.int32()),
    pa.field("num_frames", pa.int32()),
    pa.field("offset_frames", pa.int32()),
    pa.field("from_timestamp", pa.float64()),
    pa.field("to_timestamp", pa.float64()),
    pa.field("from_timestamp_ns", pa.int64()),
    pa.field("to_timestamp_ns", pa.int64()),
    pa.field("source_from_frame", pa.int64()),
    pa.field("clip_bytes", pa.int64()),
    pa.field("sha256", pa.string()),
    pa.field("preview", pa.binary()),
    pa.field("preview_format", pa.string()),
]
METADATA_COLUMNS = [f.name for f in _METADATA_FIELDS]


def schema() -> pa.Schema:
    """Return the schema of the clip table."""
    from lance.blob import blob_field

    return pa.schema([*_METADATA_FIELDS, blob_field("clip")])


def to_table(rows: list[dict[str, Any]]) -> pa.Table:
    """Build an Arrow table of clip rows; each row holds its clip bytes under ``clip``."""
    from lance.blob import blob_array

    columns: dict[str, Any] = {name: [row[name] for row in rows] for name in METADATA_COLUMNS}
    columns["clip"] = blob_array([row["clip"] for row in rows])
    return pa.table(columns, schema=schema())


def write(rows: list[dict[str, Any]], uri: str, storage_options: dict[str, str] | None = None, mode: str = "create"):
    """Write (or append) clip rows to a Lance dataset; return it."""
    import lance

    return lance.write_dataset(
        to_table(rows), uri, mode=mode, data_storage_version=DATA_STORAGE_VERSION, storage_options=storage_options
    )


def open_dataset(uri: str, storage_options: dict[str, str] | None = None):
    """Open a clip table."""
    import lance

    return lance.dataset(uri, storage_options=storage_options)


def read_range(dataset, index: int, offset: int, length: int) -> bytes:
    """Read ``length`` bytes at ``offset`` of the clip of row ``index``."""
    blob = dataset.take_blobs("clip", indices=[index])[0]
    blob.seek(offset)
    buffer = bytearray(length)
    read = blob.readinto(buffer)
    return bytes(buffer[:read])
