# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests of the history of the runs: its migrations, and what the engine records and reads in it.

What the history keeps of a job, and of what its chunks processed, outlives the queue (JOB-163). It lives in a
schema of its own, which only goes forward, one migration at a time, and is never dropped (JOB-164). Only the
engine reads and writes it, in the transactions of the queue (JOB-165): the runs the planning records are tested
with the runner, in test_runner.py.
"""

import hashlib
import logging
import threading
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from conftest import _refuse_a_populated_database
from pixano_worker import history
from pixano_worker.history import (
    HISTORY_SCHEMA,
    MIGRATION_LOCK,
    DatasetKey,
    HistoryLookupError,
    HistoryVersionError,
    Migration,
    Processed,
    Run,
    migrate_history,
    processed_by_other_jobs,
    read_migrations,
    record_processed,
    record_run,
)
from pixano_worker.schema import SCHEMA_NAME, ensure_schema
from psycopg.types.json import Jsonb


# The digest of each released migration. A database that applied a migration before it changed would no longer
# match the others: a change is a new migration, never an edit.
RELEASED = {1: "e6e70705ca696c9580d167527b984dc5234feb68a394fb52d061497ef62b186a"}

# How long a test waits for a worker's thread before calling it hung: far beyond what a migration takes.
HUNG_AFTER_S = 10.0

DATASET = DatasetKey("ds", "2026-12-07T10:00:00.000000+00:00")


def _versions(db: psycopg.Connection) -> list[tuple[int, ...]]:
    return db.execute(f"SELECT version FROM {HISTORY_SCHEMA}.migrations ORDER BY version").fetchall()


def _exists(db: psycopg.Connection, name: str) -> bool:
    row = db.execute("SELECT to_regclass(%s)", (name,)).fetchone()
    return row is not None and row[0] is not None


def _columns(db: psycopg.Connection, table: str) -> set[str]:
    rows = db.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = %s AND table_name = %s",
        (HISTORY_SCHEMA, table),
    ).fetchall()
    return {row[0] for row in rows}


def _submit(db: psycopg.Connection, params: dict[str, Any] | None = None) -> str:
    """A detection job in the queue, on the dataset `ds`."""
    row = db.execute(
        f"INSERT INTO {SCHEMA_NAME}.jobs (kind, dataset, params) VALUES ('detection', 'ds', %s) RETURNING id",
        (Jsonb(params if params is not None else {"model": "yolo"}),),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _processed(*requests: str, dataset: DatasetKey = DATASET) -> Processed:
    """What a chunk of a detection job listed: each request on a record and a view of its own."""
    return Processed(
        dataset, {request: (f"record-{request}", f"view-{request}") for request in requests}, "yolo", "ckpt"
    )


#: A job's run, beside what the queue says of the job, and whether it was recorded at the job's refusal.
RUN = (
    "SELECT r.dataset_id, r.dataset_creation_date, r.kind, r.model, r.checkpoint, r.params, r.submitted_by, "
    "r.submitted_at = j.created_at, r.recorded_at IS NOT NULL, r.refused "
    f"FROM {HISTORY_SCHEMA}.runs AS r JOIN {SCHEMA_NAME}.jobs AS j ON j.id = r.job_id WHERE r.job_id = %s"
)

#: A job's run as the history holds it, every column, when it was recorded included.
RUN_AS_RECORDED = (
    "SELECT dataset_id, dataset_creation_date, kind, model, checkpoint, params, submitted_by, submitted_at, "
    f"recorded_at, refused FROM {HISTORY_SCHEMA}.runs WHERE job_id = %s"
)


def _recorded_at(db: psycopg.Connection, job_id: str) -> datetime:
    row = db.execute(f"SELECT recorded_at FROM {HISTORY_SCHEMA}.runs WHERE job_id = %s", (job_id,)).fetchone()
    assert row is not None
    return row[0]


@contextmanager
def _the_lock_held(postgres_url: str) -> Iterator[None]:
    """Another worker holds the migrations' lock for the length of the block: it is applying them."""
    with psycopg.connect(postgres_url, autocommit=True) as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK,))
        yield
        holder.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK,))


@contextmanager
def _a_worker_reading_the_runs(postgres_url: str) -> Iterator[psycopg.Connection]:
    """A running worker in the middle of a transaction that read the runs: it holds a lock on the table, which a
    migration that alters it waits for."""
    with psycopg.connect(postgres_url) as running:
        running.execute(f"SELECT count(*) FROM {HISTORY_SCHEMA}.runs")
        yield running


