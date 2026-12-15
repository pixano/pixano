# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The single read point of a dataset, for planning a job and processing its chunks.

Symmetric to the writer, and for the same reason: a job kind enumerates what it is going to
process, then reads what a chunk needs — the boxes on its images, a medium's file —, without
opening a dataset itself. This keeps a single door into LanceDB, which will make it possible
to put a cache or a coordination there without touching a single kind. `write` reads through
the writer instead, under the write lock.

The dataset is opened on first use: a kind whose work fits in its parameters has nothing to
read, and must not require a dataset to exist.

What an earlier job processed is not in the dataset: the engine answers it from the history of the runs, in
PostgreSQL, which it hands a chunk's reader as a lookup (`JobReader.processed`, JOB-165).
"""

import io
import logging
import os
from typing import Any, BinaryIO, Callable, Iterable, Iterator, Sequence

from PIL import Image, UnidentifiedImageError

from pixano.datasets.utils.errors import TableMissingError
from pixano.schemas import MEDIA_TYPES, MediaType, media_type_of

from .history import DatasetKey, ProcessedLookup
from .media import MediaResolver, ResolvedMedia
from .progress import ChunkProgress
from .writer import DatasetReadSource


__all__ = ["MEDIA_TYPES", "NO_HISTORY", "JobReader", "MediaType", "media_type_of"]


logger = logging.getLogger("pixano-worker")

# How many rows we fetch per request when enumerating a table. Enough to amortise the round
# trip, small enough that a dataset of several million items is never held in memory at once.
PAGE_SIZE = 2_000


def _no_history(dataset: DatasetKey, request_ids: list[str]) -> set[str]:
    """The history of a reader that has none, which refuses to answer.

    Raises:
        RuntimeError: Always: answering that nothing was processed would make the kind ask its model again what
            an earlier job processed, without a word.
    """
    raise RuntimeError(
        "this reader has no history of the runs: a kind asks which of its requests an earlier job processed while "
        "it processes a chunk, not when it plans a job or closes one (JOB-161)"
    )


#: The history of a reader that has none: planning's, the closing step's, one built without the engine. Asked,
#: it refuses rather than say that nothing was processed.
NO_HISTORY: ProcessedLookup = _no_history


class JobReader:
    """Reads a dataset on behalf of a job kind.

    Attributes:
        media: How to designate a media for the inference.
        progress: The running chunk's progress: a long chunk says here how far it got, and stops
            between two of its steps when its job was cancelled. Planning has no chunk: its
            progress counts nothing.
        job_id: The job it reads for.
    """

    def __init__(
        self,
        open_dataset: Callable[[], DatasetReadSource],
        media: MediaResolver,
        progress: ChunkProgress | None = None,
        job_id: str = "",
        history: ProcessedLookup = NO_HISTORY,
    ) -> None:
        """Bind a reader to a dataset, to the way its media are resolved, and to a job's running chunk.

        Args:
            open_dataset: Opens the dataset, on first use.
            media: How its media are designated for the inference.
            progress: The running chunk's progress; none when planning.
            job_id: The job it reads for.
            history: How the engine answers which requests an earlier job processed on a dataset, for a
                running chunk (JOB-165). By default none, which refuses to answer (`NO_HISTORY`).
        """
        self._open_dataset = open_dataset
        self._dataset: DatasetReadSource | None = None
        self.media = media
        self.progress = progress if progress is not None else ChunkProgress(0)
        self.job_id = job_id
        self._history = history

    @property
    def dataset(self) -> DatasetReadSource:
        """The target dataset, opened on demand."""
        if self._dataset is None:
            self._dataset = self._open_dataset()
        return self._dataset

    def has_table(self, table_name: str) -> bool:
        """Whether the dataset has a table: it declares the table, and holds its files.

        For planning, which refuses a dataset that lacks a table the job writes into (JOB-162): no job makes one.
        """
        if table_name not in self.dataset.info.tables:
            return False
        try:
            self.dataset.open_latest_table(table_name)
        except TableMissingError:
            return False
        return True

    @property
    def dataset_key(self) -> DatasetKey | None:
        """The dataset as the history of the runs names it (`history.DatasetKey`); None while it was never opened.

        A job's run records the dataset as its planning read it, and no date when the planning never opened it.
        """
        return None if self._dataset is None else DatasetKey.of(self._dataset)

    def count(self, table_name: str, where: str | None = None) -> int:
        """How many rows a table contains, without materialising it."""
        return self.dataset.count_rows_where(table_name, where)

    def ids(self, table_name: str, where: str | None = None) -> Iterator[str]:
        """Enumerate a table's identifiers, by pages.

        By pages, because a job may target hundreds of thousands of items and planning must
        stay tractable in memory.
        """
        total = self.count(table_name, where)
        for offset in range(0, total, PAGE_SIZE):
            rows = self.dataset.get_data(table_name, limit=PAGE_SIZE, skip=offset, where=where)
            for row in rows:
                yield row.id

    def media_tables(self, media_type: str) -> list[str]:
        """The dataset's tables that hold media of this type, in a stable order.

        Pixano stores every view of a type in one canonical table — nuScenes' six cameras are
        all rows of `images`, told apart by their logical name — so this is usually one table.
        """
        return sorted(name for name, schema in self.dataset.info.tables.items() if media_type_of(schema) == media_type)

    def rows(self, table_name: str, ids: Sequence[str]) -> list[Any]:
        """Read specific rows, by identifier."""
        return self.dataset.get_data(table_name, ids=list(ids))

    def read(self, table_name: str, where: str) -> list[Any]:
        """Rows of a table matching a filter: what a kind reads beside the media it was given.

        For `process`, which runs outside the write lock and has no writer: the boxes already on a
        chunk's views, for instance. Not paged, so the filter must bound what it reads — a chunk's
        views, not a whole table; `ids` enumerates a table by pages.
        """
        return self.dataset.get_data(table_name, where=where)

    def processed(self, request_ids: Iterable[str]) -> set[str]:
        """Those of these requests that an earlier job processed on the dataset (JOB-161).

        For a kind to skip them before it reads a medium or calls the inference. The engine answers from the
        history of the runs (JOB-165): what other jobs recorded on this dataset, by its identifier and creation
        date. What this very job recorded does not count: a chunk that runs again does its work again (JOB-82).
        Unless an identical job ran at the same time and recorded the request before the chunk ran again —
        either job's chunk alike: the chunk skips it then, counts as skipped what it wrote before, and does not
        add what its first attempt did not, such as the boxes of objects whose worker died before them.

        Asking about nothing asks the engine nothing, and opens no dataset.

        Args:
            request_ids: What identifies each request (`JobKind.request_id`).

        Raises:
            RuntimeError: The reader has no history: planning's and the closing step's have none (`NO_HISTORY`).
            ChunkCancelled: The chunk was told to stop meanwhile, or the engine no longer waits for it.
            HistoryLookupError: The history did not answer, on a connection still there: the chunk fails.
            psycopg.Error: The engine lost its connection to the database: for it to handle as any outage around
                the chunk.
        """
        asked = sorted(set(request_ids))
        if not asked:
            return set()
        processed = self._history(DatasetKey.of(self.dataset), asked)
        if processed:
            # What it skips is the kind's to say: a track may start from another annotation of its keyframe.
            logger.info(
                "job %s: an earlier job processed %d of the %d request(s) looked up",
                self.job_id,
                len(processed),
                len(asked),
            )
        return processed

    def image_size(self, table_name: str, view: Any) -> tuple[int, int] | None:
        """An image's width and height, in pixels: as the dataset records them, else from its header.

        A dataset imported by URI records no size, and a kind that places or checks geometry
        against the image cannot work without one. Reading the header opens the file — or the
        bytes of an embedded view — without decoding the pixels.

        Returns:
            (width, height), or None when the dataset records no size and this worker cannot read
            one: the media is out of reach, or is not an image Pillow reads.
        """
        width, height = getattr(view, "width", 0) or 0, getattr(view, "height", 0) or 0
        if width > 0 and height > 0:
            return width, height
        media = self.open_media(table_name, view)
        if media is None:
            return None
        try:
            with media, Image.open(media) as image:
                return image.size
        # An image with more pixels than Pillow's guard allows raises an error that is not an
        # OSError. Uncaught, it would fail a whole chunk for one image the inference could not
        # read either.
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
            return None

    def resolve_media(self, table_name: str, view: Any) -> ResolvedMedia | None:
        """Designate a media for the inference — a path if possible, the bytes otherwise."""
        return self.media.resolve(self.dataset, table_name, view)

    def open_media(self, table_name: str, view: Any) -> BinaryIO | None:
        """The media itself, for what a kind must read rather than send: its file, else its bytes.

        Returns:
            An open binary stream the caller closes, or None if this worker can reach neither.
        """
        path = self.media.local_path(view)
        if path is not None and os.path.isfile(path):
            return open(path, "rb")
        found = self.dataset.get_view_binary(table_name, view.id)
        if found is None or not found[0]:
            return None
        return io.BytesIO(found[0])
