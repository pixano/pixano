# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The datasets of a library, as the production database knows them, on each engine (DATA-32, DATA-33, DATA-67)."""

import io
import shutil
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import PIL.Image
import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError

from pixano.datasets import Dataset, DatasetInfo, contents
from pixano.datasets.contents import Incarnation, Preview, make_preview
from pixano.datasets.locking import dataset_mutation_lock
from pixano.datasets.utils.errors import (
    DatasetBusyError,
    DatasetNotFoundError,
    DatasetReplacedError,
    NameTakenError,
)
from pixano.db import Catalogue, CatalogueEntry, Database, set_up_database
from pixano.schemas import Entity, Image, Record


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


def _jpeg(color: str) -> bytes:
    encoded = io.BytesIO()
    PIL.Image.new("RGB", (40, 20), color).save(encoded, "JPEG")
    return encoded.getvalue()


#: One for each image, so that no two mosaics look the same. None is white, as what is left empty.
COLORS = ("red", "green", "blue", "yellow", "black", "pink")


def _image(number: int, color: str = "") -> Image:
    return Image(
        id=f"i{number}",
        record_id=f"r{number}",
        logical_name="image",
        width=40,
        height=20,
        format="JPEG",
        raw_bytes=_jpeg(color or COLORS[number]),
    )


def _build(catalogue: Catalogue, name: str, id: str = "", creation_date: str = "") -> Dataset:
    """A dataset made in a folder of its own, that no row names."""
    info = DatasetInfo(id=id, name=name, record=Record, entity=Entity, views={"image": Image})
    info.creation_date = creation_date or info.creation_date
    folder = f"{id or name}-{len(list(catalogue.library_dir.iterdir()))}"
    return Dataset.create(catalogue.library_dir / folder, info)


@contextmanager
def _adding(catalogue: Catalogue, new: Dataset, replacing: Incarnation | None = None) -> Iterator[None]:
    with catalogue.adding(new, new.path.name, replacing=replacing):
        yield


def _add(catalogue: Catalogue, name: str, id: str = "", creation_date: str = "") -> CatalogueEntry:
    with _adding(catalogue, _build(catalogue, name, id, creation_date)):
        pass
    entry = catalogue.find_by_name(name)
    assert entry is not None
    return entry


# ----------------------------------------------------------------------
# Finding
# ----------------------------------------------------------------------


def test_a_dataset_is_found_by_its_id_and_by_its_exact_name(catalogue: Catalogue) -> None:
    dashed, underscored = _add(catalogue, "my-pets", "one"), _add(catalogue, "my_pets", "two")

    assert catalogue.find("one") == dashed
    assert catalogue.find_by_name("my_pets") == underscored
    assert catalogue.find_by_name("My-Pets") is None
    assert catalogue.find("my-pets") is None
    assert catalogue.resolve("my-pets") == catalogue.resolve("one") == dashed
    with pytest.raises(DatasetNotFoundError, match="'my pets'"):
        catalogue.resolve("my pets")
    assert dashed.created_at.tzinfo is not None


def test_the_library_is_listed_by_one_query_that_opens_no_dataset(catalogue: Catalogue, database: Database) -> None:
    for name in ("b", "a", "É", "Z"):
        _add(catalogue, name)
    before = sorted(catalogue.library_dir.rglob("*"))
    shutil.move(catalogue.library_dir, catalogue.library_dir.with_name("away"))
    queries: list[str] = []
    event.listen(database.engine, "before_cursor_execute", lambda *args: queries.append(args[2]))

    listed = catalogue.list_datasets()

    assert [dataset.name for dataset in listed] == ["Z", "a", "b", "É"]  # the same on every engine
    assert len([query for query in queries if query.startswith("SELECT") and "datasets" in query]) == 1
    assert listed[0].num_records == 0
    assert listed[0].description["name"] == "Z"
    shutil.move(catalogue.library_dir.with_name("away"), catalogue.library_dir)
    assert sorted(catalogue.library_dir.rglob("*")) == before


def test_a_folder_that_no_row_names_is_no_dataset(catalogue: Catalogue) -> None:
    dataset = _build(catalogue, "birds")

    assert catalogue.list_datasets() == []
    assert catalogue.find(dataset.id) is None
    with pytest.raises(DatasetNotFoundError):
        catalogue.resolve(dataset.id)


