# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from pixano.datasets import Dataset
from pixano.datasets.import_record import ImportRecord
from pixano.datasets.io import ImportSpec
from pixano.datasets.io.errors import JobStateError
from pixano.datasets.io.testing import import_dataset, import_engine, open_dataset
from pixano.datasets.utils.errors import DatasetBusyError
from pixano.statistics.definitions import StatisticLevel
from tests.datasets.io._toy_importer import ToyImporter
from tests.fixtures.deployment import catalogue_of


# How many tables LanceDB's `table_names()` lists unless told otherwise.
LISTING_PAGE = 10
# The vectors' dimension of the embeddings models a test gives a dataset: any, they hold none.
EMBEDDING_DIM = 4


def _spec(name: str, mode: str = "create", namespace: str = "") -> ImportSpec:
    payload: dict = {"dataset": {"name": name, "workspace": "image"}, "mode": mode}
    if namespace:
        payload["ids"] = {"namespace": namespace}
    return ImportSpec.model_validate(payload)


def _counts(dataset: Dataset) -> dict[str, int]:
    return {name: dataset.open_table(name).count_rows() for name in dataset.info.tables}


def _imported(dataset: Dataset, job_id: str) -> ImportRecord:
    """What an import left in a dataset."""
    record = catalogue_of(dataset.path.parent.parent).find_import(dataset.incarnation, job_id)
    assert record is not None
    return record


@pytest.fixture()
def base_dataset(tmp_path: Path) -> tuple[Path, dict[str, int]]:
    import_dataset(
        tmp_path / "src", tmp_path / "data", _spec("ds", namespace="base"), importer=ToyImporter(num_records=10)
    )
    dataset = open_dataset(tmp_path / "data" / "library" / "ds")
    return tmp_path, _counts(dataset)


