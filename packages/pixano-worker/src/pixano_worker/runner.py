# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The worker's execution loop.

Two duties, in this order on every turn: split the jobs waiting to be split, then consume chunks.
Planning goes first because a job that has not been split has no chunk to claim — otherwise a
lone worker could sleep in front of pending work.

Cancellation is checked before each chunk, and heard by a running one through its keeper: a kind
whose chunk runs long — many calls one after the other — stops between two steps of its work, before writing
anything (`ChunkCancelled`). A chunk is still the atomic unit: nothing it computed is kept.

The loop is asynchronous, the job kinds' code is not. `plan`, `process`, `write` and `finalize`
are ordinary functions — that is the published contract, and LanceDB reads and writes are
blocking anyway. So they go to a thread; the loop keeps for itself what benefits from being
asynchronous: the database, the delays and the lease. A kind's thread holds no connection: what
it asks of the history of the runs — which of its requests an earlier job processed —, the loop
answers on the chunk's connection (`_ChunkConnection`), and what it listed as processed, the loop
records when the chunk's attempt ends (JOB-165).
"""

import asyncio
import logging
import threading
import time
import traceback
from collections import OrderedDict, defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from collections.abc import Set as AbstractSet
from contextlib import asynccontextmanager, contextmanager
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from pixano.datasets import Dataset
from pixano.datasets.utils.errors import DatasetBusyError, DatasetReplacedError

from . import history, queue
from .history import ProcessedLookup
from .kinds import Chunk, JobKind, JobParams, Outcome, Registry, TransientError
from .media import MediaResolver
from .progress import JOB_CANCELLED, NOT_AWAITED, TAKEN_OVER, ChunkCancelled, ChunkProgress
from .reader import NO_HISTORY, JobReader
from .schema import SCHEMA_NAME
from .threads import TimeLimitExceeded, WorkerThreads
from .writer import JobWriter


log = logging.getLogger("pixano-worker")

# What an unreachable database raises: connection dropped, server restarted, pool with no
# connection available. Nothing a job kind does itself — only access to the queue, and to the
# history of the runs, which lets a lost connection alone out (`history.connection_lost`): its
# writes survive every other error, and a kind's lookup of it, which the loop answers on the
# chunk's connection, raises any other as `history.HistoryLookupError`, which fails the chunk. A
# lost connection there leaves the chunk to its lease, as on any outage (JOB-24).
DATABASE_UNAVAILABLE = (psycopg.OperationalError, psycopg.InterfaceError)

# Spacing of the attempts when the database stops answering. Capped low, like the listener on
# the application side: a PostgreSQL restart lasts a few seconds, and a worker that comes back
# quickly resumes the work where it left it.
OUTAGE_BACKOFF_S = (1.0, 2.0, 5.0, 10.0)

# The time left to in-flight chunks to finish when the worker is stopped. Below the delay docker
# grants before killing the process (the compose's stop_grace_period), so that the chunks that
# did not finish in time are handed back to the queue rather than abandoned to their lease.
SHUTDOWN_GRACE_S = 30.0

# Pause after an unexpected exception in a loop turn: short, because the next turn has every
# chance of passing, and non-zero so that a fault that repeats does not fill the log.
UNEXPECTED_ERROR_PAUSE_S = 1.0

# A fault that repeats on every turn is logged with its traceback the first time, then once
# every N occurrences: the log says it persists, without a traceback per second.
UNEXPECTED_ERROR_LOG_EVERY = 60

# That many failures in a row — one minute, with the pause above — and the worker stops cleanly
# in error: a fault that does not pass in one minute will not pass in one hour, and a fresh
# process, relaunched by the restart policy, stands a better chance than one more turn. The
# in-flight chunks get their grace, then are handed back, as on any stop.
UNEXPECTED_ERROR_LIMIT = 60

# Beyond this delay, the queue is re-examined even with nothing new to do there: this is what
# hands the expired leases of a dead worker back to a busy worker, not only to an idle one.
RECLAIM_INTERVAL_S = 30.0

# How long a job whose dataset was busy at planning waits before it is planned again. A dataset
# is busy for the length of one write by someone else — a person's save, another worker's chunk —
# or of an import. Long enough not to meet the same write again at once, short next to the job
# itself.
PLANNING_RETRY_DELAY = timedelta(seconds=2)

# Writes to a same dataset go one at a time: a chunk's `write`, and a job's `prepare` at
# planning. Several chunks of a dataset run at the same time, and LanceDB is not made for
# concurrent writes on a same table. The lock is a thread lock: both run in a thread.
#
# It lives at module level, so renewing the thread pool cannot release it: a write that never
# returns — storage that stopped answering — holds it until the process ends. Every wait for it
# is therefore bounded (`_holding_write_lock`), so that no chunk waits on it for good. Other
# datasets' writes never wait on it, but that dataset's chunks still take a worker slot each
# while they wait (backend-processing §18).
_write_locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)
_write_locks_guard = threading.Lock()

# How long planning waits for this worker's other writes to its dataset before it postpones the
# job, as when someone else is writing it. The loop waits for planning within its turn — no
# claim, no recovery of expired leases meanwhile —, so the wait is short: giving up costs only
# the postponement, `PLANNING_RETRY_DELAY`, after which the job is planned again. Ten seconds
# outlast a chunk's write for each of the default four chunks in flight (`DEFAULT_CONCURRENCY`),
# and a compaction, under a second at 30,000 rows (backend-processing §12). A write waiting out a
# person's save holds the lock up to half a minute (`CHUNK_DATASET_BUSY_WAIT_S`): the planning is
# postponed then, and tried again.
PLANNING_WRITE_LOCK_WAIT_S = 10.0

# How long a chunk waits for this worker's other writes to its dataset before it is handed back
# as after a transient failure. Far longer than planning's wait: giving up spends one of the
# chunk's attempts (`queue.MAX_ATTEMPTS`), and the chunk holds no lock while it waits, only its own
# slot. Five minutes outlast every write queued ahead of it, and stay far below the chunk's time
# limit (`DEFAULT_CHUNK_TIMEOUT_S`, half an hour): a chunk behind a write that hangs is handed back,
# and its thread freed, instead of waiting that whole limit out, five times, and staying stuck on
# the lock for good.
CHUNK_WRITE_LOCK_WAIT_S = 300.0

# How long a chunk's write waits for another process writing its dataset — a person's save, a
# few tenths of a second, which the dataset's own lock refuses rather than queues — before the
# chunk is handed back as after a transient failure. Its result is in memory, and its inference
# is the costly part: thrown away for a save, it would be computed again. Past half a minute, the
# dataset is held by something longer — an import —, and the chunk waits its turn in the queue
# rather than in one of the worker's slots.
CHUNK_DATASET_BUSY_WAIT_S = 30.0
# How often the write is tried again meanwhile.
CHUNK_DATASET_BUSY_RETRY_S = 1.0

# How long the loop waits for a planning — the split, then the preparation — before it fails the
# job. Planning reads the identifiers it splits, asks the inference whether it serves the job's
# model and which checkpoint it loaded — two questions bounded by their own timeout —, waits at
# most `PLANNING_WRITE_LOCK_WAIT_S` for the dataset, and prepares it. Not measured: a ceiling
# rather than an estimate, set far above that work, so that only a planning stuck in its reads or
# in `prepare` — storage that stopped answering, a kind's bug — reaches it, and the loop's turn,
# which it holds, is given back.
PLANNING_TIMEOUT_S = 600.0

# What a job whose planning outlasted `PLANNING_TIMEOUT_S` says it failed for.
PLANNING_TIMED_OUT = "planning exceeded its time limit"


@lru_cache(maxsize=1)
def default_threads() -> WorkerThreads:
    """The pool for the calls that do not supply one — the tests, and the sequential form of the runner."""
    return WorkerThreads.for_concurrency(1)


def _write_lock(dataset_id: str) -> threading.Lock:
    with _write_locks_guard:
        return _write_locks[dataset_id]


@contextmanager
def _holding_write_lock(dataset_id: str, wait_s: float, busy: Callable[[str], Exception]) -> Iterator[None]:
    """Hold this worker's write lock of a dataset, waiting for it at most `wait_s`.

    Args:
        dataset_id: The dataset to write.
        wait_s: How long to wait for the lock.
        busy: Builds the exception raised when the lock is not free in time: what a dataset kept
            busy means is the caller's to say — a planning postponed, a chunk handed back.

    Raises:
        Exception: The one `busy` builds, when another write of this worker on the dataset held
            the lock beyond `wait_s` — a long one, or one that hangs.
    """
    lock = _write_lock(dataset_id)
    if not lock.acquire(timeout=wait_s):
        raise busy(
            f"this worker's write lock of dataset '{dataset_id}' was not free within {wait_s:g} s: "
            "another of its writes there is long, or hangs"
        )
    try:
        yield
    finally:
        lock.release()


def _write_past_saves(write: Callable[[], None]) -> None:
    """Write, trying again while another process writes the dataset; past the wait, hand the chunk back.

    A kind's `write` is idempotent, so trying it again after a refusal halfway is a replay.

    Raises:
        TransientError: The dataset stayed busy past `CHUNK_DATASET_BUSY_WAIT_S`.
    """
    deadline = time.monotonic() + CHUNK_DATASET_BUSY_WAIT_S
    while True:
        try:
            write()
            return
        except DatasetReplacedError:
            # Written through a dataset recreated underneath: waiting changes nothing.
            raise
        except DatasetBusyError as error:
            if time.monotonic() >= deadline:
                raise TransientError(str(error)) from error
            time.sleep(CHUNK_DATASET_BUSY_RETRY_S)


class PlanningAbandoned(RuntimeError):
    """The loop stopped waiting for this planning: its `prepare` must not start any more."""


# The job stays in `planning` while it is split: it is the lease that reserves it, not a state
# change. A planner that dies lets its lease expire, and the job becomes claimable again —
# instead of staying "running" with no chunk, which no recovery saw.
CLAIM_PLANNING = f"""
UPDATE {SCHEMA_NAME}.jobs SET planning_until = now() + %s, updated_at = now()
WHERE id = (
    SELECT id FROM {SCHEMA_NAME}.jobs
    WHERE state = 'planning' AND cancel_requested_at IS NULL
      AND (planning_until IS NULL OR planning_until < now())
    ORDER BY created_at
    FOR UPDATE SKIP LOCKED
    LIMIT 1
)
RETURNING id, kind, dataset, params
"""

REFRESH_PLANNING = f"""
UPDATE {SCHEMA_NAME}.jobs SET planning_until = now() + %s
WHERE id = %s AND state = 'planning'
"""

INSERT_CHUNKS = f"""
INSERT INTO {SCHEMA_NAME}.job_chunks (job_id, seq, payload, task_count, weight)
SELECT %s, chunk.seq, chunk.payload, chunk.task_count, chunk.weight
FROM unnest(%s::int[], %s::jsonb[], %s::int[], %s::float8[]) AS chunk(seq, payload, task_count, weight)
"""

# The final chunk of a kind that finalizes, recorded with the others but waiting: it joins the
# queue once they are all done (`queue.RELEASE_FINAL`). Last in rank, with no task.
INSERT_FINAL_CHUNK = f"""
INSERT INTO {SCHEMA_NAME}.job_chunks (job_id, seq, task_count, final, state)
VALUES (%s, %s, 0, true, 'waiting')
"""

# Finishing the planning only applies to a job still being planned. Two planners can overlap —
# the first too slow, its lease taken over by a second: the update locks the row, the second
# waits, then no longer finds the job in `planning` and gives up instead of doubling the
# chunks.
FINISH_PLANNING = f"""
UPDATE {SCHEMA_NAME}.jobs
SET state = 'pending', total_tasks = %s, planning_until = NULL, updated_at = now()
WHERE id = %s AND state = 'planning'
RETURNING id
"""

FAIL_JOB = f"""
UPDATE {SCHEMA_NAME}.jobs SET state = 'error', error = %s, planning_until = NULL, updated_at = now()
WHERE id = %s AND state = 'planning'
RETURNING id
"""

# Taken first by a settlement, so that no chunk of the job is counted done between the
# statements it reads the job's chunks with: `finish` counts a chunk done under this same lock
# (`queue.ADVANCE_JOB`). Read committed, each statement sees what committed before it, so without
# it a release check that saw a chunk still running, then a settlement that saw it done, settled
# the job without its final chunk — the two last chunks of a job finishing together. NO KEY
# UPDATE, as `queue.ADVANCE_JOB` takes it, for the same reason: recording an event or a
# quarantined item takes KEY SHARE on the job's row through its foreign key, which this does not
# conflict with.
LOCK_JOB_FOR_SETTLEMENT = f"SELECT state FROM {SCHEMA_NAME}.jobs WHERE id = %s FOR NO KEY UPDATE"

# A job with no chunk left pending or running is finished. Cancellation wins over error: a job
# that was stopped is not a job that failed. A final chunk still waiting does not hold the job:
# the settlement releases it first when the job's work is done (`queue.RELEASE_FINAL`), and
# leaves it waiting when a chunk failed or the job was cancelled.
SETTLE = f"""
UPDATE {SCHEMA_NAME}.jobs AS j
SET state = CASE
        WHEN j.cancel_requested_at IS NOT NULL THEN 'cancelled'
        WHEN EXISTS (
            SELECT 1 FROM {SCHEMA_NAME}.job_chunks c
            WHERE c.job_id = j.id AND c.state = 'error'
        ) THEN 'error'
        ELSE 'done' END,
    updated_at = now()
