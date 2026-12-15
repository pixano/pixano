# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The single write point for job results.

Every write of a job kind goes through here, for three reasons.

**A job only adds** (JOB-84, JOB-85). It deletes no annotation and no entity, and writes over none,
whoever made it: a person, another model, or an earlier job of the same one. A person runs several
models, then chooses which proposals to keep, or merges them; a job never chooses for them. So the one
way to write annotations and entities is to add them (`JobWriter.add`). What is computed from a
dataset's content is no one's proposal: a vector or a statistic is computed again in place.

A job also lists what it processed (`JobWriter.record_processed`), so that a later one does not ask the same
model the same thing again (JOB-161): it would propose again what a person is already comparing. The writer
only keeps the list: the engine records it in PostgreSQL, in the history of the runs, when the chunk's attempt
ends (JOB-165).

**Idempotence.** Results go to LanceDB while progress goes to PostgreSQL — two stores, hence
two writes that cannot share a transaction. A worker that dies between the two will redo the
chunk, and a chunk whose lease has expired can be picked up by another worker. Replaying must
therefore add nothing twice. For that, the identifiers of annotations and entities are derived from
**the job and its work** (JOB-83): a chunk run again gives its rows the identifiers they had, and only
the rows the dataset lacks are added. Those of vectors and statistics do not depend on the job: computed
again, by any job, they take the place of the previous ones.

