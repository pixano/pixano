# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The tracking kind: which objects it follows from which frame, how it carries them from one window to
the next, and what it writes — masks, the boxes around them, or both —, beside what the video holds.

The dataset is a real one, read and written through the runner's own reader and writer; only the
inference is a stand-in. It answers each prompted object with a car that moves right by a few pixels a
frame, so that a mask says which frame it was drawn on.
"""

import json
import threading
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
from conftest import History, rows_of
from PIL import Image as PILImage
from pixano_inference.client import PixanoInferenceError, SyncPixanoInferenceClient
from pixano_worker import runner
from pixano_worker.kinds import MODEL_TASK_MARKER, TrackingKind, TransientError
from pixano_worker.kinds.inference import REFUSED_BY_THE_SERVER
from pixano_worker.kinds.tracking import (
    FRAME_NOT_FOUND,
    NO_FRAME_AFTER,
    NOT_A_VIDEO_DATASET,
    NOTHING_TO_TRACK,
    PERSONS_WORK,
    TRACKING_CAPABILITY,
    TrackingParams,
    _frames_per_call,
)
from pixano_worker.media import MediaResolver
from pixano_worker.progress import ChunkCancelled, ChunkProgress
from pixano_worker.reader import JobReader
from pycocotools import mask as mask_api

from pixano.datasets import Dataset
from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.io.testing import catalogue_of, create_dataset
from pixano.schemas import (
    NOT_REVIEWED_STATUSES,
    BBox,
    CompressedRLE,
    Entity,
    Image,
    Record,
    ReviewStatus,
    SequenceFrame,
    Tracklet,
)


DATASET_ID = "traffic"
WIDTH, HEIGHT = 200, 100
MODEL = "sam2.1-tiny-video"
INFERENCE_MEDIA_ROOT = "/inference-media"
# The video: seven frames of record r1, three of record r2.
FRAMES = {"r1": 7, "r2": 3}
# Record r1 is also filmed from behind: a second video of five frames, in the same frames table.
VIDEO, BACK = "video", "back"
BACK_FRAMES = 5
# The car on frame 0, in pixels: left, top, right, bottom. It moves right by STEP pixels a frame.
CAR_PX = (20, 30, 60, 70)
STEP = 10


def _car(frame_index: int) -> tuple[int, int, int, int]:
    left, top, right, bottom = CAR_PX
    return left + STEP * frame_index, top, right + STEP * frame_index, bottom


def _rle(corners: tuple[int, int, int, int]) -> dict[str, Any]:
    left, top, right, bottom = corners
    pixels = np.zeros((HEIGHT, WIDTH), dtype=np.uint8, order="F")
    pixels[top:bottom, left:right] = 1
    encoded = mask_api.encode(pixels)
    return {"size": list(encoded["size"]), "counts": encoded["counts"]}


def _left_of(mask: Any) -> int:
    """Where a stored mask starts, in pixels: says the frame the stand-in drew it for."""
    x, _, _, _ = mask_api.toBbox({"size": list(mask.size), "counts": mask.counts})
    return int(x)


class _Inference:
    """A tracking model: each prompted object answered on every frame of the window from its prompt on."""

    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.lost_after: int | None = None
        # The frame after which one object, by its track, is lost; the others go on.
        self.lost_after_for: dict[int, int] = {}
        # A frame the objects are not found on, though they are after it.
        self.missed: int | None = None
        # SAM 2 answers every object from the window's first frame, before its prompt too.
        self.from_the_first_frame = False
        self.status: int | None = None
        self.on_call: Any = None

    def client(self, *_args: Any, **_kwargs: Any) -> "_Inference":
        return self

    def __enter__(self) -> "_Inference":
        return self

    def __exit__(self, *_exc: Any) -> None:
        pass

    def list_models(self) -> list[Any]:
        return [SimpleNamespace(name=MODEL, model_path="facebook/sam2.1-hiera-tiny", capability=TRACKING_CAPABILITY)]

    def tracking(self, request: Any, **_kwargs: Any) -> Any:
        self.calls.append(request)
        if self.on_call is not None:
            self.on_call(len(self.calls))
        if self.status is not None:
            raise PixanoInferenceError(self.status, "error", "refused")
        # Each frame is a file named after its index: the window's frames, in order.
        indexes = [int(Path(str(reference)).stem.rsplit("-", 1)[-1]) for reference in request.video]
        frames = []
        for relative, index in enumerate(indexes):
            objects = []
            for track_id, prompted_at in zip(request.objects_ids, request.frame_indexes, strict=True):
                if relative < prompted_at and not self.from_the_first_frame:
                    continue
                lost_after = self.lost_after_for.get(track_id, self.lost_after)
                lost = (lost_after is not None and index > lost_after) or index == self.missed
                corners = (0, 0, 0, 0) if lost else _car(index)
                objects.append(SimpleNamespace(track_id=track_id, mask=SimpleNamespace(**_rle(corners))))
            frames.append(SimpleNamespace(frame_index=relative, objects=objects))
        return SimpleNamespace(data=SimpleNamespace(frames=frames))


@dataclass
class _Scene:
    library: Path
    media: MediaResolver
    inference: _Inference
    kind: TrackingKind
    # What the engine recorded of what the scene's jobs processed.
    history: History = field(default_factory=History)

    def dataset(self) -> Dataset:
        return catalogue_of(self.library).open(DATASET_ID)

    def plan(self, params: TrackingParams) -> list[Any]:
        return runner._plan_and_prepare(
            self.kind, catalogue_of(self.library), DATASET_ID, self.media, "job-1", params, threading.Event()
        )

    def reader(self, job_id: str = "job-1", progress: ChunkProgress | None = None) -> Any:
        """The reader of a chunk of the job, which learns from the scene's history what other jobs processed."""
        return runner._reader_for(
            catalogue_of(self.library),
            DATASET_ID,
            self.media,
            progress=progress,
            job_id=job_id,
            history=self.history.lookup(job_id),
        )

    def run(self, params: TrackingParams, job_id: str = "job-1", progress: ChunkProgress | None = None) -> list[Any]:
        """Plan, process and write every chunk as the runner does, and record what it listed as processed as
        the engine does when the chunk ends; the outcomes."""
        outcomes = []
        for chunk in self.plan(params):
            reader = self.reader(job_id, progress or ChunkProgress(chunk.task_count))
            result = self.kind.process(reader, chunk.payload, params)
            outcomes.append(self.kind.outcome(result, chunk.payload, chunk.task_count))
            writer = runner._writer_for(catalogue_of(self.library), DATASET_ID, self.kind, job_id, params)
            try:
                self.kind.write(writer, result, chunk.payload, params)
            finally:
                self.history.record(writer)
        return outcomes

    def masks(self, entity_id: str = "car") -> list[Any]:
        rows = self.dataset().get_data("masks", where=f"entity_id = '{entity_id}'")
        return sorted(rows, key=lambda row: row.frame_index)

    def tracklets(self, entity_id: str = "car") -> list[Any]:
        rows = self.dataset().get_data("tracklets", where=f"entity_id = '{entity_id}'")
        return sorted(rows, key=lambda row: (row.start_timestep, row.end_timestep))

    def rows(self) -> set[tuple[str, str]]:
        return rows_of(self.library / DATASET_ID)

    def boxes(self, entity_id: str = "car", source_type: str = "model") -> list[Any]:
        """An object's boxes from one source: the model's by default, without the box a person started from."""
        rows = self.dataset().get_data("bboxes", where=f"entity_id = '{entity_id}' AND source_type = '{source_type}'")
        return sorted(rows, key=lambda row: row.frame_index)


