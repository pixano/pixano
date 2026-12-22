# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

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
    """Error raised when dataset integrity is compromised."""

    pass


class DatasetBusyError(Exception):
    """A dataset mutation cannot proceed while another writer holds its lock."""

    code = "dataset_busy"


class DatasetReplacedError(DatasetBusyError):
    """A cached dataset was replaced and must be reopened before writing."""

    code = "dataset_replaced"


class LibraryMissingError(Exception):
    """The folder of the library is missing, so nothing may be written into it."""


LIBRARY_MISSING = (
    "the folder of the library is missing: its storage is lost or not mounted, and nothing was written. "
    "Mount it again, or make the folder yourself to start again with an empty library"
)


def require_library(library_dir: Path) -> None:
    """Refuse to write into a local library whose folder is missing, rather than make another in its place.

    Args:
        library_dir: The library's folder. One on S3 is not a folder, and passes.

    Raises:
        LibraryMissingError: The folder is missing.
    """
    if not isinstance(library_dir, S3Path) and not library_dir.is_dir():
        raise LibraryMissingError(LIBRARY_MISSING)
