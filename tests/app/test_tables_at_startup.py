# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""When the app starts, the datasets an older Pixano made get the tables they lack (DATA-54)."""

import json
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import lancedb
import pytest
from pydantic import create_model
from s3path import S3Path

from pixano.api.main import create_app
from pixano.api.settings import Settings
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.locking import dataset_mutation_lock
from pixano.datasets.missing_tables import create_missing_tables
from pixano.schemas import BBox, Entity, Image, KeyPoints, Record
from pixano.schemas.table_names import FAMILIES_OF_EVERY_DATASET
from pixano.statistics.definitions import StatisticChoices, StatisticLevel, StatisticMeasure, define_statistic
from pixano.statistics.registry import StatisticRegistry
from tests.datasets.test_tables_of_every_dataset import assert_holds_every_table
from tests.fixtures.datasets.older import create_older_dataset


LabelledBox = create_model("LabelledBox", __base__=BBox, label=(str, ""))
#: A view whose schema comes from a later build: this one cannot read it, and the file keeps it.
UNREADABLE_VIEW = {"base": "FutureView", "fields": {}}


def _info(name: str) -> DatasetInfo:
    """Boxes with a field of their own, on images."""
    return DatasetInfo(id=name, name=name, record=Record, entity=Entity, bbox=LabelledBox, views={"image": Image})


@pytest.fixture
def library(tmp_path: Path) -> Path:
    """A library of one dataset an older Pixano made: a record, an entity, and the tables of `_info` alone."""
    dataset = create_older_dataset(tmp_path / "library" / "older", _info("older"))
    dataset.add_records({"records": Record(id="r1"), "entities": Entity(id="e1", record_id="r1")})
    return tmp_path / "library"


def _start(library: Path) -> None:
    create_app(Settings(library_dir=str(library), models_dir=str(library.parent / "models")))


def _files(folder: Path) -> dict[Path, tuple[int, int, int]]:
    """What a write changes, for every file of a folder: its inode, its modification time and its size."""
    stats = {path: path.stat() for path in folder.rglob("*") if path.is_file()}
    return {path: (stat.st_ino, stat.st_mtime_ns, stat.st_size) for path, stat in stats.items()}


class TestAnOlderDataset:
    def test_gets_the_tables_it_lacks_and_keeps_what_it_holds(self, library: Path) -> None:
        info_file = library / "older" / "info.json"
        info = json.loads(info_file.read_text())
        info["views"]["lidar"] = UNREADABLE_VIEW
        info_file.write_text(json.dumps(info))

        _start(library)

        assert_holds_every_table(library / "older", _info("older"))
        assert json.loads(info_file.read_text())["views"]["lidar"] == UNREADABLE_VIEW
        assert [entity.id for entity in Dataset(library / "older").get_data("entities")] == ["e1"]

    def test_gets_them_indexed(self, library: Path) -> None:
        _start(library)

        masks = Dataset(library / "older").open_table("masks")
        assert {column for index in masks.list_indices() for column in index.columns} == {
            *("id", "record_id", "entity_id", "view_id", "frame_id", "tracklet_id", "frame_index"),
            *("source_type", "review_status"),
        }

    def test_declares_with_its_rows_a_table_nobody_declared(self, library: Path) -> None:
        """A request on the keypoints creates their table and never declares it: a migration to another
        layout does not see it."""
        keypoints = KeyPoints(
            id="k1", record_id="r1", entity_id="e1", template_id="t", coords=[0, 0], states=["visible"]
        )
        table = lancedb.connect(library / "older" / Dataset._DB_PATH).create_table("keypoints", schema=KeyPoints)
        table.add([keypoints])
        table.drop_columns(["review_status"])

        _start(library)

        assert_holds_every_table(library / "older", _info("older"))
        assert [row.id for row in Dataset(library / "older").get_data("keypoints")] == ["k1"]

    def test_gets_them_though_it_lost_a_table_it_declares(self, library: Path) -> None:
        """The lost one is not created again: its rows may be on their way, in a copy that is not over."""
        boxes = library / "older" / Dataset._DB_PATH / "bboxes.lance"
        shutil.rmtree(boxes)

        _start(library)

        declared = json.loads((library / "older" / "info.json").read_text())
        assert all(declared[family.slot_name] for family in FAMILIES_OF_EVERY_DATASET)
        assert not boxes.exists()

    def test_gets_one_a_stopped_start_left_half_made(self, library: Path) -> None:
        """Lance writes a transaction first: a process stopped then leaves a folder that does not open."""
        (library / "older" / Dataset._DB_PATH / "masks.lance" / "_transactions").mkdir(parents=True)

        _start(library)

        assert_holds_every_table(library / "older", _info("older"))

    def test_gets_them_after_a_job_s_write(self, library: Path) -> None:
        """The write under way when the app starts does not leave the dataset to the next start."""
        writing = threading.Event()

        def write() -> None:
            with dataset_mutation_lock(library / "older"):
                writing.set()
                time.sleep(0.2)

        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(write)
            assert writing.wait(10)
            create_missing_tables(library)

        assert_holds_every_table(library / "older", _info("older"))


