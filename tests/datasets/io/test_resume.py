# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pixano.datasets import Dataset
from pixano.datasets.dataset_info import LAYOUT_VERSION
from pixano.datasets.io import ImportEngine, ImportSpec, source_fingerprint, stable_id
from pixano.datasets.io.engine import state_dir
from pixano.datasets.io.errors import ResumeError
from pixano.datasets.io.jobs import JobRunner, JobStore
from pixano.datasets.io.spec import IdPolicy
from pixano.datasets.io.testing import import_dataset, import_engine, open_dataset
from tests.datasets.io._toy_importer import ToyImporter
from tests.fixtures.deployment import catalogue_of


REPO_ROOT = Path(__file__).parents[2]


def _spec(name: str, mode: str = "create") -> ImportSpec:
    return ImportSpec.model_validate({"dataset": {"name": name, "workspace": "image"}, "format": "auto", "mode": mode})


def _sorted_ids(dataset: Dataset) -> dict[str, list[str]]:
    return {
        name: sorted(r["id"] for r in dataset.open_table(name).search().select(["id"]).limit(None).to_list())
        for name in dataset.info.tables
    }


class TestEngineResume:
    def test_resume_completes_a_failed_build_exactly(self, tmp_path: Path):
        # Control: uninterrupted import of the same source.
        control = ToyImporter(num_records=60, batch_size=5)
        result = import_dataset(tmp_path / "src", tmp_path / "control", _spec("ds"), importer=control)
        control_ids = _sorted_ids(open_dataset(result.dataset_path))

        # Failing run: importer dies mid-stream after some flushes committed.
        class DiesAt(ToyImporter):
            def iter_batches(self, source, spec, plan, cursor=None):
                for bundle in super().iter_batches(source, spec, plan, cursor=cursor):
                    if bundle.cursor and int(bundle.cursor.get("ordinal", 0)) == 40 and cursor is None:
                        raise RuntimeError("simulated crash")
                    yield bundle

        cursors: list[dict] = []
        engine = import_engine(tmp_path / "data", flush_rows=16, checkpoint=lambda c, n: cursors.append(dict(c)))
        with pytest.raises(RuntimeError, match="simulated crash"):
            import_dataset(
                tmp_path / "src",
                tmp_path / "data",
                _spec("ds"),
                importer=DiesAt(num_records=60, batch_size=5),
                engine=engine,
                job_id="job1",
            )
        # Staging preserved with committed flushes.
        staging = state_dir(tmp_path / "data") / "staging" / "ds-job1"
        assert staging.exists() and cursors, "staging must survive a crash after committed flushes"

        # Resume from the last committed cursor; boundary bundles replay as upserts.
        engine2 = import_engine(tmp_path / "data", flush_rows=16)
        resumed = import_dataset(
            tmp_path / "src",
            tmp_path / "data",
            _spec("ds"),
            importer=ToyImporter(num_records=60, batch_size=5),
            engine=engine2,
            job_id="job1",
            resume_cursor=cursors[-1],
        )
        assert not staging.exists()  # promoted
        resumed_ids = _sorted_ids(open_dataset(resumed.dataset_path))
        assert resumed_ids == control_ids  # zero duplicates, zero gaps

    @pytest.mark.parametrize(
        ("embedded", "by_uri", "kept"),
        [(4, 0, "embedded"), (0, 4, "filesystem"), (4, 4, "mixed"), (0, 0, "filesystem")],
    )
    @pytest.mark.parametrize("cut", ["before the end of its rows", "once it is whole"])
    def test_a_resumed_build_says_where_all_its_media_are(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, embedded: int, by_uri: int, kept: str, cut: str
    ):
        """The importer gives a resumed import what the first run had not committed: nothing, once it was whole."""

        class Mixed(ToyImporter):
            """Embedded images, then images by their address, then records without an image."""

            def iter_batches(self, source, spec, plan, cursor=None):
                for bundle in super().iter_batches(source, spec, plan, cursor=cursor):
                    for image in bundle.tables["images"]:
                        ordinal = numbers[image.id]
                        if ordinal >= embedded:
                            image.raw_bytes = b""
                            image.uri = f"https://example.com/{ordinal}.png" if ordinal < embedded + by_uri else ""
                    yield bundle

        numbers = {stable_id("toy", "image", number): number for number in range(10)}
        cursors: list[dict] = []

        def checkpoint(cursor: dict, _: dict) -> None:
            cursors.append(dict(cursor))
            if cut != "once it is whole" and cursor["ordinal"] == 8:
                raise RuntimeError("cut")

        def fail(*_: object, **__: object) -> None:
            raise RuntimeError("cut")

        def run(**options: object):
            engine = import_engine(tmp_path / "data", flush_rows=1, checkpoint=checkpoint if not options else None)
            importer = Mixed(num_records=10, batch_size=2)
            return import_dataset(
                "src", tmp_path / "data", _spec("ds"), importer=importer, engine=engine, job_id="job", **options
            )

        with monkeypatch.context() as patched, pytest.raises(RuntimeError, match="cut"):
            patched.setattr(ImportEngine, "_publish", fail)
            run()

        resumed = run(resume_cursor=cursors[-1])

        dataset = open_dataset(resumed.dataset_path)
        assert dataset.open_table("images").count_rows() == 10
        assert (resumed.storage_mode, dataset.info.storage_mode) == (kept, kept)

    def test_a_resumed_add_says_where_all_its_media_are(self, tmp_path: Path):
        """It is given none of the images that its first run added, by their address, to embedded ones."""
        import_dataset("src", tmp_path / "data", _spec("ds"), importer=ToyImporter(num_records=2))
        cursors: list[dict] = []

        def checkpoint(cursor: dict, _: dict) -> None:
            cursors.append(dict(cursor))
            raise RuntimeError("cut")

        def add(**options: object):
            engine = import_engine(tmp_path / "data", checkpoint=None if options else checkpoint)
            importer = ToyImporter(num_records=4, media="uri")
            spec = _spec("ds", mode="add").model_copy(update={"ids": IdPolicy(namespace="more")})
            return import_dataset(
                "src", tmp_path / "data", spec, importer=importer, engine=engine, job_id="job", **options
            )

        with pytest.raises(RuntimeError, match="cut"):
            add()

        assert add(resume_cursor=cursors[-1]).storage_mode == "mixed"

    def test_resume_without_staging_is_a_typed_error(self, tmp_path: Path):
        with pytest.raises(ResumeError, match="staging"):
            import_dataset(
                tmp_path / "src",
                tmp_path / "data",
                _spec("ds2"),
                importer=ToyImporter(num_records=4),
                job_id="ghost",
                resume_cursor={"ordinal": 2},
            )

    def test_non_resumable_importer_is_refused(self, tmp_path: Path):
        class NoResume(ToyImporter):
            supports_resume = False

        with pytest.raises(ResumeError, match="does not support resume"):
            import_dataset(
                tmp_path / "src",
                tmp_path / "data",
                _spec("ds3"),
                importer=NoResume(num_records=4),
                job_id="j",
                resume_cursor={"ordinal": 1},
            )

    def test_add_mode_resume_preserves_the_rollback_anchor(self, tmp_path: Path):
        base = ToyImporter(num_records=10, batch_size=5)
        first = import_dataset(tmp_path / "src", tmp_path / "data", _spec("ds4"), importer=base)
        dataset = open_dataset(first.dataset_path)
        pre_versions = {n: dataset.open_table(n).version for n in dataset.info.tables}

        # Interrupted add: import record written, some rows in.
        class DiesAt(ToyImporter):
            def iter_batches(self, source, spec, plan, cursor=None):
                for bundle in super().iter_batches(source, spec, plan, cursor=cursor):
                    if bundle.cursor and int(bundle.cursor.get("ordinal", 0)) == 30 and cursor is None:
                        raise RuntimeError("boom")
                    yield bundle

        cursors: list[dict] = []
        engine = import_engine(tmp_path / "data", flush_rows=8, checkpoint=lambda c, n: cursors.append(dict(c)))
        with pytest.raises(RuntimeError):
            import_dataset(
                tmp_path / "src",
                tmp_path / "data",
                _spec("ds4", mode="add"),
                importer=DiesAt(num_records=40, batch_size=5),
                engine=engine,
                job_id="addjob",
            )
        assert cursors

        resumed = import_dataset(
            tmp_path / "src",
            tmp_path / "data",
            _spec("ds4", mode="add"),
            importer=ToyImporter(num_records=40, batch_size=5),
            engine=import_engine(tmp_path / "data", flush_rows=8),
            job_id="addjob",
            resume_cursor=cursors[-1],
        )
        dataset = open_dataset(resumed.dataset_path)
        imported = catalogue_of(tmp_path / "data").find_import(dataset.incarnation, "addjob")
        assert imported is not None
        assert (imported.versions_before, imported.resumed) == (pre_versions, True)  # the anchor survives the resume
        assert dataset.open_table("records").count_rows() == 40

    def test_a_build_begun_at_another_layout_version_is_refused(self, tmp_path: Path, monkeypatch):
        """DATA-65: its tables were made by another release, and nothing completes them."""

        class DiesAtTheEnd(ToyImporter):
            def iter_batches(self, source, spec, plan, cursor=None):
                yield from super().iter_batches(source, spec, plan, cursor=cursor)
                raise RuntimeError("boom")

        cursors: list[dict] = []
        engine = import_engine(tmp_path / "data", flush_rows=8, checkpoint=lambda c, n: cursors.append(dict(c)))
        with monkeypatch.context() as older:
            older.setattr(source_fingerprint, "LAYOUT_VERSION", LAYOUT_VERSION - 1)
            with pytest.raises(RuntimeError):
                import_dataset(
                    tmp_path / "src",
                    tmp_path / "data",
                    _spec("ds5"),
                    importer=DiesAtTheEnd(num_records=20, batch_size=5),
                    engine=engine,
                    job_id="older",
                )

        with pytest.raises(ResumeError, match=rf"layout version {LAYOUT_VERSION - 1}.* only version {LAYOUT_VERSION}"):
            import_dataset(
                tmp_path / "src",
                tmp_path / "data",
                _spec("ds5"),
                importer=ToyImporter(num_records=20, batch_size=5),
                job_id="older",
                resume_cursor=cursors[-1],
            )


