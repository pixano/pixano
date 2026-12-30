# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The segmentation job kind: a mask for each box already on an image, proposed by a model for review.

A segmentation model outlines what a box points at: it takes an image and boxes, and answers one
mask per box. The boxes are the ones already on each image — a detection's or a person's, whatever
their model or status — so this kind runs after them: detection, then segmentation, two jobs
chained by hand until workflows exist. An image without such a box is skipped; nothing is asked
about it.

Each mask names the object of the box that prompted it: the object carries its box and its mask,
and a person who fixes its class fixes both. Masks arrive pending review, beside those the object
holds already: a person's, another model's, or this model's own, from before its box moved. A person
compares what several models propose and chooses, or merges them; a job never does.

A box an earlier job processed with the same model and parameters, at its place, gets no second mask. A box added
or moved since prompts the model, and so does one the earlier job did not process, such as a box of an image it
quarantined, or one whose mask named an object it found deleted, once the box names another.
"""

import logging
import time
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable, Sequence

import httpx
from pixano_inference.client import PixanoInferenceError, SyncPixanoInferenceClient
from pixano_inference.schemas import SegmentationRequest
from pydantic import Field

from pixano.inference.types import TASK_TO_CAPABILITY, InferenceTask
from pixano.schemas.table_names import canonical_table_name_for_slot
from pixano.utils.python import to_sql_list

from ..reader import JobReader, MediaType
from ..writer import ENTITY_TABLE, MODEL_SOURCE, JobWriter, ModelIdentity, batched
from .base import (
    MODEL_TASK_MARKER,
    Chunk,
    JobKind,
    JobParams,
    Outcome,
    QuarantinedItem,
    TransientError,
    media_chunks,
)
from .boxes import drawn
from .inference import (
    REFUSED_BY_THE_SERVER,
    WITNESS_IMAGE_SIDE,
    InferenceServer,
    blame_the_server_or_the_media,
    chunk_media,
    classify,
    quarantined_item,
    refusal_detail,
)
from .masks import is_empty, is_readable, pixel_prompt


log = logging.getLogger("pixano-worker")

# The task of the model this kind calls, in Pixano's vocabulary — the one the form sends to the
# application to list the served models — and in pixano-inference's, which the worker asks the
# server about: `image_mask_generation` there, `segmentation` here.
SEGMENTATION_TASK = InferenceTask.MASK_GENERATION
SEGMENTATION_CAPABILITY = TASK_TO_CAPABILITY[SEGMENTATION_TASK]

# The canonical tables this kind reads and writes.
MASK_TABLE = canonical_table_name_for_slot("mask")
BBOX_TABLE = canonical_table_name_for_slot("bbox")

# One mask per box. Asked for several, SAM 2 answers three per box, and refuses any other count.
MASKS_PER_PROMPT = 1

# The box sent with the witness image (`blame_the_server_or_the_media`): the segmentation endpoint
# answers a prompt, and this one covers the whole witness. The helper also resends a refused image
# as bytes with the same call; the box is inside any image the server accepts, and the call only
# asks whether the server reads the image, not what is in it.
WITNESS_PROMPT = [0, 0, WITNESS_IMAGE_SIDE, WITNESS_IMAGE_SIDE]

# The image encoder dominates a call, whatever the number of boxes. Measured per image: 1.6 to 2.0 s
# natively on an M1 Pro with one thread (2026-10-07), 7 to 7.8 s through the compose's inference
# server with the two CPUs each SAM model is given there (2026-10-09). Eight images make a chunk
# of 15 to 65 s: each call stays under the server's 60 s limit, and a chunk is short enough to
# resume from.
DEFAULT_CHUNK_SIZE = 8
MAX_CHUNK_SIZE = 256
DEFAULT_MAX_RETRIES = 3
MAX_RETRIES = 10
# The server gives a segmentation call 60 s, its queue included, then answers 504 — transient, the
# chunk is replayed. Twice that here, so that the server's answer always arrives before the client
# gives up on it.
DEFAULT_REQUEST_TIMEOUT_S = 120.0

# Why an image goes to quarantine, as its record in the queue says it.
IMAGE_SIZE_UNKNOWN = "image size unknown"
WRONG_MASK_COUNT = "the inference answered another number of masks than boxes"
MASK_SIZE_DIFFERS = "mask size differs from the image"
UNREADABLE_MASK = "the inference answered an unreadable mask"

# Why a job is refused at planning.
NO_BOX_TO_SEGMENT = "this dataset has no box to segment: run a detection or draw boxes first"


class SegmentationParams(JobParams):
    """Parameters of the segmentation job.

    Attributes:
        model: The model name as the inference declares it.
        media: The media types to run the model on. Only images can be sent today; another type
            refuses the whole job.
        chunk_size: Images per chunk — as many calls to the inference, one per image.
        max_retries: Short retries of a call that failed transiently, done by the inference
            client before handing back. Beyond that, the chunk is handed back to the queue.
        request_timeout_s: Beyond this, a call is considered lost.
    """

    # No default: the model is whichever the inference serves for segmentation, which the form
    # offers; a name written here would be a guess about a deployment.
    model: str = Field(min_length=1, json_schema_extra={MODEL_TASK_MARKER: SEGMENTATION_TASK.value})
    # A plain default rather than a factory, so that pydantic publishes it and the form starts
    # from it. Pydantic copies a mutable default, so no instance shares the list.
    media: list[MediaType] = Field(default=["image"], min_length=1)
    chunk_size: int = Field(default=DEFAULT_CHUNK_SIZE, ge=1, le=MAX_CHUNK_SIZE)
    max_retries: int = Field(default=DEFAULT_MAX_RETRIES, ge=0, le=MAX_RETRIES)
    request_timeout_s: float = Field(default=DEFAULT_REQUEST_TIMEOUT_S, gt=0)


@dataclass(frozen=True)
class _Refusal:
    """Why the inference's answer for an image cannot be written, with what tells it."""

    reason: str
    detail: dict[str, Any]


