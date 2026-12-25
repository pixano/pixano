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

A dataset can be replaced in a library that stays: a backup that is restored, an import that overwrites. So for
the time of a write, the path names the folder of the database itself (`connect_to`).
"""

import gc
import os
import sys
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

import lancedb
from lancedb.db import LanceDBConnection
from lancedb.table import LanceTable
from s3path import S3Path
from typing_extensions import override


class _Folder(lancedb.StorageOptionsProvider):
    """On Linux, the folder of a library, or of a database, open for as long as LanceDB can read or write in it.

    The path that LanceDB gets is made of the number of the open folder, and the system gives the number of a
    closed file to the next one: whatever still used the path would then be in another library. LanceDB alone
    knows what does: a table, its tags, a query, a stream of rows. It keeps, with each of them, the object that
    gives the credentials of their storage. A folder asks for none, and is that object.
    """

    def __init__(self, folder: Path) -> None:
        # `O_PATH` asks for no right to read, and is on Linux only.
        self.number = os.open(folder, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY)

    def __del__(self, close: Callable[[int], None] = os.close) -> None:
        number = self.__dict__.pop("number", None)  # none when it could not be opened
        if number is not None:
            close(number)

    def identity(self) -> tuple[int, int]:
        found = os.fstat(self.number)
        return found.st_dev, found.st_ino

    @override  # type: ignore[misc]
    def fetch_storage_options(self) -> dict[str, str]:
        return {}


#: The folders that are open, by their device and their inode: one for each library, whatever its datasets, and
#: one for each database that is written.
_held: weakref.WeakValueDictionary[tuple[int, int], _Folder] = weakref.WeakValueDictionary()

#: How many folders are open when those that nobody uses any more are looked for. A search of LanceDB leaves a
#: cycle of references that keeps the variables of its callers, a dataset among them, until Python looks for it.
_LOOK_FROM = 64
_look_at = _LOOK_FROM


def connect_in_library(library_dir: Path | S3Path, name: str, *, create: bool = False) -> lancedb.DBConnection:
    """Open a LanceDB database of a library. LanceDB would make its folder, and those above it, when they are missing.

    Neither this nor a later write through the connection makes the library again (ARCH-63), but where the
    system has no path for it: on Windows, on a volume of macOS that does not find a file by its identity (a
    network share), and on Linux without `/proc`. There, LanceDB gets the folder by its name.

    Args:
        library_dir: The library's folder, local or on S3.
        name: The database's folder, from there.
        create: Make the database's folder when it is missing, but never those above it.

    Raises:
        FileNotFoundError: The library is missing, or the dataset that holds the database, or the database itself
            unless it is to be created: a backup that is put back must not find an empty one.
    """
    if isinstance(library_dir, S3Path):
        return lancedb.connect(library_dir / name)
    return _connect(Path(library_dir).absolute(), name, create=create)


def connect_to(folder: Path) -> lancedb.DBConnection:
    """Open the LanceDB database of this very folder, which must be there, for the time of a write.

    What gets its name meanwhile, or that of a folder above it, is left alone, where the system has such paths
    (`connect_in_library`). On Linux it takes an open file for each database: too many for a server to keep.
    """
    return _connect(folder.absolute(), ".")


def _connect(held: Path, name: str, *, create: bool = False) -> lancedb.DBConnection:
    """Open a database by a path that names the folder above it, or its own, and nothing above that one."""

    def database(path: Path) -> Path:
        if create:
            path.mkdir(exist_ok=True)
        elif not path.is_dir():
            raise FileNotFoundError(f"there is no database {held / name}")
        return path

    # Whether the system has such paths is asked of the system alone: a folder that is lost meanwhile must not
    # look like a system without them.
    if sys.platform == "linux" and os.path.isdir("/proc/self/fd"):
        folder = _hold(held)
        return _Connection(database(Path(f"/proc/self/fd/{folder.number}") / name), held / name, folder)
    if sys.platform == "darwin":
        found = os.stat(held)
        volume = Path(f"/.vol/{found.st_dev}")
        if os.path.isdir(volume / "2"):  # the root of a volume, always
            return _Connection(database(volume / str(found.st_ino) / name), held / name)
    return lancedb.connect(database(held / name))


def folder_of(connection: lancedb.DBConnection) -> Path:
    """The folder that a connection of this module leads to, whatever has its name by now."""
    return connection.path if isinstance(connection, _Connection) else Path(connection.uri)


def _hold(folder: Path) -> _Folder:
    """The folder, open. The same for every connection that it holds."""
    global _look_at
    opened = _Folder(folder)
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
    """A connection by a path that names a folder itself, which says the ordinary name of the database.

    The name is what a clone of a table writes down, and what `pylance` opens.

    Attributes:
        path: The database's folder, by the path that LanceDB gets.
        folder: What holds open the folder that the path names, where it needs it.
    """

    def __init__(self, path: Path, name: Path, folder: _Folder | None = None) -> None:
        self.path = path
        self.folder = folder
        self._name = name
        super().__init__(path)

    @property
    @override  # type: ignore[misc]
    def uri(self) -> str:
        return str(self._name)

    @override  # type: ignore[misc]
    def open_table(self, name: str, **options: Any) -> LanceTable:
        return _Table.open(self, name, **{**options, "storage_options_provider": self.folder})

    @override  # type: ignore[misc]
    def create_table(self, name: str, *args: Any, **options: Any) -> LanceTable:
        super().create_table(name, *args, **options)
        # Opened again: LanceDB forgets the provider when the table was there already.
        return self.open_table(name, namespace=options.get("namespace"))

    @override  # type: ignore[misc]
    def clone_table(self, target_table_name: str, *args: Any, **options: Any) -> LanceTable:
        super().clone_table(target_table_name, *args, **options)
        return self.open_table(target_table_name, namespace=options.get("target_namespace"))


class _Table(LanceTable):
    """A table of a `_Connection`, which says its ordinary name too."""

    @property
    @override  # type: ignore[misc]
    def uri(self) -> str:
        return self._dataset_path