**The single writer, later.** LanceDB does not have PostgreSQL's concurrency control, and
coordinating several workers writing to the same dataset is an open question. Having every
write go through one place is what will make that coordination possible without touching a
single job kind — provided the unit coordinated is a kind's whole `write`, not each call made
here. What a kind reads within its `write` belongs to the same unit; the runner serialises that
whole call per dataset, and a writer role across workers is to do the same (backend-processing §12
and §20).
"""

import hashlib
import json
import logging
import threading
import uuid
from collections import defaultdict
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterable, Iterator, Mapping, Protocol, Sequence

from pixano.datasets.utils.errors import DatasetBusyError
from pixano.schemas import (
    DEFAULT_LABEL_FIELD,
    NOT_REVIEWED_STATUSES,
    AnnotationSourceKind,
    ReviewStatus,
    label_field_of,
    statistics_slot,
)
from pixano.schemas.table_names import canonical_table_name_for_slot
from pixano.statistics.computed import ComputedStatistic
from pixano.statistics.definitions import StatisticDefinition, StatisticLevel
from pixano.utils.python import IDS_PER_QUERY, to_sql_list

from .history import DatasetKey, Processed


logger = logging.getLogger("pixano-worker")

# The provenance vocabulary of the Pixano schemas that means "a model produced this", and the
# review status such a row arrives with. Read from the schemas, as is which stored statuses mean
# "not reviewed yet" (`NOT_REVIEWED_STATUSES`): the application reviews what the writer writes,
# and both must read a row the same way.
MODEL_SOURCE = AnnotationSourceKind.MODEL.value
PENDING_REVIEW = ReviewStatus.PENDING.value

# The canonical table of a dataset's entities.
ENTITY_TABLE = "entities"


def batched(ids: Iterable[str]) -> Iterator[list[str]]:
    """Identifiers in groups of at most `IDS_PER_QUERY`, in a stable order."""
    ordered = sorted(ids)
    for start in range(0, len(ordered), IDS_PER_QUERY):
        yield ordered[start : start + IDS_PER_QUERY]


# Length of a digest in a derived identifier. Long enough that a collision is out of reach, short
# enough to stay readable in a table.
_ID_DIGEST_LENGTH = 16

# Every write creates a version of the Lance table; a job of 50,000 images in chunks of 8
# creates 6,250 of them, and nothing reclaimed them — 101 versions measured after two jobs on
# 400 images. A fragmented table slows down every read from the explorer. So we compact at a
# regular interval, counted in writes, and we erase the versions old enough that no reader
# still holds them.
#
# Compaction runs under the dataset's write lock, in the chunk that triggers it. Measured
# (scripts/measure_compaction.py) on a classification table filled in batches of eight:
# 0.12 s median at 10,000 rows, 0.30 s at 30,000, with a maximum of 0.9 s — and it grows with
# the table. Decided for step 2 (backend-processing §19): the policy stays as it is until a
# compaction outlasts a chunk, and then moves out of the write lock; to measure at 500,000
# rows once a kind produces that volume.
COMPACT_EVERY_WRITES = 64
# One hour: longer than any read from a Pixano client holds a version — an explorer page, an
# export — so that a reader seldom sees the version it is reading disappear: one that opened a
# version already older than that — a dataset left idle, then compacted during the read — can,
# and the explorer's reads of statistics try once again (backend-processing §22.5). Shorter would
# risk failing reads in progress; longer only costs disk, until the old versions are erased.
KEEP_OLD_VERSIONS_FOR = timedelta(hours=1)

# Below this many vectors, a dataset's embeddings get no vector index: LanceDB's exact search
# answers fast enough there, and an index would only make the results approximate. A "similar
# to" runs one search per medium of the record — six on a nuScenes record —, so the line is drawn
# where six exact searches stay well inside the API's 500 ms p99 target: 25 ms each at 50,000
# vectors of 512 dimensions, 61 ms at 100,000, 162 ms at 300,000 (scripts/measure_vector_index.py,
# backend-processing §12). LanceDB's own guidance, for a single search, is twice as high.
VECTOR_INDEX_MIN_ROWS = 50_000

# The vector index the worker declares for the embeddings tables it creates. Measured on 100,000
# and 300,000 vectors of 512 dimensions (backend-processing §12): with the search's re-ranking
# (`Dataset._SEARCH_REFINE_FACTOR`), every type tried brings back 99.9% to 100% of the exact
# nearest records, in 8 to 17 ms; IVF_SQ trains in 2 to 3 s, where IVF_PQ takes 28 s and
# IVF_HNSW_SQ 35 to 89 s. A model's table created earlier keeps the type its space names — IVF_PQ,
# `Dataset`'s default — until that model is recomputed with `replace_existing_embeddings`: it trains
# slower, and finds 97% to 100% of the exact nearest records re-ranked, where IVF_SQ finds all of
# them at 50,000 vectors.
EMBEDDING_INDEX_TYPE = "IVF_SQ"

# The write count per table, per dataset. The runner serialises a dataset's writes, so the
# lock here only protects the counter itself.
_writes_since_compaction: defaultdict[tuple[str, str], int] = defaultdict(int)
_writes_guard = threading.Lock()


def columns_by_level(definitions: Iterable[StatisticDefinition]) -> dict[StatisticLevel, dict[str, str]]:
    """The columns statistics write, with the type of their values, by level."""
    columns: dict[StatisticLevel, dict[str, str]] = {}
    for definition in definitions:
        columns.setdefault(definition.level, {})[definition.name] = definition.value_type
    return columns


@dataclass(frozen=True)
class ModelIdentity:
    """The model a job ran, as the inference declares it.

    Attributes:
        name: The model's name on the inference server — what the job's parameters name.
        version: What the server gives as the model's identity beyond its name — the checkpoint
            it loaded, typically. None when the server exposes nothing of the kind.
    """

    name: str
    version: str | None = None


class DatasetReadSource(Protocol):
    """The only operations reading a job's dataset needs, to plan the job and process its chunks.

    A job kind must be able to enumerate what it is going to process without opening a dataset
    itself: the same reason as for writing — a single point, so that serialising or caching
    accesses one day remains a change to a single file.
    """

    @property
    def info(self) -> Any:
        """What the dataset holds: its tables and their schemas, and the statistics it recorded as computed."""
        ...

    def count_rows_where(self, table_name: str, where: str | None = None) -> int:
        """Count the rows of a table, without materialising it."""
        ...

    def open_latest_table(self, name: str) -> Any:
        """The LanceDB table itself as it is now, through a handle that serves no later read."""
        ...

    # The parameters mirror those of `Dataset` one to one, names included. A `**kwargs` here
    # would require a dataset to accept any keyword argument, which the real one does not: the
    # protocol no longer described the class it abstracts, and only mypy run on the whole
    # repository noticed.
    def get_data(
        self,
        table_name: str,
        ids: list[str] | None = None,
        limit: int | None = None,
        skip: int = 0,
        where: str | None = None,
        record_ids: list[str] | None = None,
    ) -> list[Any]:
        """Read rows from a table."""
        ...

    def get_view_binary(self, table_name: str, row_id: str) -> tuple[bytes, str] | None:
        """The bytes of an embedded view, and their type."""
        ...

    def record_embedding_space(self, model: str | None = None) -> dict[str, Any] | None:
        """One model's embeddings, by its space's id or its name — the default ones when None —, or None."""
        ...

    def record_embedding_spaces(self) -> list[dict[str, Any]]:
        """Every embeddings space of the dataset, one per model and checkpoint."""
        ...


class DatasetWriteTarget(Protocol):
    """The only operations writing a job needs.

    Depending on this contract rather than on `Dataset` follows the project rule — boundaries
    depend on interfaces — and lets a test provide a stand-in that behaves like LanceDB without
    having to pretend to be a complete dataset.
    """

    def write_lock(self) -> AbstractContextManager[None]:
        """Hold the dataset's own write lock over several operations, which read its latest content."""
        ...

    def add_missing_data(self, table_name: str, data: list[Any]) -> list[Any]:
        """Add the rows whose identifier a table does not hold yet, the others left as they are; those added."""
        ...

    def delete_data(self, table_name: str, ids: list[str]) -> Any:
        """Delete rows by identifier: only of computed data, never an annotation nor an entity."""
        ...

    def get_data(self, table_name: str, *, where: str) -> list[Any]:
        """Read the rows matching a filter."""
        ...

    def record_embedding_spaces(self) -> list[dict[str, Any]]:
        """Every embeddings space of the dataset, one per model and checkpoint."""
        ...

    def upsert_record_embeddings(
        self, model_id: str, checkpoint: str, rows: list[dict[str, Any]], *, index_type: str = ...
    ) -> dict[str, Any]:
        """Write a model's vectors into its space, created — with its vector index — if there is none."""
        ...

    def ensure_entity_text_field(self, name: str) -> None:
        """Give the dataset's entities a text field, empty for the entities already there."""
        ...

    def empty_model_record_embeddings(
        self, model_id: str, checkpoint: str = "", index_type: str | None = None
    ) -> dict[str, Any] | None:
        """Empty a model's embeddings, keeping its space, the other models' left as they are."""
        ...

    def ensure_statistic_columns(self, level: StatisticLevel, columns: dict[str, str]) -> str:
        """Give the statistics table of a level these columns; the table's name."""
        ...

    def write_statistic_values(
        self, level: StatisticLevel, rows: list[dict[str, Any]], columns: dict[str, str]
    ) -> list[str]:
        """Write the values of these columns, the other statistics of each row kept; the rows written."""
        ...

    def record_computed_statistics(self, computed: list[ComputedStatistic]) -> None:
        """Keep what a job computed, each statistic replacing the one of the same level and name."""
        ...

    def open_table(self, name: str) -> Any:
        """The LanceDB table itself, to read which columns it holds."""
        ...

    def table_to_maintain(self, name: str) -> AbstractContextManager[Any]:
        """The same as it is now, to compact it or to index it without the dataset's write lock."""
        ...

    @property
    def info(self) -> Any:
        """The dataset's metadata, including the table schemas."""
        ...


