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

import gc
import os
import sys
import weakref
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import lancedb
import pyarrow as pa
from lancedb.db import LanceDBConnection
from lancedb.table import LanceTable
from s3path import S3Path
from typing_extensions import override


class _Folder:
    """On Linux, the folder of a library, open for as long as anything can read or write through it.

    The connections, their tables and the streams of rows each keep this object, and nothing else closes the
    folder: the system gives the number of a closed file to the next one, and what still used it would then be
    in another library.
    """

    def __init__(self, library_dir: Path) -> None:
        # `O_PATH` asks for no right to read, and is on Linux only.
        self.number = os.open(library_dir, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY)

    def __del__(self, close: Callable[[int], None] = os.close) -> None:
        number = self.__dict__.pop("number", None)  # none when it could not be opened
        if number is not None:
            close(number)

    def identity(self) -> tuple[int, int]:
        found = os.fstat(self.number)
        return found.st_dev, found.st_ino


#: The folders that are open, by their device and their inode: one for each library, whatever its datasets.
_held: weakref.WeakValueDictionary[tuple[int, int], _Folder] = weakref.WeakValueDictionary()

#: How many libraries are open when those that nobody uses any more are looked for. A search of LanceDB leaves a
#: cycle of references that keeps the variables of its callers, a dataset among them, until Python looks for it.
_LOOK_FROM = 64
_look_at = _LOOK_FROM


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
    library_dir = Path(library_dir).absolute()
    # Whether the system has such paths is asked of the system alone: a library that is lost meanwhile must not
    # look like a system without them.
    if sys.platform == "linux" and os.path.isdir("/proc/self/fd"):
        folder = _hold(library_dir)
        return _Connection(_made(Path(f"/proc/self/fd/{folder.number}") / name), folder)
    if sys.platform == "darwin":
        found = os.stat(library_dir)
        volume = Path(f"/.vol/{found.st_dev}")
        if os.path.isdir(volume / "2"):  # the root of a volume, always
            library_dir = volume / str(found.st_ino)
    return lancedb.connect(_made(library_dir / name))


def _made(folder: Path) -> Path:
    folder.mkdir(exist_ok=True)
    return folder


def _hold(library_dir: Path) -> _Folder:
    """The folder, open. The same for every connection to one library."""
    global _look_at
    opened = _Folder(library_dir)
    identity = opened.identity()
    held = _held.get(identity)
    if held is not None:
        try:
            if held.identity() == identity:
                return held
        except OSError:  # a network storage that was cut, and is back
            pass
    elif len(_held) >= _look_at:
        gc.collect()
        _look_at = max(_LOOK_FROM, 2 * len(_held))
    _held[identity] = opened
    return opened


# Below Python 3.12, LanceDB refuses at import a class whose methods lack `override`. mypy does not see its classes.
class _Connection(LanceDBConnection):
    """A connection that keeps the folder of its library open, with its tables and all that they give."""

    def __init__(self, uri: Path, folder: _Folder) -> None:
        super().__init__(uri)
        self.folder = folder

    @override  # type: ignore[misc]
    def open_table(self, *args: Any, **options: Any) -> LanceTable:
        return _keeping(super().open_table(*args, **options))

    @override  # type: ignore[misc]
    def create_table(self, *args: Any, **options: Any) -> LanceTable:
        return _keeping(super().create_table(*args, **options))


class _Table(LanceTable):
    """A table of a `_Connection`, which it holds. What outlives a table of LanceDB holds the folder itself."""

    _conn: _Connection

    def _execute_query(self, *args: Any, **options: Any) -> pa.RecordBatchReader:
        """Every query goes through here. A stream reads its files as it goes, and holds nothing of the table."""
        batches = super()._execute_query(*args, **options)
        return pa.RecordBatchReader.from_batches(batches.schema, _read(batches, self._conn.folder))

    def to_lance(self, **options: Any) -> Any:
        dataset = super().to_lance(**options)
        dataset._pixano_folder = self._conn.folder
        return dataset


def _keeping(table: LanceTable) -> LanceTable:
    # LanceDB makes its tables itself, and has no place to name their class.
    table.__class__ = _Table
    return table


def _read(batches: pa.RecordBatchReader, folder: _Folder) -> Iterator[pa.RecordBatch]:
    yield from batches
    del folder  # held until the last batch, or until the reader is dropped