class TestTheMigrationFiles:
    """The migrations ship with the package, say which workers they let start, and never change once released."""

    def test_ship_with_the_package_numbered_from_one_without_a_gap(self) -> None:
        """The packaging guardrail, as for the queue's schema: the image installs the package, not the source tree."""
        migrations = read_migrations()

        assert [migration.version for migration in migrations] == list(range(1, len(migrations) + 1))
        assert (migrations[0].version, migrations[0].name) == (1, "runs_and_processed")

    def test_carry_no_query_parameter(self) -> None:
        """psycopg only takes several statements in one execute when there is no parameter."""
        assert [migration.version for migration in read_migrations() if "%s" in migration.sql] == []

    def test_a_released_migration_never_changes(self) -> None:
        digests = {
            migration.version: hashlib.sha256(migration.sql.encode()).hexdigest() for migration in read_migrations()
        }

        assert {version: digests.get(version) for version in RELEASED} == RELEASED

    def test_each_names_on_its_first_line_the_oldest_workers_it_lets_start(self) -> None:
        migrations = read_migrations()

        for migration in migrations:
            assert migration.sql.split("\n", 1)[0] == f"-- compatible_down_to: {migration.compatible_down_to}"
            assert 1 <= migration.compatible_down_to <= migration.version
        assert migrations[0].compatible_down_to == 1

    def test_a_migration_that_names_none_lets_only_the_workers_that_know_it_start(self, tmp_path: Path) -> None:
        (tmp_path / "0001_first.sql").write_text("-- compatible_down_to: 1\nSELECT 1;\n")
        (tmp_path / "0002_second.sql").write_text("-- The second.\nSELECT 2;\n")
        (tmp_path / "README.md").write_text("Not a migration.")

        migrations = read_migrations(tmp_path)

        assert [(m.version, m.name, m.compatible_down_to) for m in migrations] == [(1, "first", 1), (2, "second", 2)]

    @pytest.mark.parametrize(
        "folder",
        [
            {"0001_first.sql": "SELECT 1;", "0003_third.sql": "SELECT 3;"},
            {"0002_second.sql": "SELECT 2;"},
            {"0001_first.sql": "SELECT 1;", "0001_again.sql": "SELECT 1;"},
            {"1_first.sql": "SELECT 1;"},
            {"0001_First.sql": "SELECT 1;"},
            {"0001_first.sql": "-- compatible_down_to: 2\nSELECT 1;"},
            {"0001_first.sql": "-- compatible_down_to: 0\nSELECT 1;"},
            {"0001_first.sql": "-- compatible_down_to: one\nSELECT 1;"},
        ],
        ids=[
            "a gap",
            "not from one",
            "a number twice",
            "misnumbered",
            "misnamed",
            "above itself",
            "zero",
            "no number",
        ],
    )
    def test_a_folder_a_worker_cannot_trust_is_refused(self, tmp_path: Path, folder: dict[str, str]) -> None:
        """A fault of the package, which a test meets before a worker does."""
        for name, text in folder.items():
            (tmp_path / name).write_text(text)

        with pytest.raises(RuntimeError):
            read_migrations(tmp_path)


