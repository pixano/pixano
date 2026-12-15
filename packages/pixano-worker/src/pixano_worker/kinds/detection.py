# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The detection job kind: boxes and the objects they name, proposed by a model for review.

Each medium is sent on its own — the inference's detection endpoint takes one image per call —
and every box comes back as a pre-annotation: a row in the boxes table, pending review, and the
object it names in the entities table, its class in the field the interface reads a class from.

Every box the model finds is written, beside those the image holds already: a person's, another
model's, or this model's own from a job with other parameters. A person compares what several models
propose and chooses, or merges them; a job never does. An image an earlier job processed with the same
model and parameters is skipped.
"""

import logging
import time
from typing import Any, Iterable

import httpx
from PIL import Image, UnidentifiedImageError
from pixano_inference.client import PixanoInferenceError, SyncPixanoInferenceClient
from pixano_inference.schemas import DetectionRequest
from pydantic import Field, field_validator

from pixano.inference.types import TASK_TO_CAPABILITY, InferenceTask
from pixano.schemas import DEFAULT_LABEL_FIELD, label_field_of

from ..reader import JobReader, MediaType
from ..writer import ENTITY_TABLE, MODEL_SOURCE, JobWriter, ModelIdentity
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
from .boxes import BOX_FORMAT, placed
from .inference import (
    REFUSED_BY_THE_SERVER,
    InferenceServer,
    blame_the_server_or_the_media,
    chunk_media,
    classify,
    quarantined_item,
    refusal_detail,
)


log = logging.getLogger("pixano-worker")

# The task of the model this kind calls, in Pixano's vocabulary — the one the form sends to the
# application to list the served models — and the same task in pixano-inference's, which the
# worker asks the server about. The two differ for some tasks (segmentation), hence one source.
DETECTION_TASK = InferenceTask.DETECTION
DETECTION_CAPABILITY = TASK_TO_CAPABILITY[DETECTION_TASK]

# The canonical table of a dataset's bounding boxes.
BBOX_TABLE = "bboxes"

# Why an image goes to quarantine before any call: its boxes could not be placed.
IMAGE_SIZE_UNKNOWN = "image size unknown"


class DetectionParams(JobParams):
    """Parameters of the detection job.

    Attributes:
        model: The model name as the inference declares it.
        media: The media types to run the model on. Only images can be sent today; another type
            refuses the whole job.
        classes: The classes to look for. An open-vocabulary model is asked for them; any model
            keeps only those — a closed-vocabulary one ignores the request and answers with
            every class it knows. Empty, the model finds the classes it was trained on.
        box_threshold: The score below which the model keeps no box.
        chunk_size: Media per chunk — as many calls to the inference, one per medium.
        max_retries: Short retries of a call that failed transiently, done by the inference
            client before handing back. Beyond that, the chunk is handed back to the queue.
        request_timeout_s: Beyond this, a call is considered lost. Generous: a model on CPU
            takes time.
    """

    # No default: the model is whichever the inference serves for detection, which the form
    # offers; a name written here would be a guess about a deployment.
    model: str = Field(min_length=1, json_schema_extra={MODEL_TASK_MARKER: DETECTION_TASK.value})
    # A plain default rather than a factory, so that pydantic publishes it and the form starts
    # from it. Pydantic copies a mutable default, so no instance shares the list.
    media: list[MediaType] = Field(default=["image"], min_length=1)
    classes: list[str] = []
    box_threshold: float = Field(default=0.5, ge=0, le=1)
    chunk_size: int = Field(default=8, ge=1, le=256)
    max_retries: int = Field(default=3, ge=0, le=10)
    request_timeout_s: float = Field(default=300.0, gt=0)

    @field_validator("classes")
    @classmethod
    def _in_one_order(cls, classes: list[str]) -> list[str]:
        """The same classes given in another order ask the model the same thing (JOB-161)."""
        return sorted(set(classes))


class DetectionKind(JobKind[DetectionParams]):
    """Proposes boxes, and the objects they name, for a person to review."""

    name = "detection"
    params_model = DetectionParams
    # The inference's detection endpoint takes an image.
    supported_media = frozenset({"image"})
    # A detected box is the output of a model, and arrives pending review.
    source_type = MODEL_SOURCE

    #: How the engine runs the job, not what it computes: absent from the provenance.
    params_not_in_provenance = JobKind.params_not_in_provenance | {"request_timeout_s", "max_retries"}

    def __init__(self, inference_url: str = "", api_key: str = "") -> None:
        """Bind this kind to the inference server the worker knows."""
        self.server = InferenceServer(inference_url, api_key)

    def model_identity(self, params: DetectionParams) -> ModelIdentity:
        """The model's name, and the checkpoint the server loaded under it."""
        return self.server.model_identity(params.model)

    def prepare(self, writer: JobWriter, params: DetectionParams) -> None:
        """Give the entities a field for their class, when they have none."""
        writer.ensure_label_field()

    def plan(self, reader: JobReader, params: DetectionParams) -> Iterable[Chunk]:
        """Split the chosen media into batches, after checking the job can run at all.

        Raises:
            ValueError: A chosen media type cannot be processed, the dataset has no table to
                hold boxes or objects nor a field to hold a class, or the inference serves no
                such model.
        """
        self.refuse_unsupported_media(params.media)
        for table in (BBOX_TABLE, ENTITY_TABLE):
            if not reader.has_table(table):
                raise ValueError(f"this dataset has no '{table}' table to write detections into")
        entity = reader.dataset.info.tables[ENTITY_TABLE]
        if label_field_of(entity) is None and DEFAULT_LABEL_FIELD in getattr(entity, "model_fields", {}):
            # The field a class would be added as exists with another type: every write would
            # fail on it, chunk after chunk. Said once, here.
            raise ValueError(
                f"this dataset's entities have a '{DEFAULT_LABEL_FIELD}' field that is not text, and no text field "
                "to hold the class of a detected object"
            )
        self.server.require_served(params.model, DETECTION_CAPABILITY)
        yield from media_chunks(reader, params.media, params.chunk_size)

    def process(self, reader: JobReader, payload: dict[str, Any], params: DetectionParams) -> dict[str, Any]:
        """Detect on each medium of a batch, and return its boxes, with the fate of each medium.

        A medium an earlier job processed with the same model and parameters is **skipped**, before it
        is read. One that cannot be found, whose size cannot be known — its boxes could not be placed —
        or that the inference refuses goes to **quarantine**, its record in the detail. Otherwise it is
        **produced**, even with no box: a medium where the model sees nothing is an answer.

        The size comes from the view, and from the image itself when the view has none: a
        dataset imported by URI records no size, and quarantining all of it would make it
        impossible to pre-annotate.

        Raises:
            TransientError: The inference does not answer, or refuses every medium through no
                fault of theirs.
        """
        table: str = payload["table"]
        started = time.perf_counter()
        requests = {view_id: self.request_id(params, view_id) for view_id in payload["view_ids"]}
        processed = reader.processed(requests.values())
        left = [view_id for view_id in payload["view_ids"] if requests[view_id] not in processed]
        found = chunk_media(reader, table, left)
        quarantined = found.quarantined
        candidates: list[tuple[Any, str, tuple[int, int]]] = []
        for view, reference in found.media:
            size = _recorded_size(view) or _measured_size(reader, table, view)
            if size is None:
                quarantined.append(quarantined_item(view.id, IMAGE_SIZE_UNKNOWN, view.record_id))
                continue
            candidates.append((view, reference, size))
        read_s = time.perf_counter() - started

        media: list[dict[str, Any]] = []
        refused: list[tuple[Any, dict[str, Any]]] = []
        # Closed with the chunk: a client holds a connection pool, and a worker runs thousands
        # of chunks.
        with self.server.client(max_retries=params.max_retries) as client:
            started = time.perf_counter()
            for view, reference, size in candidates:
                try:
                    output = self._detect(client, reference, params)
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
                boxes, scores, classes = placed(output.boxes, output.scores, output.classes, size, params.classes)
                media.append(
                    {
                        "view_id": view.id,
                        "record_id": view.record_id,
                        "boxes": boxes,
                        "scores": scores,
                        "classes": classes,
                    }
                )
            inference_s = time.perf_counter() - started

            # Every medium the server was asked about was refused: the witness tells an outage from a chunk of
            # bad media (JOB-45). Those an earlier job processed were not asked about, and say nothing of the
            # server now: beside them, a mount the inference lost still hands the chunk back.
            if refused and not media:
                blame_the_server_or_the_media(
                    lambda reference: self._detect(client, reference, params),
                    reader,
                    table,
                    [view.id for view, _ in refused],
                    found.by_path,
                )
        quarantined.extend(
            quarantined_item(view.id, REFUSED_BY_THE_SERVER, view.record_id, **detail) for view, detail in refused
        )
        return {
            "media": media,
            "skipped": len(payload["view_ids"]) - len(left),
            "quarantined": quarantined,
            # Each image answered, by what was asked about it: its record, and the image it was asked about.
            "processed": {requests[medium["view_id"]]: (medium["record_id"], medium["view_id"]) for medium in media},
            "phases_s": {"read": read_s, "inference": inference_s},
        }

    def outcome(self, result: dict[str, Any], payload: dict[str, Any], task_count: int) -> Outcome:
        """What `process` observed for each medium."""
        return Outcome(
            produced=len(result["media"]),
            skipped=result["skipped"],
            quarantined=[QuarantinedItem.model_validate(item) for item in result["quarantined"]],
        )

    def write(
        self, writer: JobWriter, result: dict[str, Any], payload: dict[str, Any], params: DetectionParams
    ) -> None:
        """Write each medium's boxes and the objects they name, beside those the dataset holds."""
        started = time.perf_counter()
        # Again here and not only at planning: a worker whose dataset was opened before the
        # field was added still holds the schema without it.
        field = writer.ensure_label_field()
        bbox_schema = writer.table_schema(BBOX_TABLE)
        entity_schema = writer.table_schema(ENTITY_TABLE)
        provenance = writer.provenance()
        written = done = 0
        try:
            for medium in result["media"]:
                # By class, then by place, rather than in the model's order: two close scores may swap when
                # the chunk runs again, and a box would then name the object an earlier attempt left for another.
                found = sorted(zip(medium["classes"], medium["boxes"], medium["scores"], strict=True))
                boxes = [
                    bbox_schema(
                        id="",
                        record_id=medium["record_id"],
                        view_id=medium["view_id"],
                        coords=list(coords),
                        format=BOX_FORMAT,
                        is_normalized=True,
                        confidence=min(max(score, 0.0), 1.0),
                        **provenance,
                    )
                    for _, coords, score in found
                ]
                objects = [
                    entity_schema(id="", record_id=medium["record_id"], **{field: name}) for name, _, _ in found
                ]
                written += len(writer.add(BBOX_TABLE, medium["view_id"], boxes, objects))
                done += 1
        finally:
            # Also when a later image fails the write: submitted again, the job proposes nothing it wrote twice.
            pending = {self.request_id(params, medium["view_id"]) for medium in result["media"][done:]}
            writer.record_processed({key: record for key, record in result["processed"].items() if key not in pending})
        phases = result.get("phases_s", {})
        log.info(
            "job %s: phases read %.3f s, inference %.3f s, write %.3f s (%d box(es))",
            writer.job_id,
            phases.get("read", 0.0),
            phases.get("inference", 0.0),
            time.perf_counter() - started,
            written,
        )

    @staticmethod
    def _detect(client: SyncPixanoInferenceClient, reference: str, params: DetectionParams) -> Any:
        """One detection call, on one image."""
        request = DetectionRequest(
            model=params.model,
            image=reference,
            classes=params.classes or None,
            box_threshold=params.box_threshold,
        )
        return client.detection(request, timeout=params.request_timeout_s).data


def _recorded_size(view: Any) -> tuple[int, int] | None:
    """The image's size as the dataset records it, if it does."""
    width, height = getattr(view, "width", 0), getattr(view, "height", 0)
    return (width, height) if width > 0 and height > 0 else None


def _measured_size(reader: JobReader, table: str, view: Any) -> tuple[int, int] | None:
    """The image's size read from its header, when the dataset does not record it.

    From its file for a view imported by reference — such a view carries no bytes — and from
    its bytes for an embedded one.
    """
    media = reader.open_media(table, view)
    if media is None:
        return None
    try:
        with media, Image.open(media) as image:
            return image.size
    # Too many pixels for Pillow's guard is not an OSError: uncaught, it failed the whole chunk
    # for one image, which the inference could not have read either.
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        return None
