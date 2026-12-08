# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The contracts that make up a job kind, and its optional hooks.

A job kind is a plugin: it brings its parameters, knows how to split its work, knows how to
process a batch and knows how to write what it produced. The engine — claiming, lease,
resumption, progress, cancellation — knows nothing about its content.

The three contracts every kind fulfils:

- **`Params`**, a pydantic model. Its JSON schema is published in the database so that the
  application refuses invalid parameters at submission, rather than queueing a job that would
  fail at execution.
- **`plan(reader, params)`**, which splits the work into chunks. It runs in the worker, not in
  the application: splitting by video or by image is the kind's own logic, and the kind's code
  runs on one side only.
- **`process(reader, payload, params)`** then **`write(writer, result, payload, params)`**,
  which process a chunk and write its result. Separated because they fail differently — an
  inference call is transient and gets replayed, a write must never be partial.

The hooks a kind overrides when the default does not fit it:

- **`prepare(writer, params)`** puts the dataset in shape once per job, after `plan` — a table
  emptied before it is refilled. Does nothing by default.
- **`finalize(reader, writer, params)`** completes the job once all its chunks are done — an
  index built over everything they wrote. A kind without one has no closing step.
- **`outcome(result, payload, task_count)`** says what each task of a chunk became: produced,
  skipped or quarantined. Every task produced by default.
- **`model_identity(params)`** names the model the job runs, for the provenance of its rows.
  None by default, for a kind that runs no model.
- **`provenance_params(params)`** chooses the parameters the provenance records: by default,
  all of them but those `params_not_in_provenance` lists — the chunk size, and what a kind adds.

Failures fall into three families, and the engine handles each differently:

- **transient** — the service is saturated, restarting, not answering. The kind raises
  `TransientError`; the engine hands the chunk back to the queue after a growing delay, and
  only gives up on it after several attempts.
- **per item** — one specific item is unreadable, the others are fine. The kind raises
  nothing: it finishes the chunk and declares the item in its outcome (`outcome`), which puts
  it in quarantine.
- **fatal** — any other exception. The chunk has failed, and the job with it.

**A job only adds.** No kind deletes an annotation or an entity, nor writes over one, whoever made
it, and none leaves out what its model found because of what the dataset holds: a person chooses
among the proposals, a job never does. `write` adds them all, through `JobWriter.add`. No kind
creates a table either, except the embeddings kind for its model's vectors: `plan` refuses a dataset
that lacks one the job writes into (`require_tables`).

**A job does not ask its model what an earlier one asked** (JOB-161): the same model, the same parameters and
the same prompt, about the same key. A kind that writes annotations or entities identifies what it asks
(`JobKind.request_id`), and skips, before it reads a medium, what an earlier job processed
(`JobReader.processed`). Its `write` ends by listing what it processed itself (`JobWriter.record_processed`).
Neither is in the dataset: the engine records what `write` listed in the history of the runs, in PostgreSQL,
when the chunk's attempt ends, and answers `JobReader.processed` from it (JOB-165). A kind never reaches it.