class TestWhatAStartLeavesAsItIs:
    def test_every_file_once_the_first_start_is_done(self, library: Path) -> None:
        _start(library)
        before = _files(library)

        _start(library)

        assert _files(library) == before

    def test_a_dataset_that_lacks_nothing(self, tmp_path: Path) -> None:
        dataset = Dataset.create(tmp_path / "library" / "new", _info("new"))
        before = _files(dataset.path)

        _start(dataset.path.parent)

        assert _files(dataset.path) == before

    @pytest.mark.parametrize("newer_by", [-1, 1])
    def test_a_dataset_of_another_layout(self, library: Path, newer_by: int) -> None:
        """Opening an older one would migrate it, and this build does not know the tables of a newer one."""
        info_file = library / "older" / "info.json"
        layout = {"spec_version": Dataset._CURRENT_SPEC_VERSION + newer_by}
        info_file.write_text(json.dumps(json.loads(info_file.read_text()) | layout))
        before = _files(library / "older")

        _start(library)

        assert _files(library / "older") == before

    def test_a_dataset_of_pixano_0_6(self, library: Path) -> None:
        """It declares no records: with tables, its `info.json` would no longer read. Other datasets could then
        not be found, since the library is searched by reading each `info.json`."""
        info_file = library / "older" / "info.json"
        info_file.write_text(json.dumps({"id": "older", "spec_version": Dataset._CURRENT_SPEC_VERSION}))
        before = _files(library / "older")

        _start(library)

        assert _files(library / "older") == before
        Dataset(library / "older").create_missing_tables()
        assert DatasetInfo.from_json(info_file).tables == {}

    @pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root writes any folder")
    @pytest.mark.parametrize("folder", [".", "older", "older/db"])
    def test_a_read_only_dataset(self, library: Path, folder: str, caplog: pytest.LogCaptureFixture) -> None:
        before = _files(library / "older")
        (library / folder).chmod(0o555)
        try:
            _start(library)
        finally:
            (library / folder).chmod(0o755)

        assert _files(library / "older") == before
        assert "were not created" not in caplog.text

    def test_a_dataset_another_writer_holds(self, library: Path, caplog: pytest.LogCaptureFixture) -> None:
        before = _files(library / "older")

        with dataset_mutation_lock(library / "older"), ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(_start, library).result()

        assert _files(library / "older") == before
        assert "older: the tables it lacks were not created: Dataset is being modified" in caplog.text

    def test_a_folder_that_is_no_dataset_of_the_library(self, library: Path) -> None:
        """The library's listing skips the folders whose name starts with a dot."""
        hidden = (library / "older").rename(library / ".older")
        before = _files(hidden)

        _start(library)

        assert _files(hidden) == before

    def test_a_library_on_s3(self, library: Path) -> None:
        """Its key is also a folder of this disk, so that nothing but the kind of path tells it apart."""
        before = _files(library)

        create_missing_tables(S3Path(library))

        assert _files(library) == before


def test_an_error_on_one_dataset_is_logged_and_the_others_get_their_tables(
    library: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (library / "broken").mkdir()
    (library / "broken" / "info.json").write_text("{")

    _start(library)

    assert "broken: the tables it lacks were not created" in caplog.text
    assert_holds_every_table(library / "older", _info("older"))


class TestTheLibrarysStatistics:
    def test_get_their_table(self, library: Path) -> None:
        _start(library)

        assert (library / ".pixano" / "statistic_definitions.lance").is_dir()

    def test_do_not_keep_the_app_from_starting(self, library: Path, caplog: pytest.LogCaptureFixture) -> None:
        """Their folder cannot be made: a file has its name."""
        (library / ".pixano").write_text("")

        _start(library)

        assert "The tables the library lacks were not created" in caplog.text
        assert_holds_every_table(library / "older", _info("older"))

    def test_are_kept(self, library: Path) -> None:
        choices = StatisticChoices(level=StatisticLevel.RECORD, element="bbox", measure=StatisticMeasure.COUNT)
        composed, _ = StatisticRegistry(library).add(define_statistic(choices))

        _start(library)

        assert StatisticRegistry(library).definitions() == [composed]
