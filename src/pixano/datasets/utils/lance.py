# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The connections to the LanceDB databases that a library holds.

LanceDB makes every folder that is missing above a file that it writes, through a table that is already open
too. It would make again a library that was lost, and answer that the rows are written (ARCH-63). No check
made before the write is enough, since the library may go right after.

So LanceDB is given a path that names the folder itself, whatever its name becomes, and under which the system
makes nothing. If the library is deleted, the write fails. If it is moved, the rows are in it, where it is now.
If another one takes its place, that one is left alone.
"""

import os
import sys
import weakref
from collections import deque
from pathlib import Path

import lancedb
from s3path import S3Path


#: The path of a folder that is open (`fd`), or that has this identity, where the system has one.
_PATHS = {"linux": "/proc/self/fd/{fd}", "darwin": "/.vol/{dev}/{ino}"}

#: The folders, still open, of the connections that are gone, the oldest first. A stream of rows reads its files
#: as it goes, and holds nothing of the connection: it may outlive it.
_released: deque[int] = deque()

#: How many of them stay open. Then, a process that opens many datasets never has too many files open.
_KEPT_OPEN = 64


def connect_in_library(folder: Path | S3Path) -> lancedb.DBConnection:
    """Open the LanceDB database of a folder, which is made if it is missing, but never those above it.

    Neither this nor a later write through the connection makes them again (ARCH-63), but on Windows, on a
    volume of macOS that does not find a file by its identity (a network share), and on Linux without `/proc`.
    There, LanceDB gets the folder by its name.

    On Linux the folder is held open for as long as the connection, or a table that it opened, is in use, and a
    while longer.

    Args:
        folder: The database's folder, local or on S3.

    Raises:
        FileNotFoundError: The folder that holds it is missing.
    """
    if isinstance(folder, S3Path):
        return lancedb.connect(folder)
    folder = Path(folder)
    folder.mkdir(exist_ok=True)
    if sys.platform not in _PATHS:
        return lancedb.connect(folder)
    # `O_PATH` asks for no right to read, and reads nothing. macOS has none, and needs the folder open here only.
    held = os.open(folder, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY)
    try:
        identity = os.fstat(held)
        path = _PATHS[sys.platform].format(fd=held, dev=identity.st_dev, ino=identity.st_ino)
        connection = lancedb.connect(path if os.path.isdir(path) else folder)
    except BaseException:
        os.close(held)
        raise
    if sys.platform == "linux":
        weakref.finalize(connection, _release, held).atexit = False
    else:
        os.close(held)
    return connection


def _release(held: int) -> None:
    _released.append(held)
    while len(_released) > _KEPT_OPEN:
        try:
            oldest = _released.popleft()
        except IndexError:  # another thread took it
            return
        os.close(oldest)


def is_connected_to(connection: lancedb.DBConnection, folder: Path) -> bool:
    """Whether this folder is still the one that `connect_in_library` opened, and not another in its place."""
    try:
        return os.path.samefile(connection.uri, folder)
    except OSError:
        return False
