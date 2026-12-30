# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A detection, then a segmentation of its boxes, on a dataset that had no masks; a person reviews; both are
submitted again, and add proposals only where they are asked something new, beside what the person decided.

Each side runs its own code. The jobs run as the worker's runner composes them, without the
queue: planned on the dataset reopened for the job, then prepared, then each chunk processed and
written through the runner's own reader and writer. The person reviews through pixano's annotation
service, on an instance opened the way the application opens one, with the bodies the interfaces
send. Only the inference server is a stand-in, and only at its HTTP edge: the worker's real client
sends its requests and parses the answers, shaped as the real server shapes them.
"""

import json
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from conftest import History, rows_of
from PIL import Image as PILImage
from pixano_inference.client import SyncPixanoInferenceClient
from pixano_inference.schemas import NDArrayFloat
from pixano_worker import runner
from pixano_worker.kinds import DetectionKind, JobKind, SegmentationKind
from pixano_worker.media import MediaResolver
from pycocotools import mask as mask_api

from pixano.api.models import EntityUpdate, MaskUpdate
from pixano.api.resources import BBOX_RESOURCE, ENTITY_RESOURCE, MASK_RESOURCE
from pixano.api.service import BaseService
from pixano.datasets import Dataset
from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.io.testing import catalogue_of, create_dataset, open_dataset
from pixano.schemas import BBox, CompressedRLE, Entity, Image, Record, label_field_of


DATASET_ID = "shapes"
RECORD_ID = "r1"
VIEW_ID = "v1"
# Not square: a mask whose height and width were swapped, or read row by row, would land elsewhere.
WIDTH, HEIGHT = 200, 120
IMAGE_FILE = f"{VIEW_ID}.png"
# The same media storage, mounted elsewhere by the inference: the worker sends it this path.
INFERENCE_MEDIA_ROOT = "/inference-media"

# What the inference serves: one detector and two segmentation models, with their checkpoints.
DETECTOR, TINY, SMALL = "yolo26n", "sam2.1-tiny", "sam2.1-small"
SERVED = {
    DETECTOR: ("detection", "YOLOModel", "yolo26n.pt"),
    TINY: ("segmentation", "Sam2ImageModel", "facebook/sam2.1-hiera-tiny"),
    SMALL: ("segmentation", "Sam2ImageModel", "facebook/sam2.1-hiera-small"),
}

# What the detector finds on the image at every run: pixel corners, score and class. The key names
# what the person then does with the object. The boxes do not overlap and their classes differ, so
# what happens to one says nothing about another.
DETECTIONS: dict[str, tuple[list[int], float, str]] = {
    "mask accepted": ([10, 10, 40, 50], 0.91, "car"),
    "mask moved": ([50, 10, 80, 50], 0.82, "bus"),
    "mask rejected": ([90, 10, 120, 50], 0.73, "dog"),
    "class changed": ([130, 10, 160, 50], 0.64, "person"),
    "box rejected": ([170, 10, 195, 50], 0.55, "horse"),
    "untouched": ([10, 60, 60, 110], 0.52, "cat"),
}
# Each segmentation model outlines a box a little differently: the small one leaves a pixel's
# border, so that its masks are not the tiny one's.
INSET_PX = {TINY: 0, SMALL: 1}

# The person drags a mask a few pixels to the right.
MOVE_PX = 4
# The class a person gives an object instead of the detector's.
NEW_CLASS = "truck"

# The annotation interface (ui/apps/web) sends an Accept as the status alone, or riding on the edit,
# and a Reject as the row's delete with `prune_orphan_entity` (payloadBuilders.ts). It sends an edit
# as the whole row, with its own provenance (maskPayloadBuilder.ts, `buildMaskUpdate`).
WEB_SOURCE = {"source_type": "other", "source_name": "Pixano", "source_metadata": "{}"}

# The server stamps these on every write. They say when a row was written, not what it holds.
SERVER_STAMPS = frozenset({"created_at", "updated_at"})


def _rle(corners: list[int], inset: int = 0) -> dict[str, Any]:
    """A mask filling a box, less an inset, on the image's grid, as pycocotools compresses it."""
    left, top, right, bottom = corners
    pixels = np.zeros((HEIGHT, WIDTH), dtype=np.uint8, order="F")
    pixels[top + inset : bottom - inset, left + inset : right - inset] = 1
    encoded = mask_api.encode(pixels)
    return {"size": list(encoded["size"]), "counts": encoded["counts"].decode()}


