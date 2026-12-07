# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What several suites share: a live PostgreSQL for the tests that need one, the history of the runs as the
engine keeps it for those that run kinds without it, someone else writing a dataset while the worker plans or
writes, a dataset an older Pixano made, and what a dataset holds, before and after a job."""

import os
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path

import psycopg
import pytest
from pixano_worker import runner
from pixano_worker.history import HISTORY_SCHEMA, DatasetKey, ProcessedLookup, migrate_history
from pixano_worker.schema import SCHEMA_NAME, ensure_schema
from pixano_worker.writer import JobWriter
from psycopg import sql

from pixano.datasets.io.testing import open_dataset
from pixano.schemas import canonical_table_name_for_slot


# A dedicated variable, and deliberately so: a developer running the worker has
# PIXANO_DATABASE_URL in their environment. If the tests hooked onto it, running pytest
# would truncate their working database. It must not be possible to target a deployment by
# accident.
TEST_DATABASE_URL = "PIXANO_TEST_DATABASE_URL"


@pytest.fixture(scope="session")
def postgres_url() -> str:
    """URL of the throwaway database reserved for the tests."""
    url = os.environ.get(TEST_DATABASE_URL, "")
    if not url:
        pytest.skip(f"{TEST_DATABASE_URL} not set")
    return url


def _refuse_a_populated_database(conn: psycopg.Connection) -> None:
    """Forbid wiping a database that holds jobs, or anything of a history of the runs.

    The dedicated variable only protects against forgetfulness; it does not protect against
    the hand that points it at a real database. This safeguard catches the remaining case — at
    the cost of a few queries per test, which is trivial next to a queue wiped by mistake, and
    nothing next to a history wiped by mistake, which nothing can rebuild.

    The history is looked at first, and whatever the queue holds: a worker that refuses a stale
    queue tells to drop the queue's schema (JOB-6), and the history stays, without it.
    """
    tables = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = %s ORDER BY tablename", (HISTORY_SCHEMA,)
    ).fetchall()
    holding = [
        table
        for (table,) in tables
        if conn.execute(
            sql.SQL("SELECT EXISTS (SELECT FROM {}.{})").format(sql.Identifier(HISTORY_SCHEMA), sql.Identifier(table))
        ).fetchone()
        == (True,)
    ]
    if holding:
        raise RuntimeError(
            f"{TEST_DATABASE_URL} points at a database whose history of the runs holds rows "
            f"({', '.join(f'{HISTORY_SCHEMA}.{table}' for table in holding)}). "
            "The tests wipe it: point them at a throwaway database."
        )
    exists = conn.execute(f"SELECT to_regclass('{SCHEMA_NAME}.jobs')").fetchone()
    if exists is None or exists[0] is None:
        return
    row = conn.execute(f"SELECT count(*) FROM {SCHEMA_NAME}.jobs").fetchone()
    if row is not None and row[0]:
        raise RuntimeError(
            f"{TEST_DATABASE_URL} points at a database that holds {row[0]} job(s). "
            "The tests wipe the schema: point them at a throwaway database."
        )


def _drop_the_schemas(conn: psycopg.Connection) -> None:
    """Drop the queue's schema and the history's, as no deployment ever does the history's."""
    conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA_NAME} CASCADE")
    conn.execute(f"DROP SCHEMA IF EXISTS {HISTORY_SCHEMA} CASCADE")


@pytest.fixture
def blank_db(postgres_url: str) -> Iterator[psycopg.Connection]:
    """Connection to a database without the jobs schema nor the history of the runs, both wiped before and after
    the test."""
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        _refuse_a_populated_database(conn)
        _drop_the_schemas(conn)
        yield conn
        _drop_the_schemas(conn)


@pytest.fixture
def db(blank_db: psycopg.Connection) -> psycopg.Connection:
    """Connection to a database whose schemas are installed: the queue's, then the history's migrations."""
    ensure_schema(blank_db)
    migrate_history(blank_db)
    return blank_db


@pytest.fixture
async def adb(db: psycopg.Connection, postgres_url: str) -> AsyncIterator[psycopg.AsyncConnection]:
    """Asynchronous connection to the same database, for the queue and the runner.

    Both connections are in autocommit: what the test prepares through `db` is visible right
    away through `adb`, and conversely.
    """
    async with await psycopg.AsyncConnection.connect(postgres_url, autocommit=True) as conn:
        yield conn


