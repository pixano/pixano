# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The writers that patch `info.json` raw, rather than re-serializing what this build read of it."""

import json
import stat
import tempfile
from pathlib import Path
from typing import Any

import pytest

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.utils.errors import DatasetSpecVersionError
from pixano.schemas import BBox, Entity, Image, Record


# A view whose schema comes from a later build: `DatasetInfo.from_json` drops it, the file keeps it.
UNREADABLE_VIEW_NAME = "lidar"
UNREADABLE_VIEW = {"base": "FutureView", "fields": {}}
# Readable by the owner and everyone else: what a dataset copied in by hand usually carries.
SHARED_PERMISSIONS = 0o644


def _dataset() -> Dataset:
    target = Path(tempfile.mkdtemp()) / "ds"
    dataset = Dataset.create(
        target, DatasetInfo(name="ds", record=Record, entity=Entity, bbox=BBox, views={"image": Image})
    )
    dataset.add_records({"records": [Record(id="r1")]})
    dataset.add_data("entities", [Entity(id="e1", record_id="r1")], raise_or_warn="none")
    return dataset


def _info_json(dataset: Dataset) -> dict[str, Any]:
    return json.loads(dataset._info_file.read_text(encoding="utf-8"))


def _write_info_json(dataset: Dataset, info_json: dict[str, Any]) -> None:
    dataset._info_file.write_text(json.dumps(info_json, indent=4), encoding="utf-8")


def _with_unreadable_view(dataset: Dataset) -> Dataset:
    """The dataset reopened after a later build gave it a view this one cannot read."""
    info_json = _info_json(dataset)
    info_json["views"][UNREADABLE_VIEW_NAME] = UNREADABLE_VIEW
    _write_info_json(dataset, info_json)
    reopened = Dataset(dataset.path)
    assert UNREADABLE_VIEW_NAME not in reopened.info.views  # dropped on read, the premise
    return reopened


def _leftover_temporary_files(dataset: Dataset) -> list[Path]:
    return list(dataset.path.glob(f"{Dataset._INFO_FILE}.*.tmp"))


def _remote(mocker, spec_version: int) -> list[str]:
    """A dataset on an object store at `spec_version`, and the documents written there."""
    from s3path import S3Path

    from pixano.datasets.dataset_features_values import DatasetFeaturesValues

    stored = {"id": "remote", "spec_version": spec_version, "views": {UNREADABLE_VIEW_NAME: UNREADABLE_VIEW}}
    written: list[str] = []
    mocker.patch.object(S3Path, "stat", side_effect=AssertionError("local inode assumptions"))
    mocker.patch.object(S3Path, "is_file", return_value=False)
    mocker.patch.object(S3Path, "read_text", return_value=json.dumps(stored))
    mocker.patch.object(S3Path, "write_text", side_effect=lambda content, encoding: written.append(content))
    mocker.patch.object(DatasetInfo, "from_json", return_value=DatasetInfo(id="remote", record=Record))
    mocker.patch.object(DatasetFeaturesValues, "from_json", return_value=DatasetFeaturesValues())
    mocker.patch.object(Dataset, "_connect")
    mocker.patch.object(Dataset, "_load_record_embedding_spaces")
    return written


class TestARemoteDataset:
    def test_gets_its_info_json_written_whole(self, mocker) -> None:
        """An object store has no directory for a temporary file nor permissions to keep: the
        document is written whole, which an object store does atomically."""
        from s3path import S3Path

        written = _remote(mocker, Dataset._CURRENT_SPEC_VERSION)
        dataset = Dataset(S3Path("/bucket/dataset"))

        dataset._patch_info_json({"description": "patched"})

        assert [json.loads(content) for content in written] == [
            {
                "id": "remote",
                "spec_version": Dataset._CURRENT_SPEC_VERSION,
                "views": {UNREADABLE_VIEW_NAME: UNREADABLE_VIEW},
                "description": "patched",
            }
        ]

    def test_of_another_layout_is_refused_and_nothing_is_written(self, mocker) -> None:
        from s3path import S3Path

        written = _remote(mocker, Dataset._CURRENT_SPEC_VERSION - 1)

        with pytest.raises(DatasetSpecVersionError, match=f"is at layout version {Dataset._CURRENT_SPEC_VERSION - 1}"):
            Dataset(S3Path("/bucket/dataset"))

        assert written == []


class TestEntityFieldPatch:
    def test_keeps_views_this_build_cannot_deserialize(self) -> None:
        dataset = _with_unreadable_view(_dataset())

        dataset.ensure_entity_text_field("category")

        info_json = _info_json(dataset)
        assert info_json["views"][UNREADABLE_VIEW_NAME] == UNREADABLE_VIEW
        assert "category" in info_json["entity"]["fields"]
        assert _leftover_temporary_files(dataset) == []

    def test_keeps_the_permissions_of_info_json(self) -> None:
        dataset = _dataset()
        dataset._info_file.chmod(SHARED_PERMISSIONS)

        dataset.ensure_entity_text_field("category")

        assert stat.S_IMODE(dataset._info_file.stat().st_mode) == SHARED_PERMISSIONS
