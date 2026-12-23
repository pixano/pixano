# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The connections to the LanceDB databases that a library holds."""

from pathlib import Path

import lancedb
from s3path import S3Path


def connect_in_library(folder: Path | S3Path) -> lancedb.DBConnection:
    """Open the LanceDB database of a folder, which is made if it is missing, but never those above it.

    `lancedb.connect` makes them all: it would make again a library that was lost (ARCH-63).

    Args:
        folder: The database's folder, local or on S3.

    Raises:
        FileNotFoundError: The folder that holds it is missing.
    """
    if not isinstance(folder, S3Path):
        Path(folder).mkdir(exist_ok=True)
    return lancedb.connect(folder)
