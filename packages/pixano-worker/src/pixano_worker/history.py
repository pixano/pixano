# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The history of the runs: what the worker keeps of its jobs once the queue forgets them (JOB-163 to JOB-165).

A run for each job the worker planned, or refused at planning, and the requests each run processed (JOB-161),
in a PostgreSQL schema of their own, `pixano_history`. The worker owns it as it owns the queue's (JOB-4), until
`pixano-api` takes both (ARCH-6, target).

**Never dropped.** The queue's schema holds nothing that cannot be rebuilt: when its DDL changes, it is dropped
and recreated empty (JOB-6). This one holds what cannot be: dropped, it would make every dataset forget what its
jobs processed, and the next job would ask its model everything again. So it changes only through migrations,
the numbered files of `sql/history/`, which only go forward: applied at startup, once each, in one transaction
under an advisory lock (`migrate_history`). A file never changes once released. None may hold a statement that
cannot run in a transaction (`CREATE INDEX CONCURRENTLY`), and a heavy one needs the workers stopped: the worker
that applies it beats no heartbeat while one of its statements runs.

**Older workers.** A worker of the previous release may still be running when a newer one migrates: a migration
keeps that release's statements working where it can. Each file says on its first line which workers may still
start once it is applied — `-- compatible_down_to: N`, those that know the migrations 1 to N at least, its own
version when it does not say. A worker refuses to start only on a migration it does not know that names a floor
above the migrations it knows (`HistoryVersionError`), and its message never proposes to drop the history.

No table of the history references the queue's: `DROP SCHEMA pixano_jobs CASCADE` would drop the constraint
without a word, and `TRUNCATE pixano_jobs.jobs CASCADE` would empty the history with the queue.

**Only the engine** reads and writes it, never a kind (JOB-165), and it only adds to it, but for the run of a job
refused at planning: once a retry put the job back to planning, the planning that records its plan replaces that
run (JOB-163). Each write runs in the transaction of the queue's statement it goes with, under a savepoint: a
history that refuses its rows loses them, said in the log, and the queue's statement commits all the same. That
fails safe — a later identical job does the work again. Only a lost connection comes out (`connection_lost`), for
the caller to handle as any outage of the database: a deadlock, a lock or a statement that waited too long, or a
full disk is the history's own error, on a connection that still serves the queue. A lookup that meets such an
error raises `HistoryLookupError`, which fails the chunk, rather than answering that nothing was processed.