`write` must be **idempotent**. Results go to LanceDB while progress goes to PostgreSQL: the
two writes cannot share a transaction, so a worker that dies between the two will redo the
chunk. The writer makes the replay harmless: it derives the identifier of an annotation or an entity
from the job and its work — the key, the rank —, and adds only the rows the dataset lacks. A vector or
a statistic is written again in place, under an identifier that does not depend on the job.
"""

from abc import ABC, abstractmethod
from typing import Any, Generic, Iterable, Iterator, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from pixano.schemas.table_names import FAMILIES_OF_EVERY_DATASET

from ..reader import JobReader
from ..writer import JobWriter, ModelIdentity, derive_request_id


class JobParams(BaseModel):
    """Base of a job kind's parameters.

    `extra="forbid"` is not a detail of rigour: it is what makes pydantic emit
    `additionalProperties: false` in the published JSON schema, hence what lets the
    application refuse a misspelled parameter name. Without it, a typo passes validation and
    the parameter is silently ignored at execution.
    """

    model_config = ConfigDict(extra="forbid")


ParamsT = TypeVar("ParamsT", bound=JobParams)

#: A key a parameter's JSON schema may carry to make the submission form ask for confirmation
#: before the job starts, with this text. For a parameter that destroys something when set.
CONFIRM_MARKER = "x-pixano-confirm"

#: A key a model parameter's JSON schema carries to name the inference task it belongs to, as a
#: Pixano `InferenceTask` value (`detection`, `embedding`, `image_mask_generation`): the
#: submission form asks the application for the models served for that task, and no model name
#: is written into a kind. Not pixano-inference's capability name, which differs for some tasks.
MODEL_TASK_MARKER = "x-pixano-model-task"

#: A key the root of a kind's parameter schema carries when the generic form cannot build its
#: parameters — the statistics' definitions, which the application sends itself after an import. The
#: value names the kind's own way in; the generic form leaves the kind out.
OWN_FORM_MARKER = "x-pixano-own-form"


class Chunk(BaseModel):
    """A batch of tasks as a planner produces it.

    Attributes:
        payload: What the kind will have to process. Opaque to the engine.
        task_count: Number of tasks, for progress.
        weight: What the chunk weighs against a chunk of one inference call, which the worker's
            time limit is set for: the chunk may run that many times the limit. A chunk that
            sends several calls one after the other weighs their number.
    """

    payload: dict[str, Any]
    task_count: int
    weight: float = Field(default=1.0, gt=0)


class TransientError(Exception):
    """A failure of circumstance: the same chunk, replayed later, has every chance of passing.

    To raise when the kind has exhausted its own short retries — a call that fails one second
    and passes the next has no business going around the queue.
    """


class QuarantinedItem(BaseModel):
    """An item a job kind could not process.

    Attributes:
        item_id: The item's identifier in the dataset.
        reason: What happened, readable by the person who will open the quarantine. **In
            English**: the interface displays it as is, and it is in English.
        detail: Enough to diagnose, in any shape.
    """

    item_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    detail: dict[str, Any] | None = None


class Outcome(BaseModel):
    """The outcome of a chunk: what became of its tasks.

    Every task is in exactly one of the three categories, and the engine checks it: an outcome
    that does not add up is a defect of the kind, not a display detail.

    Attributes:
        produced: Tasks that yielded a result.
        skipped: Tasks with nothing to do — a record without an image, for a computation on
            images, or what an earlier job processed. This is not a failure, and nothing goes to
            quarantine.
        quarantined: Failed tasks, one per item.
    """

    produced: int = Field(ge=0)
    skipped: int = Field(default=0, ge=0)
    quarantined: list[QuarantinedItem] = Field(default_factory=list)

    @property
    def total(self) -> int:
        """The number of tasks this outcome covers."""
        return self.produced + self.skipped + len(self.quarantined)


class JobKind(ABC, Generic[ParamsT]):
    """A kind of processing that can run on a dataset."""

    name: str
    params_model: type[ParamsT]

    #: Parameters left out of the provenance written with each row: those that say how the
    #: engine runs the job rather than what it computes — the chunk size every kind has, a
    #: request timeout — and a selection of items, which would copy thousands of identifiers
    #: into every row it produced. A kind extends the set with its own.
    params_not_in_provenance: frozenset[str] = frozenset({"chunk_size"})

    #: The media types this kind knows how to send to the inference. A job that chooses
    #: another is refused whole at planning — see `refuse_unsupported_media`. Empty for a kind
    #: that reads no media.
    supported_media: frozenset[str] = frozenset()

    #: What this kind produces, in the provenance vocabulary of the Pixano schemas. Most kinds
    #: run a model; a kind that does not run one must say so, so that its output is not taken
    #: for a prediction.
    source_type: str = "model"

    def refuse_unsupported_media(self, chosen: Iterable[str]) -> None:
        """Refuse the whole job when the user chose a media type this kind cannot process.

        Whole, not partly: a job that silently ran on the images and skipped the point clouds
        would look finished while doing less than asked. The user either serves what the
        missing type needs, or narrows the selection — a decision the job must not take for
        them.

        Raises:
            ValueError: A chosen media type is not supported, named in the message.
        """
        unsupported = sorted(set(chosen) - self.supported_media)
        if unsupported:
            raise ValueError(
                f"the '{self.name}' job cannot process {', '.join(unsupported)}: it handles "
                f"{', '.join(sorted(self.supported_media)) or 'no media'}. Run it on those media only, "
                "or serve a model that processes the others."
            )

    def model_identity(self, params: ParamsT) -> ModelIdentity | None:
        """The model this job runs, for the provenance of every row it writes.

        None by default — a kind that runs no model. A kind that does returns at least the
        model's name; the version is whatever the inference exposes beyond the name. Called
        once per chunk, in the job's thread, so asking the server is allowed; but a provenance
        that cannot be completed must not fail the chunk — return the name alone.
        """
        return None

    def provenance_params(self, params: ParamsT) -> dict[str, Any]:
        """The parameters the provenance records: all of them but the engine's.

        Dumped in JSON mode: a parameter typed as a path, an enum or a date must not make the
        provenance fail to serialise at write time, which would fail the chunk.
        """
        dumped = params.model_dump(mode="json")
        return {key: value for key, value in dumped.items() if key not in self.params_not_in_provenance}

    def request_id(self, params: ParamsT, key: str, prompt: Any = None) -> str:
        """The identifier of what this job asks its model about a key, the same in every job that asks it.

        Args:
            params: The validated parameters. Those the provenance leaves out do not count.
            key: What it asks about: an image, or a video and an entity.
            prompt: What prompts the model about the key, beside the medium: None for nothing.
        """
        return derive_request_id(self.name, self.provenance_params(params), key, prompt)

    def prepare(self, writer: "JobWriter", params: ParamsT) -> None:
        """Put the dataset in shape before the job's chunks run.

        Called once per job, under the planning lease, **after** `plan` has produced work and
        before the chunks are recorded — never when the plan was refused or empty, never by the
        replay of a chunk nor by the relaunch of a job that already has its chunks. After, so
        that everything that can refuse the job refuses it before anything is destroyed; so
        `plan` must not rely on what `prepare` will do. Doing nothing is the
        default, and it is what most kinds do: a kind only overrides this for a reset that its
        chunks cannot each do on their own — emptying a table before filling it, for example.

        The runner calls it under its per-dataset write lock, as it does a chunk's `write`, so a
        worker's planning never collides with its own chunks. A dataset another process is
        writing (a person's save, another worker) postpones the planning instead of failing
        the job: `prepare` runs again a moment later, hence the first rule below. So does a
        write of this worker that keeps the lock beyond the runner's bounded wait for it. The
        whole planning, `plan` then `prepare`, has a time limit, past which the job fails and
        a `prepare` not started yet never starts: keep it far shorter, on the largest dataset
        the kind will meet (backend-processing §10).

        Two rules, checked by the contract suite:

        - **Idempotent.** Called twice, the dataset is in the same state as after once: a
          planner that died after `prepare` lets its lease expire, and the next one starts over.
        - **Destroys nothing unless an explicit parameter asks for it**, and never an annotation
          nor an entity, whatever the parameters: only what is computed, such as a model's vectors.
          A job launched with the default parameters must never lose what the dataset holds.

        What must happen at the end of a job is `finalize`'s, not a mirror of this one.

        Args:
            writer: Where to write through, already bound to the dataset and the job.
            params: The validated parameters.
        """

    def finalize(self, reader: "JobReader", writer: "JobWriter", params: ParamsT) -> None:
        """Complete the job, once every chunk of it is done.

        For what only makes sense over the whole result: an index trained on every vector the
        job wrote, figures summarising every row. A chunk cannot do it — it sees its own work,
        not the others' — and the last chunk to finish does not know it is the last.

        The engine runs it as a chunk of its own, the job's final chunk, which joins the queue
        when every other chunk is done: claimed by any worker, under a lease, with the chunk
        time limit, cancelled with the job, retried after a transient failure. It never runs
        when a chunk failed or the job was cancelled; a retry that brings the failed chunks
        through runs it then, and the worker's recovery pass runs it for a retried job that had
        nothing left to reopen. The job reads `done` only once it has run. A kind that does not
        override this method has no final chunk.

        It runs in a thread, under the runner's per-dataset write lock, as a chunk's `write`
        does, on the dataset reopened outside the cache: it must see what every worker wrote,
        not what this one had open. A dataset another process is writing — a person's save —
        hands it back to the queue rather than failing the job.

        Three rules:

        - **Idempotent.** A worker that dies while finalizing lets its lease expire, and the
          final chunk runs again, maybe elsewhere: run twice, the dataset ends as after once.
        - **Reads the dataset, never the chunks.** Their payloads and results are gone, and
          other workers wrote part of them: what the job produced is what the dataset holds.
        - **Deletes no row.** It may rebuild what derives from the rows — an index replaces the
          previous one — but the rows stay as the chunks left them.

        Args:
            reader: Where to read the dataset from.
            writer: Where to write through, already bound to the dataset and the job.
            params: The validated parameters.

        Raises:
            TransientError: A failure of circumstance: the final chunk is retried later.
        """

    @property
    def finalizes(self) -> bool:
        """Whether this kind has a closing step: it overrides `finalize`.

        Read at planning, to give the job a final chunk or not: a kind that does nothing at the
        end must not make its jobs wait for an empty step.
        """
        return type(self).finalize is not JobKind.finalize

    @abstractmethod
    def plan(self, reader: "JobReader", params: ParamsT) -> Iterable[Chunk]:
        """Split the job's work into chunks.

        The reader is the counterpart of the writer that `write` receives: a kind enumerates
        what it is going to process without opening a dataset itself. A kind that has nothing
        to read — its work is contained in its parameters — can simply ignore it.

        Args:
            reader: Where to read the target dataset from.
            params: The validated parameters.

        Returns:
            The chunks, in the intended execution order.
        """

    @abstractmethod
    def process(self, reader: "JobReader", payload: dict[str, Any], params: ParamsT) -> Any:
        """Process a chunk and return its result, without writing anything.

        This is where the inference calls live. A brief transient failure is replayed right
        here; a lasting failure is signalled with `TransientError`, and the engine will replay
        the chunk later. An unreadable item must not fail the chunk: it is declared in the
        outcome that `outcome` returns.

        The reader is the one from `plan`. One is needed here too: a chunk carries what
        designates the work, never the data itself — putting encoded images in a payload would
        swell the chunk table by the whole weight of the dataset.
        """

    @abstractmethod
    def write(self, writer: "JobWriter", result: Any, payload: dict[str, Any], params: ParamsT) -> None:
        """Write the result, idempotently.

        The kind does not know how to open a dataset: it receives a writer, which is the
        system's single point of writing, and reads through it only. It writes everything
        `process` found: the one thing the dataset decides is whether an entity a row names still
        exists, and the writer reads it (`JobWriter.add`). Listing what the job processed reads that
        same thing again, for the requests whose rows name an entity that was there before the job:
        a request whose rows went with it is not processed (`JobWriter.record_processed`). What is
        read here belongs to the same serialisation as the write: the runner holds its per-dataset
        write lock around the whole call. A writer role that serialises whole `write` calls across
        workers, as the runner does within one, will need no change to a single job kind
        (backend-processing §20).

        Args:
            writer: Where to write through, already bound to the dataset and the job.
            result: What `process` returned.
            payload: The processed chunk.
            params: The validated parameters.
        """

    def outcome(self, result: Any, payload: dict[str, Any], task_count: int) -> Outcome:
        """Say what became of the chunk's tasks.

        By default, all of them yielded a result. A kind that skips or quarantines items
        overrides this: it is what lets a job say what it produced, and not only what it
        attempted.

        Args:
            result: What `process` returned.
            payload: The processed chunk.
            task_count: The number of tasks in the chunk, which the outcome must cover exactly.
        """
        return Outcome(produced=task_count)

    def params_schema(self) -> dict[str, Any]:
        """The JSON schema of the parameters, published for the application."""
        return self.params_model.model_json_schema()

    def validate_params(self, raw: dict[str, Any]) -> ParamsT:
        """Re-read the parameters stored in the database."""
        return self.params_model.model_validate(raw)


def require_tables(reader: "JobReader", *tables: str) -> None:
    """Refuse a dataset that lacks a table the job writes into: no job creates one (JOB-162).

    When Pixano starts, it creates the tables every dataset holds where they are missing (DATA-54). For those,
    the refusal says to restart it.

    Args:
        reader: Where planning reads the dataset from.
        tables: The tables the job writes into.

    Raises:
        ValueError: The dataset lacks some, named in the message.
    """
    missing = [table for table in tables if table not in reader.dataset.info.tables]
    if missing:
        refusal = f"this dataset has no {' or '.join(map(repr, missing))} table"
        if {family.table_name for family in FAMILIES_OF_EVERY_DATASET}.issuperset(missing):
            refusal += ". Pixano creates the missing tables when it starts: restart it, then run the job again."
        raise ValueError(refusal)
    for table in tables:
        # One that is declared, but gone from the disk, fails here rather than at the first write.
        reader.count(table)


def media_chunks(reader: "JobReader", media: Iterable[str], chunk_size: int) -> Iterator[Chunk]:
    """Batches of media of the chosen types, one table per chunk.

    A task is a medium: the cost of a chunk is its number of inference calls, one per medium,
    so batches of media stay alike where batches of records held six images or none. A chunk
    never mixes tables, hence media types, since two types do not go to the same model.
    """
    for media_type in dict.fromkeys(media):
        for table in reader.media_tables(media_type):
            batch: list[str] = []
            for view_id in reader.ids(table):
                batch.append(view_id)
                if len(batch) == chunk_size:
                    yield Chunk(payload={"table": table, "view_ids": batch}, task_count=len(batch))
                    batch = []
            if batch:
                yield Chunk(payload={"table": table, "view_ids": batch}, task_count=len(batch))
