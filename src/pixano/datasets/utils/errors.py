# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import os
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


LIBRARY_LOST = (
    "the folder of the library is gone: its storage was lost or unmounted while it was in use, and the work "
    "stopped there. Mount it again, or make the folder yourself to start again with an empty library"
)


@contextmanager
def unless_library_lost(library_dir: Path, *, required: bool = False) -> Iterator[None]:
    """Say of whatever the block fails with that the library was lost meanwhile, when it was.

    Each step fails in its own way without its files: a dataset that does not exist, an error of LanceDB.

    Args:
        library_dir: The library's folder. One that is missing from the start was not lost, and one on S3
            is not a folder.
        required: Refuse to begin without the folder.

    Raises:
        LibraryMissingError: The block failed, and the folder is gone. Or it was required, and is missing.
    """
    if isinstance(library_dir, S3Path):
        yield
        return
    if required:
        require_library(library_dir)
    was_there = required or _is_there(library_dir)
    try:
        yield
    except LibraryMissingError:
        raise
    except Exception as error:
        if was_there and not _is_there(library_dir):
            raise LibraryMissingError(LIBRARY_LOST) from error
        raise


def require_library(library_dir: Path) -> None:
    """Refuse to write into a local library whose folder is missing, rather than make another in its place.

    Args:
        library_dir: The library's folder. One on S3 is not a folder, and passes.

    Raises:
        LibraryMissingError: The folder is missing.
    """
    if not isinstance(library_dir, S3Path) and not _is_there(library_dir):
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
        made, inside = never.resolve(), folder.resolve()
        if inside.is_relative_to(made):
            for name in inside.relative_to(made).parts:
                made = made / name
                made.mkdir(exist_ok=True)
            return
    folder.mkdir(parents=True, exist_ok=True)


def _is_there(library_dir: Path) -> bool:
    """Whether the folder can be reached. `Path.is_dir` fails where a mount that died does not say what it is."""
    return os.path.isdir(library_dir)
