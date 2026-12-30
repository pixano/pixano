# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The datasets of a library, as the production database knows them, on each engine (DATA-32, DATA-33, DATA-67)."""

import io
import os
import re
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
from pixano.datasets import dataset as dataset_module
from pixano.datasets.contents import Incarnation, Preview, make_preview
from pixano.datasets.locking import dataset_mutation_lock
from pixano.datasets.utils.errors import (
    DatasetBusyError,
    DatasetFilesMissingError,
    DatasetIntegrityError,
    DatasetNotFoundError,
    DatasetReplacedError,
    LibraryMissingError,
    NameTakenError,
)
from pixano.db import Catalogue, CatalogueEntry, Database, DatabaseNotReadyError, set_up_database
from pixano.db.catalogue import _RowsOfDataset
from pixano.schemas import Entity, Image, Record
from pixano.statistics.definitions import StatisticLevel
from tests.fixtures.storage import count_stored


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


def test_the_library_is_listed_without_opening_a_dataset(catalogue: Catalogue, database: Database) -> None:
    """By as many queries, however many datasets it holds."""
    queries: list[str] = []
    event.listen(database.engine, "before_cursor_execute", lambda *args: queries.append(args[2]))
    _add(catalogue, "b")
    queries.clear()
    catalogue.list_datasets()
    for_one = len(queries)
    for name in ("a", "É", "Z"):
        _add(catalogue, name)
    shutil.move(catalogue.library_dir, catalogue.library_dir.with_name("away"))
    queries.clear()

    listed = catalogue.list_datasets()

    assert len(queries) == for_one
    assert [dataset.name for dataset in listed] == ["Z", "a", "b", "É"]  # the same on every engine
    assert (listed[0].num_records, listed[0].info.views) == (0, {"image": Image})
    assert not catalogue.library_dir.exists()


def test_a_folder_that_no_row_names_is_no_dataset(catalogue: Catalogue) -> None:
    dataset = _build(catalogue, "birds")

    assert catalogue.list_datasets() == []
    assert catalogue.find(dataset.id) is None
    with pytest.raises(DatasetNotFoundError):
        catalogue.resolve(dataset.id)


def test_a_dataset_without_its_files_says_what_is_missing(catalogue: Catalogue) -> None:
    entry = _add(catalogue, "birds")
    shutil.rmtree(catalogue.folder_of(entry))
    with pytest.raises(DatasetFilesMissingError) as lost:
        catalogue.open(entry)
    assert str(catalogue.library_dir) not in str(lost.value)

    shutil.rmtree(catalogue.library_dir)
    with pytest.raises(LibraryMissingError) as missing:
        catalogue.open(entry)
    assert not isinstance(missing.value, DatasetFilesMissingError)
    assert not catalogue.library_dir.exists()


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


def test_a_dataset_that_was_added_is_written_through_the_catalogue(catalogue: Catalogue) -> None:
    """Whoever built it may go on with it: what it then changes is in its rows, and not in its memory alone."""
    built = _build(catalogue, "pets", "one")
    built.add_constraint("records", "comment", ["before"])
    with _adding(catalogue, built):
        pass

    built.add_constraint("records", "split", ["train"])
    built.ensure_record_embedding_space("clip", "v1", dim=8)
    built.add_data("records", [Record(id="r")])

    opened = catalogue.open("one")
    assert [constraint.name for constraint in opened.features_values.records["records"]] == ["comment", "split"]
    assert [space["model_id"] for space in opened.record_embedding_spaces()] == ["clip"]
    assert catalogue.describe("one").num_records == 1
    assert opened.description.revision == built.description.revision


def test_a_dataset_that_was_added_is_the_one_of_its_new_folder(catalogue: Catalogue) -> None:
    staged = Dataset.create(
        catalogue.library_dir.parent / "staging", DatasetInfo(id="one", name="pets", record=Record)
    )
    with catalogue.adding(staged, "one"):
        shutil.move(staged.path, catalogue.library_dir / "one")

    staged.add_data("records", [Record(id="r")])

    assert staged.path == catalogue.library_dir / "one"
    assert catalogue.open("one").open_table("records").count_rows() == 1
    assert not (catalogue.library_dir.parent / "staging").exists()


