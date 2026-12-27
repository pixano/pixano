# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What a server checks of its production database when it starts, or once the database answers, and what it then does.

A server that starts on a database that `pixano init` has not set up, or has not brought to the
version of this release, stops and names the command. A database that does not answer is neither: the
server stays alive, not ready, asks again until it answers, and makes the same check then (ARCH-7).

Until that check has passed, the server may still have to stop: it answers no route of the API, not
even one that reads, since opening a dataset of an older layout upgrades it.

It then does its work on the storage, once, before it answers. That storage may hang, as a network mount does
whose server is down: the work holds back neither the server, which is live and not ready, nor its end.
"""

import asyncio
import errno
import logging
import os
import signal
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from concurrent.futures import wait as wait_for
from contextlib import contextmanager
from functools import partial
from typing import Any

from pixano.api.settings import Settings
from pixano.db import (
    Database,
    DatabaseNotReadyError,
    DatabaseUnreachableError,
    ProductionDatabaseError,
    check_schema,
    set_up_default_library,
)


logger = logging.getLogger(__name__)

RETRY_S = 1.0
"""How long a server waits before it asks again a database that did not answer."""

FIRST_CHECK_S = 5.0
"""How long a server that starts waits for its database and its storage, before it is live without them."""

END_S = 2.0
"""How long a server that ends waits for its work on the storage: a crash may cut that off anywhere, and so
may this."""

LOCK_WAIT_S = 5.0
"""How long a check waits for a lock that another process holds on the database."""

CHECK_S = 15.0
"""How long a check may take in all, before the server gives it up and makes another: a connection can
stall for good while a new one is answered."""

STUCK_CHECKS = 4
"""How many checks that were given up, and that nothing could end, may be left behind at once."""

_FOR_GOOD = (errno.EACCES, errno.EPERM, errno.EROFS, errno.ENOTDIR, errno.EEXIST)
"""What the making of a folder fails with when waiting changes nothing. Any other error may be that of a storage
which is not there yet."""

DATABASE_NOT_CHECKED_YET = (
    "the production database does not answer: the server waits for it, and nothing was read or written"
)
STORAGE_NOT_PREPARED_YET = (
    "the storage is still being prepared, or does not answer: the server waits for it, and nothing was read or written"
)


def stop_process() -> None:
    """Stop this server the way its supervisor would: Uvicorn ends its requests, then the process."""
    signal.raise_signal(signal.SIGTERM)


class _StorageUnreachableError(DatabaseUnreachableError):
    """The database has passed, and the folder of the default library cannot be made yet."""


class _Check:
    """One check of the production database, in a thread and with connections of its own.

    Neither the server nor its end waits for it for longer than they choose: `give_up` leaves it behind,
    and what it finds afterwards counts for nothing.

    Attributes:
        database: The production database.
        result: Done when the check is. It holds the error of a database that did not pass.
        given_up: Whether the server no longer waits for it.
    """

    def __init__(self, settings: Settings) -> None:
        """Begin the check."""
        self.database = Database(settings.database_url)
        self.result: Future[None] = Future()
        self.result.set_running_or_notify_cancel()  # it has begun, and cannot be cancelled
        self.given_up = False
        self._settings = settings
        self._making = threading.Lock()
        self._deadline = time.monotonic() + CHECK_S
        threading.Thread(target=self._run, name="pixano-database-check", daemon=True).start()

    @property
    def remaining_s(self) -> float:
        """How long the check may still take."""
        return max(0.0, self._deadline - time.monotonic())

    @property
    def makes_the_library(self) -> bool:
        """Whether the schema has passed, and the folder of the default library is being created."""
        return self._making.locked()

    def give_up(self) -> None:
        """Leave the check behind. From now on it creates no folder, and its connection is cut."""
        self.given_up = True
        # A folder that is being created is waited for, but no longer: its storage may hang.
        if self._making.acquire(timeout=1):
            self._making.release()
        self.database.interrupt()
        if self.result.done():
            self.database.close()

    def _run(self) -> None:
        try:
            self._check()
        except BaseException as error:  # noqa: BLE001 - for who asks for the result
            self.database.close()
            self.result.set_exception(error)
        else:
            # Left open: the file of the database stays known until the server serves (`is_same_file`).
            self.result.set_result(None)
            if self.given_up:
                self.database.close()

    def _check(self) -> None:
        """Check the schema, then set up the default library where it never was (ARCH-63)."""
        check_schema(self.database, self._settings.data_dir, wait_s=LOCK_WAIT_S)
        # Once the library is set up, nothing below writes: the first change of a dataset would find out.
        self.database.require_writable()
        library_dir = self._settings.default_library_dir
        if library_dir is None:
            return
        try:
            set_up_default_library(self.database, library_dir, wait_s=LOCK_WAIT_S, making=self._still_wanted)
        except OSError as error:
            if error.errno == errno.EEXIST and os.path.islink(error.filename):
                # To a volume that is not mounted yet, say.
                raise _StorageUnreachableError(f"{error.filename} is a link that leads to no folder") from error
            refused = DatabaseNotReadyError if error.errno in _FOR_GOOD else _StorageUnreachableError
            raise refused(f"the folder of the library cannot be made: {error}") from error

    @contextmanager
    def _still_wanted(self) -> Iterator[None]:
        with self._making:
            if self.given_up:
                raise DatabaseUnreachableError("the server no longer waits for this check")
            yield


class DatabaseStartup:
    """What a server makes of its production database before it serves.

    Attributes:
        passed: Whether the database was checked and passed. Until then the server is not ready. Checked
            again when the server begins to serve.
        refusal: Why the server stops, when the database answered late and is refused.
    """

    def __init__(
        self,
        settings: Settings,
        stop: Callable[[], None] = stop_process,
        on_passed: Callable[[], None] = lambda: None,
    ) -> None:
        """Check nothing yet.

        Args:
            settings: The server's settings.
            stop: Stops a server that is already up, when the database is refused.
            on_passed: The work on the storage that a server does once, when it starts. Run when the
                check has passed, and before the API answers.
        """
        self.passed = False
        self.refusal: ProductionDatabaseError | None = None
        self._settings = settings
        self._stop = stop
        self._on_passed = on_passed
        self._waiting_for = ""
        self._check: _Check | None = None
        self._no_library = False
        self._preparing: Future[bool] | None = None
        self._prepared = False
        self._stuck: list[_Check] = []

    @property
    def at_the_storage(self) -> bool:
        """Whether the database has passed, and it is the storage that the server waits for."""
        check = self._check
        return self._preparing is not None or self._no_library or (check is not None and check.makes_the_library)

    def start(self) -> None:
        """Check the database, then work on the storage, for a bounded time: `begin` and `wait` take over from there.

        A database can take the connection and answer nothing: a table or a file that another process
        locks, a pooler whose own database is down. The server must be live all the same (API-89).

        Raises:
            DatabaseNotReadyError: The database, or the default library, cannot serve this release.
        """
        until = time.monotonic() + FIRST_CHECK_S
        self._check = _Check(self._settings)
        _wait_until(until, self._check.result)
        if not self._check.result.done():
            self._tell_waiting(f"no answer within {FIRST_CHECK_S:g} s")
            return
        try:
            self._check.result.result()
        except DatabaseUnreachableError as error:
            self._tell_waiting(error)
            return
        preparing = self._begin_to_prepare(self._check)
        self._check = None
        _wait_until(until, preparing)
        if not preparing.done():
            self._tell_waiting(f"no answer within {FIRST_CHECK_S:g} s")
        elif self._is_prepared(preparing):
            self._say_passed()

    def begin(self) -> bool:
        """The server begins to serve: from now on it is to `wait`, whatever `start` found.

        Any time may have passed since, and a SQLite file can be replaced, or restored in place. What a check
        that `start` left has found by now counts for nothing either.

        Returns:
            Whether `start` had passed the database. The check that `wait` makes then ends at once.
        """
        had_passed, self.passed = self.passed, False
        if self._check is not None and self._check.result.done():
            self._check.give_up()
            self._check = None
        return had_passed

    async def wait(self) -> None:
        """Check again until the database answers, and stop the server if it is then refused.

        It begins with the check that `start` left, if that one is still to answer. The last thing that
        it does before the server serves is a check.
        """
        while not self.passed:
            try:
                if await self._wait_once():
                    continue
            except DatabaseUnreachableError as error:
                self._tell_waiting(error)
            except ProductionDatabaseError as error:
                logger.critical("the server stops: %s", error)
                self.refusal = error
                self._stop()
                return
            except Exception:  # noqa: BLE001 - a wait that died would leave the server not ready for good
                logger.exception("not ready: a check, or the work on the storage, failed. Trying again")
            if not self.passed:
                self._check = None
                await asyncio.sleep(RETRY_S)

    async def _wait_once(self) -> bool:
        """Wait for the check in progress, or for a new one, and act on what it finds.

        Returns:
            Whether to go on at once: the server serves, or did its work on the storage, which takes a
            time in which the database may change, so that it is to be checked again.
        """
        # `start`, or a server that ended, may have left it under way. It is never begun twice.
        was_prepared = self._prepared and self._preparing is None
        preparing = self._preparing or self._begin_to_prepare(await self._next_check())
        ended = asyncio.wrap_future(preparing)
        try:
            await asyncio.wait([ended], timeout=FIRST_CHECK_S)
            if not preparing.done():
                self._tell_waiting(f"no answer within {FIRST_CHECK_S:g} s")
                await asyncio.wait([ended])
        except asyncio.CancelledError:
            # The server ends: not in the middle of what it does on the storage, unless that takes long.
            await asyncio.wait([ended], timeout=END_S)
            raise
        finally:
            ended.cancel()
        done = self._is_prepared(preparing)
        if done and was_prepared:
            self._say_passed()
        return done

    async def _next_check(self) -> _Check:
        """A check that passed: the one in progress, or a new one."""
        if self._check is None or self._check.given_up:
            self._stuck = [check for check in self._stuck if not check.result.done()]
            if len(self._stuck) >= STUCK_CHECKS:
                raise DatabaseUnreachableError("the checks that were given up have not ended")
            self._check = _Check(self._settings)
        check = self._check
        result = asyncio.wrap_future(check.result)
        try:
            await asyncio.wait([result], timeout=check.remaining_s)
            while check.makes_the_library and not check.result.done():
                # Another check would hang there too.
                self._tell_waiting(f"no answer within {CHECK_S:g} s")
                await asyncio.wait([result], timeout=RETRY_S)
            if not check.result.done():
                self._stuck.append(check)
                await asyncio.to_thread(check.give_up)
                raise DatabaseUnreachableError(f"no answer within {CHECK_S:g} s")
            check.result.result()
        finally:
            result.cancel()
        self._check = None
        return check

    def close(self) -> None:
        """End the check in progress, which changes nothing any more: the server has stopped."""
        if self._check is not None:
            self._check.give_up()

    def _begin_to_prepare(self, check: _Check) -> Future[bool]:
        """`_prepare`, in a thread that nothing has to wait for: not even the end of the process."""
        preparing: Future[bool] = Future()
        preparing.set_running_or_notify_cancel()
        run = partial(_run_into, preparing, partial(self._prepare, check))
        threading.Thread(target=run, name="pixano-storage-work", daemon=True).start()
        self._preparing, self._no_library = preparing, False
        return preparing

    def _prepare(self, check: _Check) -> bool:
        """Do the work on the storage, once, if the database is still the one that was checked."""
        same = check.database.is_same_file()
        check.database.close()
        if same and not self._prepared:
            self._on_passed()
            self._prepared = True
        return same

    def _is_prepared(self, preparing: Future[bool]) -> bool:
        """What `_prepare` found, once it has ended."""
        self._preparing = None
        same = preparing.result()
        if not same:
            self._tell_waiting("another file took its place, and is still to be checked")
        return same

    def _say_passed(self) -> None:
        self.passed = True
        if self._waiting_for:
            logger.info("ready: the production database is up to date, and the storage answers")

    def _tell_waiting(self, reason: object) -> None:
        self._no_library = isinstance(reason, _StorageUnreachableError)
        what = "the storage" if self.at_the_storage else "the production database"
        if what != self._waiting_for:
            logger.warning("not ready, waiting for %s: %s", what, reason)
        self._waiting_for = what


def _wait_until(until: float, work: Future[Any]) -> None:
    """Wait for a work until a time, by short waits: a signal that comes just as one begins is seen when it ends."""
    while not work.done() and (left := until - time.monotonic()) > 0:
        wait_for([work], timeout=min(left, 0.5))


def _run_into(result: Future[bool], work: Callable[[], bool]) -> None:
    try:
        result.set_result(work())
    except BaseException as error:  # noqa: BLE001 - for who asks for the result
        result.set_exception(error)
