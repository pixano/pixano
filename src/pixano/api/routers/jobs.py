# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""REST endpoints for the processing job queue."""

import asyncio
import uuid
from typing import Annotated, Any, AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from pixano.api import jobs
from pixano.api.jobs.events import EventBroker, SentWindow, read_since
from pixano.api.routers._deps import catalogue_dep, get_dataset_dep
from pixano.api.settings import Settings, get_settings
from pixano.db import Catalogue


router = APIRouter(prefix="/jobs", tags=["Jobs"])

MAX_LISTED_JOBS = 200
MAX_LISTED_ITEMS = 1000


class SubmitJobRequest(BaseModel):
    """What the interface sends to start a job.

    Attributes:
        kind: Which processing to run. Checked against what a worker has declared it can do.
        dataset_id: The dataset to run it on.
        params: Parameters of the kind, checked against the schema the kind published. How
            the work gets split lives in here, since splitting is the kind's business.
    """

    kind: str = Field(min_length=1)
    dataset_id: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)


class JobKindResponse(BaseModel):
    """A kind a worker has declared, and the shape of its parameters."""

    name: str
    params_schema: dict[str, Any]


class JobResponse(BaseModel):
    """A job as the interface sees it.

    Attributes:
        done_tasks: Tasks attempted so far, with how far the running chunks got — the progress
            bar.
        produced: Tasks that gave a result.
        skipped: Tasks the kind does not apply to, such as a record without an image for an
            image job, or that an earlier job already processed. Not a failure.
        quarantined: Tasks that failed, readable one by one from the quarantine endpoint.
        error: Why the job failed, when it did: its own failure — planning — or the first of
            its chunks that failed. Carries at least a `reason`.
        cancel_requested: Someone asked the job to stop. Until its state says `cancelled`, the
            chunks in flight are finishing — an interface should say so rather than leave the
            job looking as if the request had been lost.
        finalizing: The job's work is done and its closing step runs — an index being built
            over every vector it wrote, for one. Its bar is full but it is not `done` yet: an
            interface should say so.
    """

    id: str
    kind: str
    dataset: str
    state: str
    total_tasks: int
    done_tasks: int
    produced: int
    skipped: int
    quarantined: int
    cancel_requested: bool
    error: dict[str, Any] | None
    created_at: str
    finalizing: bool

    @classmethod
    def of(cls, record: jobs.JobRecord) -> "JobResponse":
        """Render a job record for the wire."""
        return cls(
            id=record.id,
            kind=record.kind,
            dataset=record.dataset,
            state=record.state,
            total_tasks=record.total_tasks,
            done_tasks=record.done_tasks,
            produced=record.produced,
            skipped=record.skipped,
            quarantined=record.quarantined,
            cancel_requested=record.cancel_requested,
            error=record.error,
            created_at=record.created_at.isoformat(),
            finalizing=record.finalizing,
        )


class QuarantinedItemResponse(BaseModel):
    """An item a job could not process."""

    item_id: str
    reason: str
    detail: dict[str, Any] | None
    created_at: str


def _connect(settings: Settings):
    """Open a connection to the queue, or answer 503.

    The queue is absent whenever pixano-worker has never started — it owns the schema. That
    is a deployment state, not a client error and not a bug, so it deserves a 503 naming the
    missing component rather than a 500.
    """
    try:
        return jobs.connect(settings.queue_url)
    except jobs.QueueUnavailableError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error


@router.get("/kinds", operation_id="list_job_kinds")
def list_job_kinds(settings: Annotated[Settings, Depends(get_settings)]) -> list[JobKindResponse]:
    """List what the running workers declare they can execute.

    Empty means no worker has started, or none carries any kind — in both cases nothing can
    be submitted, and the interface should say so rather than offer a choice that will fail.
    """
    with _connect(settings) as conn:
        try:
            kinds = jobs.available_kinds(conn)
        except jobs.QueueUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
    return [JobKindResponse(name=name, params_schema=schema) for name, schema in kinds.items()]


