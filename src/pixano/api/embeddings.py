# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Record-embedding computation job.

Computes one CLIP-style vector per record from its image view by calling the connected
pixano-inference provider, writes the vectors to the model's own embeddings space — beside the
other models', each in a table of its own —, and builds the vector index. Runs in a background
thread tracked in the shared `JobStore`, so progress is polled through the existing
``/io/jobs/{id}`` endpoint. Idempotent: records the model embedded already are skipped
(resume-safe).

Each image goes with the pixel values of its view and the view's default display range (INF-37): one
call holds images of several views. A record whose image the app holds, and whose file holds another
type than its view declares, is left out, and the end of the job counts it: the server refuses such an
image with the pixel values of its view (INF-41), and the whole call with it.
"""

import logging
import os
import threading
import time
import traceback
from collections import Counter
from typing import Any, Callable, TypeVar

from pixano_inference.client import SyncPixanoInferenceClient
from pixano_inference.schemas import EmbeddingRequest

from pixano.datasets.dataset import Dataset
from pixano.datasets.io.jobs import JobSink, JobStore
from pixano.datasets.io.progress import ProgressEvent
from pixano.datasets.pixel_values import PixelValueSpec
from pixano.datasets.utils.errors import DatasetBusyError, DatasetReplacedError
from pixano.datasets.value_images import ImageFileError, read_header
from pixano.inference.media import bytes_to_data_uri
from pixano.inference.provider import InferenceProvider
from pixano.inference.wire_values import aligned_pixel_values, aligned_ranges


logger = logging.getLogger(__name__)

_IMAGE_TABLE = "images"
_EMBED_BATCH = 16
# The healths of a model's space a computation goes on from without force: absent, or vectors to add to.
_COMPUTABLE = ("absent", "ready", "partial")
# How many times, and how far apart, a write is tried again while someone else writes the dataset — a
# person's save, a change of the default model, a worker's chunk.
_BUSY_ATTEMPTS = 10
_BUSY_WAIT_S = 0.5

_Written = TypeVar("_Written")

# A kind of record left out: the type that the file of its image holds, its view, and the type that the
# view declares.
_LeftOut = tuple[str, str, str]


def _resolve_image(dataset: Dataset, image: Any) -> tuple[str, bytes | None] | None:
    """Resolve an image row to a value the embedding endpoint accepts (data-URI or URL), with its bytes.

    ``raw_bytes`` is a blob column excluded from `get_data`'s default projection, so embedded
    images are fetched via `get_view_binary`; datalake images pass their URI through.

    Returns:
        The value, and the bytes of an embedded image, the file that the dataset holds (INF-36), None for
        those of an image at a URI, which the app does not fetch; None for a row that holds neither.
    """
    uri = getattr(image, "uri", None)
    if uri:
        return uri, None
    result = dataset.get_view_binary(_IMAGE_TABLE, image.id)
    if result is not None:
        blob, _ = result
        if blob:
            return bytes_to_data_uri(blob), blob
    return None


def _another_type_held(blob: bytes | None, pixel_values: PixelValueSpec | None) -> str | None:
    """The type that a value image holds, when it is another than the one that its view declares (DATA-64).

    Only the header of a file that the app holds is read. A file whose header does not read goes as it
    is, and the server says what it makes of it (INF-7).

    Args:
        blob: The bytes of the image, None for an image at a URI.
        pixel_values: The pixel values that its view declares, None when it declares none.

    Returns:
        numpy's name of the type that the file holds; None for a file of the declared type, an ordinary
        image, a view that declares no pixel values, a file that the app does not hold, and one whose
        header does not read.
    """
    if blob is None or pixel_values is None:
        return None
    try:
        header = read_header(blob)
    except ImageFileError:
        return None
    held = header.dtype_name
    if held and header.is_value_image(pixel_values.dtype) and held != pixel_values.dtype:
        return held
    return None


def _left_out_message(left_out: Counter[_LeftOut]) -> str:
    """Say how many records the computation left out, and why: the file of their image holds another type.

    Returns:
        The message, naming each type held, its view and the type that the view declares; "" when none
        was left out.
    """
    total = sum(left_out.values())
    if total == 0:
        return ""
    if total == 1:
        ((held, view, declared),) = left_out
        return f"1 record left out: its image holds {held} numbers where its view '{view}' declares {declared}."
    kinds = "; ".join(
        f"{held} where '{view}' declares {declared} ({count} record{'' if count == 1 else 's'})"
        for (held, view, declared), count in sorted(left_out.items())
    )
    return f"{total} records left out: their images hold other numbers than their views declare, {kinds}."


def _embed_images(
    client: SyncPixanoInferenceClient,
    model: str,
    images: list[str],
    pixel_values: list[PixelValueSpec | None],
) -> list[list[float]]:
    """Embed a batch of images via the SYNCHRONOUS client.

    Each image goes with the pixel values of its own view and the view's default display range, its
    effective range: nobody chooses one for a computation (INF-37, DATA-63). The call carries neither
    when no image of the batch declares pixel values, as a call of ordinary images did before. Every
    number of them goes exactly (DATA-66).

    The compute job runs in its own thread, so it must NOT reuse the connected provider's async
    httpx client (bound to the server's event loop); a fresh sync client avoids the cross-loop hang.

    Args:
        client: The client of the server.
        model: The model to embed with.
        images: The images, as the endpoint accepts them.
        pixel_values: The pixel values of the view of each image, None for a view that declares none.

    Returns:
        One vector per image, in order.
    """
    request = EmbeddingRequest(
        model=model,
        image=images,
        pixel_values=aligned_pixel_values(pixel_values),
        range=aligned_ranges(None, pixel_values),
    )
    response = client.embedding(request)
    return response.data.embeddings.to_numpy().tolist()


def _checkpoint_of(client: SyncPixanoInferenceClient, model: str) -> str:
    """The checkpoint the server serves the model with now; empty when it tells none.

    A model is its name and its checkpoint: untold, the space of that name is the model's if it is the
    only one (`Dataset.ensure_record_embedding_space`). Asked right after each call, as the worker does:
    the server does not say which weights answered.

    Raises:
        Exception: The server cannot be asked; a computation by name only could write another
            checkpoint's space.
    """
    return next((info.model_path or "" for info in client.list_models() if info.name == model), "")


def _past_busy(write: Callable[[], _Written]) -> _Written:
    """Make a write of the dataset, tried again while someone else writes it — each such write is short.

    Raises:
        DatasetBusyError: The dataset stayed busy past every attempt.
    """
    for attempt in range(_BUSY_ATTEMPTS):
        try:
            return write()
        except DatasetReplacedError:
            raise  # waiting changes nothing
        except DatasetBusyError:
            if attempt == _BUSY_ATTEMPTS - 1:
                raise
            time.sleep(_BUSY_WAIT_S)
    raise AssertionError("unreachable: the last attempt returns or raises")


def _embedded_records(dataset: Dataset, space: dict[str, Any] | None) -> set[str]:
    """The records a space holds a vector of: what a resumed computation skips."""
    if space is None:
        return set()
    return {row.record_id for row in dataset.get_data(space["table"], limit=None) or []}


def _run_embedding_job(
    store: JobStore,
    job_id: str,
    dataset: Dataset,
    url: str,
    api_key: str | None,
    model: str,
    batch_size: int,
    force: bool,
) -> None:
    client = SyncPixanoInferenceClient(url, api_key=api_key)
    store.update_job(job_id, status="running", pid=os.getpid(), heartbeat=True)
    sink = JobSink(store, job_id)
    try:
        checkpoint = _checkpoint_of(client, model)
        space = dataset.matching_record_embedding_space(model, checkpoint)
        if space is not None and not force:
            health = dataset.record_embedding_health(space["id"])
            if health["status"] not in _COMPUTABLE:
                raise ValueError(
                    f"The embeddings of model '{model}' are broken ({health['detail']}): compute them with force."
                )
        record_ids: list[str] = dataset.get_all_ids("records")
        # Forced, the model's space is emptied with the first vectors, at their dimension: a space that
        # records another one is repaired, keeping its id, its place and the default.
        already = set() if force else _embedded_records(dataset, space)
        emptied = not force
        pending = [rid for rid in record_ids if rid not in already]
        total = len(record_ids)
        done = len(already)
        left_out: Counter[_LeftOut] = Counter()
        sink.emit(ProgressEvent(phase="embed", done=done, total=total, unit="records"))

        for start in range(0, len(pending), batch_size):
            if store.cancel_requested(job_id):
                store.update_job(job_id, status="cancelled")
                return
            batch_ids = pending[start : start + batch_size]
            images = dataset.get_data(_IMAGE_TABLE, record_ids=batch_ids) or []
            by_record: dict[str, Any] = {}
            for image in images:
                by_record.setdefault(image.record_id, image)

            refs: list[str] = []
            refs_pixel_values: list[PixelValueSpec | None] = []
            ordered_ids: list[str] = []
            left_out_here: list[str] = []
            for rid in batch_ids:
                image = by_record.get(rid)
                resolved = _resolve_image(dataset, image) if image is not None else None
                if resolved is None:
                    continue
                ref, blob = resolved
                view = getattr(image, "logical_name", "") or ""
                pixel_values = dataset.info.pixel_values.get(view)
                held = _another_type_held(blob, pixel_values)
                if held is not None and pixel_values is not None:
                    # The server refuses the image with the pixel values of its view (INF-41), and the whole
                    # call with it: its record gets no vector, as a record without an image.
                    left_out[(held, view, pixel_values.dtype)] += 1
                    left_out_here.append(rid)
                    continue
                refs.append(ref)
                refs_pixel_values.append(pixel_values)
                ordered_ids.append(rid)
            if left_out_here:
                logger.warning(
                    "Embedding job %s leaves out the records %s: the file of their image holds another type than "
                    "their view declares.",
                    job_id,
                    ", ".join(left_out_here),
                )

            if refs:
                vectors = _embed_images(client, model, refs, refs_pixel_values)
                answered = _checkpoint_of(client, model)
                dim = len(vectors[0])
                if not emptied:
                    _past_busy(lambda: dataset.empty_model_record_embeddings(model, answered, dim=dim))
                    emptied = True
                # One vector per record, its first image's: that image names the row, so a vector
                # computed again replaces the one before.
                rows = [
                    {"id": by_record[rid].id, "record_id": rid, "view_id": by_record[rid].id, "vector": vector}
                    for rid, vector in zip(ordered_ids, vectors, strict=True)
                ]
                space = _past_busy(lambda: dataset.upsert_record_embeddings(model, answered, rows))
            done += len(batch_ids)
            sink.emit(ProgressEvent(phase="embed", done=done, total=total, unit="records"))

        if space is not None:
            sink.emit(ProgressEvent(phase="finalize", done=total, total=total, message="Building index"))
            indexed = space["id"]
            _past_busy(lambda: dataset.build_record_embedding_index(indexed))

        # Drop the API's cached Dataset so the newly written embeddings are picked up —
        # before marking the job done, so a client that polls "done" then queries sees embeddings.
        Dataset.invalidate_caches(dataset.info.id)
        store.update_job(
            job_id,
            status="done",
            progress=ProgressEvent(
                phase="embed", done=total, total=total, message=_left_out_message(left_out), final=True
            ).model_dump(),
        )
    except Exception as exc:  # noqa: BLE001 - surface as job error
        logger.exception("Embedding job %s failed", job_id)
        store.update_job(
            job_id,
            status="error",
            error={"type": type(exc).__name__, "message": str(exc), "trace": traceback.format_exc()},
        )
    finally:
        # Failed or cancelled too: a space emptied in place changed nothing the cache's stamp sees.
        Dataset.invalidate_caches(dataset.info.id)
        sink.close()
        client.close()


def submit_embedding_job(
    store: JobStore,
    dataset: Dataset,
    provider: InferenceProvider,
    model: str,
    batch_size: int = _EMBED_BATCH,
    force: bool = False,
) -> str:
    """Create an embedding job and start it in a background daemon thread.

    The connected provider supplies the server URL/key; the job then talks to it through a fresh
    synchronous client on its own thread. ``force`` empties the model's space first, to compute
    it again from nothing or to repair it.

    Returns:
        The job id (poll via ``GET /io/jobs/{id}``).
    """
    url = getattr(provider, "url", None)
    if not url:
        raise ValueError("The connected provider does not expose a server URL for embedding.")
    api_key = getattr(provider, "_api_key", None)
    job = store.create_job(kind="embed", dataset=dataset.id, spec={"model": model, "force": force})
    thread = threading.Thread(
        target=_run_embedding_job,
        args=(store, job.id, dataset.open_again(), url, api_key, model, batch_size, force),
        daemon=True,
    )
    thread.start()
    return job.id
