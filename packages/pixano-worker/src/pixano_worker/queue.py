# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Claiming and returning chunks.

The primitives the runner calls. They live here, apart from the loop, because they carry the
only properties that matter — no duplicate, no loss, and a recovery that depends on no live
process — and because we want to test them without a runner.

They are asynchronous because the runner is: it runs several chunks at once, and each one
mostly waits on the network.

Nothing here joins the jobs table. Claiming must remain a query over a single partial index:
that is why cancelling a job flips its pending chunks, rather than having the queue ask for
the job's state on every round.

What a chunk processed goes to the history of the runs in the transaction that ends its attempt —
finished, failed or handed back —, once that attempt's fenced statement matched (JOB-40, JOB-165).
"""

import os
import socket
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Iterable, Protocol, Sequence

import psycopg
from psycopg.types.json import Jsonb

from .config import MAX_HEARTBEAT_AGE_S
from .history import Processed, record_processed
from .schema import NOTIFY_CHANNEL, SCHEMA_NAME


# The lease must outlast the window after which docker declares the worker dead, otherwise a
# chunk would be stolen before we even noticed that its holder no longer answers.
LEASE_TTL = timedelta(seconds=max(120, MAX_HEARTBEAT_AGE_S * 4))

# A running chunk extends its lease well before it expires: three opportunities per lease, so
# that one slow query or one hiccupping connection is not enough to lose it.
LEASE_REFRESH_INTERVAL = LEASE_TTL / 3

# Beyond this, a chunk is set aside rather than making the queue loop forever — whether it
# brings its worker down on every attempt or keeps hitting a failure that does not pass.
# Five, because with the delay below that leaves nearly four minutes for an inference to come
# back: the time of a restart with the model reloaded.
MAX_ATTEMPTS = 5

# Delay before replaying a chunk after a transient failure, doubled on each attempt. The cap
# keeps a chunk from vanishing for an hour over a failure already repaired.
RETRY_BASE_DELAY = timedelta(seconds=15)
RETRY_MAX_DELAY = timedelta(minutes=5)

# A chunk claimed again is redone whole: its progress starts over from zero, and the claim says how
# far the previous attempt had got, so that the runner can announce the step back.
CLAIM = f"""
UPDATE {SCHEMA_NAME}.job_chunks AS c
SET state = 'running',
    attempts = c.attempts + 1,
    claimed_by = %s,
    lease_until = now() + %s,
    progress = 0,
    updated_at = now()
FROM (
    SELECT id, progress FROM {SCHEMA_NAME}.job_chunks
    WHERE state = 'pending' AND available_at <= now()
    ORDER BY id
    FOR UPDATE SKIP LOCKED
    LIMIT %s
) AS picked
WHERE c.id = picked.id
RETURNING c.id, c.job_id, c.seq, c.payload, c.task_count, c.attempts, c.final, c.weight, picked.progress
"""

# `attempts` serves as a fencing token: a worker whose lease expired while it was working must
# not overwrite the result of the one that took its chunk over.
FINISH = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET state = 'done', lease_until = NULL, error = NULL, produced = %s, skipped = %s, updated_at = now()
WHERE id = %s AND state = 'running' AND attempts = %s
RETURNING job_id, task_count
"""

# An item replayed with its chunk replaces its row: the quarantine reflects the last attempt,
# not the history of all of them.
QUARANTINE = f"""
INSERT INTO {SCHEMA_NAME}.job_items (job_id, chunk_id, item_id, reason, detail)
VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (job_id, item_id) DO UPDATE
SET chunk_id = EXCLUDED.chunk_id, reason = EXCLUDED.reason, detail = EXCLUDED.detail, created_at = now()
"""

# A transient failure returns the chunk to the queue after a delay — or sets it aside, if it
# has used up its attempts. Same fencing token as FINISH. Attempts are counted from the floor:
# a retried job starts over with a fresh count without `attempts` going backwards.
RETRY = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET state = CASE WHEN attempts - attempts_floor < %(max_attempts)s THEN 'pending' ELSE 'error' END,
    lease_until = NULL,
    claimed_by = CASE WHEN attempts - attempts_floor < %(max_attempts)s THEN NULL ELSE claimed_by END,
    available_at = now() + least(%(base)s * power(2, attempts - attempts_floor - 1), %(cap)s),
    error = %(error)s,
    updated_at = now()