class SegmentationKind(JobKind[SegmentationParams]):
    """Proposes a mask for each box on an image, on the box's object, for a person to review."""

    name = "segmentation"
    params_model = SegmentationParams
    # The inference's segmentation endpoint takes an image.
    supported_media = frozenset({"image"})
    # A mask is the output of a model, and arrives pending review.
    source_type = MODEL_SOURCE

    #: How the engine runs the job, not what it computes: absent from the provenance.
    params_not_in_provenance = JobKind.params_not_in_provenance | {"request_timeout_s", "max_retries"}

    def __init__(self, inference_url: str = "", api_key: str = "") -> None:
        """Bind this kind to the inference server the worker knows."""
        self.server = InferenceServer(inference_url, api_key)

    def model_identity(self, params: SegmentationParams) -> ModelIdentity:
        """The model's name, and the checkpoint the server loaded under it."""
        return self.server.model_identity(params.model)

    def plan(self, reader: JobReader, params: SegmentationParams) -> Iterable[Chunk]:
        """Split the chosen images into batches, after checking the job can run at all.

        A dataset without a masks table is refused, the table named, and so is a dataset where no box
        could prompt a mask.

        Raises:
            ValueError: A chosen media type cannot be processed, the dataset has no table of
                boxes, objects or masks, no box to segment, or the inference serves no such model.
        """
        self.refuse_unsupported_media(params.media)
        for table in (BBOX_TABLE, ENTITY_TABLE):
            if not reader.has_table(table):
                raise ValueError(f"this dataset has no '{table}' table to take the boxes to segment from")
        if not reader.has_table(MASK_TABLE):
            raise ValueError(f"this dataset has no '{MASK_TABLE}' table to write masks into")
        if not reader.count(BBOX_TABLE, "entity_id != ''"):
            raise ValueError(NO_BOX_TO_SEGMENT)
        self.server.require_served(params.model, SEGMENTATION_CAPABILITY)
        yield from media_chunks(reader, params.media, params.chunk_size)

    def process(self, reader: JobReader, payload: dict[str, Any], params: SegmentationParams) -> dict[str, Any]:
        """Segment the boxes of each image of a batch, and return the masks, with the fate of each image.

        One call per image, with all its boxes but those an earlier job processed: the model encodes
        the image once and answers each box from that. An image without a box left to segment is
        **skipped**, with no call. One that cannot be found, whose size cannot be known — its boxes could
        not be placed in pixels — or that the inference refuses goes to **quarantine**, its record in the
        detail; so does one whose answer does not fit it: not one mask per box, or masks of another size
        than the image. Otherwise it is **produced**, even when every mask came back empty.

        Raises:
            TransientError: The inference does not answer, or refuses every image through no
                fault of theirs.
        """
        table: str = payload["table"]
        started = time.perf_counter()
        left = self._left_to_ask(reader, payload["view_ids"], params)
        found = chunk_media(reader, table, list(left))
        quarantined = found.quarantined
        skipped = len(payload["view_ids"]) - len(left)
        calls: list[tuple[Any, str, tuple[int, int], list[tuple[Any, list[int]]]]] = []
        for view, reference in found.media:
            boxes = [box for box in left[view.id].values() if box is not None]
            if not boxes:
                skipped += 1
                continue
            size = reader.image_size(table, view)
            if size is None:
                quarantined.append(quarantined_item(view.id, IMAGE_SIZE_UNKNOWN, view.record_id))
                continue
            prompts = [(box, corners) for box in boxes if (corners := pixel_prompt(box, *size)) is not None]
            if not prompts:
                skipped += 1
                continue
            calls.append((view, reference, size, prompts))
        read_s = time.perf_counter() - started

        media: list[dict[str, Any]] = []
        refused: list[tuple[Any, dict[str, Any]]] = []
        answered = False
        # Closed with the chunk: a client holds a connection pool, and a worker runs thousands
        # of chunks.
        with self.server.client(max_retries=params.max_retries) as client:
            started = time.perf_counter()
            for view, reference, (width, height), prompts in calls:
                try:
                    output = self._segment(client, reference, [corners for _, corners in prompts], params)
                except (httpx.TransportError, PixanoInferenceError) as error:
                    failure = classify(error)
                    if failure == "transient":
                        raise TransientError(
                            f"the inference does not answer or asks to come back later: {error}"
                        ) from error
                    if failure == "request":
                        raise
                    refused.append((view, refusal_detail(error)))  # type: ignore[arg-type]
                    continue
                answered = True
                masks = _one_mask_per_prompt(output, len(prompts), [height, width])
                if isinstance(masks, _Refusal):
                    quarantined.append(quarantined_item(view.id, masks.reason, view.record_id, **masks.detail))
                    continue
                media.append(
                    {
                        "view_id": view.id,
                        "record_id": view.record_id,
                        # What its masks answer, by the box each asked about: listed once they are written.
                        "requests": {request_id: box.id for request_id, box in left[view.id].items()},
                        # Each under the box that prompted it. An empty mask outlines nothing: there is
                        # nothing to review, so nothing to write.
                        "masks": {
                            box.id: {"entity_id": box.entity_id, "size": list(mask.size), "counts": _text(mask.counts)}
                            for (box, _), mask in zip(prompts, masks, strict=True)
                            if not is_empty(mask)
                        },
                    }
                )
            inference_s = time.perf_counter() - started

            # Every image the server was asked about was refused, and it answered none: the
            # witness tells an outage from a chunk of bad images (JOB-45). Those an earlier job
            # processed were not asked about, and say nothing of the server now.
            if refused and not answered:
                blame_the_server_or_the_media(
                    lambda reference: self._segment(client, reference, [WITNESS_PROMPT], params),
                    reader,
                    table,
                    [view.id for view, _ in refused],
                    found.by_path,
                )
        quarantined.extend(
            quarantined_item(view.id, REFUSED_BY_THE_SERVER, view.record_id, **detail) for view, detail in refused
        )
        unanswered = {item["item_id"] for item in quarantined}
        settled = [view for view, _ in found.media if view.id not in unanswered]
        return {
            "media": media,
            "skipped": skipped,
            "quarantined": quarantined,
            # Each box answered, by what was asked about it: its record, and the image it was asked about.
            "processed": {request_id: (view.record_id, view.id) for view in settled for request_id in left[view.id]},
            "phases_s": {"read": read_s, "inference": inference_s},
        }

    def outcome(self, result: dict[str, Any], payload: dict[str, Any], task_count: int) -> Outcome:
        """What `process` observed for each image."""
        return Outcome(
            produced=len(result["media"]),
            skipped=result["skipped"],
            quarantined=[QuarantinedItem.model_validate(item) for item in result["quarantined"]],
        )

    def write(
        self, writer: JobWriter, result: dict[str, Any], payload: dict[str, Any], params: SegmentationParams
    ) -> None:
        """Write each image's masks on the objects of their boxes, beside the masks the dataset holds."""
        started = time.perf_counter()
        table = MASK_TABLE
        schema = writer.table_schema(table)
        provenance = writer.provenance()
        written = done = 0
        # The object each mask names, by the request of its box. A box whose mask names an object deleted before the
        # mask was written is not listed, nor one deleted after it, before the write ends, when the listing gets the
        # dataset's lock (`JobWriter.record_processed`): given another object, it is asked about again. A box whose
        # mask came back empty has no row, and is listed whatever became of its object: the model answered it.
        entities: dict[str, str] = {}
        try:
            for medium in result["media"]:
                rows = [
                    schema(id="", record_id=medium["record_id"], view_id=medium["view_id"], **mask, **provenance)
                    for mask in medium["masks"].values()
                ]
                # Ranked by box: when the chunk runs again, a person may have drawn, moved or deleted some.
                written += len(writer.add(table, medium["view_id"], rows, ranks=list(medium["masks"])))
                # Read from the rows once `add` returned: a mask an earlier attempt of the chunk wrote names the object
                # its box named then, maybe not the one it names now, and a person may have deleted that object since.
                named = {box_id: row.entity_id for box_id, row in zip(medium["masks"], rows, strict=True)}
                entities.update(
                    {request_id: named[box_id] for request_id, box_id in medium["requests"].items() if box_id in named}
                )
                done += 1
        finally:
            # Also when a later image fails the write: submitted again, the job asks nothing it wrote twice. A person's
            # save that refused the write does not refuse the listing: what was written is listed, and the failure
            # stands.
            pending = {request_id for medium in result["media"][done:] for request_id in medium["requests"]}
            listed = {key: record for key, record in result["processed"].items() if key not in pending}
            writer.record_processed(listed, entities)
        phases = result.get("phases_s", {})
        log.info(
            "job %s: phases read %.3f s, inference %.3f s, write %.3f s (%d mask(s))",
            writer.job_id,
            phases.get("read", 0.0),
            phases.get("inference", 0.0),
            time.perf_counter() - started,
            written,
        )

    def _left_to_ask(
        self, reader: JobReader, view_ids: Sequence[str], params: SegmentationParams
    ) -> dict[str, dict[str, Any]]:
        """The boxes of each image that no earlier job processed at their place, by what identifies the request.

        An image without a box is a request too, which asks nothing: None stands for its box. An image left with
        no request is not returned.
        """
        boxes = _prompting_boxes(reader, view_ids)
        asked = {
            view_id: {self.request_id(params, view_id, [box.id, *drawn(box)]): box for box in boxes[view_id]}
            or {self.request_id(params, view_id): None}
            for view_id in view_ids
        }
        processed = reader.processed(request_id for requests in asked.values() for request_id in requests)
        left = {
            view_id: {request_id: box for request_id, box in requests.items() if request_id not in processed}
            for view_id, requests in asked.items()
        }
        return {view_id: requests for view_id, requests in left.items() if requests}

    @staticmethod
    def _segment(
        client: SyncPixanoInferenceClient, reference: str, prompts: list[list[int]], params: SegmentationParams
    ) -> Any:
        """One segmentation call, on one image, with all its boxes.

        One mask per box, said explicitly: the client asks for three by default. The predictor is
        reset, so the image is encoded anew: the server keeps one per replica, and another call —
        another chunk, a person's interactive segmentation — may have set another image since.
        """
        request = SegmentationRequest(
            model=params.model,
            image=reference,
            boxes=prompts,
            multimask_output=False,
            num_multimask_outputs=MASKS_PER_PROMPT,
            reset_predictor=True,
        )
        return client.segmentation(request, timeout=params.request_timeout_s).data