WHERE j.id = %s
  AND j.state IN ('planning', 'pending', 'running')
  AND NOT EXISTS (
      SELECT 1 FROM {SCHEMA_NAME}.job_chunks c
      WHERE c.job_id = j.id AND c.state IN ('pending', 'running')
  )
RETURNING j.state
"""


# The jobs in flight that nothing will settle: none of their chunks is pending or running, so no
# chunk will finish to settle them. A worker that died between a chunk's result and the
# settlement that follows it leaves one; so does a retry that had nothing to reopen — a job
# cancelled while its last chunks were running, whose work all completed, and whose final chunk
# was left waiting. Each job in flight is looked up in the chunks' index on their job; the jobs
# table itself is read whole, as no index covers the jobs in flight: 6 ms at 50 000 jobs and
# 515 000 chunks, measured in review — an index is for when jobs are kept longer, with step 6's
# retention.
STRANDED_JOBS = f"""
SELECT j.id FROM {SCHEMA_NAME}.jobs j
WHERE j.state IN ('pending', 'running')
  AND NOT EXISTS (
      SELECT 1 FROM {SCHEMA_NAME}.job_chunks c
      WHERE c.job_id = j.id AND c.state IN ('pending', 'running')
  )
ORDER BY j.id
"""

OUTCOME = f"""
SELECT coalesce(sum(produced), 0)::int, coalesce(sum(skipped), 0)::int,
       (SELECT count(*) FROM {SCHEMA_NAME}.job_items WHERE job_id = %s)::int
FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s AND state = 'done'
"""


async def plan_one(
    conn: psycopg.AsyncConnection,
    registry: Registry,
    library: Path | None = None,
    media: MediaResolver | None = None,
    threads: WorkerThreads | None = None,
) -> str | None:
    """Split a job waiting to be planned.

    Returns:
        The identifier of the job taken up — split, failed, or left to be planned again —, or
        None if there was none.
    """
    row = await (await conn.execute(CLAIM_PLANNING, (queue.LEASE_TTL,))).fetchone()
    if row is None:
        return None
    job_id, kind_name, dataset_id, raw_params = str(row[0]), row[1], row[2], row[3]

    kind = registry.get(kind_name)
    if kind is None:
        # No live worker declares this kind. The job will never be runnable: saying so right
        # away is better than leaving it waiting with no explanation.
        await _fail_job(conn, job_id, {"reason": "unknown job kind", "kind": kind_name})
        log.warning("job %s: kind '%s' unknown to this worker", job_id, kind_name)
        return job_id

    async def refresh() -> bool:
        return (await conn.execute(REFRESH_PLANNING, (queue.LEASE_TTL, job_id))).rowcount > 0

    # What the history of the runs records of the job, filled as its planning learns it: in its
    # thread, the dataset it reads and the model it runs (JOB-163).
    run = history.Run()
    # Set as soon as the loop no longer waits for the planning's thread, whatever ended the wait,
    # before anything else is awaited: a thread that finished has nothing left to run, and one
    # still running must not start a `prepare` nobody awaits any more.
    abandoned = threading.Event()
    try:
        params = kind.validate_params(raw_params)
        run.params = params.model_dump(mode="json")
        async with _kept_alive(refresh, f"planning of job {job_id}"):
            pool = threads or default_threads()
            try:
                chunks = await pool.run(
                    lambda: _plan_and_prepare(kind, library, dataset_id, media, job_id, params, abandoned, run),
                    PLANNING_TIMEOUT_S,
                )
            finally:
                abandoned.set()
    except DatasetBusyError as error:
        # Someone else is writing the dataset — a person's save, another worker's chunk, an
        # import, or this worker's chunk of another job past the wait planning allows it —,
        # which says nothing about the job: the same planning passes once that write is over.
        # Failing the job made the person submit it again for nothing. The lease is cut short
        # instead, so that the job is planned again after a delay, by any worker. `prepare` is
        # idempotent, so a planning interrupted halfway is safe to redo.
        await conn.execute(REFRESH_PLANNING, (PLANNING_RETRY_DELAY, job_id))
        log.info(
            "job %s: dataset busy at planning (%s), planned again in %ss",
            job_id,
            error,
            PLANNING_RETRY_DELAY.total_seconds(),
        )
        return job_id
    except TimeLimitExceeded:
        # Unlike a busy dataset, this is the planning's own work that does not end: its reads or
        # its `prepare`, on storage that stopped answering, or a kind's bug. Planned again, it
        # would hold the loop's turn for the whole limit each time, with no bound on the number of
        # tries (backend-processing §10), and leave one more thread stuck each time. Failing says
        # it once. Its `prepare`, if it had not started, never will (`abandoned`); one already
        # running holds the dataset's write lock, so a job submitted again waits for it.
        await _fail_job(conn, job_id, {"reason": PLANNING_TIMED_OUT, "timeout_s": PLANNING_TIMEOUT_S}, run)
        log.error("job %s: planning still running after %ss, the job fails", job_id, PLANNING_TIMEOUT_S)
        return job_id
    except Exception as error:
        await _fail_job(conn, job_id, {"reason": "planning failed", "detail": str(error)}, run)
        log.exception("job %s: planning failed", job_id)
        return job_id

    if not chunks:
        await _fail_job(conn, job_id, {"reason": "planning produced no work"}, run)
        return job_id

    if run.dataset is not None and not run.dataset.creation_date:
        log.warning(
            "job %s: dataset %s has no creation date — what its jobs process is kept under its "
            "identifier alone, until `pixano data fix-creation-dates` gives it one and its history "
            "starts over",
            job_id,
            dataset_id,
        )
    try:
        recorded = await record_plan(conn, job_id, chunks, final=kind.finalizes, run=run)
    except DATABASE_UNAVAILABLE:
        raise
    except Exception as error:
        # A chunk the schema refuses — with no task, a payload that does not serialise — is a
        # fault of the job kind, not of the worker: the job fails and says so, the worker goes
        # on. Left to propagate, it killed the worker and left the job in planning under its lease.
        await _fail_job(
            conn, job_id, {"reason": "the planned chunks were refused by the queue", "detail": str(error)}, run
        )
        log.exception("job %s: chunks refused at recording", job_id)
        return job_id
    if recorded:
        log.info("job %s split into %d chunks (%d tasks)", job_id, len(chunks), sum(c.task_count for c in chunks))
    else:
        log.info("job %s: split abandoned, the job is no longer in planning", job_id)
    return job_id


def _plan_and_prepare(
    kind: JobKind,
    library: Path | None,
    dataset_id: str,
    media: MediaResolver | None,
    job_id: str,
    params: JobParams,
    abandoned: threading.Event,
    run: history.Run | None = None,
) -> list[Chunk]:
    """Split a job on its dataset reopened, then prepare the dataset: the planning's own work.

    The split first, then the preparation: everything that can refuse the job — a model the
    inference does not serve, or the dataset's embeddings were not computed with, a dataset with
    nothing to do — refuses it before `prepare` has destroyed anything. The other order would let
    a `prepare` empty a table for a job its plan then refuses. A planner that dies after `prepare`
    leaves no chunk, and the next one redoes both — that is why `prepare` must be idempotent.

    `prepare` may write, so it runs under the dataset's write lock, as a chunk's `write` does:
    this worker's chunks of other jobs may be writing the same dataset meanwhile, in other
    threads. Unserialised, the dataset's own lock, which never waits, would refuse one of the
    two: the job would fail at planning, or the chunk for good. The wait for that lock is bounded
    (`PLANNING_WRITE_LOCK_WAIT_S`): past it, the dataset is busy, and the job is postponed as
    when someone else writes it.

    Runs in a thread: planning reads the dataset, and the writer asks the inference for its model.
    What the job's run records of them is learned here, into `run`: the dataset the plan read, even
    when it refused, and the model the writer names, at planning (JOB-163).

    Args:
        kind: The job's kind.
        library: The dataset library; None if none is configured.
        dataset_id: The job's dataset.
        media: The media resolver.
        job_id: The job, for the writer's provenance.
        params: The job's validated parameters.
        abandoned: Set when the loop no longer waits for this planning.
        run: What the history of the runs records of the job, filled as the planning learns it.

    Returns:
        The chunks, empty when the job has nothing to do — then nothing was prepared.

    Raises:
        DatasetBusyError: This worker's write lock of the dataset was not free in time.
        PlanningAbandoned: The loop stopped waiting before `prepare` started; nothing was prepared.
    """
    # No history: a kind asks which of its requests an earlier job processed while it processes a chunk.
    reader = _reader_for(library, dataset_id, media, fresh=True, job_id=job_id, history=NO_HISTORY)
    try:
        chunks = list(kind.plan(reader, params))
    finally:
        if run is not None:
            run.dataset = reader.dataset_key
    if chunks:
        # Built outside the lock: asking the inference for the model is no write.
        writer = _writer_for(library, dataset_id, kind, job_id, params)
        if run is not None and writer.model is not None:
            run.model, run.checkpoint = writer.model.name, writer.model.version
        with _holding_write_lock(dataset_id, PLANNING_WRITE_LOCK_WAIT_S, busy=DatasetBusyError):
            # Checked under the lock. A planning the loop gave up on is failed, or planned again
            # once its lease expires; a `prepare` started now would run behind its back — after
            # the chunks of that new planning have written, clearing what they wrote if it is a
            # destructive one. One that started before holds the lock, so the new planning, and the
            # chunks after it, wait for it.
            if abandoned.is_set():
                raise PlanningAbandoned(f"job {job_id}: the loop stopped waiting for its planning")
            kind.prepare(writer, params)
    return chunks


async def record_plan(
    conn: psycopg.AsyncConnection,
    job_id: str,
    chunks: list[Chunk],
    final: bool = False,
    run: history.Run | None = None,
) -> bool:
    """Record a job's chunks and move it to pending, if it is still in planning, with its run.

    The job update goes first: it locks its row, so that a second planner waits, then finds
    that the job is no longer to be planned. The job's run is recorded in the same transaction
    (JOB-31, JOB-165), by the planner that records the chunks. It replaces the run of the job's
    refusal at planning, when a retry put the refused job back to planning, and no other run
    (JOB-163). A history that refuses it is said in the log, and the plan is recorded all the same.

    Args:
        conn: The planner's connection.
        job_id: The job planned.
        chunks: Its chunks of work.
        final: Its kind finalizes: a final chunk is recorded with the others, waiting for them.
        run: What its planning learned of it. None: only what the queue's row says, its
            parameters as submitted.

    Returns:
        False if the job was no longer in planning — already split by another worker —, in
        which case nothing is written.
    """
    total = sum(chunk.task_count for chunk in chunks)
    async with conn.transaction():
        finished = await (await conn.execute(FINISH_PLANNING, (total, job_id))).fetchone()
        if finished is None:
            return False
        await history.record_run(conn, job_id, run if run is not None else history.Run())
        await conn.execute(
            INSERT_CHUNKS,
            (
                job_id,
                list(range(len(chunks))),
                [Jsonb(chunk.payload) for chunk in chunks],
                [chunk.task_count for chunk in chunks],
                [chunk.weight for chunk in chunks],
            ),
        )
        if final:
            await conn.execute(INSERT_FINAL_CHUNK, (job_id, len(chunks)))
        await queue.record_event(
            conn, job_id, "state", {"state": "pending", "total_tasks": total, "chunks": len(chunks)}
        )
    return True


async def _fail_job(
    conn: psycopg.AsyncConnection, job_id: str, error: dict[str, Any], run: history.Run | None = None
) -> None:
    """Fail a job still in planning, with its state event and its run (JOB-163).

    A refused job's run keeps its parameters as submitted, and what its planning had learned when
    it refused: the dataset's date and the model, each none when it did not get that far. It is
    recorded as a refusal's, which the planning of a retry that goes through replaces, and only
    if the job has no run: a job refused again keeps the run of its first refusal. A job no
    longer in planning — cancelled meanwhile — is left as it is, without a run.

    Args:
        conn: The planner's connection.
        job_id: The job refused.
        error: Why, as the job says it.
        run: What its planning had learned of it.
    """
    learned = run if run is not None else history.Run()
    async with conn.transaction():
        if await (await conn.execute(FAIL_JOB, (Jsonb(error), job_id))).fetchone() is not None:
            await queue.record_event(conn, job_id, "state", {"state": "error", **error})
            await history.record_run(
                conn,
                job_id,
                history.Run(model=learned.model, checkpoint=learned.checkpoint, dataset=learned.dataset),
                refused=True,
            )


# The open datasets, few at a time: a worker rarely handles more than a handful in a same
# period. An ordered dictionary rather than an `lru_cache`, to be able to invalidate a single
# one — clearing the whole cache to reopen one dataset made the others reopen too.
_OPEN_DATASETS_MAX = 8
_open_datasets: OrderedDict[tuple[Path, str], Dataset] = OrderedDict()
_open_datasets_guard = threading.Lock()


def _open_dataset(library: Path, dataset_id: str) -> Dataset:
    """Open a dataset, once; serve it from the cache afterwards, while another process has not changed it.

    A dataset another process changed since — its schema in `info.json`, its embeddings spaces in
    `embeddings.json`: another worker's job, the application — is opened again (`Dataset.is_stale`,
    three `stat` calls), as the application's cache does: a chunk must not read a space another
    worker created, or write into one it deleted, from what this worker read before.
    """
    key = (library, dataset_id)
    with _open_datasets_guard:
        cached = _open_datasets.get(key)
    if cached is not None and not _changed_since_opened(cached):
        with _open_datasets_guard:
            if _open_datasets.get(key) is cached:
                _open_datasets.move_to_end(key)
        return cached
    opened = Dataset.find(dataset_id, library)
    with _open_datasets_guard:
        _open_datasets[key] = opened
        _open_datasets.move_to_end(key)
        while len(_open_datasets) > _OPEN_DATASETS_MAX:
            _open_datasets.popitem(last=False)
    return opened


def _changed_since_opened(dataset: Dataset) -> bool:
    """Whether another process changed a cached dataset since it was opened (`Dataset.is_stale`).

    A dataset its files cannot be examined of — a storage that stopped answering a `stat` — is
    served as it was opened: reopening it would fail the same way, and the chunk would fail on it
    where the dataset it holds may serve it.
    """
    try:
        return dataset.is_stale()
    except OSError as error:
        log.warning("dataset %s: cannot tell whether it changed (%s), served as it was opened", dataset.path, error)
        return False


def _reopen_dataset(library: Path, dataset_id: str) -> Dataset:
    """Reopen this dataset bypassing the cache, and replace what the cache held of it."""
    with _open_datasets_guard:
        _open_datasets.pop((library, dataset_id), None)
    return _open_dataset(library, dataset_id)


def _reader_for(
    library: Path | None,
    dataset_id: str,
    media: MediaResolver | None,
    fresh: bool = False,
    progress: ChunkProgress | None = None,
    job_id: str = "",
    history: ProcessedLookup = NO_HISTORY,
) -> JobReader:
    """Bind a reader to a job's dataset, opened only if the kind uses it.

    Args:
        library: The dataset library; None if none is configured.
        dataset_id: The job's dataset.
        media: The media resolver.
        fresh: Reopen the dataset bypassing the cache. Planning asks for it: it is a job's
            first look at its dataset, and a dataset recreated under the worker — reimported,
            its embeddings table dropped — was otherwise seen as it was at the previous
            opening, until the worker restarted. The chunks, for their part, read what the
            cache holds, opened again once another process changed the dataset.
        progress: The running chunk's progress, for a long chunk to report and to stop on a
            cancellation; none when planning.
        job_id: The job, which tells what it processed itself from what an earlier one did.
        history: How the engine answers which requests an earlier job processed: a running chunk's
            lookup (`_ChunkConnection.lookup`). By default `NO_HISTORY`, which refuses to answer: a
            planning's, a closing step's.
    """

    def open_dataset() -> Dataset:
        if library is None:
            raise RuntimeError("no dataset library configured: PIXANO_LIBRARY_DIR is empty")
        # Its rows as they are now: what a person, or another worker, wrote since this one opened the
        # dataset does not make it stale, and the job works on it all the same.
        return (_reopen_dataset if fresh else _open_dataset)(library, dataset_id).latest()

    return JobReader(open_dataset, media or MediaResolver.unconfigured(), progress, job_id, history)


def _writer_for(library: Path | None, dataset_id: str, kind: JobKind, job_id: str, params: JobParams) -> JobWriter:
    """Bind a writer to a job's dataset, carrying the job's provenance.

    Opening is deferred to first use: a kind that writes nothing must not fail for lack of a
    dataset, and the absence of a library only shows if someone writes. The writer records the
    job's parameters and asks the kind which model it runs — a call that may reach the
    inference server, so this runs in the job's thread, never on the loop.
    """

    def open_dataset() -> Dataset:
        if library is None:
            raise RuntimeError("no dataset library configured: PIXANO_LIBRARY_DIR is empty")
        return _open_dataset(library, dataset_id)

    return JobWriter(
        open_dataset,
        kind.name,
        job_id,
        kind.source_type,
        dataset_id,
        params=kind.provenance_params(params),
        model=kind.model_identity(params),
    )


async def work(
    pool: AsyncConnectionPool,
    registry: Registry,
    worker_id: str,
    concurrency: int,
    library: Path | None = None,
    media: MediaResolver | None = None,
    idle_poll_s: float = 5.0,
    chunk_timeout_s: float | None = None,
    threads: WorkerThreads | None = None,
    stop: asyncio.Event | None = None,
) -> None:
    """Keep up to `concurrency` chunks in flight, until a stop is requested.

    Claiming never takes more than the free slots: a claimed chunk carries a running lease, and
    claiming it to leave it waiting for a slot would expose it to expiring before it started.

    A stop requested through `stop` cuts nothing: the loop stops claiming, gives the in-flight
    chunks `SHUTDOWN_GRACE_S` to finish, then returns. Those still running remain claimed by
    this worker; it is up to the caller to hand them back.

    A saturated pool — too many threads stuck on chunks handed back for exceeding their time
    limit — is renewed in place, and the loop goes on.

    Raises:
        PersistentFailure: The loop failed `UNEXPECTED_ERROR_LIMIT` times in a row. The
            in-flight chunks had their grace; the caller hands back those that remain, as on
            any stop.
    """
    owns_threads = threads is None
    threads = threads or WorkerThreads.for_concurrency(concurrency)
    stop = stop or asyncio.Event()
    try:
        await _loop(
            pool, registry, worker_id, concurrency, library, media, idle_poll_s, chunk_timeout_s, threads, stop
        )
    finally:
        if owns_threads:
            threads.shutdown()


class PersistentFailure(RuntimeError):
    """The loop failed `UNEXPECTED_ERROR_LIMIT` times in a row and stopped."""


async def _loop(
    pool: AsyncConnectionPool,
    registry: Registry,
    worker_id: str,
    concurrency: int,
    library: Path | None,
    media: MediaResolver | None,
    idle_poll_s: float,
    chunk_timeout_s: float | None,
    threads: WorkerThreads,
    stop: asyncio.Event,
) -> None:
    in_flight: set[asyncio.Task[None]] = set()
    loop = asyncio.get_running_loop()
    last_reclaim = loop.time()
    outages = 0
    failures = 0
    broken = False

    while not stop.is_set():
        if threads.saturated:
            abandoned = threads.renew()
            log.error(
                "%d thread(s) stuck on chunks handed back for exceeding their time limit: abandoned, "
                "the worker starts over with fresh threads",
                abandoned,
            )
        # A database that restarts must not kill the worker: it waits for it to come back, as at
        # startup. In-flight chunks are not touched — each manages its own connection, and an
        # interrupted chunk keeps its lease until recovery hands it back.
        try:
            async with pool.connection() as conn:
                planned = await plan_one(conn, registry, library, media, threads)

            claimed: list[queue.Chunk] = []
            free = concurrency - len(in_flight)
            if free > 0:
                async with pool.connection() as conn:
                    claimed = await queue.claim(conn, worker_id, free)
            # Started as soon as claimed, before any other database access: a claimed chunk
            # carries a running lease, and an outage right after would leave it with nobody to
            # do it.
            for chunk in claimed:
                task = asyncio.create_task(
                    _run_pooled(pool, registry, chunk, library, media, chunk_timeout_s, threads)
                )
                in_flight.add(task)
                task.add_done_callback(in_flight.discard)
            # Only once the tasks are started: their jobs move to running, and the interface
            # learns it, without the work depending on this second query.
            if claimed:
                async with pool.connection() as conn:
                    await queue.start_jobs(conn, (chunk.job_id for chunk in claimed))

            if loop.time() - last_reclaim >= RECLAIM_INTERVAL_S:
                last_reclaim = loop.time()
                async with pool.connection() as conn:
                    recovery = await queue.reclaim_expired(conn)
                    await settle_abandoned(conn, recovery)
                    stranded = await settle_stranded(conn)
                if recovery.requeued or recovery.abandoned_jobs:
                    log.info(
                        "expired leases: %d chunk(s) put back in the queue, %d job(s) with a chunk set aside",
                        recovery.requeued,
                        len(recovery.abandoned_jobs),
                    )
                if stranded:
                    log.info("%d job(s) left with nothing to run taken up by the recovery pass", stranded)
        except DATABASE_UNAVAILABLE as error:
            delay = OUTAGE_BACKOFF_S[min(outages, len(OUTAGE_BACKOFF_S) - 1)]
            outages += 1
            log.warning("database unreachable (%s) — retrying in %ss", error, delay)
            await _pause(stop, delay)
            continue
        except Exception:
            # An unexpected fault in a loop turn — a database response the code does not
            # anticipate, a bug — is logged with its traceback, and the next turn takes place.
            # Letting it propagate stopped the worker for good, in-flight chunks included,
            # without making anything more visible than that traceback.
            failures += 1
            if failures >= UNEXPECTED_ERROR_LIMIT:
                log.exception("loop turn failed %d times in a row: the worker stops", failures)
                stop.set()
                broken = True
                break
            if failures == 1 or failures % UNEXPECTED_ERROR_LOG_EVERY == 0:
                log.exception("loop turn failed (%d times in a row), the worker goes on", failures)
            await _pause(stop, UNEXPECTED_ERROR_PAUSE_S)
            continue
        if failures:
            log.info("the loop is running again after %d failed turn(s)", failures)
            failures = 0
        if outages:
            log.info("database reachable again after %d attempt(s)", outages)
            outages = 0

        if len(in_flight) >= concurrency:
            # Bounded: a full worker must still hand back expired leases and plan. Without a
            # bound, recovery waited for the end of its first chunk.
            await _pause(stop, RECLAIM_INTERVAL_S, in_flight)
        elif planned is None and not claimed:
            # Nothing new: wait for a slot to free up or for work to arrive.
            await _pause(stop, idle_poll_s, in_flight)

    if in_flight:
        log.info("stop requested: %d chunk(s) in flight, %ss to finish", len(in_flight), SHUTDOWN_GRACE_S)
        _, unfinished = await asyncio.wait(in_flight, timeout=SHUTDOWN_GRACE_S)
        for task in unfinished:
            task.cancel()
        if unfinished:
            await asyncio.wait(unfinished)
            log.info("%d chunk(s) did not finish in time", len(unfinished))
    if broken:
        raise PersistentFailure(f"{UNEXPECTED_ERROR_LIMIT} loop turns failed in a row")


async def _pause(
    stop: asyncio.Event, timeout_s: float | None, in_flight: AbstractSet[asyncio.Task[None]] = frozenset()
) -> None:
    """Wait for a chunk to finish, for the delay to pass, or for a stop to be requested.

    A stop interrupts the wait: a worker stopped during a pause of several seconds must not
    make docker wait for nothing.
    """
    stopping = asyncio.ensure_future(stop.wait())
    try:
        await asyncio.wait({stopping, *in_flight}, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED)
    finally:
        stopping.cancel()


async def _run_pooled(
    pool: AsyncConnectionPool,
    registry: Registry,
    chunk: queue.Chunk,
    library: Path | None,
    media: MediaResolver | None,
    chunk_timeout_s: float | None,
    threads: WorkerThreads,
) -> None:
    """Run a chunk on its own connection, without ever bringing the loop down.

    A database outage in the middle of a chunk leaves it running with its lease: expiry will
    hand it back. Letting the exception propagate would not hand it back any sooner, and would
    silently kill a task nobody awaits.
    """
    try:
        async with pool.connection() as conn:
            await run_chunk(conn, registry, chunk, library, media, chunk_timeout_s, threads)
    except DATABASE_UNAVAILABLE as error:
        # Expected during an outage: a warning, not a traceback per in-flight chunk.
        log.warning(
            "chunk %s of job %s: database unreachable (%s), it will come back through its lease",
            chunk.seq,
            chunk.job_id,
            error,
        )
    except Exception:
        log.exception("chunk %s of job %s: failure outside the job kind", chunk.seq, chunk.job_id)


async def run_batch(
    conn: psycopg.AsyncConnection,
    registry: Registry,
    worker_id: str,
    batch_size: int,
    library: Path | None = None,
    media: MediaResolver | None = None,
) -> int:
    """Claim a batch of chunks and run them one after the other on one connection.

    The sequential form of `work`, with no pool and no tasks: it is the one the tests drive,
    because it makes the order of events deterministic.

    Returns:
        The number of chunks processed — zero when the queue is empty.
    """
    chunks = await queue.claim(conn, worker_id, batch_size)
    await queue.start_jobs(conn, (chunk.job_id for chunk in chunks))
    for chunk in chunks:
        await run_chunk(conn, registry, chunk, library, media)
    return len(chunks)


async def run_chunk(
    conn: psycopg.AsyncConnection,
    registry: Registry,
    chunk: queue.Chunk,
    library: Path | None = None,
    media: MediaResolver | None = None,
    timeout_s: float | None = None,
    threads: WorkerThreads | None = None,
) -> None:
    """Run a claimed chunk, record what comes out of it, and settle its job if need be.

    Args:
        conn: The connection specific to this chunk.
        registry: The known job kinds.
        chunk: The claimed chunk.
        library: The dataset library.
        media: The media resolver.
        timeout_s: Maximum duration of a chunk of weight one; this chunk gets its weight times
            it. Beyond it, it is handed back to the queue as after a transient failure. None: no
            limit.
        threads: The pool where the job kind's code runs.
    """
    await _execute(conn, registry, chunk, library, media, timeout_s, threads or default_threads())
    await settle(conn, chunk.job_id)


async def _execute(
    conn: psycopg.AsyncConnection,
    registry: Registry,
    chunk: queue.Chunk,
    library: Path | None,
    media: MediaResolver | None,
    timeout_s: float | None,
    threads: WorkerThreads,
) -> None:
    if await queue.is_cancelled(conn, chunk.job_id):
        await queue.cancel_chunk(conn, chunk)
        return

    row = await (
        await conn.execute(f"SELECT kind, params, dataset FROM {SCHEMA_NAME}.jobs WHERE id = %s", (chunk.job_id,))
    ).fetchone()
    kind = registry.get(row[0]) if row is not None else None
    if row is None or kind is None:
        await queue.fail(conn, chunk, {"reason": "unknown job kind"})
        return
    kind_name, raw_params, dataset_id = row
    progress = ChunkProgress(chunk.task_count)
    if chunk.previous_progress:
        # Claimed again, the chunk is redone whole: its job's bar steps back now, not at its next report.
        await queue.announce_progress(conn, chunk.job_id)
    # Shared, a turn at a time, by the chunk's keeper and by its kind's lookups of the history, which
    # its reader sends from the kind's thread for the loop to answer here.
    chunk_conn = _ChunkConnection(conn)
    lookup = chunk_conn.lookup(chunk.job_id, progress)
    # The work's writer, once built: what the kind listed through it as processed is recorded when
    # the chunk's attempt ends, whether it finished, failed or was handed back (JOB-165).
    writer: JobWriter | None = None

    def work() -> Outcome:
        nonlocal writer
        params = kind.validate_params(raw_params)
        reader = _reader_for(library, dataset_id, media, progress=progress, job_id=chunk.job_id, history=lookup)
        result = kind.process(reader, chunk.payload, params)
        outcome = kind.outcome(result, chunk.payload, chunk.task_count)
        if outcome.total != chunk.task_count:
            # A wrong outcome would distort everything displayed about the job; better a failed
            # chunk that points at the kind's fault than a count that lies silently.
            raise ValueError(
                f"the outcome of kind '{kind_name}' covers {outcome.total} task(s), "
                f"the chunk counts {chunk.task_count}"
            )
        # Built before taking the lock: naming the model may ask the inference, which is no write.
        writer = built = _writer_for(library, dataset_id, kind, chunk.job_id, params)
        # A write of this worker that keeps the dataset past the wait says nothing about this
        # chunk: handed back as transient, it is written once that write is over — or set aside
        # after its last attempt, if that write hangs for good.
        with _holding_write_lock(dataset_id, CHUNK_WRITE_LOCK_WAIT_S, busy=TransientError):
            _write_past_saves(lambda: kind.write(built, result, chunk.payload, params))
        return outcome

    def listed() -> history.Processed | None:
        """What the work's kind listed as processed, once its thread is over: none before its writer."""
        return writer.listed if writer is not None else None

    def finalize() -> Outcome:
        params = kind.validate_params(raw_params)
        # Reopened outside the cache first: the final chunk must see what every worker wrote —
        # an embeddings table another worker created — not what this one had open. The reader
        # and the writer then both start from that reopened dataset.
        if library is not None:
            _reopen_dataset(library, dataset_id)
        # No history: the closing step asks nothing of what an earlier job processed, and lists nothing.
        reader = _reader_for(library, dataset_id, media, job_id=chunk.job_id, history=NO_HISTORY)
        closing = _writer_for(library, dataset_id, kind, chunk.job_id, params)
        with _holding_write_lock(dataset_id, CHUNK_WRITE_LOCK_WAIT_S, busy=TransientError):
            try:
                kind.finalize(reader, closing, params)
            except DatasetBusyError as error:
                # Another process writing the dataset — a person's save — says nothing about the
                # job, whose chunks are all done: the closing step waits for its turn, as a
                # planning does, instead of failing everything they produced.
                raise TransientError(str(error)) from error
        # No task: the job's outcome is its work's.
        return Outcome(produced=0)

    # The limit follows the work: a chunk weighing several calls gets as many limits.
    limit_s = timeout_s * chunk.weight if timeout_s is not None else None
    try:
        async with _chunk_kept_alive(chunk_conn, chunk, progress, f"chunk {chunk.seq} of job {chunk.job_id}"):
            try:
                outcome = await threads.run(finalize if chunk.final else work, limit_s)
            except (TimeLimitExceeded, asyncio.CancelledError):
                # Nobody waits for the thread any more — past its limit, or the worker stopping: a kind
                # that heeds its progress stops at its next step, instead of running on to its end
                # beside the attempt that takes it over.
                progress.cancel(NOT_AWAITED)
                raise
            finally:
                # The attempt is over, or nobody waits for it any more: a lookup its thread still sends is
                # refused, and never reaches the connection that ends the chunk, or that the pool lends next.
                chunk_conn.close()
    except ChunkCancelled:
        # The kind stopped between two steps, and has written nothing. A chunk whose job was cancelled
        # leaves the queue as one it had not started; one taken over by another worker is that one's.
        if progress.why == JOB_CANCELLED:
            await queue.cancel_chunk(conn, chunk)
        log.info("chunk %s of job %s stopped: %s", chunk.seq, chunk.job_id, progress.why)
        return
    except TimeLimitExceeded:
        # The thread does not stop: a blocked call cannot be interrupted from the outside. The
        # chunk is handed back, and if the thread eventually completes, its result will be
        # refused by the fencing token — and its write, idempotent, will have doubled nothing. The
        # pool counts this thread as stuck; if there are too many, the loop will stop the worker.
        # What it listed is not recorded: it may still be writing, and the next attempt records
        # what it writes.
        await _retry_later(conn, chunk, {"reason": "time limit exceeded", "timeout_s": limit_s})
        return
    except TimeoutError:
        # A timeout the kind's code met itself — a socket's —, which the pool lets through as it is: the
        # thread is over, and what it wrote before is recorded with the chunk handed back, as after a
        # transient failure. Reported as the time limit all the same, until JOB-67 (target) tells them apart.
        await _retry_later(conn, chunk, {"reason": "time limit exceeded", "timeout_s": limit_s}, listed())
        return
    except TransientError as error:
        # What it wrote before — the images before a write that stayed busy — is recorded with it.
        await _retry_later(conn, chunk, {"reason": "transient failure", "detail": str(error)}, listed())
        return
    except DATABASE_UNAVAILABLE:
        # Never a failure of the job kind: the chunk keeps its lease, recovery will hand it back. Nor
        # is a lookup of the history whose connection was lost: the history's other errors come as
        # `history.HistoryLookupError`, which fails the chunk below.
        raise
    except Exception as error:
        # What it wrote before it failed is recorded with the failure: a job submitted again
        # proposes none of it a second time.
        await queue.fail(
            conn, chunk, {"reason": str(error), "trace": traceback.format_exc(limit=3)}, processed=listed()
        )
        log.warning("chunk %s of job %s failed: %s", chunk.seq, chunk.job_id, error)
        return

    finished = await queue.finish(
        conn,
        chunk,
        produced=outcome.produced,
        skipped=outcome.skipped,
        quarantined=outcome.quarantined,
        processed=listed(),
    )
    if finished is None:
        # The lease had expired and another worker took the chunk over: its result is
        # authoritative.
        log.info("chunk %s of job %s taken over elsewhere, result dropped", chunk.seq, chunk.job_id)
        return
    if outcome.quarantined:
        log.info("chunk %s of job %s: %d item(s) quarantined", chunk.seq, chunk.job_id, len(outcome.quarantined))


