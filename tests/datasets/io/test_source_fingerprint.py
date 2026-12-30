# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import json
import logging
import os
from pathlib import Path

import pytest

from pixano.datasets.io import ImportSpec, PlanMismatchError, SpecValidationError, analyze
from pixano.datasets.io.engine import state_dir
from pixano.datasets.io.formats.lerobot import LeRobotImporter
from pixano.datasets.io.formats.pixano_jsonl import PixanoJsonlImporter
from pixano.datasets.io.source_fingerprint import local_source_fingerprint
from pixano.datasets.io.testing import catalogue_of, import_dataset, import_engine, open_dataset
from pixano.schemas import Video
from tests.datasets.io.formats.test_lerobot_importer import make_v21_dataset


class _InterruptedJsonl(PixanoJsonlImporter):
    def iter_batches(self, source, spec, plan, cursor=None):
        for ordinal, bundle in enumerate(super().iter_batches(source, spec, plan, cursor)):
            if ordinal == 1:
                raise RuntimeError("interrupted after first record")
            yield bundle


def _write_records(source: Path, ids: list[str], uri: str = "https://example.com/a.jpg") -> None:
    split = source / "train"
    split.mkdir(parents=True, exist_ok=True)
    (split / "metadata.jsonl").write_text(
        "".join(
            json.dumps({"id": record_id, "views": {"image": {"uri": uri, "width": 100, "height": 200}}}) + "\n"
            for record_id in ids
        ),
        encoding="utf-8",
    )


def _spec() -> ImportSpec:
    return ImportSpec.model_validate({"format": "pixano_jsonl", "dataset": {"name": "ds", "workspace": "image"}})


def _interrupt(source: str | Path, data_dir: Path, spec: ImportSpec, importer=None) -> dict:
    cursors = []
    with pytest.raises(RuntimeError, match="interrupted"):
        import_dataset(
            source,
            data_dir,
            spec,
            importer=importer or _InterruptedJsonl(),
            job_id="sourcejob",
            engine=import_engine(
                data_dir, flush_rows=1, checkpoint=lambda cursor, counts: cursors.append(dict(cursor))
            ),
        )
    assert cursors
    return cursors[-1]


def _files(path: Path) -> dict[str, bytes]:
    return {str(file.relative_to(path)): file.read_bytes() for file in path.rglob("*") if file.is_file()}


def test_insert_before_checkpoint_is_rejected_before_any_dataset_write(tmp_path: Path):
    source, data_dir = tmp_path / "source", tmp_path / "data"
    _write_records(source, ["one", "two", "three"])
    cursor = _interrupt(source, data_dir, _spec())
    assert cursor == {"split": "train", "line": 1}
    staging = state_dir(data_dir) / "staging" / "ds-sourcejob"
    before = _files(staging)
    _write_records(source, ["inserted", "one", "two", "three"])

    # Re-analysis produces a fresh plan, so the original durable job identity
    # (not just the caller's plan) must detect the inserted record.
    with pytest.raises(PlanMismatchError, match="changed.*restart"):
        import_dataset(source, data_dir, _spec(), job_id="sourcejob", resume_cursor=cursor)

    assert _files(staging) == before
    assert not (data_dir / "library").exists() or catalogue_of(data_dir / "library").list_datasets() == []


def test_unchanged_source_resumes_without_gaps_or_duplicates(tmp_path: Path):
    source, data_dir = tmp_path / "source", tmp_path / "data"
    _write_records(source, ["one", "two", "three"])
    cursor = _interrupt(source, data_dir, _spec())
    result = import_dataset(source, data_dir, _spec(), job_id="sourcejob", resume_cursor=cursor)

    dataset = open_dataset(result.dataset_path)
    assert sorted(row.id for row in dataset.get_data("records")) == ["one", "three", "two"]
    assert dataset.open_table("images").count_rows() == 3