def test_a_dataset_that_was_not_added_can_be_added_again(catalogue: Catalogue) -> None:
    built = _build(catalogue, "pets", "one")
    with pytest.raises(OSError, match="no room"), _adding(catalogue, built):
        raise OSError("no room")
    built.add_constraint("records", "split", ["train"])

    with _adding(catalogue, built):
        pass

    assert catalogue.open("one").features_values == built.features_values


def test_a_dataset_takes_the_place_of_another_once(catalogue: Catalogue) -> None:
    old = _add(catalogue, "pets", "one")
    new = _build(catalogue, "pets", "two")

    with _adding(catalogue, new, old.incarnation):
        pass

    assert [(listed.id, listed.name) for listed in catalogue.list_datasets()] == [("two", "pets")]
    with pytest.raises(DatasetReplacedError), _adding(catalogue, new, old.incarnation):
        pytest.fail("what it replaces is not there any more")


def test_a_dataset_that_is_replaced_is_refused_by_its_row_alone(catalogue: Catalogue) -> None:
    """Its files are still there, and nothing of its folder changed."""
    old = _add(catalogue, "pets", "one")
    opened = catalogue.open(old)
    assert catalogue.current("one", opened) is opened

    new = _build(catalogue, "pets", "two")
    with _adding(catalogue, new, old.incarnation):
        pass

    assert catalogue.find_by_name("pets").id == "two"  # type: ignore[union-attr]
    with pytest.raises(DatasetReplacedError):
        opened.add_data("records", [Record(id="r")])
    with pytest.raises(DatasetReplacedError), opened.table_to_maintain("records"):
        pytest.fail("it must not be written")
    assert count_stored(opened.path, "records") == 0
    with pytest.raises(DatasetNotFoundError):
        catalogue.current("one", opened)
    with pytest.raises(DatasetReplacedError), _adding(catalogue, new, old.incarnation):
        pytest.fail("what it replaces is not there any more")


def test_a_table_whose_dataset_goes_as_it_is_maintained_says_so(catalogue: Catalogue) -> None:
    """Whatever LanceDB then says of its files, the reason is that the dataset was replaced."""
    old = _add(catalogue, "pets", "one")
    opened = catalogue.open(old)

    with pytest.raises(DatasetReplacedError), opened.table_to_maintain("records"):
        with _adding(catalogue, _build(catalogue, "pets", "two"), old.incarnation):
            shutil.rmtree(opened.path)
        raise RuntimeError("lance error: Not found")

    with pytest.raises(RuntimeError), catalogue.open("two").table_to_maintain("records"):
        raise RuntimeError("no room")


def test_a_dataset_that_is_replaced_as_it_is_written_is_opened_again(catalogue: Catalogue) -> None:
    old = _add(catalogue, "pets", "one")
    opened, told = catalogue.open(old), []
    Dataset.register_cache_invalidation_hook(told.append)
    try:
        with pytest.raises(DatasetReplacedError), opened.write_lock():
            opened.add_data("records", [Record(id="r")])
            with _adding(catalogue, _build(catalogue, "pets", "two"), old.incarnation):
                told.clear()
    finally:
        Dataset._cache_invalidation_hooks.remove(told.append)

    assert told == ["one"]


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


def test_an_incarnation_is_told_by_when_it_was_created(catalogue: Catalogue) -> None:
    entry = _add(catalogue, "pets", "one")
    opened = catalogue.open(entry)
    later = _build(catalogue, "pets", "one")

    with _adding(catalogue, later, entry.incarnation):
        pass

    with pytest.raises(DatasetReplacedError):
        opened.add_data("records", [Record(id="r")])
    again = catalogue.current("one", opened)
    assert again is not opened
    assert again.info.creation_date == later.info.creation_date
    again.add_data("records", [Record(id="r")])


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
    opened = catalogue.open(entry)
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
    assert listed.info.views == {"image": Image}
    assert PIL.Image.open(io.BytesIO(listed.preview or b"")).size == contents.PREVIEW_SIZE
    assert _shown_by(dataset) == {"i0", "i1", "i2", "i3"}


def test_a_dataset_that_is_being_built_makes_no_preview(catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch) -> None:
    """An import writes many times before anything is shown: the preview is made once, as it ends."""

    def refuse(_: object) -> None:
        pytest.fail("nothing shows it yet")

    monkeypatch.setattr(dataset_module, "make_preview", refuse)

    _fill(_build(catalogue, "pets"), [_image(0)])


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


