# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Reading the explorer's records under one request: what a failure is answered."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from pixano.api import record_reads
from pixano.api.query import RecordQuery
from pixano.api.storage_errors import UNREADABLE, said_to_a_client
from pixano.datasets import Dataset
from pixano.datasets.queries.computed_columns import ComputedFilter, InvalidRecordFilter, RecordOrder


DATASET = SimpleNamespace(id="ds", path=Path("/srv/library/ds"), _DB_PATH=Dataset._DB_PATH)

SORTED_ON_A_STATISTIC = RecordQuery(
    where="(split = = 'x')",
    index_servable=True,
    computed_filter=ComputedFilter(sql='c."bbox_count" >= 1', columns=("bbox_count",)),
    order=RecordOrder(column="bbox_count", descending=True, on_computed=True),
)


def _failing(error: Exception):
    def read(*_args, **_kwargs):
        raise error

    return read


@pytest.mark.parametrize("read", ["neighbors", "matching"])
def test_a_raw_condition_lance_refuses_is_bad_input(monkeypatch, read: str) -> None:
    monkeypatch.setattr(record_reads, "record_neighbors", _failing(InvalidRecordFilter("unexpected '='")))
    monkeypatch.setattr(record_reads, "matching_record_ids", _failing(InvalidRecordFilter("unexpected '='")))

    with pytest.raises(HTTPException) as refused:
        if read == "neighbors":
            record_reads.read_neighbors(DATASET, SORTED_ON_A_STATISTIC, "r1", raw_where=True)
        else:
            record_reads.read_matching_ids(DATASET, SORTED_ON_A_STATISTIC, raw_where=True)

    assert refused.value.status_code == 400


@pytest.mark.parametrize("read", ["neighbors", "matching"])
def test_a_failure_of_the_server_is_not_answered_as_bad_input(monkeypatch, read: str) -> None:
    """A raw condition does not make every failure its own: reading the statistics may fail too."""
    monkeypatch.setattr(record_reads, "record_neighbors", _failing(RuntimeError("lance error")))
    monkeypatch.setattr(record_reads, "matching_record_ids", _failing(RuntimeError("lance error")))

    with pytest.raises(RuntimeError, match="lance error"):
        if read == "neighbors":
            record_reads.read_neighbors(DATASET, SORTED_ON_A_STATISTIC, "r1", raw_where=True)
        else:
            record_reads.read_matching_ids(DATASET, SORTED_ON_A_STATISTIC, raw_where=True)


def test_a_client_reads_why_its_condition_is_refused() -> None:
    assert said_to_a_client(RuntimeError("lance error: No field named colour"), DATASET) == (
        "lance error: No field named colour"
    )


@pytest.mark.parametrize("folder", ["/srv/library/ds/db", "srv/library/ds/db", "s3://bucket/library/ds/db"])
def test_the_file_that_an_error_names_is_for_the_log(caplog, folder: str) -> None:
    """LanceDB writes a path in more than one way: without its first slash, or as an address (API-100)."""
    error = RuntimeError(f"lance error: Object at location {folder}/records.lance/data/1.lance not found")

    assert said_to_a_client(error, DATASET) == UNREADABLE
    assert f"{folder}/records.lance" in caplog.text