@pytest.mark.parametrize("legacy_guard", ["missing", "unverifiable", "damaged"])
def test_legacy_or_unverifiable_checkpoint_refuses_resume(tmp_path: Path, legacy_guard: str):
    source, data_dir = tmp_path / "source", tmp_path / "data"
    _write_records(source, ["one", "two"])
    cursor = _interrupt(source, data_dir, _spec())
    guard = state_dir(data_dir) / "sources" / "sourcejob.json"
    if legacy_guard == "missing":
        guard.unlink()
    elif legacy_guard == "damaged":
        guard.write_text("{", encoding="utf-8")
    else:
        payload = json.loads(guard.read_text())
        payload["source_fingerprint"] = ""
        guard.write_text(json.dumps(payload), encoding="utf-8")
    staging = state_dir(data_dir) / "staging" / "ds-sourcejob"
    before = _files(staging)

    with pytest.raises(PlanMismatchError, match="restart"):
        import_dataset(source, data_dir, _spec(), job_id="sourcejob", resume_cursor=cursor)
    assert _files(staging) == before


def test_resume_of_an_import_started_before_the_mask_sidecar_ids_changed_is_refused(tmp_path: Path):
    """IO-62 with IO-125: a JSONL import started under importer 1.0.0 derived other sidecar ids."""
    source, data_dir = tmp_path / "source", tmp_path / "data"
    _write_records(source, ["one", "two"])
    cursor = _interrupt(source, data_dir, _spec())
    guard = state_dir(data_dir) / "sources" / "sourcejob.json"
    payload = json.loads(guard.read_text())
    payload["importer_version"] = "1.0.0"
    guard.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(PlanMismatchError, match="importer changed"):
        import_dataset(source, data_dir, _spec(), job_id="sourcejob", resume_cursor=cursor)


def test_saved_plan_rejects_source_change_before_creating_target(tmp_path: Path):
    source = tmp_path / "source"
    _write_records(source, ["one"])
    plan = analyze(source, _spec())
    assert plan.source_fingerprint
    _write_records(source, ["one", "two"])

    with pytest.raises(PlanMismatchError, match="source changed after analysis"):
        import_dataset(source, tmp_path / "data", _spec(), plan=plan)
    assert not (tmp_path / "data" / "library").exists()


def test_source_changed_while_analyzed_rejects_the_plan(tmp_path: Path):
    """IO-128: the fingerprint is taken before the analysis reads the source."""
    source = tmp_path / "source"
    _write_records(source, ["one"])

    class ChangedWhileAnalyzed(PixanoJsonlImporter):
        def analyze(self, source_ref, spec, limits):
            plan = super().analyze(source_ref, spec, limits)
            _write_records(source, ["one", "unreviewed"])
            return plan

    plan = analyze(source, _spec(), importer=ChangedWhileAnalyzed())
    assert plan.report.is_valid and plan.totals.records == 1

    with pytest.raises(PlanMismatchError, match="source changed after analysis"):
        import_dataset(source, tmp_path / "data", _spec(), plan=plan)
    assert not (tmp_path / "data" / "library").exists()


def test_invalid_source_reports_findings_although_it_cannot_be_fingerprinted(tmp_path: Path, caplog):
    """An error of the fingerprint taken before the analysis leaves the findings of an invalid source."""

    class Unfingerprintable(PixanoJsonlImporter):
        def source_fingerprint(self, source_ref, spec):
            raise SpecValidationError("cannot fingerprint")

    with caplog.at_level(logging.DEBUG, logger="pixano.datasets.io.api"):
        plan = analyze(tmp_path / "missing", _spec(), importer=Unfingerprintable())
    assert not plan.report.is_valid
    assert plan.source_fingerprint == ""
    assert "cannot fingerprint" in caplog.text  # dropped from the plan, but traced


