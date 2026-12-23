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
from collections.abc import Callable
from concurrent.futures import Future
from concurrent.futures import wait as wait_for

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

DATABASE_NOT_CHECKED_YET = (
    "the production database does not answer: the server waits for it, and nothing was read or written"
)


def stop_process() -> None:
    """Stop this server the way its supervisor would: Uvicorn ends its requests, then the process."""
    signal.raise_signal(signal.SIGTERM)


class DatabaseStartup:
    """The one check of the production database that a server makes.

    Attributes:
        database: The production database.
        passed: Whether the check was made and passed. Until then the server is not ready.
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

        Raises:
            DatabaseNotReadyError: The URL of the database cannot be read.
        """
        self.database = Database(settings.database_url)
        self.passed = False
        self.refusal: ProductionDatabaseError | None = None
        self._settings = settings
        self._stop = stop
        self._on_passed = on_passed
        self._waiting = False
        self._attempt: Future[bool]

    def start(self) -> None:
        """Check the database, for a bounded time: `wait` takes over a check that is not done by then.

        A database can take the connection and answer nothing: a table or a file that another process
        locks, a pooler whose own database is down. The server must be live all the same (API-89).

        Raises:
            DatabaseNotReadyError: The database, or the default library, cannot serve this release.
        """
        self._attempt = self._begin_check()
        wait_for([self._attempt], timeout=FIRST_CHECK_S)
        if not self._attempt.done():
            self._tell_waiting(f"no answer within {FIRST_CHECK_S:g} s")
        elif self._attempt.result():
            self._pass()

    def _begin_check(self) -> "Future[bool]":
        """Check in a thread of its own, which keeps neither the server nor its end waiting."""
        attempt: Future[bool] = Future()
        attempt.set_running_or_notify_cancel()  # a check that has begun cannot be cancelled

        def run() -> None:
            try:
                attempt.set_result(self._check())
            except BaseException as error:  # noqa: BLE001 - for who asks for the result
                attempt.set_exception(error)

        threading.Thread(target=run, name="pixano-database-check", daemon=True).start()
        return attempt

    def _check(self) -> bool:
        """Check the database, then set up the default library where it never was (ARCH-63).

        Returns:
            Whether the database answered, and passed.

        Raises:
            DatabaseNotReadyError: The database, or the default library, cannot serve this release.
        """
        try:
            check_schema(self.database, self._settings.data_dir)
            library_dir = self._settings.default_library_dir
            if library_dir is not None:
                set_up_default_library(self.database, library_dir)
        except DatabaseUnreachableError as error:
            self._tell_waiting(error)
            return False
        except OSError as error:
            raise DatabaseNotReadyError(f"the folder of the library cannot be made: {error}") from error
        return True

    def _tell_waiting(self, reason: object) -> None:
        if not self._waiting:
            logger.warning("not ready, waiting for the production database: %s", reason)
        self._waiting = True

    def _pass(self) -> None:
        self._on_passed()
        self.passed = True
        if self._waiting:
            logger.info("the production database answers, and is up to date")

    async def wait(self) -> None:
        """Check again until the database answers, and stop the server if it is then refused.

        It begins with the check that `start` left, if that one is still to answer.
        """
        attempt = self._attempt
        while True:
            try:
                if await asyncio.wrap_future(attempt):
                    await asyncio.to_thread(self._pass)
                    return
            except ProductionDatabaseError as error:
                logger.critical("the server stops: %s", error)
                self.refusal = error
                self._stop()
                return
            except Exception:  # noqa: BLE001 - a wait that died would leave the server not ready for good
                logger.exception("the production database could not be checked, trying again")
            await asyncio.sleep(RETRY_S)
            attempt = self._begin_check()
