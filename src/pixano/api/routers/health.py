# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Whether the app is alive, and whether it can serve: two questions, answered apart.

`GET /health/live` says that the process answers, and tests nothing else: what restarts a process
must not restart it because a database is down. `GET /health/ready` tests what the app depends on —
the storage of the library, and the production database — and answers 503, naming what is missing,
until all of it is there. Nothing is remembered from one call to the next: the app is ready again as
soon as what was missing is back. One thing is remembered: that the app checked the schema of its
database, and did its work on the storage, which it does once, when the database first answers
(`pixano.api.startup`).

The inference is asked too, and fails nothing: the app serves everything that needs no model
without it. An inference that does not answer is named under `degraded`, and the app stays ready.

`GET /health`, in `pixano.api.main`, stays what it was for the probes that call it: it tests
nothing.
"""

import asyncio
import logging
import threading
from concurrent.futures import Future
from functools import partial
from pathlib import Path
from typing import Annotated, Awaitable, Callable, Literal

import boto3
from botocore.config import Config
from fastapi import APIRouter, Depends, Request, Response, status
from pydantic import BaseModel
from s3path import S3Path

from pixano.api.settings import Settings, get_settings
from pixano.db import DatabaseNotReadyError, probe_schema


logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["Health"])

CHECK_TIMEOUT_S = 2.0
"""How long a dependency is given to answer before it counts as missing. The dependencies are
asked at once, so the readiness takes no longer than that to say what is missing, whatever a
dependency is stuck in. A probe that reads the answer, and not only whether one came, waits a
little longer."""

CLIENT_TIMEOUT_S = 2
"""The timeout handed to the clients that take one — PostgreSQL's connection, S3's connection and
read. It ends the thread of a check the readiness gave up on. psycopg takes no less than 2 s."""

OPTIONAL_CHECK_TIMEOUT_S = 0.5
"""How long a dependency the app serves without — the inference — is given to answer. It fails
nothing, so it must not hold the answer either: a probe that waits one second, as Kubernetes does
unless told otherwise, still gets its answer while the inference hangs."""

PROBE_THREADS = 4
"""How many checks of one dependency run at once, for the probes that call at the same moment."""


class _Threads:
    """The threads that the blocking checks of one dependency run in.

    Python waits for those of a `ThreadPoolExecutor` when the process ends, and a check may hang for good:
    nothing waits for these.
    """

    def __init__(self, name: str, maximum: int = PROBE_THREADS) -> None:
        self._name = name
        self._maximum = maximum
        self._running = 0
        self._waiting: dict[Future[object], Callable[[], object]] = {}
        self._lock = threading.Lock()

    def submit(self, check: Callable[[], object]) -> Future[object]:
        """Run a check as soon as a thread is free, unless it is cancelled by then.

        One that is cancelled is forgotten at once: a dependency may hang for days, and be probed all along.
        """
        result: Future[object] = Future()
        result.add_done_callback(self._forget)
        with self._lock:
            self._waiting[result] = check
            if self._running == self._maximum:
                return result
            self._running += 1
        try:
            threading.Thread(target=self._run, name=f"pixano-ready-{self._name}", daemon=True).start()
        except BaseException:
            with self._lock:
                self._running -= 1
            result.cancel()
            raise
        return result

    def _forget(self, result: Future[object]) -> None:
        with self._lock:
            self._waiting.pop(result, None)

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._waiting:
                    self._running -= 1
                    return
                result = next(iter(self._waiting))  # the oldest
                check = self._waiting.pop(result)
            if result.set_running_or_notify_cancel():
                try:
                    result.set_result(check())
                except BaseException as error:  # noqa: BLE001 - for who asks for the result
                    result.set_exception(error)


# A few per dependency, and none shared with the data routes: in the pool those fill, a check would wait
# for a thread past its time, and the readiness would name a dependency that answers. A check that hangs —
# a stale network mount, a name that does not resolve — keeps its thread until it ends, and no other: once
# a dependency holds all of its own, the next calls find it silent without starting one more, and the other
# dependency is still asked.
_STORAGE_THREADS = _Threads("storage")
_DATABASE_THREADS = _Threads("database")

# What a check that failed tells a client. The error itself goes to the log: a database's can name
# its host, its user, even a password in a mistyped URL, and this route is open to every probe.
LOG_SAYS_WHY = "the log of the app says why"
LIBRARY_DIRECTORY_MISSING = "the library directory is missing or cannot be reached"
LIBRARY_BUCKET_UNREACHABLE = f"the bucket of the library cannot be reached — {LOG_SAYS_WHY}"
STORAGE_NOT_PREPARED = "the storage answers, and what the app does there when it starts is not finished"
DATABASE_UNREACHABLE = f"the production database does not answer — {LOG_SAYS_WHY}"
DATABASE_NOT_CHECKED = "the production database answers, and its version is still to be checked"
DATABASE_NOT_THE_EXPECTED_ONE = f"the production database is not the one that the app started on — {LOG_SAYS_WHY}"
INFERENCE_UNREACHABLE = f"the default inference provider could not list its models — {LOG_SAYS_WHY}"


class LivenessResponse(BaseModel):
    """The process answers.

    Attributes:
        status: Always `ok`: a process that is not alive does not answer.
    """

    status: Literal["ok"] = "ok"


class DependencyCheck(BaseModel):
    """What one dependency of the app answered.

    Attributes:
        status: `ok` when it answered, `unavailable` when it did not, `not_configured` when the
            deployment does not use it — which is no failure.
        detail: Why it is unavailable, for an operator to read; None otherwise.
    """

    status: Literal["ok", "unavailable", "not_configured"]
    detail: str | None = None


class ReadinessChecks(BaseModel):
    """Each dependency of the app, by name.

    Attributes:
        storage: The library: a local directory that exists, or an S3 bucket that answers.
        database: The production database, on PostgreSQL or SQLite. Every deployment has one, so it is
            never `not_configured`.
        inference: The default inference provider, where one is connected. The app serves without
            it: it is reported, and never makes the app not ready.
    """

    storage: DependencyCheck
    database: DependencyCheck
    inference: DependencyCheck


class ReadinessResponse(BaseModel):
    """Whether the app can serve.

    Attributes:
        status: `ok` when the app can serve: the storage and the production database answered.
            `unavailable` otherwise.
        missing: The names of the dependencies the app cannot serve without and that did not
            answer, as `checks` names them. Empty when the app is ready.
        degraded: The names of the dependencies that did not answer and that the app serves
            without: what needs them fails, and nothing else. Today, the inference.
        checks: What each dependency answered.
    """

    status: Literal["ok", "unavailable"]
    missing: list[str]
    degraded: list[str]
    checks: ReadinessChecks


async def _checked(
    name: str,
    probe: Callable[[], Awaitable[object]],
    failed: str | Callable[[Exception], str],
    *,
    optional: bool = False,
) -> DependencyCheck:
    """What a dependency answers to its probe, within the time a check is given.

    An optional dependency is one the app serves without. It is given less time, and the log says
    `degraded` where it says `not ready` for the others.
    """
    timeout = OPTIONAL_CHECK_TIMEOUT_S if optional else CHECK_TIMEOUT_S
    consequence = "degraded" if optional else "not ready"
    try:
        await asyncio.wait_for(probe(), timeout)
    except asyncio.TimeoutError:
        logger.warning("%s: %s gave no answer within %g s", consequence, name, timeout)
        return DependencyCheck(status="unavailable", detail=f"no answer within {timeout:g} s")
    except Exception as error:  # noqa: BLE001 - whatever a dependency fails with, it is missing
        logger.warning("%s: %s: %s: %s", consequence, name, type(error).__name__, error)
        return DependencyCheck(status="unavailable", detail=failed if isinstance(failed, str) else failed(error))
    return DependencyCheck(status="ok")


def _in_thread(threads: _Threads, probe: Callable[..., object], *args: object) -> Callable[[], Awaitable[object]]:
    """A blocking probe, to run off the event loop, in a thread of its dependency.

    The thread is left to end on its own when the readiness gives up on it: waiting for it would
    hold the answer for as long as the dependency hangs.
    """
    return lambda: asyncio.wrap_future(threads.submit(partial(probe, *args)))


def _library_directory_exists(library_dir: Path) -> None:
    if not library_dir.is_dir():
        raise NotADirectoryError(f"{library_dir} is not a directory")


def _library_bucket_answers(settings: Settings, library_dir: S3Path) -> None:
    """Ask S3 for the bucket of the library: one `HeadBucket`, the cheapest call it must answer.

    A prefix that holds no object does not exist on S3, so an empty library has nothing to ask for
    under its own key: the bucket answering to the app's credentials is what proves the storage.
    The client is made for the call, with the app's credentials and short timeouts: boto3's defaults
    wait a minute for a connection, then try again.
    """
    client = boto3.client(
        "s3",
        endpoint_url=settings.aws_endpoint,
        region_name=settings.aws_region,
        aws_access_key_id=settings.aws_access_key,
        aws_secret_access_key=settings.aws_secret_key,
        config=Config(
            connect_timeout=CLIENT_TIMEOUT_S, read_timeout=CLIENT_TIMEOUT_S, retries={"total_max_attempts": 1}
        ),
    )
    client.head_bucket(Bucket=library_dir.bucket)


async def _storage(settings: Settings, *, prepared: bool) -> DependencyCheck:
    """Ask for the folder of the library, or for its bucket.

    Args:
        settings: The app's settings.
        prepared: Whether the app is done with what it does on the storage when it starts. Before that,
            it serves nothing from it.
    """
    library_dir = settings.library_dir
    if isinstance(library_dir, S3Path):
        probe = _in_thread(_STORAGE_THREADS, _library_bucket_answers, settings, library_dir)
        check = await _checked("the storage", probe, LIBRARY_BUCKET_UNREACHABLE)
    else:
        probe = _in_thread(_STORAGE_THREADS, _library_directory_exists, library_dir)
        check = await _checked("the storage", probe, LIBRARY_DIRECTORY_MISSING)
    if check.status == "ok" and not prepared:
        return DependencyCheck(status="unavailable", detail=STORAGE_NOT_PREPARED)
    return check


async def _database(settings: Settings, *, checked: bool) -> DependencyCheck:
    """Ask the production database for the version of its schema.

    An empty file that took the place of the database would answer anything less.

    Whether the worker installed the queue is not asked: the app serves everything but the jobs
    without it, and the job routes say so themselves.

    Args:
        settings: The app's settings.
        checked: Whether the app has checked the schema of the database, which it does as soon as the
            database answers. Before that, it does not know that it can serve from it.
    """
    probe = _in_thread(_DATABASE_THREADS, probe_schema, settings.database_url, CLIENT_TIMEOUT_S)
    check = await _checked(
        "the production database",
        probe,
        lambda error: (
            DATABASE_NOT_THE_EXPECTED_ONE if isinstance(error, DatabaseNotReadyError) else DATABASE_UNREACHABLE
        ),
    )
    if check.status == "ok" and not checked:
        return DependencyCheck(status="unavailable", detail=DATABASE_NOT_CHECKED)
    return check


async def _inference(settings: Settings) -> DependencyCheck:
    """Ask the default provider for its models: the one call every provider answers.

    The default provider is the one the inference routes use when a request names none. The app
    serves without it, so the check is optional: it is reported, and decides nothing.
    """
    name = settings.default_inference_provider
    provider = settings.inference_providers.get(name) if name else None
    if provider is None:
        return DependencyCheck(status="not_configured")
    return await _checked(
        f"the inference provider {name}", lambda: provider.list_models(), INFERENCE_UNREACHABLE, optional=True
    )


def _did_not_answer(check: DependencyCheck) -> bool:
    return check.status == "unavailable"


@router.get("/live", operation_id="health_live")
async def health_live() -> LivenessResponse:
    """Tell that the process is alive. It tests nothing else.

    Answered on the event loop, without a thread of the pool the data routes share: it answers
    as long as the loop turns, however busy the app is.
    """
    return LivenessResponse()


@router.get(
    "/ready",
    operation_id="health_ready",
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ReadinessResponse,
            "description": "A dependency the app cannot serve without did not answer: `missing` names it.",
        }
    },
)
async def health_ready(
    request: Request, settings: Annotated[Settings, Depends(get_settings)], response: Response
) -> ReadinessResponse:
    """Tell whether the app can serve: test what it depends on, and name what is missing.

    The storage of the library and the production database are always tested. The inference is asked
    too, where the app is connected to one, and never fails the readiness: the app serves everything
    that needs no model without it. An inference that does not answer is named under `degraded`.
    """
    startup = request.app.state.database_startup
    storage, database, inference = await asyncio.gather(
        _storage(settings, prepared=not startup.at_the_storage),
        _database(settings, checked=startup.passed or startup.at_the_storage),
        _inference(settings),
    )
    checks = ReadinessChecks(storage=storage, database=database, inference=inference)
    missing = [name for name, check in (("storage", storage), ("database", database)) if _did_not_answer(check)]
    degraded = ["inference"] if _did_not_answer(inference) else []
    if missing:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(
        status="unavailable" if missing else "ok", missing=missing, degraded=degraded, checks=checks
    )