class _Inference:
    """The inference server at its HTTP edge, answering as the real one does.

    The detector finds `DETECTIONS` on the image. A segmentation model answers, for each box, one
    mask filling it; asked for several masks per box, three, as SAM 2 does — and an error for any
    other count, or for an empty list of boxes.
    """

    def __init__(self, image: str) -> None:
        self.image = image
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/models":
            return httpx.Response(
                200,
                json=[
                    {"name": name, "capability": capability, "modelClass": cls, "modelPath": path, "status": "RUNNING"}
                    for name, (capability, cls, path) in SERVED.items()
                ],
            )
        body = json.loads(request.content)
        self.requests.append((request.url.path, body))
        if request.url.path == "/v1/inference/detection":
            found = list(DETECTIONS.values()) if body["image"] == self.image else []
            return self._answer(
                body,
                {
                    "boxes": [corners for corners, _, _ in found],
                    "scores": [score for _, score, _ in found],
                    "classes": [name for _, _, name in found],
                    "masks": None,
                },
            )
        if request.url.path == "/v1/inference/segmentation":
            per_box = 3 if body.get("multimaskOutput", True) else 1
            if (
                body["image"] != self.image
                or body.get("boxes") == []
                or (per_box == 3) != (body.get("numMultimaskOutputs", 3) == 3)
            ):
                return httpx.Response(500, json={"detail": "Inference error."})
            boxes = body["boxes"]
            masks = [[_rle(box, INSET_PX[body["model"]])] * per_box for box in boxes]
            scores = NDArrayFloat.from_numpy(np.full((len(boxes), per_box), 0.9, dtype=np.float32))
            return self._answer(
                body,
                {
                    "masks": masks,
                    "scores": scores.model_dump(),
                    "imageEmbedding": None,
                    "highResolutionFeatures": None,
                    "maskLogits": None,
                },
            )
        return httpx.Response(404, json={"detail": "Not Found"})

    @staticmethod
    def _answer(body: dict[str, Any], data: dict[str, Any]) -> httpx.Response:
        """The envelope the server wraps every answer in (api/v1/helpers.py, `run_inference`)."""
        capability, cls, path = SERVED[body["model"]]
        return httpx.Response(
            200,
            json={
                "id": f"ray-{body['model']}-0",
                "status": "SUCCESS",
                "timestamp": "2026-10-08T00:00:00Z",
                "processingTime": 0.1,
                "metadata": {"model_class": cls, "model_path": path},
                "data": data,
            },
        )


@dataclass
class _Deployment:
    """The library the worker and the application share, how the worker designates its media, the
    inference, the worker's two kinds, and what the engine recorded of what their jobs processed."""

    library: Path
    media: MediaResolver
    inference: _Inference
    detection: DetectionKind
    segmentation: SegmentationKind
    history: History = field(default_factory=History)

    @property
    def path(self) -> Path:
        return self.library / DATASET_ID


