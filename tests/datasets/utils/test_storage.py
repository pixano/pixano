# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path

import lancedb
import pytest
from s3path import S3Path

from pixano.datasets import DatasetInfo
from pixano.datasets.io.testing import create_dataset
from pixano.datasets.utils.storage import connect
from pixano.schemas import BBox, Record
from pixano.statistics.definitions import StatisticChoices, StatisticLevel, StatisticMeasure, define_statistic
from pixano.statistics.registry import StatisticRegistry


def _format_of(table: Path) -> bytes:
    """The version of the format, which the last manifest of a table says after the name of the format."""
    manifest = sorted((table / "_versions").glob("*.manifest"))[0].read_bytes()
    return manifest.split(b"lance\x12\x03", 1)[1][:3]


def test_a_database_on_s3_is_named_by_its_uri(monkeypatch: pytest.MonkeyPatch) -> None:
    """An `S3Path` is a `Path`: LanceDB would look for a local folder."""
    named = []
    monkeypatch.setattr(lancedb, "connect", lambda uri, **_: named.append(uri))

    connect(S3Path("/bucket/library/ds/db"))

    assert named == ["s3://bucket/library/ds/db"]


def test_every_new_table_has_the_format_of_the_datasets_there(tmp_path: Path) -> None:
    """Those of a dataset, those that it gets later, and the statistics of the library."""
    dataset = create_dataset(tmp_path / "ds", DatasetInfo(name="ds", record=Record, bbox=BBox))
    dataset.add_records({"records": Record(id="r1")})
    dataset.ensure_record_embedding_space("clip", "", 4)
    choices = StatisticChoices(level=StatisticLevel.RECORD, element="bbox", measure=StatisticMeasure.COUNT)
    StatisticRegistry(tmp_path).add(define_statistic(choices, label="Boxes"))

    tables = [*tmp_path.glob("ds/db/*.lance"), *tmp_path.glob(".pixano/*.lance")]

    assert len(tables) == len(dataset.info.tables) + 1
    assert {_format_of(table) for table in tables} == {b"2.0"}