class TestRollback:
    def test_clean_add_rollback_restores_versions(self, base_dataset):
        tmp_path, before = base_dataset
        result = import_dataset(
            tmp_path / "src2",
            tmp_path / "data",
            _spec("ds", mode="add", namespace="added"),
            importer=ToyImporter(num_records=7),
            job_id="addjob",
        )
        dataset = open_dataset(result.dataset_path)
        assert dataset.open_table("records").count_rows() == 17

        removed = import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "addjob")
        assert removed == {}  # fast path: version restore
        assert _counts(open_dataset(result.dataset_path)) == before

    def test_the_record_of_an_import_stays_after_its_rollback_which_happens_once(self, base_dataset):
        """What the import was is still known (IO-60); the versions that it began from are not to be restored again."""
        tmp_path, _ = base_dataset
        result = import_dataset(
            tmp_path / "src2",
            tmp_path / "data",
            _spec("ds", mode="add", namespace="added"),
            importer=ToyImporter(num_records=7),
            job_id="addjob",
        )
        dataset = open_dataset(result.dataset_path)
        before = _imported(dataset, "addjob")

        import_engine(tmp_path / "data").rollback(dataset, "addjob")

        after = _imported(dataset, "addjob")
        assert after == replace(before, versions_before=None, versions_after=None, revision_after=None)
        assert (after.table_counts["records"], after.named_namespace) == (7, "added")
        with pytest.raises(JobStateError, match="Nothing to restore"):
            import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "addjob")

    def test_rollback_of_a_dataset_of_more_tables_than_a_listing_page(self, base_dataset):
        """LanceDB lists ten tables unless told otherwise; a dataset of more must still roll back."""
        tmp_path, _ = base_dataset
        dataset = open_dataset(tmp_path / "data" / "library" / "ds")
        # A table per embeddings model, until the dataset holds more tables than a listing page.
        for model in range(LISTING_PAGE + 1 - len(dataset.info.tables)):
            dataset.ensure_record_embedding_space(f"model-{model}", "", dim=EMBEDDING_DIM)
        before = _counts(open_dataset(dataset.path))
        assert len(before) > LISTING_PAGE
        result = import_dataset(
            tmp_path / "src2",
            tmp_path / "data",
            _spec("ds", mode="add", namespace="added"),
            importer=ToyImporter(num_records=7),
            job_id="addjob",
        )

        import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "addjob")

        assert _counts(open_dataset(result.dataset_path)) == before

    def test_rollback_after_concurrent_edit_refuses_without_changes(self, base_dataset):
        tmp_path, before = base_dataset
        result = import_dataset(
            tmp_path / "src2",
            tmp_path / "data",
            _spec("ds", mode="add", namespace="added"),
            importer=ToyImporter(num_records=7),
            job_id="addjob2",
        )
        dataset = open_dataset(result.dataset_path)

        # Interleaved user edit: a GUI-created record AFTER the import.
        from pixano.schemas import Record

        dataset.add_records({"records": Record(id="user_manual_row")}, check_integrity="none")

        versions = {name: dataset.open_table(name).version for name in dataset.info.tables}
        with pytest.raises(JobStateError, match="changed since"):
            import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "addjob2")
        after = open_dataset(result.dataset_path)
        assert after.open_table("records").count_rows() == before["records"] + 8
        assert after.get_data("records", ids="user_manual_row") is not None  # edit survives
        assert {name: after.open_table(name).version for name in after.info.tables} == versions
        assert _imported(after, "addjob2").versions_before is not None

    @pytest.mark.parametrize("invalid_anchor", ["unfinished", "missing_table", "missing_version", "later_version"])
    def test_prevalidates_every_table_before_restoring(self, base_dataset, invalid_anchor):
        tmp_path, _ = base_dataset
        result = import_dataset(
            tmp_path / "src2",
            tmp_path / "data",
            _spec("ds", "add", "added"),
            importer=ToyImporter(num_records=3),
            job_id="guarded",
        )
        dataset = open_dataset(result.dataset_path)
        record = _imported(dataset, "guarded")
        if invalid_anchor == "unfinished":
            record = replace(record, versions_after=None, revision_after=None)
        elif invalid_anchor == "missing_table":
            with dataset.write_lock():
                dataset._db_connection.drop_table("images")
        elif invalid_anchor == "missing_version":
            record = replace(record, versions_before={**record.versions_before, "images": 999999})
        else:
            # Even a raw Lance write, of which the catalogue knows nothing, is detected.
            dataset.open_table("images").delete("id = 'missing'")
        catalogue_of(tmp_path / "data").save_import(dataset.incarnation, record)
        names = [name for name in dataset.info.tables if name != "images" or invalid_anchor != "missing_table"]
        versions = {name: open_dataset(result.dataset_path).open_table(name).version for name in names}
        with pytest.raises(JobStateError):
            import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "guarded")
        assert {name: open_dataset(result.dataset_path).open_table(name).version for name in names} == versions

    @pytest.mark.parametrize("change", ["another space", "the same model again", "the description alone"])
    def test_a_change_of_the_embeddings_or_the_description_refuses_it(self, base_dataset, change: str):
        """IO-65: a space may hold vectors of the records that the import added."""
        tmp_path, _ = base_dataset
        dataset = open_dataset(tmp_path / "data" / "library" / "ds")
        dataset.ensure_record_embedding_space("clip", "", dim=EMBEDDING_DIM)
        result = import_dataset(
            tmp_path / "src2",
            tmp_path / "data",
            _spec("ds", "add", "added"),
            importer=ToyImporter(num_records=3),
            job_id="embedded",
        )
        dataset = open_dataset(result.dataset_path)
        if change == "another space":
            dataset.ensure_record_embedding_space("siglip", "", dim=EMBEDDING_DIM)
        elif change == "the same model again":
            dataset.empty_model_record_embeddings("clip")
        else:
            dataset.set_storage_mode("mixed" if dataset.info.storage_mode != "mixed" else "embedded")
        held = _counts(open_dataset(result.dataset_path))

        with pytest.raises(JobStateError, match="changed since"):
            import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "embedded")

        assert _counts(open_dataset(result.dataset_path)) == held

    def test_rollback_holds_lock_through_restore(self, base_dataset, monkeypatch):
        from lancedb.table import LanceTable

        from pixano.schemas import Record

        tmp_path, _ = base_dataset
        result = import_dataset(
            tmp_path / "src2",
            tmp_path / "data",
            _spec("ds", "add", "added"),
            importer=ToyImporter(num_records=3),
            job_id="locked",
        )
        writer = open_dataset(result.dataset_path)
        original_restore = LanceTable.restore
        attempted = []

        def restore_with_competing_writer(table, *args, **kwargs):
            with ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(writer.add_records, {"records": Record(id="later")}, check_integrity="none")
                with pytest.raises(DatasetBusyError):
                    future.result(timeout=10)
            attempted.append(True)
            return original_restore(table, *args, **kwargs)

        monkeypatch.setattr(LanceTable, "restore", restore_with_competing_writer)
        import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "locked")
        assert attempted
        assert open_dataset(result.dataset_path).get_data("records", ids="later") is None

    def test_resumed_add_cannot_rollback_edits_during_interruption(self, base_dataset):
        from pixano.schemas import Record

        tmp_path, _ = base_dataset
        cursors = []

        class Interrupted(ToyImporter):
            def iter_batches(self, source, spec, plan, cursor=None):
                for bundle in super().iter_batches(source, spec, plan, cursor):
                    yield bundle
                    raise RuntimeError("interrupted")

        with pytest.raises(RuntimeError, match="interrupted"):
            import_dataset(
                tmp_path / "src2",
                tmp_path / "data",
                _spec("ds", "add", "added"),
                importer=Interrupted(num_records=6, batch_size=2),
                job_id="resumed",
                engine=import_engine(tmp_path / "data", flush_rows=1, checkpoint=lambda c, n: cursors.append(c)),
            )
        dataset = open_dataset(tmp_path / "data" / "library" / "ds")
        dataset.add_records({"records": Record(id="during_gap")}, check_integrity="none")
        result = import_dataset(
            tmp_path / "src2",
            tmp_path / "data",
            _spec("ds", "add", "added"),
            importer=ToyImporter(num_records=6, batch_size=2),
            job_id="resumed",
            resume_cursor=cursors[-1],
        )
        with pytest.raises(JobStateError, match="resumed"):
            import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "resumed")
        assert open_dataset(result.dataset_path).get_data("records", ids="during_gap") is not None

    def test_rollback_of_an_import_that_added_nothing_here_is_a_typed_error(self, base_dataset):
        tmp_path, _ = base_dataset
        with pytest.raises(JobStateError, match="Nothing to restore"):
            import_engine(tmp_path / "data").rollback(open_dataset(tmp_path / "data" / "library" / "ds"), "ghost")

    def test_runner_rollback_flips_job_status(self, base_dataset):
        tmp_path, before = base_dataset
        from pixano.datasets.io.jobs import JobRunner, JobStore

        store = JobStore.for_data_dir(tmp_path / "data")
        runner = JobRunner(store, tmp_path / "data", catalogue_of(tmp_path / "data"))
        job = runner.submit_import(
            str(tmp_path / "src3"),
            {"dataset": {"name": "ds", "workspace": "image"}, "mode": "add", "ids": {"namespace": "j3"}},
        )
        # The registry can't detect a toy source; run the import directly instead.
        runner.join(timeout=30)
        final = store.get_job(job.id)
        if final.status != "done":
            imported = import_dataset(
                tmp_path / "src3",
                tmp_path / "data",
                _spec("ds", mode="add", namespace="j3"),
                importer=ToyImporter(num_records=3),
                job_id=job.id,
            )
            store.update_job(job.id, status="done", dataset=imported.dataset_id)

        runner.rollback(job.id)
        assert store.get_job(job.id).status == "rolled_back"
        assert (
            open_dataset(tmp_path / "data" / "library" / "ds").open_table("records").count_rows() == before["records"]
        )

    def test_rollback_restamps_storage_mode(self, tmp_path: Path):
        # Base: embedded-only. Add: uri-mode rows -> mixed. Rollback -> embedded again.
        import_dataset(
            tmp_path / "src",
            tmp_path / "data",
            _spec("mix", namespace="base"),
            importer=ToyImporter(num_records=4, media="embed"),
        )
        result = import_dataset(
            tmp_path / "src2",
            tmp_path / "data",
            _spec("mix", mode="add", namespace="added"),
            importer=ToyImporter(num_records=3, media="uri"),
            job_id="mixjob",
        )
        assert open_dataset(result.dataset_path).info.storage_mode == "mixed"

        import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "mixjob")
        assert open_dataset(result.dataset_path).info.storage_mode == "embedded"