WHERE id = %(id)s AND state = 'running' AND attempts = %(attempts)s
RETURNING state
"""

# The lease of a chunk still running. Same fencing token: a worker that lost its chunk cannot
# extend its successor's lease.
REFRESH_LEASE = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET lease_until = now() + %s, updated_at = now()
WHERE id = %s AND state = 'running' AND attempts = %s
"""

FAIL = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET state = 'error', lease_until = NULL, error = %s, updated_at = now()
WHERE id = %s AND state = 'running' AND attempts = %s
RETURNING job_id
"""

# A chunk whose job is cancelled does not go back to the queue: it leaves it. Making it
# "pending" would have it claimed again on the next round, released, claimed again — endlessly,
# and the job would never conclude for want of seeing its queue drain.
CANCEL_CHUNK = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET state = 'cancelled', lease_until = NULL, claimed_by = NULL, updated_at = now()
WHERE id = %s AND state = 'running' AND attempts = %s
"""

RELEASE = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET state = 'pending', lease_until = NULL, claimed_by = NULL, updated_at = now()
WHERE id = %s AND state = 'running' AND attempts = %s
"""

# What the worker does with its own chunks after a hard stop: return them right away, instead
# of waiting for their lease to expire. With the same cap as the lease recovery: a chunk that
# brings its worker down on every attempt would otherwise make an automatically restarted
# worker loop, since this path never looked at the attempts.
RELEASE_OWN = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET state = 'pending', lease_until = NULL, claimed_by = NULL, updated_at = now()
WHERE state = 'running' AND claimed_by = %s AND attempts - attempts_floor < %s
RETURNING id
"""

ABANDON_OWN = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET state = 'error', lease_until = NULL, updated_at = now(),
    error = jsonb_build_object('reason', 'abandoned after its attempts', 'attempts', attempts - attempts_floor)
WHERE state = 'running' AND claimed_by = %s AND attempts - attempts_floor >= %s
RETURNING job_id
"""

RECLAIM_EXPIRED = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET state = 'pending', lease_until = NULL, claimed_by = NULL, updated_at = now()
WHERE state = 'running' AND lease_until < now() AND attempts - attempts_floor < %s
RETURNING id
"""

ABANDON_EXHAUSTED = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET state = 'error', lease_until = NULL, updated_at = now(),
    error = jsonb_build_object('reason', 'abandoned after its attempts', 'attempts', attempts - attempts_floor)
WHERE state = 'running' AND lease_until < now() AND attempts - attempts_floor >= %s
RETURNING job_id
"""

# A job becomes running when its first chunk is claimed (START_JOBS), not when that chunk finishes: a
# five-minute first chunk showed "pending" for five minutes under a bar that was about to move.
# This mark is set by a second query, after the tasks are launched, so that the claim itself
# never joins `jobs` and so that a crash right after leaves the chunks to their threads rather
# than to their lease. Jobs are locked in the order of their identifiers, as everywhere several
# `jobs` rows are taken at once. It also says whether the job is finalizing — its final chunk
# queued or running —, as after a retry that reopened its closing step alone: the job starts again
# on that chunk, and its announcement must not read as work.
START_JOBS = f"""
WITH picked AS (
    SELECT id FROM {SCHEMA_NAME}.jobs
    WHERE id = ANY(%s) AND state = 'pending'
    ORDER BY id
    FOR NO KEY UPDATE
)
UPDATE {SCHEMA_NAME}.jobs AS j
SET state = 'running', updated_at = now()
FROM picked
WHERE j.id = picked.id
RETURNING j.id, EXISTS (
    SELECT 1 FROM {SCHEMA_NAME}.job_chunks c
    WHERE c.job_id = j.id AND c.final AND c.state IN ('pending', 'running')
)
"""

# The safety net of START_JOBS: if the mark was missed — a crash between the claim and the mark — the
# first finished chunk sets it. The previous state is read under the row lock, so that the
# caller knows whether it is the one that made the transition, and announces it only once.
#
# NO KEY UPDATE, not UPDATE: the counters are not the key, and the stronger lock conflicts with
# the KEY SHARE that recording a quarantined item takes on the job's row through its foreign
# key. Two chunks of one job finishing at once each held that, then each waited for the other
# to lock the row — a deadlock that, on the stack, abandoned every chunk of a job whose images
# were all set aside.
ADVANCE_JOB = f"""
WITH previous AS (
    SELECT state FROM {SCHEMA_NAME}.jobs WHERE id = %(job)s FOR NO KEY UPDATE
)
UPDATE {SCHEMA_NAME}.jobs AS j
SET done_tasks = j.done_tasks + %(tasks)s,
    state = CASE WHEN j.state = 'pending' THEN 'running' ELSE j.state END,
    updated_at = now()
