# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests of the writing of job results: a job only adds, and a chunk run again adds nothing twice."""

import hashlib
import json
import re
import shutil
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, nullcontext
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from conftest import rows_of
from lancedb.table import LanceTable
from pixano_worker.history import DatasetKey, Processed
from pixano_worker.media import MediaResolver
from pixano_worker.reader import JobReader
from pixano_worker.writer import (
    JobWriter,
    ModelIdentity,
    derive_id,
    derive_request_id,
    derive_row_id,
    is_a_persons_work,
)

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.embedding_spaces import AmbiguousModelError, EmbeddingSpaces
from pixano.datasets.io.testing import catalogue_of, create_dataset, open_dataset
from pixano.datasets.utils.errors import DatasetAccessError, DatasetBusyError, DatasetReplacedError
from pixano.schemas import Record
from pixano.statistics.definitions import StatisticChoices, StatisticLevel, StatisticMeasure, define_statistic
from pixano.utils.python import IDS_PER_QUERY


class _Vector:
    """An embedding row, for the stand-in."""

    def __init__(self, id: str, record_id: str, vector: Any, view_id: str = "") -> None:
        self.id, self.record_id, self.view_id, self.vector = id, record_id, view_id, vector


class _FakeRow:
    """Any row, with the identifier the writer sets on it."""

    def __init__(self, payload: str) -> None:
        self.id = ""
        self.payload = payload


# When a dataset that takes the place of another was created.
LATER = "2099-01-01T00:00:00+00:00"


class _FakeDataset:
    """An in-memory dataset, which behaves like LanceDB on the operations the writer uses."""

    def __init__(self) -> None:
        self.compactions: list[str] = []
        self.tables: dict[str, dict[str, Any]] = {}
        self.info = SimpleNamespace(tables={})
        # The embeddings spaces, kept by the real description: the stand-in decides nothing of its own.
        self.spaces = EmbeddingSpaces()

    def write_lock(self) -> AbstractContextManager[None]:
        return nullcontext()

    def add_missing_data(self, table_name: str, data: list[Any]) -> list[Any]:
        table = self.tables.setdefault(table_name, {})
        missing = [row for row in data if row.id not in table]
        table.update({row.id: row for row in missing})
        return missing

    def delete_data(self, table_name: str, ids: list[str]) -> None:
        raise NotImplementedError("only a statistics job deletes rows: those of objects that are gone")

    def get_data(self, table_name: str, *, where: str) -> list[Any]:
        raise NotImplementedError("these rows name no object for the writer to look for")

    def open_table(self, name: str) -> Any:
        self.compactions.append(name)
        return SimpleNamespace(optimize=lambda **_kwargs: None)

    def table_to_maintain(self, name: str) -> Any:
        return nullcontext(self.open_table(name))

    # The statistics the writer writes are tested on a real dataset (test_statistics.py): these
    # stand in for the protocol only.
    def ensure_statistic_columns(self, level: Any, columns: dict[str, str]) -> str:
        raise NotImplementedError

    def write_statistic_values(self, level: Any, rows: list[dict[str, Any]], columns: dict[str, str]) -> list[str]:
        raise NotImplementedError

    def record_computed_statistics(self, computed: list[Any]) -> None:
        raise NotImplementedError

    def record_embedding_spaces(self) -> list[dict[str, Any]]:
        return [space.as_document() for space in self.spaces.spaces]

    def upsert_record_embeddings(
        self, model_id: str, checkpoint: str, rows: list[dict[str, Any]], *, index_type: str = "IVF_PQ"
    ) -> dict[str, Any]:
        dim = len(rows[0]["vector"])
        space = self.spaces.matching(model_id, checkpoint, dim, strict=True)
        if space is not None and space.dim != dim:
            raise DatasetAccessError(f"embeddings of model '{model_id}' of dimension {space.dim}, not {dim}")
        if space is None:
            space = self.spaces.new_space(model_id, checkpoint, dim, index_type=index_type)
            self.spaces = self.spaces.with_space(space)
            self.tables.setdefault(space.table, {})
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
        # The vectors go with their table, as in LanceDB.
        self.tables.pop(space.table, None)
        return emptied.as_document()

    def record_embedding_space(self, model: str | None = None) -> dict[str, Any] | None:
        space = self.spaces.find(model)
        return space.as_document() if space is not None else None

    def ensure_entity_text_field(self, name: str) -> None:
        self.entity_fields: set[str] = {*getattr(self, "entity_fields", set()), name}

    def payloads(self, table_name: str) -> list[str]:
        """What a table's rows hold, whatever the order they were written in."""
        return sorted(row.payload for row in self.tables.get(table_name, {}).values())


def _space(dataset: Any, model: str) -> dict[str, Any]:
    """The space of a model the test wrote the vectors of."""
    space = dataset.record_embedding_space(model)
    assert space is not None, f"no embeddings of {model}"
    return space


@pytest.fixture
def dataset() -> _FakeDataset:
    return _FakeDataset()


def _writer(dataset: _FakeDataset, job_id: str = "job-1") -> JobWriter:
    return JobWriter(lambda: dataset, kind="fake", job_id=job_id)


class TestIdentifiers:
    def test_an_embedding_keeps_the_identifier_it_is_stored_under(self) -> None:
        """Datasets hold vectors under these: derived otherwise, every one would be written a second time."""
        assert derive_id("embeddings", "v-r1") == "e74597c7ec10038e-0"
        assert derive_id("embeddings", "img-0") == "8fc3820114f4ec86-0"

    def test_a_row_run_again_keeps_its_identifier(self) -> None:
        assert derive_row_id("job-1", "img-1", 0) == derive_row_id("job-1", "img-1", 0)

    @pytest.mark.parametrize(
        "other", [("job-2", "img-1", 0), ("job-1", "img-2", 0), ("job-1", "img-1", 1)], ids=["job", "key", "rank"]
    )
    def test_another_job_key_or_rank_is_another_row(self, other: tuple[str, str, int]) -> None:
        assert derive_row_id("job-1", "img-1", 0) != derive_row_id(*other)

    def test_an_identifier_given_as_a_rank_is_digested(self) -> None:
        """A mask's box, which an import may have given any character, and any length."""
        box_id = "l'été/☀ \n" * 100

        row_id = derive_row_id("job-1", "img-1", box_id)

        assert re.fullmatch("[0-9a-f]{16}-[0-9a-f]{16}", row_id)
        assert row_id != derive_row_id("job-1", "img-1", f"{box_id}2")

    def test_what_is_asked_about_a_key_keeps_the_identifier_it_is_listed_under(self) -> None:
        """The history of the runs keeps what was processed under these: derived otherwise, every job would run
        once more."""
        asked = derive_request_id("segmentation", {"model": "sam", "media": ["image"]}, "img-1", ["e1", 0.5])

        assert asked == derive_request_id("segmentation", {"media": ["image"], "model": "sam"}, "img-1", ["e1", 0.5])
        assert asked == "767617292884cbdd"

    @pytest.mark.parametrize(
        "other",
        [
            ("tracking", {"model": "sam"}, "img-1", None),
            ("segmentation", {"model": "sam2"}, "img-1", None),
            ("segmentation", {"model": "sam"}, "img-2", None),
            ("segmentation", {"model": "sam"}, "img-1", ["e1"]),
        ],
        ids=["kind", "parameter", "key", "prompt"],
    )
    def test_another_kind_parameter_key_or_prompt_asks_another_thing(self, other: tuple[Any, ...]) -> None:
        assert derive_request_id("segmentation", {"model": "sam"}, "img-1") != derive_request_id(*other)