async def _retry_later(
    conn: psycopg.AsyncConnection,
    chunk: queue.Chunk,
    error: dict[str, Any],
    processed: history.Processed | None = None,
) -> None:
    state = await queue.retry_later(conn, chunk, error, processed=processed)
    if state == "pending":
        log.info(
            "chunk %s of job %s handed back to the queue (%s), attempt %d",
            chunk.seq,
            chunk.job_id,
            error["reason"],
            chunk.attempts,
        )
    elif state == "error":
        log.warning(
            "chunk %s of job %s set aside after %d attempts: %s",
            chunk.seq,
            chunk.job_id,
            chunk.attempts,
            error["reason"],
        )


@asynccontextmanager
async def _kept_alive(refresh: Callable[[], Awaitable[bool]], label: str) -> AsyncIterator[None]:
    """Extend a lease as long as the block runs — a chunk's or a planning's.

    Refreshing stops through a signal, not a cancellation: cancelling a task in the middle of a
    query can leave the connection in an unusable state, and it is that connection the caller
    reuses right after.

    A database unreachable at refresh time is not an error of the protected work: the keeper
    logs it and retries at the next interval. Letting it propagate made a chunk whose
    computation had succeeded be classed as fatal. If the database stays down, the lease
    expires and the fencing token will refuse the result: that is the intended path.

    Args:
        refresh: Extends the lease; returns False if the lease no longer belongs to this worker.
        label: What the lease protects, for the log.
    """
    stop = asyncio.Event()

    async def keep() -> None:
        interval = queue.LEASE_REFRESH_INTERVAL.total_seconds()
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), interval)
            except TimeoutError:
                try:
                    kept = await refresh()
                except DATABASE_UNAVAILABLE as error:
                    log.warning("%s: lease not refreshed, database unreachable (%s)", label, error)
                    continue
                if not kept:
                    log.warning("%s: lease lost while running", label)
                    return

    keeper = asyncio.create_task(keep())
    try:
        yield
    finally:
        stop.set()
        await keeper


