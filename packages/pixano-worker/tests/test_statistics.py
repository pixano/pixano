# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The statistics job, run as the runner runs it, on a real dataset: what it writes, and what it refuses."""

import json
import shutil
import threading
from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pixano_worker import runner
from pixano_worker.kinds import OWN_FORM_MARKER, StatisticsKind
from pixano_worker.media import MediaResolver
from pydantic import ValidationError, create_model

from pixano.datasets import Dataset
from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.io.testing import catalogue_of, create_dataset
from pixano.datasets.utils.errors import TableMissingError
from pixano.schemas import (
    BBox,
    CompressedRLE,
    Entity,
    EntityStatistics,
    Image,
    Record,
    RecordStatistics,
    SequenceFrame,
)
from pixano.statistics import definitions as definitions_module
from pixano.statistics.computed import ComputedStatistic
from pixano.statistics.defaults import DEFAULT_STATISTIC_CHOICES
from pixano.statistics.definitions import (
    AttributeFilter,
    StatisticAggregation,
    StatisticChoices,
    StatisticLevel,
    StatisticMeasure,
    define_statistic,
)


DATASET_ID = "shapes"
WIDTH, HEIGHT = 200, 100
VocEntity = create_model("VocEntity", __base__=Entity, category=(str, ""))

BOX_COUNT = define_statistic(
    StatisticChoices(level=StatisticLevel.RECORD, element="bbox", measure=StatisticMeasure.COUNT)
)
DOG_COUNT = define_statistic(
    StatisticChoices(
        level=StatisticLevel.RECORD,
        element="entity",
        measure=StatisticMeasure.COUNT,
        attribute=AttributeFilter(field="category", value="dog"),
    )
)
DOG_BOX_COUNT = define_statistic(
    StatisticChoices(
        level=StatisticLevel.RECORD,
        element="bbox",
        measure=StatisticMeasure.COUNT,
        attribute=AttributeFilter(field="category", value="dog"),
    )
)
MEAN_BOX_AREA = define_statistic(
    StatisticChoices(
        level=StatisticLevel.RECORD,
        element="bbox",
        measure=StatisticMeasure.AREA,
        aggregation=StatisticAggregation.MEAN,
    )
)
TOTAL_BOX_AREA = define_statistic(
    StatisticChoices(
        level=StatisticLevel.RECORD,
        element="bbox",
        measure=StatisticMeasure.AREA,
        aggregation=StatisticAggregation.SUM,
    )
)
BOXES_PER_OBJECT = define_statistic(
    StatisticChoices(level=StatisticLevel.ENTITY, element="bbox", measure=StatisticMeasure.COUNT)
)
MEAN_BOX_SHARE_PER_OBJECT = define_statistic(
    StatisticChoices(
        level=StatisticLevel.ENTITY,
        element="bbox",
        measure=StatisticMeasure.IMAGE_RATIO,
        aggregation=StatisticAggregation.MEAN,
    )
)
MASK_COUNT = define_statistic(
    StatisticChoices(level=StatisticLevel.RECORD, element="mask", measure=StatisticMeasure.COUNT)
)
MEAN_MASK_SHARE = define_statistic(
    StatisticChoices(
        level=StatisticLevel.RECORD,
        element="mask",
        measure=StatisticMeasure.IMAGE_RATIO,
        aggregation=StatisticAggregation.MEAN,
    )
)


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A dataset of two images: a dog with two boxes and a cat with one on the first, nothing on the second."""
    # The runner keeps the datasets it opened in a module-level cache: empty, the tests stay apart.
    monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
    library = tmp_path / "library"
    dataset = create_dataset(
        library / DATASET_ID,
        DatasetInfo(id=DATASET_ID, name="Shapes", record=Record, entity=VocEntity, bbox=BBox, views={"image": Image}),
    )
    dataset.add_records({"records": [Record(id="r1"), Record(id="r2")]})
    dataset.add_data(
        "images",
        [
            Image(id=f"v{n}", record_id=f"r{n}", logical_name="image", uri=f"{n}.png", width=WIDTH, height=HEIGHT)
            for n in (1, 2)
        ],
        raise_or_warn="none",
    )
    dataset.add_data(
        "entities",
        [VocEntity(id="dog", record_id="r1", category="dog"), VocEntity(id="cat", record_id="r1", category="cat")],
        raise_or_warn="none",
    )
    # 0.5 × 200 by 0.5 × 100, 0.1 × 200 by 0.2 × 100, 0.2 × 200 by 0.5 × 100 pixels.
    boxes = [
        ("b1", "dog", [0.0, 0.0, 0.5, 0.5]),
        ("b2", "dog", [0.5, 0.5, 0.1, 0.2]),
        ("b3", "cat", [0.0, 0.5, 0.2, 0.5]),
    ]
    dataset.add_data(
        "bboxes",
        [
            BBox(
                id=box_id,
                record_id="r1",
                view_id="v1",
                entity_id=entity,
                coords=coords,
                format="xywh",
                is_normalized=True,
            )
            for box_id, entity, coords in boxes
        ],
        raise_or_warn="none",
    )
    return library


def _params(statistics: list[Any], chunk_size: int = 1) -> Any:
    return StatisticsKind().validate_params(
        {"statistics": [statistic.model_dump(mode="json") for statistic in statistics], "chunk_size": chunk_size}
    )


def _run(
    library: Path, statistics: list[Any], job_id: str = "job-1", chunk_size: int = 1, dataset_id: str = DATASET_ID
) -> None:
    """One job as the runner runs it, without the queue: planned and prepared, each chunk processed
    and written, then finalized on the dataset reopened."""
    kind = StatisticsKind()
    params = _params(statistics, chunk_size)
    media = MediaResolver(str(library), str(library))
    chunks = runner._plan_and_prepare(
        kind, catalogue_of(library), dataset_id, media, job_id, params, threading.Event()
    )
    for chunk in chunks:
        result = kind.process(runner._reader_for(catalogue_of(library), dataset_id, media), chunk.payload, params)
        kind.write(
            runner._writer_for(catalogue_of(library), dataset_id, kind, job_id, params), result, chunk.payload, params
        )
    runner._reopen_dataset(catalogue_of(library), dataset_id)
    kind.finalize(
        runner._reader_for(catalogue_of(library), dataset_id, media),
        runner._writer_for(catalogue_of(library), dataset_id, kind, job_id, params),
        params,
    )


def _rows(library: Path, table: str, dataset_id: str = DATASET_ID) -> dict[str, dict[str, Any]]:
    dataset = catalogue_of(library).open(dataset_id)
    return {row["id"]: row for row in dataset.open_table(table).to_arrow().to_pylist()}


class TestValues:
    def test_per_record(self, library: Path) -> None:
        _run(library, [BOX_COUNT, DOG_COUNT, MEAN_BOX_AREA])

        rows = _rows(library, "record_statistics")
        assert {record: (row["bbox_count"], row["entity_count_category_dog"]) for record, row in rows.items()} == {
            "r1": (3, 1),
            "r2": (0, 0),
        }
        assert rows["r1"]["bbox_area_mean_px"] == pytest.approx((5000 + 400 + 2000) / 3)
        assert rows["r2"]["bbox_area_mean_px"] is None

    def test_per_object(self, library: Path) -> None:
        _run(library, [BOXES_PER_OBJECT])

        rows = _rows(library, "entity_statistics")
        assert {entity: (row["record_id"], row["entity_id"], row["bbox_count"]) for entity, row in rows.items()} == {
            "dog": ("r1", "dog", 2),
            "cat": ("r1", "cat", 1),
        }

    def test_masks_count_from_the_first_one(self, library: Path) -> None:
        """Their table is there from the start, and counts as absent while it is empty (API-94)."""
        with pytest.raises(ValueError, match=f"does not hold .*: {MASK_COUNT.label}"):
            _run(library, [BOX_COUNT, MASK_COUNT])

        mask = CompressedRLE.from_mask(np.ones((2, 2), dtype=np.uint8), id="m1", record_id="r1", entity_id="dog")
        catalogue_of(library).open(DATASET_ID).add_data("masks", [mask], raise_or_warn="none")
        _run(library, [BOX_COUNT, MASK_COUNT])

        rows = _rows(library, "record_statistics")
        assert {record: row["mask_count"] for record, row in rows.items()} == {"r1": 1, "r2": 0}

    def test_the_dataset_says_what_it_computed(self, library: Path) -> None:
        _run(library, [BOX_COUNT, BOXES_PER_OBJECT], job_id="job-7")

        dataset = catalogue_of(library).open(DATASET_ID)
        assert [
            (computed.definition.level, computed.definition.name, computed.job_id)
            for computed in dataset.info.statistics
        ] == [
            (StatisticLevel.RECORD, "bbox_count", "job-7"),
            (StatisticLevel.ENTITY, "bbox_count", "job-7"),
        ]
        # The columns are the values' own: the schema that the dataset declares does not name them.
        assert dataset.info.record_statistics is RecordStatistics
        assert dataset.info.entity_statistics is EntityStatistics


class TestRerun:
    def test_writes_the_same_values_over_the_same_rows(self, library: Path) -> None:
        _run(library, [BOX_COUNT, BOXES_PER_OBJECT])
        first = (_rows(library, "record_statistics"), _rows(library, "entity_statistics"))

        _run(library, [BOX_COUNT, BOXES_PER_OBJECT], job_id="job-2", chunk_size=2)

        assert (_rows(library, "record_statistics"), _rows(library, "entity_statistics")) == first

    def test_another_statistic_keeps_the_values_of_the_first(self, library: Path) -> None:
        _run(library, [BOX_COUNT])

        _run(library, [DOG_COUNT], job_id="job-2")

        rows = _rows(library, "record_statistics")
        assert {record: (row["bbox_count"], row["entity_count_category_dog"]) for record, row in rows.items()} == {
            "r1": (3, 1),
            "r2": (0, 0),
        }
        dataset = catalogue_of(library).open(DATASET_ID)
        assert [(computed.definition.name, computed.job_id) for computed in dataset.info.statistics] == [
            ("bbox_count", "job-1"),
            ("entity_count_category_dog", "job-2"),
        ]

    def test_a_box_drawn_since_the_job_was_planned_counts(self, library: Path) -> None:
        """Its chunks read the dataset that planning opened, which must not keep the boxes as they were then."""
        _run(library, [BOX_COUNT])
        kind, params = StatisticsKind(), _params([BOX_COUNT], chunk_size=2)
        media = MediaResolver(str(library), str(library))
        [chunk] = runner._plan_and_prepare(
            kind, catalogue_of(library), DATASET_ID, media, "job-2", params, threading.Event()
        )

        box = BBox(id="b4", record_id="r2", coords=[0.0, 0.0, 0.5, 0.5], format="xywh", is_normalized=True)
        catalogue_of(library).open(DATASET_ID).add_data("bboxes", [box], raise_or_warn="none")
        result = kind.process(runner._reader_for(catalogue_of(library), DATASET_ID, media), chunk.payload, params)

        assert result["records"] == {"r1": {"bbox_count": 3}, "r2": {"bbox_count": 1}}

    def test_a_dataset_imported_again_while_the_job_runs_gets_its_columns(self, library: Path) -> None:
        """Planning gave them to the tables of the dataset it replaced."""
        kind, params = StatisticsKind(), _params([BOX_COUNT], chunk_size=2)
        media = MediaResolver(str(library), str(library))
        catalogue = catalogue_of(library)
        [chunk] = runner._plan_and_prepare(kind, catalogue, DATASET_ID, media, "job-1", params, threading.Event())
        replaced = catalogue.open(DATASET_ID)
        rows = {table: replaced.get_data(table, limit=None) for table in ("records", "images", "entities", "bboxes")}
        info = DatasetInfo(
            id=DATASET_ID, name="Shapes", record=Record, entity=VocEntity, bbox=BBox, views={"image": Image}
        )
        imported_again = Dataset.create(library / "imported-again", info)
        with catalogue.adding(imported_again, "imported-again", replacing=replaced.incarnation):
            pass
        imported_again.add_records({"records": rows.pop("records")})
        for table, table_rows in rows.items():
            imported_again.add_data(table, table_rows, raise_or_warn="none")

        result = kind.process(runner._reader_for(catalogue_of(library), DATASET_ID, media), chunk.payload, params)
        kind.write(
            runner._writer_for(catalogue_of(library), DATASET_ID, kind, "job-1", params), result, chunk.payload, params
        )

        rows_written = _rows(library, "record_statistics")
        assert {record: row["bbox_count"] for record, row in rows_written.items()} == {"r1": 3, "r2": 0}

    def test_an_object_deleted_between_its_measure_and_the_write_loses_its_row(self, library: Path) -> None:
        _run(library, [BOXES_PER_OBJECT])
        kind, params = StatisticsKind(), _params([BOXES_PER_OBJECT], chunk_size=2)
        media = MediaResolver(str(library), str(library))
        [chunk] = runner._plan_and_prepare(
            kind, catalogue_of(library), DATASET_ID, media, "job-2", params, threading.Event()
        )
        result = kind.process(runner._reader_for(catalogue_of(library), DATASET_ID, media), chunk.payload, params)

        dataset = catalogue_of(library).open(DATASET_ID)
        dataset.delete_data("bboxes", ["b3"])
        dataset.delete_data("entities", ["cat"])
        kind.write(
            runner._writer_for(catalogue_of(library), DATASET_ID, kind, "job-2", params), result, chunk.payload, params
        )

        assert set(_rows(library, "entity_statistics")) == {"dog"}

    def test_an_object_deleted_since_loses_its_row(self, library: Path) -> None:
        _run(library, [BOXES_PER_OBJECT])
        dataset = catalogue_of(library).open(DATASET_ID)
        dataset.delete_data("bboxes", ["b3"])
        dataset.delete_data("entities", ["cat"])

        _run(library, [BOXES_PER_OBJECT], job_id="job-2")

        assert set(_rows(library, "entity_statistics")) == {"dog"}


class TestComputedAgain:
    """A statistic the dataset recorded as computed can always be computed again (JOB-134): once what it
    measures is gone, its values become what nothing kept gives, instead of staying those of its last
    computation."""

    def test_once_the_last_box_is_gone_a_count_and_a_sum_are_0_and_a_mean_none(self, library: Path) -> None:
        _run(library, [BOX_COUNT, TOTAL_BOX_AREA, MEAN_BOX_AREA])
        catalogue_of(library).open(DATASET_ID).delete_data("bboxes", ["b1", "b2", "b3"])

        _run(library, [BOX_COUNT, TOTAL_BOX_AREA, MEAN_BOX_AREA], job_id="job-2")

        rows = _rows(library, "record_statistics")
        assert {
            record: (row["bbox_count"], row["bbox_area_sum_px"], row["bbox_area_mean_px"])
            for record, row in rows.items()
        } == {"r1": (0, 0.0, None), "r2": (0, 0.0, None)}
        dataset = catalogue_of(library).open(DATASET_ID)
        assert [(computed.definition.name, computed.job_id) for computed in dataset.info.statistics] == [
            ("bbox_count", "job-2"),
            ("bbox_area_sum_px", "job-2"),
            ("bbox_area_mean_px", "job-2"),
        ]

    def test_a_statistic_per_object_loses_the_rows_of_the_objects_gone(self, library: Path) -> None:
        _run(library, [BOXES_PER_OBJECT])
        # As the entities route deletes them: the boxes that name them stay.
        catalogue_of(library).open(DATASET_ID).delete_data("entities", ["dog", "cat"])

        _run(library, [BOXES_PER_OBJECT], job_id="job-2")

        assert _rows(library, "entity_statistics") == {}

    def test_per_object_the_objects_left_count_0_once_their_boxes_are_gone(self, library: Path) -> None:
        _run(library, [BOXES_PER_OBJECT, MEAN_BOX_SHARE_PER_OBJECT])
        catalogue_of(library).open(DATASET_ID).delete_data("bboxes", ["b1", "b2", "b3"])

        _run(library, [BOXES_PER_OBJECT, MEAN_BOX_SHARE_PER_OBJECT], job_id="job-2")

        rows = _rows(library, "entity_statistics")
        assert {entity: (row["bbox_count"], row["bbox_to_image_ratio_mean"]) for entity, row in rows.items()} == {
            "dog": (0, None),
            "cat": (0, None),
        }

    def test_a_filter_on_an_attribute_counts_0_once_every_object_is_gone(self, library: Path) -> None:
        _run(library, [DOG_COUNT, DOG_BOX_COUNT])
        catalogue_of(library).open(DATASET_ID).delete_data("entities", ["dog", "cat"])

        _run(library, [DOG_COUNT, DOG_BOX_COUNT], job_id="job-2")

        rows = _rows(library, "record_statistics")
        assert {
            record: (row["entity_count_category_dog"], row["bbox_count_category_dog"]) for record, row in rows.items()
        } == {"r1": (0, 0), "r2": (0, 0)}

    def test_another_statistic_of_an_empty_kind_is_refused_still(self, library: Path) -> None:
        """What the dataset computed is told statistic by statistic, not kind by kind."""
        _run(library, [BOX_COUNT])
        catalogue_of(library).open(DATASET_ID).delete_data("bboxes", ["b1", "b2", "b3"])

        with pytest.raises(ValueError) as refused:
            _run(library, [BOX_COUNT, MEAN_BOX_AREA, MASK_COUNT], job_id="job-2")

        assert str(refused.value) == (
            "the dataset does not hold what these statistics measure or filter on: "
            f"{MEAN_BOX_AREA.label}, {MASK_COUNT.label}."
        )
        assert {record: row["bbox_count"] for record, row in _rows(library, "record_statistics").items()} == {
            "r1": 3,
            "r2": 0,
        }

    def test_the_same_choices_under_another_name_are_not_what_it_computed(self, library: Path) -> None:
        """The name is the column computed: another column the dataset never computed (JOB-134)."""
        _run(library, [BOX_COUNT])
        catalogue_of(library).open(DATASET_ID).delete_data("bboxes", ["b1", "b2", "b3"])
        renamed = BOX_COUNT.model_copy(update={"name": "bbox_count_other", "label": "Other"})

        with pytest.raises(ValueError) as refused:
            _run(library, [renamed], job_id="job-2")

        assert str(refused.value) == "the dataset does not hold what these statistics measure or filter on: Other."

    def test_per_object_is_refused_where_per_record_was_computed(self, library: Path) -> None:
        """Both are named `bbox_count`: their choices tell them apart, the level among them."""
        _run(library, [BOX_COUNT])
        catalogue_of(library).open(DATASET_ID).delete_data("bboxes", ["b1", "b2", "b3"])

        with pytest.raises(ValueError, match=f"does not hold .*: {BOXES_PER_OBJECT.label}"):
            _run(library, [BOXES_PER_OBJECT], job_id="job-2")
        _run(library, [BOX_COUNT], job_id="job-3")

    def test_a_masks_share_it_computed_is_refused_still_by_planning(self, library: Path) -> None:
        """Only the refusal of what the dataset does not hold spares what it computed: a worker that measures
        masks' areas may have computed this one, and this worker's planning still refuses it (JOB-134)."""
        dataset = catalogue_of(library).open(DATASET_ID)
        dataset.ensure_statistic_columns(StatisticLevel.RECORD, {MEAN_MASK_SHARE.name: "float"})
        dataset.record_computed_statistics(
            [ComputedStatistic(definition=MEAN_MASK_SHARE, job_id="job-0", computed_at=MEAN_MASK_SHARE.created_at)]
        )
        kind, params = StatisticsKind(), _params([MEAN_MASK_SHARE])
        media = MediaResolver(str(library), str(library))

        with pytest.raises(ValueError, match=f"not measured yet: {MEAN_MASK_SHARE.label}"):
            runner._plan_and_prepare(
                kind, catalogue_of(library), DATASET_ID, media, "job-1", params, threading.Event()
            )

    def test_one_whose_measure_changed_since_is_refused_still(self, library: Path, monkeypatch) -> None:
        """By planning and by every chunk, as any statistic whose values would land in the previous column."""
        _run(library, [BOX_COUNT])
        catalogue_of(library).open(DATASET_ID).delete_data("bboxes", ["b1", "b2", "b3"])
        kind, params = StatisticsKind(), _params([BOX_COUNT])
        media = MediaResolver(str(library), str(library))
        chunks = runner._plan_and_prepare(
            kind, catalogue_of(library), DATASET_ID, media, "job-2", params, threading.Event()
        )

        monkeypatch.setitem(definitions_module.MEASURE_VERSIONS, StatisticMeasure.COUNT, 2)

        with pytest.raises(ValueError, match="computed otherwise"):
            kind.process(runner._reader_for(catalogue_of(library), DATASET_ID, media), chunks[0].payload, params)
        with pytest.raises(ValueError, match="computed otherwise"):
            _run(library, [BOX_COUNT], job_id="job-3")

    def test_the_same_choices_at_the_new_version_are_not_what_it_computed(self, library: Path, monkeypatch) -> None:
        """They make a column of their own (JOB-130), which the dataset never computed."""
        _run(library, [BOX_COUNT])
        catalogue_of(library).open(DATASET_ID).delete_data("bboxes", ["b1", "b2", "b3"])
        _run(library, [BOX_COUNT], job_id="job-2")

        monkeypatch.setitem(definitions_module.MEASURE_VERSIONS, StatisticMeasure.COUNT, 2)
        new_version = define_statistic(BOX_COUNT.choices)

        with pytest.raises(ValueError) as refused:
            _run(library, [new_version], job_id="job-3")

        assert str(refused.value) == (
            f"the dataset does not hold what these statistics measure or filter on: {new_version.label}."
        )


class TestRefused:
    def test_a_statistic_of_what_the_dataset_does_not_hold(
        self, library: Path, drop_tables: Callable[..., None]
    ) -> None:
        drop_tables(library / DATASET_ID, "mask")

        with pytest.raises(ValueError, match="does not hold"):
            _run(library, [BOX_COUNT, MASK_COUNT])

    @pytest.mark.parametrize("level", ["record", "entity"])
    def test_a_dataset_without_a_table_to_hold_them(
        self, library: Path, drop_tables: Callable[..., None], level: str
    ) -> None:
        """No job makes a table (JOB-162)."""
        drop_tables(library / DATASET_ID, f"{level}_statistics")

        with pytest.raises(ValueError, match=f"no '{level}_statistics' table to write statistics into"):
            _run(library, [BOX_COUNT, BOXES_PER_OBJECT])

    def test_a_table_that_cannot_be_read_fails_what_measures_it_and_nothing_else(self, library: Path) -> None:
        shutil.rmtree(library / DATASET_ID / Dataset._DB_PATH / "masks.lance")

        _run(library, [BOX_COUNT])
        with pytest.raises(
            TableMissingError, match="'masks'"
        ):  # the storage's reason, not that the dataset holds no mask
            _run(library, [BOX_COUNT, MASK_COUNT], job_id="job-2")

        assert {record: row["bbox_count"] for record, row in _rows(library, "record_statistics").items()} == {
            "r1": 3,
            "r2": 0,
        }

    @pytest.mark.parametrize(
        ("statistic", "table", "other"),
        [
            (BOX_COUNT, "record_statistics", "entity_statistics"),
            (BOXES_PER_OBJECT, "entity_statistics", "record_statistics"),
        ],
        ids=["per record", "per object"],
    )
    def test_on_a_dataset_without_the_table_of_its_level_alone(
        self, library: Path, drop_tables: Callable[..., None], statistic: Any, table: str, other: str
    ) -> None:
        drop_tables(library / DATASET_ID, other)
        _run(library, [statistic])

        drop_tables(library / DATASET_ID, table)
        with pytest.raises(ValueError, match=f"has no '{table}' table"):
            _run(library, [statistic])

    def test_a_masks_area_by_name_its_geometry_not_read_yet(self, library: Path) -> None:
        with pytest.raises(ValueError, match=f"not measured yet: {MEAN_MASK_SHARE.label}"):
            _run(library, [BOX_COUNT, MEAN_MASK_SHARE])

    def test_a_statistic_whose_measure_changed_since_it_was_composed(self, library: Path, monkeypatch) -> None:
        monkeypatch.setitem(definitions_module.MEASURE_VERSIONS, StatisticMeasure.COUNT, 2)

        with pytest.raises(ValueError, match="computed otherwise"):
            _run(library, [BOX_COUNT])

    def test_a_chunk_whose_measure_changed_since_the_job_was_planned(self, library: Path, monkeypatch) -> None:
        """A worker updated between the plan and a chunk would write a new computation in the old column."""
        kind, params = StatisticsKind(), _params([BOX_COUNT])
        media = MediaResolver(str(library), str(library))
        chunks = runner._plan_and_prepare(
            kind, catalogue_of(library), DATASET_ID, media, "job-1", params, threading.Event()
        )
        monkeypatch.setitem(definitions_module.MEASURE_VERSIONS, StatisticMeasure.COUNT, 2)

        with pytest.raises(ValueError, match="computed otherwise"):
            kind.process(runner._reader_for(catalogue_of(library), DATASET_ID, media), chunks[0].payload, params)

    def test_a_chunk_measuring_a_masks_area_a_worker_measuring_it_planned(self, library: Path) -> None:
        """A worker that measures masks' areas may plan the job; this one writes no value it cannot measure."""
        kind = StatisticsKind()
        media = MediaResolver(str(library), str(library))
        chunks = runner._plan_and_prepare(
            kind, catalogue_of(library), DATASET_ID, media, "job-1", _params([BOX_COUNT]), threading.Event()
        )

        with pytest.raises(ValueError, match=f"not measured yet: {MEAN_MASK_SHARE.label}"):
            kind.process(
                runner._reader_for(catalogue_of(library), DATASET_ID, media),
                chunks[0].payload,
                _params([BOX_COUNT, MEAN_MASK_SHARE]),
            )

    def test_a_statistic_asked_twice(self) -> None:
        with pytest.raises(ValidationError):
            StatisticsKind().validate_params({"statistics": [BOX_COUNT.model_dump(mode="json")] * 2})

    def test_by_the_generic_form_which_cannot_build_its_parameters(self) -> None:
        assert StatisticsKind().params_schema()[OWN_FORM_MARKER] == "statistics"


