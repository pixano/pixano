# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A dataset holds the tables a person or a job writes into from its creation, whatever makes it (DATA-54).

What an import reads from its source is still what its own schema declares.
"""

import json
import time
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import create_model
from typer.testing import CliRunner

from pixano.api.settings import Settings, get_settings
from pixano.cli import app as command_line
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.dataset_schema import _serialize_table_schema
from pixano.datasets.io import ImportSpec, SourceRef, SpecValidationError, ffprobe_available
from pixano.datasets.io.formats.coco import CocoImporter
from pixano.datasets.io.formats.lerobot import LeRobotImporter
from pixano.datasets.io.formats.pixano_jsonl import PixanoJsonlImporter
from pixano.datasets.io.importer import DatasetImporter
from pixano.datasets.io.spec import workspace_preset
from pixano.datasets.io.testing import catalogue_of, create_dataset, import_dataset, open_dataset
from pixano.datasets.workspaces import WorkspaceType
from pixano.schemas import BBox, BBox3D, CalibratedImage, CalibratedPointCloud, Entity, Image, Record
from pixano.schemas.table_names import FAMILIES_OF_EVERY_DATASET
from tests.datasets.io.formats.test_coco_importer import FIXTURE as COCO_SOURCE
from tests.datasets.io.formats.test_jsonl_importer import NEEDS_FFPROBE, SPECS, materialize_corpus
from tests.datasets.io.formats.test_lerobot_importer import make_v21_dataset, needs_ffmpeg
from tests.fixtures.deployment import deploy


NAME = "imported"

#: What a dataset of each workspace declares: its preset, or what the 3D builder makes.
EACH_WORKSPACE = [
    workspace_preset(WorkspaceType.IMAGE),
    workspace_preset(WorkspaceType.VIDEO),
    workspace_preset(WorkspaceType.IMAGE_VQA),
    workspace_preset(WorkspaceType.IMAGE_TEXT_ENTITY_LINKING),
    DatasetInfo(
        workspace=WorkspaceType.POINT_CLOUD,
        record=Record,
        entity=Entity,
        bbox=BBox,
        bbox3d=BBox3D,
        views={"camera": CalibratedImage, "lidar": CalibratedPointCloud},
    ),
]


def assert_holds_every_table(path: Path, declared: DatasetInfo) -> None:
    """Every table is on disk and in its slot of the description, with the schema declared, else its family's own."""
    dataset = open_dataset(path)
    stored = set(dataset._db_connection.list_tables().tables)
    for family in FAMILIES_OF_EVERY_DATASET:
        schema = getattr(declared, family.slot_name) or family.base_schema
        described = getattr(dataset.info, family.slot_name)
        assert _serialize_table_schema(described) == _serialize_table_schema(schema)
        assert family.table_name in stored
        assert set(dataset.open_table(family.table_name).schema.names) == set(schema.model_fields)


def _rows(path: Path, *tables: str) -> list[int]:
    dataset = open_dataset(path)
    return [dataset.open_table(table).count_rows() for table in tables]


