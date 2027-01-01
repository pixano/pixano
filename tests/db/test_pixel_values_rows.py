# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The pixel values of a view, in the row of the view (DATA-62), with their exact numbers (DATA-66), on each engine."""

import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import String, cast, select, update

from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.dataset_info import LAYOUT_VERSION
from pixano.datasets.workspaces import WorkspaceType
from pixano.db import Catalogue, Database, descriptions, set_up_database
from pixano.db.tables import IncarnationRow, ViewRow
from pixano.schemas import Image, Record, SequenceFrame, Video


DEPTH = {
    "modality": "depth",
    "dtype": "uint16",
    "unit": "m",
    "scale": 0.001,
    "valid_range": [200, 10000],
    "invalid_values": [0, 65535],
    "default_display_range": [500, 5000],
}
# Every field, the defaults included, as JSON writes them.
DEPTH_STORED = {**DEPTH, "offset": 0.0}
THERMAL = {"modality": "thermal", "dtype": "float32"}

# Numbers that a 64-bit float, or a whole number of JSON, would not keep (DATA-66): each one in a view whose type
# holds it, at the field where it sits, and as the row of the view holds it.
EXACT: dict[str, tuple[dict[str, Any], str, Any]] = {
    "max uint64": (
        {"modality": "intensity", "dtype": "uint64", "invalid_values": [18446744073709551615]},
        "invalid_values",
        ["18446744073709551615"],
    ),
    "min int64": (
        {"modality": "intensity", "dtype": "int64", "valid_range": [-9223372036854775808, 0]},
        "valid_range",
        ["-9223372036854775808", 0],
    ),
    "0.1": ({"modality": "depth", "dtype": "float64", "scale": 0.1}, "scale", 0.1),
    "smallest subnormal": (
        {"modality": "depth", "dtype": "float64", "invalid_values": [5e-324]},
        "invalid_values",
        [5e-324],
    ),
    "largest float64": (
        {"modality": "depth", "dtype": "float64", "valid_range": [0, 1.7976931348623157e308]},
        "valid_range",
        [0, 1.7976931348623157e308],
    ),
}


@pytest.fixture
def database(database_url: str) -> Iterator[Database]:
    made = Database(database_url, create=True)
    set_up_database(made)
    made.close()
    opened = Database(database_url)
    yield opened
    opened.close()


@pytest.fixture
def catalogue(database: Database, tmp_path: Path) -> Catalogue:
    library = tmp_path / "library"
    library.mkdir()
    return Catalogue(database, library)


@pytest.fixture(autouse=True)
def _each_test_logs_what_it_cannot_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """What the catalogue cannot read is logged once per process: each test is told of it again."""
    monkeypatch.setattr(descriptions, "_unreadable", set())


def _add(catalogue: Catalogue, views: dict[str, type], pixel_values: dict[str, Any]) -> Dataset:
    info = DatasetInfo(
        id="ds", name="cameras", workspace=WorkspaceType.IMAGE, record=Record, views=views, pixel_values=pixel_values
    )
    built = Dataset.create(catalogue.library_dir / "ds", info)
    with catalogue.adding(built, "ds"):
        pass
    return catalogue.open("ds")


@pytest.fixture
def dataset(catalogue: Catalogue) -> Dataset:
    """Three views of images, two of which declare pixel values."""
    return _add(catalogue, {"rgb": Image, "depth": Image, "thermal": Image}, {"depth": DEPTH, "thermal": THERMAL})


def _stored(database: Database) -> dict[str, Any]:
    """The `pixel_values` of each row of views, as the column holds them: JSON text, or None for SQL NULL."""
    query = select(ViewRow.name, cast(ViewRow.pixel_values, String))
    with database.read() as connection:
        return {name: None if text is None else json.loads(text) for name, text in connection.execute(query)}


def _null(database: Database) -> set[str]:
    """The views whose row holds SQL NULL, and not the JSON `null`."""
    with database.read() as connection:
        return set(connection.scalars(select(ViewRow.name).where(ViewRow.pixel_values.is_(None))))


def _reorder(dataset: Dataset, order: list[str]) -> None:
    """Write the views of a dataset in another order: their rows get other places."""
    with dataset.write_lock():
        info = dataset.description.info
        dataset._redescribe(info=info.model_copy(update={"views": {name: info.views[name] for name in order}}))


class TestTheRowOfAView:
    def test_holds_them_and_a_view_that_declares_none_holds_null(
        self, catalogue: Catalogue, database: Database, dataset: Dataset
    ) -> None:
        assert _stored(database) == {
            "rgb": None,
            "depth": DEPTH_STORED,
            "thermal": {
                **THERMAL,
                "unit": None,
                "scale": 1.0,
                "offset": 0.0,
                "valid_range": None,
                "invalid_values": [],
                "default_display_range": None,
            },
        }
        assert _null(database) == {"rgb"}
        info = catalogue.open("ds").info
        assert set(info.pixel_values) == {"depth", "thermal"}
        assert info.pixel_values["depth"].to_json() == DEPTH_STORED
        assert info.pixel_values == dataset.info.pixel_values

    def test_a_dataset_whose_views_declare_none_is_described_as_before(
        self, catalogue: Catalogue, database: Database
    ) -> None:
        dataset = _add(catalogue, {"image": Image, "clip": Video}, {})

        assert _stored(database) == {"image": None, "clip": None}
        assert _null(database) == {"image", "clip"}
        assert catalogue.open("ds").info.pixel_values == {}
        assert dataset.info.spec_version == LAYOUT_VERSION == 7

    def test_the_catalogue_says_version_7(self, database: Database, dataset: Dataset) -> None:
        with database.read() as connection:
            assert connection.scalar(select(IncarnationRow.spec_version)) == 7

    def test_a_view_of_frames_keeps_them_too(self, catalogue: Catalogue) -> None:
        _add(catalogue, {"image": SequenceFrame}, {"image": DEPTH})

        assert catalogue.open("ds").info.pixel_values["image"].to_json() == DEPTH_STORED


