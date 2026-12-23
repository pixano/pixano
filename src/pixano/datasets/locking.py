# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Cooperative, process-safe exclusion for local dataset mutations."""

import os
import sys
from contextlib import contextmanager, suppress
from errno import EAGAIN, ENOSYS, EWOULDBLOCK
from functools import wraps
from pathlib import Path
from uuid import uuid4

from filelock import FileLock, Timeout
from s3path import S3Path

from .utils.errors import LIBRARY_MISSING, DatasetBusyError, LibraryMissingError, require_library


if sys.platform == "win32":
    # A folder that holds an open file cannot be moved there: `require_library`, before, is enough.
    _LibraryLock = FileLock
else:
    import fcntl

    class _LibraryLock(FileLock):
        """The lock of a dataset, in the library's folder, which it never makes.

        `FileLock` makes the folder of its file at each attempt: a writer that waits while the library
        is lost would make it again, and lock a file that nobody else holds. The file and the way it is
        locked are the same, so the two exclude each other.
        """

        def _acquire(self) -> None:
            descriptor = self._open()
            if descriptor is None:
                return
            taken = False
            try:
                taken = self._take(descriptor)
            except OSError as error:
                if error.errno != ENOSYS:
                    raise
            else:
                return
            finally:
                # Whatever went wrong: a file left open would keep its lock for as long as the process.
                if not taken:
                    with suppress(OSError):
                        os.close(descriptor)
            # No `flock` on this file system: `FileLock` has another way.
            require_library(Path(self.lock_file).parent)
            super()._acquire()

        def _take(self, descriptor: int) -> bool:
            """Lock the open file, unless another holds it. If it is locked, it is this lock's to close."""
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                if error.errno in (EAGAIN, EWOULDBLOCK):
                    return False
                raise
            try:
                is_the_file = os.path.samestat(os.fstat(descriptor), os.stat(self.lock_file))
            except FileNotFoundError:
                is_the_file = False
            if not is_the_file:
                # Its folder was moved, or the file replaced, since it was opened.
                self._require_folder()
                return False
            self._context.lock_file_fd = descriptor
            return True

        def _open(self) -> int | None:
            """Open the file, or make it. None: it cannot be yet, and the next attempt may."""
            flags = os.O_RDWR | os.O_NOFOLLOW
            try:
                return os.open(self.lock_file, flags)
            except FileNotFoundError:
                pass
            try:
                return os.open(self.lock_file, flags | os.O_CREAT, 0o666)
            except FileNotFoundError:
                self._require_folder()
                return None

        def _require_folder(self) -> None:
            if not Path(self.lock_file).parent.is_dir():
                raise LibraryMissingError(LIBRARY_MISSING)


@contextmanager
def dataset_mutation_lock(path: Path, *, timeout: float = 0):
    """Acquire a reentrant dataset lock, failing immediately by default.

    The lock lives outside the dataset so replacing the directory cannot replace
    its lock inode. Staging locks live outside staging for the same reason.
    Storage upgrades may wait briefly for another opener via ``timeout``.

    Raises:
        DatasetBusyError: Another writer holds the lock.
        LibraryMissingError: The folder that holds the dataset is gone. A lock never makes it again:
            what is then written would hide that its storage was lost.
    """
    # Add/rollback jobs are local-only. Preserve existing remote Dataset access
    # without coercing an S3 bucket key into a local filesystem path. This lock
    # makes no distributed-locking guarantee for remote storage.
    if isinstance(path, S3Path):
        yield
        return
    path = Path(path).resolve()
    lock_path = path.parent / f".{path.name}.pixano-write.lock"
    if path.parent.name == "staging" and path.parent.parent.name == ".pixano":
        lock_path = path.parent.parent / "locks" / f"{path.name}.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock = FileLock(str(lock_path), timeout=0, thread_local=True, is_singleton=True)
    else:
        require_library(path.parent)
        lock = _LibraryLock(str(lock_path), timeout=0, thread_local=True, is_singleton=True)
    try:
        lock.acquire(timeout=timeout)
    except Timeout as error:
        raise DatasetBusyError("Dataset is being modified; retry when the current operation finishes.") from error
    try:
        yield
    finally:
        lock.release()


def mutation_token(path: Path) -> str:
    """Read the last cooperative mutation identity (empty for legacy datasets)."""
    if isinstance(path, S3Path):
        return ""
    marker = Path(path) / ".pixano-mutation"
    return marker.read_text(encoding="utf-8") if marker.is_file() else ""


def mark_dataset_mutated(path: Path) -> None:
    """Invalidate older rollback anchors before a write; caller must hold the lock."""
    if isinstance(path, S3Path):
        return
    marker = Path(path) / ".pixano-mutation"
    temporary = marker.with_suffix(".tmp")
    temporary.write_text(uuid4().hex, encoding="utf-8")
    temporary.replace(marker)


def dataset_write(method):
    """Protect a Dataset mutation, including its integrity reads and metadata writes."""

    @wraps(method)
    def locked(self, *args, **kwargs):
        with self.write_lock():
            mark_dataset_mutated(self.path)
            return method(self, *args, **kwargs)

    return locked