@router.post("", status_code=202, operation_id="submit_job")
def submit_job(
    request: SubmitJobRequest,
    settings: Annotated[Settings, Depends(get_settings)],
    catalogue: Annotated[Catalogue, Depends(catalogue_dep)],
) -> JobResponse:
    """Record a job request. The worker splits it and runs it.

    The dataset is resolved here so that a wrong identifier is a 404 now rather than a job
    that fails once queued.
    """
    get_dataset_dep(request.dataset_id, catalogue)

    with _connect(settings) as conn:
        try:
            record = jobs.submit(conn, kind=request.kind, dataset_id=request.dataset_id, params=request.params)
        except jobs.UnknownKindError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except jobs.InvalidParamsError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except jobs.QueueUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
    return JobResponse.of(record)


@router.get("", operation_id="list_jobs")
def list_jobs(
    settings: Annotated[Settings, Depends(get_settings)],
    limit: Annotated[int, Query(ge=1, le=MAX_LISTED_JOBS)] = jobs.DEFAULT_LISTED_JOBS,
) -> list[JobResponse]:
    """List jobs, most recent first."""
    with _connect(settings) as conn:
        try:
            records = jobs.list_jobs(conn, limit)
        except jobs.QueueUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
    return [JobResponse.of(record) for record in records]


# The event types a stream can carry. An unknown name is refused rather than ignored:
# `types=stat` would otherwise yield a silent stream, and silence is the worst diagnostic.
_EVENT_TYPES = frozenset({"state", "progress"})

# A periodic SSE comment, so that network intermediaries do not close a stream they believe
# idle, and to detect a client that left.
_KEEPALIVE_S = 15.0


def _last_event_id(request: Request) -> int:
    """Where to resume, from what the client says it already received."""
    raw = request.headers.get("last-event-id", "")
    try:
        return max(0, int(raw))
    except ValueError:
        return 0


async def _stream(
    broker: EventBroker,
    database_url: str,
    job_id: str | None,
    types: frozenset[str] | None,
    after_id: int,
) -> AsyncIterator[str]:
    """Serve one stream: catch up, then follow.

    The order matters. Subscribing *before* reading the backlog is what closes the gap: an
    event committed between the two is held in the queue rather than lost, and the set of
    identifiers already sent drops the duplicate.

    Duplicates are dropped by identifier, never by order. Identifiers are handed out before
    commit, so a live event can arrive with an identifier below the last one sent; a filter on
    "greater than the last" threw it away — for a state event, for good (independent review,
    D2). The window forgets identifiers too old to arrive late, so a stream open for days
    does not grow with every event it ever sent.
    """
    async with broker.subscribe(job_id, types) as subscriber:
        sent = SentWindow()
        if job_id is not None:
            for event in await read_since(database_url, job_id, after_id):
                sent.mark(event.id)
                yield event.to_sse()

        while True:
            if subscriber.dropped:
                # Its queue overflowed and events were lost. Ending the stream is what makes the
                # browser reconnect and catch up; kept open, it would go on silently missing them.
                return
            try:
                event = await asyncio.wait_for(subscriber.queue.get(), timeout=_KEEPALIVE_S)
            except asyncio.TimeoutError:
                # asyncio.TimeoutError is the built-in TimeoutError only from Python 3.11, and
                # the project supports 3.10: catching the built-in there would let the exception
                # through and kill the stream at the first silence.
                yield ": keepalive\n\n"
                continue
            if sent.already_sent(event.id):
                continue
            sent.mark(event.id)
            yield event.to_sse()


def _require_job_id(job_id: str) -> None:
    """Refuse a malformed identifier before the stream opens.

    The schema types identifiers as uuid. Inside the stream the query fails after the headers
    are sent — a 200 that breaks, and a traceback in the log — so the check is made here.
    """
    try:
        uuid.UUID(job_id)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=f"unknown job: {job_id}") from error