class TestAdding:
    """The same chunk run twice, and the jobs after it."""

    def test_a_chunk_run_again_adds_nothing(self, dataset: _FakeDataset) -> None:
        first = _writer(dataset).add("toy", "item-1", [_FakeRow("a"), _FakeRow("b")])

        again = _writer(dataset).add("toy", "item-1", [_FakeRow("a"), _FakeRow("b")])

        assert (len(first), again) == (2, [])
        assert dataset.payloads("toy") == ["a", "b"]

    def test_a_row_an_earlier_attempt_wrote_is_not_written_over(self, dataset: _FakeDataset) -> None:
        (written,) = _writer(dataset).add("toy", "item-1", [_FakeRow("a")])
        dataset.tables["toy"][written].payload = "a, as a person left it"

        _writer(dataset).add("toy", "item-1", [_FakeRow("a")])

        assert dataset.payloads("toy") == ["a, as a person left it"]

    def test_another_job_adds_beside(self, dataset: _FakeDataset) -> None:
        """Even of the same kind: a person compares what both found."""
        _writer(dataset, "job-1").add("toy", "item-1", [_FakeRow("a"), _FakeRow("b")])

        _writer(dataset, "job-2").add("toy", "item-1", [_FakeRow("a")])

        assert dataset.payloads("toy") == ["a", "a", "b"]

    def test_a_job_that_finds_nothing_leaves_what_the_others_found(self, dataset: _FakeDataset) -> None:
        _writer(dataset, "job-1").add("toy", "item-1", [_FakeRow("a")])

        assert _writer(dataset, "job-2").add("toy", "item-1", []) == []

        assert dataset.payloads("toy") == ["a"]

    def test_finding_nothing_takes_no_lock(self, dataset: _FakeDataset, monkeypatch: pytest.MonkeyPatch) -> None:
        """The dataset's lock never waits: taken for nothing, it would refuse the chunk during a person's save."""

        def taken() -> AbstractContextManager[None]:
            raise AssertionError("the dataset's lock was taken with nothing to write")

        monkeypatch.setattr(dataset, "write_lock", taken)

        assert _writer(dataset).add("toy", "item-1", []) == []


@pytest.mark.parametrize(
    ("source_type", "review_status", "a_persons"),
    [
        ("human", "", True),
        ("ground_truth", "", True),
        ("other", "", True),
        ("", "", True),
        ("model", "accepted", True),
        ("model", "pending", False),
        ("model", "", False),
    ],
)
def test_a_persons_work_is_what_no_model_made_or_a_person_accepted(
    source_type: str, review_status: str, a_persons: bool
) -> None:
    """What a track follows when it is not told what to, and what prompts it first."""
    row = SimpleNamespace(source_type=source_type, review_status=review_status)

    assert is_a_persons_work(row) is a_persons


class TestProvenance:
    """No job output must land in a dataset without knowing where it came from."""

    def test_names_the_kind_and_the_job(self, dataset: _FakeDataset) -> None:
        provenance = JobWriter(lambda: dataset, "fake", "job-42", "other").provenance()

        assert provenance["source_type"] == "other"
        assert provenance["source_name"] == "fake"
        assert json.loads(provenance["source_metadata"])["job_id"] == "job-42"

    def test_is_self_contained(self, dataset: _FakeDataset) -> None:
        """Jobs are cleaned by truncation, so the row must say by itself how it was made."""
        writer = JobWriter(
            lambda: dataset,
            "detection",
            "job-42",
            "model",
            params={"model": "yolo", "threshold": 0.4},
            model=ModelIdentity("yolo", "yolov8n.pt"),
        )

        metadata = json.loads(writer.provenance()["source_metadata"])

        assert metadata == {
            "job_id": "job-42",
            "kind": "detection",
            "model": "yolo",
            "model_version": "yolov8n.pt",
            "params": {"model": "yolo", "threshold": 0.4},
        }

    def test_only_a_model_output_is_to_be_reviewed(self, dataset: _FakeDataset) -> None:
        """A demonstration kind's rows, like a human's, carry no review status."""
        assert JobWriter(lambda: dataset, "detection", "j", "model").provenance()["review_status"] == "pending"
        assert "review_status" not in JobWriter(lambda: dataset, "label", "j", "other").provenance()

    def test_says_nothing_about_a_model_it_does_not_know(self, dataset: _FakeDataset) -> None:
        """A kind without a model, or a server that gives no version: the keys are absent, not null."""
        without_version = JobWriter(lambda: dataset, "k", "j", model=ModelIdentity("clip")).provenance()
        without_model = JobWriter(lambda: dataset, "k", "j").provenance()

        assert json.loads(without_version["source_metadata"]) == {"job_id": "j", "kind": "k", "model": "clip"}
        assert "model" not in json.loads(without_model["source_metadata"])


