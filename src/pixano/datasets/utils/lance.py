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

LanceDB also makes the folder of the database that it connects to. If that one was just taken away, the backup
that is put back lands inside an empty one. So to read, LanceDB connects to none, and is told where each table is.
"""

import gc
import os
import sys
import weakref
from collections.abc import Callable
from pathlib import Path
from typing import Any

import lancedb
from lancedb.db import LanceDBConnection, ListTablesResponse
from lancedb.table import LanceTable
from s3path import S3Path
from typing_extensions import override

from pixano.datasets.utils.folders import folder_stamp, says_when_it_was_made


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
#: one for each database that is written, or whose folder does not say when it was made.
_held: weakref.WeakValueDictionary[tuple[int, int], _Folder] = weakref.WeakValueDictionary()

#: How many folders are open when those that nobody uses any more are looked for. A search of LanceDB leaves a
#: cycle of references that keeps the variables of its callers, a dataset among them, until Python looks for it.
_LOOK_FROM = 64
_look_at = _LOOK_FROM


def connect_in_library(library_dir: Path | S3Path, name: str, *, create: bool = False) -> lancedb.DBConnection:
    """Open a LanceDB database of a library to read its tables, or make it to write them.

    Nothing that this opens makes the library again (ARCH-63), but where the system has no path for it: on
    Windows, on a volume of macOS that does not find a file by its identity (a network share), and on Linux
    without `/proc`. There, LanceDB gets the folder by its name.

    Args:
        library_dir: The library's folder, local or on S3.
        name: The database's folder, from there.
        create: Make the database's folder when it is missing, but never those above it. Without it, the
            connection only opens tables, and lists them.

    Raises:
        FileNotFoundError: The library is missing, or the dataset that holds the database, or the database itself
            unless it is to be created: a backup that is put back must not find an empty one.
    """
    if isinstance(library_dir, S3Path):
        return lancedb.connect(library_dir / name)
    library = Path(library_dir).absolute()
    itself, folder = _itself(library)
    if not create:
        path = itself / name
        stamp = folder_stamp(path)
        if stamp and not says_when_it_was_made(stamp) and folder is not None:
            # Nothing would tell it from one that takes its place with its inode. While it is open, none is given that.
            path, folder = _itself(path)
        return _Reading(path, library / name, folder)
    (itself / name).mkdir(exist_ok=True)
    return _Connection(itself / name, library / name, folder)


def connect_to(folder: Path) -> lancedb.DBConnection:
    """Open the LanceDB database of this very folder, which must be there, for the time of a write.

    What gets its name meanwhile, or that of a folder above it, is left alone, where the system has such paths
    (`connect_in_library`). On Linux it takes an open file for each database: too many for a server to keep.

    Raises:
        FileNotFoundError: The folder is missing.
    """
    folder = folder.absolute()
    itself, held = _itself(folder)
    _require_database(itself, folder)
    try:
        return _Connection(itself, folder, held)
    except OSError:
        _require_database(itself, folder)  # deleted right then: LanceDB says that it cannot make it
        raise


def _itself(folder: Path) -> tuple[Path, _Folder | None]:
    """A path that names this folder itself, whatever its name becomes, with what holds it open where it has to be.

    Whether the system has such paths is asked of the system alone: a folder that is lost meanwhile must not look
    like a system without them, whose path is the folder's name.
    """
    if sys.platform == "linux" and os.path.isdir("/proc/self/fd"):
        held = _hold(folder)
        return Path(f"/proc/self/fd/{held.number}"), held
    if sys.platform == "darwin":
        found = os.stat(folder)
        volume = Path(f"/.vol/{found.st_dev}")
        if os.path.isdir(volume / "2"):  # the root of a volume, always
            return volume / str(found.st_ino), None
    return folder, None


def _require_database(path: Path, name: Path) -> None:
    if not path.is_dir():
        raise FileNotFoundError(f"there is no database {name}")


def folder_of(connection: lancedb.DBConnection) -> Path:
    """The folder that a connection of this module leads to, whatever has its name by now."""
    return connection.path if isinstance(connection, _Connection | _Reading) else Path(connection.uri)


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
class _Reading(lancedb.DBConnection):
    """The tables of a database that is there, to open them. What else a connection does is not implemented.

    Attributes:
        path: The database's folder, by the path that LanceDB gets.
        folder: What holds open the folder that the path names, where it needs it.
        storage_options: None, asked by a table.
        read_consistency_interval: None, asked by a table: it stays at the version that it opened.
    """

    storage_options = None
    read_consistency_interval = None

    def __init__(self, path: Path, name: Path, folder: _Folder | None) -> None:
        _require_database(path, name)
        self.path = path
        self.folder = folder
        self._name = name
        # A connection of its own: what LanceDB remembers of a table, it remembers under its path, which another
        # library gets once the folder is let go.
        self._conn = lancedb.connect("memory://")._conn

    @property
    @override  # type: ignore[misc]
    def uri(self) -> str:
        return str(self._name)

    @override  # type: ignore[misc]
    def open_table(self, name: str, **options: Any) -> LanceTable:
        if os.path.basename(name) != name:  # LanceDB looks at the name of a table only when it finds its place
            raise ValueError(f"Invalid table name: {name!r}")
        place = f"{self.path}/{name}.lance"
        return _Table.open(self, name, **{**options, "location": place, "storage_options_provider": self.folder})

    @override  # type: ignore[misc]
    def list_tables(self, *_: Any, **__: Any) -> ListTablesResponse:
        # `os.listdir` says that a folder is gone, where `Path.glob` finds it empty.
        folders = [name for name in os.listdir(self.path) if name.endswith(".lance")]
        return ListTablesResponse(tables=sorted(name.removesuffix(".lance") for name in folders))

    @override  # type: ignore[misc]
    def table_names(self, *_: Any, **__: Any) -> list[str]:
        return self.list_tables().tables

    @override  # type: ignore[misc]
    def create_table(self, name: str, *_: Any, **__: Any) -> LanceTable:
        raise NotImplementedError(f"the table {name} cannot be made by a connection to read")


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
    """A table of these connections, which says its ordinary name too, wherever it was opened."""

    @property
    @override  # type: ignore[misc]
    def uri(self) -> str:
        return self._dataset_path

    @property
    @override  # type: ignore[misc]
    def _dataset_path(self) -> str:
        """What `pylance` opens, and what a clone writes down."""
        return f"{self._conn.uri}/{self.name}.lance"
