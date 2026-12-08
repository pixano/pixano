# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The suite every job kind must pass.

It is parametrised on the registry, not on a hand-written list: registering a new kind submits
it automatically, and that is the only way a frozen contract stays frozen. A kind that failed
here would break the engine in production, not only its own results.

The parameter examples live in `CONTRACT_EXAMPLES`. A kind without an example fails the suite
deliberately: adding a kind without saying how to exercise it would amount to exempting it
from the contract. Its destructive parameters are found the same way, from the `CONFIRM_MARKER`
its schema carries, and each is exercised set.
"""

import json
import re
import shutil
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager, nullcontext, suppress
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import lancedb
import numpy as np
import pytest
from conftest import History
from pixano_worker import runner
from pixano_worker.history import DatasetKey
from pixano_worker.kinds import CONFIRM_MARKER, JobParams, default_registry
from pixano_worker.kinds.base import Chunk, JobKind, Outcome
from pixano_worker.media import MediaResolver
from pixano_worker.reader import NO_HISTORY, JobReader
from pixano_worker.writer import JobWriter, statistics_table
from pycocotools import mask as mask_api
from pydantic import BaseModel, create_model

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.embedding_spaces import AmbiguousModelError, EmbeddingSpaces, is_embeddings_table
from pixano.datasets.missing_tables import create_missing_tables
from pixano.schemas import DEFAULT_LABEL_FIELD, BBox, Entity, Image, Record, SequenceFrame
from pixano.schemas.table_names import FAMILIES_OF_EVERY_DATASET
from pixano.statistics.definitions import (
    StatisticAggregation,
    StatisticChoices,
    StatisticLevel,
    StatisticMeasure,
    define_statistic,
)


#: The provenance vocabulary of the Pixano schemas. Writing anything else is refused at write time.
SOURCE_TYPES = {"model", "human", "ground_truth", "other"}

#: What it takes to exercise each kind: valid parameters, and a table to write into.
CONTRACT_EXAMPLES: dict[str, dict[str, Any]] = {
    "fake": {"task_count": 40, "chunk_size": 10, "seconds_per_task": 0.0, "write_to": "classifications"},
    # The contract's dataset is empty, so planning produces no chunk and nothing is called on
    # the inference — which is the point: the contract exercises the shape, not the model. The
    # real path is checked end to end on the stack, in the demo (docs/demo-etape1.md).
    "embeddings": {"model": "clip", "chunk_size": 8},
    "detection": {"model": "yolo", "chunk_size": 8},
    # Segments the box a person drew on each image (`_seeded_prompts`).
    "segmentation": {"model": "sam", "chunk_size": 8},
    # Follows the object a person drew on the first frame of each video, three frames a call, and
    # proposes both its masks and the boxes around them: every table the kind can write into.
    "tracking": {"model": "sam-video", "window": 3, "output": "both"},
    "label": {
        "record_ids": [f"rec-{n}" for n in range(25)],
        "label": "to-review",
        "chunk_size": 10,
        "write_to": "classifications",
    },
    # Per record and per object, and an area, which reads the images' sizes.
    "statistics": {
        "statistics": [
            define_statistic(StatisticChoices(level=level, element="bbox", measure=StatisticMeasure.COUNT)).model_dump(
                mode="json"
            )
            for level in StatisticLevel
        ]
        + [
            define_statistic(
                StatisticChoices(
                    level=StatisticLevel.RECORD,
                    element="bbox",
                    measure=StatisticMeasure.AREA,
                    aggregation=StatisticAggregation.MEAN,
                )
            ).model_dump(mode="json")
        ],
        "chunk_size": 10,
    },
}

#: The columns a job adds to the tables of the contract's dataset, whose objects hold no text: a class for
#: the objects it detects (JOB-109), and one per statistic (JOB-136). No other job adds any (JOB-162).
ADDED_COLUMNS: dict[str, dict[str, set[str]]] = {
    "detection": {"entities": {DEFAULT_LABEL_FIELD}},
    "statistics": {
        "record_statistics": {"bbox_count", "bbox_area_mean_px"},
        "entity_statistics": {"bbox_count"},
    },
}

#: The models the simulated inference serves beside those of the examples, by kind.
OTHER_MODELS = {
    "embeddings": "siglip",
    "detection": "detr",
    "segmentation": "sam-large",
    "tracking": "sam-large-video",
}

#: The kinds that know how to write nothing, and how to ask them to.
QUIET_EXAMPLES: dict[str, dict[str, Any]] = {
    "fake": {**CONTRACT_EXAMPLES["fake"], "write_to": None},
    "label": {**CONTRACT_EXAMPLES["label"], "write_to": None},
}

REGISTRY = default_registry(demo_kinds=True)

#: The tables every dataset holds, empty until something fills them: those a job writes into.
TABLES_OF_EVERY_DATASET = {family.table_name: family.base_schema for family in FAMILIES_OF_EVERY_DATASET}

#: The contract's dataset as the history of the runs names it: its source and its target are one dataset, which
#: a chunk reads and writes into.
CONTRACT_DATASET = DatasetKey("contract", "2026-12-07T09:00:00+00:00")


def _registered(name: str) -> JobKind:
    """The registered kind bearing this name."""
    kind = REGISTRY.get(name)
    assert kind is not None, f"no kind named '{name}' is registered"
    return kind


def _confirmed_parameters(kind: JobKind) -> list[str]:
    """The parameters that destroy something when set: those the submission form asks to confirm."""
    return [name for name, field in kind.params_schema()["properties"].items() if CONFIRM_MARKER in field]


#: Every registered kind's destructive parameters, as (kind, parameter). Read from the schemas,
#: not listed by hand: a new kind's, or a kind's new one, is checked without being named here.
CONFIRMED = [(name, parameter) for name in REGISTRY.names() for parameter in _confirmed_parameters(_registered(name))]


def _matching(rows: dict[str, Any], ids: list[str] | None, where: str | None) -> list[Any]:
    """The reads the kinds make: by identifiers, or by a filter — a list of values of one field (a
    segmentation's look at the boxes already on a medium), or several conditions joined by AND."""
    if ids is not None:
        return [rows[i] for i in ids if i in rows]
    assert where, "a read with neither identifiers nor a filter in a test double"
    conditions = [_condition(clause) for clause in where.split(" AND ")]
    return [row for row in rows.values() if all(condition(row) for condition in conditions)]


def _condition(clause: str) -> Any:
    """One condition of a filter, as a test on a row — or several joined by OR, in parentheses."""
    either = re.fullmatch(r"\((.*)\)", clause)
    if either is not None:
        alternatives = [_condition(alternative) for alternative in either.group(1).split(" OR ")]
        return lambda row: any(alternative(row) for alternative in alternatives)
    compared = re.fullmatch(r"(\w+) (>=|>|<=|<) (-?\d+)", clause)
    if compared is not None:
        name, operator, bound = compared.group(1), compared.group(2), int(compared.group(3))
        tests = {">=": bound.__le__, ">": bound.__lt__, "<=": bound.__ge__, "<": bound.__gt__}
        return lambda row: tests[operator](getattr(row, name))
    among = re.fullmatch(r"(\w+) IN \((.*)\)", clause)
    assert among is not None, f"unexpected filter in a test double: {clause!r}"
    quoted = re.findall(r"'([^']*)'", among.group(2))
    values: set[Any] = set(quoted) if quoted else {int(value) for value in among.group(2).split(", ")}
    return lambda row: getattr(row, among.group(1), None) in values


def _is_derived(table_name: str) -> bool:
    """Whether a table holds what is computed from the dataset — a model's vectors, the statistics —,
    which a job computes again in place: neither annotations nor entities."""
    return table_name.startswith("embeddings") or table_name.endswith("_statistics")


class _Target:
    """A write target that behaves like LanceDB on the operations used.

    One store per table, as in LanceDB: a dropped table takes its rows with it, and the suite
    compares every row of every table. A detected box and the object it names share an identifier.
    Annotations and entities can only be added: nothing here updates or deletes one.
    It starts with what a person drew (`_seeded_prompts`), which a kind may read but did not write:
    those rows are no kind's output, so `rows` leaves them out. They are what a kind must least
    destroy, so `snapshot` keeps them, and `altered_seeds` compares them with what was drawn.
    """

    def __init__(self) -> None:
        self.compactions: list[str] = []
        self.indexes: list[tuple[str, str]] = []
        self._seeded = _seeded_prompts()
        self.tables: dict[str, dict[str, Any]] = {table: dict(rows) for table, rows in self._seeded.items()}
        # Taken now, not compared with the seeded objects later: the store holds those very
        # objects, so a row changed in place would still equal itself.
        self._drawn = {
            (table, row_id): _content(row) for table, rows in self._seeded.items() for row_id, row in rows.items()
        }
        # The embeddings spaces, kept by the real description: the double decides nothing of its own.
        self.spaces = EmbeddingSpaces()
        self.info = SimpleNamespace(
            id=CONTRACT_DATASET.id,
            creation_date=CONTRACT_DATASET.creation_date,
            tables=dict(TABLES_OF_EVERY_DATASET),
            entity=Entity,
        )
        # What the engine recorded of what the jobs that wrote into it processed (`_execute`).
        self.history = History()
        # The statistic columns of each statistics table, and what the dataset records it computed.
        self.statistic_columns: dict[str, dict[str, str]] = {}
        self.computed_statistics: dict[tuple[Any, str], Any] = {}

    @property
    def rows(self) -> dict[str, Any]:
        """Every row a kind wrote, whatever its table."""
        return {
            f"{table}/{row_id}": row
            for table, rows in self.tables.items()
            for row_id, row in rows.items()
            if row is not self._seeded.get(table, {}).get(row_id)
        }

    def snapshot(self) -> list[tuple[str, str, str]]:
        """What the dataset holds: every row of every table, a person's included, by content.

        A list rather than a digest, so that a failed comparison names the rows that differ.
        """
        return sorted(
            (table, row_id, _content(row)) for table, rows in self.tables.items() for row_id, row in rows.items()
        )

    def altered_seeds(self) -> list[str]:
        """The rows a person drew that are gone, or no longer hold what they held."""
        return [
            f"{table}/{row_id}"
            for (table, row_id), drawn in sorted(self._drawn.items())
            if row_id not in self.tables.get(table, {}) or _content(self.tables[table][row_id]) != drawn
        ]

    def annotations(self) -> dict[str, str]:
        """Every annotation and entity the dataset holds, a person's included, with all they hold."""
        return {f"{table}/{row_id}": content for table, row_id, content in self.snapshot() if not _is_derived(table)}

    def write_lock(self) -> AbstractContextManager[None]:
        return nullcontext()

    def add_missing_data(self, table_name: str, data: list[Any]) -> list[Any]:
        assert table_name in self.info.tables, f"the dataset has no '{table_name}' table"
        table = self.tables.setdefault(table_name, {})
        missing = [row for row in data if row.id not in table]
        table.update({row.id: row for row in missing})
        return missing

    def delete_data(self, table_name: str, ids: list[str]) -> None:
        assert _is_derived(table_name), f"a job deletes no row of '{table_name}'"
        for row_id in ids:
            self.tables.get(table_name, {}).pop(row_id, None)

    def get_data(self, table_name: str, *, where: str) -> list[Any]:
        return _matching(self.tables.get(table_name, {}), None, where)

    def ensure_statistic_columns(self, level: StatisticLevel, columns: dict[str, str]) -> None:
        self.statistic_columns.setdefault(statistics_table(level), {}).update(columns)

    def write_statistic_values(
        self, level: StatisticLevel, rows: list[dict[str, Any]], columns: dict[str, str]
    ) -> list[str]:
        """A merge on the record's or the object's identifier, as the dataset's: only the columns given
        are written, a column a row lacks written null; columns never ensured, and two rows of one
        record or object, are refused as the dataset refuses them."""
        table_name = statistics_table(level)
        missing = set(columns) - set(self.statistic_columns.get(table_name, {}))
        if missing:
            raise ValueError(f"The statistics table has no column {sorted(missing)}: ensure them first.")
        own = "entity_id" if level is StatisticLevel.ENTITY else "record_id"
        if len({row[own] for row in rows}) != len(rows):
            raise ValueError("A record or an object has two rows of statistics in one write.")
        table = self.tables.setdefault(table_name, {})
        for row in rows:
            existing = table.get(row[own])
            written = {column: row.get(column) for column in columns}
            identifiers = {key: value for key, value in row.items() if key not in columns}
            merged = {**(vars(existing) if existing is not None else {}), **identifiers, **written, "id": row[own]}
            table[row[own]] = SimpleNamespace(**merged)
        return [row[own] for row in rows]

    def record_computed_statistics(self, computed: list[Any]) -> None:
        """Kept beside the tables, as `info.json` holds it beside the dataset's rows."""
        for statistic in computed:
            self.computed_statistics[(statistic.definition.level, statistic.definition.name)] = statistic

    def open_table(self, table_name: str) -> Any:
        """A table that compacts and indexes, recording each operation: they change no row."""
        base = list(getattr(self.info.tables.get(table_name), "model_fields", {}))
        return SimpleNamespace(
            schema=SimpleNamespace(names=base + list(self.statistic_columns.get(table_name, {}))),
            optimize=lambda **_kwargs: self.compactions.append(table_name),
            count_rows=lambda: len(self.tables.get(table_name, {})),
            create_scalar_index=lambda column, **_kwargs: self.indexes.append((table_name, column)),
            create_index=lambda **kwargs: self.indexes.append((table_name, kwargs["vector_column_name"])),
            list_indices=lambda: [],
        )

    def record_embedding_spaces(self) -> list[dict[str, Any]]:
        return [space.as_document() for space in self.spaces.spaces]

    def upsert_record_embeddings(
        self, model_id: str, checkpoint: str, rows: list[dict[str, Any]], *, index_type: str = "IVF_PQ"
    ) -> dict[str, Any]:
        dim = len(rows[0]["vector"])
        space = self.spaces.matching(model_id, checkpoint, dim, strict=True)
        if space is not None and space.dim != dim:
            raise ValueError(f"embeddings of model '{model_id}' of dimension {space.dim}, not {dim}")
        if space is None:
            space = self.spaces.new_space(model_id, checkpoint, dim, index_type=index_type)
            self.spaces = self.spaces.with_space(space)
            self.info.tables[space.table] = _Vector
        elif checkpoint and not space.checkpoint:
            self.spaces = self.spaces.with_checkpoint(space, checkpoint)
            space = self.spaces.get(space.id) or space
        self.tables.setdefault(space.table, {}).update({row["id"]: _Vector(**row) for row in rows})
        return space.as_document()

    def empty_model_record_embeddings(
        self, model_id: str, checkpoint: str = "", index_type: str | None = None
    ) -> dict[str, Any] | None:
        if not checkpoint and any(space.model_id == model_id and space.checkpoint for space in self.spaces.spaces):
            raise AmbiguousModelError(f"model '{model_id}' holds the embeddings of a checkpoint told")
        space = self.spaces.matching(model_id, checkpoint or "", strict=True)
        if space is None:
            return None
        emptied = replace(space, checkpoint=checkpoint or space.checkpoint, index_type=index_type or space.index_type)
        self.spaces = self.spaces.replacing(emptied)
        # The vectors go with their table, as in LanceDB. Kept, they would let a kind that empties
        # them with its default parameters pass for one that destroys nothing.
        self.tables.pop(space.table, None)
        return emptied.as_document()

    def ensure_entity_text_field(self, name: str) -> None:
        self.info.entity = create_model("ContractEntity", __base__=Entity, **{name: (str, "")})
        self.info.tables["entities"] = self.info.entity


def _content(row: Any) -> str:
    """Everything a row holds, its provenance included: a chunk run again changes nothing of it."""
    return repr(sorted((row.model_dump() if isinstance(row, BaseModel) else vars(row)).items()))


def _params(kind: JobKind, **overrides: Any) -> JobParams:
    """The kind's example from `CONTRACT_EXAMPLES`, validated, with `overrides` set over it."""
    if kind.name not in CONTRACT_EXAMPLES:
        pytest.fail(
            f"the kind '{kind.name}' has no example in CONTRACT_EXAMPLES — "
            "a kind without an example escapes the contract"
        )
    return kind.validate_params({**CONTRACT_EXAMPLES[kind.name], **overrides})


def _confirmed(kind: JobKind, parameter: str) -> JobParams:
    """The kind's example with one destructive parameter set, as a person who confirmed it sends it.

    The form asks for confirmation when such a parameter holds a truthy value; the contract knows
    how to set a flag. Any other type fails here rather than leave the destructive branch unchecked.
    """
    if kind.params_schema()["properties"][parameter].get("type") != "boolean":
        pytest.fail(
            f"the kind '{kind.name}' asks to confirm '{parameter}', which is not a flag: "
            "the contract needs to be told which value sets it"
        )
    return _params(kind, **{parameter: True})


#: The dataset the contract sees. Non-empty, because a data-driven kind produces nothing on an
#: empty dataset — and the contract must exercise those kinds too.
CONTRACT_RECORDS = 25


class _Vector:
    """An embedding row: no provenance, only a vector.

    This absence is not an oversight of the Pixano schema — an embedding is not an annotation,
    nobody reviews it, and the model that produced it is described once for the whole table.
    """

    def __init__(self, id: str, record_id: str, vector: Any, view_id: str = "") -> None:
        self.id, self.record_id, self.view_id, self.vector = id, record_id, view_id, vector


#: The size of every image of the contract's dataset, in pixels. Not square, so that a kind that
#: swapped width and height would place its output elsewhere.
IMAGE_WIDTH, IMAGE_HEIGHT = 100, 60

#: The videos of the contract's dataset, beside its images: records of their own, a few frames each,
#: and an object a person drew on the first frame of each — what a tracking kind follows.
CONTRACT_VIDEOS = 3
FRAMES_PER_VIDEO = 4

#: Where a person drew a box on each image, in pixels: left, top, right, bottom. The simulated models
#: find the same: what a person drew there holds nothing back.
PERSONS_BOX_PX = (60, 10, 90, 50)


class _Row:
    def __init__(
        self, row_id: str, record_id: str = "", uri: str = "", frame_index: int = -1, timestamp: float = 0.0
    ) -> None:
        self.id = row_id
        self.record_id = record_id
        self.uri = uri
        self.width, self.height = IMAGE_WIDTH, IMAGE_HEIGHT
        # A video's frame says where it stands in its video, and which video of its record it is;
        # an image, nowhere.
        self.frame_index, self.timestamp = frame_index, timestamp
        self.logical_name = "video"


def _seeded_prompts() -> dict[str, dict[str, Any]]:
    """The box a person drew on each image of the contract's dataset, and the object it names.

    What a kind must leave as it was, and what a kind that reads the dataset's boxes — a segmentation —
    works from. Built anew for each holder, so that no test sees another's rows.
    """
    left, top, right, bottom = PERSONS_BOX_PX
    boxes, entities = {}, {}
    for n in range(CONTRACT_RECORDS):
        entity = Entity(id=f"person-{n}", record_id=f"rec-{n}")
        box = BBox(
            id=f"drawn-{n}",
            record_id=f"rec-{n}",
            view_id=f"img-{n}",
            entity_id=entity.id,
            coords=[
                left / IMAGE_WIDTH,
                top / IMAGE_HEIGHT,
                (right - left) / IMAGE_WIDTH,
                (bottom - top) / IMAGE_HEIGHT,
            ],
            format="xywh",
            is_normalized=True,
            source_type="human",
        )
        boxes[box.id], entities[entity.id] = box, entity
    for n in range(CONTRACT_VIDEOS):
        entity = Entity(id=f"mover-{n}", record_id=f"vid-{n}")
        box = BBox(
            id=f"drawn-on-video-{n}",
            record_id=f"vid-{n}",
            view_id=_frame_id(n, 0),
            frame_id=_frame_id(n, 0),
            frame_index=0,
            entity_id=entity.id,
            coords=[
                left / IMAGE_WIDTH,
                top / IMAGE_HEIGHT,
                (right - left) / IMAGE_WIDTH,
                (bottom - top) / IMAGE_HEIGHT,
            ],
            format="xywh",
            is_normalized=True,
            source_type="human",
        )
        boxes[box.id], entities[entity.id] = box, entity
    return {"bboxes": boxes, "entities": entities}


def _frame_id(video: int, index: int) -> str:
    return f"vid-{video}-f{index}"


def _frames() -> dict[str, Any]:
    """The frames of the contract's videos, designated by path as its images are."""
    frames = {}
    for video in range(CONTRACT_VIDEOS):
        for index in range(FRAMES_PER_VIDEO):
            frame = _Row(
                _frame_id(video, index),
                record_id=f"vid-{video}",
                uri=f"/medias/{_frame_id(video, index)}.jpg",
                frame_index=index,
                timestamp=index / 10,
            )
            frames[frame.id] = frame
    return frames


class _Source:
    """A dataset of twenty-five records, each with an image designated by path, and the box a
    person drew on it.

    By path and not by bytes, so that the contract does not have to simulate images: what the
    resolver does with them is exercised elsewhere.
    """

    # The real schemas: the reader finds a dataset's media by looking at them. Its objects and boxes
    # are those a person drew (`_seeded_prompts`), which segmentation outlines and statistics count.
    # It recorded no statistic as computed, which the statistics' planning reads.
    info = SimpleNamespace(
        id=CONTRACT_DATASET.id,
        creation_date=CONTRACT_DATASET.creation_date,
        tables={"records": Record, "images": Image, "sequence_frames": SequenceFrame, **TABLES_OF_EVERY_DATASET},
        statistics=[],
    )

    def __init__(self) -> None:
        self._seeded: dict[str, dict[str, Any]] = {table: {} for table in TABLES_OF_EVERY_DATASET}
        self._seeded.update(_seeded_prompts())
        self._frames = _frames()

    def count_rows_where(self, table_name: str, where: str | None = None) -> int:
        if table_name == "sequence_frames":
            return len(self._frames) if where is None else len(_matching(self._frames, None, where))
        return CONTRACT_RECORDS

    def open_latest_table(self, name: str) -> Any:
        return SimpleNamespace(count_rows=lambda: self.count_rows_where(name))

    def record_embedding_space(self, model: str | None = None) -> dict[str, Any] | None:
        return None

    def record_embeddings_fully_read(self) -> bool:
        return True

    def record_embedding_spaces(self) -> list[dict[str, Any]]:
        return []

    def get_data(
        self,
        table_name: str,
        ids: list[str] | None = None,
        limit: int | None = None,
        skip: int = 0,
        where: str | None = None,
        record_ids: list[str] | None = None,
    ) -> list[Any]:
        if table_name == "images":
            if ids is None:
                end = CONTRACT_RECORDS if limit is None else min(skip + limit, CONTRACT_RECORDS)
                ids = [f"img-{n}" for n in range(skip, end)]
            return [_Row(i, record_id=f"rec-{i.removeprefix('img-')}", uri=f"/medias/{i}.jpg") for i in ids]
        if table_name in self._seeded:
            return _matching(self._seeded[table_name], ids, where)
        if table_name == "sequence_frames":
            return _matching(self._frames, ids, where)
        end = CONTRACT_RECORDS if limit is None else min(skip + limit, CONTRACT_RECORDS)
        return [_Row(f"rec-{n}") for n in range(skip, end)]

    def get_view_binary(self, table_name: str, row_id: str) -> tuple[bytes, str] | None:
        return None


def _reader(target: _Target | None = None, job_id: str = "job-1") -> JobReader:
    """A reader as the runner builds it.

    A chunk's, given its target, learns from the engine what other jobs that wrote into it processed. Without
    one, a planning's or a closing step's, which has no history: it refuses to answer, as the runner's does.
    """
    history = target.history.lookup(job_id) if target is not None else NO_HISTORY
    return JobReader(lambda: _Source(), MediaResolver("/medias", "/medias"), job_id=job_id, history=history)


def _writer(kind: JobKind, target: _Target, job_id: str, params: JobParams | None = None) -> JobWriter:
    """A writer as the runner builds it, carrying the job's provenance."""
    params = _params(kind) if params is None else params
    return JobWriter(
        lambda: target,
        kind.name,
        job_id,
        kind.source_type,
        params=kind.provenance_params(params),
        model=kind.model_identity(params),
    )


def _plan_and_prepare(kind: JobKind, target: _Target, job_id: str, params: JobParams, times: int = 1) -> list[Chunk]:
    """What the engine does before recording a job's chunks: split the work, then prepare.

    `times` above one is a planner that died after `prepare`, and the next one starting over.
    """
    chunks = list(kind.plan(_reader(), params))
    for _ in range(times):
        kind.prepare(_writer(kind, target, job_id, params), params)
    return chunks


def _execute(
    kind: JobKind,
    target: _Target,
    job_id: str,
    prepare_times: int = 1,
    params: JobParams | None = None,
    finalize_times: int = 1,
) -> list[Outcome]:
    """A whole job, as the engine runs it: split, prepare, every chunk, then finalize; each chunk's outcome.

    What a chunk's kind listed as processed is recorded once its `write` returned or failed, as the engine
    records it with the chunk's end or its failure.

    `finalize_times` above one is a worker that died while finalizing, and the next one running
    the final chunk again; zero stops the job before its closing step.
    """
    params = _params(kind) if params is None else params
    outcomes = []
    for chunk in _plan_and_prepare(kind, target, job_id, params, prepare_times):
        result = kind.process(_reader(target, job_id), chunk.payload, params)
        writer = _writer(kind, target, job_id, params)
        try:
            kind.write(writer, result, chunk.payload, params)
        finally:
            target.history.record(writer)
        outcomes.append(kind.outcome(result, chunk.payload, chunk.task_count))
    for _ in range(finalize_times if kind.finalizes else 0):
        kind.finalize(_reader(), _writer(kind, target, job_id, params), params)
    return outcomes


def _proposes(kind: JobKind) -> bool:
    """Whether a kind writes what a model answers for a person to review: annotations, not derived data."""
    target = _Target()
    drawn = len(target.annotations())
    _execute(kind, target, "job-1")
    return kind.model_identity(_params(kind)) is not None and len(target.annotations()) > drawn


#: Width of the vectors the simulated inference returns.
FAKE_DIM = 8


@pytest.fixture(autouse=True)
def asked(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Answer in place of the inference; every request it was sent.

    The contract exercises the shape of a kind, not the quality of a model: it must run without
    a server, in one second, on anybody's machine. What the real model produces is checked end
    to end elsewhere.
    """
    requests: list[Any] = []

    class _Client:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            pass

        def __enter__(self) -> "_Client":
            return self

        def __exit__(self, *_exc: Any) -> None:
            return None

        def list_models(self) -> list[Any]:
            return [
                SimpleNamespace(name="clip", model_path="MobileCLIP2-S2", capability="embedding"),
                SimpleNamespace(name="yolo", model_path="yolo26s.pt", capability="detection"),
                SimpleNamespace(name="sam", model_path="facebook/sam2.1-hiera-tiny", capability="segmentation"),
                SimpleNamespace(name="sam-video", model_path="facebook/sam2.1-hiera-tiny", capability="tracking"),
                SimpleNamespace(name=OTHER_MODELS["embeddings"], model_path="siglip2", capability="embedding"),
                SimpleNamespace(name=OTHER_MODELS["detection"], model_path="detr-r50", capability="detection"),
                SimpleNamespace(name=OTHER_MODELS["segmentation"], model_path="sam2.1", capability="segmentation"),
                SimpleNamespace(name=OTHER_MODELS["tracking"], model_path="sam2.1", capability="tracking"),
            ]

        def tracking(self, request: Any, **_kwargs: Any) -> Any:
            """Each prompted object on every frame of the window from its prompt on, at the box a person drew."""
            requests.append(request)
            left, top, right, bottom = PERSONS_BOX_PX
            pixels = np.zeros((IMAGE_HEIGHT, IMAGE_WIDTH), dtype=np.uint8, order="F")
            pixels[top:bottom, left:right] = 1
            encoded = mask_api.encode(pixels)
            mask = SimpleNamespace(size=list(encoded["size"]), counts=encoded["counts"])
            frames = [
                SimpleNamespace(
                    frame_index=relative,
                    objects=[
                        SimpleNamespace(track_id=track_id, mask=mask)
                        for track_id, prompted_at in zip(request.objects_ids, request.frame_indexes, strict=True)
                        if relative >= prompted_at
                    ],
                )
                for relative in range(len(request.video))
            ]
            return SimpleNamespace(data=SimpleNamespace(frames=frames))

        def detection(self, request: Any, **_kwargs: Any) -> Any:
            requests.append(request)
            return SimpleNamespace(data=SimpleNamespace(boxes=[PERSONS_BOX_PX], scores=[0.8], classes=["thing"]))

        def segmentation(self, request: Any, **_kwargs: Any) -> Any:
            """One mask per box, filling the box, on the image's grid, as SAM answers one per box."""
            requests.append(request)
            masks = []
            for left, top, right, bottom in request.boxes:
                pixels = np.zeros((IMAGE_HEIGHT, IMAGE_WIDTH), dtype=np.uint8, order="F")
                pixels[top:bottom, left:right] = 1
                encoded = mask_api.encode(pixels)
                masks.append([SimpleNamespace(size=list(encoded["size"]), counts=encoded["counts"])])
            return SimpleNamespace(data=SimpleNamespace(masks=masks))

        def embedding(self, request: Any, **_kwargs: Any) -> Any:
            requests.append(request)
            count = len(request.image) if isinstance(request.image, list) else 1
            vectors = np.full((count, FAKE_DIM), 0.1, dtype=np.float32)
            return SimpleNamespace(data=SimpleNamespace(embeddings=SimpleNamespace(to_numpy=lambda: vectors)))

    monkeypatch.setattr("pixano_worker.kinds.inference.SyncPixanoInferenceClient", _Client)
    return requests


@pytest.fixture(params=REGISTRY.names())
def kind(request: pytest.FixtureRequest) -> JobKind:
    """Each registered kind, in turn."""
    return _registered(request.param)


class TestDeclaration:
    def test_it_has_a_name(self, kind: JobKind) -> None:
        assert kind.name

    def test_its_parameters_forbid_unknown_fields(self, kind: JobKind) -> None:
        """This is what lets the application refuse a typo at submission.

        Without this property, a misspelled parameter passes validation and gets silently
        ignored: the user gets a job that runs with other settings than the ones they believe
        they set.
        """
        assert kind.params_schema()["additionalProperties"] is False

    def test_it_declares_a_provenance_the_schemas_accept(self, kind: JobKind) -> None:
        """A kind that declared anything else would see its writes refused at execution."""
        assert kind.source_type in SOURCE_TYPES

    def test_its_parameter_example_is_valid(self, kind: JobKind) -> None:
        assert isinstance(_params(kind), JobParams)

    def test_a_model_parameter_names_a_task_the_application_knows(self, kind: JobKind) -> None:
        """The form sends the marker to the application, which refuses a pixano-inference
        capability name where it differs — `segmentation` for `image_mask_generation` — and the
        field would fall back to typing without a word."""
        from pixano_worker.kinds import MODEL_TASK_MARKER

        from pixano.inference.types import InferenceTask

        for name, field in kind.params_schema()["properties"].items():
            if MODEL_TASK_MARKER in field:
                assert field[MODEL_TASK_MARKER] in {task.value for task in InferenceTask}, name


class TestProvenance:
    """Every row a kind writes must say, by itself, how it was produced."""

    def test_every_written_row_carries_the_kind_and_its_parameters(self, kind: JobKind) -> None:
        target = _Target()
        _execute(kind, target, "job-1")
        # Embedding rows carry no provenance fields: their model and checkpoint name the space
        # they are written to, in the dataset's embeddings.json (backend-processing §12).
        with_provenance = [row for row in target.rows.values() if hasattr(row, "source_metadata")]
        if not with_provenance:
            pytest.skip(f"'{kind.name}' writes no row that carries provenance with its example")

        for row in with_provenance:
            metadata = json.loads(row.source_metadata)
            assert row.source_name == kind.name
            assert metadata["kind"] == kind.name
            assert metadata["job_id"] == "job-1"
            assert set(metadata["params"]) == set(_params(kind).model_dump()) - kind.params_not_in_provenance

    def test_a_kind_that_runs_a_model_names_it(self, kind: JobKind) -> None:
        params = _params(kind)
        identity = kind.model_identity(params)
        if identity is None:
            assert kind.source_type != "model", "a kind producing model output must say which model"
            return

        assert identity.name == getattr(params, "model", identity.name)


class TestPreparation:
    """The `prepare` hook: nothing by default, and never two different states for two calls."""

    def test_preparing_with_default_parameters_destroys_nothing(self, kind: JobKind) -> None:
        """Neither what a person drew nor what a previous run wrote.

        A person's rows are checked on a dataset no job has touched: a `prepare` that deleted one
        did so in the first run too, so comparing the dataset before and after the second cannot
        see it go.
        """
        untouched = _Target()
        _plan_and_prepare(kind, untouched, "job-1", _params(kind))
        assert untouched.altered_seeds() == []

        target = _Target()
        _execute(kind, target, "job-1")
        before = target.snapshot()

        kind.prepare(_writer(kind, target, "job-2"), _params(kind))

        assert target.snapshot() == before

    def test_preparing_twice_is_the_same_as_once(self, kind: JobKind) -> None:
        """A planner that died after `prepare` lets the next one redo everything."""
        once, twice = _Target(), _Target()
        _execute(kind, once, "job-1")
        _execute(kind, twice, "job-1", prepare_times=2)

        assert twice.snapshot() == once.snapshot()

    @pytest.mark.parametrize(("name", "parameter"), CONFIRMED)
    def test_preparing_twice_with_a_destructive_parameter_is_the_same_as_once(self, name: str, parameter: str) -> None:
        """The destructive branch is where a second call can differ from the first, and the
        default parameters never take it.

        On a dataset a previous run wrote into, so that the parameter has something to destroy —
        which `TestTheDoubles` checks it finds. Compared right after `prepare`: the chunks that
        follow could write back what a second call destroyed too much.
        """
        kind = _registered(name)
        params = _confirmed(kind, parameter)
        once, twice = _Target(), _Target()
        for target in (once, twice):
            _execute(kind, target, "job-1")

        _plan_and_prepare(kind, once, "job-2", params)
        _plan_and_prepare(kind, twice, "job-2", params, times=2)

        assert twice.snapshot() == once.snapshot()

    @pytest.mark.parametrize(("name", "parameter"), CONFIRMED)
    def test_no_parameter_costs_an_annotation_or_an_entity(self, name: str, parameter: str) -> None:
        """What such a parameter destroys is computed data. A proposal is a person's to delete, whichever
        kind wrote it."""
        kind = _registered(name)
        target = _Target()
        for other in REGISTRY.names():
            _execute(_registered(other), target, "job-1")
        before = target.annotations()

        _plan_and_prepare(kind, target, "job-2", _confirmed(kind, parameter))

        assert target.annotations() == before


class TestFinalization:
    """The `finalize` hook: no row deleted, and never two different states for two calls."""

    def test_finalizing_deletes_no_row(self, kind: JobKind) -> None:
        """The closing step derives from the rows; it leaves them as the chunks wrote them."""
        target = _Target()
        _execute(kind, target, "job-1", finalize_times=0)
        before = target.snapshot()

        if kind.finalizes:
            kind.finalize(_reader(), _writer(kind, target, "job-1"), _params(kind))

        assert target.snapshot() == before

    def test_finalizing_twice_is_the_same_as_once(self, kind: JobKind) -> None:
        """A worker that died while finalizing lets another run the final chunk again."""
        once, twice = _Target(), _Target()
        _execute(kind, once, "job-1")
        _execute(kind, twice, "job-1", finalize_times=2)

        assert twice.snapshot() == once.snapshot()


class TestPlanning:
    def test_it_produces_work(self, kind: JobKind) -> None:
        assert list(kind.plan(_reader(), _params(kind)))

    def test_every_chunk_carries_at_least_one_task(self, kind: JobKind) -> None:
        """An empty chunk would block progress: it would consume a turn without advancing."""
        assert all(chunk.task_count > 0 for chunk in kind.plan(_reader(), _params(kind)))

    def test_planning_twice_gives_the_same_work(self, kind: JobKind) -> None:
        """Planning must be reproducible: a job replanned after an outage must not describe
        work different from the one already partly executed."""
        first = [(c.payload, c.task_count) for c in kind.plan(_reader(), _params(kind))]
        second = [(c.payload, c.task_count) for c in kind.plan(_reader(), _params(kind))]

        assert first == second

    def test_the_payload_is_an_object(self, kind: JobKind) -> None:
        """The schema constrains payloads to objects; a scalar would be refused by the database."""
        assert all(isinstance(chunk.payload, dict) for chunk in kind.plan(_reader(), _params(kind)))


class TestExecution:
    def test_it_processes_every_chunk(self, kind: JobKind) -> None:
        params = _params(kind)

        for chunk in kind.plan(_reader(), params):
            kind.process(_reader(_Target()), chunk.payload, params)

    def test_its_outcome_accounts_for_every_task(self, kind: JobKind) -> None:
        """The engine refuses an outcome that does not add up; better to learn it here than in production."""
        params = _params(kind)

        for chunk in kind.plan(_reader(), params):
            result = kind.process(_reader(_Target()), chunk.payload, params)
            assert kind.outcome(result, chunk.payload, chunk.task_count).total == chunk.task_count

    def test_writing_twice_changes_nothing(self, kind: JobKind, asked: list[Any]) -> None:
        """Idempotence, required of all: results go to LanceDB and progress to PostgreSQL, so a worker that
        dies between the two redoes the chunk — all its work, whatever it listed as processed."""
        target = _Target()
        outcomes = _execute(kind, target, "job-1")
        first, requests = (len(target.rows), target.snapshot()), list(asked)

        assert _execute(kind, target, "job-1") == outcomes

        assert (len(target.rows), target.snapshot()) == first
        assert asked == requests * 2

    def test_a_later_job_adds_its_annotations_beside(self, kind: JobKind) -> None:
        """Of another model, when the kind runs one: what the first job wrote stays as it is, and the
        second's comes beside, for a person to compare."""
        target = _Target()
        drawn = len(target.annotations())
        _execute(kind, target, "job-1")
        first = target.annotations()

        model = {"model": OTHER_MODELS[kind.name]} if kind.name in OTHER_MODELS else {}
        _execute(kind, target, "job-2", params=_params(kind, **model))

        after = target.annotations()
        assert {row: content for row, content in after.items() if row in first} == first
        assert len(after) - len(first) == len(first) - drawn

    def test_a_later_job_that_asks_the_same_asks_nothing_and_writes_nothing(
        self, kind: JobKind, asked: list[Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A model would propose again what a person is already comparing (JOB-161). Nor does the job take the
        dataset's lock, which would refuse it during a person's save."""
        if not _proposes(kind):
            pytest.skip(f"'{kind.name}' proposes nothing a model found")
        target = _Target()
        _execute(kind, target, "job-1")
        before = target.snapshot()
        asked.clear()
        monkeypatch.setattr(target, "write_lock", lambda: pytest.fail("the lock was taken with nothing to write"))

        outcomes = _execute(kind, target, "job-2")

        assert {(outcome.produced, len(outcome.quarantined)) for outcome in outcomes} == {(0, 0)}
        assert (asked, target.snapshot()) == ([], before)

    @pytest.mark.parametrize("name", ["embeddings", "statistics"])
    def test_a_later_job_computes_again_what_is_derived(self, name: str, asked: list[Any]) -> None:
        """It is no proposal, and what it derives from may have changed: no job lists it as processed."""
        kind, target = _registered(name), _Target()
        first = _execute(kind, target, "job-1")
        requests = list(asked)

        assert _execute(kind, target, "job-2") == first

        assert {outcome.skipped for outcome in first} == {0}
        assert asked == requests * 2
        assert target.history.rows == set()

    @pytest.mark.parametrize("dies_in", ["add", "record_processed"])
    def test_a_worker_that_dies_while_it_writes_lists_nothing_as_processed(
        self, kind: JobKind, dies_in: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The rows come first. Listed before them, what was never written would be skipped by every later job."""
        died: list[str] = []

        def dies(*_args: Any, **_kwargs: Any) -> None:
            died.append(dies_in)
            raise RuntimeError("the worker died")

        once, interrupted = _Target(), _Target()
        _execute(kind, once, "job-1")
        with monkeypatch.context() as dying, suppress(RuntimeError):
            dying.setattr(JobWriter, dies_in, dies)
            _execute(kind, interrupted, "job-1")
        if not died:
            assert not _proposes(kind), f"'{kind.name}' proposes without calling `{dies_in}`"
            pytest.skip(f"'{kind.name}' does not call `{dies_in}`: no worker dies there")
        assert not interrupted.history.rows

        _execute(kind, interrupted, "job-1")

        assert interrupted.snapshot() == once.snapshot()

    def test_two_jobs_that_ask_the_same_at_once_each_write_what_they_found(
        self, kind: JobKind, asked: list[Any]
    ) -> None:
        """Neither could know of the other's. A third, later, finds that it was asked."""
        proposes = _proposes(kind)
        target, params = _Target(), _params(kind)
        drawn = len(target.annotations())
        jobs = {job_id: _plan_and_prepare(kind, target, job_id, params) for job_id in ("job-1", "job-2")}
        found = {
            job_id: [kind.process(_reader(target, job_id), chunk.payload, params) for chunk in chunks]
            for job_id, chunks in jobs.items()
        }
        for job_id, chunks in jobs.items():
            for chunk, result in zip(chunks, found[job_id], strict=True):
                writer = _writer(kind, target, job_id, params)
                kind.write(writer, result, chunk.payload, params)
                target.history.record(writer)
        alone = _Target()
        _execute(kind, alone, "job-1")
        assert len(target.annotations()) - drawn == 2 * (len(alone.annotations()) - drawn)
        if proposes:
            before = target.snapshot()
            asked.clear()

            _execute(kind, target, "job-3")

            assert (asked, target.snapshot()) == ([], before)

    def test_a_later_job_computes_derived_data_again_in_place(self, kind: JobKind) -> None:
        """A vector or a statistic is no proposal: two of one thing would both be found, or counted."""
        target = _Target()
        _execute(kind, target, "job-1")
        first = [row for row in target.snapshot() if _is_derived(row[0])]

        _execute(kind, target, "job-2")

        assert [row for row in target.snapshot() if _is_derived(row[0])] == first

    def test_an_entity_deleted_meanwhile_gets_nothing(self, kind: JobKind) -> None:
        """`process` runs outside the write lock: what a person deleted since is no longer there to name."""
        target = _Target()
        params = _params(kind)
        chunks = _plan_and_prepare(kind, target, "job-1", params)
        results = [kind.process(_reader(target), chunk.payload, params) for chunk in chunks]
        target.tables["entities"].clear()

        for chunk, result in zip(chunks, results, strict=True):
            kind.write(_writer(kind, target, "job-1", params), result, chunk.payload, params)

        written = [row for name, row in target.rows.items() if not _is_derived(name.split("/")[0])]
        assert {getattr(row, "entity_id", "") for row in written} - {""} <= set(target.tables["entities"])

    def test_a_job_with_default_parameters_leaves_a_persons_rows_as_they_were(self, kind: JobKind) -> None:
        """A kind may read what a person drew, never delete or rewrite it.

        Compared with what was drawn, not with a previous run: every run would delete a person's
        row alike, so two runs would agree.
        """
        target = _Target()

        _execute(kind, target, "job-1")

        assert target.altered_seeds() == []

    def test_every_annotation_says_where_it_came_from(self, kind: JobKind) -> None:
        """Provenance is required of annotations, not of every output.

        An embedding carries none, and that is consistent: nobody reviews it, and the model
        that produced it is described once for the whole table rather than on every row. The
        contract therefore checks that what *can* carry a provenance carries a correct one.
        """
        target = _Target()

        _execute(kind, target, "job-1")

        assert target.rows, "a kind that writes must write something with this example"
        for row in target.rows.values():
            if not hasattr(row, "source_name"):
                continue
            assert row.source_name == kind.name
            assert row.source_type == kind.source_type

    def test_a_kind_can_be_told_to_write_nothing(self, kind: JobKind) -> None:
        """Some kinds know how to stay quiet — a statistic, a dry run. Those that do not are
        ignored here: it is a capability, not an obligation of the contract."""
        if kind.name not in QUIET_EXAMPLES:
            pytest.skip(f"'{kind.name}' has no quiet mode")
        params = kind.validate_params(QUIET_EXAMPLES[kind.name])
        target = _Target()

        for chunk in kind.plan(_reader(), params):
            writer = JobWriter(lambda: target, kind.name, "job-1", kind.source_type)
            kind.write(writer, kind.process(_reader(target), chunk.payload, params), chunk.payload, params)

        assert target.rows == {}


DATASET_ID = "contract"


def _stored(schema: type[BaseModel], rows: Iterable[_Row]) -> list[Any]:
    """The stand-ins of a table's rows, of the schema the table holds."""
    return [
        schema.model_validate({name: vars(row)[name] for name in schema.model_fields if name in vars(row)})
        for row in rows
    ]


@pytest.fixture(scope="module")
def dataset_on_disk(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The contract's dataset as LanceDB holds it: its records, its media and what a person drew."""
    views: dict[str, Any] = {"image": Image, "video": SequenceFrame}
    info = DatasetInfo(id=DATASET_ID, name="Contract", record=Record, views=views)
    dataset = Dataset.create(tmp_path_factory.mktemp("contract") / DATASET_ID, info)
    records = [f"rec-{n}" for n in range(CONTRACT_RECORDS)] + [f"vid-{n}" for n in range(CONTRACT_VIDEOS)]
    # The fake kind writes as if its tasks were records.
    records += [f"task-{n}" for n in range(CONTRACT_EXAMPLES["fake"]["task_count"])]
    dataset.add_data("records", [Record(id=record_id) for record_id in records])
    dataset.add_data("images", _stored(Image, _Source().get_data("images")))
    dataset.add_data("sequence_frames", _stored(SequenceFrame, _frames().values()))
    for table in ("entities", "bboxes"):
        dataset.add_data(table, list(_seeded_prompts()[table].values()))
    return dataset.path


@pytest.fixture
def library(tmp_path: Path, dataset_on_disk: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A library holding the contract's dataset, which no worker has opened."""
    monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
    shutil.copytree(dataset_on_disk, tmp_path / "library" / DATASET_ID)
    return tmp_path / "library"


@pytest.fixture
def older(library: Path, dataset_on_disk: Path, drop_tables: Callable[..., None]) -> Callable[[set[str]], None]:
    """Make the library's dataset a new one that lacks these tables, as an older Pixano made it."""

    def replace_dataset(lacking: set[str]) -> None:
        shutil.rmtree(library / DATASET_ID)
        shutil.copytree(dataset_on_disk, library / DATASET_ID)
        runner._open_datasets.clear()
        families = [family for family in FAMILIES_OF_EVERY_DATASET if family.table_name in lacking]
        drop_tables(library / DATASET_ID, *(family.slot_name for family in families))

    return replace_dataset


class TestTheTablesOfADataset:
    """A job creates none but its model's embeddings, adds no column but those it may, and refuses a dataset
    that lacks a table it writes into (JOB-162). Each kind runs as the runner runs it, on a real dataset."""

    MEDIA = MediaResolver("/medias", "/medias")

    def _plan(self, kind: JobKind, library: Path) -> list[Chunk]:
        params = _params(kind)
        return runner._plan_and_prepare(kind, library, DATASET_ID, self.MEDIA, "job-1", params, threading.Event())

    def _work(self, kind: JobKind, library: Path, chunks: list[Chunk]) -> None:
        """Every chunk, then the closing step, on the dataset reopened."""
        params, history = _params(kind), History()
        for chunk in chunks:
            lookup = history.lookup("job-1")
            reader = runner._reader_for(library, DATASET_ID, self.MEDIA, job_id="job-1", history=lookup)
            result = kind.process(reader, chunk.payload, params)
            writer = runner._writer_for(library, DATASET_ID, kind, "job-1", params)
            kind.write(writer, result, chunk.payload, params)
            history.record(writer)
        if kind.finalizes:
            runner._reopen_dataset(library, DATASET_ID)
            reader = runner._reader_for(library, DATASET_ID, self.MEDIA)
            kind.finalize(reader, runner._writer_for(library, DATASET_ID, kind, "job-1", params), params)

    def _written(self, kind: JobKind, library: Path) -> set[str]:
        """The tables a kind writes into, seen from what its job changes: a new kind has nothing to tell."""
        before = self._versions(library)
        self._work(kind, library, self._plan(kind, library))
        return {table for table, version in self._versions(library).items() if before.get(table) != version}

    @staticmethod
    def _versions(library: Path) -> dict[str, int]:
        """The version of each table, which any write changes."""
        dataset = Dataset(library / DATASET_ID)
        return {table: dataset.open_table(table).version for table in dataset.info.tables}

    @staticmethod
    def _tables(library: Path) -> tuple[dict[str, set[str]], set[str]]:
        """The tables on disk, each with its columns, and those `info.json` declares."""
        path = library / DATASET_ID
        database = lancedb.connect(path / "db")
        on_disk = {table.stem: set(database.open_table(table.stem).schema.names) for table in path.glob("db/*.lance")}
        return on_disk, set(DatasetInfo.from_json(path / "info.json").tables)

    @staticmethod
    def _files(library: Path) -> dict[Path, tuple[int, int, int]]:
        """What a write changes, for every file of the dataset: its inode, its modification time and its size."""
        stats = {path: path.stat() for path in (library / DATASET_ID).rglob("*") if path.is_file()}
        return {path: (stat.st_ino, stat.st_mtime_ns, stat.st_size) for path, stat in stats.items()}

    def test_a_job_adds_to_them_only_what_it_may(
        self, kind: JobKind, library: Path, older: Callable[[set[str]], None]
    ) -> None:
        """On a dataset that holds those the job needs, and lacks every other."""
        older(set(TABLES_OF_EVERY_DATASET) - self._written(kind, library) - set(_seeded_prompts()))
        before, declared = self._tables(library)

        self._work(kind, library, self._plan(kind, library))

        after, declared_after = self._tables(library)
        created = [table for table in after if table not in before]
        assert [is_embeddings_table(table) for table in created] == ([True] if kind.name == "embeddings" else [])
        assert declared_after == declared
        added = {table: after[table] - columns for table, columns in before.items() if after[table] != columns}
        assert added == ADDED_COLUMNS.get(kind.name, {})

    def test_a_dataset_that_lacks_one_the_job_writes_into_is_refused_and_left_as_it_is(
        self, kind: JobKind, library: Path, older: Callable[[set[str]], None]
    ) -> None:
        needed = self._written(kind, library) & set(TABLES_OF_EVERY_DATASET)
        assert needed or kind.name == "embeddings"
        for table in needed:
            older({table})
            before = self._files(library)

            with pytest.raises(ValueError, match=f"no '{table}' table"):
                self._plan(kind, library)

            assert self._files(library) == before

    def test_a_restart_is_advised_only_for_the_tables_it_creates(self) -> None:
        kind = _registered("fake")

        with pytest.raises(ValueError, match="this dataset has no 'toy' table$"):
            list(kind.plan(_reader(), _params(kind, write_to="toy")))

    def test_a_worker_that_opened_the_dataset_before_its_tables_writes_into_them(
        self, kind: JobKind, library: Path, older: Callable[[set[str]], None], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A worker keeps the datasets it opens. Pixano starts and creates the tables, another worker plans
        the job, and this one runs its chunks."""
        created = set(TABLES_OF_EVERY_DATASET) - set(_seeded_prompts())
        older(created)
        assert created.isdisjoint(runner._open_dataset(library, DATASET_ID).info.tables)
        create_missing_tables(library)
        with monkeypatch.context() as another_worker:
            another_worker.setattr(runner, "_open_datasets", OrderedDict())
            chunks = self._plan(kind, library)
        before = self._versions(library)

        self._work(kind, library, chunks)

        assert self._versions(library) != before


class TestTheDoubles:
    """What the contract's stand-ins must do for the kinds' own paths to run through them."""

    @pytest.mark.parametrize(("name", "parameter"), CONFIRMED)
    def test_a_destructive_parameter_finds_what_a_previous_run_left(self, name: str, parameter: str) -> None:
        """A destructive branch reaches the rows through the doubles — a dropped table for the
        vectors — or its idempotence would be checked on nothing."""
        kind = _registered(name)
        target = _Target()
        _execute(kind, target, "job-1")
        left = target.snapshot()

        _plan_and_prepare(kind, target, "job-2", _confirmed(kind, parameter))

        assert target.snapshot() != left


class TestRegistry:
    def test_every_registered_kind_is_covered(self) -> None:
        """The contract's safeguard: a kind added without an example fails the suite."""
        assert set(REGISTRY.names()) <= set(CONTRACT_EXAMPLES)

    def test_two_kinds_cannot_share_a_name(self) -> None:
        from pixano_worker.kinds import FakeKind, Registry

        registry = Registry()
        registry.register(FakeKind())

        with pytest.raises(ValueError, match="already registered"):
            registry.register(FakeKind())


class TestProvenanceParameters:
    """What the provenance records of a job's parameters."""

    def test_a_selection_is_not_copied_into_every_row(self) -> None:
        """Ten thousand ids made 260 kB of metadata on each labelled row."""
        from pixano_worker.kinds import LabelKind

        kind = LabelKind()
        params = kind.validate_params({"record_ids": [f"r{n}" for n in range(10_000)], "label": "cat"})

        assert "record_ids" not in kind.provenance_params(params)

    def test_a_parameter_json_cannot_hold_is_recorded_as_json(self) -> None:
        """A path, an enum or a date must not fail the chunk at write time."""
        from datetime import date
        from pathlib import Path

        from pixano_worker.kinds import FakeKind, JobParams

        class _Params(JobParams):
            where: Path
            since: date

        recorded = FakeKind.provenance_params(FakeKind(), _Params(where=Path("/a"), since=date(2026, 1, 2)))

        assert json.dumps(recorded) == '{"where": "/a", "since": "2026-01-02"}'
