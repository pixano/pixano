# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""An import adds only to a dataset of this release's layout version, and makes every dataset at it (DATA-65).

A dataset of another version is refused when the import is analyzed, and again when it would ingest
on a plan analyzed without the dataset, before anything is written. Either way, the import ends on the
error that names both versions, a `PixanoDataError` as any error that ends an import (IO-116), and so
does the job that runs it. An overwrite replaces it: that is importing it again.
"""

import json
from pathlib import Path

import pytest

from pixano.datasets import Dataset
from pixano.datasets.io import ImportSpec, SpecValidationError, analyze, import_dataset
from pixano.datasets.io.engine import ImportEngine, state_dir
from pixano.datasets.io.errors import ResumeError
from pixano.datasets.io.jobs import JobRunner, JobStore
from pixano.datasets.utils.errors import DatasetSpecVersionError
from tests.datasets.io._toy_importer import ToyImporter
from tests.fixtures.spec_version import OTHER_SPEC_VERSIONS, files_of, refusal, set_spec_version


# Pixel values that the dataset does not declare: an import that adds them is refused for them too.
DEPTH = {"modality": "depth", "dtype": "uint16"}


def _payload(mode: str, pixel_values: dict | None = None) -> dict:
    payload: dict = {"dataset": {"name": "toy_ds", "workspace": "image"}, "format": "toy", "mode": mode}
    if pixel_values is not None:
        payload["schema"] = {"views": {"image": {"kind": "image", "pixel_values": pixel_values}}}
    return payload


def _spec(mode: str, pixel_values: dict | None = None) -> ImportSpec:
    return ImportSpec.model_validate(_payload(mode, pixel_values))


def _import(data_dir: Path, spec: ImportSpec, **kwargs):
    kwargs.setdefault("importer", ToyImporter(num_records=3))
    return import_dataset("unused-source", data_dir, spec, **kwargs)


def _of_another_layout(tmp_path: Path, spec_version: int | None) -> Path:
    """A data directory whose `toy_ds` is of another layout version."""
    created = _import(tmp_path, _spec("create"))
    set_spec_version(created.dataset_path, spec_version)
    return created.dataset_path


@pytest.fixture()
def toy_format(monkeypatch: pytest.MonkeyPatch) -> None:
    """The job runner takes its importer from the format that the spec names: here, the toy importer."""
    monkeypatch.setattr(
        "pixano.datasets.io.api._resolve_importer",
        lambda source, spec, importer: importer or ToyImporter(num_records=3),
    )


@pytest.mark.parametrize("spec_version", OTHER_SPEC_VERSIONS)
def test_an_add_is_refused_at_analyze(tmp_path: Path, spec_version: int | None):
    dataset_dir = _of_another_layout(tmp_path, spec_version)
    before = files_of(tmp_path)

    plan = analyze("unused-source", _spec("add", DEPTH), importer=ToyImporter(num_records=3), data_dir=tmp_path)

    finding = plan.report.findings["spec_version_mismatch"]
    assert finding.severity == "error" and finding.count == 1
    assert finding.suggestion == refusal(dataset_dir, spec_version)
    assert "pixel_values_mismatch" not in plan.report.findings
    # The import that analyzes it ends on the same words: they say to import the dataset again.
    with pytest.raises(SpecValidationError) as refused:
        _import(tmp_path, _spec("add", DEPTH))
    assert str(refused.value) == refusal(dataset_dir, spec_version)
    assert files_of(tmp_path) == before


@pytest.mark.parametrize("spec_version", OTHER_SPEC_VERSIONS)
def test_an_add_is_refused_at_ingest_before_anything_is_written(tmp_path: Path, spec_version: int | None):
    """A plan analyzed without the data directory compares nothing with the dataset: the engine refuses it."""
    dataset_dir = _of_another_layout(tmp_path, spec_version)
    plan = analyze("unused-source", _spec("add", DEPTH), importer=ToyImporter(num_records=3))
    assert plan.report.is_valid
    before = files_of(tmp_path)

    with pytest.raises(SpecValidationError) as refused:
        _import(tmp_path, _spec("add", DEPTH), plan=plan)

    assert str(refused.value) == refusal(dataset_dir, spec_version)
    assert isinstance(refused.value.__cause__, DatasetSpecVersionError)
    # Neither the dataset nor its lock, nor the state of the job (`.pixano/`).
    assert files_of(tmp_path) == before


@pytest.mark.usefixtures("toy_format")
@pytest.mark.parametrize("spec_version", OTHER_SPEC_VERSIONS)
@pytest.mark.parametrize("stored_plan", [False, True], ids=["analyzed-by-the-job", "plan-without-the-dataset"])
def test_an_add_job_ends_on_the_refusal(tmp_path: Path, spec_version: int | None, stored_plan: bool):
    """As `POST /io/imports` runs it, and as a resume does, which `pixano data jobs resume` shows."""
    dataset_dir = _of_another_layout(tmp_path, spec_version)
    store = JobStore.for_data_dir(tmp_path)
    plan_id = ""
    if stored_plan:
        plan = analyze("unused-source", _spec("add", DEPTH), importer=ToyImporter(num_records=3))
        plan_id = store.save_plan(plan, "unused-source")
    runner = JobRunner(store, tmp_path)
    before = files_of(tmp_path / "library")

    job = runner.submit_import("unused-source", _payload("add", DEPTH), plan_id=plan_id)
    runner.join(timeout=60)

    final = store.get_job(job.id)
    assert final is not None and final.status == "error"
    # Recorded as any error that ends an import, without the trace of an unexpected one.
    assert final.error == {"type": "SpecValidationError", "message": refusal(dataset_dir, spec_version)}
    assert files_of(tmp_path / "library") == before


def test_an_import_job_records_a_refusal_met_further_as_the_refusals_are(tmp_path: Path, monkeypatch):
    """A dataset that changes its layout version while the import runs, replaced by another release's copy."""
    refused = DatasetSpecVersionError(tmp_path / "library" / "toy_ds", 4, Dataset._CURRENT_SPEC_VERSION)

    def import_dataset_meeting_it(*args, **kwargs):
        raise refused

    monkeypatch.setattr("pixano.datasets.io.api.import_dataset", import_dataset_meeting_it)
    store = JobStore.for_data_dir(tmp_path)
    runner = JobRunner(store, tmp_path)

    job = runner.submit_import("unused-source", _payload("add"))
    runner.join(timeout=60)

    final = store.get_job(job.id)
    assert final is not None and final.status == "error"
    assert final.error == {"type": "DatasetSpecVersionError", "message": str(refused)}