class TestCreate:
    def test_a_dataset_that_declares_its_records_alone(self, tmp_path: Path) -> None:
        declared = DatasetInfo(name="bare", record=Record)

        dataset = create_dataset(tmp_path / "bare", declared)

        assert_holds_every_table(dataset.path, declared)

    @pytest.mark.parametrize("declared", EACH_WORKSPACE, ids=[info.workspace.value for info in EACH_WORKSPACE])
    def test_a_dataset_of_each_workspace(self, declared: DatasetInfo, tmp_path: Path) -> None:
        dataset = create_dataset(tmp_path / "ds", declared)

        assert_holds_every_table(dataset.path, declared)

    def test_a_schema_of_its_own_is_kept(self, tmp_path: Path) -> None:
        labelled = create_model("LabelledBox", __base__=BBox, label=(str, ""))
        declared = DatasetInfo(name="ds", record=Record, bbox=labelled, views={"image": Image})

        dataset = create_dataset(tmp_path / "ds", declared)

        assert "label" in dataset.open_table("bboxes").schema.names
        assert_holds_every_table(dataset.path, declared)

    def test_the_description_given_is_left_as_it_declares(self, tmp_path: Path) -> None:
        """An importer reads from it which kinds to import."""
        declared = DatasetInfo(name="ds", record=Record, entity=Entity, bbox=BBox, views={"image": Image})

        create_dataset(tmp_path / "ds", declared)

        assert declared.tables.keys() == {"records", "entities", "bboxes", "images"}
        assert (declared.mask, declared.record_statistics) == (None, None)

    def test_a_creation_that_stops_halfway_leaves_no_dataset(self, tmp_path: Path, mocker) -> None:
        """The library lists none whose tables are declared, and missing."""
        mocker.patch("lancedb.db.LanceDBConnection.create_table", side_effect=RuntimeError("stopped"))

        with pytest.raises(RuntimeError, match="stopped"):
            create_dataset(tmp_path / "ds", DatasetInfo(name="ds", record=Record))

        assert catalogue_of(tmp_path).list_datasets() == []


class TestImport:
    """Each format, whatever it declares."""

    @staticmethod
    def _import(importer: DatasetImporter, source: Path, data_dir: Path, spec: dict) -> tuple[Path, DatasetInfo]:
        """Where the dataset imported is, and the schema its import declares."""
        resolved = ImportSpec.model_validate({"dataset": {"name": NAME}, **spec})
        result = import_dataset(source, data_dir, resolved, importer=importer)
        return result.dataset_path, importer.resolve_info(resolved, SourceRef.from_string(str(source)))

    @pytest.mark.parametrize("corpus", sorted(SPECS))
    def test_jsonl(self, corpus: str, tmp_path: Path) -> None:
        if corpus in NEEDS_FFPROBE and not ffprobe_available():
            pytest.skip("ffprobe not installed")
        source = materialize_corpus(corpus, tmp_path / "src")

        assert_holds_every_table(*self._import(PixanoJsonlImporter(), source, tmp_path / "data", SPECS[corpus]))

    def test_texts_alone(self, tmp_path: Path) -> None:
        source = tmp_path / "notes"
        source.mkdir()
        (source / "a.txt").write_text("A bear crosses the river.", encoding="utf-8")

        assert_holds_every_table(*self._import(PixanoJsonlImporter(), source, tmp_path / "data", {}))

    def test_a_schema_manifest(self, tmp_path: Path) -> None:
        source = materialize_corpus("vqa", tmp_path / "src")
        manifest = {
            "record": {"base": "Record", "fields": {}},
            "message": {"base": "Message", "fields": {}},
            "views": {"image": {"base": "Image", "fields": {}}},
        }

        assert_holds_every_table(
            *self._import(PixanoJsonlImporter(), source, tmp_path / "data", {"schema_manifest": manifest})
        )

    def test_coco(self, tmp_path: Path) -> None:
        assert_holds_every_table(*self._import(CocoImporter(), COCO_SOURCE, tmp_path / "data", {}))

    @needs_ffmpeg
    @pytest.mark.parametrize("frames", ["extract", "reference"])
    def test_lerobot(self, frames: str, tmp_path: Path) -> None:
        source = make_v21_dataset(tmp_path / "src", episodes=1)
        options = {"frames": frames, "max_frames_per_episode": 2}

        path, declared = self._import(LeRobotImporter(), source, tmp_path / "data", {"options": options})

        assert_holds_every_table(path, declared)
        assert set(_rows(path, *(family.table_name for family in FAMILIES_OF_EVERY_DATASET))) == {0}


def _from_python(source: Path, data_dir: Path) -> None:
    import_dataset(source, data_dir, ImportSpec.from_yaml(source / "dataset.yaml"))


