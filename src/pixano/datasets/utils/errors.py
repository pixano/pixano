# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from s3path import S3Path


class DatasetPaginationError(ValueError):
    """Error raised when paginating a dataset."""

    pass


class DatasetAccessError(ValueError):
    """Error raised when accessing a dataset."""

    pass


class DatasetWriteError(ValueError):
    """Error raised when writing to a dataset."""

    pass


class DatasetIntegrityError(ValueError):
    """Error raised when dataset integrity is compromised.

    Attributes:
        rows: The rows that broke it, as `(table, row id)` pairs, when the check that raised it names
            them. An importer's caller uses them to say where each row came from in its source. A row
            with no id has an empty id. For a broken foreign key in an Arrow batch, the second element
            is the missing referenced id, not the id of the row that names it.
    """

    def __init__(self, message: str = "", rows: tuple[tuple[str, str], ...] = ()):
        """Initialize the error with its message and the rows that broke the dataset's integrity."""
        super().__init__(message)
        self.rows = rows


class DatasetBusyError(Exception):
    """A dataset mutation cannot proceed while another writer holds its lock."""

    code = "dataset_busy"


class DatasetReplacedError(DatasetBusyError):
    """A dataset was replaced since it was opened, and must be opened again before it is written."""

    code = "dataset_replaced"

    def __init__(self, message: str = "Dataset was replaced; reload it before retrying the operation.") -> None:
        """Say that nothing was written."""
        super().__init__(message)


class DatasetSpecVersionError(Exception):
    """The layout of a dataset is of another version than the one that this release opens (DATA-65).

    Not a `ValueError`: a route that answers one as a bad request would answer this one so, and the request
    is not at fault.

    Attributes:
        spec_version: The version of the layout of the dataset.
        expected: The one that this release opens.
    """

    def __init__(self, dataset: str, spec_version: int, expected: int) -> None:
        """Say what to do with the dataset, which nothing migrates.

        Args:
            dataset: Its name, and never its folder.
            spec_version: The version of its layout.
            expected: The one that this release opens.
        """
        self.spec_version = spec_version
        self.expected = expected
        super().__init__(
            f"Dataset '{dataset}' is at layout version {spec_version}, and this release of Pixano opens only "
            f"version {expected}. Import it again with this release: from its source, or from a pixano_jsonl "
            f"export made by a release of Pixano that opens version {spec_version}."
        )


class TableMissingError(Exception):
    """The files of a table are missing, of a dataset that declares it: a part of its storage is lost.

    Not a `ValueError`, as LanceDB says it: a route that answers one as a bad request would answer this one so, and
    the request is not at fault.
    """

    def __init__(self, dataset_id: str, table: str) -> None:
        """Name the dataset and the table, and never their folder."""
        super().__init__(f"The files of the table '{table}' are missing from the dataset '{dataset_id}'.")


class DatasetNotFoundError(Exception):
    """The library holds no dataset of this ID, or of this name."""

    def __init__(self, dataset: str) -> None:
        """Name the dataset as the person who asked for it did."""
        self.dataset = dataset
        super().__init__(f"Dataset '{dataset}' not found.")


class NameTakenError(Exception):
    """A dataset of the library has this name, letter for letter."""

    code = "name_taken"

    def __init__(self, name: str) -> None:
        """Name the dataset that is there."""
        self.name = name
        super().__init__(f"The library already holds a dataset named '{name}'.")


class LibraryMissingError(Exception):
    """The folder of the library is missing, so nothing may be written into it."""


class DatasetFilesMissingError(LibraryMissingError):
    """The library is there without the files of a dataset that it holds: part of its storage is lost."""

    def __init__(self, dataset_id: str) -> None:
        """Name the dataset, and never its folder."""
        super().__init__(
            f"the files of the dataset '{dataset_id}' are missing from the library: its storage is not the one "
            "that this database describes, or a part of it was lost"
        )


LIBRARY_MISSING = (
    "the folder of the library is missing: its storage is lost or not mounted, and nothing was written. "
    "Mount it again, or make the folder yourself to start again with an empty library"
)


LIBRARY_LOST = (
    "the folder of the library is gone: its storage was lost or unmounted while it was in use, and the work "
    "stopped there. Mount it again, or make the folder yourself to start again with an empty library"
)


@contextmanager
def unless_library_lost(library_dir: Path, *, required: bool = False) -> Iterator[None]:
    """Say of whatever the block fails with that the library was lost meanwhile, when it was.

    Each step fails in its own way without its files: a dataset that does not exist, an error of LanceDB. Another
    library may have taken its place by then.

    Args:
        library_dir: The library's folder. One that is missing from the start was not lost, and one on S3
            is not a folder.
        required: Refuse to begin without the folder.

    Raises:
        LibraryMissingError: The block failed, and the folder is gone, or is another one. Or it was required,
            and is missing.
        DatasetReplacedError: As the block raised it, when another library is there: it says more.
    """
    if isinstance(library_dir, S3Path):
        yield
        return
    if required:
        require_library(library_dir)
    before = _identity(library_dir)
    try:
        yield
    except LibraryMissingError:
        raise
    except Exception as error:
        now = _identity(library_dir)
        if before not in (None, now) and not (now and isinstance(error, DatasetReplacedError)):
            raise LibraryMissingError(LIBRARY_LOST) from error
        raise


def require_library(library_dir: Path) -> None:
    """Refuse to write into a local library whose folder is missing, rather than make another in its place.

    Args:
        library_dir: The library's folder. One on S3 is not a folder, and passes.

    Raises:
        LibraryMissingError: The folder is missing.
    """
    if not isinstance(library_dir, S3Path) and _identity(library_dir) is None:
        raise LibraryMissingError(LIBRARY_MISSING)


def make_folder(folder: Path, *, never: Path) -> None:
    """Make a folder, with those above it that are missing, but never the one that it may be in: a library, say.

    Args:
        folder: The folder, wherever it is.
        never: The folder that is not made, nor those above it. One on S3 holds none.

    Raises:
        FileNotFoundError: The folder is in the one that is not made, which is missing.
    """
    if not isinstance(never, S3Path):
        # Not `Path.resolve`: below Python 3.13, a link that leads to itself is a `RuntimeError` for it.
        made, inside = (Path(os.path.realpath(path)) for path in (never, folder))
        if inside.is_relative_to(made):
            for name in inside.relative_to(made).parts:
                made = made / name
                made.mkdir(exist_ok=True)
            return
    folder.mkdir(parents=True, exist_ok=True)


def _identity(library_dir: Path) -> tuple[int, int] | None:
    """Which folder is there: its device and its inode. None without one, or when its storage does not answer."""
    try:
        found = os.stat(library_dir)
    except OSError:
        return None
    return (found.st_dev, found.st_ino) if stat.S_ISDIR(found.st_mode) else None
