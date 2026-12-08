# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests of the worker's claim primitives."""

import asyncio
import logging
import os
from dataclasses import dataclass
from types import SimpleNamespace

import psycopg
import pytest
from pixano_worker import queue
from pixano_worker.history import HISTORY_SCHEMA, DatasetKey, Processed
from pixano_worker.schema import SCHEMA_NAME


def _enqueue(db: psycopg.Connection, chunks: int, tasks_per_chunk: int = 10) -> str:
    row = db.execute(
        f"INSERT INTO {SCHEMA_NAME}.jobs (kind, dataset, total_tasks, state) "
        "VALUES ('dummy', 'ds', %s, 'pending') RETURNING id",
        (chunks * tasks_per_chunk,),
    ).fetchone()
    assert row is not None
    job = str(row[0])
    db.execute(
        f"INSERT INTO {SCHEMA_NAME}.job_chunks (job_id, seq, payload, task_count) "
        "SELECT %s, g, jsonb_build_object('item_ids', jsonb_build_array(g)), %s "
        "FROM generate_series(0, %s) g",
        (job, tasks_per_chunk, chunks - 1),
    )
    return job


class TestWorkerIdentity:
    """A worker launched by hand changes pid on every relaunch: it must be possible to give it its identity."""

    def test_defaults_to_host_and_pid(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv(queue.WORKER_ID_VARIABLE, raising=False)

        assert queue.worker_identity().endswith(f":{os.getpid()}")

    def test_takes_the_identity_the_deployment_gives(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv(queue.WORKER_ID_VARIABLE, " worker-gpu-1 ")

        assert queue.worker_identity() == "worker-gpu-1"

    async def test_a_given_identity_takes_its_chunks_back_after_a_restart(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """This is what the identity buys: immediate recovery, without waiting for the lease."""
        monkeypatch.setenv(queue.WORKER_ID_VARIABLE, "worker-by-hand")
        _enqueue(db, 2)
        await queue.claim(adb, queue.worker_identity(), 2)

        recovered = await queue.release_own(adb, queue.worker_identity())

        assert recovered.requeued == 2


class TestClaim:
    async def test_claims_up_to_the_batch_size(self, db: psycopg.Connection, adb: psycopg.AsyncConnection) -> None:
        _enqueue(db, 10)

        claimed = await queue.claim(adb, "worker-a", 4)

        assert len(claimed) == 4
        assert all(chunk.attempts == 1 for chunk in claimed)
        assert claimed[0].payload == {"item_ids": [0]}

    async def test_claims_in_order(self, db: psycopg.Connection, adb: psycopg.AsyncConnection) -> None:
        """FIFO order: a job submitted earlier is served earlier."""
        _enqueue(db, 10)

        claimed = await queue.claim(adb, "worker-a", 3)

        assert [chunk.seq for chunk in claimed] == [0, 1, 2]

    async def test_a_claimed_job_is_running_before_any_of_its_chunks_finishes(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """A long first chunk left the job "pending"."""
        job = _enqueue(db, 4)
        claimed = await queue.claim(adb, "worker-a", 2)

        started = await queue.start_jobs(adb, (chunk.job_id for chunk in claimed))

        assert started == [job]
        row = db.execute(f"SELECT state FROM {SCHEMA_NAME}.jobs WHERE id = %s", (job,)).fetchone()
        assert row == ("running",)
        events = db.execute(
            f"SELECT type, payload FROM {SCHEMA_NAME}.job_events WHERE job_id = %s ORDER BY id", (job,)
        ).fetchall()
        assert events == [("state", {"state": "running"})]

    async def test_starting_a_job_twice_announces_it_once(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Two workers claim chunks of the same job: only one makes the transition."""
        job = _enqueue(db, 4)
        first = await queue.claim(adb, "worker-a", 1)
        second = await queue.claim(adb, "worker-b", 1)

        assert await queue.start_jobs(adb, [first[0].job_id]) == [job]
        assert await queue.start_jobs(adb, [second[0].job_id]) == []

        count = db.execute(f"SELECT count(*) FROM {SCHEMA_NAME}.job_events WHERE job_id = %s", (job,)).fetchone()
        assert count == (1,)

    async def test_an_empty_queue_returns_nothing(self, db: psycopg.Connection, adb: psycopg.AsyncConnection) -> None:
        assert await queue.claim(adb, "worker-a", 8) == []

    async def test_a_claimed_chunk_is_no_longer_claimable(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        _enqueue(db, 4)
        await queue.claim(adb, "worker-a", 4)

        assert await queue.claim(adb, "worker-b", 4) == []

    async def test_two_workers_never_take_the_same_chunk(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, postgres_url: str
    ) -> None:
        """The queue's central property, through the real code this time."""
        _enqueue(db, 300)
        taken: dict[str, list[int]] = {"a": [], "b": []}
        failures: list[str] = []

        async def drain(name: str) -> None:
            try:
                async with await psycopg.AsyncConnection.connect(postgres_url, autocommit=True) as conn:
                    while True:
                        chunks = await queue.claim(conn, name, 16)
                        if not chunks:
                            return
                        taken[name].extend(chunk.id for chunk in chunks)
                        for chunk in chunks:
                            await queue.finish(conn, chunk)
            except Exception as exc:  # pragma: no cover - surfaced by the assertion
                failures.append(f"{name}: {exc!r}")

        await asyncio.gather(*(drain(name) for name in taken))

        assert failures == []
        assert set(taken["a"]) & set(taken["b"]) == set()
        assert len(set(taken["a"]) | set(taken["b"])) == 300
        left = db.execute(f"SELECT count(*) FROM {SCHEMA_NAME}.job_chunks WHERE state <> 'done'").fetchone()
        assert left is not None and left[0] == 0


class TestFinish:
    async def test_announces_the_job_running_then_its_progress_in_the_same_transaction(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Emitted after the fact, `running` could follow `done`.

        This is the safety net for the case where the mark set at claim time was missed: here
        it is not set at all, and it is the first finished chunk that must announce it.
        """
        job = _enqueue(db, 2, tasks_per_chunk=10)
        chunks = await queue.claim(adb, "worker-a", 2)

        for chunk in chunks:
            await queue.finish(adb, chunk)

        events = db.execute(
            f"SELECT type, payload FROM {SCHEMA_NAME}.job_events WHERE job_id = %s ORDER BY id", (job,)
        ).fetchall()
        assert events == [
            ("state", {"state": "running"}),
            ("progress", {"done_tasks": 10, "total_tasks": 20}),
            ("progress", {"done_tasks": 20, "total_tasks": 20}),
        ]

    async def test_advances_the_job_progress(self, db: psycopg.Connection, adb: psycopg.AsyncConnection) -> None:
        job = _enqueue(db, 5, tasks_per_chunk=10)
        chunks = await queue.claim(adb, "worker-a", 2)

        outcomes = [await queue.finish(adb, chunk) for chunk in chunks]

        assert [finished.started_job for finished in outcomes if finished] == [True, False]

        row = db.execute(f"SELECT state, done_tasks FROM {SCHEMA_NAME}.jobs WHERE id = %s", (job,)).fetchone()
        assert row == ("running", 20)

    async def test_a_stale_worker_cannot_finish_a_stolen_chunk(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Without this guard, a slow worker would overwrite its successor's result."""
        job = _enqueue(db, 1)
        chunk = (await queue.claim(adb, "worker-a", 1))[0]
        db.execute(
            f"UPDATE {SCHEMA_NAME}.job_chunks SET lease_until = now() - interval '1 minute' WHERE state = 'running'"
        )
        await queue.reclaim_expired(adb)
        await queue.claim(adb, "worker-b", 1)

        assert await queue.finish(adb, chunk) is None

        row = db.execute(f"SELECT done_tasks FROM {SCHEMA_NAME}.jobs WHERE id = %s", (job,)).fetchone()
        assert row is not None and row[0] == 0


class TestRecovery:
    async def test_an_expired_lease_returns_the_chunk(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        _enqueue(db, 3)
        await queue.claim(adb, "worker-a", 3)
        db.execute(
            f"UPDATE {SCHEMA_NAME}.job_chunks SET lease_until = now() - interval '1 minute' WHERE state = 'running'"
        )

        recovery = await queue.reclaim_expired(adb)

        assert (recovery.requeued, recovery.abandoned_jobs) == (3, frozenset())
        assert len(await queue.claim(adb, "worker-b", 3)) == 3

    async def test_a_chunk_that_keeps_killing_workers_is_set_aside(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Without a cap, a chunk that brings its worker down would make the queue loop.

        The lease is only backdated on running chunks: a set-aside chunk no longer has one,
        and the schema constraint would in any case refuse to give it one back.
        """
        job = _enqueue(db, 1)
        outcomes = []
        for _ in range(queue.MAX_ATTEMPTS):
            await queue.claim(adb, "worker-a", 1)
            db.execute(
                f"UPDATE {SCHEMA_NAME}.job_chunks SET lease_until = now() - interval '1 minute' "
                "WHERE state = 'running'"
            )
            outcomes.append(await queue.reclaim_expired(adb))

        assert outcomes[-1] == queue.Recovery(0, frozenset({job})), f"expected abandon on the last round: {outcomes}"
        row = db.execute(f"SELECT state, error FROM {SCHEMA_NAME}.job_chunks").fetchone()
        assert row is not None and row[0] == "error"
        assert row[1]["reason"] == "abandoned after its attempts"
        assert await queue.claim(adb, "worker-b", 1) == []

    async def test_a_restarted_worker_returns_its_own_chunks_at_once(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """The lease would eventually return them; returning them at startup avoids a two-minute wait."""
        _enqueue(db, 5)
        await queue.claim(adb, "worker-a", 3)

        recovery = await queue.release_own(adb, "worker-a")

        assert recovery == queue.Recovery(3, frozenset())
        assert len(await queue.claim(adb, "worker-a", 5)) == 5

    async def test_another_workers_chunks_are_left_alone(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        _enqueue(db, 4)
        await queue.claim(adb, "worker-a", 2)

        assert await queue.release_own(adb, "worker-b") == queue.Recovery(0, frozenset())

    async def test_a_chunk_that_kills_its_worker_at_every_restart_is_set_aside(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """This path did not look at the attempts.

        With an automatic restart, a chunk that crashes its worker — an image that blows up
        the memory — relaunched it endlessly: claimed, crash, returned, claimed.
        """
        job = _enqueue(db, 1)
        recoveries = []
        for _ in range(queue.MAX_ATTEMPTS):
            await queue.claim(adb, "worker-a", 1)
            recoveries.append(await queue.release_own(adb, "worker-a"))

        assert recoveries[-1] == queue.Recovery(0, frozenset({job}))
        assert await queue.claim(adb, "worker-a", 1) == []


class TestCancellation:
    async def test_reports_whether_a_job_was_cancelled(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        running = _enqueue(db, 2)
        cancelled = _enqueue(db, 2)
        db.execute(f"UPDATE {SCHEMA_NAME}.jobs SET cancel_requested_at = now() WHERE id = %s", (cancelled,))

        assert await queue.is_cancelled(adb, running) is False
        assert await queue.is_cancelled(adb, cancelled) is True

    async def test_a_released_chunk_goes_back_to_the_queue(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """What a worker does when it sees the cancellation between two batches."""
        _enqueue(db, 2)
        chunk = (await queue.claim(adb, "worker-a", 1))[0]

        assert await queue.release(adb, chunk)

        row = db.execute(
            f"SELECT state, claimed_by, lease_until FROM {SCHEMA_NAME}.job_chunks WHERE id = %s",
            (chunk.id,),
        ).fetchone()
        assert row == ("pending", None, None)


class TestLeaseDuration:
    def test_the_lease_outlives_the_liveness_window(self) -> None:
        """A chunk must not be stolen before we have noticed that its holder is dead."""
        assert queue.LEASE_TTL.total_seconds() > queue.MAX_HEARTBEAT_AGE_S


class TestRetryLater:
    """A transient failure returns the chunk to the queue, but not right away."""

    async def test_the_chunk_goes_back_but_is_not_claimable_yet(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Replayed at once against an inference that is restarting, it would use up its attempts."""
        _enqueue(db, 1)
        chunk = (await queue.claim(adb, "worker-a", 1))[0]

        state = await queue.retry_later(adb, chunk, {"reason": "transient failure"})

        assert state == "pending"
        assert await queue.claim(adb, "worker-a", 1) == []
        row = db.execute(
            f"SELECT extract(epoch FROM available_at - now()), error->>'reason' FROM {SCHEMA_NAME}.job_chunks"
        ).fetchone()
        assert row is not None
        assert float(row[0]) == pytest.approx(queue.RETRY_BASE_DELAY.total_seconds(), abs=2)
        assert row[1] == "transient failure"

    async def test_the_delay_doubles_with_each_attempt(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        _enqueue(db, 1)
        delays = []
        for _ in range(3):
            chunk = (await queue.claim(adb, "worker-a", 1))[0]
            await queue.retry_later(adb, chunk, {"reason": "transient failure"})
            row = db.execute(
                f"SELECT extract(epoch FROM available_at - now()) FROM {SCHEMA_NAME}.job_chunks"
            ).fetchone()
            assert row is not None
            delays.append(float(row[0]))
            db.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET available_at = now()")

        base = queue.RETRY_BASE_DELAY.total_seconds()
        assert delays == pytest.approx([base, base * 2, base * 4], abs=2)

    async def test_a_failure_that_never_passes_is_set_aside(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        _enqueue(db, 1)
        states = []
        for _ in range(queue.MAX_ATTEMPTS):
            chunk = (await queue.claim(adb, "worker-a", 1))[0]
            states.append(await queue.retry_later(adb, chunk, {"reason": "transient failure"}))
            db.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET available_at = now()")

        assert states == ["pending"] * (queue.MAX_ATTEMPTS - 1) + ["error"]
        assert await queue.claim(adb, "worker-a", 1) == []

    async def test_a_stale_worker_cannot_send_back_a_stolen_chunk(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        _enqueue(db, 1)
        chunk = (await queue.claim(adb, "worker-a", 1))[0]
        await queue.release(adb, chunk)
        await queue.claim(adb, "worker-b", 1)

        assert await queue.retry_later(adb, chunk, {"reason": "transient failure"}) is None


class TestRetriedJob:
    """A job retried through the API reopens its chunks with a fresh attempts count.

    `attempts` never goes backwards — it is the fencing token — so the count starts over from
    a floor.
    """

    @staticmethod
    def _reopen_like_the_api(db: psycopg.Connection, chunk_id: int) -> None:
        db.execute(
            f"UPDATE {SCHEMA_NAME}.job_chunks SET state = 'pending', attempts_floor = attempts, claimed_by = NULL, "
            "error = NULL, available_at = now() WHERE id = %s",
            (chunk_id,),
        )

    async def test_a_reopened_chunk_has_its_attempts_again(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        _enqueue(db, 1)
        chunk = (await queue.claim(adb, "worker-a", 1))[0]
        db.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET attempts = %s WHERE id = %s", (queue.MAX_ATTEMPTS, chunk.id))
        exhausted = queue.Chunk(**{**chunk.__dict__, "attempts": queue.MAX_ATTEMPTS})
        assert await queue.retry_later(adb, exhausted, {"reason": "x"}) == "error"

        self._reopen_like_the_api(db, chunk.id)
        again = (await queue.claim(adb, "worker-a", 1))[0]

        # First attempt of the new count: returned to the queue, not set aside, and with no
        # delay inherited from the old count.
        assert again.attempts == queue.MAX_ATTEMPTS + 1
        assert await queue.retry_later(adb, again, {"reason": "x"}) == "pending"
        delay = db.execute(
            f"SELECT available_at - now() FROM {SCHEMA_NAME}.job_chunks WHERE id = %s", (chunk.id,)
        ).fetchone()
        assert delay is not None and delay[0] <= queue.RETRY_BASE_DELAY

    async def test_the_fencing_token_still_holds_across_a_retry(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """A worker from the previous run, coming back late, cannot write over the new one."""
        _enqueue(db, 1)
        stale = (await queue.claim(adb, "worker-a", 1))[0]
        db.execute(
            f"UPDATE {SCHEMA_NAME}.job_chunks SET state = 'error', lease_until = NULL WHERE id = %s", (stale.id,)
        )
        self._reopen_like_the_api(db, stale.id)
        await queue.claim(adb, "worker-b", 1)

        assert await queue.finish(adb, stale) is None


class TestLeaseRefresh:
    async def test_extends_the_lease_of_a_running_chunk(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        _enqueue(db, 1)
        chunk = (await queue.claim(adb, "worker-a", 1))[0]
        db.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET lease_until = now() + interval '5 seconds'")

        assert await queue.refresh_lease(adb, chunk)

        row = db.execute(f"SELECT extract(epoch FROM lease_until - now()) FROM {SCHEMA_NAME}.job_chunks").fetchone()
        assert row is not None and float(row[0]) == pytest.approx(queue.LEASE_TTL.total_seconds(), abs=2)

    async def test_a_worker_cannot_extend_the_lease_of_its_successor(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Otherwise a worker that lost its chunk would keep it out of reach indefinitely."""
        _enqueue(db, 1)
        chunk = (await queue.claim(adb, "worker-a", 1))[0]
        await queue.release(adb, chunk)
        await queue.claim(adb, "worker-b", 1)

        assert await queue.refresh_lease(adb, chunk) is False


class TestOutcome:
    @dataclass(frozen=True)
    class Item:
        item_id: str
        reason: str
        detail: dict | None = None

    async def test_records_counts_and_quarantine(self, db: psycopg.Connection, adb: psycopg.AsyncConnection) -> None:
        _enqueue(db, 1, tasks_per_chunk=10)
        chunk = (await queue.claim(adb, "worker-a", 1))[0]

        await queue.finish(
            adb,
            chunk,
            produced=7,
            skipped=1,
            quarantined=[self.Item("a", "unreadable"), self.Item("b", "unreadable", {"code": 500})],
        )

        assert db.execute(f"SELECT produced, skipped FROM {SCHEMA_NAME}.job_chunks").fetchone() == (7, 1)
        items = db.execute(f"SELECT item_id, reason, detail FROM {SCHEMA_NAME}.job_items ORDER BY item_id").fetchall()
        assert items == [("a", "unreadable", None), ("b", "unreadable", {"code": 500})]

    async def test_produced_defaults_to_what_is_left(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        _enqueue(db, 1, tasks_per_chunk=10)
        chunk = (await queue.claim(adb, "worker-a", 1))[0]

        await queue.finish(adb, chunk, skipped=2, quarantined=[self.Item("a", "unreadable")])

        assert db.execute(f"SELECT produced, skipped FROM {SCHEMA_NAME}.job_chunks").fetchone() == (7, 2)

    async def test_a_replayed_chunk_replaces_its_quarantine(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """The `kill -9` case between the LanceDB write and the commit: the chunk is redone."""
        job = _enqueue(db, 1, tasks_per_chunk=10)
        chunk = (await queue.claim(adb, "worker-a", 1))[0]
        await queue.finish(adb, chunk, quarantined=[self.Item("a", "first time")])
        db.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET state = 'pending', produced = NULL, skipped = NULL")
        chunk = (await queue.claim(adb, "worker-b", 1))[0]

        await queue.finish(adb, chunk, quarantined=[self.Item("a", "second time")])

        items = db.execute(f"SELECT item_id, reason FROM {SCHEMA_NAME}.job_items WHERE job_id = %s", (job,)).fetchall()
        assert items == [("a", "second time")]

    async def test_two_chunks_finishing_together_with_quarantined_items_do_not_deadlock(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, postgres_url: str
    ) -> None:
        """On the stack, every chunk of a job abandoned for a deadlock.

        Recording a quarantined item takes a KEY SHARE lock on its job's row, through the
        foreign key. Two chunks of one job finishing at once both held it, then both asked to
        lock the row for update, each waiting for the other. Here the second chunk stands still
        right after recording its item, as its transaction does before advancing the job: the
        first must still be able to finish, rather than wait on it.
        """
        job = _enqueue(db, 2)
        first, second = await queue.claim(adb, "worker-a", 2)
        with psycopg.connect(postgres_url) as other:
            other.execute(queue.QUARANTINE, (job, second.id, "img-2", "refused", None))
            await adb.execute("SET lock_timeout = '2s'")

            finished = await queue.finish(adb, first, quarantined=[self.Item("img-1", "refused")])

            other.rollback()
        assert finished is not None


class TestWhatAChunkProcessed:
    """What a chunk's kind listed as processed goes to the history of the runs in the transaction that ends the
    chunk's attempt — finished, failed or handed back —, once that attempt's fenced statement matched (JOB-40,
    JOB-165)."""

    DATASET = DatasetKey("ds", "2026-12-07T10:00:00+00:00")

    @classmethod
    def _processed(cls, *view_ids: str) -> Processed:
        """What a detection's chunk listed: one request per image, on record r1."""
        return Processed(cls.DATASET, {f"request-{view_id}": ("r1", view_id) for view_id in view_ids}, "yolo", "ckpt")

    @staticmethod
    async def _end(conn: psycopg.AsyncConnection, chunk: queue.Chunk, end: str, processed: Processed) -> bool:
        """End the chunk's attempt the way named; whether the chunk still belonged to it."""
        if end == "finish":
            return await queue.finish(conn, chunk, processed=processed) is not None
        if end == "fail":
            return await queue.fail(conn, chunk, {"reason": "its second image failed the write"}, processed=processed)
        return await queue.retry_later(conn, chunk, {"reason": "transient failure"}, processed=processed) is not None

    @staticmethod
    def _recorded(db: psycopg.Connection) -> list[tuple[str, ...]]:
        return db.execute(
            "SELECT dataset_id, dataset_creation_date, request_id, job_id::text, record_id, key "
            f"FROM {HISTORY_SCHEMA}.processed ORDER BY request_id"
        ).fetchall()

    @pytest.mark.parametrize("end", ["finish", "fail", "retry_later"])
    async def test_is_recorded_with_the_end_of_the_attempt(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, end: str
    ) -> None:
        """Failed or handed back too: what it wrote before is not proposed again by a job submitted again."""
        job = _enqueue(db, 1)
        (chunk,) = await queue.claim(adb, "worker-a", 1)

        assert await self._end(adb, chunk, end, self._processed("v2", "v1"))

        assert self._recorded(db) == [
            ("ds", self.DATASET.creation_date, "request-v1", job, "r1", "v1"),
            ("ds", self.DATASET.creation_date, "request-v2", job, "r1", "v2"),
        ]

    @pytest.mark.parametrize("end", ["finish", "fail", "retry_later"])
    async def test_an_attempt_the_chunk_no_longer_belongs_to_records_nothing(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, end: str
    ) -> None:
        """Its lease went to another worker, which does the work again and records it."""
        _enqueue(db, 1)
        (stale,) = await queue.claim(adb, "worker-a", 1)
        db.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET lease_until = now() - interval '1 minute'")
        await queue.reclaim_expired(adb)
        await queue.claim(adb, "worker-b", 1)

        assert not await self._end(adb, stale, end, self._processed("v1"))

        assert self._recorded(db) == []

    async def test_what_it_processed_goes_with_the_end_of_the_attempt_or_not_at_all(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """One transaction: a chunk whose end the database refuses is still running, and recorded nothing."""
        _enqueue(db, 1)
        (chunk,) = await queue.claim(adb, "worker-a", 1)
        unnamed = SimpleNamespace(item_id=None, reason="refused", detail=None)

        with pytest.raises(psycopg.errors.NotNullViolation):
            await queue.finish(adb, chunk, quarantined=[unnamed], processed=self._processed("v1"))

        assert self._recorded(db) == []
        assert db.execute(f"SELECT state FROM {SCHEMA_NAME}.job_chunks").fetchall() == [("running",)]

    @pytest.mark.parametrize("end", ["finish", "fail", "retry_later"])
    async def test_a_connection_lost_while_recording_leaves_the_attempt_as_it_was(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, monkeypatch: pytest.MonkeyPatch, end: str
    ) -> None:
        """The fenced statement and the history's rows commit together: a connection lost between the two commits
        neither, and the chunk is left to its lease, whose next attempt records what it processes. Committed alone,
        the end of the attempt would lose its list, and a later identical job would propose that work again."""
        _enqueue(db, 1)
        (chunk,) = await queue.claim(adb, "worker-a", 1)

        async def lost(*_args: object) -> bool:
            raise psycopg.OperationalError("server closed the connection unexpectedly")

        monkeypatch.setattr(queue, "record_processed", lost)

        with pytest.raises(psycopg.OperationalError):
            await self._end(adb, chunk, end, self._processed("v1"))

        assert db.execute(f"SELECT state, attempts, error FROM {SCHEMA_NAME}.job_chunks").fetchall() == [
            ("running", chunk.attempts, None)
        ]

    async def test_a_history_that_refuses_its_rows_lets_the_chunk_end(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Under a savepoint: the chunk is done all the same, and the log says what the history lost. A later
        identical job asks its model again, which fails safe."""
        job = _enqueue(db, 1)
        (chunk,) = await queue.claim(adb, "worker-a", 1)
        db.execute(f"DROP TABLE {HISTORY_SCHEMA}.processed")

        with caplog.at_level(logging.ERROR, logger="pixano-worker"):
            assert await queue.finish(adb, chunk, processed=self._processed("v1")) is not None

        assert db.execute(f"SELECT state FROM {SCHEMA_NAME}.job_chunks").fetchall() == [("done",)]
        assert f"history {HISTORY_SCHEMA} refused the 1 request(s) a chunk of job {job} processed" in caplog.text

    async def test_a_history_a_migration_holds_lets_the_chunk_end(
        self,
        db: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        postgres_url: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A newer worker's migration locks the history's tables while the chunk ends: the record gives up — a lock
        that waited too long, or a deadlock with the migration —, an operational error on a connection that still
        serves the queue. The chunk is done all the same, rather than computed again through its lease until its
        attempts run out (JOB-165)."""
        job = _enqueue(db, 1)
        (chunk,) = await queue.claim(adb, "worker-a", 1)
        await adb.execute("SET lock_timeout = '50ms'")

        with psycopg.connect(postgres_url) as migrating, caplog.at_level(logging.ERROR, logger="pixano-worker"):
            migrating.execute(f"LOCK TABLE {HISTORY_SCHEMA}.runs IN ACCESS EXCLUSIVE MODE")
            assert await queue.finish(adb, chunk, processed=self._processed("v1")) is not None
            migrating.rollback()

        assert db.execute(f"SELECT state FROM {SCHEMA_NAME}.job_chunks").fetchall() == [("done",)]
        assert self._recorded(db) == []
        assert f"history {HISTORY_SCHEMA} refused the 1 request(s) a chunk of job {job} processed" in caplog.text
        assert "LockNotAvailable" in caplog.text

    async def test_a_chunk_that_listed_nothing_records_nothing(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Nor a run: the history knows the job from its planning."""
        _enqueue(db, 1)
        (chunk,) = await queue.claim(adb, "worker-a", 1)

        assert await queue.finish(adb, chunk) is not None

        assert self._recorded(db) == []
        assert db.execute(f"SELECT count(*) FROM {HISTORY_SCHEMA}.runs").fetchone() == (0,)