class TestAgainstRealLance:
    """The previous tests go through a stand-in; these write into a real LanceDB.

    The stand-in reproduces the operations the writer uses, but not Pixano's integrity
    checks — and those are what revealed that a job output cannot invent the records it
    attaches to.
    """

    @pytest.fixture
    def toy(self, tmp_path):
        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas.annotations.classification import Classification
        from pixano.schemas.records import Record

        dataset = create_dataset(
            tmp_path / "toy",
            DatasetInfo(id="toy", name="Toy", record=Record, classification=Classification),
        )
        dataset.add_data("records", [Record(id=f"task-{n}") for n in range(60)])
        return dataset

    @staticmethod
    def _run(toy, job_id: str, task_count: int) -> None:
        from pixano_worker.kinds import FakeKind, FakeParams

        kind = FakeKind()
        params = FakeParams(task_count=task_count, chunk_size=20, seconds_per_task=0.0, write_to="classifications")
        reader = JobReader(lambda: toy, MediaResolver.unconfigured())
        for chunk in kind.plan(reader, params):
            writer = JobWriter(lambda: toy, kind.name, job_id, kind.source_type)
            kind.write(writer, kind.process(reader, chunk.payload, params), chunk.payload, params)

    @staticmethod
    def _fingerprint(toy) -> tuple[int, str]:
        rows = toy.get_data("classifications", limit=10_000)
        material = sorted((r.id, r.record_id, tuple(r.labels), r.source_name) for r in rows)
        return len(rows), hashlib.sha256(repr(material).encode()).hexdigest()

    def test_the_same_job_run_twice_writes_the_same_content(self, toy) -> None:
        """The same job run twice, against the real store."""
        self._run(toy, "job-1", 60)
        first = self._fingerprint(toy)

        self._run(toy, "job-1", 60)

        assert self._fingerprint(toy) == first

    def test_another_job_writes_rows_of_its_own(self, toy) -> None:
        self._run(toy, "job-1", 60)

        self._run(toy, "job-2", 60)

        rows = toy.get_data("classifications", limit=None)
        jobs = [json.loads(row.source_metadata)["job_id"] for row in rows]
        assert (jobs.count("job-1"), jobs.count("job-2"), len({row.id for row in rows})) == (60, 60, 120)

    def test_every_row_says_where_it_came_from(self, toy) -> None:
        self._run(toy, "job-1", 20)

        rows = toy.get_data("classifications", limit=100)
        assert rows
        for row in rows:
            assert row.source_name == "fake"
            assert json.loads(row.source_metadata)["job_id"] == "job-1"

    def test_a_kind_that_runs_no_model_does_not_claim_to(self, toy) -> None:
        """`model` would designate a prediction; this one is not one."""
        self._run(toy, "job-1", 20)

        assert toy.get_data("classifications", limit=1)[0].source_type == "other"

    def test_it_cannot_write_into_a_dataset_it_was_not_built_for(self, toy, tmp_path) -> None:
        """The guard is structural, and is worth more than a naming convention.

        Table names are canonical in Pixano, so "a toy table" does not exist. But a real
        dataset does not have the records this kind invents, and the integrity check refuses
        the output rather than letting it settle in.
        """
        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas.annotations.classification import Classification
        from pixano.schemas.records import Record

        other = create_dataset(
            tmp_path / "other",
            DatasetInfo(id="other", name="Other", record=Record, classification=Classification),
        )
        other.add_data("records", [Record(id="a-real-image")])

        with pytest.raises(Exception):
            self._run(other, "job-1", 20)

    def test_a_kind_declares_what_it_produces(self, dataset: _FakeDataset) -> None:
        """The vocabulary is that of the schemas: model, human, ground_truth, other.

        Writing "job" there would be refused, and so much the better — what matters to a
        reviewer is knowing whether an annotation comes from a model, not which cog wrote it.
        """
        assert JobWriter(lambda: dataset, "embeddings", "j", "model").provenance()["source_type"] == "model"


# A mask on the scene's image, which is not square, like every image of these fixtures: two rows,
# three columns, the left column empty and the two right ones full, as pycocotools encodes it.
MASK_SIZE = [2, 3]
MASK_COUNTS = b"24"