def _one_mask_per_prompt(output: Any, prompts: int, grid: list[int]) -> list[Any] | _Refusal:
    """The answer's mask for each box, in order, or why the answer does not fit the image.

    SAM 2 answers one mask per box even when asked about none, so the count is what tells an
    answer to the question from another. The size is checked here and not trusted to the
    schema, whose check lets any size through, and a mask on another grid would be drawn out of
    place. Uncompressed runs are not what Pixano stores: refused, like a string that does not
    fill its grid.
    """
    per_prompt = [len(per_box) for per_box in output.masks]
    if per_prompt != [MASKS_PER_PROMPT] * prompts:
        return _Refusal(WRONG_MASK_COUNT, {"boxes": prompts, "masks": per_prompt})
    masks = [per_box[0] for per_box in output.masks]
    for mask in masks:
        if list(mask.size) != grid:
            return _Refusal(MASK_SIZE_DIFFERS, {"image": grid, "mask": list(mask.size)})
        if not is_readable(mask):
            return _Refusal(UNREADABLE_MASK, {"size": list(mask.size)})
    return masks


def _text(counts: bytes | str) -> str:
    """A mask's compressed runs as text, which the dataset's schema reads back as bytes."""
    return counts.decode() if isinstance(counts, (bytes, bytearray)) else str(counts)


def _prompting_boxes(reader: JobReader, view_ids: Sequence[str]) -> defaultdict[str, list[Any]]:
    """The boxes that prompt a mask on each view.

    A box prompts when it names an object that exists, whoever made it: a person's, or a model's,
    pending or accepted. Sorted by identifier, so that a chunk run again on the same boxes asks the model
    the same question.
    """
    by_view: defaultdict[str, list[Any]] = defaultdict(list)
    if not view_ids:
        return by_view
    boxes = [box for box in reader.read(BBOX_TABLE, f"view_id IN {to_sql_list(list(view_ids))}") if box.entity_id]
    existing = {
        entity.id
        for batch in batched({box.entity_id for box in boxes})
        for entity in reader.read(ENTITY_TABLE, f"id IN {to_sql_list(batch)}")
    }
    for box in sorted(boxes, key=lambda box: box.id):
        if box.entity_id in existing:
            by_view[box.view_id].append(box)
    return by_view
