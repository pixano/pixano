# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The connections to the LanceDB databases that a library holds.

LanceDB makes every folder that is missing above a file that it writes, through a table that is already open
too. It would make again a library that was lost, and answer that the rows are written (ARCH-63). No check
made before the write is enough, since the library may go right after.

So LanceDB is given a path that names the library's folder itself, whatever its name becomes, and that the
system never makes. If the library is deleted, the write fails. If it is moved, the rows are in it, where it is
now. If another one takes its place, that one is left alone.
"""

import os
import sys
from pathlib import Path

import lancedb
from s3path import S3Path


#: On Linux, the folder of each library that this process reached, held open, by its device and its inode. None is
#: ever closed: a table or a stream of rows may still read through it, and nothing tells when the last one ends.
#: A process reaches few libraries, whatever the number of their datasets.
_held: dict[tuple[int, int], int] = {}


def connect_in_library(library_dir: Path | S3Path, name: str) -> lancedb.DBConnection:
    """Open a LanceDB database of a library. Its folder is made if it is missing, but never those above it.

    Neither this nor a later write through the connection makes the library again (ARCH-63), but where the
    system has no path for it: on Windows, on a volume of macOS that does not find a file by its identity (a
    network share), and on Linux without `/proc`. There, LanceDB gets the folder by its name.

    Args:
        library_dir: The library's folder, local or on S3.
        name: The database's folder, from there.

    Raises:
        FileNotFoundError: The library is missing, or the dataset that holds the database.
    """
    if isinstance(library_dir, S3Path):
        return lancedb.connect(library_dir / name)
    folder = _by_identity(Path(library_dir)) / name
    folder.mkdir(exist_ok=True)
    return lancedb.connect(folder)


def _by_identity(library_dir: Path) -> Path:
    """The path of the folder that is there now, and of no other later.

    Whether the system has such paths is asked of the system alone: a library that is lost meanwhile must not
    look like a system without them.
    """
    if sys.platform == "linux" and os.path.isdir("/proc/self/fd"):
        return Path(f"/proc/self/fd/{_hold(library_dir)}")
    if sys.platform == "darwin":
        found = os.stat(library_dir)
        volume = Path(f"/.vol/{found.st_dev}")
        if os.path.isdir(volume / "2"):  # the root of a volume, always
            return volume / str(found.st_ino)
    return library_dir.absolute()


def _hold(library_dir: Path) -> int:
    """The folder, open. The same for every connection to one library."""
    # `O_PATH` asks for no right to read, and is on Linux only.
    opened = os.open(library_dir, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY)
    identity = _identity(opened)
    held = _held.setdefault(identity, opened)
    if held == opened:
        return opened
    try:
        answers = _identity(held) == identity
    except OSError:  # a network storage that was cut, and is back
        answers = False
    if answers:
        os.close(opened)
        return held
    _held[identity] = opened
    return opened


def _identity(folder: int) -> tuple[int, int]:
    found = os.fstat(folder)
    return found.st_dev, found.st_ino


def is_connected_to(connection: lancedb.DBConnection, folder: Path) -> bool:
    """Whether the connection leads to this folder, and not to the one of a library that was there before."""
    try:
        return os.path.samefile(connection.uri, folder)
    except OSError:
        return False