class TestDetectedObjects:
    """A detected box comes with the object it names, in the entities table."""

    @pytest.fixture
    def scene(self, tmp_path):
        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas import BBox, CompressedRLE, Entity, Image, Record

        dataset = create_dataset(
            tmp_path / "scene",
            DatasetInfo(
                id="scene",
                name="Scene",
                record=Record,
                entity=Entity,
                bbox=BBox,
                mask=CompressedRLE,
                views={"image": Image},
            ),
        )
        dataset.add_records({"records": [Record(id="r1")]})
        return dataset

    @staticmethod
    def _as_a_person(scene):
        """The dataset as the application opens it: an instance of its own, whose writes the worker's
        handles do not see."""
        return open_dataset(scene.path)

    @staticmethod
    def _detect(scene, classes: list[str], job_id: str = "job-1", model: str = "yolo") -> list[str]:
        from pixano.schemas import BBox

        writer = JobWriter(lambda: scene, "detection", job_id, "model", model=ModelIdentity(model))
        field = writer.ensure_label_field()
        boxes = [
            BBox(
                id="",
                record_id="r1",
                view_id="v1",
                coords=[0.1, 0.1, 0.2, 0.2],
                format="xywh",
                is_normalized=True,
                **writer.provenance(),
            )
            for _ in classes
        ]
        entities = [writer.table_schema("entities")(id="", record_id="r1", **{field: name}) for name in classes]
        return writer.add("bboxes", "v1", boxes, entities)

    @staticmethod
    def _segment(scene, entity_ids: list[str]) -> list[str]:
        """What a segmentation writes: one mask per detected box, ranked by the box, which shares its object's id."""
        writer = JobWriter(lambda: scene, "segmentation", "job-seg", "model", model=ModelIdentity("sam"))
        schema = writer.table_schema("masks")
        masks = [
            schema(
                id="",
                record_id="r1",
                view_id="v1",
                entity_id=entity_id,
                size=MASK_SIZE,
                counts=MASK_COUNTS,
                **writer.provenance(),
            )
            for entity_id in entity_ids
        ]
        return writer.add("masks", "v1", masks, ranks=entity_ids)

    def _objects(self, scene) -> dict[str, tuple[str, str]]:
        """Each box's class, through the entity it points to, and its review status."""
        stored = self._as_a_person(scene)
        entities = {entity.id: entity.category for entity in stored.get_data("entities", limit=None)}
        return {box.id: (entities[box.entity_id], box.review_status) for box in stored.get_data("bboxes", limit=None)}

    def _masks(self, scene) -> list[str]:
        """The object of each mask."""
        return sorted(mask.entity_id for mask in self._as_a_person(scene).get_data("masks", limit=None))

    def test_a_dataset_whose_entities_hold_no_class_gains_one(self, scene) -> None:
        """nuScenes, a dataset imported with boxes only: entities are bare identifiers until a detection names them."""
        from pixano.schemas import label_field_of

        assert label_field_of(scene.info.entity) is None

        self._detect(scene, ["cat"])

        assert label_field_of(scene.info.entity) == "category"

    def test_each_box_points_to_an_entity_that_names_its_class(self, scene) -> None:
        written = self._detect(scene, ["cat", "dog"])

        assert self._objects(scene) == {written[0]: ("cat", "pending"), written[1]: ("dog", "pending")}

    def test_one_entity_per_box_is_required(self, scene) -> None:
        writer = JobWriter(lambda: scene, "detection", "job-1", "model", model=ModelIdentity("yolo"))

        with pytest.raises(ValueError, match="1 entities for 0 rows"):
            writer.add("bboxes", "v1", [], [SimpleNamespace(id="")])

    @pytest.mark.parametrize("model", ["yolo", "another model"])
    def test_a_later_job_adds_beside_and_changes_nothing(self, scene, model: str) -> None:
        """Whatever wrote the rows before, and whatever was written on their objects since."""
        first = self._detect(scene, ["cat", "dog"])
        self._segment(scene, first)
        before = rows_of(scene.path)

        second = self._detect(scene, ["dog"], "job-2", model)

        after = rows_of(scene.path)
        assert set(first).isdisjoint(second)
        assert before <= after
        assert Counter(table for table, _ in after) == {"entities": 3, "bboxes": 3, "masks": 2}

    def test_a_chunk_run_again_leaves_a_persons_review_as_it_is(self, scene) -> None:
        """Run again after its worker died, or with its job: a person accepted a box in between, and
        gave another object a class."""
        first = self._detect(scene, ["cat", "dog"])
        person = self._as_a_person(scene)
        (box,) = person.get_data("bboxes", ids=[first[0]])
        person.update_data("bboxes", [box.model_copy(update={"review_status": "accepted"})])
        (dog,) = person.get_data("entities", ids=[first[1]])
        person.update_data("entities", [dog.model_copy(update={"category": "wolf"})])
        reviewed = rows_of(scene.path)

        assert self._detect(scene, ["cat", "dog"]) == []

        assert rows_of(scene.path) == reviewed

    def test_the_attempt_after_a_crash_adds_the_boxes_of_the_objects_it_left(
        self, scene, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The objects are written first, since their boxes name them: a worker that dies between the two
        leaves objects without a box, which the next attempt finds under the same identifiers."""
        add = scene.add_missing_data

        def dies_before_the_boxes(table_name: str, data: list[Any]) -> list[Any]:
            if table_name == "bboxes":
                raise RuntimeError("the worker died")
            return add(table_name, data)

        monkeypatch.setattr(scene, "add_missing_data", dies_before_the_boxes)
        with pytest.raises(RuntimeError, match="the worker died"):
            self._detect(scene, ["cat", "dog"])
        assert [table for table, _ in rows_of(scene.path)] == ["entities", "entities"]
        monkeypatch.undo()

        written = self._detect(scene, ["cat", "dog"])

        assert self._objects(scene) == {written[0]: ("cat", "pending"), written[1]: ("dog", "pending")}
        assert Counter(table for table, _ in rows_of(scene.path)) == {"entities": 2, "bboxes": 2}

    def test_a_chunk_run_again_brings_no_object_back(self, scene) -> None:
        """A person gave the box another object, and the one it left, named by nothing, was deleted: the
        box is there, so its first object is not for the chunk to add again."""
        (box_id,) = self._detect(scene, ["cat"])
        person = self._as_a_person(scene)
        person.add_data("entities", [person.info.entity(id="lynx", record_id="r1", category="lynx")])
        (box,) = person.get_data("bboxes", ids=[box_id])
        person.update_data("bboxes", [box.model_copy(update={"entity_id": "lynx", "review_status": "accepted"})])
        person.delete_data("entities", [box_id])

        assert self._detect(scene, ["cat"]) == []

        assert self._objects(scene) == {box_id: ("lynx", "accepted")}
        assert Counter(table for table, _ in rows_of(scene.path)) == {"entities": 1, "bboxes": 1}

    def test_an_object_deleted_meanwhile_gets_nothing_and_the_others_get_theirs(self, scene) -> None:
        """Deleted through the application, which the worker's open handles do not see: the row would name
        nothing, and the integrity check would fail the whole chunk on it."""
        cat, dog, cow = self._detect(scene, ["cat", "dog", "cow"])
        self._as_a_person(scene).delete_data("entities", [dog])

        assert len(self._segment(scene, [cat, dog, cow])) == 2

        assert self._masks(scene) == sorted([cat, cow])

    def test_a_write_naming_more_objects_than_a_query_takes_leaves_none_out(self, scene) -> None:
        objects = [f"o{n}" for n in range(IDS_PER_QUERY + 1)]
        scene.add_data("entities", [scene.info.entity(id=entity_id, record_id="r1") for entity_id in objects])

        assert len(self._segment(scene, objects)) == len(objects)

    def test_what_an_object_deleted_meanwhile_leaves_out_shifts_no_row(self, scene) -> None:
        """A write refused halfway is tried again: the same rows keep their identifiers, whatever was
        deleted between the two."""
        cat, dog, cow = self._detect(scene, ["cat", "dog", "cow"])
        self._segment(scene, [cat, dog, cow])
        person = self._as_a_person(scene)
        person.delete_data("masks", [mask.id for mask in person.get_data("masks") if mask.entity_id == dog])
        person.delete_data("entities", [dog])

        assert self._segment(scene, [cat, dog, cow]) == []

        assert self._masks(scene) == sorted([cat, cow])

    def test_a_dataset_someone_else_writes_refuses_the_whole_addition(self, scene, writing) -> None:
        """The runner tries the write again: nothing of it was written."""
        self._detect(scene, ["cat"])
        before = rows_of(scene.path)

        with writing(scene.path), pytest.raises(DatasetBusyError):
            self._detect(scene, ["dog"], "job-2")

        assert rows_of(scene.path) == before


class TestWhatWasProcessed:
    """A job lists what it processed, for the engine to record in the history of the runs (JOB-161, JOB-165)."""

    @pytest.fixture
    def scene(self, tmp_path):
        dataset = create_dataset(tmp_path / "library" / "scene", DatasetInfo(id="scene", name="Scene", record=Record))
        dataset.add_records({"records": [Record(id="r1"), Record(id="r2")]})
        return dataset

    @staticmethod
    def _writer(scene, kind: str = "detection") -> JobWriter:
        return JobWriter(lambda: scene, kind, "job-1", "model", model=ModelIdentity("yolo", "yolo26s.pt"))

    @staticmethod
    def _files(scene) -> list[tuple[str, int]]:
        """Every file of the dataset, with its size: a write to a Lance table adds some."""
        return sorted((str(path.relative_to(scene.path)), path.stat().st_size) for path in scene.path.rglob("*"))

    def test_the_list_names_the_dataset_by_its_identifier_and_creation_date_with_the_model(self, scene) -> None:
        """The dataset whose rows answer the requests, and the model a job planned before the history existed gets
        as its run."""
        writer = self._writer(scene)

        writer.record_processed({"b": ("r2", "v2"), "a": ("r1", "v1")})

        assert writer.listed == Processed(
            DatasetKey("scene", scene.info.creation_date), {"a": ("r1", "v1"), "b": ("r2", "v2")}, "yolo", "yolo26s.pt"
        )
        assert scene.info.creation_date

    def test_listing_writes_nothing_into_the_dataset(self, scene) -> None:
        """The engine records the list in PostgreSQL: the dataset gains no table, and no version of one."""
        before = self._files(scene)

        self._writer(scene).record_processed({"a": ("r1", "v1")})

        assert self._files(scene) == before

    def test_a_write_replayed_lists_each_request_once(self, scene) -> None:
        """Past a person's save, the runner tries the whole write again."""
        writer = self._writer(scene)

        writer.record_processed({"a": ("r1", "v1")})
        writer.record_processed({"a": ("r1", "v1"), "b": ("r2", "v2")})

        assert writer.listed is not None
        assert writer.listed.requests == {"a": ("r1", "v1"), "b": ("r2", "v2")}

    def test_nothing_listed_is_nothing_to_record(self, scene) -> None:
        writer = self._writer(scene)
        assert writer.listed is None

        writer.record_processed({})

        assert writer.listed is None

    @staticmethod
    def _masks(writer: JobWriter, *entity_ids: str) -> list[Any]:
        """A segmentation's masks on the first record's image, one on each of these objects."""
        schema = writer.table_schema("masks")
        return [
            schema(
                id="",
                record_id="r1",
                view_id="v1",
                entity_id=entity_id,
                size=MASK_SIZE,
                counts=MASK_COUNTS,
                **writer.provenance(),
            )
            for entity_id in entity_ids
        ]

    def test_a_request_whose_rows_name_an_object_deleted_meanwhile_is_left_out(self, scene) -> None:
        """`add` left those rows out: the dataset holds no answer to the request (JOB-85)."""
        scene.add_data("entities", [scene.info.entity(id="kept", record_id="r1")])
        scene.add_data("entities", [scene.info.entity(id="deleted", record_id="r1")])
        open_dataset(scene.path).delete_data("entities", ["deleted"])
        writer = self._writer(scene, "segmentation")
        writer.add("masks", "v1", self._masks(writer, "kept", "deleted"), ranks=["a", "b"])

        writer.record_processed(
            {"a": ("r1", "v1"), "b": ("r1", "v1"), "c": ("r1", "v1")}, {"a": "kept", "b": "deleted"}
        )

        assert writer.listed is not None
        assert list(writer.listed.requests) == ["a", "c"]

    def test_a_request_whose_object_is_deleted_once_its_rows_are_written_is_left_out(self, scene) -> None:
        """The rows were written, but name nothing any more: the dataset holds no answer to the request either
        (JOB-85). The listing reads it, under the dataset's lock, as `add` does."""
        scene.add_data("entities", [scene.info.entity(id="kept", record_id="r1")])
        scene.add_data("entities", [scene.info.entity(id="deleted", record_id="r1")])
        writer = self._writer(scene, "segmentation")
        writer.add("masks", "v1", self._masks(writer, "kept", "deleted"), ranks=["a", "b"])
        open_dataset(scene.path).delete_data("entities", ["deleted"])

        writer.record_processed({"a": ("r1", "v1"), "b": ("r1", "v1")}, {"a": "kept", "b": "deleted"})

        assert writer.listed is not None
        assert list(writer.listed.requests) == ["a"]

    def test_a_listing_made_again_withdraws_a_request_whose_object_was_deleted_since(self, scene) -> None:
        """A write replayed past a person's save lists again, maybe fewer keys: a request an earlier listing put on
        the list, whose object the save deleted, comes off it (JOB-85)."""
        scene.add_data("entities", [scene.info.entity(id="deleted", record_id="r1")])
        writer = self._writer(scene, "segmentation")
        writer.add("masks", "v1", self._masks(writer, "deleted"), ranks=["a"])
        writer.record_processed({"a": ("r1", "v1")}, {"a": "deleted"})
        open_dataset(scene.path).delete_data("entities", ["deleted"])

        writer.record_processed({"b": ("r2", "v2")})

        assert writer.listed is not None
        assert list(writer.listed.requests) == ["b"]

    @pytest.mark.parametrize("before", [True, False], ids=["before the write", "once it is written"])
    def test_a_request_whose_row_an_earlier_attempt_wrote_is_listed_by_the_object_that_row_names(
        self, scene, before: bool
    ) -> None:
        """A chunk run again adds no row its first attempt wrote. A person gave the box another object in between:
        the row given gets the old one, which the table's row names, and the request is listed by it. That object
        deleted, before the write or once it is written, leaves the request out (JOB-85)."""
        scene.add_data("entities", [scene.info.entity(id=entity_id, record_id="r1") for entity_id in ("old", "new")])
        first = self._writer(scene, "segmentation")
        first.add("masks", "v1", self._masks(first, "old"), ranks=["b1"])
        if before:
            open_dataset(scene.path).delete_data("entities", ["old"])
        writer = self._writer(scene, "segmentation")
        (again,) = self._masks(writer, "new")

        assert writer.add("masks", "v1", [again], ranks=["b1"]) == []
        if not before:
            open_dataset(scene.path).delete_data("entities", ["old"])
        writer.record_processed({"a": ("r1", "v1")}, {"a": again.entity_id})

        assert again.entity_id == "old"
        assert writer.listed is None

    def test_a_listing_a_save_refuses_the_lock_goes_by_what_add_found(
        self, scene, writing, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A segmentation's, whose masks name the objects of their boxes. When a person's save refuses the masks of a
        chunk's next image, the listing in the `finally` of its `write` still lists the masks written before: refused
        the dataset's lock, it reads nothing, and leaves out what `add` found deleted under it. Failing, it would hand
        the chunk back with none of them listed."""
        scene.add_data("entities", [scene.info.entity(id="kept", record_id="r1")])
        scene.add_data("entities", [scene.info.entity(id="deleted", record_id="r1")])
        open_dataset(scene.path).delete_data("entities", ["deleted"])
        writer = self._writer(scene, "segmentation")
        writer.add("masks", "v1", self._masks(writer, "kept", "deleted"), ranks=["a", "b"])
        monkeypatch.setattr(writer, "read", lambda *_args: pytest.fail("the listing read the dataset"))

        with writing(scene.path):
            writer.record_processed({"a": ("r1", "v1"), "b": ("r1", "v1")}, {"a": "kept", "b": "deleted"})

        assert writer.listed is not None
        assert list(writer.listed.requests) == ["a"]

    def test_a_listing_that_names_no_object_reads_nothing_and_takes_no_lock(
        self, scene, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A detection's, whose rows name only the objects it adds: it has nothing to read. It decides only on the
        objects the rows name (JOB-148): a record deleted since is no reason to leave a request out."""
        open_dataset(scene.path).delete_records(["r2"])
        writer = self._writer(scene)
        monkeypatch.setattr(scene, "write_lock", lambda: pytest.fail("the listing took the dataset's lock"))
        monkeypatch.setattr(writer, "read", lambda *_args: pytest.fail("the listing read the dataset"))

        writer.record_processed({"a": ("r1", "v1"), "b": ("r2", "v2")})

        assert writer.listed is not None
        assert list(writer.listed.requests) == ["a", "b"]

    def test_processing_nothing_takes_no_lock(self, scene, monkeypatch: pytest.MonkeyPatch) -> None:
        """As a write that found nothing: there is nothing to list, so nothing to read."""
        monkeypatch.setattr(scene, "write_lock", lambda: pytest.fail("the listing took the dataset's lock"))

        self._writer(scene, "segmentation").record_processed({}, {"a": "kept"})


class TestStatisticColumns:
    """A job gives the statistics tables the columns they lack (JOB-94)."""

    COUNT = define_statistic(
        StatisticChoices(level=StatisticLevel.RECORD, element="bbox", measure=StatisticMeasure.COUNT)
    )

    @pytest.fixture
    def path(self, tmp_path):
        return create_dataset(tmp_path / "counted", DatasetInfo(id="counted", name="Counted", record=Record)).path

    def _ensure(self, path) -> None:
        JobWriter(lambda: open_dataset(path), "statistics", "job-1", "other").ensure_statistics([self.COUNT])

    @staticmethod
    def _columns(path) -> list[str]:
        return open_dataset(path).open_table("record_statistics").schema.names

    @staticmethod
    def _versions(path) -> dict[str, int]:
        """The version of each table, which any write changes."""
        dataset = open_dataset(path)
        return {table: dataset.open_table(table).version for table in dataset.info.tables}

    def test_columns_already_there_are_found_while_someone_else_writes_the_dataset(self, path, writing) -> None:
        """Every statistics job ensures its columns at planning. Taking the dataset's write lock for that,
        which never waits, refused the job whenever a person was saving or another job's chunk writing —
        and wrote into the dataset for nothing."""
        self._ensure(path)
        versions = self._versions(path)

        with writing(path):
            self._ensure(path)

        assert self._versions(path) == versions

    def test_adding_a_column_waits_for_no_one(self, path, writing) -> None:
        """Only adding a column takes the dataset's lock, and that lock does not wait: met busy, the
        dataset says so — the runner plans the job again later rather than failing it."""
        with writing(path), pytest.raises(DatasetBusyError):
            self._ensure(path)

        assert self.COUNT.name not in self._columns(path)


class TestMediaEmbeddings:
    """Each model writes a table of its own, a model being its name and its checkpoint."""

    def test_the_first_write_creates_the_table_for_its_model(self, dataset: _FakeDataset) -> None:
        """With the vector index the job's closing step will give it, the one measured best."""
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")

        writer.write_media_embeddings(
            ["r1", "r2"], ["v-r1", "v-r2"], [[0.1, 0.2], [0.3, 0.4]], model="clip", checkpoint="ckpt-a"
        )

        space = _space(dataset, "clip")
        assert (space["model_id"], space["checkpoint"], space["dim"], space["index_type"]) == (
            "clip",
            "ckpt-a",
            2,
            "IVF_SQ",
        )
        assert len(dataset.tables[space["table"]]) == 2

    def test_the_same_model_replaces_its_vectors(self, dataset: _FakeDataset) -> None:
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")
        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.1, 0.2]], model="clip")

        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.5, 0.6]], model="clip")

        assert len(dataset.tables[_space(dataset, "clip")["table"]]) == 1

    def test_a_record_with_several_media_gets_a_vector_each(self, dataset: _FakeDataset) -> None:
        """An embedding belongs to a medium — nuScenes has six cameras per record."""
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")

        writer.write_media_embeddings(["r1", "r1"], ["cam-front", "cam-back"], [[0.1, 0.2], [0.3, 0.4]], model="clip")
        writer.write_media_embeddings(["r1"], ["cam-front"], [[0.9, 0.9]], model="clip")

        table = dataset.tables[_space(dataset, "clip")["table"]]
        rows = {row.view_id: (row.record_id, row.vector) for row in table.values()}
        assert rows == {"cam-front": ("r1", [0.9, 0.9]), "cam-back": ("r1", [0.3, 0.4])}

    def test_media_and_vectors_must_match(self, dataset: _FakeDataset) -> None:
        with pytest.raises(ValueError, match="2 media for 1 vectors"):
            JobWriter(lambda: dataset, "embeddings", "j").write_media_embeddings(
                ["r1", "r1"], ["a", "b"], [[0.1]], model="clip"
            )

    def test_another_model_writes_a_table_of_its_own(self, dataset: _FakeDataset) -> None:
        """Same dimension, other model: mixed in one table, every search would be wrong without a word."""
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")
        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.1, 0.2]], model="clip")

        writer.write_media_embeddings(["r2"], ["v-r2"], [[0.3, 0.4]], model="dinov2")

        clip, dinov2 = _space(dataset, "clip"), _space(dataset, "dinov2")
        assert list(dataset.tables[clip["table"]]) == [derive_id("embeddings", "v-r1")]
        assert list(dataset.tables[dinov2["table"]]) == [derive_id("embeddings", "v-r2")]

    def test_another_checkpoint_of_the_model_writes_a_table_of_its_own(self, dataset: _FakeDataset) -> None:
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")
        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.1, 0.2]], model="clip", checkpoint="ckpt-a")

        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.3, 0.4]], model="clip", checkpoint="ckpt-b")

        assert [space.checkpoint for space in dataset.spaces.spaces] == ["ckpt-a", "ckpt-b"]

    def test_the_very_model_at_another_dimension_is_refused(self, dataset: _FakeDataset) -> None:
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")
        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.1, 0.2]], model="clip", checkpoint="ckpt-a")

        with pytest.raises(ValueError, match="dimension 2, not 3"):
            writer.write_media_embeddings(["r2"], ["v-r2"], [[0.3, 0.4, 0.5]], model="clip", checkpoint="ckpt-a")

    def test_a_checkpoint_left_untold_never_writes_into_one_of_several(self, dataset: _FakeDataset) -> None:
        """Two checkpoints of the model, and a writer that cannot tell its own: no guess, no row."""
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")
        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.1, 0.2]], model="clip", checkpoint="ckpt-a")
        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.3, 0.4]], model="clip", checkpoint="ckpt-b")

        with pytest.raises(AmbiguousModelError, match="ckpt-a, ckpt-b"):
            writer.write_media_embeddings(["r2"], ["v-r2"], [[0.5, 0.6]], model="clip")

        assert sum(len(dataset.tables[space.table]) for space in dataset.spaces.spaces) == 2

    def test_a_checkpoint_the_inference_tells_late_is_recorded_on_the_same_space(self, dataset: _FakeDataset) -> None:
        """An inference that could not tell its checkpoint for the first chunk: one space all the same."""
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")
        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.1, 0.2]], model="clip")

        writer.write_media_embeddings(["r2"], ["v-r2"], [[0.3, 0.4]], model="clip", checkpoint="ckpt-a")

        (space,) = dataset.spaces.spaces
        assert space.checkpoint == "ckpt-a"
        assert len(dataset.tables[space.table]) == 2

    def test_emptying_a_models_embeddings_keeps_its_space_and_leaves_the_others(self, dataset: _FakeDataset) -> None:
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")
        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.1, 0.2]], model="clip", checkpoint="ckpt-a")
        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.3, 0.4]], model="dinov2", checkpoint="vitb14")

        writer.empty_embeddings("clip", "ckpt-a")

        clip, dinov2 = dataset.spaces.spaces
        assert (clip.model_id, clip.index_type, dataset.spaces.default) == ("clip", "IVF_SQ", clip.id)
        assert (clip.table in dataset.tables, len(dataset.tables[dinov2.table])) == (False, 1)

    def test_emptying_a_model_the_dataset_holds_none_of_does_nothing(self, dataset: _FakeDataset) -> None:
        """`prepare` may run twice: a planner that died after it lets the next one start over."""
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")
        writer.write_media_embeddings(["r1"], ["v-r1"], [[0.1, 0.2]], model="dinov2", checkpoint="vitb14")

        writer.empty_embeddings("clip", "ckpt-a")

        (dinov2,) = dataset.spaces.spaces
        assert (dinov2.model_id, len(dataset.tables[dinov2.table])) == ("dinov2", 1)