Like the queue, this is a bottom layer: it imports nothing from what builds on it.
"""

import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Any

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from .schema import SCHEMA_NAME


logger = logging.getLogger("pixano-worker")

HISTORY_SCHEMA = "pixano_history"

# The classes of SQLSTATE of an error that ends the session: a connection exception (08), and an operator's
# intervention that terminates it (57P: a shutdown, a crash, a database dropped, an idle session cut). An
# operational error of another class leaves the connection serving: a deadlock (40P01), a lock or a statement
# that waited too long (55P03, 57014), a full disk (53100).
_SESSION_ENDED = ("08", "57P")

# The key of the advisory lock the migrations are applied under: a fixed positive bigint, the bytes of
# "pixanohi". Nothing else in Pixano takes an advisory lock.
MIGRATION_LOCK = int.from_bytes(b"pixanohi", "big")

# How long a worker waits between two tries at that lock, while another one applies the migrations. Its
# heartbeat is touched at each try: a worker that waits is alive.
MIGRATION_LOCK_POLL_S = 0.5

# How long a statement of a migration waits for a lock a running worker holds — a table it writes — before the
# migrations give up, to be tried again whole. Waiting longer would queue every write of the history behind it.
MIGRATION_LOCK_TIMEOUT = "5s"

# How many times the migrations are tried whole when one of their statements waited past that, and the pause
# between two tries.
MIGRATION_ATTEMPTS = 5
MIGRATION_RETRY_PAUSE_S = 1.0

# A migration's file: its version on four digits, then its name.
_MIGRATION_FILE = re.compile(r"(\d{4})_([a-z0-9_]+)\.sql")
# The first line of a migration that names the oldest workers it lets start.
_FLOOR_PREFIX = "-- compatible_down_to:"
_FLOOR = re.compile(r"-- compatible_down_to: ([1-9][0-9]*)")


class HistoryVersionError(RuntimeError):
    """The database recorded a migration of the history this worker does not know, and may not run beside."""


class HistoryLookupError(RuntimeError):
    """The history did not answer which requests an earlier job processed, on a connection still there.

    Not a `psycopg.Error`, which the engine takes for an outage of the database: it fails the chunk that asked
    (JOB-165), and its message names the history and the database's error.
    """


def connection_lost(conn: psycopg.AsyncConnection, error: psycopg.Error) -> bool:
    """Whether an error the history met is a lost connection, rather than the history's own.

    Lost: the connection is closed, broken or not; the error is an interface error, an operational error the
    server did not name (a socket that dropped), or one whose SQLSTATE ends the session (`_SESSION_ENDED`). Every
    other error is the history's own, an operational one included: the statement failed, and the connection still
    serves the queue's statements.

    Args:
        conn: The connection the history's statement ran on.
        error: What it raised.
    """
    if conn.closed or isinstance(error, psycopg.InterfaceError):
        return True
    if not isinstance(error, psycopg.OperationalError):
        return False
    return error.sqlstate is None or error.sqlstate.startswith(_SESSION_ENDED)


@dataclass(frozen=True)
class Migration:
    """A migration of the history: one file of `sql/history/`.

    Attributes:
        version: Its number: the migrations run from 1, without a gap.
        name: What its file names it after its number.
        sql: Its statements, which take no parameter.
        compatible_down_to: The oldest workers it lets start: those that know the migrations 1 to this one at least.
    """

    version: int
    name: str
    sql: str
    compatible_down_to: int


@dataclass(frozen=True)
class DatasetKey:
    """A dataset as the history names it: by the `id` and the `creation_date` of its `info.json`, verbatim.

    The date tells a dataset made again under the same identifier from the one before it: it starts with nothing
    processed. A dataset made before Pixano recorded one reads it empty, until `pixano data fix-creation-dates`
    gives it one, and its history starts over.
    """

    id: str
    creation_date: str

    @classmethod
    def of(cls, dataset: Any) -> "DatasetKey":
        """The key of an opened dataset, from what its `info` says."""
        return cls(dataset.info.id, dataset.info.creation_date)


#: What the engine answers a reader that asks which of a dataset's requests an earlier job processed.
ProcessedLookup = Callable[[DatasetKey, list[str]], set[str]]


@dataclass
class Run:
    """What the history records of a job beside what the queue's row says of it: what its planning learned.

    Mutable: the planning fills it as it goes, in its thread, and a refusal records what it had learned.

    Attributes:
        params: The parameters as validated, with their defaults; None for those as submitted, the queue's.
        model: The model the job runs, by its name; None for a kind that runs none, or when the planning did not
            get as far as naming it.
        checkpoint: The checkpoint the inference named for that model at planning; None when it named none, or
            could not be asked.
        dataset: The dataset the planning opened; None when it never opened it.
    """

    params: dict[str, Any] | None = None
    model: str | None = None
    checkpoint: str | None = None
    dataset: DatasetKey | None = None


@dataclass(frozen=True)
class Processed:
    """What a chunk processed, as its kind listed it to its writer (JOB-161, JOB-165).

    Attributes:
        dataset: The dataset whose rows answer the requests: the one the chunk wrote into.
        requests: For each request, by its digest (`JobKind.request_id`), the record it is about and the key the
            kind named it with.
        model: The model the chunk's writer named, for the run of a job planned before the history existed.
        checkpoint: The checkpoint it named.
    """

    dataset: DatasetKey
    requests: Mapping[str, tuple[str, str]]
    model: str | None = None
    checkpoint: str | None = None


# A job's run, from what the queue's row says of it — its dataset, its kind, when it was submitted, and its
# parameters as submitted when the caller has none — from what its planning learned, and whether its planning
# refused it.
_INSERT_RUN = f"""
INSERT INTO {HISTORY_SCHEMA}.runs
    (job_id, dataset_id, dataset_creation_date, kind, model, checkpoint, params, submitted_at, refused)
