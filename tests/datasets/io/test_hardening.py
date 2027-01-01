# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The P5.4 hardening matrix (spec §8/§14.15): crash cells, retries, GC, typed guards."""

import json
import os
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from pixano.datasets.io import ImportSpec
from pixano.datasets.io import engine as engine_module
from pixano.datasets.io.engine import ImportEngine, state_dir
from pixano.datasets.io.errors import UnsupportedStorageError
from pixano.datasets.io.jobs import JobStore, boot_recover
from pixano.datasets.io.testing import catalogue_of, import_dataset, import_engine, open_dataset
from pixano.datasets.locking import dataset_mutation_lock
from tests.datasets.io._toy_importer import ToyImporter
from tests.fixtures.storage import count_stored, cut


def _spec(name: str, mode: str = "create") -> ImportSpec:
    return ImportSpec.model_validate({"dataset": {"name": name, "workspace": "image"}, "mode": mode})


def _tree_ids(dataset_dir: Path) -> dict[str, list[str]]:
    dataset = open_dataset(dataset_dir)
    return {
        name: sorted(r["id"] for r in dataset.open_table(name).search().select(["id"]).limit(None).to_list())
        for name in dataset.info.tables
    }


class Crash(BaseException):
    """The process stops here: nothing after it runs, not even what cleans up."""


@dataclass(frozen=True)
class CrashedOverwrite:
    """What an overwrite leaves that a crash stops between its two renames: the old dataset is in the trash.

    Attributes:
        target: The folder of the old dataset, which holds 3 records and is not there.
        staging: The new one, which holds 5.
        trash: Where the old one is.
        journal: The journal of the move.
    """

    target: Path
    staging: Path
    trash: Path
    journal: Path


def crash_an_overwrite(data_dir: Path) -> CrashedOverwrite:
    """Overwrite the dataset `ds`, until the crash."""
    old = import_dataset("unused-source", data_dir, _spec("ds"), importer=ToyImporter(num_records=3))
    rename = engine_module._rename_with_retry

    def crashing(source: Path, target: Path) -> None:
        rename(source, target)
        raise Crash

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(engine_module, "_rename_with_retry", crashing)
        patch.setattr(engine_module._Publication, "settle", MagicMock(side_effect=Crash))
        with pytest.raises(Crash):
            import_dataset(
                "unused-source", data_dir, _spec("ds", mode="overwrite"), importer=ToyImporter(num_records=5)
            )
    (journal,) = (state_dir(data_dir) / "journal").iterdir()
    moved = json.loads(journal.read_text())
    return CrashedOverwrite(old.dataset_path, Path(moved["staging"]), Path(moved["trash"]), journal)


def _recover(data_dir: Path) -> Sequence[str]:
    return boot_recover(data_dir, catalogue_of(data_dir / "library"))