@pytest.fixture
def deployment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Deployment:
    """A library holding one dataset: one record, one image on disk."""
    # The runner keeps the datasets it opened in a module-level cache: empty, the tests stay
    # independent of each other.
    monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
    media_root = tmp_path / "media"
    media_root.mkdir()
    PILImage.new("RGB", (WIDTH, HEIGHT)).save(media_root / IMAGE_FILE)
    library = tmp_path / "library"
    created = create_dataset(
        library / DATASET_ID,
        DatasetInfo(id=DATASET_ID, name="Shapes", record=Record, entity=Entity, bbox=BBox, views={"image": Image}),
    )
    created.add_records({"records": [Record(id=RECORD_ID)]})
    created.add_data(
        "images",
        [
            Image(
                id=VIEW_ID,
                record_id=RECORD_ID,
                logical_name="image",
                uri=str(media_root / IMAGE_FILE),
                width=WIDTH,
                height=HEIGHT,
            )
        ],
        raise_or_warn="none",
    )

    inference = _Inference(f"{INFERENCE_MEDIA_ROOT}/{IMAGE_FILE}")
    transport = httpx.MockTransport(inference.handle)
    monkeypatch.setattr(
        "pixano_worker.kinds.inference.SyncPixanoInferenceClient",
        lambda url, **kwargs: SyncPixanoInferenceClient(url, transport=transport, **kwargs),
    )
    return _Deployment(
        library=library,
        media=MediaResolver(str(media_root), INFERENCE_MEDIA_ROOT),
        inference=inference,
        detection=DetectionKind("http://inference", ""),
        segmentation=SegmentationKind("http://inference", ""),
    )


def _run(deployment: _Deployment, kind: JobKind, job_id: str, **params: Any) -> list[Any]:
    """Run one job as the runner runs it, without the queue.

    Planning is the runner's own (`_plan_and_prepare`): the job split on the dataset reopened,
    bypassing the worker's cache, then `prepare` under the dataset's write lock. Then each chunk is
    processed and written through the runner's own reader and writer, which serve that reopened
    dataset from the cache, and what it listed as processed is recorded in the deployment's history,
    as the engine records it when the chunk ends.

    Returns:
        Each chunk's outcome.
    """
    checked = kind.validate_params(params)
    chunks = runner._plan_and_prepare(
        kind, catalogue_of(deployment.library), DATASET_ID, deployment.media, job_id, checked, threading.Event()
    )
    outcomes = []
    for chunk in chunks:
        lookup = deployment.history.lookup(job_id)
        reader = runner._reader_for(
            catalogue_of(deployment.library), DATASET_ID, deployment.media, job_id=job_id, history=lookup
        )
        result = kind.process(reader, chunk.payload, checked)
        outcomes.append(kind.outcome(result, chunk.payload, chunk.task_count))
        writer = runner._writer_for(catalogue_of(deployment.library), DATASET_ID, kind, job_id, checked)
        try:
            kind.write(writer, result, chunk.payload, checked)
        finally:
            deployment.history.record(writer)
    return outcomes


def _detect(deployment: _Deployment, job_id: str, **params: Any) -> Any:
    (outcome,) = _run(deployment, deployment.detection, job_id, model=DETECTOR, **params)
    return outcome


def _segment(deployment: _Deployment, job_id: str, model: str) -> Any:
    (outcome,) = _run(deployment, deployment.segmentation, job_id, model=model)
    return outcome


def _open_as_the_application(deployment: _Deployment) -> Dataset:
    """The dataset as the application opens it for a request (`get_dataset_dep`): an instance of its own."""
    return catalogue_of(deployment.library).open(DATASET_ID)


@dataclass(frozen=True)
class _Object:
    """An object as one reads it back: its entity and class, its boxes and its masks."""

    entity: Any
    label: str
    boxes: list[BBox]
    masks: list[CompressedRLE]

    def masks_by(self, model: str) -> list[CompressedRLE]:
        return [mask for mask in self.masks if _model_of(mask) == model]


def _model_of(row: Any) -> str:
    """The model a row's provenance names, "" for a row no model wrote."""
    return str(json.loads(row.source_metadata).get("model") or "")


def _objects(deployment: _Deployment) -> dict[str, _Object]:
    """Every object of the dataset with its boxes and masks, read through a newly opened instance."""
    dataset = open_dataset(deployment.path)
    assert dataset.info.entity is not None
    field = label_field_of(dataset.info.entity)
    assert field is not None
    boxes = dataset.get_data("bboxes", limit=None)
    masks = dataset.get_data("masks", limit=None)
    return {
        entity.id: _Object(
            entity=entity,
            label=getattr(entity, field),
            boxes=[box for box in boxes if box.entity_id == entity.id],
            masks=[mask for mask in masks if mask.entity_id == entity.id],
        )
        for entity in dataset.get_data("entities", limit=None)
    }