SELECT j.id, j.dataset, %(dataset_creation_date)s::text, j.kind, %(model)s::text, %(checkpoint)s::text,
       coalesce(%(params)s::jsonb, j.params), j.created_at, %(refused)s::boolean
FROM {SCHEMA_NAME}.jobs AS j
WHERE j.id = %(job)s::uuid
"""

# The run of the planning that records a job's plan. It replaces the run of the job's refusal at planning, every
# column but the job's identifier — a retry put the job back to planning, and this time its planning went
# through — and no other: a run recorded at a planning, or by a chunk of a job an older worker planned, stays as
# it is.
RECORD_RUN = f"""{_INSERT_RUN}ON CONFLICT (job_id) DO UPDATE SET
    dataset_id = excluded.dataset_id, dataset_creation_date = excluded.dataset_creation_date, kind = excluded.kind,
    model = excluded.model, checkpoint = excluded.checkpoint, params = excluded.params,
    submitted_by = excluded.submitted_by, submitted_at = excluded.submitted_at, recorded_at = excluded.recorded_at,
    refused = false
WHERE runs.refused
"""

# The run of a refusal at planning, and the one a chunk records for a job an older worker planned: unless the
# job has one, which stays as it is. A job refused again keeps the run of its first refusal.
RECORD_RUN_IF_NONE = f"{_INSERT_RUN}ON CONFLICT (job_id) DO NOTHING\n"

# What a chunk processed, one row per request, under the dataset its rows went to. Recorded again — the same
# attempt's list, or what an earlier attempt of the job recorded —, a request adds nothing.
RECORD_PROCESSED = f"""
INSERT INTO {HISTORY_SCHEMA}.processed (dataset_id, dataset_creation_date, request_id, job_id, record_id, key)
SELECT %s::text, %s::text, request.id, %s::uuid, request.record_id, request.key
FROM unnest(%s::text[], %s::text[], %s::text[]) AS request(id, record_id, key)
ON CONFLICT (dataset_id, dataset_creation_date, request_id, job_id) DO NOTHING
"""

# Which of these requests another job processed on the dataset, on the primary key's prefix. What the job asking
# recorded does not count, so that a chunk that runs again does its work again (JOB-82).
PROCESSED_BY_OTHER_JOBS = f"""
SELECT DISTINCT request_id FROM {HISTORY_SCHEMA}.processed
WHERE dataset_id = %s AND dataset_creation_date = %s AND request_id = ANY(%s::text[]) AND job_id <> %s::uuid
"""

INSERT_MIGRATION = f"""
INSERT INTO {HISTORY_SCHEMA}.migrations (version, name, compatible_down_to) VALUES (%s, %s, %s)
"""


def read_migrations(folder: Traversable | None = None) -> list[Migration]:
    """The migrations of the history, in order: the files of `sql/history/`, shipped in the package.

    Read through `importlib.resources`, as `schema.read_schema_sql` reads the queue's schema: the image installs
    the package, where the files are not next to a source tree.

    Args:
        folder: Where to read them from: the package's own folder by default.

    Raises:
        RuntimeError: A file is not named `NNNN_<name>.sql`, its first line names a floor that is not a version
            from 1 to its own, or the versions do not run from 1 without a gap. A fault of the package, which the
            tests meet before a worker does.
    """
    folder = folder if folder is not None else files("pixano_worker").joinpath("sql/history")
    migrations = []
    for entry in folder.iterdir():
        if not entry.name.endswith(".sql"):
            continue
        named = _MIGRATION_FILE.fullmatch(entry.name)
        if named is None:
            raise RuntimeError(f"history migration {entry.name} is not named NNNN_<name>.sql")
        version, text = int(named[1]), entry.read_text(encoding="utf-8")
        migrations.append(Migration(version, named[2], text, _floor(entry.name, version, text)))
    migrations.sort(key=lambda migration: migration.version)
    versions = [migration.version for migration in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise RuntimeError(f"the history's migrations are numbered {versions}, not from 1 without a gap")
    return migrations


def _floor(file_name: str, version: int, text: str) -> int:
    """The oldest workers a migration lets start, as its first line names them: its own version by default."""
    first_line = text.split("\n", 1)[0].strip()
    if not first_line.startswith(_FLOOR_PREFIX):
        return version
    declared = _FLOOR.fullmatch(first_line)
    if declared is None or int(declared[1]) > version:
        raise RuntimeError(
            f"history migration {file_name} begins with '{first_line}': it must be "
            f"'{_FLOOR_PREFIX} N', N a version from 1 to {version}"
        )
    return int(declared[1])


def migrate_history(conn: psycopg.Connection, alive: Callable[[], None] = lambda: None) -> list[int]:
    """Apply, in order, the migrations of the history the database has not recorded (JOB-164).

    In one transaction: a migration that fails takes the others with it, and nothing is half applied, since
    PostgreSQL's DDL is transactional. Under an advisory lock, tried again until it is free: two workers that start
    together apply each migration once, the second finding them recorded once the first committed. A statement
    that waits past `MIGRATION_LOCK_TIMEOUT` for a lock a running worker holds makes the whole transaction start
    over, `MIGRATION_ATTEMPTS` times at most.

    Args:
        conn: The startup connection, with no transaction open.
        alive: Touches the worker's heartbeat. Called at each try at the lock, and between two tries of the
            migrations: a worker that waits for another one's migrations is not dead.

    Returns:
        The versions this call applied, in order: none when the database had recorded them all.

    Raises:
        HistoryVersionError: The database recorded a migration this worker does not know, which lets no worker
            start that knows only this one's migrations. Nothing is written.
        psycopg.Error: A migration failed, or one of its statements still waited for a lock at the last try.
            Nothing is applied.
    """
    migrations = read_migrations()
    attempt = 1
    while True:
        try:
            applied, version = _migrate(conn, migrations, alive)
            break
        except psycopg.errors.LockNotAvailable as error:
            if attempt >= MIGRATION_ATTEMPTS:
                raise
            logger.warning(
                "history %s: a migration waited for a lock past %s (%s) — trying again (%d/%d)",
                HISTORY_SCHEMA,
                MIGRATION_LOCK_TIMEOUT,
                error,
                attempt,
                MIGRATION_ATTEMPTS,
            )
            attempt += 1
            alive()
            time.sleep(MIGRATION_RETRY_PAUSE_S)
    if applied:
        logger.info("history %s: migration(s) %s applied", HISTORY_SCHEMA, ", ".join(map(str, applied)))
    else:
        logger.info("history %s already at migration %s", HISTORY_SCHEMA, version)
    return applied


def _migrate(
    conn: psycopg.Connection, migrations: list[Migration], alive: Callable[[], None]
) -> tuple[list[int], int]:
    """Apply the migrations missing, in one transaction: those applied, and the database's version since."""
    known = migrations[-1].version if migrations else 0
    with conn.transaction(), conn.cursor() as cursor:
        # Read committed, whatever the role's or the server's default. Once the lock is taken, the next statement
        # must see what the worker that held it committed: under repeatable read, the snapshot of the first
        # statement, taken before the wait, would not, and the second worker would apply migration 1 again.
        cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        cursor.execute(sql.SQL("SET LOCAL lock_timeout = {}").format(sql.Literal(MIGRATION_LOCK_TIMEOUT)))
        _take_the_lock(cursor, alive)
        recorded = _recorded(cursor)
        _refuse_what_excludes(recorded, known)
        missing = [migration for migration in migrations if migration.version not in recorded]
        for migration in missing:
            # No parameter: the file holds several statements, which only the simple protocol takes in one go.
            cursor.execute(migration.sql)
            cursor.execute(INSERT_MIGRATION, (migration.version, migration.name, migration.compatible_down_to))
    applied = [migration.version for migration in missing]
    return applied, max({*recorded, *applied}, default=0)