FROM previous
WHERE j.id = %(job)s
RETURNING previous.state = 'pending', j.done_tasks, j.total_tasks
"""

# The insert and the doorbell in the same statement, hence the same transaction: PostgreSQL
# only delivers a NOTIFY at commit, which gives the "no event announced before it is readable"
# guarantee for free. The payload carries only identifiers — it is capped at 8 KB, and a reader
# must re-read the row anyway to catch up on what it missed.
RECORD_EVENT = f"""
WITH inserted AS (
    INSERT INTO {SCHEMA_NAME}.job_events (job_id, type, payload)
    VALUES (%s, %s, %s)
    RETURNING id, job_id, type
)
SELECT pg_notify(%s, json_build_object(
    'job_id', job_id, 'event_id', id, 'type', type
)::text) FROM inserted
"""

IS_CANCELLED = f"SELECT cancel_requested_at IS NOT NULL FROM {SCHEMA_NAME}.jobs WHERE id = %s"
# How far a running chunk got. Same fencing token as FINISH: a worker that lost its chunk does not
# speak for its successor.
RECORD_PROGRESS = f"""
UPDATE {SCHEMA_NAME}.job_chunks
SET progress = %s, updated_at = now()
WHERE id = %s AND state = 'running' AND attempts = %s
RETURNING job_id
"""
# Taken before a job's progress is summed: a chunk finishing meanwhile commits its tasks first, or
# waits for the sum, so that an event never carries an older sum than the one before it.
LOCK_JOB_FOR_PROGRESS = f"SELECT 1 FROM {SCHEMA_NAME}.jobs WHERE id = %s FOR NO KEY UPDATE"
# A job's progress: the tasks of its finished chunks, and how far its running chunks got. What a
# progress event carries, so that a chunk's own progress and its end tell the same story.
JOB_PROGRESS = f"""
SELECT j.done_tasks + coalesce((SELECT sum(c.progress) FROM {SCHEMA_NAME}.job_chunks c
                                WHERE c.job_id = j.id AND c.state = 'running'), 0)::int,
       j.total_tasks
FROM {SCHEMA_NAME}.jobs j WHERE j.id = %s
"""

# The final chunk joins the queue once every other chunk of its job is done — none failed, none
# left to run — and the job is neither cancelled nor finished. Run by whoever settles the job,
# in the settlement's transaction and under its lock on the job's row (`runner.settle`): a chunk
# is counted done under that same lock, so what this statement reads and what the settlement
# reads next are the same set of finished chunks, and the last chunk to finish sees the others
# done. Two settlements meeting here are serialised by that same lock: the second finds the chunk
# no longer waiting, and releases nothing.
RELEASE_FINAL = f"""
UPDATE {SCHEMA_NAME}.job_chunks AS f
SET state = 'pending', available_at = now(), updated_at = now()
WHERE f.job_id = %(job)s AND f.final AND f.state = 'waiting'
  AND EXISTS (
      SELECT 1 FROM {SCHEMA_NAME}.jobs j
      WHERE j.id = f.job_id AND j.state IN ('pending', 'running') AND j.cancel_requested_at IS NULL
  )
  AND NOT EXISTS (
      SELECT 1 FROM {SCHEMA_NAME}.job_chunks c
      WHERE c.job_id = f.job_id AND NOT c.final AND c.state <> 'done'
  )