class TestTheDefaultStatistics:
    def test_the_parameters_an_import_queues_are_taken_as_they_come(self) -> None:
        """The application queues every default statistic after an import, as JSON (`_fit_statistics`)."""
        defaults = [define_statistic(choices) for choices in DEFAULT_STATISTIC_CHOICES]

        params = StatisticsKind().validate_params({"statistics": [d.model_dump(mode="json") for d in defaults]})

        assert params.statistics == defaults


class TestVideo:
    def test_a_box_on_a_frame_is_measured_against_the_frame(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
        library = tmp_path / "library"
        dataset = create_dataset(
            library / "clips",
            DatasetInfo(
                id="clips", name="Clips", record=Record, entity=Entity, bbox=BBox, views={"video": SequenceFrame}
            ),
        )
        dataset.add_records({"records": [Record(id="r1")]})
        frame = SequenceFrame(
            id="f0", record_id="r1", logical_name="video", width=WIDTH, height=HEIGHT, timestamp=0.0, frame_index=0
        )
        dataset.add_data("sequence_frames", [frame], raise_or_warn="none")
        dataset.add_data("entities", [Entity(id="car", record_id="r1")], raise_or_warn="none")
        box = BBox(
            id="b1",
            record_id="r1",
            view_id="f0",
            entity_id="car",
            coords=[0.0, 0.0, 0.5, 0.5],
            format="xywh",
            is_normalized=True,
        )
        dataset.add_data("bboxes", [box], raise_or_warn="none")

        _run(library, [MEAN_BOX_AREA], dataset_id="clips")

        assert _rows(library, "record_statistics", "clips")["r1"]["bbox_area_mean_px"] == pytest.approx(
            0.5 * WIDTH * 0.5 * HEIGHT
        )

    def test_a_box_naming_its_frame_is_measured_against_that_frame(self, tmp_path: Path, monkeypatch) -> None:
        """A box of a sequence names the sequence's first view, and its own frame apart."""
        monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
        library = tmp_path / "library"
        info = DatasetInfo(
            id="clips", name="Clips", record=Record, entity=Entity, bbox=BBox, views={"video": SequenceFrame}
        )
        dataset = create_dataset(library / "clips", info)
        dataset.add_records({"records": [Record(id="r1")]})
        frames = [
            SequenceFrame(
                id=f"f{index}",
                record_id="r1",
                logical_name="video",
                width=WIDTH * (index + 1),
                height=HEIGHT,
                timestamp=float(index),
                frame_index=index,
            )
            for index in range(2)
        ]
        dataset.add_data("sequence_frames", frames, raise_or_warn="none")
        dataset.add_data("entities", [Entity(id="car", record_id="r1")], raise_or_warn="none")
        box = BBox(
            id="b1",
            record_id="r1",
            view_id="f0",
            frame_id="f1",
            entity_id="car",
            coords=[0.0, 0.0, 0.5, 0.5],
            format="xywh",
            is_normalized=True,
        )
        dataset.add_data("bboxes", [box], raise_or_warn="none")

        _run(library, [MEAN_BOX_AREA], dataset_id="clips")

        assert _rows(library, "record_statistics", "clips")["r1"]["bbox_area_mean_px"] == pytest.approx(
            0.5 * 2 * WIDTH * 0.5 * HEIGHT
        )