def _take_the_lock(cursor: psycopg.Cursor, alive: Callable[[], None]) -> None:
    """Take the migrations' lock, for the length of the transaction, trying again while another worker holds it.

    Tried rather than waited for: the heartbeat is touched at each try, where a blocking wait would leave it to
    age for as long as the other worker migrates.
    """
    told = False
    while True:
        alive()
        cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", (MIGRATION_LOCK,))
        row = cursor.fetchone()
        if row is not None and row[0]:
            return
        if not told:
            logger.info("history %s: another worker is applying its migrations — waiting for it", HISTORY_SCHEMA)
            told = True
        time.sleep(MIGRATION_LOCK_POLL_S)


def _recorded(cursor: psycopg.Cursor) -> dict[int, int]:
    """The migrations the database recorded, each with the oldest workers it lets start; none on a blank database."""
    cursor.execute(f"SELECT to_regclass('{HISTORY_SCHEMA}.migrations')")
    row = cursor.fetchone()
    if row is None or row[0] is None:
        return {}
    cursor.execute(f"SELECT version, compatible_down_to FROM {HISTORY_SCHEMA}.migrations")
    return {int(version): int(floor) for version, floor in cursor.fetchall()}


def _refuse_what_excludes(recorded: dict[int, int], known: int) -> None:
    """Refuse a database that recorded a migration this worker does not know, and that does not let it start.

    Raises:
        HistoryVersionError: Such a migration was recorded.
    """
    unknown = sorted(version for version in recorded if version > known)
    excluding = [version for version in unknown if recorded[version] > known]
    if excluding:
        raise HistoryVersionError(
            f"the history of the runs (schema {HISTORY_SCHEMA}) holds migration(s) "
            f"{', '.join(map(str, excluding))}, which this worker does not know: a newer worker applied them, and "
            f"they let no worker start that knows only the migrations 1 to {known}, as this one does. Start a "
            "worker of that newer version instead. Keep the history as it is: it holds what the jobs processed, "
            "which nothing can rebuild."
        )
    if unknown:
        logger.info(
            "history %s: migration(s) %s of a newer worker, which lets this one start",
            HISTORY_SCHEMA,
            ", ".join(map(str, unknown)),
        )