RETURNING f.id
"""


@dataclass(frozen=True)
class Chunk:
    """A claimed batch of tasks, with the token that authorises writing its result.

    Attributes:
        final: This chunk runs its job kind's `finalize`, now that the job's other chunks are
            done. It carries no task.
        weight: How many times the worker's time limit it may run, as its kind decided at
            planning.
        previous_progress: How far its previous attempt had got: it starts over from zero.
    """

    id: int
    job_id: str
    seq: int
    payload: dict[str, Any]
    task_count: int
    attempts: int
    final: bool = False
    weight: float = 1.0
    previous_progress: int = 0


# A stable identity, given by the deployment. Without it, the identity is host:pid — stable in
# a container, whose hostname is fixed and where the worker is process 1, but not for a worker
# launched by hand, whose pid changes on every relaunch: its chunks would only be taken back
# when their lease expires, two minutes, instead of right away.
WORKER_ID_VARIABLE = "PIXANO_WORKER_ID"


def worker_identity() -> str:
    """Name this worker, for diagnostics and for returning chunks after a hard stop.

    Two live workers must never carry the same name: the second would take over the first's
    chunks as if they were orphans.
    """
    given = os.environ.get(WORKER_ID_VARIABLE, "").strip()
    return given or f"{socket.gethostname()}:{os.getpid()}"


async def claim(conn: psycopg.AsyncConnection, worker_id: str, batch_size: int) -> list[Chunk]:
    """Claim up to `batch_size` pending chunks.

    Two workers claiming at the same time get disjoint sets: the row lock and `SKIP LOCKED`
    take care of it, without either one waiting for the other.
    """
    cursor = await conn.execute(CLAIM, (worker_id, LEASE_TTL, batch_size))
    rows = await cursor.fetchall()
    return [
        Chunk(
            id=row[0],
            job_id=str(row[1]),
            seq=row[2],
            payload=row[3],
            task_count=row[4],
            attempts=row[5],
            final=row[6],
            weight=row[7],
            previous_progress=row[8],
        )
        for row in rows
    ]


async def start_jobs(conn: psycopg.AsyncConnection, job_ids: Iterable[str]) -> list[str]:
    """Mark as running the jobs still pending among these, and announce it.

    The transition and its state event share a transaction, under each row's lock: the
    identifier of the `running` thus precedes those of the progress events and of the `done`,
    however many chunks finish at the same time.

    Returns:
        The jobs this call has made running.
    """
    ids = sorted(set(job_ids))
    if not ids:
        return []
    async with conn.transaction():
        rows = await (await conn.execute(START_JOBS, (ids,))).fetchall()
        for job_id, finalizing in rows:
            await record_event(
                conn, str(job_id), "state", {"state": "running", **({"finalizing": True} if finalizing else {})}
            )
    return [str(row[0]) for row in rows]


@dataclass(frozen=True)
class Recovery:
    """What a recovery of orphaned chunks did.

    Attributes:
        requeued: Chunks put back in the queue.
        abandoned_jobs: Jobs of which at least one chunk has just been set aside after its
            attempts. That chunk may have been the last of its job: the caller must conclude
            these jobs, otherwise a job with nothing left running would stay "running" forever.
    """

    requeued: int
    abandoned_jobs: frozenset[str]


@dataclass(frozen=True)
class Finished:
    """What finishing a chunk produced, beyond the chunk itself.

    Attributes:
        started_job: This chunk is the first finished of its job, which has just become
            running. This is the moment to announce the transition: without an event, an
            interface would keep showing "pending" under a bar that moves.
    """

    started_job: bool


class QuarantinedItem(Protocol):
    """What the queue reads from a quarantined item.

    A protocol rather than the model from the job kinds' contract: the queue is the bottom
    layer, it must import nothing from what builds on it.
    """

    @property
    def item_id(self) -> str: ...  # noqa: D102

    @property
    def reason(self) -> str: ...  # noqa: D102

    @property
    def detail(self) -> dict[str, Any] | None: ...  # noqa: D102


async def record_event(conn: psycopg.AsyncConnection, job_id: str, event_type: str, payload: dict[str, Any]) -> None:
    """Record a progress event.

    Its counters are **absolute**, never increments: sequence identifiers are assigned before
    the commit, so two concurrent transactions can make their events visible out of order. A
    reader that skips one must be able to rely on the next.

    A **state** event, on the other hand, has no next one to repair it: it must be written in
    the transaction that changes the state, so that the order of identifiers is the order of
    states.
    """
    await conn.execute(RECORD_EVENT, (job_id, event_type, Jsonb(payload), NOTIFY_CHANNEL))


async def finish(
    conn: psycopg.AsyncConnection,
    chunk: Chunk,
    produced: int | None = None,
    skipped: int = 0,
    quarantined: Sequence[QuarantinedItem] = (),
    processed: Processed | None = None,
) -> Finished | None:
    """Mark a chunk finished, record its outcome, and advance its job's progress.

    The outcome, the quarantine, the progress and its events are written in a single
    transaction: a chunk cannot be counted done without its set-aside items being recorded
    nor without the interface learning of it. The `running` event of the first finished chunk
    is written here too, under the job row's lock: this is what guarantees that its identifier
    precedes that of the `done` the last chunk will write. What the chunk processed goes to the
    history of the runs in the same transaction (JOB-165): its rows are written by now, and a
    history that refuses it loses it, said in the log, without holding the chunk back.

    Args:
        conn: The chunk's connection.
        chunk: The claimed chunk.
        produced: Tasks produced. By default, all those that are neither skipped nor
            quarantined.
        skipped: Tasks not applicable, or that an earlier job already processed.
        quarantined: Failed items.
        processed: What the chunk's kind listed as processed (`JobWriter.listed`).

    Returns:
        None if the chunk had been taken over by another worker in the meantime; the caller
        must then discard its result rather than overwrite its successor's, and nothing it
        processed is recorded.
    """
    if produced is None:
        produced = chunk.task_count - skipped - len(quarantined)
    async with conn.transaction():
        row = await (await conn.execute(FINISH, (produced, skipped, chunk.id, chunk.attempts))).fetchone()
        if row is None:
            return None
        await record_processed(conn, chunk.job_id, processed)
        for item in quarantined:
            await conn.execute(
                QUARANTINE,
                (chunk.job_id, chunk.id, item.item_id, item.reason, Jsonb(item.detail) if item.detail else None),
            )
        if chunk.final:
            # The closing step carries no task: the job's progress is that of its work, which its
            # last chunk already brought to its total, and the job was running long before.
            return Finished(started_job=False)
        advanced = await (await conn.execute(ADVANCE_JOB, {"job": row[0], "tasks": row[1]})).fetchone()
        started = bool(advanced and advanced[0])
        if started:
            await record_event(conn, chunk.job_id, "state", {"state": "running"})
        if advanced is not None:
            await _record_job_progress(conn, chunk.job_id)
    return Finished(started_job=started)


async def record_progress(conn: psycopg.AsyncConnection, chunk: Chunk, done: int) -> bool:
    """Record how far a running chunk got, and announce its job's progress.

    Args:
        conn: The chunk's connection.
        chunk: The running chunk.
        done: Its tasks done so far.

    Returns:
        False if the chunk no longer belonged to this worker: nothing is recorded.
    """
    async with conn.transaction():
        row = await (await conn.execute(RECORD_PROGRESS, (done, chunk.id, chunk.attempts))).fetchone()
        if row is None:
            return False
        await _record_job_progress(conn, chunk.job_id)
    return True


async def announce_progress(conn: psycopg.AsyncConnection, job_id: str) -> None:
    """Announce a job's progress as it stands: after a chunk claimed again, which starts over from zero."""
    async with conn.transaction():
        await _record_job_progress(conn, job_id)


