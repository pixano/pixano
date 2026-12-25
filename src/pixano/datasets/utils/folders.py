# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What tells a folder from another one that took its place under its name: a backup that was put back, say."""

import ctypes
import os
import struct
import sys
from pathlib import Path


#: Linux says when a folder was made through `statx` alone, which Python has no function for before 3.15.
_AT_FDCWD = -100
_STATX_BTIME = 0x800
_STATX_SIZE = 256
_STATX_BTIME_OFFSET = 80


def folder_stamp(folder: Path) -> tuple[int, ...]:
    """The device, the inode, the time when a folder was made, and that of its last change. Empty when it is missing.

    The first three name the folder (`same_folder`). The last one moves as an entry of it is made or removed. The time
    when it was made is 0 where nothing tells it, as on some network storages: `says_when_it_was_made`.
    """
    try:
        status = folder.stat()
    except (FileNotFoundError, NotADirectoryError):
        return ()
    return (status.st_dev, status.st_ino, _made_at(folder, status), status.st_ctime_ns)


def says_when_it_was_made(stamp: tuple[int, ...]) -> bool:
    """Whether a stamp tells a folder from a later one that was given its inode, as ext4 does."""
    return bool(stamp and stamp[2])


def same_folder(stamp: tuple[int, ...], other: tuple[int, ...], *, both_there: bool = False) -> bool:
    """Whether two stamps are those of one folder.

    Args:
        stamp: The stamp of a folder. An empty one is that of no folder.
        other: That of the other.
        both_there: Both are there, or are held open: no inode was given twice, and the time when they were made is
            not compared.
    """
    known = 2 if both_there else 3
    return bool(stamp) and stamp[:known] == other[:known]


def _made_at(folder: Path, status: os.stat_result) -> int:
    """When a folder was made, in nanoseconds. 0 where the system does not say."""
    if sys.platform != "linux":
        return int(getattr(status, "st_birthtime", 0) * 1e9)
    answer = ctypes.create_string_buffer(_STATX_SIZE)
    try:
        failed = ctypes.CDLL(None).statx(_AT_FDCWD, os.fsencode(folder), 0, _STATX_BTIME, answer)
    except AttributeError:  # a C library older than `statx`
        return 0
    if failed or not struct.unpack_from("I", answer)[0] & _STATX_BTIME:
        return 0
    seconds, nanoseconds = struct.unpack_from("qI", answer, _STATX_BTIME_OFFSET)
    return int(seconds * 10**9 + nanoseconds)
