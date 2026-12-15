# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests of the execution loop: planning, execution, cancellation, recovery."""

import asyncio
import json
import logging
import shutil
import threading
from collections import OrderedDict
from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import psycopg
import psycopg_pool
import pytest
from pixano_worker import history, queue, runner
from pixano_worker.history import HISTORY_SCHEMA, DatasetKey
from pixano_worker.kinds import Chunk, FakeKind, Outcome, Registry, TransientError, default_registry
from pixano_worker.kinds.boxes import drawn
from pixano_worker.kinds.segmentation import SEGMENTATION_CAPABILITY
from pixano_worker.media import MediaResolver
from pixano_worker.progress import JOB_CANCELLED, NOT_AWAITED, TAKEN_OVER, ChunkCancelled, ChunkProgress
from pixano_worker.reader import NO_HISTORY
from pixano_worker.schema import NOTIFY_CHANNEL, SCHEMA_NAME, ensure_schema
from pixano_worker.threads import TimeLimitExceeded, WorkerThreads
from pixano_worker.writer import JobWriter, ModelIdentity
from psycopg_pool import AsyncConnectionPool
from pycocotools import mask as mask_api

from pixano.api import jobs as app_jobs
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io.testing import catalogue_of, create_dataset, open_dataset
from pixano.datasets.utils.errors import (
    DatasetBusyError,
    DatasetIntegrityError,
    DatasetNotFoundError,
    DatasetReplacedError,
    LibraryMissingError,
)
from pixano.db import Catalogue
from pixano.schemas import BBox, Classification, Entity, Image, Record


FAST = {"task_count": 200, "chunk_size": 20, "seconds_per_task": 0.0}

#: Beyond the grace the worker gives its in-flight chunks, how long a stop may take.
STOP_MARGIN_S = 5.0


@pytest.fixture
def registry() -> Registry:
    """The registry shipped with the worker."""
    return default_registry(demo_kinds=True)


@pytest.fixture
def declared(db: psycopg.Connection, registry: Registry) -> psycopg.Connection:
    """A database where this worker has declared what it can do."""
    registry.declare(db, "worker-test")
    return db


def _submit(db: psycopg.Connection, params: dict | None = None, kind: str = "fake") -> str:
    from psycopg.types.json import Jsonb

    row = db.execute(
        f"INSERT INTO {SCHEMA_NAME}.jobs (kind, dataset, params) VALUES (%s, 'ds', %s) RETURNING id",
        (kind, Jsonb(params if params is not None else FAST)),
    ).fetchone()
    assert row is not None
    return str(row[0])


def _state(db: psycopg.Connection, job_id: str) -> tuple:
    row = db.execute(
        f"SELECT state, done_tasks, total_tasks FROM {SCHEMA_NAME}.jobs WHERE id = %s", (job_id,)
    ).fetchone()
    assert row is not None
    return row


class TestDeclaration:
    def test_publishes_every_kind_with_its_parameter_schema(self, db: psycopg.Connection, registry: Registry) -> None:
        """This is the only bridge between the application and the worker: they share no code."""
        registry.declare(db, "worker-test")

        rows = db.execute(f"SELECT name, params_schema FROM {SCHEMA_NAME}.job_kinds ORDER BY name").fetchall()

        assert [row[0] for row in rows] == registry.names()
        published = dict(rows)
        assert published["fake"]["properties"]["task_count"]["type"] == "integer"

    def test_the_published_schema_refuses_an_unknown_parameter(self, registry: Registry) -> None:
        """This is the property that lets the application catch a typo.

        Without `additionalProperties: false` in the published schema, a misspelled parameter
        passes validation and gets silently ignored at execution.
        """
        kind = registry.get("fake")
        assert kind is not None

        assert kind.params_schema()["additionalProperties"] is False

    def test_an_unknown_parameter_is_refused_at_execution_too(self, registry: Registry) -> None:
        import pydantic

        kind = registry.get("fake")
        assert kind is not None

        with pytest.raises(pydantic.ValidationError):
            kind.validate_params({"task_count": 10, "tsak_size": 4})

    def test_declaring_again_refreshes_rather_than_duplicates(
        self, db: psycopg.Connection, registry: Registry
    ) -> None:
        """A redeployed worker updates its schema with no intervention."""
        registry.declare(db, "worker-a")
        registry.declare(db, "worker-b")

        row = db.execute(
            f"SELECT count(*), count(DISTINCT declared_by), max(declared_by) FROM {SCHEMA_NAME}.job_kinds"
        ).fetchone()
        assert row == (len(registry.names()), 1, "worker-b")