def _run_row(job_id: str, run: Run, refused: bool) -> dict[str, Any]:
    """The parameters of `RECORD_RUN` and `RECORD_RUN_IF_NONE` for a job, what its planning learned, and whether
    its planning refused it.
    """
    return {
        "job": job_id,
        "dataset_creation_date": run.dataset.creation_date if run.dataset is not None else None,
        "model": run.model,
        "checkpoint": run.checkpoint,
        "params": Jsonb(run.params) if run.params is not None else None,
        "refused": refused,
    }


async def record_run(conn: psycopg.AsyncConnection, job_id: str, run: Run, refused: bool = False) -> bool:
    """Record a job's run (JOB-163, JOB-165): in the caller's transaction, under a savepoint.

    The run of a planning replaces the run of the job's refusal at planning, whole: a retry put the job back to
    planning, and this time its planning went through. It replaces no other: a job planned keeps the run of its
    planning, one an older worker planned the run its first chunk recorded, and a job refused again the run of
    its first refusal.

    What the queue's row says completes it: the job's dataset, its kind, when it was submitted, and its
    parameters as submitted when `run` has none.

    Args:
        conn: The connection whose transaction records the queue's side: the plan, or the refusal.
        job_id: The job.
        run: What its planning learned.
        refused: Whether its planning refused it: the run is then recorded only if the job has none.

    Returns:
        False if the history refused it: said in the log, and the caller's transaction goes on without it.

    Raises:
        psycopg.Error: The connection was lost (`connection_lost`), and that alone: the caller handles it as any
            outage of the database.
    """
    statement = RECORD_RUN_IF_NONE if refused else RECORD_RUN
    return await _in_savepoint(conn, f"the run of job {job_id}", [(statement, _run_row(job_id, run, refused))])