def test_valid_source_that_cannot_be_fingerprinted_still_raises(tmp_path: Path):
    source = tmp_path / "source"
    _write_records(source, ["one"])

    class Unfingerprintable(PixanoJsonlImporter):
        def source_fingerprint(self, source_ref, spec):
            raise SpecValidationError("cannot fingerprint")

    with pytest.raises(SpecValidationError, match="cannot fingerprint"):
        analyze(source, _spec(), importer=Unfingerprintable())


@pytest.mark.parametrize("external", [False, True])
def test_media_edits_invalidate_the_plan_even_when_size_and_mtime_are_preserved(tmp_path: Path, external: bool):
    from PIL import Image

    source = tmp_path / "source"
    source.mkdir()
    media = (tmp_path if external else source) / "media.png"
    Image.new("RGB", (10, 10), "red").save(media)
    _write_records(source, ["one"], str(media))
    plan = analyze(source, _spec())
    assert plan.source_fingerprint
    original_stat = media.stat()
    content = media.read_bytes()
    media.write_bytes(content[:-1] + bytes([content[-1] ^ 1]))
    os.utime(media, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))

    with pytest.raises(PlanMismatchError, match="source changed after analysis"):
        import_dataset(source, tmp_path / "data", _spec(), plan=plan)
    assert not (tmp_path / "data" / "library").exists()


def test_reading_files_does_not_change_local_fingerprint(tmp_path: Path):
    path = tmp_path / "metadata.jsonl"
    path.write_text("record", encoding="utf-8")
    before = local_source_fingerprint(tmp_path)
    path.read_bytes()
    assert before and local_source_fingerprint(tmp_path) == before


def test_output_inside_source_is_refused_before_self_invalidating_the_inventory(tmp_path: Path):
    source = tmp_path / "source"
    _write_records(source, ["one"])
    output = source / "pixano-data"
    catalogue_of(output / "library")
    before = _files(source)
    with pytest.raises(SpecValidationError, match="outside the import source"):
        import_dataset(source, output, _spec())
    assert _files(source) == before


_COMMIT_A, _COMMIT_B = "a" * 40, "b" * 40


class _InterruptedLeRobot(LeRobotImporter):
    def iter_batches(self, source, spec, plan, cursor=None):
        for ordinal, bundle in enumerate(super().iter_batches(source, spec, plan, cursor)):
            if ordinal == 1:
                raise RuntimeError("interrupted after first episode")
            yield bundle


@pytest.fixture
def fake_hub(tmp_path: Path, monkeypatch) -> dict:
    """A Hub repository at commit A, which a push moves to commit B by setting ``current``."""
    import pixano.datasets.io.formats.lerobot.importer as importer_module

    roots = {commit: make_v21_dataset(tmp_path / "snapshots" / commit) for commit in (_COMMIT_A, _COMMIT_B)}
    hub: dict = {"current": _COMMIT_A, "meta": [], "downloaded": []}

    def materialize_meta(repo, revision=None):
        hub["meta"].append(revision)
        return roots[revision or hub["current"]]

    def materialize_files(repo, paths, revision=None):
        hub["downloaded"].append(revision)
        return roots[revision]

    monkeypatch.setattr(importer_module, "materialize_meta", materialize_meta)
    monkeypatch.setattr(importer_module, "materialize_files", materialize_files)
    monkeypatch.setattr(importer_module, "ffprobe_available", lambda: False)
    monkeypatch.setattr(
        LeRobotImporter,
        "_video_row",
        lambda self, info, layout, resolver, record_id, view_name, camera, shard, root: Video(
            id=f"{record_id}-video",
            record_id=record_id,
            logical_name=view_name,
            uri="https://example.com/video.mp4",
            num_frames=1,
            fps=1.0,
            width=10,
            height=10,
            format="mp4",
            duration=1.0,
        ),
    )
    return hub


def _hub_spec() -> ImportSpec:
    return ImportSpec.model_validate(
        {"format": "lerobot", "dataset": {"name": "ds"}, "options": {"frames": "reference"}}
    )