class TestPlanning:
    async def test_splits_a_job_into_chunks(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared)

        await runner.plan_one(adb, registry)

        assert _state(declared, job) == ("pending", 0, 200)
        row = declared.execute(
            f"SELECT count(*), sum(task_count) FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s", (job,)
        ).fetchone()
        assert row == (10, 200)

    async def test_nothing_to_plan_returns_nothing(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        assert await runner.plan_one(adb, registry) is None

    async def test_an_unknown_kind_fails_the_job_instead_of_stranding_it(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """Without this, a job whose kind no worker knows would wait with no explanation."""
        job = _submit(declared, kind="ghost")

        await runner.plan_one(adb, registry)

        state, _, _ = _state(declared, job)
        assert state == "error"
        row = declared.execute(f"SELECT error FROM {SCHEMA_NAME}.jobs WHERE id = %s", (job,)).fetchone()
        assert row is not None and row[0]["kind"] == "ghost"

    async def test_invalid_parameters_fail_the_job(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared, params={"task_count": -5})

        await runner.plan_one(adb, registry)

        assert _state(declared, job)[0] == "error"

    async def test_a_cancelled_job_is_never_planned(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """Splitting the work of a job that was just stopped makes no sense."""
        job = _submit(declared)
        declared.execute(f"UPDATE {SCHEMA_NAME}.jobs SET cancel_requested_at = now() WHERE id = %s", (job,))

        assert await runner.plan_one(adb, registry) is None
        row = declared.execute(f"SELECT count(*) FROM {SCHEMA_NAME}.job_chunks").fetchone()
        assert row is not None and row[0] == 0


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A library of one dataset, that the worker has not opened."""
    monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
    create_dataset(tmp_path / "library" / "ds", DatasetInfo(id="ds", name="ds", record=Record))
    return tmp_path / "library"


class TestTheDatasetCache:
    """The worker serves a dataset from its cache, while it is the same and no other process changed it."""

    def test_a_dataset_that_did_not_change_is_opened_once(self, library: Path) -> None:
        catalogue = catalogue_of(library)

        assert runner._open_dataset(catalogue, "ds") is runner._open_dataset(catalogue, "ds")

    def test_a_dataset_that_another_process_changed_is_opened_again(self, library: Path) -> None:
        catalogue = catalogue_of(library)
        opened = runner._open_dataset(catalogue, "ds")
        catalogue.open("ds").ensure_record_embedding_space("clip", "", 4)

        assert runner._open_dataset(catalogue, "ds") is not opened

    def test_one_whose_rows_alone_changed_is_kept_and_reads_them(self, library: Path) -> None:
        catalogue = catalogue_of(library)
        opened = runner._open_dataset(catalogue, "ds")
        records = opened.open_table("records").count_rows()
        catalogue.open("ds").add_records({"records": Record(id="another")})

        assert runner._open_dataset(catalogue, "ds") is opened
        assert opened.open_table("records").count_rows() == records + 1

    def test_a_dataset_that_was_replaced_is_opened_again(self, library: Path) -> None:
        """The catalogue alone says so (JOB-93, DATA-67): the folder of the first one is still there."""
        catalogue = catalogue_of(library)
        opened = runner._open_dataset(catalogue, "ds")
        other = Dataset.create(library / "other", DatasetInfo(id="ds", name="ds", record=Record))
        with catalogue.adding(other, "other", replacing=opened.incarnation):
            pass

        assert runner._open_dataset(catalogue, "ds").path == library / "other"
        with pytest.raises(DatasetReplacedError), opened.write_lock():
            pytest.fail("the one that was replaced is written")

    def test_a_dataset_that_the_catalogue_does_not_name_is_not_found(self, library: Path) -> None:
        """Whatever the folders of the library hold (DATA-32)."""
        catalogue = catalogue_of(library)
        Dataset.create(library / "stray", DatasetInfo(id="stray", name="stray", record=Record))

        with pytest.raises(DatasetNotFoundError):
            runner._open_dataset(catalogue, "stray")

    def test_a_dataset_that_left_the_library_is_not_kept_open(self, library: Path) -> None:
        catalogue = catalogue_of(library)
        opened = runner._open_dataset(catalogue, "ds")
        other = Dataset.create(library / "other", DatasetInfo(id="other", name=opened.info.name, record=Record))
        with catalogue.adding(other, "other", replacing=opened.incarnation):
            pass

        with pytest.raises(DatasetNotFoundError):
            runner._open_dataset(catalogue, "ds")
        assert not runner._open_datasets

    def test_a_library_that_is_missing_is_the_reason_given(self, library: Path) -> None:
        """Not that the dataset does not exist: its storage is lost, or not mounted."""
        catalogue = catalogue_of(library)
        shutil.rmtree(library)

        with pytest.raises(LibraryMissingError):
            runner._open_dataset(catalogue, "ds")


class TestPlanningSeesTheDatasetAsItIs:
    """Planning reopens the dataset outside the worker's cache.

    A dataset changed under the worker — its embeddings table dropped — was seen as at its previous
    opening until the worker restarted.
    """

    class _ReadsAtPlanning(FakeKind):
        """The fake kind, but whose plan looks at the dataset and remembers what it saw."""

        name = "reads-at-planning"
        seen: list[object] = []

        def plan(self, reader, params):
            self.seen.append(reader.dataset)
            return super().plan(reader, params)

    async def test_the_plan_reads_a_dataset_reopened_outside_the_cache(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, library: Path
    ) -> None:
        kind = self._ReadsAtPlanning()
        registry = Registry()
        registry.register(kind)
        registry.declare(db, "worker-test")
        job = _submit(db, kind=kind.name)
        catalogue = catalogue_of(library)
        # What the worker held of it before: opened by a previous job, left in the cache.
        before = runner._open_dataset(catalogue, "ds")

        await runner.plan_one(adb, registry, catalogue)

        assert _state(db, job)[0] == "pending"
        (seen,) = kind.seen
        assert seen is not before
        assert runner._open_dataset(catalogue, "ds") is seen, "the cache now holds the reread version"


class TestPreparation:
    """`prepare` runs once per job, at planning."""

    class _Prepares(FakeKind):
        name = "prepares"
        prepared: list[str] = []

        def prepare(self, writer, params):
            self.prepared.append(writer.job_id)

    @pytest.fixture
    def kind_registry(self, db: psycopg.Connection) -> tuple[Registry, "TestPreparation._Prepares"]:
        kind = self._Prepares()
        kind.prepared = []
        registry = Registry()
        registry.register(kind)
        registry.declare(db, "worker-test")
        return registry, kind

    async def test_prepare_runs_once_at_planning_and_never_with_a_chunk(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, kind_registry
    ) -> None:
        registry, kind = kind_registry
        job = _submit(db, params={"task_count": 40, "chunk_size": 10, "seconds_per_task": 0.0}, kind=kind.name)

        await runner.plan_one(adb, registry)
        assert kind.prepared == [job]

        while await runner.run_batch(adb, registry, "worker-test", 8):
            pass

        assert _state(db, job)[0] == "done"
        assert kind.prepared == [job], "no chunk prepares"

    async def test_a_refused_plan_destroys_nothing(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, kind_registry
    ) -> None:
        """`prepare` ran before the plan: a job the plan then refused had already had its dataset
        prepared, for nothing.

        A kind whose plan refuses — a model the dataset's vectors do not come from, say — or plans
        nothing must never have its `prepare` run.
        """
        registry, kind = kind_registry

        def refusing_plan(reader, params):
            raise ValueError("the dataset's embeddings were computed with another model")

        kind.plan = refusing_plan  # type: ignore[method-assign]
        refused = _submit(db, params={"task_count": 40, "chunk_size": 10, "seconds_per_task": 0.0}, kind=kind.name)
        await runner.plan_one(adb, registry)

        kind.plan = lambda reader, params: iter(())  # type: ignore[method-assign]
        empty = _submit(db, params={"task_count": 40, "chunk_size": 10, "seconds_per_task": 0.0}, kind=kind.name)
        await runner.plan_one(adb, registry)

        assert (_state(db, refused)[0], _state(db, empty)[0]) == ("error", "error")
        assert kind.prepared == []

    async def test_a_retried_job_with_chunks_is_not_prepared_again(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, kind_registry
    ) -> None:
        """A retry puts the chunks back in the queue without going through planning again."""
        registry, kind = kind_registry
        job = _submit(db, params={"task_count": 40, "chunk_size": 10, "seconds_per_task": 0.0}, kind=kind.name)
        await runner.plan_one(adb, registry)
        # What POST /jobs/{id}/retry does on a job that already has its chunks.
        db.execute(f"UPDATE {SCHEMA_NAME}.jobs SET state = 'pending' WHERE id = %s", (job,))

        await runner.plan_one(adb, registry)
        while await runner.run_batch(adb, registry, "worker-test", 8):
            pass

        assert _state(db, job)[0] == "done"
        assert kind.prepared == [job]

    async def test_a_dataset_busy_at_planning_leaves_the_job_to_be_planned_again(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, kind_registry
    ) -> None:
        """Someone else writing the dataset says nothing about the job. It stays
        in planning, without an error, and no planner takes it up before the retry delay; then it is
        planned, and prepared again. Without PostgreSQL, on a real dataset: test_runner_planning.py."""
        registry, kind = kind_registry
        busy = [DatasetBusyError("Dataset is being modified; retry when the current operation finishes.")]
        prepare = kind.prepare

        def prepare_meeting_a_busy_dataset_once(writer, params):
            prepare(writer, params)
            if busy:
                raise busy.pop()

        kind.prepare = prepare_meeting_a_busy_dataset_once  # type: ignore[method-assign]
        job = _submit(db, params={"task_count": 40, "chunk_size": 10, "seconds_per_task": 0.0}, kind=kind.name)

        assert await runner.plan_one(adb, registry) == job

        row = db.execute(
            f"SELECT state, error, planning_until - now() FROM {SCHEMA_NAME}.jobs WHERE id = %s", (job,)
        ).fetchone()
        assert row is not None and row[:2] == ("planning", None)
        assert timedelta(0) < row[2] <= runner.PLANNING_RETRY_DELAY
        assert await runner.plan_one(adb, registry) is None, "planned again before the delay"

        db.execute(f"UPDATE {SCHEMA_NAME}.jobs SET planning_until = now() - interval '1 second' WHERE id = %s", (job,))
        assert await runner.plan_one(adb, registry) == job

        assert _state(db, job) == ("pending", 0, 40)
        assert kind.prepared == [job, job]


class TestTheWriterCarriesTheProvenance:
    """The writers the runner hands a kind, at planning and for each chunk, record the job."""

    class _RunsAModel(FakeKind):
        """The fake kind, naming a model, and keeping the provenance each writer it is given offers."""

        name = "runs-a-model"
        seen: list[dict] = []

        def model_identity(self, params):
            return ModelIdentity("yolo", "yolov8n.pt")

        def prepare(self, writer, params):
            self.seen.append(json.loads(writer.provenance()["source_metadata"]))

        def write(self, writer, result, payload, params):
            self.seen.append(json.loads(writer.provenance()["source_metadata"]))

    async def test_the_job_its_model_and_its_parameters_but_the_engines(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        kind = self._RunsAModel()
        kind.seen = []
        registry = Registry()
        registry.register(kind)
        registry.declare(db, "worker-test")
        params = {"task_count": 20, "chunk_size": 10, "seconds_per_task": 0.0}
        job = _submit(db, params=params, kind=kind.name)

        await runner.plan_one(adb, registry)
        while await runner.run_batch(adb, registry, "worker-test", 8):
            pass

        assert _state(db, job)[0] == "done"
        recorded = kind.validate_params(params).model_dump(mode="json")
        del recorded["chunk_size"]
        expected = {
            "job_id": job,
            "kind": kind.name,
            "model": "yolo",
            "model_version": "yolov8n.pt",
            "params": recorded,
        }
        assert kind.seen == [expected] * 3, "one writer to prepare, then one per chunk"


class TestInterruptedPlanning:
    """A worker that dies in the middle of a split must not leave the job stuck forever."""

    @staticmethod
    def _claim_planning_and_die(declared: psycopg.Connection) -> None:
        """What a worker leaves behind if it dies right after claiming the split."""
        declared.execute(runner.CLAIM_PLANNING, (queue.LEASE_TTL,))

    async def test_the_job_stays_in_planning_while_it_is_split(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """It used to move to "running" before it even had a chunk — a state no recovery saw."""
        job = _submit(declared)

        self._claim_planning_and_die(declared)

        assert _state(declared, job)[0] == "planning"

    async def test_a_live_planning_lease_is_respected(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        _submit(declared)
        self._claim_planning_and_die(declared)

        assert await runner.plan_one(adb, registry) is None

    async def test_a_job_whose_planner_died_is_planned_again(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared)
        self._claim_planning_and_die(declared)
        declared.execute(f"UPDATE {SCHEMA_NAME}.jobs SET planning_until = now() - interval '1 minute'")

        await runner.plan_one(adb, registry)

        assert _state(declared, job) == ("pending", 0, 200)

    async def test_a_second_planner_does_not_double_the_chunks(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """The first planner, too slow, finishes after the one that took over its lease."""
        job = _submit(declared)
        await runner.plan_one(adb, registry)
        late_chunks = [Chunk(payload={"first_task": 0, "task_count": 200}, task_count=200)]

        recorded = await runner.record_plan(adb, job, late_chunks)

        assert recorded is False
        row = declared.execute(f"SELECT count(*) FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s", (job,)).fetchone()
        assert row == (10,)


class TestCancelledDuringPlanning:
    """A cancellation during the split resurrected the job as `pending`."""

    @staticmethod
    def _cancel_as_the_application_does(declared: psycopg.Connection, job: str) -> None:
        declared.execute(
            f"UPDATE {SCHEMA_NAME}.jobs SET cancel_requested_at = now(), state = 'cancelled', "
            "planning_until = NULL WHERE id = %s",
            (job,),
        )

    async def test_a_plan_finished_after_a_cancel_is_dropped(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        job = _submit(declared)
        declared.execute(runner.CLAIM_PLANNING, (queue.LEASE_TTL,))
        self._cancel_as_the_application_does(declared, job)

        recorded = await runner.record_plan(adb, job, [Chunk(payload={"first_task": 0}, task_count=200)])

        assert recorded is False
        assert _state(declared, job)[0] == "cancelled"
        chunks = declared.execute(
            f"SELECT count(*) FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s", (job,)
        ).fetchone()
        assert chunks == (0,)
        states = declared.execute(
            f"SELECT payload->>'state' FROM {SCHEMA_NAME}.job_events WHERE job_id = %s AND type = 'state'", (job,)
        ).fetchall()
        assert ("pending",) not in states, "no event must announce the job as pending again"

    async def test_a_planning_failure_after_a_cancel_does_not_turn_it_into_an_error(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """A job that was stopped is not a job that failed."""
        job = _submit(declared)
        declared.execute(runner.CLAIM_PLANNING, (queue.LEASE_TTL,))
        self._cancel_as_the_application_does(declared, job)

        await runner._fail_job(adb, job, {"reason": "planning failed"})

        assert _state(declared, job)[0] == "cancelled"


#: A job's run in the history of the runs, beside what the queue says of the job: its dataset, the date the
#: dataset was made, its kind, model, checkpoint and parameters, who submitted it, whether it was submitted
#: when the queue says, and whether it was recorded at the job's refusal at planning.
RUN = (
    "SELECT r.dataset_id, r.dataset_creation_date, r.kind, r.model, r.checkpoint, r.params, r.submitted_by, "
    "r.submitted_at = j.created_at, r.refused "
    f"FROM {HISTORY_SCHEMA}.runs AS r JOIN {SCHEMA_NAME}.jobs AS j ON j.id = r.job_id WHERE r.job_id = %s"
)

#: When a job's run was recorded.
RECORDED_AT = f"SELECT recorded_at FROM {HISTORY_SCHEMA}.runs WHERE job_id = %s"

#: Where the `detector` fixture's image is, for the worker and the inference alike.
MEDIA = MediaResolver("/medias", "/medias")


def _run_of(db: psycopg.Connection, job_id: str) -> tuple | None:
    return db.execute(RUN, (job_id,)).fetchone()


def _runs(db: psycopg.Connection) -> int:
    row = db.execute(f"SELECT count(*) FROM {HISTORY_SCHEMA}.runs").fetchone()
    assert row is not None
    return row[0]


def _elsewhere(tmp_path: Path) -> Catalogue:
    """The catalogue of a library that does not hold the dataset: a planning refuses the job before it opens it."""
    library = tmp_path / "elsewhere" / "library"
    library.mkdir(parents=True)
    return catalogue_of(library)


class TestTheRunsOfTheJobs:
    """The history keeps a run of each job the worker planned or refused at planning (JOB-163), recorded with the
    plan or the failure (JOB-31, JOB-165). The planning of a refused job that a retry put back to planning
    replaces the run of its refusal, and nothing else replaces a run."""

    class _PlansNothing(FakeKind):
        name = "plans-nothing"

        def plan(self, reader, params):
            return iter(())

    class _PlansAnEmptyChunk(FakeKind):
        """A kind that names its model, and plans a chunk the queue refuses."""

        name = "plans-an-empty-chunk"

        def model_identity(self, params):
            return ModelIdentity("yolo", "yolov8n.pt")

        def plan(self, reader, params):
            yield Chunk(payload={"first_task": 0, "task_count": 0}, task_count=0)

    async def test_a_planned_job_records_its_parameters_as_validated(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """With their defaults, the engine's included. A fake job, whose dataset is never opened: no date, and no
        model."""
        job = _submit(declared)

        await runner.plan_one(adb, registry)

        kind = registry.get("fake")
        assert kind is not None
        validated = kind.validate_params(FAST).model_dump(mode="json")
        assert _run_of(declared, job) == ("ds", None, "fake", None, None, validated, None, True, False)

    async def test_a_detection_job_records_its_model_its_checkpoint_and_its_dataset(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: "_Detector",
        tmp_path: Path,
    ) -> None:
        """The model its parameters name, the checkpoint the inference named at planning, and the dataset by its
        identifier and creation date."""
        job = _submit(declared, {"model": "yolo"}, "detection")

        await runner.plan_one(adb, registry, catalogue_of(tmp_path / "library"), MEDIA)

        assert _state(declared, job)[0] == "pending"
        validated = {
            "model": "yolo",
            "media": ["image"],
            "classes": [],
            "box_threshold": 0.5,
            "chunk_size": 8,
            "max_retries": 3,
            "request_timeout_s": 300.0,
        }
        made = open_dataset(tmp_path / "library" / "ds").info.creation_date
        assert made
        assert _run_of(declared, job) == ("ds", made, "detection", "yolo", "yolo26s.pt", validated, None, True, False)

    @pytest.mark.parametrize(
        ("kind", "params"),
        [("ghost", FAST), ("fake", {"task_count": -5}), ("plans-nothing", FAST)],
        ids=["an unknown kind", "invalid parameters", "no work"],
    )
    async def test_a_job_refused_at_planning_records_its_parameters_as_submitted(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection, kind: str, params: dict
    ) -> None:
        registry = Registry()
        registry.register(FakeKind())
        registry.register(self._PlansNothing())
        registry.declare(db, "worker-test")
        job = _submit(db, params, kind)

        await runner.plan_one(adb, registry)

        assert _state(db, job)[0] == "error"
        assert _run_of(db, job) == ("ds", None, kind, None, None, params, None, True, True)

    async def test_a_job_refused_once_its_dataset_was_read_records_its_date(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: "_Detector",
        tmp_path: Path,
    ) -> None:
        """A model the inference does not serve, found after the plan read the dataset."""
        job = _submit(declared, {"model": "ghost"}, "detection")

        await runner.plan_one(adb, registry, catalogue_of(tmp_path / "library"), MEDIA)

        assert _state(declared, job)[0] == "error"
        made = open_dataset(tmp_path / "library" / "ds").info.creation_date
        assert _run_of(declared, job) == ("ds", made, "detection", None, None, {"model": "ghost"}, None, True, True)

    async def test_chunks_the_queue_refuses_fail_the_job_with_the_model_its_planning_named(
        self, db: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """The plan's transaction is rolled back, its run with it: the failure records it."""
        registry = Registry()
        registry.register(self._PlansAnEmptyChunk())
        job = _submit(db, FAST, "plans-an-empty-chunk")

        await runner.plan_one(adb, registry)

        assert _state(db, job)[0] == "error"
        assert _run_of(db, job) == ("ds", None, "plans-an-empty-chunk", "yolo", "yolov8n.pt", FAST, None, True, True)

    async def test_a_job_refused_then_retried_and_planned_takes_the_run_of_that_planning(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: "_Detector",
        tmp_path: Path,
    ) -> None:
        """The application's retry puts a job its planning refused back to planning (JOB-51). Planned this time,
        the job takes the run of that planning, in place of its refusal's (JOB-163): its parameters as validated,
        its model, its checkpoint and its dataset's creation date."""
        job = _submit(declared, {"model": "yolo"}, "detection")
        # A library that does not hold the dataset: the planning refuses the job before it could open it.
        await runner.plan_one(adb, registry, _elsewhere(tmp_path), MEDIA)
        assert _state(declared, job)[0] == "error"
        assert _run_of(declared, job) == ("ds", None, "detection", None, None, {"model": "yolo"}, None, True, True)

        app_jobs.retry(declared, job)
        await runner.plan_one(adb, registry, catalogue_of(tmp_path / "library"), MEDIA)

        assert _state(declared, job)[0] == "pending"
        kind = registry.get("detection")
        assert kind is not None
        validated = kind.validate_params({"model": "yolo"}).model_dump(mode="json")
        made = open_dataset(tmp_path / "library" / "ds").info.creation_date
        assert made and validated != {"model": "yolo"}
        assert _run_of(declared, job) == ("ds", made, "detection", "yolo", "yolo26s.pt", validated, None, True, False)
        assert _runs(declared) == 1

    async def test_a_job_refused_again_after_a_retry_keeps_the_run_of_its_first_refusal(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: "_Detector",
        tmp_path: Path,
    ) -> None:
        """However far its planning got the second time: refused before it could open the dataset, then, once
        retried, for a model the inference does not serve, found after the plan read the dataset (JOB-163)."""
        job = _submit(declared, {"model": "ghost"}, "detection")
        await runner.plan_one(adb, registry, _elsewhere(tmp_path), MEDIA)
        refused_at = declared.execute(RECORDED_AT, (job,)).fetchone()
        assert refused_at is not None

        app_jobs.retry(declared, job)
        await runner.plan_one(adb, registry, catalogue_of(tmp_path / "library"), MEDIA)

        failure = declared.execute(f"SELECT state, error->>'detail' FROM {SCHEMA_NAME}.jobs WHERE id = %s", (job,))
        row = failure.fetchone()
        assert row is not None and row[0] == "error" and "ghost" in row[1]
        assert _run_of(declared, job) == ("ds", None, "detection", None, None, {"model": "ghost"}, None, True, True)
        assert declared.execute(RECORDED_AT, (job,)).fetchone() == refused_at

    async def test_a_second_planner_records_no_second_run(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """The first planner, too slow, finds the job no longer in planning, and records nothing (JOB-32)."""
        job = _submit(declared)
        await runner.plan_one(adb, registry)
        late_chunks = [Chunk(payload={"first_task": 0, "task_count": 200}, task_count=200)]

        late = history.Run(params={"late": True}, model="late")
        assert await runner.record_plan(adb, job, late_chunks, run=late) is False

        assert _runs(declared) == 1
        run = _run_of(declared, job)
        assert run is not None and run[3] is None and "late" not in run[5]

    async def test_a_plan_recorded_without_its_run_takes_what_the_queue_says(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        job = _submit(declared)
        chunks = [Chunk(payload={"first_task": 0, "task_count": 200}, task_count=200)]

        assert await runner.record_plan(adb, job, chunks)

        assert _run_of(declared, job) == ("ds", None, "fake", None, None, FAST, None, True, False)

    async def test_a_job_cancelled_during_its_planning_records_no_run(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """The application settled it: no planning recorded, and no failure."""
        planned, refused = _submit(declared), _submit(declared)
        for job in (planned, refused):
            TestCancelledDuringPlanning._cancel_as_the_application_does(declared, job)

        assert await runner.record_plan(adb, planned, [Chunk(payload={"first_task": 0}, task_count=200)]) is False
        await runner._fail_job(adb, refused, {"reason": "planning failed"}, history.Run())

        assert _runs(declared) == 0

    async def test_a_history_that_refuses_the_run_lets_the_job_be_planned_or_refused(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Under a savepoint: the plan, or the failure, is recorded all the same, and the log says what the
        history lost."""
        declared.execute(f"DROP TABLE {HISTORY_SCHEMA}.processed, {HISTORY_SCHEMA}.runs")
        planned, refused = _submit(declared), _submit(declared, kind="ghost")

        with caplog.at_level(logging.ERROR, logger="pixano-worker"):
            await runner.plan_one(adb, registry)
            await runner.plan_one(adb, registry)

        assert _state(declared, planned) == ("pending", 0, 200)
        row = declared.execute(f"SELECT state, error->>'reason' FROM {SCHEMA_NAME}.jobs WHERE id = %s", (refused,))
        assert row.fetchone() == ("error", "unknown job kind")
        for job in (planned, refused):
            assert f"history {HISTORY_SCHEMA} refused the run of job {job} (UndefinedTable" in caplog.text


class TestExecution:
    async def test_runs_a_job_to_completion(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """A fake job of 200 tasks runs to the end."""
        job = _submit(declared)
        await runner.plan_one(adb, registry)

        while await runner.run_batch(adb, registry, "worker-test", 8):
            pass

        assert _state(declared, job) == ("done", 200, 200)

    async def test_reports_progress_as_it_goes(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared)
        await runner.plan_one(adb, registry)

        await runner.run_batch(adb, registry, "worker-test", 3)

        assert _state(declared, job)[1] == 60
        events = declared.execute(
            f"SELECT payload FROM {SCHEMA_NAME}.job_events WHERE job_id = %s AND type = 'progress' ORDER BY id",
            (job,),
        ).fetchall()
        assert [event[0]["done_tasks"] for event in events] == [20, 40, 60]

    async def test_the_job_announces_once_that_it_is_running(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """Without this event, the interface shows "pending" under a bar that moves forward.

        Seen in the browser: the job did move to running in the database, without
        anything telling the stream.
        """
        job = _submit(declared)
        await runner.plan_one(adb, registry)

        while await runner.run_batch(adb, registry, "worker-test", 8):
            pass

        states = declared.execute(
            f"SELECT payload->>'state' FROM {SCHEMA_NAME}.job_events WHERE job_id = %s AND type = 'state' ORDER BY id",
            (job,),
        ).fetchall()
        assert [row[0] for row in states] == ["pending", "running", "done"]

    async def test_progress_events_carry_absolute_counters(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """Sequence identifiers are assigned before the commit: a reader can skip one, and must
        be able to rely on the next. Increments would forbid it."""
        _submit(declared)
        await runner.plan_one(adb, registry)
        await runner.run_batch(adb, registry, "worker-test", 2)

        events = declared.execute(
            f"SELECT payload FROM {SCHEMA_NAME}.job_events WHERE type = 'progress' ORDER BY id"
        ).fetchall()
        assert all("total_tasks" in event[0] for event in events)
        assert [event[0]["done_tasks"] for event in events] == [20, 40]

    async def test_a_failing_chunk_fails_the_job(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared, params={**FAST, "fail_at_chunk": 3})
        await runner.plan_one(adb, registry)

        while await runner.run_batch(adb, registry, "worker-test", 4):
            pass

        assert _state(declared, job)[0] == "error"

    async def test_the_other_chunks_still_run(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """A job does not stop at the first corrupted item: it finishes and reports."""
        _submit(declared, params={**FAST, "fail_at_chunk": 3})
        await runner.plan_one(adb, registry)

        while await runner.run_batch(adb, registry, "worker-test", 4):
            pass

        row = declared.execute(
            f"SELECT count(*) FILTER (WHERE state = 'done'), count(*) FILTER (WHERE state = 'error') "
            f"FROM {SCHEMA_NAME}.job_chunks"
        ).fetchone()
        assert row == (9, 1)


class TestCancellation:
    async def test_stops_between_batches(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """A cancellation along the way stops cleanly.

        The worker sees the cancellation before the next chunk: it takes it out of the queue
        rather than running it, then settles the job.
        """
        job = _submit(declared)
        await runner.plan_one(adb, registry)
        await runner.run_batch(adb, registry, "worker-test", 3)

        declared.execute(f"UPDATE {SCHEMA_NAME}.jobs SET cancel_requested_at = now() WHERE id = %s", (job,))
        while await runner.run_batch(adb, registry, "worker-test", 3):
            pass

        state, done, total = _state(declared, job)
        assert state == "cancelled"
        assert done == 60, "the work already done stays counted"
        assert total == 200

    async def test_a_cancelled_chunk_never_comes_back(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """Handing it back as "pending" would have it reclaimed endlessly, and the job would never settle."""
        job = _submit(declared)
        await runner.plan_one(adb, registry)
        declared.execute(f"UPDATE {SCHEMA_NAME}.jobs SET cancel_requested_at = now() WHERE id = %s", (job,))

        turns = 0
        while await runner.run_batch(adb, registry, "worker-test", 4) and turns < 20:
            turns += 1

        assert turns < 20, "the loop does not terminate"
        row = declared.execute(f"SELECT count(*) FROM {SCHEMA_NAME}.job_chunks WHERE state = 'pending'").fetchone()
        assert row is not None and row[0] == 0

    async def test_work_already_done_is_not_undone(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared)
        await runner.plan_one(adb, registry)
        await runner.run_batch(adb, registry, "worker-test", 2)
        declared.execute(f"UPDATE {SCHEMA_NAME}.jobs SET cancel_requested_at = now() WHERE id = %s", (job,))
        declared.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET state = 'cancelled' WHERE state = 'pending'")

        while await runner.run_batch(adb, registry, "worker-test", 3):
            pass

        row = declared.execute(f"SELECT count(*) FROM {SCHEMA_NAME}.job_chunks WHERE state = 'done'").fetchone()
        assert row is not None and row[0] == 2


class TestRecovery:
    async def test_an_interrupted_job_resumes_where_it_stopped(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """A worker dies, another takes over — simulated.

        What a `kill -9` leaves behind is running chunks with a lease. The worker that restarts
        hands its own back; those of a worker that does not come back expire.
        """
        job = _submit(declared)
        await runner.plan_one(adb, registry)
        await runner.run_batch(adb, registry, "worker-dead", 2)
        await queue.claim(adb, "worker-dead", 3)

        recovery = await queue.release_own(adb, "worker-dead")
        assert recovery.requeued == 3
        while await runner.run_batch(adb, registry, "worker-alive", 8):
            pass

        assert _state(declared, job) == ("done", 200, 200)

    async def test_no_task_is_counted_twice_after_a_resume(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """Resuming must not inflate the progress beyond the total."""
        job = _submit(declared)
        await runner.plan_one(adb, registry)
        await runner.run_batch(adb, registry, "worker-dead", 4)
        await queue.claim(adb, "worker-dead", 2)
        await queue.release_own(adb, "worker-dead")

        while await runner.run_batch(adb, registry, "worker-alive", 8):
            pass

        state, done, total = _state(declared, job)
        assert (state, done) == ("done", total)

    async def test_a_chunk_a_dead_worker_had_written_adds_and_changes_nothing(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The dataset is written before the queue hears of it: a worker that dies between the two has its
        chunk run again, on rows a person may have changed since."""
        monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
        info = DatasetInfo(id="ds", name="ds", record=Record, classification=Classification)
        library = tmp_path / "library"
        create_dataset(library / "ds", info).add_records({"records": [Record(id=f"task-{n}") for n in range(20)]})
        catalogue = catalogue_of(library)
        job = _submit(declared, {"task_count": 20, "seconds_per_task": 0.0, "write_to": "classifications"})
        await runner.plan_one(adb, registry, catalogue)

        async def dies(*_args: object, **_kwargs: object) -> None:
            return None

        with monkeypatch.context() as dying:
            dying.setattr(queue, "finish", dies)
            await runner.run_batch(adb, registry, "worker-dead", 1, catalogue)
        person = open_dataset(library / "ds")
        (changed, *others) = person.get_data("classifications")
        person.update_data("classifications", [changed.model_copy(update={"labels": ["a person's"]})])
        left = open_dataset(library / "ds").get_data("classifications")
        assert len(others) == 19

        await queue.release_own(adb, "worker-dead")
        while await runner.run_batch(adb, registry, "worker-alive", 8, catalogue):
            pass

        assert _state(declared, job) == ("done", 20, 20)
        assert open_dataset(library / "ds").get_data("classifications") == left


class _Detector:
    """An inference that finds one box on every image, and counts those it is asked about.

    Attributes:
        asked: How many images it was asked about.
        images: Each image it was asked about, as the inference designates it, in order.
    """

    def __init__(self) -> None:
        self.asked = 0
        self.images: list[str] = []

    def client(self, *_args: object, **_kwargs: object) -> "_Detector":
        return self

    def __enter__(self) -> "_Detector":
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def list_models(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="yolo", model_path="yolo26s.pt", capability="detection")]

    def detection(self, request: Any, **_kwargs: object) -> SimpleNamespace:
        self.asked += 1
        self.images.append(request.image)
        return SimpleNamespace(data=SimpleNamespace(boxes=[[10, 10, 50, 50]], scores=[0.9], classes=["car"]))


@pytest.fixture
def detector(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Detector:
    """Behind a dataset of one image, `ds` in the library `tmp_path / "library"`."""
    monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
    info = DatasetInfo(id="ds", name="ds", record=Record, views={"image": Image})
    image = Image(id="v1", record_id="r1", logical_name="image", uri="/medias/a.png", width=100, height=100)
    create_dataset(tmp_path / "library" / "ds", info).add_records({"records": Record(id="r1"), "images": image})
    detector = _Detector()
    monkeypatch.setattr("pixano_worker.kinds.inference.SyncPixanoInferenceClient", detector.client)
    return detector


@pytest.fixture
def two_images(detector: _Detector, tmp_path: Path) -> _Detector:
    """The `detector` fixture, behind its dataset with a second image, `v2`, on a record of its own."""
    image = Image(id="v2", record_id="r2", logical_name="image", uri="/medias/b.png", width=100, height=100)
    open_dataset(tmp_path / "library" / "ds").add_records({"records": Record(id="r2"), "images": image})
    return detector


def _request(registry: Registry, view_id: str) -> str:
    """What a detection job with the model `yolo` asks about an image (`JobKind.request_id`)."""
    kind = registry.get("detection")
    assert kind is not None
    return kind.request_id(kind.validate_params({"model": "yolo"}), view_id)


class _Segmenter:
    """An inference that outlines each box it is asked about with a mask filling it, and keeps the images it is asked
    about.

    Attributes:
        images: Each image it was asked about, as the inference designates it, in order.
    """

    def __init__(self) -> None:
        self.images: list[str] = []

    def client(self, *_args: object, **_kwargs: object) -> "_Segmenter":
        return self

    def __enter__(self) -> "_Segmenter":
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def list_models(self) -> list[SimpleNamespace]:
        return [SimpleNamespace(name="sam", model_path="sam2.1-hiera-tiny", capability=SEGMENTATION_CAPABILITY)]

    def segmentation(self, request: Any, **_kwargs: object) -> SimpleNamespace:
        self.images.append(request.image)
        masks = []
        for left, top, right, bottom in request.boxes:
            pixels = np.zeros((100, 100), dtype=np.uint8, order="F")
            pixels[top:bottom, left:right] = 1
            encoded = mask_api.encode(pixels)
            masks.append([SimpleNamespace(size=list(encoded["size"]), counts=encoded["counts"])])
        return SimpleNamespace(data=SimpleNamespace(masks=masks))


@pytest.fixture
def segmenter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Segmenter:
    """Behind a dataset `ds` in the library of `tmp_path` of two images of 100 by 100 pixels, `v1` and `v2`, each on
    a record of its own and holding a person's box, `b1` and `b2`, on an object of its own."""
    monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
    info = DatasetInfo(id="ds", name="ds", record=Record, entity=Entity, bbox=BBox, views={"image": Image})
    dataset = create_dataset(tmp_path / "library" / "ds", info)
    for n, name in ((1, "a"), (2, "b")):
        image = Image(
            id=f"v{n}", record_id=f"r{n}", logical_name="image", uri=f"/medias/{name}.png", width=100, height=100
        )
        dataset.add_records({"records": Record(id=f"r{n}"), "images": image})
        dataset.add_data("entities", [Entity(id=f"e{n}", record_id=f"r{n}")])
        box = BBox(
            id=f"b{n}",
            record_id=f"r{n}",
            view_id=f"v{n}",
            entity_id=f"e{n}",
            coords=[0.1, 0.1, 0.4, 0.4],
            format="xywh",
            is_normalized=True,
        )
        dataset.add_data("bboxes", [box])
    segmenter = _Segmenter()
    monkeypatch.setattr("pixano_worker.kinds.inference.SyncPixanoInferenceClient", segmenter.client)
    return segmenter


def _box_request(registry: Registry, library: Path, box_id: str) -> str:
    """What a segmentation job with the model `sam` asks about a box of `ds`, where it is (`JobKind.request_id`)."""
    kind = registry.get("segmentation")
    assert kind is not None
    (box,) = open_dataset(library / "ds").get_data("bboxes", ids=[box_id])
    return kind.request_id(kind.validate_params({"model": "sam"}), box.view_id, [box.id, *drawn(box)])


def _processed(db: psycopg.Connection) -> list[tuple[str, ...]]:
    """What the history recorded as processed: each request, its job, its record and its key."""
    return db.execute(
        f"SELECT request_id, job_id::text, record_id, key FROM {HISTORY_SCHEMA}.processed ORDER BY 1, 2"
    ).fetchall()


async def _run_jobs(
    adb: psycopg.AsyncConnection, registry: Registry, library: Path, worker: str = "worker-alive"
) -> None:
    """Plan the job waiting to be planned, then run every chunk that can be claimed, as a worker does."""
    await runner.plan_one(adb, registry, catalogue_of(library), MEDIA)
    while await runner.run_batch(adb, registry, worker, 8, catalogue=catalogue_of(library), media=MEDIA):
        pass


class _OutlastedOnceListed:
    """A pool whose work outlasts its time limit once it listed what it processed, whatever the clock says.

    As `WorkerThreads.run` does past the limit, `run` raises `TimeLimitExceeded` and leaves the thread running:
    here, at the moment the work says it listed (`listed`), so that the limit falls between the listing and the
    end of the thread, which waits for `release`.
    """

    #: How long the test waits for the work, or the work for the test, before calling it hung.
    HUNG_AFTER_S = 10.0

    def __init__(self) -> None:
        self.listed, self.release = threading.Event(), threading.Event()
        self.thread: threading.Thread | None = None

    async def run(self, work: Callable[[], Any], timeout_s: float | None = None) -> Any:
        self.thread = threading.Thread(target=work, name="outlasted")
        self.thread.start()
        if not await asyncio.to_thread(self.listed.wait, self.HUNG_AFTER_S):
            pytest.fail("the work never listed what it processed")
        raise TimeLimitExceeded(f"no result within the time limit of {timeout_s} s")

    def let_go(self) -> None:
        """Let the thread end, holding no dataset's write lock past the test."""
        self.release.set()
        if self.thread is not None:
            self.thread.join(self.HUNG_AFTER_S)


class TestAJobSubmittedAgain:
    """What an earlier job asked its model is not asked again, and what the job itself asked is (JOB-161, JOB-82):
    whatever ended the chunks that asked it, and whatever became of the queue since (JOB-163 to JOB-165)."""

    async def test_a_chunk_whose_worker_died_before_its_end_asks_again_and_a_later_job_does_not(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: _Detector,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Its rows were written, but what it listed goes to the history with the chunk's end, which never came:
        its retry asks again, and adds nothing twice."""

        async def dies(*_args: object, **_kwargs: object) -> None:
            return None

        first = _submit(declared, {"model": "yolo"}, "detection")
        with monkeypatch.context() as dying:
            dying.setattr(queue, "finish", dies)
            await _run_jobs(adb, registry, tmp_path / "library", "worker-dead")
        boxes = open_dataset(tmp_path / "library" / "ds").get_data("bboxes")
        assert (len(boxes), detector.asked, _processed(declared)) == (1, 1, [])

        await queue.release_own(adb, "worker-dead")
        await _run_jobs(adb, registry, tmp_path / "library")

        assert await runner.job_outcome(adb, first) == {"produced": 1, "skipped": 0, "quarantined": 0}
        assert detector.asked == 2

        second = _submit(declared, {"model": "yolo"}, "detection")
        await _run_jobs(adb, registry, tmp_path / "library")

        assert await runner.job_outcome(adb, second) == {"produced": 0, "skipped": 1, "quarantined": 0}
        assert detector.asked == 2
        assert open_dataset(tmp_path / "library" / "ds").get_data("bboxes") == boxes
        assert _processed(declared) == [(_request(registry, "v1"), first, "r1", "v1")]

    async def test_what_a_failed_write_wrote_is_not_proposed_again(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        two_images: _Detector,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The chunk fails on its second image: its failure records the first, which a job submitted again skips,
        and that job asks about the second alone."""
        add = JobWriter.add

        def fails_on_the_second_image(writer: JobWriter, table: str, key: str, *args: Any, **kwargs: Any) -> Any:
            if key == "v2":
                raise DatasetIntegrityError("the record of image v2 is gone")
            return add(writer, table, key, *args, **kwargs)

        first = _submit(declared, {"model": "yolo"}, "detection")
        with monkeypatch.context() as failing:
            failing.setattr(JobWriter, "add", fails_on_the_second_image)
            await _run_jobs(adb, registry, tmp_path / "library")
        assert _state(declared, first)[0] == "error"
        assert _processed(declared) == [(_request(registry, "v1"), first, "r1", "v1")]

        second = _submit(declared, {"model": "yolo"}, "detection")
        await _run_jobs(adb, registry, tmp_path / "library")

        assert two_images.images == ["/medias/a.png", "/medias/b.png", "/medias/b.png"]
        assert await runner.job_outcome(adb, second) == {"produced": 1, "skipped": 1, "quarantined": 0}

    async def test_what_a_chunk_handed_back_wrote_is_recorded(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        two_images: _Detector,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        writing: Callable[..., AbstractContextManager[threading.Event]],
    ) -> None:
        """A person's save holds the dataset past the wait while the chunk writes its second image: the chunk is
        handed back with its first image recorded. A job submitted before the chunk runs again asks about the
        second image alone; the chunk, run again, asks about the first again — what its own job recorded does not
        count — and skips the second, which that job recorded."""
        monkeypatch.setattr(runner, "CHUNK_DATASET_BUSY_WAIT_S", 0.0)
        add = JobWriter.add
        saving, saved = ExitStack(), threading.Event()

        def a_save_starts_before_the_second_image(
            writer: JobWriter, table: str, key: str, *args: Any, **kwargs: Any
        ) -> list[str]:
            if key == "v2" and not saved.is_set():
                saved.set()
                saving.enter_context(writing(tmp_path / "library" / "ds"))
            return add(writer, table, key, *args, **kwargs)

        first = _submit(declared, {"model": "yolo"}, "detection")
        with saving, monkeypatch.context() as patched:
            patched.setattr(JobWriter, "add", a_save_starts_before_the_second_image)
            await _run_jobs(adb, registry, tmp_path / "library")
        assert saved.is_set()
        chunk = declared.execute(f"SELECT state FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s", (first,))
        assert chunk.fetchone() == ("pending",)
        assert _processed(declared) == [(_request(registry, "v1"), first, "r1", "v1")]

        # Handed back after a delay (`queue.RETRY_BASE_DELAY`): the job submitted again runs first.
        second = _submit(declared, {"model": "yolo"}, "detection")
        await _run_jobs(adb, registry, tmp_path / "library")

        assert two_images.images[2:] == ["/medias/b.png"]
        assert await runner.job_outcome(adb, second) == {"produced": 1, "skipped": 1, "quarantined": 0}

        declared.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET available_at = now() WHERE job_id = %s", (first,))
        await _run_jobs(adb, registry, tmp_path / "library")

        assert two_images.images[3:] == ["/medias/a.png"]
        assert await runner.job_outcome(adb, first) == {"produced": 1, "skipped": 1, "quarantined": 0}
        assert len(open_dataset(tmp_path / "library" / "ds").get_data("bboxes")) == 2

    async def test_the_masks_a_segmentation_handed_back_wrote_are_recorded(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        segmenter: _Segmenter,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        writing: Callable[..., AbstractContextManager[threading.Event]],
    ) -> None:
        """As for a detection, though a mask names the object of its box, which must still exist for its box to be
        listed (JOB-85): `add` checked it under the dataset's lock, and the listing, which the save refuses that lock
        too, goes by what `add` found. The chunk is handed back with the first image's box recorded, and a job
        submitted before the chunk runs again asks about the second image's box alone."""
        monkeypatch.setattr(runner, "CHUNK_DATASET_BUSY_WAIT_S", 0.0)
        add = JobWriter.add
        saving, saved = ExitStack(), threading.Event()

        def a_save_starts_before_the_second_image(
            writer: JobWriter, table: str, key: str, *args: Any, **kwargs: Any
        ) -> list[str]:
            if key == "v2" and not saved.is_set():
                saved.set()
                saving.enter_context(writing(tmp_path / "library" / "ds"))
            return add(writer, table, key, *args, **kwargs)

        first = _submit(declared, {"model": "sam"}, "segmentation")
        with saving, monkeypatch.context() as patched:
            patched.setattr(JobWriter, "add", a_save_starts_before_the_second_image)
            await _run_jobs(adb, registry, tmp_path / "library")
        assert saved.is_set()
        chunk = declared.execute(f"SELECT state FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s", (first,))
        assert chunk.fetchone() == ("pending",)
        assert _processed(declared) == [(_box_request(registry, tmp_path / "library", "b1"), first, "r1", "v1")]

        second = _submit(declared, {"model": "sam"}, "segmentation")
        await _run_jobs(adb, registry, tmp_path / "library")

        assert segmenter.images == ["/medias/a.png", "/medias/b.png", "/medias/b.png"]
        assert await runner.job_outcome(adb, second) == {"produced": 1, "skipped": 1, "quarantined": 0}
        masks = open_dataset(tmp_path / "library" / "ds").get_data("masks")
        assert sorted(mask.entity_id for mask in masks) == ["e1", "e2"]

    async def test_a_box_whose_mask_names_an_object_deleted_before_its_chunk_runs_again_is_asked_about_again(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        segmenter: _Segmenter,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The first attempt writes both masks, and its worker dies before the chunk ends. A person then gives the
        first box a new object, and deletes the old one, which its mask names. The chunk, run again, adds nothing:
        that mask still names the old object, which no longer exists, so the box is not recorded (JOB-85). A job
        submitted again asks about that box alone, and gives the new object its mask."""

        async def dies(*_args: object, **_kwargs: object) -> None:
            return None

        first = _submit(declared, {"model": "sam"}, "segmentation")
        with monkeypatch.context() as dying:
            dying.setattr(queue, "finish", dies)
            await _run_jobs(adb, registry, tmp_path / "library", "worker-dead")
        person = open_dataset(tmp_path / "library" / "ds")
        person.add_data("entities", [Entity(id="e1-new", record_id="r1")])
        (box,) = person.get_data("bboxes", ids=["b1"])
        person.update_data("bboxes", [box.model_copy(update={"entity_id": "e1-new"})])
        person.delete_data("entities", ["e1"])

        await queue.release_own(adb, "worker-dead")
        await _run_jobs(adb, registry, tmp_path / "library")

        assert await runner.job_outcome(adb, first) == {"produced": 2, "skipped": 0, "quarantined": 0}
        assert _processed(declared) == [(_box_request(registry, tmp_path / "library", "b2"), first, "r2", "v2")]

        second = _submit(declared, {"model": "sam"}, "segmentation")
        await _run_jobs(adb, registry, tmp_path / "library")

        assert segmenter.images == ["/medias/a.png", "/medias/b.png"] * 2 + ["/medias/a.png"]
        assert await runner.job_outcome(adb, second) == {"produced": 1, "skipped": 1, "quarantined": 0}
        masks = open_dataset(tmp_path / "library" / "ds").get_data("masks")
        assert sorted(mask.entity_id for mask in masks) == ["e1", "e1-new", "e2"]

    async def test_what_a_write_that_timed_out_by_itself_wrote_is_recorded(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        two_images: _Detector,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A timeout the kind's code meets itself — a socket's, on its second image — is not the engine's limit: its
        thread is over, and the chunk handed back records the first image, as after a transient failure. It is
        reported as the limit, until JOB-67 (target) tells the two apart."""
        add = JobWriter.add

        def times_out_on_the_second_image(writer: JobWriter, table: str, key: str, *args: Any, **kwargs: Any) -> Any:
            if key == "v2":
                raise TimeoutError("a socket of the storage timed out")
            return add(writer, table, key, *args, **kwargs)

        first = _submit(declared, {"model": "yolo"}, "detection")
        with monkeypatch.context() as patched:
            patched.setattr(JobWriter, "add", times_out_on_the_second_image)
            await _run_jobs(adb, registry, tmp_path / "library")

        chunk = declared.execute(
            f"SELECT state, error->>'reason' FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s", (first,)
        )
        assert chunk.fetchone() == ("pending", "time limit exceeded")
        assert _processed(declared) == [(_request(registry, "v1"), first, "r1", "v1")]

    async def test_an_attempt_abandoned_at_its_time_limit_records_nothing(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: _Detector,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Its thread listed its image, then outlasted the chunk's limit: it may still be writing, so what it listed
        is not known to be written. The chunk is handed back with nothing recorded, and the next attempt records
        what it writes (JOB-165)."""
        pool = _OutlastedOnceListed()
        record_processed = JobWriter.record_processed

        def lists_then_hangs(writer: JobWriter, *args: Any, **kwargs: Any) -> None:
            record_processed(writer, *args, **kwargs)
            pool.listed.set()
            pool.release.wait(pool.HUNG_AFTER_S)

        monkeypatch.setattr(JobWriter, "record_processed", lists_then_hangs)
        job = _submit(declared, {"model": "yolo"}, "detection")
        await runner.plan_one(adb, registry, catalogue_of(tmp_path / "library"), MEDIA)
        (chunk,) = await queue.claim(adb, "worker-test", 1)

        try:
            await runner.run_chunk(
                adb,
                registry,
                chunk,
                catalogue_of(tmp_path / "library"),
                MEDIA,
                timeout_s=1.0,
                threads=pool,  # type: ignore[arg-type]
            )
        finally:
            pool.let_go()

        row = declared.execute(
            f"SELECT state, error->>'reason' FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s", (job,)
        )
        assert row.fetchone() == ("pending", "time limit exceeded")
        assert _processed(declared) == []

    async def test_the_history_outlives_the_queue(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: _Detector,
        tmp_path: Path,
    ) -> None:
        """Dropped as a worker that refuses a stale queue says to (JOB-6), the queue starts empty again; what the
        jobs processed stays, and the same job submitted again asks nothing."""
        _submit(declared, {"model": "yolo"}, "detection")
        await _run_jobs(adb, registry, tmp_path / "library")
        declared.execute(f"DROP SCHEMA {SCHEMA_NAME} CASCADE")
        ensure_schema(declared)
        registry.declare(declared, "worker-test")

        again = _submit(declared, {"model": "yolo"}, "detection")
        await _run_jobs(adb, registry, tmp_path / "library")

        assert await runner.job_outcome(adb, again) == {"produced": 0, "skipped": 1, "quarantined": 0}
        assert detector.asked == 1

    async def test_a_dataset_made_again_under_its_identifier_starts_with_nothing_processed(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: _Detector,
        tmp_path: Path,
    ) -> None:
        """Imported again, or made again by hand: the history names a dataset by its creation date too (JOB-163)."""
        library = tmp_path / "library"
        _submit(declared, {"model": "yolo"}, "detection")
        await _run_jobs(adb, registry, library)
        catalogue = catalogue_of(library)
        replaced = catalogue.open("ds")
        made = replaced.info.creation_date
        info = DatasetInfo(id="ds", name="ds", record=Record, views={"image": Image})
        image = Image(id="v1", record_id="r1", logical_name="image", uri="/medias/a.png", width=100, height=100)
        made_again = Dataset.create(library / "made-again", info)
        with catalogue.adding(made_again, "made-again", replacing=replaced.incarnation):
            pass
        made_again.add_records({"records": Record(id="r1"), "images": image})
        assert catalogue_of(library).open("ds").info.creation_date != made

        again = _submit(declared, {"model": "yolo"}, "detection")
        await _run_jobs(adb, registry, library)

        assert await runner.job_outcome(adb, again) == {"produced": 1, "skipped": 0, "quarantined": 0}
        assert detector.asked == 2


class TestALookupTheDatabaseRefuses:
    """A kind's lookup of the history meets the database's errors in the kind's thread, and they come out of its
    `process` to the engine (JOB-165)."""

    async def test_a_history_that_cannot_be_read_fails_the_chunk_and_says_why(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: _Detector,
        tmp_path: Path,
    ) -> None:
        """Its table dropped by hand: no image is asked about."""
        declared.execute(f"DROP TABLE {HISTORY_SCHEMA}.processed")
        job = _submit(declared, {"model": "yolo"}, "detection")

        await _run_jobs(adb, registry, tmp_path / "library")

        row = declared.execute(
            f"SELECT state, error->>'reason' FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s", (job,)
        )
        state, reason = row.fetchone()
        assert (state, detector.asked) == ("error", 0)
        assert f"{HISTORY_SCHEMA}.processed" in reason

    async def test_a_lookup_the_database_did_not_answer_leaves_the_chunk_to_its_lease(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: _Detector,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """As any outage around a chunk (JOB-24), until a chunk gets a working connection (JOB-20)."""

        async def unanswered(*_args: object) -> set[str]:
            raise psycopg.OperationalError("server closed the connection unexpectedly")

        monkeypatch.setattr(history, "processed_by_other_jobs", unanswered)
        job = _submit(declared, {"model": "yolo"}, "detection")
        await runner.plan_one(adb, registry, catalogue_of(tmp_path / "library"), MEDIA)
        (chunk,) = await queue.claim(adb, "worker-test", 1)

        with pytest.raises(psycopg.OperationalError):
            await runner.run_chunk(adb, registry, chunk, catalogue_of(tmp_path / "library"), MEDIA)

        row = declared.execute(f"SELECT state FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s", (job,)).fetchone()
        assert (row, detector.asked) == (("running",), 0)

    async def test_a_lookup_that_waited_too_long_for_a_lock_fails_the_chunk(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: _Detector,
        tmp_path: Path,
        postgres_url: str,
    ) -> None:
        """A newer worker's migration holds the history's table: the lookup gives up, an operational error on a
        connection still there. The chunk fails and says why, rather than being left to its lease as on an outage,
        to be computed again until its attempts run out with no reason given (JOB-165)."""
        job = _submit(declared, {"model": "yolo"}, "detection")
        await runner.plan_one(adb, registry, catalogue_of(tmp_path / "library"), MEDIA)
        (chunk,) = await queue.claim(adb, "worker-test", 1)
        await adb.execute("SET lock_timeout = '50ms'")

        with psycopg.connect(postgres_url) as migrating:
            migrating.execute(f"LOCK TABLE {HISTORY_SCHEMA}.processed IN ACCESS EXCLUSIVE MODE")
            await runner.run_chunk(adb, registry, chunk, catalogue_of(tmp_path / "library"), MEDIA)
            migrating.rollback()

        row = declared.execute(
            f"SELECT state, error->>'reason' FROM {SCHEMA_NAME}.job_chunks WHERE job_id = %s", (job,)
        )
        state, reason = row.fetchone()
        assert (state, detector.asked, _state(declared, job)[0]) == ("error", 0, "error")
        assert f"({HISTORY_SCHEMA})" in reason and "LockNotAvailable" in reason


class _Answering:
    """A chunk's connection without PostgreSQL: it keeps each statement it is sent, in order, and answers that the
    job is not cancelled, and that another job processed the request `a`."""

    def __init__(self) -> None:
        self.sent: list[str] = []

    async def execute(self, statement: str, params: object = None) -> "_Answering":
        self.sent.append(statement)
        return self

    async def fetchone(self) -> tuple[bool]:
        return (False,)

    async def fetchall(self) -> list[tuple[str]]:
        return [("a",)]


class TestTheChunkConnection:
    """The chunk's connection, which its keeper and its kind's lookups of the history share (JOB-165)."""

    DATASET = DatasetKey("ds", "2026-12-07T10:00:00+00:00")

    #: How long a test waits for the keeper or a lookup before calling it hung: far beyond what either takes.
    HUNG_AFTER_S = 10.0

    async def test_a_lookup_from_the_kinds_thread_is_answered_on_the_loop_on_the_chunks_connection(self) -> None:
        conn = _Answering()
        lookup = runner._ChunkConnection(conn).lookup("job-1", ChunkProgress(1))  # type: ignore[arg-type]

        assert await asyncio.to_thread(lookup, self.DATASET, ["a", "b"]) == {"a"}

        assert conn.sent == [history.PROCESSED_BY_OTHER_JOBS]

    async def test_a_lookup_once_the_attempt_is_over_is_refused_and_sends_nothing(self) -> None:
        """A thread the engine stopped waiting for may still ask: the connection now ends the chunk, or serves
        another one."""
        conn = _Answering()
        chunk_conn = runner._ChunkConnection(conn)  # type: ignore[arg-type]
        lookup = chunk_conn.lookup("job-1", ChunkProgress(1))
        chunk_conn.close()

        with pytest.raises(ChunkCancelled):
            await asyncio.to_thread(lookup, self.DATASET, ["a"])

        assert conn.sent == []

    async def test_a_lookup_waits_for_the_end_of_a_keepers_round(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Recording a chunk's progress takes a transaction: a lookup sent in the middle would run inside it, and
        abort it if it failed."""
        conn = _Answering()
        chunk_conn = runner._ChunkConnection(conn)  # type: ignore[arg-type]
        between, resumed = asyncio.Event(), asyncio.Event()

        async def record_progress(conn: _Answering, _chunk: queue.Chunk, _done: int) -> bool:
            await conn.execute("BEGIN")
            between.set()
            await resumed.wait()
            await conn.execute("COMMIT")
            return True

        monkeypatch.setattr(queue, "record_progress", record_progress)
        monkeypatch.setattr(runner, "PROGRESS_INTERVAL_S", 0.01)
        progress = ChunkProgress(2)
        progress.advance_to(1)
        chunk = queue.Chunk(id=1, job_id="job-1", seq=0, payload={}, task_count=2, attempts=1)

        async with runner._chunk_kept_alive(chunk_conn, chunk, progress, "chunk 0 of job job-1"):
            await asyncio.wait_for(between.wait(), self.HUNG_AFTER_S)
            looked_up = asyncio.create_task(chunk_conn.processed(self.DATASET, "job-1", ["a"]))
            await asyncio.sleep(0.05)
            sent_meanwhile = list(conn.sent)
            resumed.set()
            assert await asyncio.wait_for(looked_up, self.HUNG_AFTER_S) == {"a"}

        assert sent_meanwhile == ["BEGIN"]
        assert conn.sent[:4] == ["BEGIN", "COMMIT", queue.IS_CANCELLED, history.PROCESSED_BY_OTHER_JOBS]

    @pytest.mark.parametrize("why", [NOT_AWAITED, JOB_CANCELLED, TAKEN_OVER])
    async def test_a_chunk_told_to_stop_looks_nothing_up(self, why: str, monkeypatch: pytest.MonkeyPatch) -> None:
        """It stops at its lookup, as between two steps, without a word to the loop."""
        conn = _Answering()
        progress = ChunkProgress(1)
        lookup = runner._ChunkConnection(conn).lookup("job-1", progress)  # type: ignore[arg-type]
        progress.cancel(why)
        monkeypatch.setattr(asyncio, "run_coroutine_threadsafe", lambda *_args: pytest.fail("the loop was asked"))

        with pytest.raises(ChunkCancelled, match=why):
            await asyncio.to_thread(lookup, self.DATASET, ["a"])

        assert conn.sent == []

    async def test_a_lookup_from_the_loop_itself_is_refused(self) -> None:
        """Waiting on the loop for the loop, it would wait for good."""
        lookup = runner._ChunkConnection(_Answering()).lookup("job-1", ChunkProgress(1))  # type: ignore[arg-type]

        with pytest.raises(RuntimeError, match="never from the loop's own"):
            lookup(self.DATASET, ["a"])

    async def test_the_engine_closes_it_to_the_kind_once_the_chunk_ended(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        detector: _Detector,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Whatever ended the attempt, a normal end included, where nothing told the chunk's progress to stop: a
        lookup its thread still sends reaches neither the statements that end the chunk nor the next chunk the pool
        lends the connection to, since those take no turn."""
        lookups: list[Callable[[DatasetKey, list[str]], set[str]]] = []
        reader_for = runner._reader_for

        def keeps_the_chunks_lookup(*args: Any, **kwargs: Any) -> Any:
            if kwargs.get("history", NO_HISTORY) is not NO_HISTORY:
                lookups.append(kwargs["history"])
            return reader_for(*args, **kwargs)

        sent: list[tuple[Any, ...]] = []
        processed_by_other_jobs = history.processed_by_other_jobs

        async def sends(*args: Any) -> set[str]:
            sent.append(args)
            return await processed_by_other_jobs(*args)

        monkeypatch.setattr(runner, "_reader_for", keeps_the_chunks_lookup)
        monkeypatch.setattr(history, "processed_by_other_jobs", sends)
        job = _submit(declared, {"model": "yolo"}, "detection")
        await _run_jobs(adb, registry, tmp_path / "library")
        assert (_state(declared, job)[0], len(lookups), len(sent)) == ("done", 1, 1)

        with pytest.raises(ChunkCancelled, match="attempt is over"):
            await asyncio.to_thread(lookups[0], self.DATASET, ["a"])

        assert len(sent) == 1


class TestAbandonedChunk:
    """A chunk set aside by the recovery did not settle its job."""

    async def test_a_job_whose_last_chunk_is_set_aside_ends_in_error(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared, params={"task_count": 20, "chunk_size": 20, "seconds_per_task": 0.0})
        await runner.plan_one(adb, registry)
        for _ in range(queue.MAX_ATTEMPTS):
            await queue.claim(adb, "worker-dying", 1)
            declared.execute(
                f"UPDATE {SCHEMA_NAME}.job_chunks SET lease_until = now() - interval '1 minute' "
                "WHERE state = 'running'"
            )
            recovery = await queue.reclaim_expired(adb)

        await runner.settle_abandoned(adb, recovery)

        assert _state(declared, job)[0] == "error"


class TestNotification:
    """The doorbell that wakes the interface."""

    async def test_an_event_rings_only_once_committed(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, postgres_url: str
    ) -> None:
        """PostgreSQL only delivers a NOTIFY at commit.

        This is what guarantees that a woken reader always finds the row in the database —
        without this property an application-level acknowledgement would be needed.
        """
        job = _submit(declared)

        with psycopg.connect(postgres_url, autocommit=True) as listener:
            listener.execute(f"LISTEN {NOTIFY_CHANNEL}")

            async with await psycopg.AsyncConnection.connect(postgres_url) as writer:
                await queue.record_event(writer, job, "state", {"state": "planning"})
                assert list(listener.notifies(timeout=0.3)) == [], "nothing must ring before the commit"
                await writer.commit()

            received = list(listener.notifies(timeout=3, stop_after=1))

        assert len(received) == 1
        payload = json.loads(received[0].payload)
        assert payload["job_id"] == job
        assert payload["type"] == "state"
        assert isinstance(payload["event_id"], int)

    async def test_the_payload_carries_identifiers_only(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, postgres_url: str
    ) -> None:
        """A NOTIFY payload is capped at 8 kB: putting the content in it would be a trap that
        would spring the day an error message gets a little long."""
        job = _submit(declared)

        with psycopg.connect(postgres_url, autocommit=True) as listener:
            listener.execute(f"LISTEN {NOTIFY_CHANNEL}")
            async with await psycopg.AsyncConnection.connect(postgres_url, autocommit=True) as writer:
                await queue.record_event(writer, job, "progress", {"done_tasks": 40, "total_tasks": 200})
            received = list(listener.notifies(timeout=3, stop_after=1))

        assert set(json.loads(received[0].payload)) == {"job_id", "event_id", "type"}


class TestConcurrency:
    """Several chunks in flight, without ever holding more than allowed."""

    @staticmethod
    async def _run_until_settled(
        pool, registry: Registry, declared: psycopg.Connection, job: str, concurrency: int, threads=None
    ):
        """Run the real loop until the job settles, recording the occupancy.

        The worker is stopped as the real one is — its stop event, which SIGTERM sets — and not
        by cancelling it. On Python 3.11, psycopg_pool waits for a free connection through
        `asyncio.wait_for`, which can swallow a cancellation that arrives as the connection is
        handed over (CPython bpo-42130, fixed in 3.12): the loop then never ended, and the suite
        hung in CI until GitHub killed the job. The wait is bounded, so that a worker that does
        not stop fails the test instead.
        """
        stop = asyncio.Event()
        worker = asyncio.create_task(
            runner.work(pool, registry, "worker-test", concurrency, idle_poll_s=0.05, threads=threads, stop=stop)
        )
        peak = 0
        try:
            for _ in range(400):
                running = declared.execute(
                    f"SELECT count(*) FROM {SCHEMA_NAME}.job_chunks WHERE state = 'running'"
                ).fetchone()
                peak = max(peak, running[0] if running else 0)
                if _state(declared, job)[0] in ("done", "error", "cancelled"):
                    break
                await asyncio.sleep(0.02)
        finally:
            stop.set()
            stopped, _ = await asyncio.wait({worker}, timeout=runner.SHUTDOWN_GRACE_S + STOP_MARGIN_S)
            assert stopped, "the worker did not stop when asked"
            await worker
        return peak

    async def test_runs_several_chunks_at_once(
        self, declared: psycopg.Connection, postgres_url: str, registry: Registry
    ) -> None:
        """The ceiling is reached, and never exceeded.

        Each chunk sleeps a tenth of a second: enough for the probe to see the chunks overlap,
        if the loop really overlaps them.
        """
        job = _submit(declared, params={"task_count": 200, "chunk_size": 20, "seconds_per_task": 0.005})

        async with AsyncConnectionPool(postgres_url, min_size=1, max_size=5, kwargs={"autocommit": True}) as pool:
            peak = await self._run_until_settled(pool, registry, declared, job, concurrency=4)

        assert _state(declared, job) == ("done", 200, 200)
        assert 2 <= peak <= 4, f"peak occupancy observed: {peak}"

    async def test_a_single_slot_runs_one_chunk_at_a_time(
        self, declared: psycopg.Connection, postgres_url: str, registry: Registry
    ) -> None:
        job = _submit(declared, params={"task_count": 100, "chunk_size": 20, "seconds_per_task": 0.005})

        async with AsyncConnectionPool(postgres_url, min_size=1, max_size=2, kwargs={"autocommit": True}) as pool:
            peak = await self._run_until_settled(pool, registry, declared, job, concurrency=1)

        assert _state(declared, job) == ("done", 100, 100)
        assert peak == 1

    async def test_no_task_is_counted_twice_under_concurrency(
        self, declared: psycopg.Connection, postgres_url: str, registry: Registry
    ) -> None:
        """The progress of concurrent chunks adds up without stepping on each other."""
        job = _submit(declared, params={"task_count": 500, "chunk_size": 10, "seconds_per_task": 0.0})

        async with AsyncConnectionPool(postgres_url, min_size=1, max_size=9, kwargs={"autocommit": True}) as pool:
            await self._run_until_settled(pool, registry, declared, job, concurrency=8)

        assert _state(declared, job) == ("done", 500, 500)
        events = declared.execute(
            f"SELECT payload FROM {SCHEMA_NAME}.job_events WHERE job_id = %s AND type = 'progress'", (job,)
        ).fetchall()
        assert len(events) == 50
        assert max(event[0]["done_tasks"] for event in events) == 500
        # The states, read in identifier order, are in logical order even when eight chunks
        # finish together: `running` is written under the job's lock, before any `done`.
        states = declared.execute(
            f"SELECT payload->>'state' FROM {SCHEMA_NAME}.job_events WHERE job_id = %s AND type = 'state' ORDER BY id",
            (job,),
        ).fetchall()
        assert [row[0] for row in states] == ["pending", "running", "done"]


async def _drain(adb: psycopg.AsyncConnection, registry: Registry) -> None:
    while await runner.run_batch(adb, registry, "worker-test", 8):
        pass


class TestTransientFailures:
    """A transient failure is not a failure of the job."""

    async def test_the_chunk_is_retried_later_instead_of_failing_the_job(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared, params={**FAST, "transient_at_chunk": 3})
        await runner.plan_one(adb, registry)

        await _drain(adb, registry)

        assert _state(declared, job)[0] == "running", "the job waits for its replayed chunk, it has not failed"
        row = declared.execute(
            f"SELECT state, attempts, error->>'reason' FROM {SCHEMA_NAME}.job_chunks WHERE seq = 3"
        ).fetchone()
        assert row == ("pending", 1, "transient failure")

    async def test_the_job_completes_once_the_failure_has_passed(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared, params={**FAST, "transient_at_chunk": 3})
        await runner.plan_one(adb, registry)
        await _drain(adb, registry)

        # The failure has passed: the same job, without the failure, and the delay elapsed.
        declared.execute(f"UPDATE {SCHEMA_NAME}.jobs SET params = params - 'transient_at_chunk' WHERE id = %s", (job,))
        declared.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET available_at = now()")
        await _drain(adb, registry)

        assert _state(declared, job) == ("done", 200, 200)

    async def test_a_failure_that_never_passes_ends_in_error(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared, params={**FAST, "transient_at_chunk": 3})
        await runner.plan_one(adb, registry)

        for _ in range(queue.MAX_ATTEMPTS):
            await _drain(adb, registry)
            declared.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET available_at = now()")

        assert _state(declared, job)[0] == "error"
        row = declared.execute(f"SELECT state, attempts FROM {SCHEMA_NAME}.job_chunks WHERE seq = 3").fetchone()
        assert row == ("error", queue.MAX_ATTEMPTS)


class TestAWriteWaitsForASave:
    """A person's save holds the dataset a moment: a chunk's write waits for it, its result kept."""

    @pytest.fixture(autouse=True)
    def short_waits(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner, "CHUNK_DATASET_BUSY_WAIT_S", 0.2)
        monkeypatch.setattr(runner, "CHUNK_DATASET_BUSY_RETRY_S", 0.01)

    def test_a_write_refused_for_a_save_is_tried_again(self) -> None:
        tries: list[int] = []

        def write() -> None:
            tries.append(len(tries))
            if len(tries) < 3:
                raise DatasetBusyError("a person is saving")

        runner._write_past_saves(write)

        assert len(tries) == 3

    def test_a_dataset_busy_for_long_hands_the_chunk_back(self) -> None:
        def write() -> None:
            raise DatasetBusyError("an import holds the dataset")

        with pytest.raises(TransientError, match="an import holds the dataset"):
            runner._write_past_saves(write)

    def test_a_dataset_replaced_is_not_waited_for(self) -> None:
        tries: list[int] = []

        def write() -> None:
            tries.append(len(tries))
            raise DatasetReplacedError("recreated underneath")

        with pytest.raises(DatasetReplacedError):
            runner._write_past_saves(write)
        assert len(tries) == 1


class TestOutcome:
    """A job says what it produced, not only what it attempted."""

    async def test_the_final_event_carries_the_outcome(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        job = _submit(declared, params={**FAST, "skip_per_chunk": 3, "quarantine_per_chunk": 1})
        await runner.plan_one(adb, registry)

        await _drain(adb, registry)

        assert _state(declared, job) == ("done", 200, 200)
        final = declared.execute(
            f"SELECT payload FROM {SCHEMA_NAME}.job_events WHERE job_id = %s AND type = 'state' "
            "ORDER BY id DESC LIMIT 1",
            (job,),
        ).fetchone()
        assert final is not None
        assert final[0] == {"state": "done", "produced": 160, "skipped": 30, "quarantined": 10}

    async def test_quarantined_items_can_be_read_back(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """A quarantine that cannot be read back is useless."""
        job = _submit(declared, params={**FAST, "quarantine_per_chunk": 1})
        await runner.plan_one(adb, registry)

        await _drain(adb, registry)

        items = declared.execute(
            f"SELECT item_id, reason FROM {SCHEMA_NAME}.job_items WHERE job_id = %s ORDER BY item_id", (job,)
        ).fetchall()
        assert len(items) == 10
        assert items[0] == ("task-0", "failure requested")

    async def test_an_outcome_that_does_not_add_up_fails_the_chunk(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        """A wrong outcome would distort everything displayed about the job: it is a fault of the kind."""

        class Miscounting(FakeKind):
            def outcome(self, result, payload, task_count):  # noqa: ANN001, ANN202, D102
                return Outcome(produced=task_count - 1)

        registry = Registry()
        registry.register(Miscounting())
        job = _submit(declared)
        await runner.plan_one(adb, registry)

        await _drain(adb, registry)

        assert _state(declared, job)[0] == "error"
        row = declared.execute(f"SELECT error->>'reason' FROM {SCHEMA_NAME}.job_chunks LIMIT 1").fetchone()
        assert row is not None and "outcome" in row[0]


class TestChunkTimeLimit:
    async def test_a_chunk_over_its_time_limit_is_sent_back(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection, registry: Registry
    ) -> None:
        """The worker is alive, docker's probe sees nothing: only this ceiling hands the chunk back."""
        job = _submit(declared, params={"task_count": 20, "chunk_size": 20, "seconds_per_task": 0.05})
        await runner.plan_one(adb, registry)
        chunk = (await queue.claim(adb, "worker-test", 1))[0]

        await runner.run_chunk(adb, registry, chunk, timeout_s=0.1)

        row = declared.execute(f"SELECT state, error->>'reason' FROM {SCHEMA_NAME}.job_chunks").fetchone()
        assert row == ("pending", "time limit exceeded")
        assert _state(declared, job)[0] == "pending"


class TestLeaseKeptWhileRunning:
    async def test_a_long_chunk_keeps_its_lease(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Without refreshing, a chunk longer than its lease would be taken over in mid-flight."""
        monkeypatch.setattr(queue, "LEASE_REFRESH_INTERVAL", timedelta(milliseconds=50))
        _submit(declared, params={"task_count": 20, "chunk_size": 20, "seconds_per_task": 0.02})
        await runner.plan_one(adb, registry)
        chunk = (await queue.claim(adb, "worker-test", 1))[0]
        # A lease about to expire, which would run out well before the end of the chunk if it
        # were not extended.
        declared.execute(f"UPDATE {SCHEMA_NAME}.job_chunks SET lease_until = now() + interval '200 milliseconds'")

        running = asyncio.create_task(runner.run_chunk(adb, registry, chunk))
        await asyncio.sleep(0.25)
        lease = declared.execute(
            f"SELECT extract(epoch FROM lease_until - now()) FROM {SCHEMA_NAME}.job_chunks WHERE state = 'running'"
        ).fetchone()
        await running

        assert lease is not None and float(lease[0]) > 60, "the lease was extended during execution"
        row = declared.execute(f"SELECT state FROM {SCHEMA_NAME}.job_chunks").fetchone()
        assert row == ("done",)


class TestLeaseRefreshOutage:
    """A failed lease refresh classed a successful chunk as fatal."""

    async def test_a_chunk_whose_work_succeeded_is_done_despite_a_failed_refresh(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        registry: Registry,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(queue, "LEASE_REFRESH_INTERVAL", timedelta(milliseconds=30))
        job = _submit(declared, params={"task_count": 20, "chunk_size": 20, "seconds_per_task": 0.01})
        await runner.plan_one(adb, registry)
        chunk = (await queue.claim(adb, "worker-test", 1))[0]
        real_refresh = queue.refresh_lease
        outages = {"left": 2}

        async def flaky_refresh(conn: psycopg.AsyncConnection, c: queue.Chunk) -> bool:
            if outages["left"] > 0:
                outages["left"] -= 1
                raise psycopg.OperationalError("terminating connection due to administrator command")
            return await real_refresh(conn, c)

        monkeypatch.setattr(queue, "refresh_lease", flaky_refresh)

        await runner.run_chunk(adb, registry, chunk)

        assert outages["left"] == 0, "the simulated outages did take place"
        assert _state(declared, job) == ("done", 20, 20)


class TestChunkFacingAnOutage:
    async def test_an_unreachable_database_is_a_warning_not_a_traceback(
        self, registry: Registry, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Seen on the stack: every chunk in flight during an outage wrote a full traceback."""

        class _DeadPool:
            def connection(self):  # noqa: ANN202
                raise psycopg_pool.PoolTimeout("couldn't get a connection after 5.00 sec")

        chunk = queue.Chunk(id=1, job_id="j", seq=0, payload={}, task_count=1, attempts=1)
        with caplog.at_level(logging.WARNING, logger="pixano-worker"):
            await runner._run_pooled(_DeadPool(), registry, chunk, None, None, None, WorkerThreads.for_concurrency(1))

        [record] = caplog.records
        assert record.levelno == logging.WARNING
        assert record.exc_info is None


class TestPlanningRefusedByTheSchema:
    """A chunk with no task killed the worker and left the job under lease."""

    async def test_a_kind_planning_an_empty_chunk_fails_its_job_not_the_worker(
        self, declared: psycopg.Connection, adb: psycopg.AsyncConnection
    ) -> None:
        class EmptyChunks(FakeKind):
            def plan(self, reader, params):  # noqa: ANN001, ANN202, D102
                yield Chunk(payload={"first_task": 0, "task_count": 0}, task_count=0)

        registry = Registry()
        registry.register(EmptyChunks())
        job = _submit(declared)

        await runner.plan_one(adb, registry)

        state, _, _ = _state(declared, job)
        assert state == "error"
        row = declared.execute(
            f"SELECT error->>'reason', planning_until FROM {SCHEMA_NAME}.jobs WHERE id = %s", (job,)
        ).fetchone()
        assert row is not None and "refused" in row[0] and row[1] is None

    async def test_an_unexpected_error_in_the_loop_does_not_kill_the_worker(
        self,
        declared: psycopg.Connection,
        postgres_url: str,
        registry: Registry,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        job = _submit(declared, params={"task_count": 40, "chunk_size": 10, "seconds_per_task": 0.0})
        real_plan_one = runner.plan_one
        failures = {"left": 2}

        async def buggy_plan_one(*args: object, **kwargs: object) -> str | None:
            if failures["left"] > 0:
                failures["left"] -= 1
                raise RuntimeError("a bug nobody had foreseen")
            return await real_plan_one(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(runner, "plan_one", buggy_plan_one)
        monkeypatch.setattr(runner, "OUTAGE_BACKOFF_S", (0.01,))

        async with AsyncConnectionPool(postgres_url, min_size=1, max_size=3, kwargs={"autocommit": True}) as pool:
            await TestConcurrency._run_until_settled(pool, registry, declared, job, concurrency=2)

        assert failures["left"] == 0
        assert _state(declared, job) == ("done", 40, 40)

    async def test_a_failure_that_never_passes_stops_the_worker_in_error(
        self,
        declared: psycopg.Connection,
        postgres_url: str,
        registry: Registry,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Surviving a fault, yes; looping on it endlessly, no.

        Past the limit, the loop stops by itself and says so through an exception, so that the
        process exits in error and the restart policy launches a fresh one.
        """
        _submit(declared, params={"task_count": 10, "chunk_size": 10, "seconds_per_task": 0.0})
        turns = {"count": 0}

        async def always_buggy_plan_one(*args: object, **kwargs: object) -> str | None:
            turns["count"] += 1
            raise RuntimeError("a bug that does not pass")

        monkeypatch.setattr(runner, "plan_one", always_buggy_plan_one)
        monkeypatch.setattr(runner, "UNEXPECTED_ERROR_PAUSE_S", 0.001)
        monkeypatch.setattr(runner, "UNEXPECTED_ERROR_LIMIT", 5)

        async with AsyncConnectionPool(postgres_url, min_size=1, max_size=3, kwargs={"autocommit": True}) as pool:
            with pytest.raises(runner.PersistentFailure):
                await asyncio.wait_for(
                    runner.work(pool, registry, "worker-test", concurrency=2, idle_poll_s=0.01), timeout=5
                )

        assert turns["count"] == 5


class TestSaturation:
    """Stuck threads immobilised the worker, still "healthy".

    The pool is renewed in place rather than the process exited: the automatic restart
    is bounded, and a worker that relied on it ended up stopped for good.
    """

    async def test_a_saturated_pool_is_renewed_and_the_worker_goes_on(
        self, declared: psycopg.Connection, postgres_url: str, registry: Registry
    ) -> None:
        threads = WorkerThreads(workers=2, stuck_limit=1)
        release = threading.Event()
        with pytest.raises(TimeoutError):
            await threads.run(release.wait, timeout_s=0.01)
        assert threads.saturated
        job = _submit(declared, params={"task_count": 20, "chunk_size": 10, "seconds_per_task": 0.0})

        try:
            async with AsyncConnectionPool(postgres_url, min_size=1, max_size=2, kwargs={"autocommit": True}) as pool:
                await TestConcurrency._run_until_settled(pool, registry, declared, job, concurrency=1, threads=threads)
        finally:
            release.set()

        assert _state(declared, job) == ("done", 20, 20), "the worker kept working after the renewal"
        assert not threads.saturated


class TestDatabaseOutage:
    """Seen on the real stack: a `docker compose restart postgres` killed the worker for good."""

    async def test_the_loop_waits_for_the_database_instead_of_dying(
        self,
        declared: psycopg.Connection,
        postgres_url: str,
        registry: Registry,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        job = _submit(declared, params={"task_count": 40, "chunk_size": 10, "seconds_per_task": 0.0})
        real_plan_one = runner.plan_one
        outages = {"left": 3}

        async def flaky_plan_one(*args: object, **kwargs: object) -> str | None:
            if outages["left"] > 0:
                outages["left"] -= 1
                raise psycopg.errors.AdminShutdown("terminating connection due to administrator command")
            return await real_plan_one(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(runner, "plan_one", flaky_plan_one)
        monkeypatch.setattr(runner, "OUTAGE_BACKOFF_S", (0.01,))

        async with AsyncConnectionPool(postgres_url, min_size=1, max_size=3, kwargs={"autocommit": True}) as pool:
            await TestConcurrency._run_until_settled(pool, registry, declared, job, concurrency=2)

        assert outages["left"] == 0, "the simulated outages did take place"
        assert _state(declared, job) == ("done", 40, 40)


class TestGracefulShutdown:
    """`docker compose stop` cut the running chunks without handing them back."""

    async def test_an_idle_worker_stops_at_once(
        self, declared: psycopg.Connection, postgres_url: str, registry: Registry
    ) -> None:
        """No waiting for the current pause: docker must not wait for nothing."""
        stop = asyncio.Event()
        async with AsyncConnectionPool(postgres_url, min_size=1, max_size=2, kwargs={"autocommit": True}) as pool:
            worker = asyncio.create_task(runner.work(pool, registry, "worker-test", 1, idle_poll_s=60, stop=stop))
            await asyncio.sleep(0.2)

            stop.set()

            await asyncio.wait_for(worker, timeout=2)

    async def test_chunks_in_flight_finish_and_nothing_new_is_claimed(
        self, declared: psycopg.Connection, postgres_url: str, registry: Registry
    ) -> None:
        job = _submit(declared, params={"task_count": 200, "chunk_size": 20, "seconds_per_task": 0.01})
        stop = asyncio.Event()
        async with AsyncConnectionPool(postgres_url, min_size=1, max_size=3, kwargs={"autocommit": True}) as pool:
            worker = asyncio.create_task(runner.work(pool, registry, "worker-test", 2, idle_poll_s=0.05, stop=stop))
            for _ in range(200):
                if _state(declared, job)[1] >= 40:
                    break
                await asyncio.sleep(0.02)

            stop.set()
            await asyncio.wait_for(worker, timeout=5)

        states = dict(
            declared.execute(f"SELECT state, count(*) FROM {SCHEMA_NAME}.job_chunks GROUP BY state").fetchall()
        )
        assert "running" not in states, "the in-flight chunks finished before the stop"
        assert states.get("pending", 0) > 0, "nothing new was claimed after the stop request"

    async def test_chunks_that_outlast_the_grace_are_left_to_be_handed_back(
        self,
        declared: psycopg.Connection,
        adb: psycopg.AsyncConnection,
        postgres_url: str,
        registry: Registry,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(runner, "SHUTDOWN_GRACE_S", 0.05)
        _submit(declared, params={"task_count": 20, "chunk_size": 20, "seconds_per_task": 0.1})
        stop = asyncio.Event()
        async with AsyncConnectionPool(postgres_url, min_size=1, max_size=2, kwargs={"autocommit": True}) as pool:
            worker = asyncio.create_task(runner.work(pool, registry, "worker-test", 1, idle_poll_s=0.05, stop=stop))
            for _ in range(100):
                running = declared.execute(
                    f"SELECT count(*) FROM {SCHEMA_NAME}.job_chunks WHERE state = 'running'"
                ).fetchone()
                if running and running[0]:
                    break
                await asyncio.sleep(0.02)

            stop.set()
            await asyncio.wait_for(worker, timeout=2)

        recovery = await queue.release_own(adb, "worker-test")

        assert recovery.requeued == 1