def _digest(*parts: str) -> str:
    """A digest of these parts, for an identifier derived from them."""
    return hashlib.blake2b("\x00".join(parts).encode(), digest_size=16).hexdigest()[:_ID_DIGEST_LENGTH]


def derive_id(kind: str, key: str) -> str:
    """The identifier of what a kind computes about a key, whichever job computes it: an embedding's.

    It comes from the work alone, so that computing a medium's vector again replaces it in its model's
    table (`JobWriter.write_media_embeddings`). The dataset holds vectors under these identifiers: one
    derived otherwise would be added beside the vector it replaces.

    Args:
        kind: The job kind.
        key: What the output is about: a medium.

    Returns:
        A deterministic identifier.
    """
    return f"{_digest(kind, '', key)}-0"


def derive_row_id(job_id: str, key: str, rank: int | str) -> str:
    """The identifier of a row a job adds: an annotation, or an entity.

    The job is part of it: the same chunk run again gives its rows the same identifiers, so it adds
    none twice, while another job's rows, even of the same kind and model, are others, added beside.

    Args:
        job_id: The job.
        key: What the row is about: an image, or a video and an entity.
        rank: What tells the row from the others of its key: a number, or the identifier of the row it comes
            from, digested since it may hold any character and be of any length.

    Returns:
        A deterministic identifier.
    """
    return f"{_digest(job_id, key)}-{_digest(rank) if isinstance(rank, str) else rank}"


def derive_request_id(kind: str, params: dict[str, Any], key: str, prompt: Any = None) -> str:
    """The identifier of what a kind asks its model about a key, whichever job asks it (JOB-161, JOB-163).

    The history of the runs keeps what each job processed under these: derived otherwise, every request would
    be one no earlier job processed, and every job would ask its model everything once more.

    Args:
        kind: The job kind.
        params: The parameters its provenance records, the model's name among them (JOB-152).
        key: What it asks about: an image, or a video and an entity.
        prompt: What prompts the model about the key, beside the medium: None for nothing.

    Returns:
        A deterministic identifier.
    """
    return _digest(kind, json.dumps(params, sort_keys=True), key, json.dumps(prompt))


def is_reviewed(row: Any) -> bool:
    """Whether a person accepted this row.

    Read as the application reads it (`pixano.schemas.NOT_REVIEWED_STATUSES`): a model's row
    without a status, re-imported from JSONL, was never reviewed.
    """
    return getattr(row, "review_status", "") not in NOT_REVIEWED_STATUSES