# ----------------------------------------------------------------------
# What a holder reads once another process wrote
# ----------------------------------------------------------------------


def test_who_keeps_a_dataset_reads_the_rows_that_another_wrote(catalogue: Catalogue) -> None:
    """ARCH-20. Its description did not change: it is not opened again, and keeps what LanceDB remembers."""
    _add(catalogue, "pets", "one")
    kept, other = catalogue.open("one"), catalogue.open("one")
    assert kept.open_table("records").count_rows() == 0

    other.add_data("records", [Record(id="a")])

    assert catalogue.current("one", kept) is kept
    assert kept.open_table("records").count_rows() == 1
    other.delete_data("records", ["a"])
    assert catalogue.current("one", kept).open_table("records").count_rows() == 0


def test_who_wrote_last_keeps_the_tables_that_it_opened_since(catalogue: Catalogue) -> None:
    _add(catalogue, "pets", "one")
    kept = catalogue.open("one")
    kept.add_data("records", [Record(id="a")])
    table = kept.open_table("records")

    assert catalogue.current("one", kept).open_table("records") is table


def _refused(dataset: Dataset) -> None:
    with pytest.raises(DatasetIntegrityError):
        dataset.add_data("entities", [Entity(id="e", record_id="nobody")])


def _read_under_the_lock(dataset: Dataset) -> None:
    with dataset.write_lock():
        dataset.open_table("records").count_rows()


def _back_from_an_older_version(dataset: Dataset) -> None:
    """As a rollback that is refused: it looks at the versions before the import, and restores none."""
    with dataset.write_lock():
        dataset.open_table("records").checkout(1)


@pytest.mark.parametrize(
    "write",
    [
        lambda dataset: dataset.set_default_record_embedding_space(dataset.record_embedding_space("siglip")["id"]),
        lambda dataset: dataset.set_default_record_embedding_space(dataset.record_embedding_space("clip")["id"]),
        lambda dataset: dataset.set_storage_mode("mixed"),
        lambda dataset: dataset.add_constraint("entities", "id", ["a"]),
        lambda dataset: dataset.ensure_record_embedding_space("clip", "", dim=2),
        lambda dataset: dataset.ensure_record_embedding_space("dinov2", "", dim=2),
        lambda dataset: dataset.drop_record_embeddings("nobody"),
        lambda dataset: dataset.ensure_entity_text_field("category"),
        _refused,
        _read_under_the_lock,
        _back_from_an_older_version,
    ],
    ids=[
        "another default", "the same default", "where the media are", "a constraint", "a space that is there",
        "a new space", "a space that is not there", "a new column, which the description declares", "a refused row",
        "a read", "an older version",
    ],
)  # fmt: skip
def test_what_leaves_the_rows_as_they_were_says_nothing_of_them(catalogue: Catalogue, write, mocker) -> None:
    """A second transaction could fail when the first one is made. What the description says is in it (DATA-33)."""
    dataset = catalogue.open(_with_spaces(catalogue))
    before = catalogue.find("one")

    told = mocker.spy(_RowsOfDataset, "update")

    write(dataset)

    after = catalogue.find("one")
    assert before is not None and after is not None
    assert (told.call_count, after.content_revision) == (0, before.content_revision)


def _by_an_open_table(dataset: Dataset) -> None:
    with dataset.write_lock():
        dataset.open_table("entities").add([Entity(id="e9", record_id="r0")])


def _in_the_middle(dataset: Dataset) -> None:
    """Rows that come after a change of the description, in one write."""
    with dataset.write_lock():
        dataset.set_storage_mode("mixed")
        dataset.add_data("entities", [Entity(id="e9", record_id="r0")])


def _then_fails(dataset: Dataset) -> None:
    with pytest.raises(RuntimeError, match="halfway"), dataset.write_lock():
        dataset.add_data("entities", [Entity(id="e9", record_id="r0")])
        raise RuntimeError("halfway")