#: How often a running chunk's progress is recorded and its job's cancellation looked up: often
#: enough for a bar that moves and a Cancel heard within seconds, seldom enough to cost nothing.
PROGRESS_INTERVAL_S = 2.0


class _ChunkConnection:
    """A running chunk's connection, shared by its keeper and by its kind's lookups of the history of the runs.

    psycopg runs one statement at a time on a connection, but not one transaction at a time: a lookup sent
    while the keeper is between two statements of a round — recording the chunk's progress takes a
    transaction — would run inside it, and abort it if it failed. So the keeper's rounds and the lookups take
    the connection's turn, each for all its statements.

    Once the chunk's attempt is over, the connection no longer serves the kind (`close`): a thread the engine
    stopped waiting for may still look something up, and its lookup must reach neither the statements that
    end the chunk nor the next chunk the pool lends the connection to. A lookup already sent is a single
    statement, which psycopg ends before the next one starts. Until the worker reaches PostgreSQL through
    `pixano-api` (ARCH-6, ARCH-24), this is the one place a lookup meets the database, and where a working
    connection would replace one an outage broke (JOB-20).

    Attributes:
        conn: The chunk's connection.
        turn: Held by a round of the keeper, or by a lookup, for all its statements.
        open: Whether the connection still serves the chunk's kind.
    """

    def __init__(self, conn: psycopg.AsyncConnection) -> None:
        """Share a chunk's connection, open to its kind until its attempt is over."""
        self.conn = conn
        self.turn = asyncio.Lock()
        self.open = True

    def close(self) -> None:
        """Serve the chunk's kind no more: its attempt is over, or the engine no longer waits for it."""
        self.open = False

    async def processed(self, dataset: history.DatasetKey, job_id: str, request_ids: list[str]) -> set[str]:
        """Those of these requests another job recorded on the dataset (`history.processed_by_other_jobs`).

        Raises:
            ChunkCancelled: The connection no longer serves the chunk's kind: nothing was sent.
            HistoryLookupError: The history did not answer, on a connection still there: the chunk fails.
            psycopg.Error: The connection was lost: the chunk is left to its lease.
        """
        async with self.turn:
            if not self.open:
                raise ChunkCancelled("the chunk's attempt is over: the history is no longer looked up for it")
            return await history.processed_by_other_jobs(self.conn, dataset, job_id, request_ids)

    def lookup(self, job_id: str, progress: ChunkProgress) -> ProcessedLookup:
        """The lookup a running chunk's reader is given: called from the kind's thread, answered on the loop.

        To build on the loop, which answers: the thread waits for the answer, one statement on the primary key
        of the history's table. Nothing bounds that wait but the chunk's own time limit, as it bounds the rest
        of its work.

        Args:
            job_id: The chunk's job, whose own records do not count (JOB-82).
            progress: The chunk's progress: a chunk told to stop looks nothing up.
        """
        loop = asyncio.get_running_loop()

        def processed(dataset: history.DatasetKey, request_ids: list[str]) -> set[str]:
            try:
                calling = asyncio.get_running_loop()
            except RuntimeError:
                calling = None
            if calling is loop:
                raise RuntimeError(
                    "the history is looked up from a kind's thread, never from the loop's own: it would wait for "
                    "itself"
                )
            progress.stop_if_cancelled()
            return asyncio.run_coroutine_threadsafe(self.processed(dataset, job_id, request_ids), loop).result()

        return processed


