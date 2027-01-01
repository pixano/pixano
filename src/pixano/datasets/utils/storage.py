# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path

import lancedb
from s3path import S3Path


def connect(folder: Path | S3Path) -> lancedb.DBConnection:
    """Connect to a LanceDB database, local or on S3. LanceDB makes a local folder that is missing: the caller
    checks it (ARCH-63).

    A new table gets the format 2.0, which every dataset has, and not the 2.2 that LanceDB gives by default.
    A table keeps the format that it was made in.
    """
    # An `S3Path` is a `Path`, which LanceDB takes for a local one.
    uri = folder.as_uri() if isinstance(folder, S3Path) else folder
    return lancedb.connect(uri, storage_options={"new_table_data_storage_version": "2.0"})