def _frame_id(record_id: str, index: int, view: str = VIDEO) -> str:
    return f"{record_id}-f{index}" if view == VIDEO else f"{record_id}-{view}-f{index}"


def _frame(media_root: Path, record_id: str, index: int, view: str = VIDEO) -> SequenceFrame:
    file_name = f"{record_id}-{index}.png" if view == VIDEO else f"{record_id}-{view}-{index}.png"
    PILImage.new("RGB", (WIDTH, HEIGHT)).save(media_root / file_name)
    return SequenceFrame(
        id=_frame_id(record_id, index, view),
        record_id=record_id,
        logical_name=view,
        uri=str(media_root / file_name),
        width=WIDTH,
        height=HEIGHT,
        frame_index=index,
        timestamp=index / 10,
    )


def _scene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Scene:
    monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
    media_root = tmp_path / "media"
    media_root.mkdir()
    library = tmp_path / "library"
    dataset = create_dataset(
        library / DATASET_ID,
        DatasetInfo(
            id=DATASET_ID,
            name="Traffic",
            record=Record,
            entity=Entity,
            bbox=BBox,
            mask=CompressedRLE,
            tracklet=Tracklet,
            views={VIDEO: SequenceFrame, BACK: SequenceFrame},
        ),
    )
    dataset.add_records({"records": [Record(id=record_id) for record_id in FRAMES]})
    frames = [_frame(media_root, record_id, index) for record_id, count in FRAMES.items() for index in range(count)]
    frames += [_frame(media_root, "r1", index, BACK) for index in range(BACK_FRAMES)]
    dataset.add_data("sequence_frames", frames, raise_or_warn="none")
    inference = _Inference()
    monkeypatch.setattr("pixano_worker.kinds.inference.SyncPixanoInferenceClient", inference.client)
    return _Scene(
        library, MediaResolver(str(media_root), INFERENCE_MEDIA_ROOT), inference, TrackingKind("http://inference")
    )


@pytest.fixture
def scene(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Scene:
    return _scene(tmp_path, monkeypatch)


@pytest.fixture
def boxes_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drop_tables: Callable[..., None]) -> _Scene:
    """A video annotated with boxes alone, in a dataset that has no table of masks."""
    scene = _scene(tmp_path, monkeypatch)
    drop_tables(scene.library / DATASET_ID, "mask")
    return scene


@pytest.fixture
def masks_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drop_tables: Callable[..., None]) -> _Scene:
    """A video annotated with masks alone, in a dataset that has no table of boxes."""
    scene = _scene(tmp_path, monkeypatch)
    drop_tables(scene.library / DATASET_ID, "bbox")
    return scene


def _annotate(
    scene: _Scene,
    entity_id: str = "car",
    record_id: str = "r1",
    frame_index: int = 0,
    *,
    source_type: str = "human",
    review_status: str = "",
    as_mask: bool = False,
    view: str = VIDEO,
) -> None:
    """An object, and its box — or mask — on a frame of one of its record's videos."""
    dataset = scene.dataset()
    if not dataset.get_data("entities", ids=[entity_id]):
        dataset.add_data("entities", [Entity(id=entity_id, record_id=record_id)])
    common = {
        "record_id": record_id,
        "entity_id": entity_id,
        "view_id": _frame_id(record_id, 0, view),
        "frame_id": _frame_id(record_id, frame_index, view),
        "frame_index": frame_index,
        "source_type": source_type,
        "review_status": review_status,
    }
    suffix = f"{frame_index}" if view == VIDEO else f"{view}-{frame_index}"
    if as_mask:
        dataset.add_data("masks", [CompressedRLE(id=f"m-{entity_id}-{suffix}", **_rle(_car(frame_index)), **common)])
        return
    dataset.add_data(
        "bboxes",
        [
            BBox(
                id=f"b-{entity_id}-{suffix}",
                coords=_normalized_xywh(_car(frame_index)),
                format="xywh",
                is_normalized=True,
                **common,
            )
        ],
    )


def _normalized_xywh(corners: tuple[int, int, int, int]) -> list[float]:
    """Pixel corners as the dataset stores a box: normalised, top-left and size."""
    left, top, right, bottom = corners
    return [left / WIDTH, top / HEIGHT, (right - left) / WIDTH, (bottom - top) / HEIGHT]


def _params(**fields: Any) -> TrackingParams:
    fields.setdefault("window", 3)
    return TrackingParams(model=MODEL, **fields)


def _target(entity_id: str = "car", record_id: str = "r1", frame_index: int | None = 0) -> dict[str, Any]:
    return {"record_id": record_id, "entity_id": entity_id, "frame_index": frame_index}