class TestTheMigrations:
    """Each migration is applied once, whole or not at all, and the history is never dropped (JOB-164)."""

    def test_a_blank_database_gets_the_history(self, blank_db: psycopg.Connection) -> None:
        assert migrate_history(blank_db) == [1]

        tables = blank_db.execute("SELECT tablename FROM pg_tables WHERE schemaname = %s", (HISTORY_SCHEMA,))
        indexes = blank_db.execute("SELECT indexname FROM pg_indexes WHERE schemaname = %s", (HISTORY_SCHEMA,))
        assert {row[0] for row in tables.fetchall()} == {"migrations", "runs", "processed"}
        assert {"processed_job_idx", "runs_dataset_idx"} <= {row[0] for row in indexes.fetchall()}
        recorded = blank_db.execute(f"SELECT version, name, compatible_down_to FROM {HISTORY_SCHEMA}.migrations")
        assert recorded.fetchall() == [(1, "runs_and_processed", 1)]

    def test_migrating_again_applies_nothing(self, db: psycopg.Connection) -> None:
        before = db.execute(f"SELECT * FROM {HISTORY_SCHEMA}.migrations").fetchall()

        assert migrate_history(db) == []

        assert db.execute(f"SELECT * FROM {HISTORY_SCHEMA}.migrations").fetchall() == before

    @pytest.mark.parametrize("isolation", ["READ COMMITTED", "SERIALIZABLE"])
    def test_two_workers_that_start_together_apply_each_migration_once(
        self, blank_db: psycopg.Connection, postgres_url: str, isolation: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The second waits for the lock, touching its heartbeat at each try, then finds the migrations recorded.

        Whatever isolation the role starts a transaction with: under serializable or repeatable read, the second
        would read the migrations as they were before its wait, and apply the first one again.
        """
        monkeypatch.setattr(history, "MIGRATION_LOCK_POLL_S", 0.01)
        outcomes: dict[int, Any] = {}
        beats = [0, 0]
        waiting = [threading.Event(), threading.Event()]

        def start(worker: int) -> None:
            def alive() -> None:
                beats[worker] += 1
                if beats[worker] >= 3:
                    waiting[worker].set()

            try:
                with psycopg.connect(postgres_url) as conn:
                    conn.execute(f"SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL {isolation}")
                    conn.commit()
                    outcomes[worker] = migrate_history(conn, alive)
            except Exception as exc:  # pragma: no cover - surfaced by the assertion
                outcomes[worker] = repr(exc)

        threads = [threading.Thread(target=start, args=(worker,)) for worker in (0, 1)]
        with _the_lock_held(postgres_url):
            for thread in threads:
                thread.start()
            assert all(event.wait(HUNG_AFTER_S) for event in waiting), "a worker never tried the lock again"
        for thread in threads:
            thread.join(HUNG_AFTER_S)

        assert sorted(outcomes.values(), key=len) == [[], [1]]
        assert _versions(blank_db) == [(1,)]

    def test_a_migration_this_worker_does_not_know_stops_it_and_writes_nothing(
        self, db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A newer worker applied a migration that lets only the workers that know it start. Its message never
        proposes to drop the history: nothing can rebuild it."""
        known = [*read_migrations(), Migration(2, "second", f"CREATE TABLE {HISTORY_SCHEMA}.second (id int);", 2)]
        monkeypatch.setattr(history, "read_migrations", lambda: known)
        db.execute(
            f"INSERT INTO {HISTORY_SCHEMA}.migrations (version, name, compatible_down_to) VALUES (3, 'newer', 3)"
        )

        with pytest.raises(HistoryVersionError) as raised:
            migrate_history(db)

        message = str(raised.value)
        assert "migration(s) 3, which this worker does not know" in message
        assert "the migrations 1 to 2" in message
        assert "drop" not in message.lower()
        assert not _exists(db, f"{HISTORY_SCHEMA}.second"), "nothing is applied beside a migration it does not know"
        assert _versions(db) == [(1,), (3,)]

    def test_a_migration_of_a_newer_worker_that_lets_this_one_start_does_not_stop_it(
        self, db: psycopg.Connection
    ) -> None:
        """A migration that the statements of this worker still work with names this worker's last migration as
        its floor: an older worker restarted beside a newer one keeps working."""
        db.execute(
            f"INSERT INTO {HISTORY_SCHEMA}.migrations (version, name, compatible_down_to) VALUES (2, 'additive', 1)"
        )

        assert migrate_history(db) == []

    @pytest.mark.parametrize(("floor", "older_starts"), [(1, True), (2, False)], ids=["keeps it working", "breaks it"])
    def test_the_floor_a_newer_worker_applies_decides_whether_an_older_one_starts(
        self, db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, floor: int, older_starts: bool
    ) -> None:
        """The newer worker records the floor its migration names, not its version: an additive migration lets
        the release before it be rolled back to, one that breaks its statements does not."""
        shipped = read_migrations()
        newer = Migration(2, "additive", f"ALTER TABLE {HISTORY_SCHEMA}.runs ADD note text;", floor)
        monkeypatch.setattr(history, "read_migrations", lambda: [*shipped, newer])
        assert migrate_history(db) == [2]
        recorded = db.execute(f"SELECT version, name, compatible_down_to FROM {HISTORY_SCHEMA}.migrations")
        assert recorded.fetchall() == [(1, "runs_and_processed", 1), (2, "additive", floor)]

        monkeypatch.setattr(history, "read_migrations", lambda: shipped)
        if older_starts:
            assert migrate_history(db) == []
        else:
            with pytest.raises(HistoryVersionError, match="migration"):
                migrate_history(db)

    def test_a_migration_that_fails_leaves_no_trace(
        self, blank_db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One transaction for every migration missing: the first is rolled back with the second that failed."""
        first = read_migrations()
        broken = Migration(
            2, "broken", f"CREATE TABLE {HISTORY_SCHEMA}.half (id int); SELECT * FROM {HISTORY_SCHEMA}.nowhere;", 2
        )
        monkeypatch.setattr(history, "read_migrations", lambda: [*first, broken])

        with pytest.raises(psycopg.errors.UndefinedTable):
            migrate_history(blank_db)

        assert blank_db.execute("SELECT to_regnamespace(%s)", (HISTORY_SCHEMA,)).fetchone() == (None,)

        monkeypatch.setattr(history, "read_migrations", lambda: first)
        assert migrate_history(blank_db) == [1]
        monkeypatch.setattr(history, "read_migrations", lambda: [*first, broken])
        with pytest.raises(psycopg.errors.UndefinedTable):
            migrate_history(blank_db)

        assert _versions(blank_db) == [(1,)]
        assert not _exists(blank_db, f"{HISTORY_SCHEMA}.half")

    def test_a_migration_that_waits_for_a_running_worker_is_tried_again_whole(
        self,
        db: psycopg.Connection,
        postgres_url: str,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A statement that waits for a lock a running worker holds gives up past `MIGRATION_LOCK_TIMEOUT`, so
        that the worker's next writes do not queue behind it, and the migrations start over once it let go."""
        monkeypatch.setattr(history, "MIGRATION_LOCK_TIMEOUT", "50ms")
        monkeypatch.setattr(history, "MIGRATION_RETRY_PAUSE_S", 0.05)
        monkeypatch.setattr(history, "MIGRATION_ATTEMPTS", 200)
        altering = [*read_migrations(), Migration(2, "a_note", f"ALTER TABLE {HISTORY_SCHEMA}.runs ADD note text;", 2)]
        monkeypatch.setattr(history, "read_migrations", lambda: altering)

        with _a_worker_reading_the_runs(postgres_url) as running:
            # Let go once the migration waited out its lock at least once.
            done = threading.Timer(0.5, running.rollback)
            done.start()
            with caplog.at_level(logging.WARNING, logger="pixano-worker"):
                applied = migrate_history(db)
            done.join()

        assert applied == [2]
        assert "waited for a lock past 50ms" in caplog.text
        assert "note" in _columns(db, "runs")

    def test_a_migration_that_still_waits_at_its_last_try_applies_nothing(
        self, db: psycopg.Connection, postgres_url: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The worker then stops, as on any failure of a migration, and its supervisor starts it again."""
        monkeypatch.setattr(history, "MIGRATION_LOCK_TIMEOUT", "50ms")
        monkeypatch.setattr(history, "MIGRATION_RETRY_PAUSE_S", 0.01)
        monkeypatch.setattr(history, "MIGRATION_ATTEMPTS", 2)
        altering = [*read_migrations(), Migration(2, "a_note", f"ALTER TABLE {HISTORY_SCHEMA}.runs ADD note text;", 2)]
        monkeypatch.setattr(history, "read_migrations", lambda: altering)

        with _a_worker_reading_the_runs(postgres_url), pytest.raises(psycopg.errors.LockNotAvailable):
            migrate_history(db)

        assert _versions(db) == [(1,)]
        assert "note" not in _columns(db, "runs")

    def test_the_history_outlives_the_queue(self, db: psycopg.Connection) -> None:
        """Dropped as a worker refusing a stale queue tells to (JOB-6), or emptied as the demo empties it."""
        job = _submit(db)
        db.execute(
            f"INSERT INTO {HISTORY_SCHEMA}.runs (job_id, dataset_id, kind, params, submitted_at) "
            "VALUES (%s, 'ds', 'detection', '{}', now())",
            (job,),
        )
        db.execute(
            f"INSERT INTO {HISTORY_SCHEMA}.processed "
            "(dataset_id, dataset_creation_date, request_id, job_id, record_id, key) "
            "VALUES ('ds', '', 'request', %s, 'record', 'view')",
            (job,),
        )
        held = (
            f"SELECT (SELECT count(*) FROM {HISTORY_SCHEMA}.runs), (SELECT count(*) FROM {HISTORY_SCHEMA}.processed)"
        )

        db.execute(f"DROP SCHEMA {SCHEMA_NAME} CASCADE")
        ensure_schema(db)
        assert migrate_history(db) == []
        assert db.execute(held).fetchone() == (1, 1)

        _submit(db)
        db.execute(f"TRUNCATE {SCHEMA_NAME}.jobs CASCADE")
        assert db.execute(held).fetchone() == (1, 1)

    def test_no_table_of_the_history_depends_on_the_queue(self, db: psycopg.Connection) -> None:
        """A constraint on a queue table would be dropped, or would empty the history, with the queue."""
        constraints = db.execute(
            "SELECT conrelid::regclass::text, confrelid::regclass::text FROM pg_constraint "
            "WHERE contype = 'f' AND connamespace = %s::regnamespace",
            (HISTORY_SCHEMA,),
        ).fetchall()

        assert constraints == [(f"{HISTORY_SCHEMA}.processed", f"{HISTORY_SCHEMA}.runs")]


class TestTheGuardOfTheSuite:
    """The suite wipes both schemas around each test: it refuses a database that holds a history, whatever the
    queue holds."""

    def test_a_database_whose_history_holds_rows_is_refused_without_its_queue(self, db: psycopg.Connection) -> None:
        """What a worker refusing a stale queue tells to run drops the queue's schema alone: an absent queue is no
        sign of a throwaway database."""
        job = _submit(db)
        db.execute(
            f"INSERT INTO {HISTORY_SCHEMA}.runs (job_id, dataset_id, kind, params, submitted_at) "
            "VALUES (%s, 'ds', 'detection', '{}', now())",
            (job,),
        )
        db.execute(f"DROP SCHEMA {SCHEMA_NAME} CASCADE")

        with pytest.raises(RuntimeError, match=rf"history of the runs holds rows \(.*{HISTORY_SCHEMA}\.runs"):
            _refuse_a_populated_database(db)


class TestTheRecords:
    """What the engine records of a job and of what its chunks processed, and what it answers a reader (JOB-165)."""

    async def test_a_run_takes_what_the_queue_says_of_its_job(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Its dataset, its kind and when it was submitted; its parameters as submitted when the planning has none;
        and whether its planning refused it."""
        planned, refused = _submit(db, {"model": "yolo"}), _submit(db, {"model": "yolo", "classes": ["car"]})

        assert await record_run(adb, planned, Run({"model": "yolo", "box_threshold": 0.5}, "yolo", "ckpt", DATASET))
        assert await record_run(adb, refused, Run(), refused=True)

        assert db.execute(RUN, (planned,)).fetchone() == (
            "ds",
            DATASET.creation_date,
            "detection",
            "yolo",
            "ckpt",
            {"model": "yolo", "box_threshold": 0.5},
            None,
            True,
            True,
            False,
        )
        assert db.execute(RUN, (refused,)).fetchone() == (
            "ds",
            None,
            "detection",
            None,
            None,
            {"model": "yolo", "classes": ["car"]},
            None,
            True,
            True,
            True,
        )

    async def test_a_planning_replaces_the_run_of_the_jobs_refusal_whole(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """A retry put the refused job back to planning, which went through this time (JOB-163): its run is the
        planning's, recorded when the planning was, and no longer a refusal's."""
        job = _submit(db, {"model": "yolo"})
        assert await record_run(adb, job, Run(), refused=True)
        refused_at = _recorded_at(db, job)

        assert await record_run(adb, job, Run({"model": "yolo", "box_threshold": 0.5}, "yolo", "ckpt", DATASET))

        assert db.execute(RUN, (job,)).fetchone() == (
            "ds",
            DATASET.creation_date,
            "detection",
            "yolo",
            "ckpt",
            {"model": "yolo", "box_threshold": 0.5},
            None,
            True,
            True,
            False,
        )
        assert _recorded_at(db, job) > refused_at
        assert db.execute(f"SELECT count(*) FROM {HISTORY_SCHEMA}.runs").fetchone() == (1,)

    @pytest.mark.parametrize("recorded", ["at its planning", "by a chunk of a job an older worker planned"])
    async def test_a_run_recorded_at_a_planning_or_by_a_chunk_stays_as_it_is(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, recorded: str
    ) -> None:
        """Neither a later planning nor a refusal replaces it (JOB-163)."""
        job = _submit(db)
        if recorded == "at its planning":
            assert await record_run(adb, job, Run({"model": "yolo"}, "yolo", "first", DATASET))
        else:
            assert await record_processed(adb, job, _processed("a"))
        before = db.execute(RUN_AS_RECORDED, (job,)).fetchone()
        assert before is not None and before[-1] is False

        assert await record_run(adb, job, Run({"model": "other"}, "other", "second", DatasetKey("ds", "")))
        assert await record_run(adb, job, Run(model="third", dataset=DatasetKey("ds", "made again")), refused=True)

        assert db.execute(RUN_AS_RECORDED, (job,)).fetchone() == before

    async def test_a_job_refused_again_keeps_the_run_of_its_first_refusal(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Retried, then refused once more, however far its planning got this time."""
        job = _submit(db)
        assert await record_run(adb, job, Run(), refused=True)
        first = db.execute(RUN_AS_RECORDED, (job,)).fetchone()

        assert await record_run(adb, job, Run(model="yolo", checkpoint="ckpt", dataset=DATASET), refused=True)

        assert db.execute(RUN_AS_RECORDED, (job,)).fetchone() == first

    async def test_what_another_job_processed_counts_and_what_this_job_processed_does_not(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """A chunk that runs again does its work again (JOB-82); a later job skips it (JOB-161)."""
        first, second = _submit(db), _submit(db)

        assert await record_processed(adb, first, _processed("a", "b"))

        assert await processed_by_other_jobs(adb, DATASET, second, ["a", "b", "c"]) == {"a", "b"}
        assert await processed_by_other_jobs(adb, DATASET, first, ["a", "b", "c"]) == set()

    async def test_another_dataset_or_one_made_again_under_its_identifier_sees_nothing(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """A dataset made before Pixano recorded creation dates is one more dataset, known by its identifier."""
        first, second = _submit(db), _submit(db)
        undated, made_again = DatasetKey("ds", ""), DatasetKey("ds", "2026-12-08T09:00:00+00:00")
        await record_processed(adb, first, _processed("a"))
        await record_processed(adb, first, _processed("b", dataset=undated))

        assert await processed_by_other_jobs(adb, DatasetKey("other", DATASET.creation_date), second, ["a"]) == set()
        assert await processed_by_other_jobs(adb, made_again, second, ["a", "b"]) == set()
        assert await processed_by_other_jobs(adb, undated, second, ["a", "b"]) == {"b"}
        assert await processed_by_other_jobs(adb, DATASET, second, ["a", "b"]) == {"a"}

    async def test_recording_the_same_list_again_adds_nothing(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        job = _submit(db)

        assert await record_processed(adb, job, _processed("a", "b"))
        assert await record_processed(adb, job, _processed("a", "b"))

        assert db.execute(f"SELECT count(*) FROM {HISTORY_SCHEMA}.processed").fetchone() == (2,)

    async def test_two_runs_that_processed_one_request_keep_a_row_each(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Two identical jobs run at once both ask; each run keeps what it did, and a third skips it."""
        first, second, third = _submit(db), _submit(db), _submit(db)

        await record_processed(adb, first, _processed("a"))
        await record_processed(adb, second, _processed("a"))

        rows = db.execute(f"SELECT job_id::text FROM {HISTORY_SCHEMA}.processed WHERE request_id = 'a'").fetchall()
        assert sorted(rows) == sorted([(first,), (second,)])
        assert await processed_by_other_jobs(adb, DATASET, third, ["a"]) == {"a"}
        assert await processed_by_other_jobs(adb, DATASET, first, ["a"]) == {"a"}

    async def test_a_job_an_older_worker_planned_gets_its_run_with_its_first_record(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """Planned before the history existed, it has no run: its first chunk that records gives it one, its
        parameters as submitted, its model and checkpoint its writer's."""
        job = _submit(db, {"model": "yolo", "classes": ["car"]})

        assert await record_processed(adb, job, _processed("a"))

        assert db.execute(RUN, (job,)).fetchone() == (
            "ds",
            DATASET.creation_date,
            "detection",
            "yolo",
            "ckpt",
            {"model": "yolo", "classes": ["car"]},
            None,
            True,
            True,
            False,
        )
        assert db.execute(
            "SELECT dataset_id, dataset_creation_date, request_id, job_id::text, record_id, key "
            f"FROM {HISTORY_SCHEMA}.processed"
        ).fetchall() == [("ds", DATASET.creation_date, "a", job, "record-a", "view-a")]

    async def test_a_history_that_refuses_its_rows_lets_the_queue_commit(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Under a savepoint: what the queue records goes through, and the log says what the history lost."""
        job = _submit(db)
        db.execute(f"DROP TABLE {HISTORY_SCHEMA}.processed, {HISTORY_SCHEMA}.runs")

        with caplog.at_level(logging.ERROR, logger="pixano-worker"):
            async with adb.transaction():
                await adb.execute(f"UPDATE {SCHEMA_NAME}.jobs SET total_tasks = 7 WHERE id = %s", (job,))
                assert await record_run(adb, job, Run()) is False
                assert await record_processed(adb, job, _processed("a")) is False

        assert db.execute(f"SELECT total_tasks FROM {SCHEMA_NAME}.jobs").fetchone() == (7,)
        assert f"history {HISTORY_SCHEMA} refused the run of job {job} (UndefinedTable" in caplog.text
        assert f"history {HISTORY_SCHEMA} refused the 1 request(s) a chunk of job {job} processed" in caplog.text

    async def test_a_history_held_by_a_migration_lets_the_queue_commit(
        self,
        db: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        postgres_url: str,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A newer worker's migration locks the history's tables while this one writes them: what makes the write
        give up — a lock that waited too long, a deadlock — is an operational error, on a connection that still
        serves the queue. The history loses its rows, said in the log, and the queue's statement commits."""
        job = _submit(db)
        await adb.execute("SET lock_timeout = '50ms'")

        with psycopg.connect(postgres_url) as migrating, caplog.at_level(logging.ERROR, logger="pixano-worker"):
            migrating.execute(f"LOCK TABLE {HISTORY_SCHEMA}.runs IN ACCESS EXCLUSIVE MODE")
            async with adb.transaction():
                await adb.execute(f"UPDATE {SCHEMA_NAME}.jobs SET total_tasks = 7 WHERE id = %s", (job,))
                assert await record_run(adb, job, Run()) is False
            migrating.rollback()

        assert db.execute(f"SELECT total_tasks FROM {SCHEMA_NAME}.jobs").fetchone() == (7,)
        assert db.execute(f"SELECT count(*) FROM {HISTORY_SCHEMA}.runs").fetchone() == (0,)
        assert f"history {HISTORY_SCHEMA} refused the run of job {job} (LockNotAvailable" in caplog.text

    async def test_a_lookup_the_history_does_not_answer_says_so_without_an_error_of_the_database(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, postgres_url: str
    ) -> None:
        """Not a `psycopg.Error`, which the engine takes for an outage, and would leave the chunk to its lease:
        the chunk fails instead, naming the history (JOB-165)."""
        await adb.execute("SET lock_timeout = '50ms'")

        with psycopg.connect(postgres_url) as migrating:
            migrating.execute(f"LOCK TABLE {HISTORY_SCHEMA}.processed IN ACCESS EXCLUSIVE MODE")
            with pytest.raises(HistoryLookupError, match=rf"\({HISTORY_SCHEMA}\).*LockNotAvailable") as raised:
                await processed_by_other_jobs(adb, DATASET, _submit(db), ["a"])
            migrating.rollback()

        assert not isinstance(raised.value, psycopg.Error)
        assert await processed_by_other_jobs(adb, DATASET, _submit(db), ["a"]) == set()


class _Failing:
    """A connection whose every statement fails with one error, and keeps what it was sent.

    Attributes:
        closed: Whether the connection is gone, as psycopg says it of a broken one too.
    """

    def __init__(self, error: Exception, closed: bool = False) -> None:
        self.error = error
        self.closed = closed
        self.sent: list[object] = []

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield

    async def execute(self, statement: object, params: object = None) -> None:
        self.sent.append(statement)
        raise self.error


#: What a connection that is gone raises: the socket dropped, a client-side refusal, a server that ends the
#: session, a connection exception.
LOST = [
    psycopg.OperationalError("consuming input failed: server closed the connection unexpectedly"),
    psycopg.InterfaceError("the connection is closed"),
    psycopg.errors.AdminShutdown("terminating connection due to administrator command"),
    psycopg.errors.ConnectionFailure("connection failure"),
]

#: The history's own errors, on a connection that still serves: operational ones included.
REFUSED = [
    psycopg.errors.DeadlockDetected("deadlock detected"),
    psycopg.errors.LockNotAvailable("canceling statement due to lock timeout"),
    psycopg.errors.QueryCanceled("canceling statement due to statement timeout"),
    psycopg.errors.SerializationFailure("could not serialize access"),
    psycopg.errors.DiskFull("could not extend file: No space left on device"),
    psycopg.errors.InsufficientPrivilege("permission denied for table runs"),
]


def _name(error: Exception) -> str:
    return type(error).__name__


class TestWithoutPostgreSQL:
    """What the records and the lookup do with an error, and with nothing to record."""

    @pytest.mark.parametrize("lost", LOST, ids=_name)
    async def test_a_lost_connection_comes_out(self, lost: psycopg.Error) -> None:
        """For its caller to handle as any outage of the database: the chunk is left to its lease (JOB-24)."""
        with pytest.raises(type(lost)):
            await record_run(_Failing(lost), "job-1", Run())  # type: ignore[arg-type]
        with pytest.raises(type(lost)):
            await record_processed(_Failing(lost), "job-1", _processed("a"))  # type: ignore[arg-type]
        with pytest.raises(type(lost)):
            await processed_by_other_jobs(_Failing(lost), DATASET, "job-1", ["a"])  # type: ignore[arg-type]

    async def test_any_error_on_a_connection_that_is_gone_comes_out(self) -> None:
        """Whatever the statement met first: a deadlock reported as the server closed the session."""
        broken = psycopg.errors.DeadlockDetected("deadlock detected")

        with pytest.raises(psycopg.errors.DeadlockDetected):
            await record_run(_Failing(broken, closed=True), "job-1", Run())  # type: ignore[arg-type]
        with pytest.raises(psycopg.errors.DeadlockDetected):
            await processed_by_other_jobs(_Failing(broken, closed=True), DATASET, "job-1", ["a"])  # type: ignore[arg-type]

    @pytest.mark.parametrize("refused", REFUSED, ids=_name)
    async def test_any_other_error_of_the_history_is_said_and_survived(
        self, refused: psycopg.Error, caplog: pytest.LogCaptureFixture
    ) -> None:
        """A deadlock with a migration, a lock or a statement that waited too long: the queue's statement commits
        without the history's rows, rather than the chunk being computed again through its lease (JOB-165)."""
        with caplog.at_level(logging.ERROR, logger="pixano-worker"):
            assert await record_run(_Failing(refused), "job-1", Run()) is False  # type: ignore[arg-type]
            assert await record_processed(_Failing(refused), "job-1", _processed("a")) is False  # type: ignore[arg-type]

        assert f"refused the run of job job-1 ({_name(refused)}: {refused}" in caplog.text
        assert f"refused the 1 request(s) a chunk of job job-1 processed ({_name(refused)}" in caplog.text

    @pytest.mark.parametrize("refused", REFUSED, ids=_name)
    async def test_a_lookup_the_history_refuses_fails_the_chunk(self, refused: psycopg.Error) -> None:
        """It raises what the engine does not take for an outage, naming the history and the error: answering
        that nothing was processed would make every chunk ask everything again without a word."""
        with pytest.raises(HistoryLookupError, match=rf"\({HISTORY_SCHEMA}\).*\({_name(refused)}: ") as raised:
            await processed_by_other_jobs(_Failing(refused), DATASET, "job-1", ["a"])  # type: ignore[arg-type]

        assert not isinstance(raised.value, psycopg.Error)
        assert raised.value.__cause__ is refused

    async def test_nothing_listed_records_nothing_and_nothing_asked_asks_nothing(self) -> None:
        conn = _Failing(AssertionError("no statement expected"))

        assert await record_processed(conn, "job-1", None)  # type: ignore[arg-type]
        assert await record_processed(conn, "job-1", Processed(DATASET, {}))  # type: ignore[arg-type]
        assert await processed_by_other_jobs(conn, DATASET, "job-1", []) == set()  # type: ignore[arg-type]
        assert conn.sent == []