# ----------------------------------------------------------------------
# Adding and replacing
# ----------------------------------------------------------------------


def test_a_name_is_taken_letter_for_letter(catalogue: Catalogue) -> None:
    _add(catalogue, "pets", "one")
    second = _build(catalogue, "pets", "two")

    with pytest.raises(NameTakenError, match="'pets'"), _adding(catalogue, second):
        pytest.fail("its folder must not be put in the library")
    assert [dataset.id for dataset in catalogue.list_datasets()] == ["one"]


def test_of_two_that_take_a_name_at_once_one_is_refused(catalogue: Catalogue) -> None:
    news = [_build(catalogue, "pets", id) for id in ("one", "two")]
    both = threading.Barrier(2)

    def add(new: Dataset) -> str:
        both.wait()
        try:
            with _adding(catalogue, new):
                return "added"
        except NameTakenError:
            return "taken"

    with ThreadPoolExecutor() as pool:
        assert sorted(pool.map(add, news)) == ["added", "taken"]
    assert len(catalogue.list_datasets()) == 1


def test_a_dataset_whose_folder_cannot_be_put_there_is_not_added(catalogue: Catalogue) -> None:
    old = _add(catalogue, "pets", "one")
    new = _build(catalogue, "pets", "two")

    with pytest.raises(OSError, match="disk"), _adding(catalogue, new, old.incarnation):
        raise OSError("disk full")

    assert catalogue.find_by_name("pets") == old


def test_a_dataset_takes_the_place_of_another_once(catalogue: Catalogue) -> None:
    old = _add(catalogue, "pets", "one")
    new = _build(catalogue, "pets", "two")

    with _adding(catalogue, new, old.incarnation):
        pass

    assert [(listed.id, listed.name) for listed in catalogue.list_datasets()] == [("two", "pets")]
    with pytest.raises(DatasetReplacedError), _adding(catalogue, new, old.incarnation):
        pytest.fail("what it replaces is not there any more")


def test_only_a_name_that_is_taken_is_said_to_be(catalogue: Catalogue) -> None:
    """Two datasets of one ID are a fault of ours, and so is what fails as the folder is put in the library."""
    _add(catalogue, "pets", "one")

    with pytest.raises(IntegrityError), _adding(catalogue, _build(catalogue, "birds", "one")):
        pass
    fault = IntegrityError("insert", None, Exception("of another database"))
    with pytest.raises(IntegrityError), _adding(catalogue, _build(catalogue, "birds", "two")):
        raise fault

    assert [listed.name for listed in catalogue.list_datasets()] == ["pets"]


def test_a_date_that_ends_with_z_is_read(catalogue: Catalogue) -> None:
    """RFC 3339 writes UTC so, which Python 3.10 does not read."""
    entry = _add(catalogue, "pets", "one", creation_date="2026-12-25T10:00:00Z")

    assert entry.created_at == datetime(2026, 12, 25, 10, tzinfo=timezone.utc)


def test_a_date_reads_the_same_wherever_it_was_written(catalogue: Catalogue) -> None:
    written = "2026-12-25T00:30:00.123456+01:00"

    entry = _add(catalogue, "pets", "one", creation_date=written)

    assert entry.created_at == datetime.fromisoformat(written)
    assert entry.created_at.utcoffset() == timedelta(0)
    replaced = Incarnation("one", datetime.fromisoformat(written))
    with _adding(catalogue, _build(catalogue, "pets", "two"), replaced):
        pass


# ----------------------------------------------------------------------
# Bookmarks
# ----------------------------------------------------------------------


def test_a_bookmark_is_put_on_and_taken_off(catalogue: Catalogue) -> None:
    _add(catalogue, "pets", "one")

    assert catalogue.toggle_bookmark("one", "TODO") == ["TODO"]
    assert catalogue.toggle_bookmark("one", "NEW") == ["TODO", "NEW"]
    assert catalogue.toggle_bookmark("one", "TODO") == ["NEW"]
    assert catalogue.find("one").bookmarks == ["NEW"]  # type: ignore[union-attr]
    with pytest.raises(DatasetNotFoundError):
        catalogue.toggle_bookmark("two", "NEW")