class TestExactNumbers:
    """DATA-66, through a write of the description and a read of it, on each engine."""

    @pytest.mark.parametrize("case", list(EXACT))
    def test_each_number_keeps_its_exact_value(self, catalogue: Catalogue, database: Database, case: str) -> None:
        declared, field, as_stored = EXACT[case]
        _add(catalogue, {"image": Image}, {"image": declared})

        read = catalogue.open("ds").info.pixel_values["image"]

        given, got = declared[field], getattr(read, field)
        given = given if isinstance(given, list) else [given]
        got = list(got) if isinstance(got, tuple) else [got]
        assert [(type(number), repr(number)) for number in got] == [(type(number), repr(number)) for number in given]
        # In JSON, a whole number beyond ±(2⁵³ − 1) is its digits, and every other number is a JSON number.
        assert _stored(database)["image"][field] == as_stored

    def test_they_answer_as_they_were_declared(self, catalogue: Catalogue) -> None:
        _add(catalogue, {"image": Image}, {"image": EXACT["max uint64"][0]})

        assert catalogue.open("ds").info.pixel_values["image"].to_declaration() == {
            "modality": "intensity",
            "dtype": "uint64",
            "invalid_values": ["18446744073709551615"],
        }


class TestAWriteOfTheDescription:
    """Only the import that makes a dataset gives its views their pixel values (DATA-62)."""

    def test_a_reordering_of_the_views_keeps_them(
        self, catalogue: Catalogue, database: Database, dataset: Dataset
    ) -> None:
        before = _stored(database)

        _reorder(dataset, ["thermal", "rgb", "depth"])

        reopened = catalogue.open("ds")
        assert list(reopened.info.views) == ["thermal", "rgb", "depth"]
        assert reopened.info.pixel_values == dataset.info.pixel_values
        assert _stored(database) == before

    def test_another_change_keeps_them(self, catalogue: Catalogue, database: Database, dataset: Dataset) -> None:
        before = _stored(database)

        dataset.set_storage_mode("embedded")

        assert catalogue.open("ds").info.storage_mode == "embedded"
        assert _stored(database) == before

    @pytest.mark.parametrize(
        "pixel_values",
        [
            {"depth": {**DEPTH, "unit": "mm"}, "thermal": THERMAL},
            {"depth": DEPTH},
            {"depth": DEPTH, "thermal": THERMAL, "rgb": THERMAL},
        ],
        ids=["changed", "taken away", "given to a view that declares none"],
    )
    def test_one_that_would_change_them_is_refused(
        self, catalogue: Catalogue, database: Database, dataset: Dataset, pixel_values: dict[str, Any]
    ) -> None:
        before = _stored(database)
        info = dataset.description.info
        changed = DatasetInfo.model_validate({**dict(info), "tables": {}, "pixel_values": pixel_values})

        with dataset.write_lock(), pytest.raises(ValueError, match="pixel values of the view"):
            dataset._redescribe(info=changed)

        assert _stored(database) == before
        assert catalogue.open("ds").info.pixel_values == info.pixel_values


class TestPixelValuesThatThisReleaseDoesNotRead:
    @pytest.mark.parametrize(
        "unreadable",
        [
            {**DEPTH, "dtype": "uint12"},
            {**DEPTH, "colormap": "viridis"},  # a field that this release does not know
            {**DEPTH, "scale": 10**400},
            ["not", "a", "declaration"],
        ],
    )
    def test_the_view_reads_as_declaring_none_and_its_row_keeps_them(
        self,
        catalogue: Catalogue,
        database: Database,
        dataset: Dataset,
        caplog: pytest.LogCaptureFixture,
        unreadable: Any,
    ) -> None:
        with database.write() as connection:
            connection.execute(update(ViewRow).where(ViewRow.name == "depth").values(pixel_values=unreadable))
        stored = _stored(database)

        with caplog.at_level(logging.WARNING):
            reopened = catalogue.open("ds")

        assert list(reopened.info.views) == ["rgb", "depth", "thermal"]
        assert set(reopened.info.pixel_values) == {"thermal"}
        assert "pixel values of the view" in caplog.text and "(view 'depth')" in caplog.text
        # A write that rewrites its row keeps them as they are.
        _reorder(reopened, ["depth", "thermal", "rgb"])
        reopened.set_storage_mode("embedded")
        assert _stored(database) == stored
        assert list(catalogue.open("ds").info.views) == ["depth", "thermal", "rgb"]

    def test_on_a_view_of_another_kind_they_are_left_out(
        self, catalogue: Catalogue, database: Database, caplog: pytest.LogCaptureFixture
    ) -> None:
        _add(catalogue, {"image": Image, "clip": Video}, {})
        with database.write() as connection:
            connection.execute(update(ViewRow).where(ViewRow.name == "clip").values(pixel_values=DEPTH))

        with caplog.at_level(logging.WARNING):
            reopened = catalogue.open("ds")

        assert set(reopened.info.views) == {"image", "clip"} and reopened.info.pixel_values == {}
        assert "neither images nor frames" in caplog.text
        assert _stored(database)["clip"] == DEPTH