@pytest.mark.parametrize("spec_version", OTHER_SPEC_VERSIONS)
def test_an_export_job_ends_on_the_refusal(tmp_path: Path, spec_version: int | None):
    dataset_dir = _of_another_layout(tmp_path, spec_version)
    store = JobStore.for_data_dir(tmp_path)
    runner = JobRunner(store, tmp_path)
    before = files_of(tmp_path / "library")

    job = runner.submit_export(str(dataset_dir), str(tmp_path / "exported"), "pixano_jsonl", "files")
    runner.join(timeout=60)

    final = store.get_job(job.id)
    assert final is not None and final.status == "error"
    # Recorded as any refusal, without the trace of an unexpected failure.
    assert final.error == {"type": "DatasetSpecVersionError", "message": refusal(dataset_dir, spec_version)}
    assert not (tmp_path / "exported").exists()
    assert files_of(tmp_path / "library") == before


class _StopsAfterAFlush(ToyImporter):
    """A build that stops once a flush is committed, as an import of an older release that a crash stopped."""

    def iter_batches(self, source, spec, plan, cursor=None):
        for bundle in super().iter_batches(source, spec, plan, cursor=cursor):
            if cursor is None and bundle.cursor["ordinal"] > 4:
                raise RuntimeError("simulated crash")
            yield bundle


@pytest.mark.parametrize("spec_version", OTHER_SPEC_VERSIONS)
def test_a_build_staged_at_another_layout_does_not_resume(tmp_path: Path, spec_version: int | None):
    """It is never promoted, so it has no export to import again: the import starts again from its source."""
    cursors: list[dict] = []
    engine = ImportEngine(tmp_path, flush_rows=4, checkpoint=lambda cursor, counts: cursors.append(dict(cursor)))
    with pytest.raises(RuntimeError, match="simulated crash"):
        _import(tmp_path, _spec("create"), importer=_StopsAfterAFlush(num_records=12), engine=engine, job_id="job1")
    staging_dir = state_dir(tmp_path) / "staging" / "toy_ds-job1"
    assert staging_dir.is_dir() and cursors
    set_spec_version(staging_dir, spec_version)
    before = files_of(tmp_path)

    with pytest.raises(ResumeError) as refused:
        _import(
            tmp_path, _spec("create"), importer=ToyImporter(num_records=12), job_id="job1", resume_cursor=cursors[-1]
        )

    found = 1 if spec_version is None else spec_version
    assert str(refused.value) == (
        f"Job 'job1' staged its dataset at layout version {found}, and this release of Pixano opens only version "
        f"{Dataset._CURRENT_SPEC_VERSION}: the build cannot resume. Import it again with this release, from its "
        "source."
    )
    # Neither the staged build nor its lock, nor the state of the job.
    assert files_of(tmp_path) == before


@pytest.mark.parametrize("spec_version", OTHER_SPEC_VERSIONS)
def test_a_rollback_is_refused_before_its_lock(tmp_path: Path, spec_version: int | None):
    dataset_dir = _of_another_layout(tmp_path, spec_version)
    before = files_of(tmp_path)

    with pytest.raises(DatasetSpecVersionError):
        ImportEngine(tmp_path).rollback(dataset_dir, "job")

    assert files_of(tmp_path) == before


@pytest.mark.parametrize("spec_version", OTHER_SPEC_VERSIONS)
def test_an_overwrite_imports_it_again_at_this_layout(tmp_path: Path, spec_version: int | None):
    dataset_dir = _of_another_layout(tmp_path, spec_version)

    plan = analyze("unused-source", _spec("overwrite", DEPTH), importer=ToyImporter(num_records=3), data_dir=tmp_path)
    assert plan.report.is_valid
    _import(tmp_path, _spec("overwrite", DEPTH))

    assert json.loads((dataset_dir / "info.json").read_text())["spec_version"] == Dataset._CURRENT_SPEC_VERSION
    assert Dataset(dataset_dir).info.pixel_values["image"].to_declaration() == DEPTH
