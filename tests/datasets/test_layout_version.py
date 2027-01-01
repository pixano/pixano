# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A release opens the datasets of its own layout only, and changes no other (DATA-51, DATA-65)."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from pixano.api.settings import Settings
from pixano.cli import app as command_line
from pixano.datasets.dataset_info import LAYOUT_VERSION
from pixano.datasets.io import ImportResult, ImportSpec
from pixano.datasets.io.testing import catalogue_of, import_dataset, open_dataset
from pixano.datasets.utils.errors import DatasetSpecVersionError
from tests.datasets.io._toy_importer import ToyImporter
from tests.fixtures.datasets.older import give_layout_version
from tests.fixtures.deployment import deploy
from tests.fixtures.storage import count_stored


def _import(data_dir: Path, name: str, mode: str = "create", records: int = 2) -> ImportResult:
    spec = ImportSpec.model_validate({"dataset": {"name": name, "workspace": "image"}, "mode": mode})
    return import_dataset("unused-source", data_dir, spec, importer=ToyImporter(num_records=records))


def _files(folder: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


@pytest.fixture
def other(tmp_path: Path) -> ImportResult:
    """The dataset `old`, of another layout, beside the dataset `new`."""
    _import(tmp_path, "new")
    old = _import(tmp_path, "old")
    give_layout_version(old.dataset_path, LAYOUT_VERSION - 1)
    return old


def test_it_is_not_opened_and_the_refusal_says_what_to_do(tmp_path: Path, other: ImportResult) -> None:
    before = _files(other.dataset_path)

    for version in (1, LAYOUT_VERSION - 1, LAYOUT_VERSION + 1):
        give_layout_version(other.dataset_path, version)
        with pytest.raises(DatasetSpecVersionError, match="'old'.*Import it again") as refused:
            open_dataset(other.dataset_path)

        said = str(refused.value)
        assert f"at layout version {version}," in said and f"only version {LAYOUT_VERSION}." in said
        assert str(tmp_path) not in said
    assert _files(other.dataset_path) == before


def test_the_library_shows_the_others(tmp_path: Path, other: ImportResult, caplog: pytest.LogCaptureFixture) -> None:
    client = TestClient(deploy(Settings(data_dir=tmp_path)))

    assert [listed["name"] for listed in client.get("/datasets").json()] == ["new"]

    assert "is at layout version" in caplog.text


@pytest.mark.parametrize("path", ["", "/records", "/filters", "/masks", "/embedding-spaces"])
def test_the_api_says_why(tmp_path: Path, other: ImportResult, path: str) -> None:
    client = TestClient(deploy(Settings(data_dir=tmp_path)))

    answer = client.get(f"/datasets/{other.dataset_id}{path}")

    assert answer.status_code == 409, answer.text
    assert "Import it again" in answer.json()["detail"]
    assert str(tmp_path) not in answer.text


def test_the_command_line_says_why(tmp_path: Path, other: ImportResult) -> None:
    result = CliRunner().invoke(command_line, ["data", "export", str(tmp_path), "old", str(tmp_path / "out")])

    assert result.exit_code != 0
    assert "is at layout version" in result.output.replace("\n", " ")


def test_nothing_is_added_to_it(tmp_path: Path, other: ImportResult) -> None:
    before = _files(other.dataset_path)

    with pytest.raises(DatasetSpecVersionError):
        _import(tmp_path, "old", mode="add")

    assert _files(other.dataset_path) == before


def test_an_overwrite_replaces_it(tmp_path: Path, other: ImportResult) -> None:
    new = _import(tmp_path, "old", mode="overwrite", records=5)

    assert open_dataset(new.dataset_path).info.spec_version == LAYOUT_VERSION
    assert count_stored(new.dataset_path, "records") == 5
    assert not other.dataset_path.exists()
    assert [listed.name for listed in catalogue_of(tmp_path / "library").list_datasets()] == ["new", "old"]


@pytest.mark.parametrize(
    "views",
    [
        {"image": {"kind": "image"}},
        {"image": {"kind": "image", "pixel_values": {"modality": "depth", "dtype": "uint16"}}},
    ],
    ids=["no pixel values", "pixel values"],
)
def test_every_dataset_that_this_release_makes_is_at_version_7(tmp_path: Path, views: dict) -> None:
    """Whether its views declare pixel values or not (DATA-62). One that the release before made is at 6."""
    spec = ImportSpec.model_validate({"dataset": {"name": "made", "workspace": "image"}, "schema": {"views": views}})
    made = import_dataset("unused-source", tmp_path, spec, importer=ToyImporter(num_records=2))

    assert open_dataset(made.dataset_path).info.spec_version == LAYOUT_VERSION == 7
    give_layout_version(made.dataset_path, 6)
    with pytest.raises(DatasetSpecVersionError, match="at layout version 6, .* only version 7"):
        open_dataset(made.dataset_path)
