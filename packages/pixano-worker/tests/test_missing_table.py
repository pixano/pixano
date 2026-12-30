# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A dataset that lacks a table that a job writes into is refused as the job is planned, by its name (JOB-162).

Its description may still declare the table, whose files are gone. `drop_tables` tells of one that it does not
declare either.
"""

import shutil
import threading
from pathlib import Path
from typing import Any

import pytest
from pixano_worker import runner
from pixano_worker.kinds.base import JobKind
from pixano_worker.kinds.detection import DetectionKind
from pixano_worker.kinds.segmentation import SegmentationKind
from pixano_worker.kinds.statistics import StatisticsKind
from pixano_worker.kinds.tracking import TrackingKind

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io.testing import catalogue_of, create_dataset, open_dataset
from pixano.schemas import BBox, Entity, Image, Record, SequenceFrame
from pixano.statistics.definitions import StatisticChoices, StatisticLevel, StatisticMeasure, define_statistic


def _statistics(level: StatisticLevel) -> dict[str, Any]:
    choices = StatisticChoices(level=level, measure=StatisticMeasure.COUNT, element="bbox")
    return {"statistics": [define_statistic(choices).model_dump(mode="json")]}


SEGMENTATION = (SegmentationKind(), {"model": "sam"})
DETECTION = (DetectionKind(), {"model": "yolo", "classes": ["car"]})
TRACKING = (TrackingKind(), {"model": "sam", "output": "both"})


@pytest.mark.parametrize(
    ("kind", "params", "table"),
    [
        (*SEGMENTATION, "masks"),
        (*SEGMENTATION, "bboxes"),
        (*SEGMENTATION, "entities"),
        (*DETECTION, "bboxes"),
        (*DETECTION, "entities"),
        (*TRACKING, "masks"),
        (*TRACKING, "bboxes"),
        (*TRACKING, "tracklets"),
        (StatisticsKind(), _statistics(StatisticLevel.RECORD), "record_statistics"),
        (StatisticsKind(), _statistics(StatisticLevel.ENTITY), "entity_statistics"),
    ],
    ids=lambda value: getattr(value, "name", value) if not isinstance(value, dict) else "",
)
def test_a_table_whose_files_are_gone_refuses_the_job(
    tmp_path: Path, kind: JobKind[Any], params: dict[str, Any], table: str
) -> None:
    path = tmp_path / "library" / "ds"
    info = DatasetInfo(id="ds", name="Shapes", record=Record, entity=Entity, views={"a": Image, "b": SequenceFrame})
    dataset = create_dataset(path, info)
    dataset.add_records(
        {
            "records": [Record(id="r")],
            "entities": [Entity(id="e", record_id="r")],
            "images": [Image(id="v", record_id="r", logical_name="a", uri="a.png", width=4, height=4)],
            "bboxes": [
                BBox(
                    id="b",
                    record_id="r",
                    view_id="v",
                    entity_id="e",
                    coords=[0, 0, 1, 1],
                    format="xywh",
                    is_normalized=True,
                )
            ],
        },
        check_integrity="none",
    )
    shutil.rmtree(path / Dataset._DB_PATH / f"{table}.lance")
    revision = open_dataset(path).description.revision

    with pytest.raises(ValueError, match=f"this dataset has no '{table}' table"):
        runner._plan_and_prepare(
            kind,
            catalogue_of(tmp_path / "library"),
            "ds",
            None,
            "job",
            kind.validate_params(params),
            threading.Event(),
        )

    after = open_dataset(path)
    assert table in after.info.tables
    assert table not in after._db_connection.list_tables().tables
    assert after.description.revision == revision