@asynccontextmanager
async def _chunk_kept_alive(
    chunk_conn: _ChunkConnection, chunk: queue.Chunk, progress: ChunkProgress, label: str
) -> AsyncIterator[None]:
    """Keep a running chunk's lease, record its progress, and pass its job's cancellation on to it.

    The kind's code runs in a thread with no connection: what it says of its progress, and what it
    must hear of a cancellation, go through this keeper, which holds the chunk's. As `_kept_alive`,
    it stops on a signal, never by a cancellation that could leave the connection unusable, and a
    database unreachable at one of its rounds is no error of the chunk: the next round tries again.
    Each round takes the connection's turn for all its statements: a lookup of the history the kind
    sends meanwhile waits for the round's end, and never lands inside its transaction.

    Args:
        chunk_conn: The chunk's connection, shared with its kind's lookups of the history.
        chunk: The running chunk.
        progress: Where its kind reports its progress and reads a cancellation.
        label: What the keeper serves, for the log.
    """
    conn = chunk_conn.conn
    stop = asyncio.Event()

    async def keep() -> None:
        lease_every = queue.LEASE_REFRESH_INTERVAL.total_seconds()
        # Woken as often as the shorter of the two asks: the lease must never wait for a progress round.
        tick = min(PROGRESS_INTERVAL_S, lease_every)
        last_lease = time.monotonic()
        recorded = 0
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), tick)
                continue
            except TimeoutError:
                pass
            try:
                async with chunk_conn.turn:
                    if time.monotonic() - last_lease >= lease_every:
                        last_lease = time.monotonic()
                        if not await queue.refresh_lease(conn, chunk):
                            log.warning("%s: lease lost while running", label)
                            # Another worker has it, or will: this one's thread stops at its next step.
                            progress.cancel(TAKEN_OVER)
                            return
                    done = progress.done
                    if done != recorded and await queue.record_progress(conn, chunk, done):
                        recorded = done
                    if not progress.cancelled and await queue.is_cancelled(conn, chunk.job_id):
                        progress.cancel(JOB_CANCELLED)
            except DATABASE_UNAVAILABLE as error:
                log.warning("%s: progress not recorded, database unreachable (%s)", label, error)

    keeper = asyncio.create_task(keep())
    try:
        yield
    finally:
        stop.set()
        await keeper