class TestParams:
    def test_the_model_is_offered_among_the_tracking_ones(self) -> None:
        schema = TrackingParams.model_json_schema()

        assert schema["properties"]["model"][MODEL_TASK_MARKER] == "video_mask_generation"
        assert schema["properties"]["media"]["default"] == ["video"]

    def test_a_persons_work_is_read_whatever_status_a_review_leaves(self) -> None:
        # The filter narrows what `is_a_persons_work` decides on: it must keep every reviewed status.
        reviewed = [status.value for status in ReviewStatus if status.value not in NOT_REVIEWED_STATUSES]
        assert reviewed and all(f"'{status}'" in PERSONS_WORK for status in reviewed)

    def test_masks_are_proposed_unless_boxes_are_asked_for(self) -> None:
        # The form shows the choices where the parameter stands; without it, nothing changes.
        output = TrackingKind("http://inference").params_schema()["properties"]["output"]

        assert (output["enum"], output["default"]) == (["masks", "boxes", "both"], "masks")
        assert _params().output == "masks"

    def test_an_output_of_another_name_is_refused(self) -> None:
        with pytest.raises(ValueError, match="output"):
            _params(output="box")

    def test_an_object_named_with_a_misspelt_field_is_refused(self) -> None:
        # Dropped instead, the frame would be lost and the track start from another one.
        with pytest.raises(ValueError, match="frameIndex"):
            _params(objects=[{"record_id": "r1", "entity_id": "car", "frameIndex": 3}])

    @pytest.mark.parametrize(
        "objects, frames",
        [(1, 16), (2, 8), (3, 5), (16, 2), (40, 2), (0, 16)],
        ids=["one", "two", "three", "as many as frames", "more", "none"],
    )
    def test_a_call_takes_fewer_frames_the_more_objects_it_follows(self, objects: int, frames: int) -> None:
        assert _frames_per_call(16, objects) == frames