def _corners(box: BBox) -> list[int]:
    """A stored box, normalised top-left and size, as the detector's pixel corners."""
    x, y, w, h = box.coords
    return [round(x * WIDTH), round(y * HEIGHT), round((x + w) * WIDTH), round((y + h) * HEIGHT)]


def _by_role(objects: dict[str, _Object]) -> dict[str, _Object]:
    """The first detection's objects, each under the name of what the person does with it."""
    found = {}
    for role, (corners, _, _) in DETECTIONS.items():
        there = [found for found in objects.values() if any(_corners(box) == corners for box in found.boxes)]
        assert len(there) == 1, f"{len(there)} object(s) where the detector finds the one to be {role}"
        found[role] = there[0]
    return found


def _bounds(mask: CompressedRLE) -> list[int]:
    """The pixel corners of what a mask paints, as pycocotools decodes it."""
    x, y, w, h = mask_api.toBbox({"size": list(mask.size), "counts": mask.counts})
    return [int(x), int(y), int(x + w), int(y + h)]


def _save(dataset: Dataset, resource: Any, transport: Any, row_id: str, body: dict[str, Any]) -> None:
    """Send an update the way the interface's Save does, through the application's route.

    The interface strips the id and asks to prune an entity the edit leaves without annotations
    (api/annotations.ts, `updateAnnotation`). The route reads the body through its transport model
    and hands the fields that were set to the service (api/routers/resources.py).
    """
    patch = {key: value for key, value in body.items() if key != "id"}
    payload = transport.model_validate(patch).model_dump(exclude_unset=True)
    BaseService(dataset, resource).update(row_id, payload, prune_orphan_entity=True)


def _reject(dataset: Dataset, resource: Any, row_id: str) -> None:
    """Send a Reject the way the interface's Save does: the row's delete, asking to prune the entity
    nothing else names (api/annotations.ts, `deleteAnnotation`)."""
    BaseService(dataset, resource).delete(row_id, prune_orphan_entity=True)


def _web_mask_update(mask: CompressedRLE, counts: str) -> dict[str, Any]:
    """The body `buildMaskUpdate` builds for a mask moved."""
    return {
        "id": mask.id,
        "record_id": mask.record_id,
        "entity_id": mask.entity_id,
        "view_id": mask.view_id,
        "size": list(mask.size),
        "counts": counts,
        **WEB_SOURCE,
    }


def _moved(mask: CompressedRLE) -> str:
    """A mask's runs once dragged `MOVE_PX` pixels to the right, as the interface re-encodes it."""
    pixels = mask_api.decode({"size": list(mask.size), "counts": mask.counts})
    return mask_api.encode(np.asfortranarray(np.roll(pixels, MOVE_PX, axis=1)))["counts"].decode()