def _events_response(request: Request, settings: Settings, job_id: str | None, types) -> StreamingResponse:
    """Build an SSE response, or refuse when no queue is configured."""
    if job_id is not None:
        _require_job_id(job_id)
    broker: EventBroker | None = getattr(request.app.state, "job_events", None)
    if broker is None or not broker.enabled or settings.queue_url is None:
        raise HTTPException(status_code=503, detail="no job queue is configured")
    return StreamingResponse(
        _stream(broker, settings.queue_url, job_id, types, _last_event_id(request)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _requested_types(types: str | None) -> frozenset[str] | None:
    """Read the `types` filter, or None for everything.

    A job emits one progress event per chunk, so a client watching every job at once should
    say what it wants. Asking for nothing means asking for all of it.
    """
    if types is None:
        return None
    wanted = {name.strip() for name in types.split(",") if name.strip()}
    unknown = wanted - _EVENT_TYPES
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"unknown event types: {', '.join(sorted(unknown))} — "
            f"accepted values: {', '.join(sorted(_EVENT_TYPES))}",
        )
    return frozenset(wanted) if wanted else None


@router.get("/events", operation_id="stream_job_events")
async def stream_job_events(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    types: Annotated[str | None, Query(description="Comma-separated event types to keep.")] = None,
) -> StreamingResponse:
    """Follow every job at once.

    A list view wants state changes to stay current, and progress only if it draws bars; both
    are one connection, because browsers allow very few concurrent ones per host and a stream
    per running job would starve the rest of the application.
    """
    return _events_response(request, settings, None, _requested_types(types))


@router.get("/{job_id}/events", operation_id="stream_one_job_events")
async def stream_one_job_events(
    job_id: str, request: Request, settings: Annotated[Settings, Depends(get_settings)]
) -> StreamingResponse:
    """Follow one job, progress included.

    A client that reconnects sends `Last-Event-ID` and resumes exactly where it stopped:
    the missed events are read from the table before the stream goes live.
    """
    return _events_response(request, settings, job_id, None)


@router.get("/{job_id}", operation_id="get_job")
def get_job(job_id: str, settings: Annotated[Settings, Depends(get_settings)]) -> JobResponse:
    """Read one job."""
    with _connect(settings) as conn:
        try:
            record = jobs.get(conn, job_id)
        except jobs.JobNotFoundError as error:
            raise HTTPException(status_code=404, detail=f"unknown job: {job_id}") from error
        except jobs.QueueUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
    return JobResponse.of(record)


@router.get("/{job_id}/quarantine", operation_id="list_job_quarantine")
def list_job_quarantine(
    job_id: str,
    settings: Annotated[Settings, Depends(get_settings)],
    limit: Annotated[int, Query(ge=1, le=MAX_LISTED_ITEMS)] = 100,
) -> list[QuarantinedItemResponse]:
    """List the items a job set aside, and why.

    A quarantine nobody can read back is no better than dropping the items silently.
    """
    with _connect(settings) as conn:
        try:
            items = jobs.quarantine(conn, job_id, limit)
        except jobs.JobNotFoundError as error:
            raise HTTPException(status_code=404, detail=f"unknown job: {job_id}") from error
        except jobs.QueueUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
    return [
        QuarantinedItemResponse(
            item_id=item.item_id, reason=item.reason, detail=item.detail, created_at=item.created_at.isoformat()
        )
        for item in items
    ]


@router.post("/{job_id}/cancel", operation_id="cancel_job")
def cancel_job(job_id: str, settings: Annotated[Settings, Depends(get_settings)]) -> JobResponse:
    """Ask for a job to stop.

    Pending chunks leave the queue at once; running ones are left to their worker, which
    stops before its next chunk.
    """
    with _connect(settings) as conn:
        try:
            record = jobs.cancel(conn, job_id)
        except jobs.JobNotFoundError as error:
            raise HTTPException(status_code=404, detail=f"unknown job: {job_id}") from error
        except jobs.QueueUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
    return JobResponse.of(record)


@router.post("/{job_id}/retry", operation_id="retry_job")
def retry_job(job_id: str, settings: Annotated[Settings, Depends(get_settings)]) -> JobResponse:
    """Run a job that ended in error or cancellation again, from where it stopped.

    Completed chunks keep their results; the others go back to the queue.
    """
    with _connect(settings) as conn:
        try:
            record = jobs.retry(conn, job_id)
        except jobs.JobNotFoundError as error:
            raise HTTPException(status_code=404, detail=f"unknown job: {job_id}") from error
        except jobs.JobNotRetryableError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except jobs.QueueUnavailableError as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
    return JobResponse.of(record)