@pytest.mark.parametrize(
    "write",
    [
        lambda dataset: dataset.add_data("records", [Record(id="r9")]),
        lambda dataset: dataset.update_data("entities", [Entity(id="e0", record_id="r0", parent_id="")]),
        lambda dataset: dataset.delete_data("entities", ["e0"]),
        lambda dataset: dataset.empty_model_record_embeddings("clip"),
        lambda dataset: dataset.ensure_statistic_columns(StatisticLevel.RECORD, {"stat_boxes_00000000": "int"}),
        lambda dataset: dataset.create_scalar_indexes(["record_id"], ["entities"]),
        _by_an_open_table,
        _in_the_middle,
        _then_fails,
    ],
    ids=[
        "a record", "a row that changes", "a row that goes", "a space that is emptied", "an undeclared column",
        "an index", "a table that the caller opened", "after the description", "before it failed",
    ],
)  # fmt: skip
def test_what_changes_a_table_is_told_to_who_keeps_the_dataset(catalogue: Catalogue, write) -> None:
    dataset = catalogue.open(_with_spaces(catalogue))
    before = catalogue.find("one")

    write(dataset)

    after = catalogue.find("one")
    assert before is not None and after is not None
    assert after.content_revision > before.content_revision


def _with_spaces(catalogue: Catalogue) -> str:
    """A dataset with a record, an object and the embeddings of two models; its ID."""
    dataset = catalogue.open(_add(catalogue, "pets", "one"))
    dataset.add_records({"records": [Record(id="r0")], "entities": [Entity(id="e0", record_id="r0")]})
    for model in ("clip", "siglip"):
        dataset.ensure_record_embedding_space(model, "", dim=2)
    return "one"


# ----------------------------------------------------------------------
# What a write changes of what the library shows
# ----------------------------------------------------------------------


def _shown(catalogue: Catalogue, id: str) -> tuple[bytes | None, set[str]]:
    """The mosaic of a dataset, and the images that it shows."""
    listed = catalogue.describe(id)
    assert listed is not None
    return listed.preview, {image.id for image in catalogue.open(id)._registration.begin_write(0)[0]}  # noqa: SLF001


def test_the_records_are_counted_by_the_writes(catalogue: Catalogue) -> None:
    dataset = catalogue.open(_add(catalogue, "pets", "one"))

    def count() -> int:
        return catalogue.find("one").num_records  # type: ignore[union-attr]

    dataset.add_records({"records": [Record(id=f"r{number}") for number in range(3)]})
    assert count() == 3
    dataset.merge_records({"records": [Record(id="r2"), Record(id="r3")]})
    assert count() == 4
    dataset.delete_records(["r0", "r1"])
    assert count() == 2
    dataset.update_data("records", [Record(id="r9")])
    assert count() == 3


def test_the_description_follows_the_dataset(catalogue: Catalogue) -> None:
    dataset = catalogue.open(_add(catalogue, "pets", "one"))

    dataset.ensure_entity_text_field("category")

    listed = catalogue.describe("one")
    assert listed is not None
    assert listed.info.entity is not None and "category" in listed.info.entity.model_fields


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root writes any file")
@pytest.mark.parametrize("database_url", ["sqlite"], indirect=True)
@pytest.mark.parametrize("refused", ["the file", "the data directory"])
def test_a_write_that_cannot_be_told_changes_no_table(catalogue: Catalogue, database: Database, refused: str) -> None:
    """The right to write the SQLite file was lost since the dataset was opened. The rows would stay uncounted."""
    dataset = catalogue.open(_add(catalogue, "pets", "one"))
    file = database.sqlite_path
    path = file if refused == "the file" else file.parent
    mode = path.stat().st_mode
    path.chmod(mode & 0o555)
    try:
        with pytest.raises(DatabaseNotReadyError, match=f"no right to write {re.escape(str(path))}$"):
            dataset.add_records({"records": [Record(id="r")]})
    finally:
        path.chmod(mode)

    assert (catalogue.find("one").num_records, catalogue.open("one").num_rows) == (0, 0)  # type: ignore[union-attr]
    dataset.add_records({"records": [Record(id="r")]})
    assert (catalogue.find("one").num_records, catalogue.open("one").num_rows) == (1, 1)  # type: ignore[union-attr]


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root writes any file")
@pytest.mark.parametrize("database_url", ["sqlite"], indirect=True)
def test_a_write_is_told_by_no_connection_that_only_reads(catalogue: Catalogue, database: Database) -> None:
    """One that was opened while the file was not to be written, and that the pool kept once it was again."""
    dataset = catalogue.open(_add(catalogue, "pets", "one"))
    file = database.sqlite_path
    database.close()
    mode = file.stat().st_mode
    file.chmod(mode & 0o555)
    try:
        assert catalogue.open("one").num_rows == 0
    finally:
        file.chmod(mode)

    dataset.add_records({"records": [Record(id="r")]})

    assert (catalogue.find("one").num_records, catalogue.open("one").num_rows) == (1, 1)  # type: ignore[union-attr]