class TestRollbackWithStatistics:
    """A dataset's statistics live in tables of its own (backend-processing §22.3): an add import
    leaves them as they are, and so does its rollback."""

    @staticmethod
    def _compute(dataset: Dataset, values: dict[str, int]) -> None:
        dataset.ensure_statistic_columns(StatisticLevel.RECORD, {"bbox_count": "int"})
        dataset.write_statistic_values(
            StatisticLevel.RECORD,
            [{"record_id": record_id, "bbox_count": count} for record_id, count in values.items()],
            {"bbox_count": "int"},
        )

    @staticmethod
    def _values(dataset: Dataset) -> dict[str, int]:
        return {row["id"]: row["bbox_count"] for row in dataset.open_table("record_statistics").to_arrow().to_pylist()}

    def _add(self, tmp_path: Path, job_id: str):
        return import_dataset(
            tmp_path / "src2",
            tmp_path / "data",
            _spec("ds", mode="add", namespace="added"),
            importer=ToyImporter(num_records=3),
            job_id=job_id,
        )

    def test_statistics_computed_before_an_add_are_as_they_were_after_its_rollback(self, base_dataset):
        tmp_path, _before = base_dataset
        dataset = open_dataset(tmp_path / "data" / "library" / "ds")
        first = dataset.get_data("records", limit=2)
        self._compute(dataset, {first[0].id: 1, first[1].id: 2})
        computed = self._values(dataset)

        result = self._add(tmp_path, "statsadd")
        assert self._values(open_dataset(result.dataset_path)) == computed
        import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "statsadd")

        assert self._values(open_dataset(result.dataset_path)) == computed

    def test_statistics_computed_after_an_add_keep_it_from_being_rolled_back(self, base_dataset):
        tmp_path, _before = base_dataset
        result = self._add(tmp_path, "statsadd2")
        dataset = open_dataset(result.dataset_path)

        self._compute(dataset, {record.id: 4 for record in dataset.get_data("records", limit=3)})

        with pytest.raises(JobStateError, match="changed since"):
            import_engine(tmp_path / "data").rollback(open_dataset(result.dataset_path), "statsadd2")
        assert set(self._values(open_dataset(result.dataset_path)).values()) == {4}