def test_bookmarks_put_on_at_once_are_all_kept(catalogue: Catalogue, database: Database) -> None:
    """By two replicas, each with a pool of its own."""
    _add(catalogue, "pets", "one")
    other = Database(database.url)
    replicas = [catalogue, Catalogue(other, catalogue.library_dir)]
    marks = [f"mark{number}" for number in range(8)]
    try:
        with ThreadPoolExecutor(len(marks)) as pool:
            list(pool.map(lambda mark: replicas[int(mark[-1]) % 2].toggle_bookmark("one", mark), marks))
    finally:
        other.close()

    assert sorted(catalogue.find("one").bookmarks) == marks  # type: ignore[union-attr]


def test_a_dataset_that_is_being_written_takes_a_bookmark(catalogue: Catalogue) -> None:
    entry = _add(catalogue, "pets", "one")
    opened = Dataset(catalogue.folder_of(entry))
    with ThreadPoolExecutor() as pool, dataset_mutation_lock(opened.path):
        with pytest.raises(DatasetBusyError):
            pool.submit(opened.add_data, "records", [Record(id="r")]).result()
        assert pool.submit(catalogue.toggle_bookmark, "one", "TODO").result() == ["TODO"]


# ----------------------------------------------------------------------
# The preview
# ----------------------------------------------------------------------


def _fill(dataset: Dataset, images: list[Image], records: int = 6) -> Dataset:
    dataset.add_records({"records": [Record(id=f"r{number}") for number in range(records)], "images": images})
    return dataset


def _shown_by(dataset: Dataset) -> set[str]:
    return {image.id for image in make_preview(dataset).images}


def test_the_library_shows_the_first_images_of_a_dataset(catalogue: Catalogue) -> None:
    dataset = _fill(_build(catalogue, "pets", "one"), [_image(number) for number in range(6)])
    with _adding(catalogue, dataset):
        pass

    listed = catalogue.describe("one")

    assert listed is not None and listed.num_records == 6
    assert listed.description == dataset.read_description()
    assert PIL.Image.open(io.BytesIO(listed.preview or b"")).size == contents.PREVIEW_SIZE
    assert _shown_by(dataset) == {"i0", "i1", "i2", "i3"}


def test_a_preview_shows_no_image_of_a_deleted_record(catalogue: Catalogue) -> None:
    """Its row stays when the record alone is deleted, as `DELETE /datasets/{id}/records/{id}` does."""
    dataset = _fill(_build(catalogue, "pets"), [_image(number) for number in range(6)])

    dataset.delete_data("records", ["r1"])
    assert _shown_by(dataset) == {"i0", "i2", "i3", "i4"}

    dataset.delete_data("records", [f"r{number}" for number in range(6)])
    assert make_preview(dataset) == Preview()


def test_a_preview_is_made_of_the_first_images_that_can_be_shown(
    catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither one kept by its address, nor one that nothing reads, takes the place of another."""
    monkeypatch.setattr(contents, "_ROWS_AT_ONCE", 3)
    kept_elsewhere = [
        Image(id=f"u{n}", record_id="r0", logical_name="image", uri=f"https://example.com/{n}.jpg") for n in range(7)
    ]
    unreadable = [_unreadable(number) for number in range(5)]
    images = [*kept_elsewhere, *unreadable, *(_image(number) for number in range(6))]

    assert _shown_by(_fill(_build(catalogue, "pets"), images)) == {"i0", "i1", "i2", "i3"}


def test_a_table_of_images_that_nothing_reads_is_not_read_whole(
    catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An import of a format that nothing reads would otherwise read all that it wrote before, at each write."""
    monkeypatch.setattr(contents, "_UNREADABLE_IMAGES", 5)
    images = [*(_unreadable(number) for number in range(5)), _image(0)]

    assert make_preview(_fill(_build(catalogue, "pets"), images)) == Preview()


def _unreadable(number: int) -> Image:
    return Image(id=f"x{number}", record_id="r0", logical_name="image", raw_bytes=b"not an image")


def test_a_preview_that_cannot_be_made_stops_nothing(catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: object) -> None:
        raise MemoryError("no room for a mosaic")

    monkeypatch.setattr(contents, "create_mosaic", fail)

    assert make_preview(_fill(_build(catalogue, "pets"), [_image(0)])) == Preview()