def test_a_write_that_fails_halfway_is_told_too(catalogue: Catalogue) -> None:
    dataset = catalogue.open(_add(catalogue, "pets", "one"))

    with pytest.raises(RuntimeError, match="halfway"), dataset.write_lock():
        dataset.add_data("records", [Record(id="r")])
        raise RuntimeError("halfway")

    assert catalogue.find("one").num_records == 1  # type: ignore[union-attr]


def test_the_preview_is_made_by_the_writes_that_add_images(catalogue: Catalogue) -> None:
    dataset = catalogue.open(_add(catalogue, "pets", "one"))
    assert _shown(catalogue, "one") == (None, set())

    seen = []
    for number in range(6):
        dataset.add_records({"records": [Record(id=f"r{number}")], "images": [_image(number)]})
        seen.append(_shown(catalogue, "one"))

    assert [len(shown) for _, shown in seen] == [1, 2, 3, 4, 4, 4]
    assert len({preview for preview, _ in seen[:4]}) == 4
    assert seen[3] == seen[4] == seen[5]  # four are enough
    assert PIL.Image.open(io.BytesIO(seen[3][0] or b"")).size == (350, 150)


def test_the_preview_is_made_again_when_what_it_shows_changes(catalogue: Catalogue) -> None:
    dataset = catalogue.open(_add(catalogue, "pets", "one"))
    records, images = [Record(id=f"r{n}") for n in range(6)], [_image(n) for n in range(6)]
    dataset.add_records({"records": records, "images": images})
    first, shown = _shown(catalogue, "one")
    hidden = next(image for image in images if image.id not in shown)
    seen_image = next(image for image in images if image.id in shown)

    dataset.update_data("images", [_image(int(hidden.id[1:]), "gray")])
    assert _shown(catalogue, "one")[0] == first

    dataset.update_data("images", [_image(int(seen_image.id[1:]), "gray")])
    second, _ = _shown(catalogue, "one")
    assert second != first

    # Deleted with its record: it does not stay in sight.
    gone = next(iter(_shown(catalogue, "one")[1]))
    dataset.delete_records([f"r{gone[1:]}"])
    assert gone not in _shown(catalogue, "one")[1]
    dataset.delete_records([record.id for record in records])
    assert _shown(catalogue, "one") == (None, set())


def test_the_image_of_a_deleted_record_does_not_stay_in_sight(catalogue: Catalogue) -> None:
    """Its row stays when the record alone is deleted, as `DELETE /datasets/{id}/records/{id}` does."""
    dataset = catalogue.open(_add(catalogue, "pets", "one"))
    dataset.add_records({"records": [Record(id=f"r{n}") for n in range(6)], "images": [_image(n) for n in range(6)]})
    assert _shown(catalogue, "one")[1] == {"i0", "i1", "i2", "i3"}

    dataset.delete_data("records", ["r1"])
    assert _shown(catalogue, "one")[1] == {"i0", "i2", "i3", "i4"}

    dataset.delete_data("records", [f"r{n}" for n in range(6)])
    assert _shown(catalogue, "one") == (None, set())


def test_a_preview_that_cannot_be_made_refuses_no_write(catalogue: Catalogue, monkeypatch: pytest.MonkeyPatch) -> None:
    dataset = catalogue.open(_add(catalogue, "pets", "one"))
    dataset.add_records({"records": [Record(id="r0")], "images": [_image(0)]})
    assert _shown(catalogue, "one")[1] == {"i0"}

    def fail(*_: object) -> None:
        raise MemoryError("no room for a mosaic")

    monkeypatch.setattr("pixano.datasets.contents.create_mosaic", fail)
    dataset.add_records({"records": [Record(id="r1")], "images": [_image(1)]})

    assert _shown(catalogue, "one") == (None, set())
    assert catalogue.find("one").num_records == 2  # type: ignore[union-attr]