async def _record_job_progress(conn: psycopg.AsyncConnection, job_id: str) -> None:
    """Announce a job's progress, its running chunks' included: absolute counters, as every progress event."""
    await conn.execute(LOCK_JOB_FOR_PROGRESS, (job_id,))
    progress = await (await conn.execute(JOB_PROGRESS, (job_id,))).fetchone()
    if progress is not None:
        await record_event(conn, job_id, "progress", {"done_tasks": progress[0], "total_tasks": progress[1]})


async def retry_later(
    conn: psycopg.AsyncConnection,
    chunk: Chunk,
    error: dict[str, Any],
    max_attempts: int = MAX_ATTEMPTS,
    processed: Processed | None = None,
) -> str | None:
    """Return to the queue, after a delay, a chunk that hit a transient failure.

    What it processed before the failure — the images written before a write that stayed busy — goes to
    the history of the runs in the same transaction, if the chunk still belonged to it (JOB-165).

    Args:
        conn: The chunk's connection.
        chunk: The claimed chunk.
        error: Why, as the chunk says it.
        max_attempts: How many attempts a chunk gets before it is set aside.
        processed: What the chunk's kind listed as processed (`JobWriter.listed`).

    Returns:
        `pending` if it will be replayed, `error` if it has used up its attempts, None if the
        chunk no longer belonged to it.
    """
    async with conn.transaction():
        row = await (
            await conn.execute(
                RETRY,
                {
                    "max_attempts": max_attempts,
                    "base": RETRY_BASE_DELAY,
                    "cap": RETRY_MAX_DELAY,
                    "error": Jsonb(error),
                    "id": chunk.id,
                    "attempts": chunk.attempts,
                },
            )
        ).fetchone()
        if row is None:
            return None
        await record_processed(conn, chunk.job_id, processed)
    return row[0]