class History:
    """The history of the runs as the engine keeps it, in memory: for the suites that run kinds without the queue.

    The engine records what a chunk's kind listed to its writer when the chunk's attempt ends, and answers a
    chunk's reader from what other jobs recorded on the same dataset, by its identifier and creation date
    (JOB-165). A suite records each chunk's writer once its `write` returned or failed, as `queue.finish` and
    `queue.fail` do, and gives each chunk's reader the lookup of its job.

    Attributes:
        rows: What was recorded: each request under its dataset's identifier and creation date, and its job.
    """

    def __init__(self) -> None:
        """An empty history: nothing recorded."""
        self.rows: set[tuple[str, str, str, str]] = set()

    def record(self, writer: JobWriter) -> None:
        """Record what a chunk's kind listed through its writer, under the writer's job."""
        listed = writer.listed
        if listed is not None:
            dataset = listed.dataset
            self.rows |= {
                (dataset.id, dataset.creation_date, request_id, writer.job_id) for request_id in listed.requests
            }

    def lookup(self, job_id: str) -> ProcessedLookup:
        """What the engine gives the reader of a chunk of a job: what other jobs recorded on its dataset."""

        def processed(dataset: DatasetKey, request_ids: list[str]) -> set[str]:
            asked = set(request_ids)
            return {
                request_id
                for dataset_id, creation_date, request_id, recorded_by in self.rows
                if (dataset_id, creation_date) == (dataset.id, dataset.creation_date)
                and recorded_by != job_id
                and request_id in asked
            }

        return processed


@pytest.fixture
def history() -> History:
    """An empty history of the runs, in memory (`History`)."""
    return History()


# How long a test waits for the thread that writes a dataset to take its lock, or to let it go:
# far beyond what either takes, so that only a hang reaches it.
LOCK_HANDOVER_TIMEOUT_S = 10.0


@contextmanager
def _writing(path: Path, dataset_id: str | None = None) -> Iterator[threading.Event]:
    """Someone writes the dataset at `path`, in another thread, until the block ends or the event
    it yields is set.

    Without `dataset_id`, another instance holds the dataset's write lock: what the application does
    for the length of a person's save (`BaseService._service_write`), or another worker inside one
    of its writes. With it, this worker's chunk of another job in the middle of its write: it holds
    the runner's write lock for that dataset too, as `runner._execute` does around `write`.
    """
    holding, done = threading.Event(), threading.Event()

    def write() -> None:
        if dataset_id is None:
            with open_dataset(path).write_lock():
                holding.set()
                done.wait(LOCK_HANDOVER_TIMEOUT_S)
            return
        with runner._write_lock(dataset_id), open_dataset(path).write_lock():
            holding.set()
            done.wait(LOCK_HANDOVER_TIMEOUT_S)

    writer = threading.Thread(target=write, name="someone-writing")
    writer.start()
    assert holding.wait(LOCK_HANDOVER_TIMEOUT_S), "the other writer never took the lock"
    try:
        yield done
    finally:
        done.set()
        writer.join(LOCK_HANDOVER_TIMEOUT_S)


@pytest.fixture
def writing() -> Callable[..., AbstractContextManager[threading.Event]]:
    """Someone else writing a dataset for the length of a block (`_writing`)."""
    return _writing


def _drop_tables(path: Path, *slots: str) -> None:
    """Take the tables of these slots from the dataset at `path`, and their declaration."""
    dataset = open_dataset(path)
    names = {canonical_table_name_for_slot(slot) for slot in slots}
    with dataset.write_lock():
        for name in names:
            dataset._db_connection.drop_table(name)
        info = dataset.description.info
        kept = {name: schema for name, schema in info.tables.items() if name not in names}
        dataset._redescribe(info=info.model_copy(update={**dict.fromkeys(slots), "tables": kept}))


@pytest.fixture
def drop_tables() -> Callable[..., None]:
    """Take the tables of some slots from a dataset, which every dataset has (`_drop_tables`)."""
    return _drop_tables


def rows_of(path: Path) -> set[tuple[str, str]]:
    """Every annotation and entity of the dataset at `path`, with its table and everything it holds.

    Read through an instance opened now: whichever one wrote them.
    """
    dataset = open_dataset(path)
    return {
        (table, row.model_dump_json())
        for table in ("entities", "bboxes", "masks", "tracklets")
        if table in dataset.info.tables
        for row in dataset.get_data(table, limit=None)
    }
