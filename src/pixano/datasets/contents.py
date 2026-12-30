# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What the library shows of a dataset beside its description: how many records it holds, and a preview.

The catalogue (`pixano.db.catalogue`) keeps both in the row of the dataset, which gets, after each write, what
the write changed of them.
"""

import io
import logging
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import TYPE_CHECKING

import PIL.Image
import pyarrow as pa
from lancedb.pydantic import LanceModel
from lancedb.table import LanceTable

from pixano.datasets.value_ranges import gray_picture
from pixano.features.utils.image import create_mosaic
from pixano.schemas import SchemaGroup, is_image, is_sequence_frame
from pixano.utils.python import IDS_PER_QUERY, to_sql_list


if TYPE_CHECKING:
    from pixano.datasets.dataset import Dataset
    from pixano.datasets.pixel_values import PixelValueSpec


logger = logging.getLogger(__name__)

RECORDS = SchemaGroup.RECORD.value
"""The table of the records."""

PREVIEW_IMAGES = 4
"""How many images the mosaic of a dataset shows, at most."""

PREVIEW_SIZE = (350, 150)
"""The size of the mosaic, in pixels."""

_ROWS_AT_ONCE = IDS_PER_QUERY
"""How many images are looked at, by their IDs alone, to find those that have a record."""

_UNREADABLE_IMAGES = 64
"""After how many images that nothing reads the mosaic does with those that it has. While it lacks some, each write
that adds images makes it again: an import of a format that nothing reads would read all that it wrote, each time."""


@dataclass(frozen=True)
class Incarnation:
    """A dataset between its creation and its replacement or its deletion (DATA-67).

    Attributes:
        dataset_id: The dataset's ID.
        created_at: When it was created, which tells it from what replaces it.
    """

    dataset_id: str
    created_at: datetime


@dataclass(frozen=True)
class ShownImage:
    """An image that the mosaic of a dataset shows."""

    table: str
    id: str
    record_id: str

    def to_json(self) -> dict[str, str]:
        """What the catalogue keeps of it."""
        return asdict(self)


@dataclass(frozen=True)
class Preview:
    """What the library shows of the images of a dataset.

    Attributes:
        jpeg: The mosaic. None when no image can be shown.
        images: The images that it shows.
    """

    jpeg: bytes | None = None
    images: tuple[ShownImage, ...] = ()


@dataclass(frozen=True)
class Contents:
    """What a write changed of what the library shows. None: it is as it was."""

    num_records: int | None = None
    preview: Preview | None = None


class WrittenRows:
    """What a write did to the rows that the library shows something of: the records, and the images (DATA-72).

    Attributes:
        change_the_records: Whether the number of records may have changed.
        change_the_preview: Whether the mosaic is to be made again.
    """

    def __init__(self, shown: Sequence[ShownImage]) -> None:
        """Begin a write.

        Args:
            shown: The images that the mosaic shows before it.
        """
        self.change_the_records = False
        self.change_the_preview = False
        self._lacks_images = len(shown) < PREVIEW_IMAGES
        self._shown = {(image.table, image.id) for image in shown}
        self._shown |= {(RECORDS, image.record_id) for image in shown}

    def write(self, table_name: str, schema: type | None, rows: Sequence[LanceModel] | pa.Table | None) -> None:
        """Rows were added or changed.

        Args:
            table_name: Their table.
            schema: Its schema. None for a table that the dataset does not declare.
            rows: The rows. None when any of them may have changed.
        """
        if schema is None or not self._concerns(table_name, schema):
            return
        if rows is None or (self._lacks_images and is_shown_table(schema)):
            self.change_the_preview = True
        elif isinstance(rows, pa.Table):
            self._touch(table_name, rows.column("id").to_pylist())
        else:
            self._touch(table_name, [row.id for row in rows])  # type: ignore[attr-defined]

    def delete(self, table_name: str, schema: type | None, ids: Iterable[str]) -> None:
        """Rows were deleted."""
        if schema is not None and self._concerns(table_name, schema):
            self._touch(table_name, ids)

    def _concerns(self, table_name: str, schema: type) -> bool:
        if table_name == RECORDS:
            self.change_the_records = True
            return True
        return is_shown_table(schema)

    def _touch(self, table_name: str, ids: Iterable[str]) -> None:
        if not self.change_the_preview:
            self.change_the_preview = any((table_name, id) in self._shown for id in ids)


def make_preview(dataset: "Dataset") -> Preview:
    """Make the mosaic of the first images of a dataset.

    Whatever goes wrong with it stops no write: the dataset then has none (DATA-72).

    Args:
        dataset: The dataset, whose write lock the caller holds.

    Returns:
        The mosaic of up to `PREVIEW_IMAGES` images whose bytes the dataset holds, with which they are.
    """
    try:
        shown = []
        for image, picture in _first_images(dataset):
            shown.append((image, picture))
            if len(shown) == PREVIEW_IMAGES:
                break
        if not shown:
            return Preview()
        jpeg = io.BytesIO()
        create_mosaic([picture for _, picture in shown], PREVIEW_SIZE).save(jpeg, "JPEG")
        return Preview(jpeg.getvalue(), tuple(image for image, _ in shown))
    except Exception:  # noqa: BLE001 - a picture of the library is not worth the rows that were written
        logger.warning("Dataset %s: its preview cannot be made, and it has none", dataset.id, exc_info=True)
        return Preview()


def is_shown_table(schema: type) -> bool:
    """Whether the rows of a table are images that a mosaic can show."""
    return is_image(schema) or is_sequence_frame(schema)


def _first_images(dataset: "Dataset") -> Iterator[tuple[ShownImage, PIL.Image.Image]]:
    """The first images of each table, without those that cannot be shown.

    An image has no place in the mosaic when the dataset keeps its address alone, when its record was deleted
    without it, or when nothing reads it. A value image takes its place in gray, painted on the range of its view
    (DATA-61, DATA-63).
    """
    unreadable = 0
    pixel_values = dataset.info.pixel_values
    for table_name in sorted(name for name, schema in dataset.info.tables.items() if is_shown_table(schema)):
        table = dataset.open_table(table_name)
        if "raw_bytes" not in table.schema.names:
            continue
        for images in _images_with_a_record(dataset, table):
            encoded = _raw_bytes(table, [image_id for image_id, _, _ in images])
            for image_id, record_id, logical_name in images:
                picture = _read(encoded.get(image_id, b""), pixel_values.get(logical_name or ""))
                if picture is not None:
                    yield ShownImage(table_name, image_id, record_id), picture
                    continue
                unreadable += 1
                if unreadable == _UNREADABLE_IMAGES:
                    return


def _images_with_a_record(dataset: "Dataset", table: LanceTable) -> Iterator[list[tuple[str, str, str | None]]]:
    """The IDs of the images whose bytes a table holds, of their records and of their views, a few at a time.

    In the order of the table. The view of an image finds the pixel values that it is painted with (DATA-61).
    """
    names = table.schema.names
    columns = ["id", "record_id", *(["logical_name"] if "logical_name" in names else [])]
    held = table.search(None).select(columns).limit(None)
    if "uri" in names:  # a view has an address or bytes, never both
        held = held.where("uri IS NULL OR uri = ''")
    for batch in held.to_batches(_ROWS_AT_ONCE):
        ids, record_ids = batch.column("id").to_pylist(), batch.column("record_id").to_pylist()
        views = batch.column("logical_name").to_pylist() if "logical_name" in columns else [None] * len(ids)
        images = list(zip(ids, record_ids, views, strict=True))
        there = dataset._existing_ids(RECORDS, sorted({record_id for _, record_id, _ in images}))  # noqa: SLF001
        images = [image for image in images if image[1] in there]
        for start in range(0, len(images), PREVIEW_IMAGES):
            yield images[start : start + PREVIEW_IMAGES]


def _raw_bytes(table: LanceTable, image_ids: list[str]) -> dict[str, bytes]:
    rows = table.search(None).where(f"id IN {to_sql_list(image_ids)}").select(["id", "raw_bytes"]).to_arrow()
    return dict(zip(rows.column("id").to_pylist(), rows.column("raw_bytes").to_pylist(), strict=True))


def _read(encoded: bytes | None, pixel_values: "PixelValueSpec | None" = None) -> PIL.Image.Image | None:
    """An image, large enough for the mosaic and no larger where its format can be read so. None: nothing reads it.

    A value image is painted in gray on the default display range of its view, else on its automatic range, its
    view's pixel values applying only to a file of the declared type (DATA-61, DATA-63, DATA-64). An ordinary image
    is read as it always was.
    """
    try:
        gray = gray_picture(encoded or b"", pixel_values)
        if gray is not None:
            return gray.convert("RGB")
        picture = PIL.Image.open(io.BytesIO(encoded or b""))
        picture.draft("RGB", PREVIEW_SIZE)
        return picture.convert("RGB")
    except Exception:  # noqa: BLE001 - whatever a file that nobody checked makes a decoder raise
        return None