@pytest.mark.parametrize("changed_revision", [False, True])
def test_hub_resume_uses_verified_snapshot_revision(tmp_path: Path, fake_hub: dict, changed_revision: bool):
    spec = _hub_spec()
    data_dir = tmp_path / "data"
    cursor = _interrupt("hub://acme/robot", data_dir, spec, _InterruptedLeRobot())
    assert fake_hub["downloaded"] == [_COMMIT_A]
    if changed_revision:
        # A resume with no plan analyzes the repository again, at its latest commit.
        fake_hub["current"] = _COMMIT_B
        before = _files(state_dir(data_dir) / "staging" / "ds-sourcejob")
        with pytest.raises(PlanMismatchError, match="changed.*restart"):
            import_dataset("hub://acme/robot", data_dir, spec, job_id="sourcejob", resume_cursor=cursor)
        assert _files(state_dir(data_dir) / "staging" / "ds-sourcejob") == before
        # Rejected before downloading media or opening the staging dataset.
        assert fake_hub["downloaded"] == [_COMMIT_A]
    else:
        result = import_dataset("hub://acme/robot", data_dir, spec, job_id="sourcejob", resume_cursor=cursor)
        assert open_dataset(result.dataset_path).open_table("records").count_rows() == 2
        assert fake_hub["downloaded"] == [_COMMIT_A, _COMMIT_A]


def test_hub_import_downloads_the_commit_its_analysis_read(tmp_path: Path, fake_hub: dict):
    """IO-132: a push after the analysis neither changes what the import reads nor stops it."""
    spec = _hub_spec()
    plan = analyze("hub://acme/robot", spec)
    assert plan.source_revision == _COMMIT_A
    fake_hub["current"] = _COMMIT_B

    result = import_dataset("hub://acme/robot", tmp_path / "data", spec, plan=plan)

    assert open_dataset(result.dataset_path).open_table("records").count_rows() == 2
    assert fake_hub["downloaded"] == [_COMMIT_A]
    assert set(fake_hub["meta"][1:]) == {_COMMIT_A}  # the import never read the latest commit


def test_hub_resume_of_a_plan_downloads_the_commit_its_analysis_read(tmp_path: Path, fake_hub: dict):
    """IO-132: a push after the analysis does not stop the resume of an import run from its plan."""
    spec = _hub_spec()
    data_dir = tmp_path / "data"
    plan = analyze("hub://acme/robot", spec)
    cursors: list[dict] = []
    with pytest.raises(RuntimeError, match="interrupted"):
        import_dataset(
            "hub://acme/robot",
            data_dir,
            spec,
            plan=plan,
            importer=_InterruptedLeRobot(),
            job_id="sourcejob",
            engine=import_engine(data_dir, flush_rows=1, checkpoint=lambda cursor, counts: cursors.append(cursor)),
        )
    fake_hub["current"] = _COMMIT_B

    result = import_dataset(
        "hub://acme/robot", data_dir, spec, plan=plan, job_id="sourcejob", resume_cursor=cursors[-1]
    )

    assert open_dataset(result.dataset_path).open_table("records").count_rows() == 2
    assert fake_hub["downloaded"] == [_COMMIT_A, _COMMIT_A]


def test_hub_repository_that_cannot_be_fetched_is_asked_once_by_analyze(tmp_path: Path, monkeypatch):
    """The fingerprint taken before the analysis (IO-128) does not fetch a failing repository twice."""
    import pixano.datasets.io.formats.lerobot.importer as importer_module
    from pixano.datasets.io.errors import MetadataError

    calls: list[str | None] = []

    def materialize_meta(repo, revision=None):
        calls.append(revision)
        raise MetadataError(f"Could not fetch '{repo}' from the Hugging Face Hub: offline")

    monkeypatch.setattr(importer_module, "materialize_meta", materialize_meta)

    plan = analyze("hub://acme/missing", _hub_spec())

    assert "invalid_source" in plan.report.findings
    assert plan.source_fingerprint == ""
    assert calls == [None]