async def refresh_lease(conn: psycopg.AsyncConnection, chunk: Chunk) -> bool:
    """Extend the lease of a running chunk.

    Returns:
        False if the chunk no longer belongs to it: its lease expired and another took it over.
    """
    return (await conn.execute(REFRESH_LEASE, (LEASE_TTL, chunk.id, chunk.attempts))).rowcount > 0


async def fail(
    conn: psycopg.AsyncConnection, chunk: Chunk, error: dict[str, Any], processed: Processed | None = None
) -> bool:
    """Mark a chunk failed. Same guard as `finish`.

    What it processed before it failed — the images written before the one that failed the write — goes to
    the history of the runs in the same transaction, if the chunk still belonged to it (JOB-165): a job
    submitted again proposes none of it a second time.

    Args:
        conn: The chunk's connection.
        chunk: The claimed chunk.
        error: Why, as the chunk says it.
        processed: What the chunk's kind listed as processed (`JobWriter.listed`).

    Returns:
        False if the chunk no longer belonged to it: nothing is recorded.
    """
    async with conn.transaction():
        cursor = await conn.execute(FAIL, (Jsonb(error), chunk.id, chunk.attempts))
        if await cursor.fetchone() is None:
            return False
        await record_processed(conn, chunk.job_id, processed)
    return True


async def release(conn: psycopg.AsyncConnection, chunk: Chunk) -> bool:
    """Put a chunk back in the queue without executing it."""
    return (await conn.execute(RELEASE, (chunk.id, chunk.attempts))).rowcount > 0


async def cancel_chunk(conn: psycopg.AsyncConnection, chunk: Chunk) -> bool:
    """Take out of the queue a chunk whose job was cancelled."""
    return (await conn.execute(CANCEL_CHUNK, (chunk.id, chunk.attempts))).rowcount > 0


async def release_own(conn: psycopg.AsyncConnection, worker_id: str, max_attempts: int = MAX_ATTEMPTS) -> Recovery:
    """Return the chunks left behind by a previous run of this same worker.

    The lease would eventually free them anyway; returning them at startup turns a two-minute
    recovery into an immediate one. Those that have used up their attempts are set aside, as
    by the lease recovery.
    """
    async with conn.transaction():
        requeued = len(await (await conn.execute(RELEASE_OWN, (worker_id, max_attempts))).fetchall())
        abandoned = await (await conn.execute(ABANDON_OWN, (worker_id, max_attempts))).fetchall()
    return Recovery(requeued=requeued, abandoned_jobs=frozenset(str(row[0]) for row in abandoned))


async def reclaim_expired(conn: psycopg.AsyncConnection, max_attempts: int = MAX_ATTEMPTS) -> Recovery:
    """Put back in the queue the chunks whose lease expired, set aside those that keep failing."""
    async with conn.transaction():
        requeued = len(await (await conn.execute(RECLAIM_EXPIRED, (max_attempts,))).fetchall())
        abandoned = await (await conn.execute(ABANDON_EXHAUSTED, (max_attempts,))).fetchall()
    return Recovery(requeued=requeued, abandoned_jobs=frozenset(str(row[0]) for row in abandoned))


async def is_cancelled(conn: psycopg.AsyncConnection, job_id: str) -> bool:
    """Has a cancellation been requested for this job?"""
    row = await (await conn.execute(IS_CANCELLED, (job_id,))).fetchone()
    return row is not None and bool(row[0])


async def release_final(conn: psycopg.AsyncConnection, job_id: str) -> bool:
    """Put a job's final chunk in the queue, if the job's other chunks are all done.

    To call inside the transaction that settles the job, once it holds the lock on the job's row
    (`runner.settle`), so that the release and its event commit together and no chunk is counted
    done meanwhile.

    Returns:
        True if this call released it: the job is finalizing, and must not be settled yet.
    """
    return await (await conn.execute(RELEASE_FINAL, {"job": job_id})).fetchone() is not None