class TestKill9Resume:
    def test_sigkill_mid_import_then_resume_matches_control(self, tmp_path: Path):
        # Control run in-process.
        control = import_dataset(
            tmp_path / "src", tmp_path / "control", _spec("k9"), importer=ToyImporter(num_records=80, batch_size=4)
        )
        control_ids = _sorted_ids(open_dataset(control.dataset_path))

        # Victim run in a subprocess through the JOB RUNNER (cursor persisted in the store).
        data_dir = tmp_path / "data"
        (data_dir / "library").mkdir(parents=True)
        script = f"""
import sys
sys.path.insert(0, {str(REPO_ROOT)!r})
from pathlib import Path
from pixano.datasets.io import ImportSpec
from pixano.datasets.io.jobs import JobStore
from pixano.datasets.io.testing import import_dataset, import_engine
from tests.datasets.io._toy_importer import ToyImporter
import time

data_dir = Path({str(data_dir)!r})
store = JobStore.for_data_dir(data_dir)
job = store.create_job("import", dataset="k9")
store.update_job(job.id, status="running")
print(job.id, flush=True)

class Slow(ToyImporter):
    def iter_batches(self, source, spec, plan, cursor=None):
        for bundle in super().iter_batches(source, spec, plan, cursor=cursor):
            time.sleep(0.02)
            yield bundle

engine = import_engine(data_dir, flush_rows=8,
                      checkpoint=lambda c, n: store.update_job(job.id, cursor=dict(c)))
import_dataset({str(tmp_path / "src")!r}, data_dir,
               ImportSpec.model_validate({{"dataset": {{"name": "k9", "workspace": "image"}}, "mode": "create"}}),
               importer=Slow(num_records=80, batch_size=4), engine=engine, job_id=job.id)
"""
        proc = subprocess.Popen(
            [sys.executable, "-c", script],
            stdout=subprocess.PIPE,
            text=True,
            env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        )
        assert proc.stdout is not None
        job_id = proc.stdout.readline().strip()
        deadline = time.monotonic() + 30
        store = JobStore.for_data_dir(data_dir)
        while time.monotonic() < deadline:
            job = store.get_job(job_id)
            if job and job.cursor and int(job.cursor.get("ordinal", 0)) >= 24:
                break
            time.sleep(0.05)
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(timeout=10)

        job = store.get_job(job_id)
        assert job is not None and job.cursor, "a checkpoint must have been persisted before the kill"
        flipped = store.mark_interrupted_on_boot(pid_check=lambda pid: False)
        assert job_id in flipped

        # Resume in-process from the persisted cursor.
        resumed = import_dataset(
            tmp_path / "src",
            data_dir,
            _spec("k9"),
            importer=ToyImporter(num_records=80, batch_size=4),
            engine=import_engine(data_dir, flush_rows=8),
            job_id=job_id,
            resume_cursor=dict(job.cursor),
        )
        assert _sorted_ids(open_dataset(resumed.dataset_path)) == control_ids