async def record_processed(conn: psycopg.AsyncConnection, job_id: str, processed: Processed | None) -> bool:
    """Record what a chunk of a job processed (JOB-165): in the caller's transaction, under a savepoint.

    A job an older worker planned has no run yet: it gets one first, its parameters as submitted, its model and
    checkpoint the chunk's writer's, which nothing replaces. A job that has a run keeps it as it is. Nothing listed
    records nothing.

    Args:
        conn: The connection whose transaction ends the chunk's attempt.
        job_id: The chunk's job.
        processed: What the chunk's kind listed to its writer, or None.

    Returns:
        False if the history refused it: said in the log, and the caller's transaction goes on without it.

    Raises:
        psycopg.Error: The connection was lost (`connection_lost`), and that alone: the caller handles it as any
            outage of the database.
    """
    if processed is None or not processed.requests:
        return True
    run = Run(model=processed.model, checkpoint=processed.checkpoint, dataset=processed.dataset)
    request_ids = list(processed.requests)
    rows = (
        processed.dataset.id,
        processed.dataset.creation_date,
        job_id,
        request_ids,
        [processed.requests[request_id][0] for request_id in request_ids],
        [processed.requests[request_id][1] for request_id in request_ids],
    )
    return await _in_savepoint(
        conn,
        f"the {len(request_ids)} request(s) a chunk of job {job_id} processed",
        [(RECORD_RUN_IF_NONE, _run_row(job_id, run, refused=False)), (RECORD_PROCESSED, rows)],
    )


async def _in_savepoint(conn: psycopg.AsyncConnection, what: str, statements: Sequence[tuple[str, Any]]) -> bool:
    """Run statements of the history under a savepoint; on an error but a lost connection, say it and go on.

    A deadlock with a migration that locks the history's tables, a lock or a statement that waited too long: rolled
    back to the savepoint, the error costs the history its rows, not the queue its statement.

    Args:
        conn: The connection whose transaction they join.
        what: What they record, its job named, for the log.
        statements: Each statement, with its parameters.

    Returns:
        Whether they were recorded.

    Raises:
        psycopg.Error: The connection was lost (`connection_lost`).
    """
    try:
        async with conn.transaction():
            for statement, params in statements:
                await conn.execute(statement, params)
    except psycopg.Error as error:
        if connection_lost(conn, error):
            raise
        logger.error(
            "history %s refused %s (%s: %s): the job goes on, and the history without it",
            HISTORY_SCHEMA,
            what,
            type(error).__name__,
            error,
        )
        return False
    return True


async def processed_by_other_jobs(
    conn: psycopg.AsyncConnection, dataset: DatasetKey, job_id: str, request_ids: Sequence[str]
) -> set[str]:
    """Those of these requests another job recorded on the same dataset, by its identifier and creation date.

    What `job_id` recorded does not count, so that a chunk that runs again does its work again (JOB-82). Asking
    about nothing sends nothing.

    Args:
        conn: The chunk's connection.
        dataset: The dataset the chunk reads.
        job_id: The job asking.
        request_ids: The requests asked about.

    Raises:
        HistoryLookupError: The history did not answer, on a connection still there: the chunk fails (JOB-165).
        psycopg.Error: The connection was lost (`connection_lost`): the chunk is left to its lease, as on any
            outage of the database (JOB-24).
    """
    if not request_ids:
        return set()
    try:
        cursor = await conn.execute(
            PROCESSED_BY_OTHER_JOBS, (dataset.id, dataset.creation_date, list(request_ids), job_id)
        )
        return {row[0] for row in await cursor.fetchall()}
    except psycopg.Error as error:
        if connection_lost(conn, error):
            raise
        raise HistoryLookupError(
            f"the history of the runs ({HISTORY_SCHEMA}) did not answer which requests an earlier job processed "
            f"({type(error).__name__}: {error})"
        ) from error
