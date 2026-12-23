# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The connections to the LanceDB databases that a library holds.

LanceDB makes every folder that is missing above a file that it writes, through a table that is already open
too. It would make again a library that was lost, and answer that the rows are written (ARCH-63). No check
made before the write is enough, since the library may go right after.

So LanceDB is never given the folder of a database, but a symbolic link to it. The system makes no folder
through a link that leads nowhere: without its library, the write fails.
"""

import atexit
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path

import lancedb
from s3path import S3Path


class _Links:
    """The links of this process, one per database, in a folder that goes when it ends."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._links: dict[Path, Path] = {}
        self._folder: Path | None = None
        self._owner = 0

    def to(self, target: Path) -> Path:
        """The link to a folder, always the same. It is made again if the system swept it away."""
        with self._lock:
            link = self._links.get(target)
            if link is None:
                link = self._links[target] = self._made_folder() / str(len(self._links))
            try:
                if os.readlink(link) == str(target):
                    return link
            except FileNotFoundError:
                pass
            link.parent.mkdir(mode=0o700, exist_ok=True)
            link.symlink_to(target, target_is_directory=True)
            return link

    def _made_folder(self) -> Path:
        # A fork makes its own: its parent goes on, and would give the same names to other links.
        if self._folder is None or self._owner != os.getpid():
            self._folder = Path(tempfile.mkdtemp(prefix="pixano-library-")).absolute()
            self._owner = os.getpid()
            atexit.register(_remove, self._folder, self._owner)
        return self._folder


def _remove(folder: Path, owner: int) -> None:
    if os.getpid() == owner:
        shutil.rmtree(folder, ignore_errors=True)


_links = _Links()


def linked(folder: Path) -> Path:
    """Where LanceDB reaches the folder of a database, so that it never makes again those above it.

    To ask again before each use costs little, and repairs a link that the system swept away from its
    temporary files while the process went on.

    Args:
        folder: The database's folder, local.
    """
    if sys.platform == "win32":
        # A link needs a right there that few accounts have: a library lost at that instant is made again.
        return folder
    return _links.to(Path(folder).absolute())


def connect_in_library(folder: Path | S3Path) -> lancedb.DBConnection:
    """Open the LanceDB database of a folder, which is made if it is missing, but never those above it.

    Neither this nor a later write through the connection makes them again (ARCH-63).

    Args:
        folder: The database's folder, local or on S3.

    Raises:
        FileNotFoundError: The folder that holds it is missing.
    """
    if isinstance(folder, S3Path):
        return lancedb.connect(folder)
    Path(folder).mkdir(exist_ok=True)
    return lancedb.connect(linked(folder))