def is_a_persons_work(row: Any) -> bool:
    """Whether this row is a person's work: a row no model produced, or a model's row a person accepted.

    What a kind starts from when it is not told what to: a track follows an object a person annotated,
    not one a model proposed. A row with no source at all is no model's. A model's row nobody reviewed
    is not a person's work, whoever started the model — a mask of the legacy smart tracking included:
    it reads as pending everywhere (`is_reviewed`).
    """
    return getattr(row, "source_type", "") != MODEL_SOURCE or is_reviewed(row)


class JobWriter:
    """Writes a job's outputs into a dataset, in a replayable way.

    Attributes:
        dataset: The target dataset.
        kind: The job kind that writes, kept as provenance, and which the identifiers of its vectors
            derive from.
        job_id: The job, kept as provenance, and which the identifiers of the rows it adds derive from.
    """

    def __init__(
        self,
        open_dataset: Callable[[], DatasetWriteTarget],
        kind: str,
        job_id: str,
        source_type: str = "model",
        dataset_id: str | None = None,
        *,
        params: dict[str, Any] | None = None,
        model: ModelIdentity | None = None,
    ) -> None:
        """Bind a writer to a job and to its dataset.

        The dataset is opened on first use, not at construction: a job kind that writes nothing
        must not require a dataset to exist, and the runner builds a writer for every chunk
        without knowing whether that chunk will use it.

        Args:
            open_dataset: Opens the dataset — from a cache, generally.
            kind: The job kind that writes.
            job_id: The job.
            source_type: What the kind declares it produces.
            dataset_id: The dataset's identifier, key of the write count that decides
                compactions. Without it, the writer counts for itself alone.
            params: The job's validated parameters, as the provenance records them — those that
                say what was computed, not how the engine ran it.
            model: The model the job ran, when the kind runs one.
        """
        self._open_dataset = open_dataset
        self._dataset_id = dataset_id
        # What counts this writer's writes: its dataset's, shared with every writer of the dataset,
        # or a key of its own — not its address, which a freed writer's may have been.
        self._count_key = dataset_id or f"writer-{uuid.uuid4().hex}"
        self._dataset: DatasetWriteTarget | None = None
        self.kind = kind
        self.job_id = job_id
        self.source_type = source_type
        self.params = params
        self.model = model
        # What the job's kind listed as processed, and the dataset it was listed in (`listed`).
        self._listed: dict[str, tuple[str, str]] = {}
        self._listed_in: DatasetKey | None = None
        # The entity the rows answering a request name, as the kind gave it when it listed (`record_processed`).
        self._named: dict[str, str] = {}
        # The entities found deleted since the job read them, by `add`, which left out the rows naming them, or by a
        # listing (JOB-85): a request whose rows name one, as the kind gave it, is not listed (`record_processed`).
        self._deleted_entities: set[str] = set()

    @property
    def dataset(self) -> DatasetWriteTarget:
        """The target dataset, opened on demand."""
        if self._dataset is None:
            self._dataset = self._open_dataset()
        return self._dataset

    def provenance(self) -> dict[str, str]:
        """What it takes to trace an output back to the processing that produced it.

        The annotation schemas carry `source_type`, `source_name` and `source_metadata`;
        filling them here rather than in every job kind guarantees that no job output lands in
        a dataset without knowing where it came from. The `source_type` vocabulary is that of
        the schemas — `model`, `human`, `ground_truth`, `other` — and it is the job kind that
        declares which one describes it.

        `source_metadata` is self-contained: the job identifier is an opaque run label, since
        jobs are cleaned by truncation, and the kind, the model, its version and the
        parameters are what a reviewer needs to know how a row was produced without any
        table to look it up in.
        """
        metadata: dict[str, Any] = {"job_id": self.job_id, "kind": self.kind}
        if self.model is not None:
            metadata["model"] = self.model.name
            if self.model.version is not None:
                metadata["model_version"] = self.model.version
        if self.params is not None:
            metadata["params"] = self.params
        provenance = {
            "source_type": self.source_type,
            "source_name": self.kind,
            "source_metadata": json.dumps(metadata, sort_keys=True),
        }
        if self.source_type == MODEL_SOURCE:
            # A model's output arrives to be reviewed; a human's has nothing to review, and a
            # demonstration kind's is neither.
            provenance["review_status"] = PENDING_REVIEW
        return provenance

    def add(
        self,
        table_name: str,
        key: str,
        rows: Sequence[Any],
        entities: Sequence[Any] | None = None,
        ranks: Sequence[int | str] | None = None,
    ) -> list[str]:
        """Add what the job found about a key to a table, beside what the table holds already.

        The one way a kind writes annotations and entities: a job only adds. Nothing the dataset holds
        keeps a row out, whoever made it, and no row is updated or deleted. A row's identifier derives
        from the job, the key and the row's rank (`derive_row_id`), and only the rows the table does not
        hold yet are added: a chunk run again adds nothing twice, and leaves as it is a row a person
        reviewed in between.

        An annotation can come with its entity — a detected box and the object it names. The entity
        shares its annotation's identifier, in the entities table, and is written first, since the
        annotation names it. An annotation that is there already keeps its entity from being added
        again: a person may have given it to another object since, and deleted this one.

        One row is left out: one that would name an entity deleted since the job read it. The entities
        are read and the rows written under one hold of the dataset's own write lock, so that a deletion
        another process saved is seen. The writer keeps the entities it found deleted: a request whose
        rows name one, as the kind gives it to `record_processed`, is not listed as processed.

        Without entities, a row the table holds already, an earlier attempt's, names the entity it named
        then, which may not be the one given: a person may have given the box that prompted a mask another
        object in between. The row given gets the entity the table's row names, and that is the entity
        whose existence the writer reads. A kind that lists a request by the entity its rows name
        (`record_processed`) reads it from them once `add` returned.

        Args:
            table_name: The target table.
            key: What these rows are about: an image, or a video and an entity.
            rows: Every row of the key for this table. Their `id` is overwritten, and so is the `entity_id`
                of a row the table holds already, without entities (above).
            entities: One entity per row, when the rows are annotations of new objects. Their `id` is
                overwritten, and each row's `entity_id` set to it.
            ranks: Each row's rank, the same when the chunk runs again: the frame, for a track's rows, or the
                identifier of the box that prompted it, for a segmentation's masks. By default a row's place
                among `rows`, which must then come in an order a replay gives again.

        Returns:
            The identifiers of the rows added: none when an earlier attempt added them all.

        Raises:
            ValueError: There is not one entity per row.
        """
        if entities is not None and len(entities) != len(rows):
            raise ValueError(f"{len(entities)} entities for {len(rows)} rows")
        if not rows:
            return []
        for rank, row in zip(range(len(rows)) if ranks is None else ranks, rows, strict=True):
            row.id = derive_row_id(self.job_id, key, rank)
        added_entities: list[Any] = []
        with self.dataset.write_lock():
            if entities is None:
                rows = self._naming_no_deleted_entity(table_name, rows)
            else:
                for entity, row in zip(entities, rows, strict=True):
                    entity.id = row.entity_id = row.id
                already = self._held(table_name, {row.id for row in rows})
                added_entities = self.dataset.add_missing_data(
                    ENTITY_TABLE, [entity for entity in entities if entity.id not in already]
                )
            added = self.dataset.add_missing_data(table_name, list(rows))
        # Once the lock is released: held over a compaction, it would refuse a person's save.
        if added_entities:
            self._count_write(ENTITY_TABLE)
        if added:
            self._count_write(table_name)
        return [row.id for row in added]

    def _naming_no_deleted_entity(self, table_name: str, rows: Sequence[Any]) -> list[Any]:
        """These rows, but those that name an entity the dataset no longer holds: the writer keeps that entity.

        A row the table holds already gets the entity the table's row names, which is checked in its place
        (`add`).
        """
        # Not every row names one: a classification may be of its record alone.
        naming = [row for row in rows if getattr(row, "entity_id", "")]
        held = {stored.id: stored.entity_id for stored in self._held_rows(table_name, {row.id for row in naming})}
        for row in naming:
            row.entity_id = held.get(row.id, row.entity_id)
        named = {row.entity_id for row in naming if row.entity_id}
        gone = named - self._held(ENTITY_TABLE, named)
        if gone:
            logger.info("job %s: nothing written on %d object(s) deleted meanwhile", self.job_id, len(gone))
            self._deleted_entities |= gone
        return [row for row in rows if getattr(row, "entity_id", "") not in gone]

    def _held(self, table_name: str, ids: set[str]) -> set[str]:
        """Those of these identifiers a table holds."""
        return {row.id for row in self._held_rows(table_name, ids)}

    def _held_rows(self, table_name: str, ids: set[str]) -> list[Any]:
        """The rows a table holds under these identifiers."""
        return [row for batch in batched(ids) for row in self.read(table_name, f"id IN {to_sql_list(batch)}")]

    def record_processed(
        self, requests: Mapping[str, tuple[str, str]], entities: Mapping[str, str] | None = None
    ) -> None:
        """List what the job processed, so that a later one does not ask its model the same again (JOB-161).

        A kind's `write` ends with it, once its rows are written: a request listed before them would be skipped by
        every later job, though the dataset might hold no answer to it. The writer keeps the list, and the engine
        records it in the history of the runs when the chunk's attempt ends, in the transaction that finishes the
        chunk, fails it or hands it back (`listed`, JOB-165). A request listed again — a write replayed after a
        person's save — is listed once.

        A request whose rows name an entity found deleted since the job read it is left out, and an earlier listing
        of it is withdrawn: the dataset holds no answer to it, and a later job asks it again (JOB-85). Only a request
        given in `entities` can be left out. `add` reads whether those entities still exist as it writes rows naming
        them, and listing reads it again, both under the dataset's own write lock. In the `finally` of a kind's
        `write`, another process may hold that lock, which never waits: a person's save, which may have refused the
        rows of a later key. The listing then reads nothing, and goes by the entities found deleted before: refused,
        it would hand the chunk back with none of the keys written before listed, or turn a failure of the write into
        a busy dataset. A write the save refused is replayed once the save is over, and lists and reads again. A
        deletion after the last read is not seen, whoever made it, and the request stays listed: one before the rows
        were written is always seen, one once the write ended never, and one in between only if the entity is read
        again, as the listing does when it gets the lock.

        Args:
            requests: For each request processed, by its digest (`JobKind.request_id`), the record it is about
                and the key it was asked about. A key quarantined is not one: it got no answer, so it runs again.
            entities: The entity the rows answering a request name, for the requests whose rows name one that
                was there before the job: the object a segmentation's mask names. It is read from the mask once
                `add` returned, since a mask an earlier attempt of the chunk wrote names the object its box named
                then (`add`).
        """
        if not requests:
            return
        self._named.update(entities or {})
        listed = {**self._listed, **requests}
        self._find_deleted({self._named[request_id] for request_id in listed if request_id in self._named})
        # Taken here, in the kind's thread: the engine reads the list on its loop, which opens no dataset.
        self._listed_in = DatasetKey.of(self.dataset)
        self._listed = {
            request_id: where
            for request_id, where in listed.items()
            if self._named.get(request_id) not in self._deleted_entities
        }

    def _find_deleted(self, entity_ids: set[str]) -> None:
        """Keep those of these entities the dataset no longer holds, read under its own write lock.

        Unless another process holds that lock, which never waits — a person's save: nothing is read, and only the
        entities found deleted before stand (`record_processed`).
        """
        unknown = entity_ids - self._deleted_entities
        if not unknown:
            return
        try:
            with self.dataset.write_lock():
                self._deleted_entities |= unknown - self._held(ENTITY_TABLE, unknown)
        except DatasetBusyError:
            return

    @property
    def listed(self) -> Processed | None:
        """What the job's kind listed as processed through this writer, for the engine to record; None for nothing.

        Under the dataset the writer wrote into, by its identifier and creation date, with the model and checkpoint
        the writer names: what a job planned before the history existed gets as its run (JOB-163).
        """
        if not self._listed or self._listed_in is None:
            return None
        return Processed(
            dataset=self._listed_in,
            requests=dict(sorted(self._listed.items())),
            model=self.model.name if self.model is not None else None,
            checkpoint=self.model.version if self.model is not None else None,
        )

    def ensure_label_field(self) -> str:
        """The entity field this job writes a class into, added to the dataset if there is none.

        Chosen with the rule the annotation interface uses to read a class. A dataset whose
        entities hold no text field gets one, `category`, empty for the entities already there.

        Returns:
            The field name.
        """
        entity = self.dataset.info.entity
        field = label_field_of(entity) if entity is not None else None
        if field is None:
            self.dataset.ensure_entity_text_field(DEFAULT_LABEL_FIELD)
            field = DEFAULT_LABEL_FIELD
            logger.info("job %s: the dataset's entities gained a '%s' field", self.job_id, field)
        return field

    def table_schema(self, table_name: str) -> Any:
        """The schema of one of the dataset's tables, to build the rows a job writes into it."""
        return self.dataset.info.tables[table_name]

    def read(self, table_name: str, where: str) -> list[Any]:
        """Rows of a table matching a filter: what is read within a kind's `write`."""
        return self.dataset.get_data(table_name, where=where)

    def _count_write(self, table_name: str) -> None:
        """Count a write, and compact the table once enough have accumulated."""
        # An identifier rather than the object: a reopened dataset is another object for the
        # same table, and the address of a freed object gets reused.
        key = (self._count_key, table_name)
        with _writes_guard:
            _writes_since_compaction[key] += 1
            due = _writes_since_compaction[key] >= COMPACT_EVERY_WRITES
            if due:
                _writes_since_compaction[key] = 0
        if due:
            self.compact(table_name)

    def ensure_statistics(self, definitions: Sequence[StatisticDefinition]) -> None:
        """The columns these statistics write into, added to the dataset's tables where missing.

        Called from `prepare`, and again before writing. Columns the dataset holds already are answered
        from its tables, without its write lock, which never waits and would refuse the job whenever
        someone else writes the dataset: only adding them takes it. The tables are the dataset's own:
        no job makes one (JOB-162).

        Args:
            definitions: The statistics.
        """
        for level, columns in columns_by_level(definitions).items():
            table_name = canonical_table_name_for_slot(statistics_slot(level.value))
            if set(columns) <= set(self.dataset.open_table(table_name).schema.names):
                continue
            self.dataset.ensure_statistic_columns(level, columns)

    def write_statistics(
        self, level: StatisticLevel, rows: list[dict[str, Any]], columns: dict[str, str]
    ) -> list[str]:
        """Write the values of statistics, one row per record or per object.

        Only these columns are written: the other statistics of a row keep their values. Written
        twice, the rows are the same: the dataset makes a row's identifier its record's, or its
        object's (`Dataset.write_statistic_values`).

        Args:
            level: The level of the statistics.
            rows: The rows: the record's identifier, plus the object's for an object, with the value
                of each column.
            columns: The columns written, with the type of their values.
        """
        if not rows:
            return []
        written = self.dataset.write_statistic_values(level, rows, columns)
        self._count_write(canonical_table_name_for_slot(statistics_slot(level.value)))
        return written

    def forget_object_statistics(self, record_ids: Sequence[str], kept: set[str]) -> None:
        """Delete the statistics of these records' objects but those kept: objects deleted since.

        Args:
            record_ids: The records whose objects were measured.
            kept: The objects measured, whose rows stay.
        """
        table_name = canonical_table_name_for_slot(statistics_slot(StatisticLevel.ENTITY.value))
        if table_name not in self.dataset.info.tables:
            return
        gone = [
            row.id
            for batch in batched(record_ids)
            for row in self.dataset.get_data(table_name, where=f"record_id IN {to_sql_list(batch)}")
            if row.id not in kept
        ]
        for batch in batched(gone):
            self.dataset.delete_data(table_name, batch)

    def record_computed_statistics(self, definitions: Sequence[StatisticDefinition]) -> None:
        """Record in the dataset that this job computed these statistics, now.

        Args:
            definitions: The statistics, as the job computed them.
        """
        computed_at = datetime.now(timezone.utc)
        self.dataset.record_computed_statistics(
            [
                ComputedStatistic(definition=definition, job_id=self.job_id, computed_at=computed_at)
                for definition in definitions
            ]
        )

    def compact(self, table_name: str) -> None:
        """Merge a table's fragments and erase its old versions.

        A failed compaction is not a chunk failure: its rows are written. We log it, and the
        next one will retry.
        """
        try:
            with self.dataset.table_to_maintain(table_name) as table:
                table.optimize(cleanup_older_than=KEEP_OLD_VERSIONS_FOR)
        except Exception as error:
            logger.warning("job %s: cannot compact %s (%s)", self.job_id, table_name, error)

    def empty_embeddings(self, model: str, checkpoint: str = "") -> None:
        """Empty the embeddings of the job's model, so that it computes them again from nothing.

        Only for a kind's `prepare`, and only on an explicit parameter: this destroys every vector
        this model — this checkpoint of it — computed on the dataset. Its space keeps its place
        and the default; it gets the vector index this worker builds. The other models' vectors
        are left as they are. Harmless when the dataset holds none.

        Raises:
            AmbiguousModelError: Which of the model's spaces is this one's cannot be told.
        """
        emptied = self.dataset.empty_model_record_embeddings(model, checkpoint, index_type=EMBEDDING_INDEX_TYPE)
        if emptied is not None:
            logger.info("job %s: embeddings %s emptied before recomputing", self.job_id, emptied["id"])

    def write_media_embeddings(
        self,
        record_ids: Sequence[str],
        view_ids: Sequence[str],
        vectors: Sequence[Any],
        model: str,
        checkpoint: str = "",
    ) -> dict[str, Any] | None:
        """Write one vector per medium into its model's embeddings, replacing the previous one.

        An embedding belongs to a medium — one camera of a nuScenes record, not the record: a
        record with six images has six vectors, each carrying its `view_id`, and a search that
        finds a medium returns its record. The medium is the replacement key.

        Each model has a table of its own, a model being its name and its checkpoint: two models
        never share a table, which would skew every search silently when their dimensions
        coincide. The table's width depends on the model, so it is created with the first vectors:
        a kind need not know its model's dimension. The space is found or created, and the
        vectors written, under one acquisition of the dataset's write lock, which reads the
        dataset's description again (`Dataset.upsert_record_embeddings`): a space another worker
        created meanwhile is found, one it deleted is created again, never written into from what
        this worker read before.

        Args:
            record_ids: Each vector's record.
            view_ids: Each vector's medium.
            vectors: The vectors, all of one dimension.
            model: The model's name, as the inference serves it.
            checkpoint: The weights the inference loaded under that name; empty when it could not
                tell.

        Returns:
            The space written into; None without vectors.

        Raises:
            ValueError: The vectors do not match the media, the dataset holds this very model at
                another dimension, or its description of the embeddings cannot be read entirely.
            AmbiguousModelError: The checkpoint is not told, and the dataset holds several of the
                model's at that dimension.
        """
        if not len(record_ids) == len(view_ids) == len(vectors):
            raise ValueError(f"{len(record_ids)} records, {len(view_ids)} media for {len(vectors)} vectors")
        if not vectors:
            return None

        rows = [
            {
                "id": derive_id(self.kind, view_id),
                "record_id": record_id,
                "view_id": view_id,
                "vector": list(vector),
            }
            for record_id, view_id, vector in zip(record_ids, view_ids, vectors)
        ]
        space = self.dataset.upsert_record_embeddings(model, checkpoint, rows, index_type=EMBEDDING_INDEX_TYPE)
        self._count_write(space["table"])
        return space

    def index_embeddings(self, model: str, min_rows: int | None = None) -> list[str]:
        """Index a model's embeddings for search, once a job has filled them.

        For a kind's `finalize`: an index is trained on every vector, so it is built once the job
        wrote them all, not chunk by chunk. The closing step has no chunk to tell it which of the
        model's checkpoints the job wrote — the weights may even have changed during the job —, so
        every space of the model's name is indexed: the job's among them. Two checkpoints of one
        name are rare, and indexing another one again costs time, never a vector.

        For each:

        - The last writes are compacted first, so that the index is trained on one tidy table.
        - The `record_id` index is always built: a search restricted to some records, and the
          lookup of a record's vectors for "similar to", filter on it.
        - The vector index only from `min_rows` vectors: below, exact search is fast enough, and
          an index would only make the results approximate. Its type and metric are those the
          space declares.

        Every index is rebuilt whole, never extended: one trained on the previous run's vectors
        would partition this run's badly. Training is random, so a rebuild gives an equivalent
        index rather than the same one, and a final chunk replayed after its worker died leaves
        the table as one run would. A table that shrank below `min_rows` keeps the vector index
        it had: still valid, and the search re-ranks what it finds. A space that cannot be indexed
        does not keep the others from being: its failure is raised once they all were tried.

        Not under the dataset's own write lock, as compaction is not: building an index changes
        no row, Lance commits it as a version of its own, and a person's save is never refused
        for its sake. A commit that conflicts with another writer of the table — the
        application's computation, a recompute, a rollback, another worker — fails the build,
        and the kind tries again later. The runner's lock still keeps this worker's other writes
        to the dataset out of the way. The runner reopens the dataset past the worker's cache
        before the closing step: the chunks may have created the model's space in another worker.

        Args:
            model: The model's name, as the inference serves it.
            min_rows: The table size from which a vector index is built; `VECTOR_INDEX_MIN_ROWS`
                by default, read at call time.

        Returns:
            The types of the vector indexes built: none when the model's spaces hold too few vectors.

        Raises:
            Exception: The first failure of a space's indexing, once every space was tried.
        """
        min_rows = VECTOR_INDEX_MIN_ROWS if min_rows is None else min_rows
        spaces = [space for space in self.dataset.record_embedding_spaces() if space["model_id"] == model]
        if not spaces:
            logger.warning("job %s: no embeddings of %s to index", self.job_id, model)
        built: list[str] = []
        failure: Exception | None = None
        for space in spaces:
            try:
                index_type = self._index_space(space, min_rows)
            except Exception as error:  # noqa: BLE001 — the model's other spaces are indexed all the same
                logger.warning("job %s: the embeddings %s could not be indexed: %s", self.job_id, space["id"], error)
                failure = failure or error
                continue
            if index_type is not None:
                built.append(index_type)
        if failure is not None:
            raise failure
        return built

    def _index_space(self, space: dict[str, Any], min_rows: int) -> str | None:
        """Index one space's table; the vector index built, if it holds enough vectors for one."""
        table_name = space["table"]
        self.compact(table_name)
        with self.dataset.table_to_maintain(table_name) as table:
            table.create_scalar_index("record_id", index_type="BTREE", replace=True)
            rows = table.count_rows()
            if rows < min_rows:
                logger.info(
                    "job %s: %d vector(s) of %s, under the %d that call for a vector index: exact search",
                    self.job_id,
                    rows,
                    space["id"],
                    min_rows,
                )
                return None
            index_type = space.get("index_type", EMBEDDING_INDEX_TYPE)
            table.create_index(
                metric=space.get("metric", "cosine"), index_type=index_type, vector_column_name="vector", replace=True
            )
        logger.info(
            "job %s: %s vector index built over %d vector(s) of %s", self.job_id, index_type, rows, space["id"]
        )
        return index_type