class TestDetectionThenSegmentation:
    """Masks on the objects a detection found, pending review, on a dataset that had no masks."""

    def test_each_box_gets_a_pending_mask_on_its_object(self, deployment: _Deployment) -> None:
        assert _detect(deployment, "detect-1").produced == 1

        outcome = _segment(deployment, "segment-1", TINY)

        assert (outcome.produced, outcome.skipped, outcome.quarantined) == (1, 0, [])
        objects = _objects(deployment)
        assert len(objects) == len(DETECTIONS)
        for found in objects.values():
            (box,) = found.boxes
            (mask,) = found.masks
            assert (mask.view_id, mask.record_id, mask.size) == (VIEW_ID, RECORD_ID, [HEIGHT, WIDTH])
            # On the image that is not square, the mask paints exactly where its box is.
            assert _bounds(mask) == _corners(box)
            assert (mask.source_type, mask.source_name, mask.review_status) == ("model", "segmentation", "pending")
            metadata = json.loads(mask.source_metadata)
            assert (metadata["model"], metadata["model_version"]) == (TINY, SERVED[TINY][2])

    def test_the_application_sees_them_and_changes_nothing(self, deployment: _Deployment) -> None:
        _detect(deployment, "detect-1")
        _segment(deployment, "segment-1", TINY)
        written = _open_as_the_application(deployment).description.revision

        application = _open_as_the_application(deployment)
        table = BaseService(application, MASK_RESOURCE).resolve_table()

        assert table == "masks"
        assert len(application.get_data(table, limit=None)) == len(DETECTIONS)
        assert _open_as_the_application(deployment).description.revision == written

    def test_the_inference_is_asked_once_for_every_box(self, deployment: _Deployment) -> None:
        _detect(deployment, "detect-1")

        _segment(deployment, "segment-1", TINY)

        ((path, sent),) = [request for request in deployment.inference.requests if "segmentation" in request[0]]
        assert sorted(sent["boxes"]) == sorted(corners for corners, _, _ in DETECTIONS.values())
        assert (sent["multimaskOutput"], sent["numMultimaskOutputs"], sent["resetPredictor"]) == (False, 1, True)

    def test_jobs_run_again_double_nothing(self, deployment: _Deployment) -> None:
        """As after a worker that died once it had written, or on a person's retry."""
        _detect(deployment, "detect-1")
        _segment(deployment, "segment-1", TINY)
        first = rows_of(deployment.path)

        _detect(deployment, "detect-1")
        _segment(deployment, "segment-1", TINY)

        assert rows_of(deployment.path) == first

    def test_a_second_model_adds_one_mask_per_object(self, deployment: _Deployment) -> None:
        _detect(deployment, "detect-1")
        _segment(deployment, "segment-1", TINY)

        _segment(deployment, "segment-2", SMALL)

        for found in _objects(deployment).values():
            assert sorted(_model_of(mask) for mask in found.masks) == sorted([SMALL, TINY])
            assert _bounds(found.masks_by(SMALL)[0]) != _bounds(found.masks_by(TINY)[0])


@dataclass(frozen=True)
class _Reviewed:
    """The objects before and after a person reviewed them."""

    detected: dict[str, _Object]
    reviewed: dict[str, _Object]
    moved_counts: str

    @property
    def entity_ids(self) -> set[str]:
        """The objects of the first detection."""
        return {found.entity.id for found in self.detected.values()}


@pytest.fixture
def reviewed(deployment: _Deployment) -> _Reviewed:
    """A detection, both segmentation models, then a person's review of the tiny model's masks: one
    accepted, one moved, one rejected; one object's class changed, one box rejected, one object
    left as it came."""
    _detect(deployment, "detect-1")
    _segment(deployment, "segment-1", TINY)
    _segment(deployment, "segment-2", SMALL)
    detected = _by_role(_objects(deployment))

    application = _open_as_the_application(deployment)

    def tiny(role: str) -> CompressedRLE:
        (mask,) = detected[role].masks_by(TINY)
        return mask

    moved_counts = _moved(tiny("mask moved"))
    _save(application, MASK_RESOURCE, MaskUpdate, tiny("mask accepted").id, {"review_status": "accepted"})
    _save(
        application,
        MASK_RESOURCE,
        MaskUpdate,
        tiny("mask moved").id,
        _web_mask_update(tiny("mask moved"), moved_counts),
    )
    _reject(application, MASK_RESOURCE, tiny("mask rejected").id)
    _reject(application, BBOX_RESOURCE, detected["box rejected"].boxes[0].id)
    # The legacy interface's object inspector: the entity it read, changed (entityCardOps.ts,
    # `saveInputChange`).
    changed = detected["class changed"].entity
    field = label_field_of(application.info.entity)  # type: ignore[arg-type]
    body = {**changed.model_dump(exclude=SERVER_STAMPS), field: NEW_CLASS}
    BaseService(application, ENTITY_RESOURCE).update(
        changed.id, EntityUpdate.model_validate(body).model_dump(exclude_unset=True)
    )

    after = _objects(deployment)
    return _Reviewed(
        detected=detected,
        reviewed={role: after[found.entity.id] for role, found in detected.items()},
        moved_counts=moved_counts,
    )