async def settle_abandoned(conn: psycopg.AsyncConnection, recovery: queue.Recovery) -> None:
    """Settle the jobs from which a recovery has just set a chunk aside.

    No chunk of these jobs will finish to settle them if that one was the last: recovery itself
    has to take care of it.
    """
    for job_id in sorted(recovery.abandoned_jobs):
        await settle(conn, job_id)


async def settle_stranded(conn: psycopg.AsyncConnection) -> int:
    """Settle the jobs in flight that no chunk will settle any more (`STRANDED_JOBS`).

    Run by the recovery pass, beside the expired leases: a job whose final chunk was left waiting
    has it released, a job whose work is all done is settled.

    Returns:
        How many jobs it moved on. A job the query found but whose own settlement came first is
        not counted: there was nothing left to do.
    """
    stranded = [str(row[0]) for row in await (await conn.execute(STRANDED_JOBS)).fetchall()]
    return sum([await settle(conn, job_id) for job_id in stranded])


async def settle(conn: psycopg.AsyncConnection, job_id: str) -> bool:
    """Settle a job with nothing left pending or running, saying what it produced.

    A job whose kind finalizes is not settled when its last chunk of work is done: its final
    chunk joins the queue instead, and the job is settled once that one is.

    Returns:
        Whether this call moved the job on: released its final chunk, or settled it.
    """
    # Settlement and event in one transaction: a worker killed between the two left a `done` job
    # whose end the interface only learned on reload.
    async with conn.transaction():
        locked = await (await conn.execute(LOCK_JOB_FOR_SETTLEMENT, (job_id,))).fetchone()
        if locked is None:
            return False
        if await queue.release_final(conn, job_id):
            # The state is unchanged — `running`, or `pending` for a retried job none of whose
            # chunks has been claimed since; the event says that the job is now finalizing, so
            # that an interface shows it rather than a full bar that does not end.
            await queue.record_event(conn, job_id, "state", {"state": locked[0], "finalizing": True})
            log.info("job %s: every chunk done, its final chunk is queued", job_id)
            return True
        row = await (await conn.execute(SETTLE, (job_id,))).fetchone()
        if row is None:
            return False
        outcome = await job_outcome(conn, job_id)
        await queue.record_event(conn, job_id, "state", {"state": row[0], **outcome})
    log.info(
        "job %s finished: %s — %d produced, %d skipped, %d quarantined",
        job_id,
        row[0],
        outcome["produced"],
        outcome["skipped"],
        outcome["quarantined"],
    )
    return True


async def job_outcome(conn: psycopg.AsyncConnection, job_id: str) -> dict[str, int]:
    """A job's outcome, aggregated from its chunks and its quarantine.

    Aggregated at read time rather than kept as counters on the job: that would be one more
    count that could drift from what it summarises.
    """
    row = await (await conn.execute(OUTCOME, (job_id, job_id))).fetchone()
    assert row is not None
    return {"produced": row[0], "skipped": row[1], "quarantined": row[2]}