def _from_the_command_line(source: Path, data_dir: Path) -> None:
    assert CliRunner().invoke(command_line, ["init", str(data_dir)]).exit_code == 0
    result = CliRunner().invoke(command_line, ["data", "import", str(data_dir), str(source), "--yes"])
    assert result.exit_code == 0, result.output


def _from_the_interface(source: Path, data_dir: Path) -> None:
    settings = Settings(library_dir=str(data_dir / "library"))
    app = deploy(settings)
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)
    job = client.post("/io/imports", json={"source": str(source)}).json()
    deadline = time.monotonic() + 60
    while job["status"] in ("pending", "running") and time.monotonic() < deadline:
        time.sleep(0.05)
        job = client.get(f"/io/jobs/{job['job_id']}").json()
    assert job["status"] == "done", job["error"]


@pytest.mark.parametrize("import_it", [_from_python, _from_the_command_line, _from_the_interface])
def test_each_way_to_import(import_it: Callable[[Path, Path], None], tmp_path: Path) -> None:
    source = materialize_corpus("voc_like", tmp_path / "src")
    (source / "dataset.yaml").write_text(yaml.safe_dump({"format": "pixano_jsonl", **SPECS["voc_like"]}))
    data_dir = tmp_path / "data"
    (data_dir / "library").mkdir(parents=True)

    import_it(source, data_dir)

    declared = ImportSpec.from_yaml(source / "dataset.yaml").schema_.compile(WorkspaceType.IMAGE)
    (made,) = catalogue_of(data_dir / "library").list_datasets()
    assert_holds_every_table(data_dir / "library" / made.info.id, declared)


@pytest.mark.parametrize("mode", ["create", "add"])
class TestWhatAnImportReads:
    """What its schema declares, whatever tables its dataset holds: a new one, or one it adds to."""

    @staticmethod
    def _import(importer: DatasetImporter, source: Path, data_dir: Path, spec: dict, mode: str) -> Path:
        resolved = ImportSpec.model_validate({**spec, "mode": mode})
        if mode == "add":
            info = importer.resolve_info(resolved, SourceRef.from_string(str(source)))
            info.name = resolved.dataset.name
            create_dataset(data_dir / "library" / info.name, info)
        return import_dataset(source, data_dir, resolved, importer=importer).dataset_path

    def test_coco_imports_the_kinds_declared(self, mode: str, tmp_path: Path) -> None:
        attrs = {"category": "str", "supercategory": "str", "iscrowd": {"type": "bool", "default": False}}
        spec = {
            "dataset": {"name": NAME, "workspace": "image"},
            "schema": {"entity": {"attrs": attrs}, "annotations": ["bbox"]},
        }

        path = self._import(CocoImporter(), COCO_SOURCE, tmp_path / "data", spec, mode)

        assert _rows(path, "bboxes", "masks", "keypoints") == [39, 0, 0]

    def test_jsonl_refuses_a_kind_it_does_not_declare(self, mode: str, tmp_path: Path) -> None:
        source = materialize_corpus("voc_like", tmp_path / "src")
        schema = {**SPECS["voc_like"]["schema"], "annotations": ["bbox", "keypoint"]}
        spec = {**SPECS["voc_like"], "schema": schema}

        with pytest.raises(SpecValidationError, match="does not declare mask: add to its annotations"):
            self._import(PixanoJsonlImporter(), source, tmp_path / "data", spec, mode)

    @pytest.mark.parametrize(("annotations", "tracklets"), [(["mask"], 0), (["mask", "tracklet"], 2)])
    def test_jsonl_derives_tracklets_when_it_declares_them(
        self, mode: str, annotations: list[str], tracklets: int, tmp_path: Path
    ) -> None:
        source = materialize_corpus("frames_masks", tmp_path / "src")
        schema = {**SPECS["frames_masks"]["schema"], "annotations": annotations}
        spec = {**SPECS["frames_masks"], "schema": schema}

        path = self._import(PixanoJsonlImporter(), source, tmp_path / "data", spec, mode)

        assert _rows(path, "masks", "tracklets") == [3, tracklets]