class TestWindowsRenameRetry:
    def test_promote_retries_on_permission_error(self, tmp_path: Path, monkeypatch):
        calls = {"n": 0}
        real_rename = os.rename

        def flaky_rename(src, dst):
            calls["n"] += 1
            if calls["n"] <= 2:
                raise PermissionError("simulated Windows lock")
            return real_rename(src, dst)

        monkeypatch.setattr(engine_module.os, "rename", flaky_rename)
        monkeypatch.setattr(engine_module.time, "sleep", lambda s: None)
        result = import_dataset(
            tmp_path / "src", tmp_path / "data", _spec("winds"), importer=ToyImporter(num_records=2)
        )
        assert calls["n"] >= 3  # two failures + the successful attempt
        assert open_dataset(result.dataset_path).open_table("records").count_rows() == 2

    def test_retry_exhaustion_raises(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(engine_module.os, "rename", lambda s, d: (_ for _ in ()).throw(PermissionError("lock")))
        monkeypatch.setattr(engine_module.time, "sleep", lambda s: None)
        with pytest.raises(PermissionError):
            import_dataset(tmp_path / "src", tmp_path / "data", _spec("winds2"), importer=ToyImporter(num_records=2))


class TestBootGc:
    @pytest.mark.parametrize("replay_failure", ["busy", "rename_error", "invalid_journal"])
    def test_failed_or_busy_replay_preserves_both_swap_candidates(self, tmp_path, monkeypatch, replay_failure):
        crashed = crash_an_overwrite(tmp_path)
        journal_contents = crashed.journal.read_text()
        if replay_failure == "busy":
            with dataset_mutation_lock(crashed.target), ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_recover, tmp_path).result(timeout=10)
        elif replay_failure == "rename_error":
            with monkeypatch.context() as patch:
                patch.setattr(engine_module.os, "rename", MagicMock(side_effect=PermissionError("not now")))
                patch.setattr(engine_module.time, "sleep", lambda s: None)
                _recover(tmp_path)
        else:
            crashed.journal.write_text("{incomplete journal")
            _recover(tmp_path)

        assert not crashed.target.exists()
        assert count_stored(crashed.trash, "records") == 3
        assert count_stored(crashed.staging, "records") == 5
        assert crashed.journal.exists()

        crashed.journal.write_text(journal_contents)
        _recover(tmp_path)
        assert open_dataset(crashed.target).open_table("records").count_rows() == 3  # nothing was committed
        assert not crashed.staging.exists() and not crashed.trash.exists() and not crashed.journal.exists()

    def test_python_build_without_job_row_survives_concurrent_boot_gc(self, tmp_path):
        data_dir = tmp_path / "data"
        checkpoints = []

        def run_gc_between_flushes(cursor, counts):
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(_recover, data_dir).result(timeout=10)
            (staged,) = (state_dir(data_dir) / "staging").glob("*-python-job")
            assert staged.is_dir()
            checkpoints.append(cursor)

        result = import_dataset(
            tmp_path / "source",
            data_dir,
            _spec("ds"),
            importer=ToyImporter(num_records=6, batch_size=2),
            engine=import_engine(data_dir, flush_rows=1, checkpoint=run_gc_between_flushes),
            job_id="python-job",
        )
        assert checkpoints
        assert open_dataset(result.dataset_path).open_table("records").count_rows() == 6

    def test_trash_and_dead_staging_reclaimed_resumable_kept(self, tmp_path: Path):
        data_dir = tmp_path / "data"
        (data_dir / "library").mkdir(parents=True)
        state = state_dir(data_dir)
        (state / "trash" / "old-ds").mkdir(parents=True)
        (state / "staging" / "ds-deadjob").mkdir(parents=True)
        (state / "staging" / "ds-livejob").mkdir(parents=True)

        store = JobStore.for_data_dir(data_dir)
        live = store.create_job("import")
        # Rename the staged dir to carry the real job id, then mark it interrupted.
        os.rename(state / "staging" / "ds-livejob", state / "staging" / f"ds-{live.id}")
        store.update_job(live.id, status="running", pid=999_999_999)

        _recover(data_dir)

        assert not (state / "trash").exists()
        assert not (state / "staging" / "ds-deadjob").exists()  # no job -> reclaimed
        assert (state / "staging" / f"ds-{live.id}").exists()  # interrupted -> resumable, kept

    @staticmethod
    def _left_behind(data_dir: Path) -> list[Path]:
        """Of two datasets, what a swap and an import left; and an old upload, which is looked at last."""
        state = state_dir(data_dir)
        left = [state / "trash" / "a-1", state / "trash" / "b-1", state / "staging" / "a-2", state / "staging" / "b-2"]
        for folder in (*left, state / "uploads" / "old"):
            folder.mkdir(parents=True)
        os.utime(state / "uploads" / "old", (time.time() - 48 * 3600,) * 2)
        return [*left, state / "uploads" / "old"]

    def test_a_linked_dataset_whose_storage_is_missing_does_not_stop_it(self, tmp_path: Path):
        (tmp_path / "library").mkdir()
        (tmp_path / "library" / "a").symlink_to(tmp_path / "not mounted" / "a")
        of_a, of_b, of_a_too, of_b_too, upload = self._left_behind(tmp_path)

        _recover(tmp_path)

        assert of_a.is_dir() and of_a_too.is_dir()  # they may be all that is left of it
        assert not of_b.exists() and not of_b_too.exists() and not upload.exists()

    def test_it_leaves_no_lock_for_a_dataset_that_is_not_there(self, tmp_path: Path):
        """The folder of a dataset has its ID, and not the name that its staging bears."""
        library = tmp_path / "library"
        library.mkdir()
        left = self._left_behind(tmp_path)

        _recover(tmp_path)

        assert not any(folder.exists() for folder in left)
        assert list(library.iterdir()) == []

    @pytest.mark.parametrize("lost", ["cut", "unmounted"])
    def test_nothing_goes_once_the_library_is_lost(self, tmp_path: Path, monkeypatch, lost: str):
        """It was there when the server started to look, and what is left may be all that there is of a dataset."""
        (tmp_path / "library").mkdir()
        *of_datasets, _ = self._left_behind(tmp_path)
        is_there, first = os.path.isdir, iter([True])

        with monkeypatch.context() as patched:

            def then_lost(path):
                found = is_there(path)
                if Path(path) == tmp_path / "library" and next(first, False):
                    if lost == "cut":
                        cut(patched, tmp_path / "library")
                    else:
                        (tmp_path / "library").rename(tmp_path / "elsewhere")
                return found

            patched.setattr("pixano.datasets.io.jobs.os.path.isdir", then_lost)
            _recover(tmp_path)

        assert all(folder.is_dir() for folder in of_datasets)

    def test_a_trash_waits_for_the_writer_of_a_dataset_whose_id_has_a_hyphen(self, tmp_path: Path):
        trashed = state_dir(tmp_path) / "trash" / "my-id-job1"
        trashed.mkdir(parents=True)
        (tmp_path / "library" / "my-id").mkdir(parents=True)

        with dataset_mutation_lock(tmp_path / "library" / "my-id"), ThreadPoolExecutor(1) as pool:
            pool.submit(_recover, tmp_path).result(timeout=10)
        assert trashed.is_dir()

        _recover(tmp_path)
        assert not trashed.exists()

    def test_nor_does_a_library_whose_storage_does_not_answer(self, tmp_path: Path, monkeypatch):
        (tmp_path / "library").mkdir()
        *of_datasets, upload = self._left_behind(tmp_path)

        with monkeypatch.context() as patched:
            cut(patched, tmp_path / "library")
            _recover(tmp_path)

        assert all(folder.is_dir() for folder in of_datasets)
        assert not upload.exists()

    def test_old_recoverable_jobs_survive_more_than_1000_completed_jobs(self, tmp_path: Path):
        store = JobStore.for_data_dir(tmp_path)
        state = state_dir(tmp_path)
        upload = state / "uploads" / "old-session"
        upload.mkdir(parents=True)
        os.utime(upload, (time.time() - 48 * 3600,) * 2)
        failed = store.create_job("import", spec={"__source": str(upload)})
        store.update_job(failed.id, status="error", cursor={"ordinal": 1})
        dead = store.create_job("import")
        store.update_job(dead.id, status="running", pid=999_999_999)
        for job in (failed, dead):
            (state / "staging" / f"ds-{job.id}").mkdir(parents=True)
        for _ in range(1001):
            completed = store.create_job("import")
            store.update_job(completed.id, status="done")

        assert dead.id in _recover(tmp_path)
        assert store.get_job(dead.id).status == "interrupted"
        for job in (failed, dead):
            assert (state / "staging" / f"ds-{job.id}").is_dir()
        assert upload.is_dir()

    @pytest.mark.parametrize("status", ["done", "cancelled", "rolled_back", "error"])
    def test_non_resumable_staging_is_removed(self, tmp_path: Path, status: str):
        store = JobStore.for_data_dir(tmp_path)
        job = store.create_job("import")
        store.update_job(job.id, status=status)
        staged = state_dir(tmp_path) / "staging" / f"ds-{job.id}"
        staged.mkdir(parents=True)

        # Without the library, this may be all that is left of a dataset.
        _recover(tmp_path)
        assert staged.exists()

        (tmp_path / "library").mkdir()
        _recover(tmp_path)
        assert not staged.exists()

    def test_orphan_uploads_have_a_24_hour_grace_period(self, tmp_path: Path):
        uploads = state_dir(tmp_path) / "uploads"
        fresh, expired = uploads / "fresh", uploads / "expired"
        fresh.mkdir(parents=True)
        expired.mkdir()
        os.utime(expired, (time.time() - 48 * 3600,) * 2)
        _recover(tmp_path)
        assert fresh.is_dir()
        assert not expired.exists()


class TestTypedStorageGuards:
    def test_engine_rejects_non_path_data_dir(self):
        with pytest.raises(UnsupportedStorageError, match="local filesystem"):
            ImportEngine("s3://bucket/data", MagicMock())  # type: ignore[arg-type]