class TestReviewThenRerun:
    """What a person decided, and what they left to decide, survives every model running again."""

    def test_the_review_lands_as_the_person_decided(self, reviewed: _Reviewed) -> None:
        """The premise of the last test: the review changed the rows, and they stay as it left them."""
        after = reviewed.reviewed

        def statuses(role: str) -> tuple[list[str], list[str], list[str]]:
            """The statuses of the object's boxes, of its tiny masks and of its small masks."""
            found = after[role]
            return (
                [box.review_status for box in found.boxes],
                [mask.review_status for mask in found.masks_by(TINY)],
                [mask.review_status for mask in found.masks_by(SMALL)],
            )

        assert statuses("mask accepted") == (["pending"], ["accepted"], ["pending"])
        assert statuses("mask moved") == (["pending"], ["accepted"], ["pending"])
        # A reject deletes the row. The object stays: other rows still name it.
        assert statuses("mask rejected") == (["pending"], [], ["pending"])
        assert statuses("box rejected") == ([], ["pending"], ["pending"])
        assert statuses("untouched") == (["pending"], ["pending"], ["pending"])
        # The moved mask keeps the model's provenance, although the interface sent its own.
        moved = after["mask moved"].masks_by(TINY)[0]
        assert (moved.counts.decode(), moved.source_type, _model_of(moved)) == (reviewed.moved_counts, "model", TINY)

    def test_a_class_changed_on_the_object_accepts_its_box_and_every_mask(self, reviewed: _Reviewed) -> None:
        """Accepted side effect of a mask naming its box's object: the person said what
        the object is, and every pending model annotation of it is accepted — the masks too,
        although nobody looked at their outline. They leave the queue."""
        changed = reviewed.reviewed["class changed"]

        assert changed.label == NEW_CLASS
        assert [box.review_status for box in changed.boxes] == ["accepted"]
        assert sorted(mask.review_status for mask in changed.masks) == ["accepted", "accepted"]

    def test_the_same_jobs_submitted_again_ask_nothing_and_change_nothing(
        self, deployment: _Deployment, reviewed: _Reviewed
    ) -> None:
        """What the person rejected, masks and boxes, does not come back."""
        before, requests = rows_of(deployment.path), len(deployment.inference.requests)

        outcomes = [_detect(deployment, "detect-2"), _segment(deployment, "segment-3", TINY)]

        assert [(outcome.produced, outcome.skipped) for outcome in outcomes] == [(0, 1), (0, 1)]
        assert rows_of(deployment.path) == before
        assert len(deployment.inference.requests) == requests

    def test_a_detector_asked_otherwise_adds_objects_which_alone_get_their_masks(
        self, deployment: _Deployment, reviewed: _Reviewed
    ) -> None:
        """It proposes every object again, on objects of its own, and the segmentation model is asked about
        their boxes only: every other keeps the masks it had."""
        before = rows_of(deployment.path)

        _detect(deployment, "detect-2", box_threshold=0.4)
        _segment(deployment, "segment-3", TINY)

        assert before < rows_of(deployment.path)
        objects = _objects(deployment)
        assert {role: objects[found.entity.id].masks for role, found in reviewed.reviewed.items()} == {
            role: found.masks for role, found in reviewed.reviewed.items()
        }
        proposed_again = [found for entity_id, found in objects.items() if entity_id not in reviewed.entity_ids]
        assert sorted(
            (found.label, found.boxes[0].review_status, [_model_of(mask) for mask in found.masks])
            for found in proposed_again
        ) == sorted((name, "pending", [TINY]) for _, _, name in DETECTIONS.values())