class TestPlan:
    def test_a_chunk_per_video_from_its_earliest_keyframe_with_a_frame_per_task(self, scene: _Scene) -> None:
        _annotate(scene, "car", "r1", 2)
        _annotate(scene, "van", "r1", 4)
        _annotate(scene, "bus", "r2", 0)

        chunks = scene.plan(
            _params(objects=[_target("car", "r1", 2), _target("van", "r1", 4), _target("bus", "r2", 0)])
        )

        assert [(chunk.payload["record_id"], chunk.payload["view"], chunk.task_count) for chunk in chunks] == [
            ("r1", VIDEO, 4),
            ("r2", VIDEO, 2),
        ]
        assert chunks[0].payload["objects"] == [
            {"entity_id": "car", "frame_index": 2},
            {"entity_id": "van", "frame_index": 4},
        ]

    def test_a_video_weighs_the_calls_it_takes(self, scene: _Scene) -> None:
        _annotate(scene)

        [chunk] = scene.plan(_params(objects=[_target()], window=3))

        # Six frames after the keyframe, two new frames a window: three calls.
        assert chunk.weight == 3

    def test_a_video_of_several_objects_weighs_the_shorter_calls_it_takes(self, scene: _Scene) -> None:
        _annotate(scene, "car")
        _annotate(scene, "van")

        [chunk] = scene.plan(_params(objects=[_target("car"), _target("van")], window=4))

        # Two objects: two frames a call, one of them new: six calls for six frames.
        assert chunk.weight == 6

    def test_an_object_named_without_a_frame_starts_where_it_is_first_annotated(self, scene: _Scene) -> None:
        _annotate(scene, frame_index=3)
        _annotate(scene, frame_index=5)

        [chunk] = scene.plan(_params(objects=[_target(frame_index=None)]))

        assert chunk.payload["objects"] == [{"entity_id": "car", "frame_index": 3}]

    def test_with_none_named_every_object_a_person_annotated(self, scene: _Scene) -> None:
        _annotate(scene, "car", "r1", 1)
        _annotate(scene, "proposed", "r1", 0, source_type="model", review_status="pending")
        _annotate(scene, "accepted", "r2", 0, source_type="model", review_status="accepted")

        chunks = scene.plan(_params())

        assert [chunk.payload for chunk in chunks] == [
            {"record_id": "r1", "view": VIDEO, "objects": [{"entity_id": "car", "frame_index": 1}]},
            {"record_id": "r2", "view": VIDEO, "objects": [{"entity_id": "accepted", "frame_index": 0}]},
        ]

    @pytest.mark.parametrize(
        "target, refusal",
        [
            (_target("car", "r2", 0), "is not in record"),
            (_target("car", "r1", 4), "has no mask nor box on frame 4"),
            (_target("ghost", "r1", 0), "is not in record"),
            (_target("car' OR entity_id != '", "r1", 0), "is not in record"),
        ],
        ids=[
            "another record",
            "a frame it is not annotated on",
            "an object that does not exist",
            "an identifier written as a filter",
        ],
    )
    def test_an_object_named_wrong_is_refused(self, scene: _Scene, target: dict[str, Any], refusal: str) -> None:
        _annotate(scene)

        with pytest.raises(ValueError, match=refusal):
            scene.plan(_params(objects=[target]))

    def test_nothing_to_track_is_refused(self, scene: _Scene) -> None:
        _annotate(scene, "proposed", source_type="model", review_status="pending")

        with pytest.raises(ValueError, match=NOTHING_TO_TRACK):
            scene.plan(_params())

    def test_a_keyframe_on_the_last_frame_leaves_nothing_after_it(self, scene: _Scene) -> None:
        _annotate(scene, "car", "r2", 2)

        with pytest.raises(ValueError, match=NO_FRAME_AFTER):
            scene.plan(_params(objects=[_target("car", "r2", 2)]))

    def test_a_dataset_of_images_is_refused(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(runner, "_open_datasets", OrderedDict())
        library = tmp_path / "images"
        create_dataset(
            library / DATASET_ID, DatasetInfo(id=DATASET_ID, name="Images", record=Record, views={"image": Image})
        )
        kind = TrackingKind("http://inference")
        monkeypatch.setattr("pixano_worker.kinds.inference.SyncPixanoInferenceClient", _Inference().client)

        with pytest.raises(ValueError, match=NOT_A_VIDEO_DATASET):
            runner._plan_and_prepare(
                kind,
                catalogue_of(library),
                DATASET_ID,
                MediaResolver.unconfigured(),
                "job-1",
                _params(),
                threading.Event(),
            )


class TestTrack:
    def test_windows_share_a_frame_and_carry_each_object_by_its_last_mask(self, scene: _Scene) -> None:
        _annotate(scene)

        scene.run(_params(objects=[_target()], window=3))

        calls = scene.inference.calls
        assert [[Path(str(frame)).stem for frame in call.video] for call in calls] == [
            ["r1-0", "r1-1", "r1-2"],
            ["r1-2", "r1-3", "r1-4"],
            ["r1-4", "r1-5", "r1-6"],
        ]
        first, second = calls[0].keyframes[0].prompts, calls[1].keyframes[0].prompts
        assert first.box is not None and first.mask is None
        # The second window starts on frame 2, prompted with the mask the first gave there.
        assert second.mask is not None and _left_of(second.mask) == _car(2)[0]

    def test_a_mask_on_each_frame_after_the_keyframe_and_none_on_it(self, scene: _Scene) -> None:
        _annotate(scene)

        [outcome] = scene.run(_params(objects=[_target()]))

        masks = scene.masks()
        assert [(mask.frame_index, _left_of(mask)) for mask in masks] == [
            (index, _car(index)[0]) for index in range(1, 7)
        ]
        assert (outcome.produced, outcome.skipped) == (6, 0)

    def test_the_masks_sit_on_their_frames_of_the_video_pending_review(self, scene: _Scene) -> None:
        _annotate(scene)

        scene.run(_params(objects=[_target()]))

        mask = scene.masks()[0]
        assert (mask.view_id, mask.frame_id, mask.record_id) == (_frame_id("r1", 0), _frame_id("r1", 1), "r1")
        assert (mask.source_type, mask.source_name, mask.review_status) == ("model", "tracking", "pending")
        # The object pointed at is the row's own: not copied into its provenance.
        assert "objects" not in json.loads(mask.source_metadata)["params"]

    def test_one_tracklet_spans_the_masks_the_job_wrote(self, scene: _Scene) -> None:
        # From the first frame the object was followed to: its keyframe holds a person's annotation.
        _annotate(scene, frame_index=2)

        scene.run(_params(objects=[_target(frame_index=2)]))

        [tracklet] = scene.tracklets()
        assert (tracklet.start_timestep, tracklet.end_timestep) == (3, 6)
        assert (tracklet.start_timestamp, tracklet.end_timestamp) == pytest.approx((0.3, 0.6))
        assert {mask.tracklet_id for mask in scene.masks()} == {tracklet.id}

    def test_a_mask_of_the_keyframe_prompts_before_a_box(self, scene: _Scene) -> None:
        _annotate(scene)
        _annotate(scene, as_mask=True)

        scene.run(_params(objects=[_target()]))

        prompts = scene.inference.calls[0].keyframes[0].prompts
        assert prompts.mask is not None and prompts.box is None

    def test_the_box_prompt_is_in_pixels(self, scene: _Scene) -> None:
        _annotate(scene)

        scene.run(_params(objects=[_target()]))

        box = scene.inference.calls[0].keyframes[0].prompts.box
        assert (box.x, box.y, box.width, box.height) == (20, 30, 40, 40)

    def test_an_object_drawn_since_the_worker_opened_the_dataset_is_followed(self, scene: _Scene) -> None:
        # Another worker planned the job: this one holds the dataset as its last job left it.
        _annotate(scene, "bus", "r2")
        scene.run(_params(objects=[_target("bus", "r2")], output="boxes"))
        catalogue = catalogue_of(scene.library)
        opened = runner._open_dataset(catalogue, DATASET_ID)
        _annotate(scene)
        params = _params(objects=[_target()])
        [chunk] = scene.plan(params)
        runner._open_datasets[(catalogue, DATASET_ID)] = opened

        # Through the catalogue the cache holds the opened instance under.
        reader = runner._reader_for(
            catalogue, DATASET_ID, scene.media, job_id="job-1", history=scene.history.lookup("job-1")
        )
        result = scene.kind.process(reader, chunk.payload, params)

        assert scene.kind.outcome(result, chunk.payload, chunk.task_count).produced == 6

    def test_an_object_starting_later_joins_on_its_window(self, scene: _Scene) -> None:
        _annotate(scene, "car", "r1", 0)
        _annotate(scene, "van", "r1", 3)

        scene.run(_params(objects=[_target("car", "r1", 0), _target("van", "r1", 3)], window=3))

        calls = scene.inference.calls
        # The van's keyframe, frame 3, is in the second window: prompted there, on its own frame. Two
        # objects from then on, so two frames a call.
        assert [len(call.objects_ids) for call in calls] == [1, 2, 2, 2, 2]
        assert calls[1].frame_indexes == [0, 1]
        assert [mask.frame_index for mask in scene.masks("van")] == [4, 5, 6]
        assert [mask.frame_index for mask in scene.masks("car")] == [1, 2, 3, 4, 5, 6]

    def test_a_mask_answered_before_an_objects_keyframe_is_dropped(self, scene: _Scene) -> None:
        _annotate(scene, "car", "r1", 0)
        _annotate(scene, "van", "r1", 3)
        scene.inference.from_the_first_frame = True

        scene.run(_params(objects=[_target("car", "r1", 0), _target("van", "r1", 3)], window=3))

        assert [mask.frame_index for mask in scene.masks("van")] == [4, 5, 6]

    def test_a_stretch_no_object_is_followed_in_is_skipped_to_the_next_keyframe(self, scene: _Scene) -> None:
        _annotate(scene, "car", "r1", 0)
        _annotate(scene, "van", "r1", 5)
        # The car, track 1, is lost after frame 1: nothing is followed from frame 2 until the van's.
        scene.inference.lost_after_for = {1: 1}

        scene.run(_params(objects=[_target("car", "r1", 0), _target("van", "r1", 5)], window=3))

        assert [[Path(str(frame)).stem for frame in call.video] for call in scene.inference.calls] == [
            ["r1-0", "r1-1", "r1-2"],
            ["r1-5", "r1-6"],
        ]
        assert [mask.frame_index for mask in scene.masks("car")] == [1]
        assert [mask.frame_index for mask in scene.masks("van")] == [6]

    def test_an_object_lost_is_carried_no_further(self, scene: _Scene) -> None:
        _annotate(scene)
        scene.inference.lost_after = 2

        [outcome] = scene.run(_params(objects=[_target()], window=3))

        assert [mask.frame_index for mask in scene.masks()] == [1, 2]
        assert len(scene.inference.calls) == 2
        assert (outcome.produced, outcome.skipped) == (2, 4)

    def test_progress_counts_the_frames_each_window_took(self, scene: _Scene) -> None:
        _annotate(scene)
        progress = ChunkProgress(6)
        seen: list[int] = []
        scene.inference.on_call = lambda _call: seen.append(progress.done)

        scene.run(_params(objects=[_target()], window=3), progress=progress)

        assert (seen, progress.done) == ([0, 2, 4], 6)

    def test_a_cancellation_stops_the_video_between_two_windows_and_writes_nothing(self, scene: _Scene) -> None:
        _annotate(scene)
        progress = ChunkProgress(6)
        scene.inference.on_call = lambda call: progress.cancel() if call == 1 else None

        with pytest.raises(ChunkCancelled):
            scene.run(_params(objects=[_target()], window=3), progress=progress)

        assert len(scene.inference.calls) == 1
        assert scene.masks() == []


class TestFailures:
    def test_a_frame_out_of_reach_sends_the_video_to_quarantine(self, scene: _Scene) -> None:
        _annotate(scene)
        dataset = scene.dataset()
        [frame] = dataset.get_data("sequence_frames", ids=[_frame_id("r1", 4)])
        frame.uri = ""
        dataset.update_data("sequence_frames", [frame])

        [outcome] = scene.run(_params(objects=[_target()], window=3))

        # The video, named by its first frame as its annotations name it, its record and camera beside.
        [item] = outcome.quarantined
        assert (item.item_id, item.reason) == (_frame_id("r1", 0), FRAME_NOT_FOUND)
        assert (item.detail or {})["record_id"] == "r1" and (item.detail or {})["view"] == VIDEO
        assert (outcome.produced, outcome.skipped) == (0, 5)
        assert scene.masks() == []

    def test_a_refusal_sends_the_video_to_quarantine(self, scene: _Scene) -> None:
        _annotate(scene)
        scene.inference.status = 500

        [outcome] = scene.run(_params(objects=[_target()]))

        assert [item.reason for item in outcome.quarantined] == [REFUSED_BY_THE_SERVER]

    def test_an_inference_that_does_not_answer_hands_the_chunk_back(self, scene: _Scene) -> None:
        _annotate(scene)
        scene.inference.status = 503

        with pytest.raises(TransientError):
            scene.run(_params(objects=[_target()]))

    def test_a_call_the_server_timed_out_is_not_sent_again_at_once(
        self, scene: _Scene, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The replica goes on computing a call it timed out: a call sent again at once would only wait
        # behind it. The chunk goes back to the queue instead — through the real client's retries.
        _annotate(scene)
        params = _params(objects=[_target()])
        [chunk] = scene.plan(params)
        sent: list[str] = []

        def timed_out(_client: httpx.Client, method: str, url: Any, **_kwargs: Any) -> httpx.Response:
            sent.append(method)
            return httpx.Response(
                504, json={"detail": "Inference timed out after 600s."}, request=httpx.Request(method, url)
            )

        monkeypatch.setattr("pixano_worker.kinds.inference.SyncPixanoInferenceClient", SyncPixanoInferenceClient)
        monkeypatch.setattr(httpx.Client, "request", timed_out)
        reader = scene.reader(progress=ChunkProgress(chunk.task_count))

        with pytest.raises(TransientError):
            scene.kind.process(reader, chunk.payload, params)

        assert sent == ["POST"]


class TestWrite:
    def test_a_video_tracked_again_by_its_job_doubles_nothing(self, scene: _Scene) -> None:
        # Its worker died after it wrote, and a person accepted a mask before another tracked it again.
        _annotate(scene)
        scene.run(_params(objects=[_target()], output="both"))
        accepted = next(mask for mask in scene.masks() if mask.frame_index == 3)
        scene.dataset().update_data("masks", [accepted.model_copy(update={"review_status": "accepted"})])
        reviewed = scene.rows()

        scene.run(_params(objects=[_target()], output="both"))

        assert scene.rows() == reviewed

    def test_a_video_tracked_again_adds_only_the_frames_it_had_missed(self, scene: _Scene) -> None:
        # A model does not answer alike twice. A frame keeps its mask, whichever frames are found with it.
        _annotate(scene)
        scene.inference.missed = 3
        scene.run(_params(objects=[_target()], output="both"))
        first = scene.rows()
        scene.inference.missed = None

        scene.run(_params(objects=[_target()], output="both"))

        assert first < scene.rows()
        assert [mask.frame_index for mask in scene.masks()] == list(range(1, 7))
        assert [box.frame_index for box in scene.boxes()] == list(range(1, 7))

    def test_a_later_job_adds_its_own_track_beside(self, scene: _Scene) -> None:
        # With other parameters: asked the same, the model would not be asked again.
        _annotate(scene)
        scene.run(_params(objects=[_target()]))
        before = scene.rows()
        [first] = scene.tracklets()

        scene.run(_params(objects=[_target()], window=4), job_id="job-2")

        assert before < scene.rows()
        [other] = [tracklet for tracklet in scene.tracklets() if tracklet.id != first.id]
        assert [mask.frame_index for mask in scene.masks() if mask.tracklet_id == other.id] == list(range(1, 7))

    def test_no_tracklet_shares_its_identifier_with_a_mask(self, scene: _Scene) -> None:
        # The interface finds an annotation by its identifier, whatever its table.
        _annotate(scene)

        scene.run(_params(objects=[_target()]))

        [tracklet] = scene.tracklets()
        masks = scene.masks()
        assert masks and tracklet.id not in {mask.id for mask in masks}
        assert {mask.tracklet_id for mask in masks} == {tracklet.id}

    def test_a_frame_holding_a_persons_mask_gets_the_models_beside(self, scene: _Scene) -> None:
        _annotate(scene)
        _annotate(scene, frame_index=4, as_mask=True)
        before = scene.rows()

        scene.run(_params(objects=[_target()]))

        assert before < scene.rows()
        on_frame_4 = [mask for mask in scene.masks() if mask.frame_index == 4]
        assert sorted(mask.source_type for mask in on_frame_4) == ["human", "model"]
        assert [mask.frame_index for mask in scene.masks() if mask.source_type == "model"] == list(range(1, 7))

    def test_an_object_lost_at_once_gets_no_tracklet(self, scene: _Scene) -> None:
        # There is nothing for it to span.
        _annotate(scene)
        scene.inference.lost_after = 0

        scene.run(_params(objects=[_target()]))

        assert (scene.masks(), scene.tracklets()) == ([], [])

    def test_an_object_deleted_meanwhile_gets_nothing_and_loses_nothing(self, scene: _Scene) -> None:
        # Deleted through the application, which the worker's open handles do not see. What an earlier job
        # proposed is not this one's to clean, and the other object of the video gets its track.
        _annotate(scene, "car")
        _annotate(scene, "van")
        scene.run(_params(objects=[_target("car")], output="boxes"))
        params = _params(objects=[_target("car"), _target("van")], output="both")
        [chunk] = scene.plan(params)
        reader = scene.reader("job-2", ChunkProgress(chunk.task_count))
        result = scene.kind.process(reader, chunk.payload, params)
        scene.dataset().delete_data("entities", ["car"])
        before = scene.rows()

        scene.kind.write(
            runner._writer_for(catalogue_of(scene.library), DATASET_ID, scene.kind, "job-2", params),
            result,
            chunk.payload,
            params,
        )

        assert before < scene.rows()
        assert (len(scene.masks("car")), len(scene.boxes("car")), len(scene.tracklets("car"))) == (0, 6, 1)
        assert (len(scene.masks("van")), len(scene.boxes("van")), len(scene.tracklets("van"))) == (6, 6, 1)


class TestVideos:
    def test_an_object_is_followed_in_the_video_its_keyframe_is_in(self, scene: _Scene) -> None:
        _annotate(scene, "car", "r1", 2, view=BACK)

        [chunk] = scene.plan(_params(objects=[_target("car", "r1", 2)]))
        scene.run(_params(objects=[_target("car", "r1", 2)]))

        assert (chunk.payload["view"], chunk.task_count) == (BACK, BACK_FRAMES - 3)
        sent = {Path(str(frame)).stem for call in scene.inference.calls for frame in call.video}
        assert sent == {f"r1-{BACK}-{index}" for index in range(2, BACK_FRAMES)}
        assert [(mask.frame_id, mask.view_id) for mask in scene.masks()] == [
            (_frame_id("r1", index, BACK), _frame_id("r1", 0, BACK)) for index in range(3, BACK_FRAMES)
        ]

    def test_an_object_drawn_in_two_videos_is_followed_in_each(self, scene: _Scene) -> None:
        _annotate(scene, "car", "r1", 1)
        _annotate(scene, "car", "r1", 1, view=BACK)

        chunks = scene.plan(_params(objects=[_target("car", "r1", 1)]))
        scene.run(_params(objects=[_target("car", "r1", 1)]))

        assert sorted(chunk.payload["view"] for chunk in chunks) == [BACK, VIDEO]
        masks = scene.masks()
        assert sorted(mask.frame_id for mask in masks) == sorted(
            [_frame_id("r1", index) for index in range(2, 7)] + [_frame_id("r1", index, BACK) for index in range(2, 5)]
        )
        tracklets = scene.dataset().get_data("tracklets", where="entity_id = 'car'")
        assert sorted((tracklet.view_id, tracklet.end_timestep) for tracklet in tracklets) == sorted(
            [(_frame_id("r1", 0), 6), (_frame_id("r1", 0, BACK), 4)]
        )

    def test_with_none_named_each_video_an_object_is_annotated_in(self, scene: _Scene) -> None:
        _annotate(scene, "car", "r1", 3, view=BACK)

        [chunk] = scene.plan(_params())

        assert chunk.payload == {"record_id": "r1", "view": BACK, "objects": [{"entity_id": "car", "frame_index": 3}]}


class TestTrackAgain:
    @pytest.mark.parametrize("output", ["masks", "boxes"])
    def test_a_track_from_a_later_frame_adds_its_own_beside_the_first(self, scene: _Scene, output: str) -> None:
        _annotate(scene, frame_index=0)
        scene.run(_params(objects=[_target(frame_index=0)], output=output))
        # The model drifted on frame 3: a person draws the box there, then tracks again from it.
        _annotate(scene, frame_index=3)
        before = scene.rows()

        scene.run(_params(objects=[_target(frame_index=3)], output=output), job_id="job-2")

        # The person's box prompts, not what the model proposed on that frame, which stays.
        prompts = scene.inference.calls[-2].keyframes[0].prompts
        assert prompts.box is not None and prompts.mask is None
        assert before < scene.rows()
        followed = scene.masks() if output == "masks" else scene.boxes()
        assert [row.frame_index for row in followed] == [1, 2, 3, 4, 4, 5, 5, 6, 6]
        # Each track has its own tracklet, which spans what it proposed and nothing else.
        assert [
            (
                tracklet.start_timestep,
                tracklet.end_timestep,
                [row.frame_index for row in followed if row.tracklet_id == tracklet.id],
            )
            for tracklet in scene.tracklets()
        ] == [(1, 6, [1, 2, 3, 4, 5, 6]), (4, 6, [4, 5, 6])]

    @pytest.mark.parametrize("output", ["masks", "boxes"])
    def test_a_models_annotation_prompts_a_track_pointed_at_it(self, scene: _Scene, output: str) -> None:
        # Pointed at a frame where only a model's mask is, or only its box: it prompts, and stays.
        _annotate(scene, frame_index=0)
        scene.run(_params(objects=[_target(frame_index=0)], output=output))
        before = scene.rows()

        scene.run(_params(objects=[_target(frame_index=3)], output=output), job_id="job-2")

        prompts = scene.inference.calls[-2].keyframes[0].prompts
        assert (prompts.mask is None, prompts.box is None) == (output == "boxes", output == "masks")
        assert before < scene.rows()

    def test_of_several_models_masks_one_prompts_whatever_their_order_in_the_table(self, scene: _Scene) -> None:
        # Each job leaves its own on the frame. A video tracked again must be prompted alike.
        _annotate(scene, frame_index=0)
        for mask_id, drawn_at in (("z", 6), ("a", 3)):
            mask = CompressedRLE(
                id=mask_id,
                record_id="r1",
                entity_id="car",
                view_id=_frame_id("r1", 0),
                frame_index=3,
                source_type="model",
                review_status="pending",
                **_rle(_car(drawn_at)),
            )
            scene.dataset().add_data("masks", [mask])

        scene.run(_params(objects=[_target(frame_index=3)]))

        assert _left_of(scene.inference.calls[0].keyframes[0].prompts.mask) == _car(3)[0]

    def test_a_persons_box_prompts_before_a_models_mask_from_the_jobs_panel(self, scene: _Scene) -> None:
        _annotate(scene, frame_index=1)
        _annotate(scene, frame_index=1, as_mask=True, source_type="model", review_status="pending")

        scene.run(_params())

        prompts = scene.inference.calls[0].keyframes[0].prompts
        assert prompts.box is not None and prompts.mask is None


class TestWhatAnEarlierJobFollowed:
    """An object is not followed again from an annotation that prompted an earlier job (JOB-161)."""

    @pytest.mark.parametrize("as_mask", [False, True], ids=["from its box", "from its mask"])
    def test_an_object_followed_from_the_same_annotation_is_skipped(self, scene: _Scene, as_mask: bool) -> None:
        _annotate(scene, as_mask=as_mask)
        scene.run(_params(objects=[_target()]))
        before = scene.rows()
        scene.inference.calls.clear()

        # As the Jobs panel submits it: naming no object, it follows those a person annotated.
        [outcome] = scene.run(_params(), job_id="job-2")

        assert (outcome.produced, outcome.skipped, scene.inference.calls) == (0, 6, [])
        assert scene.rows() == before

    def test_the_frame_it_starts_from_is_not_read(self, scene: _Scene, monkeypatch: pytest.MonkeyPatch) -> None:
        # One that records no size is opened to place the box that prompts a track.
        _annotate(scene)
        [frame] = scene.dataset().get_data("sequence_frames", ids=[_frame_id("r1", 0)])
        scene.dataset().update_data("sequence_frames", [frame.model_copy(update={"width": 0, "height": 0})])
        [first] = scene.run(_params(objects=[_target()]))
        assert first.produced == 6
        monkeypatch.setattr(JobReader, "open_media", lambda *_args: pytest.fail("a frame was read"))

        [outcome] = scene.run(_params(objects=[_target()]), job_id="job-2")

        assert outcome.skipped == 6

    def test_a_box_moved_on_its_keyframe_starts_another_track(self, scene: _Scene) -> None:
        _annotate(scene)
        scene.run(_params(objects=[_target()]))
        before = {row for row in scene.rows() if row[0] != "bboxes"}
        [box] = scene.boxes(source_type="human")
        scene.dataset().update_data("bboxes", [box.model_copy(update={"coords": _normalized_xywh(_car(1))})])

        scene.run(_params(objects=[_target()]), job_id="job-2")

        assert before < scene.rows()
        assert [(tracklet.start_timestep, tracklet.end_timestep) for tracklet in scene.tracklets()] == [(1, 6)] * 2

    def test_a_mask_redrawn_on_its_keyframe_starts_another_track(self, scene: _Scene) -> None:
        _annotate(scene, as_mask=True)
        scene.run(_params(objects=[_target()]))
        [mask] = [mask for mask in scene.masks() if mask.source_type == "human"]
        scene.dataset().update_data("masks", [mask.model_copy(update=_rle(_car(1)))])
        scene.inference.calls.clear()

        scene.run(_params(objects=[_target()]), job_id="job-2")

        assert [call.keyframes[0].prompts.mask is not None for call in scene.inference.calls[:1]] == [True]
        assert len(scene.tracklets()) == 2

    def test_a_mask_drawn_over_the_box_it_was_followed_from_starts_another_track(self, scene: _Scene) -> None:
        """A person's mask prompts before a box: the track starts from what an earlier job was not asked about."""
        _annotate(scene)
        scene.run(_params(objects=[_target()]))
        _annotate(scene, as_mask=True)
        scene.inference.calls.clear()

        scene.run(_params(objects=[_target()]), job_id="job-2")

        assert [call.keyframes[0].prompts.mask is not None for call in scene.inference.calls[:1]] == [True]
        assert len(scene.tracklets()) == 2

    def test_an_object_drawn_in_another_video_of_its_record_is_followed_there(self, scene: _Scene) -> None:
        """At the same place, on the same frame: what is asked is about a video."""
        _annotate(scene, "car", "r1", 1)
        scene.run(_params())
        _annotate(scene, "car", "r1", 1, view=BACK)

        scene.run(_params(), job_id="job-2")

        assert sorted(tracklet.view_id for tracklet in scene.tracklets()) == sorted(
            [_frame_id("r1", 0), _frame_id("r1", 0, BACK)]
        )

    def test_an_object_drawn_at_the_same_place_on_another_frame_is_followed_from_there(self, scene: _Scene) -> None:
        # A parked car.
        _annotate(scene)
        _annotate(scene, frame_index=3)
        first, second = scene.boxes(source_type="human")
        scene.dataset().update_data("bboxes", [second.model_copy(update={"coords": first.coords})])
        scene.run(_params(objects=[_target()]))

        scene.run(_params(objects=[_target(frame_index=3)]), job_id="job-2")

        assert [(tracklet.start_timestep, tracklet.end_timestep) for tracklet in scene.tracklets()] == [(1, 6), (4, 6)]

    def test_the_other_objects_of_the_video_are_followed(self, scene: _Scene) -> None:
        # The van is drawn after the car was followed: the second job follows it alone, from its keyframe.
        _annotate(scene, "car")
        scene.run(_params(objects=[_target("car")]))
        before = scene.rows()
        _annotate(scene, "van", frame_index=3)
        scene.inference.calls.clear()

        [outcome] = scene.run(_params(), job_id="job-2")

        assert {len(call.objects_ids) for call in scene.inference.calls} == {1}
        assert before < scene.rows()
        assert (len(scene.tracklets("car")), [mask.frame_index for mask in scene.masks("van")]) == (1, [4, 5, 6])
        assert (outcome.produced, outcome.skipped) == (3, 3)

    def test_an_object_the_model_lost_at_once_is_not_followed_again(self, scene: _Scene) -> None:
        # It left nothing to tell.
        _annotate(scene)
        scene.inference.lost_after = 0
        scene.run(_params(objects=[_target()]))
        scene.inference.calls.clear()

        scene.run(_params(objects=[_target()]), job_id="job-2")

        assert (scene.inference.calls, scene.tracklets()) == ([], [])

    def test_an_object_left_with_nothing_to_prompt_it_is_listed(self, scene: _Scene) -> None:
        """Its annotation was deleted once the video was planned: skipped, it was processed all the same (JOB-161)."""
        _annotate(scene)
        params = _params(objects=[_target()])
        [chunk] = scene.plan(params)
        [box] = scene.boxes(source_type="human")
        scene.dataset().delete_data("bboxes", [box.id])
        writer = runner._writer_for(catalogue_of(scene.library), DATASET_ID, scene.kind, "job-1", params)

        result = scene.kind.process(scene.reader(), chunk.payload, params)
        scene.kind.write(writer, result, chunk.payload, params)

        assert (scene.kind.outcome(result, chunk.payload, chunk.task_count).skipped, scene.inference.calls) == (6, [])
        assert writer.listed is not None
        assert list(writer.listed.requests.values()) == [("r1", f"r1:{VIDEO}:car")]

    def test_a_video_in_quarantine_is_tracked_again(self, scene: _Scene) -> None:
        _annotate(scene)
        scene.inference.status = 500
        [first] = scene.run(_params(objects=[_target()]))
        assert len(first.quarantined) == 1
        scene.inference.status = None

        [outcome] = scene.run(_params(objects=[_target()]), job_id="job-2")

        assert (outcome.produced, outcome.quarantined) == (6, [])


class TestBoxes:
    """Asked for, the box around the model's mask on each frame, by the masks' rules, in the table of boxes."""

    def test_boxes_alone_go_around_the_masks_after_the_keyframe_and_no_mask_is_written(self, scene: _Scene) -> None:
        _annotate(scene)

        [outcome] = scene.run(_params(objects=[_target()], output="boxes"))

        boxes = scene.boxes()
        assert [box.frame_index for box in boxes] == list(range(1, 7))
        for box in boxes:
            assert box.coords == pytest.approx(_normalized_xywh(_car(box.frame_index)))
        assert scene.masks() == []
        assert (outcome.produced, outcome.skipped) == (6, 0)

    def test_the_boxes_sit_on_their_frames_of_the_video_pending_review(self, scene: _Scene) -> None:
        _annotate(scene)

        scene.run(_params(objects=[_target()], output="boxes"))

        box = scene.boxes()[0]
        assert (box.view_id, box.frame_id, box.record_id) == (_frame_id("r1", 0), _frame_id("r1", 1), "r1")
        assert (box.format, box.is_normalized, box.confidence) == ("xywh", True, -1.0)
        assert (box.source_type, box.source_name, box.review_status) == ("model", "tracking", "pending")
        assert json.loads(box.source_metadata)["params"]["output"] == "boxes"

    def test_masks_by_default_write_no_box(self, scene: _Scene) -> None:
        _annotate(scene)

        scene.run(_params(objects=[_target()]))

        assert scene.boxes() == []
        assert len(scene.masks()) == 6

    def test_both_write_a_mask_and_the_box_around_it_on_each_frame(self, scene: _Scene) -> None:
        _annotate(scene)

        [outcome] = scene.run(_params(objects=[_target()], output="both"))

        masks, boxes = scene.masks(), scene.boxes()
        assert [mask.frame_index for mask in masks] == [box.frame_index for box in boxes] == list(range(1, 7))
        for mask, box in zip(masks, boxes, strict=True):
            assert box.coords[0] == pytest.approx(_left_of(mask) / WIDTH)
        assert (outcome.produced, outcome.skipped) == (6, 0)

    def test_a_frame_holding_a_mask_and_its_box_counts_once(self, scene: _Scene) -> None:
        # Lost after frame 3: counted twice, the three frames tracked would read as the six.
        _annotate(scene)
        scene.inference.lost_after = 3

        [outcome] = scene.run(_params(objects=[_target()], output="both"))

        assert (outcome.produced, outcome.skipped) == (3, 3)

    def test_one_tracklet_spans_the_boxes_and_no_identifier_is_shared(self, scene: _Scene) -> None:
        # The interface finds an annotation by its identifier, whatever its table.
        _annotate(scene, frame_index=2)

        scene.run(_params(objects=[_target(frame_index=2)], output="both"))

        [tracklet] = scene.tracklets()
        assert (tracklet.start_timestep, tracklet.end_timestep) == (3, 6)
        masks, boxes = scene.masks(), scene.boxes()
        assert {row.tracklet_id for row in masks + boxes} == {tracklet.id}
        identifiers = [tracklet.id, *(mask.id for mask in masks), *(box.id for box in boxes)]
        assert len(set(identifiers)) == len(identifiers)

    def test_boxes_alone_need_no_table_of_masks(self, boxes_only: _Scene) -> None:
        _annotate(boxes_only)

        boxes_only.run(_params(objects=[_target()], output="boxes"))

        assert "masks" not in boxes_only.dataset().info.tables
        assert [box.frame_index for box in boxes_only.boxes()] == list(range(1, 7))
        [tracklet] = boxes_only.tracklets()
        assert (tracklet.start_timestep, tracklet.end_timestep) == (1, 6)

    @pytest.mark.parametrize("output", ["boxes", "both"])
    def test_a_dataset_without_a_table_of_boxes_is_refused_when_they_are_asked_for(
        self, masks_only: _Scene, output: str
    ) -> None:
        """No job makes a table (JOB-162)."""
        _annotate(masks_only, as_mask=True)

        with pytest.raises(ValueError, match="no 'bboxes' table to write tracks into"):
            masks_only.run(_params(objects=[_target()], output=output))

    def test_one_without_a_table_of_masks_is_refused_when_they_are(self, boxes_only: _Scene) -> None:
        _annotate(boxes_only)

        with pytest.raises(ValueError, match="no 'masks' table to write tracks into"):
            boxes_only.run(_params(objects=[_target()]))

    def test_a_frame_holding_a_persons_box_gets_the_models_beside(self, scene: _Scene) -> None:
        _annotate(scene)
        _annotate(scene, frame_index=4)
        before = scene.rows()

        scene.run(_params(objects=[_target()], output="boxes"))

        assert before < scene.rows()
        assert [box.frame_index for box in scene.boxes()] == list(range(1, 7))

    @pytest.mark.parametrize(("first", "second"), [("masks", "boxes"), ("boxes", "masks")])
    def test_a_job_for_the_other_output_adds_its_own_track(self, scene: _Scene, first: str, second: str) -> None:
        _annotate(scene)
        scene.inference.lost_after = 3
        scene.run(_params(objects=[_target()], output=first))
        before = scene.rows()
        scene.inference.lost_after = None

        scene.run(_params(objects=[_target()], output=second), job_id="job-2")

        assert before < scene.rows()
        assert [(tracklet.start_timestep, tracklet.end_timestep) for tracklet in scene.tracklets()] == [(1, 3), (1, 6)]
