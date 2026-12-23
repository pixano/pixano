# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What a server checks of its production database when it starts, or once the database answers.

A server that starts on a database that `pixano init` has not set up, or has not brought to the
version of this release, stops and names the command. A database that does not answer is neither: the
server stays alive, not ready, asks again until it answers, and makes the same check then (ARCH-7).

Until that check has passed, the server may still have to stop: it answers no route of the API, not
even one that reads, since opening a dataset of an older layout upgrades it.
"""

import asyncio
import logging
import signal
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from concurrent.futures import wait as wait_for
from contextlib import contextmanager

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
"""How long a server that starts waits for its database, before it is live without it."""

LOCK_WAIT_S = 5.0
"""How long a check waits for a lock that another process holds on the database."""

CHECK_S = 15.0
"""How long a check may take in all, before the server gives it up and makes another: a connection can
stall for good while a new one is answered."""

STUCK_CHECKS = 4
"""How many checks that were given up, and that nothing could end, may be left behind at once."""

DATABASE_NOT_CHECKED_YET = (
    "the production database does not answer: the server waits for it, and nothing was read or written"
)


_REPLACED = "another file took its place, and is still to be checked"


def stop_process() -> None:
    """Stop this server the way its supervisor would: Uvicorn ends its requests, then the process."""
    signal.raise_signal(signal.SIGTERM)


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
            # Left open: the file of the database stays known until the server serves (`DatabaseStartup.serve`).
            self.result.set_result(None)
            if self.given_up:
                self.database.close()

    def _check(self) -> None:
        """Check the schema, then set up the default library where it never was (ARCH-63)."""
        check_schema(self.database, self._settings.data_dir, wait_s=LOCK_WAIT_S)
        library_dir = self._settings.default_library_dir
        if library_dir is None:
            return
        try:
            set_up_default_library(self.database, library_dir, wait_s=LOCK_WAIT_S, making=self._still_wanted)
        except OSError as error:
            raise DatabaseNotReadyError(f"the folder of the library cannot be made: {error}") from error

    @contextmanager
    def _still_wanted(self) -> Iterator[None]:
        with self._making:
            if self.given_up:
                raise DatabaseUnreachableError("the server no longer waits for this check")
            yield


class DatabaseStartup:
    """What a server makes of its production database before it serves.

    Attributes:
        passed: Whether the database was checked and passed. Until then the server is not ready.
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
        self._waiting = False
        self._check: _Check | None = None
        self._checked: Database | None = None
        self._stuck: list[_Check] = []

    def start(self) -> None:
        """Check the database, for a bounded time: `serve` and `wait` take over from there.

        A database can take the connection and answer nothing: a table or a file that another process
        locks, a pooler whose own database is down. The server must be live all the same (API-89).

        Raises:
            DatabaseNotReadyError: The database, or the default library, cannot serve this release.
        """
        self._check = _Check(self._settings)
        wait_for([self._check.result], timeout=FIRST_CHECK_S)
        if not self._check.result.done():
            self._tell_waiting(f"no answer within {FIRST_CHECK_S:g} s")
            return
        try:
            self._check.result.result()
        except DatabaseUnreachableError as error:
            self._tell_waiting(error)
        else:
            self._pass(self._check)
            self._check = None

    def serve(self) -> bool:
        """Tell whether the server that now begins to serve is ready. If not, it is to `wait`.

        Any time may have passed since `start`: on SQLite, a file that is no longer the one that was
        checked counts for nothing.
        """
        if self.passed and self._checked is not None:
            if not self._checked.is_same_file():
                self.passed = False
                self._tell_waiting(_REPLACED)
            self._checked.close()
        return self.passed

    async def wait(self) -> None:
        """Check again until the database answers, and stop the server if it is then refused.

        It begins with the check that `start` left, if that one is still to answer.
        """
        while not self.passed:
            try:
                await self._wait_once()
            except DatabaseUnreachableError as error:
                self._tell_waiting(error)
            except ProductionDatabaseError as error:
                logger.critical("the server stops: %s", error)
                self.refusal = error
                self._stop()
                return
            except Exception:  # noqa: BLE001 - a wait that died would leave the server not ready for good
                logger.exception("the production database could not be checked, trying again")
            if not self.passed:
                self._check = None
                await asyncio.sleep(RETRY_S)

    async def _wait_once(self) -> None:
        """Wait for the check in progress, or for a new one, and act on what it finds."""
        if self._check is None or self._check.given_up:
            self._stuck = [check for check in self._stuck if not check.result.done()]
            if len(self._stuck) >= STUCK_CHECKS:
                raise DatabaseUnreachableError("the checks that were given up have not ended")
            self._check = _Check(self._settings)
        check = self._check
        result = asyncio.wrap_future(check.result)
        try:
            await asyncio.wait([result], timeout=check.remaining_s)
            if not check.result.done():
                self._stuck.append(check)
                await asyncio.to_thread(check.give_up)
                raise DatabaseUnreachableError(f"no answer within {CHECK_S:g} s")
            check.result.result()
        finally:
            result.cancel()
        passing = asyncio.create_task(asyncio.to_thread(self._pass, check))
        try:
            await asyncio.shield(passing)
        except asyncio.CancelledError:
            # The server ends: not in the middle of what it does on the storage.
            await passing
            raise

    def close(self) -> None:
        """End the check in progress, which changes nothing any more: the server has stopped."""
        if self._check is not None:
            self._check.give_up()
        if self._checked is not None:
            self._checked.close()

    def _pass(self, check: _Check) -> None:
        """Do what the storage needs, then serve, if the database is still the one that was checked."""
        self._checked = check.database
        try:
            for step in (self._on_passed, self._say_passed):
                if not check.database.is_same_file():
                    self._tell_waiting(_REPLACED)
                    return
                step()
        finally:
            # On SQLite the file stays open until `serve`: nobody else then has its number.
            if not (self.passed and check.database.is_sqlite):
                check.database.close()

    def _say_passed(self) -> None:
        self.passed = True
        if self._waiting:
            logger.info("the production database answers, and is up to date")

    def _tell_waiting(self, reason: object) -> None:
        if not self._waiting:
            logger.warning("not ready, waiting for the production database: %s", reason)
        self._waiting = True