class TestCompaction:
    """Every write creates a Lance version, nothing reclaimed them."""

    def test_compacts_after_enough_writes(self, dataset: _FakeDataset, monkeypatch: pytest.MonkeyPatch) -> None:
        from pixano_worker import writer as writer_module

        monkeypatch.setattr(writer_module, "COMPACT_EVERY_WRITES", 3)
        # A fresh count: a writer without a dataset identifier counts under its address, which an
        # earlier test's writer, freed, may have used for the same table.
        monkeypatch.setattr(writer_module, "_writes_since_compaction", defaultdict(int))
        writer = JobWriter(lambda: dataset, "label", "job-1", "other")

        for n in range(7):
            writer.add("classifications", key=f"task-{n}", rows=[_FakeRow(f"r{n}")])

        assert dataset.compactions == ["classifications", "classifications"]

    def test_a_failed_compaction_does_not_fail_the_write(
        self, dataset: _FakeDataset, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pixano_worker import writer as writer_module

        monkeypatch.setattr(writer_module, "COMPACT_EVERY_WRITES", 1)
        dataset.table_to_maintain = lambda name: (_ for _ in ()).throw(RuntimeError("lance unavailable"))  # type: ignore[assignment]
        writer = JobWriter(lambda: dataset, "label", "job-1", "other")

        written = writer.add("classifications", key="task-0", rows=[_FakeRow("r0")])

        assert written and dataset.tables["classifications"]

    def test_against_real_lance_keeps_the_version_count_bounded(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pixano_worker import writer as writer_module

        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas.annotations.classification import Classification
        from pixano.schemas.records import Record

        monkeypatch.setattr(writer_module, "COMPACT_EVERY_WRITES", 10)
        monkeypatch.setattr(writer_module, "KEEP_OLD_VERSIONS_FOR", timedelta(0))
        toy = create_dataset(
            tmp_path / "toy", DatasetInfo(id="toy", name="Toy", record=Record, classification=Classification)
        )
        toy.add_data("records", [Record(id=f"task-{n}") for n in range(40)])
        writer = JobWriter(lambda: toy, "label", "job-1", "other")

        for n in range(40):
            row = Classification(id="", record_id=f"task-{n}", labels=["x"], confidences=[1.0], **writer.provenance())
            writer.add("classifications", key=f"task-{n}", rows=[row])

        versions = len(toy.open_table("classifications").list_versions())
        assert versions < 40, f"{versions} versions for 40 writes: nothing was compacted"

    def test_a_compaction_refuses_no_persons_save(self, tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
        """It may last a second, and the dataset's lock never waits: held meanwhile, it would refuse the save."""
        from pixano_worker import writer as writer_module

        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas.annotations.classification import Classification
        from pixano.schemas.records import Record

        toy = create_dataset(
            tmp_path / "toy", DatasetInfo(id="toy", name="Toy", record=Record, classification=Classification)
        )
        toy.add_data("records", [Record(id="task-0")])

        def save_meanwhile(_writer: JobWriter, _table_name: str) -> None:
            with ThreadPoolExecutor(max_workers=1) as person:
                person.submit(open_dataset(toy.path).add_data, "records", [Record(id="saved")]).result(timeout=10)

        monkeypatch.setattr(writer_module, "COMPACT_EVERY_WRITES", 1)
        monkeypatch.setattr(JobWriter, "compact", save_meanwhile)
        writer = JobWriter(lambda: toy, "label", "job-1", "other")
        row = Classification(id="", record_id="task-0", labels=["x"], confidences=[1.0], **writer.provenance())

        writer.add("classifications", key="task-0", rows=[row])

        assert {record.id for record in open_dataset(toy.path).get_data("records")} == {"task-0", "saved"}


class TestEmbeddingSpaceCreatedElsewhere:
    """A worker's cached dataset did not see the space another worker created: it finds it, not recreates it."""

    def test_writes_into_the_space_another_worker_created(self, tmp_path) -> None:
        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas.records import Record

        dataset = create_dataset(tmp_path / "shared", DatasetInfo(id="shared", name="Shared", record=Record))
        dataset.add_data("records", [Record(id="r1"), Record(id="r2")])
        stale = open_dataset(dataset.path)
        JobWriter(lambda: dataset, "embeddings", "job-1").write_media_embeddings(
            ["r1"], ["v-r1"], [[0.1, 0.2]], model="clip", checkpoint="ckpt-a"
        )

        JobWriter(lambda: stale, "embeddings", "job-1").write_media_embeddings(
            ["r2"], ["v-r2"], [[0.3, 0.4]], model="clip", checkpoint="ckpt-a"
        )

        reopened = open_dataset(dataset.path)
        (space,) = reopened.record_embedding_spaces()
        assert reopened.open_table(space["table"]).count_rows() == 2

    def test_creates_again_the_space_another_worker_deleted_rather_than_write_from_what_it_read(
        self, tmp_path
    ) -> None:
        """Another worker's replacement deleted the space this worker's cached dataset still holds."""
        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas.records import Record

        dataset = create_dataset(tmp_path / "shared", DatasetInfo(id="shared", name="Shared", record=Record))
        dataset.add_data("records", [Record(id="r1"), Record(id="r2")])
        JobWriter(lambda: dataset, "embeddings", "job-1").write_media_embeddings(
            ["r1"], ["v-r1"], [[0.1, 0.2]], model="clip", checkpoint="ckpt-a"
        )
        stale = open_dataset(dataset.path)
        # Deleted from the application, as a person can.
        other = open_dataset(dataset.path)
        other.drop_record_embeddings(_space(other, "clip")["id"])

        JobWriter(lambda: stale, "embeddings", "job-2").write_media_embeddings(
            ["r2"], ["v-r2"], [[0.3, 0.4]], model="clip", checkpoint="ckpt-a"
        )

        reopened = open_dataset(dataset.path)
        (space,) = reopened.record_embedding_spaces()
        assert reopened.open_table(space["table"]).count_rows() == 1


class TestIndexingEmbeddings:
    """The embeddings job's closing step, against real Lance: the indexes a search reads."""

    #: Vectors per write, as chunks deliver them: the table is built the way a job builds it.
    VECTORS_PER_WRITE = 250

    @classmethod
    def _embedded(cls, tmp_path, vectors: int) -> tuple[Any, JobWriter]:
        import numpy as np

        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas.records import Record

        dataset = create_dataset(tmp_path / "embedded", DatasetInfo(id="embedded", name="Embedded", record=Record))
        dataset.add_data("records", [Record(id=f"rec-{n}") for n in range(vectors)] + [Record(id="rec-new")])
        writer = JobWriter(lambda: dataset, "embeddings", "job-1")
        rng = np.random.default_rng(3)
        for start in range(0, vectors, cls.VECTORS_PER_WRITE):
            batch = range(start, min(start + cls.VECTORS_PER_WRITE, vectors))
            writer.write_media_embeddings(
                [f"rec-{n}" for n in batch],
                [f"img-{n}" for n in batch],
                rng.standard_normal((len(batch), 16)).tolist(),
                model="clip",
            )
        return dataset, writer

    @staticmethod
    def _indexes(dataset: Any) -> dict[str, str]:
        """The clip embeddings table's indexes, by the column each covers."""
        table = dataset.open_table(_space(dataset, "clip")["table"])
        return {index.columns[0]: index.index_type for index in table.list_indices()}

    def test_a_small_table_gets_its_record_index_and_no_vector_index(self, tmp_path) -> None:
        """Below the threshold, exact search is fast, and an index would only make it approximate."""
        dataset, writer = self._embedded(tmp_path, 300)

        assert writer.index_embeddings("clip", min_rows=1_000) == []

        assert self._indexes(dataset) == {"record_id": "BTree"}

    def test_a_large_table_gets_the_vector_index_its_descriptor_declares(self, tmp_path) -> None:
        """Over every vector, none left to an exact scan."""
        dataset, writer = self._embedded(tmp_path, 1_000)

        assert writer.index_embeddings("clip", min_rows=1_000) == ["IVF_SQ"]

        assert self._indexes(dataset) == {"record_id": "BTree", "vector": "IvfSq"}
        stats = dataset.open_table(_space(dataset, "clip")["table"]).index_stats("vector_idx")
        assert (stats.num_indexed_rows, stats.num_unindexed_rows) == (1_000, 0)

    @pytest.mark.parametrize("step", ["optimize", "create_scalar_index", "create_index"])
    def test_a_dataset_replaced_meanwhile_is_not_said_to_be_indexed(self, tmp_path, monkeypatch, step: str) -> None:
        """The job tries again, with the dataset that is there, which this one leaves as it is."""
        library = tmp_path / "library"
        self._embedded(library, 1_000)
        catalogue = catalogue_of(library)
        opened = catalogue.open("embedded")
        info = DatasetInfo(id="embedded", name="Embedded", record=Record, creation_date=LATER)
        other = Dataset.create(library / "other", info)
        files = {path: path.stat().st_mtime_ns for path in other.path.rglob("*")}
        function = getattr(LanceTable, step)

        def late(*args: Any, **options: Any) -> Any:
            if catalogue.resolve("embedded").incarnation == opened.incarnation:
                with catalogue.adding(other, "other", replacing=opened.incarnation):
                    pass
            return function(*args, **options)

        monkeypatch.setattr(LanceTable, step, late)

        with pytest.raises(DatasetReplacedError):
            JobWriter(lambda: opened, "embeddings", "job-1").index_embeddings("clip", min_rows=1_000)

        assert {path: path.stat().st_mtime_ns for path in other.path.rglob("*")} == files

    def test_indexing_again_rebuilds_rather_than_stacks(self, tmp_path) -> None:
        """A final chunk run again, after its worker died, leaves the table as one run does."""
        dataset, writer = self._embedded(tmp_path, 1_000)
        writer.index_embeddings("clip", min_rows=1_000)
        writer.write_media_embeddings(["rec-new"], ["img-new"], [[0.5] * 16], model="clip")

        writer.index_embeddings("clip", min_rows=1_000)
        writer.index_embeddings("clip", min_rows=1_000)

        assert self._indexes(dataset) == {"record_id": "BTree", "vector": "IvfSq"}
        stats = dataset.open_table(_space(dataset, "clip")["table"]).index_stats("vector_idx")
        assert (stats.num_indexed_rows, stats.num_unindexed_rows) == (1_001, 0)

    def test_a_search_through_the_index_finds_the_vector_asked_for(self, tmp_path) -> None:
        dataset, writer = self._embedded(tmp_path, 1_000)
        writer.index_embeddings("clip", min_rows=1_000)
        query = (
            dataset.open_table(_space(dataset, "clip")["table"])
            .search()
            .where("view_id = 'img-421'")
            .to_list()[0]["vector"]
        )

        records, _ = dataset.search_records(list(query), k=1)

        assert [record.id for record in records] == ["rec-421"]

    def test_a_dataset_without_embeddings_has_nothing_to_index(self, tmp_path) -> None:
        from pixano.datasets import Dataset
        from pixano.datasets.dataset_info import DatasetInfo
        from pixano.schemas.records import Record

        dataset = create_dataset(tmp_path / "bare", DatasetInfo(id="bare", name="Bare", record=Record))

        assert JobWriter(lambda: dataset, "embeddings", "job-1").index_embeddings("clip", min_rows=1) == []

    def test_indexes_every_checkpoint_of_the_models_name(self, tmp_path) -> None:
        """The closing step cannot tell which checkpoint the job wrote: it indexes them all."""
        dataset, writer = self._embedded(tmp_path, 1_000)
        # The space learns its checkpoint; another checkpoint gets a space of its own.
        writer.write_media_embeddings(["rec-0"], ["img-0"], [[0.5] * 16], model="clip", checkpoint="ckpt-a")
        writer.write_media_embeddings(["rec-1"], ["img-1"], [[0.5] * 16], model="clip", checkpoint="ViT-L-14")

        built = writer.index_embeddings("clip", min_rows=1_000)

        assert built == ["IVF_SQ"]
        tables = {space["checkpoint"]: space["table"] for space in dataset.record_embedding_spaces()}
        indexes = {
            checkpoint: {index.columns[0] for index in dataset.open_table(table).list_indices()}
            for checkpoint, table in tables.items()
        }
        assert indexes == {"ckpt-a": {"record_id", "vector"}, "ViT-L-14": {"record_id"}}

    def test_a_space_that_cannot_be_indexed_keeps_none_of_the_others_from_it(self, tmp_path) -> None:
        """Its failure is raised once the others were indexed: the job is tried again, not left unindexed."""
        dataset, writer = self._embedded(tmp_path, 1_000)
        writer.write_media_embeddings(["rec-0"], ["img-0"], [[0.5] * 16], model="clip", checkpoint="ckpt-a")
        broken = writer.write_media_embeddings(["rec-1"], ["img-1"], [[0.5] * 16], model="clip", checkpoint="ViT-L-14")
        assert broken is not None
        with dataset.write_lock():
            dataset._db_connection.drop_table(broken["table"])

        with pytest.raises(Exception, match=broken["table"]):
            writer.index_embeddings("clip", min_rows=1_000)

        indexed = next(space for space in dataset.record_embedding_spaces() if space["checkpoint"] == "ckpt-a")
        assert {index.columns[0] for index in dataset.open_table(indexed["table"]).list_indices()} == {
            "record_id",
            "vector",
        }

    def test_indexes_the_table_of_its_own_model(self, tmp_path) -> None:
        """Another model's table is left as it is."""
        dataset, writer = self._embedded(tmp_path, 300)
        writer.write_media_embeddings(["rec-1"], ["img-1"], [[0.5] * 8], model="dinov2")
        dinov2 = _space(dataset, "dinov2")

        writer.index_embeddings("dinov2", min_rows=1_000)

        indexed = {index.columns[0] for index in dataset.open_table(dinov2["table"]).list_indices()}
        assert (indexed, self._indexes(dataset)) == ({"record_id"}, {})
