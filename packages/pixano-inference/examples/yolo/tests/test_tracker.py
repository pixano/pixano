# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Tests for YOLOByteTrackModel with a fake ultralytics model (no weights, no network)."""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest
from PIL import Image
from pixano_yolo import YOLOByteTrackModel

from pixano_inference.configs import ModelDeploymentConfig
from pixano_inference.models.tracking import TrackingInput
from pixano_inference.schemas import ImageRead
from pixano_inference.utils.media_security import MediaPolicy


class _Tensor:
    """Stands in for a torch tensor: ``.cpu().numpy()``."""

    def __init__(self, values) -> None:
        self._values = np.asarray(values, dtype=np.float32)

    def cpu(self) -> _Tensor:
        return self

    def numpy(self) -> np.ndarray:
        return self._values


class _Boxes:
    def __init__(self, tracks: list[tuple[int, list[float], float, int]] | None) -> None:
        tracks = tracks or []
        # ultralytics leaves ``id`` to None when the tracker returns no track for the frame.
        self.id = _Tensor([t[0] for t in tracks]) if tracks else None
        self.xyxy = _Tensor([t[1] for t in tracks])
        self.conf = _Tensor([t[2] for t in tracks])
        self.cls = _Tensor([t[3] for t in tracks])


class _Result:
    names = {0: "person", 2: "car"}

    def __init__(self, tracks: list[tuple[int, list[float], float, int]] | None) -> None:
        self.boxes = _Boxes(tracks)


class FakeYOLO:
    """Records the ``track`` calls and replays one prepared result per frame."""

    names = _Result.names

    def __init__(self, per_frame: list[list[tuple[int, list[float], float, int]] | None]) -> None:
        self._results = [_Result(tracks) for tracks in per_frame]
        self.calls: list[dict] = []
        self.images: list[Image.Image] = []

    def track(self, source=None, persist=False, stream=False, **options):
        call = {"persist": persist, "stream": stream, **options}
        if stream:
            call["source_existed"] = Path(source).is_file()
            call["source_name"] = Path(source).name
            self.calls.append(call)
            return iter(self._results)
        self.calls.append(call)
        self.images.append(source)
        return [self._results[len(self.calls) - 1]]


def _frame() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (64, 48), (120, 120, 120)).save(buffer, format="PNG")
    return buffer.getvalue()


def _model(per_frame) -> tuple[YOLOByteTrackModel, FakeYOLO]:
    model = YOLOByteTrackModel(
        ModelDeploymentConfig(name="yolo-bytetrack", capability="tracking", model_class="YOLOByteTrackModel")
    )
    fake = FakeYOLO(per_frame)
    model._model = fake
    return model, fake


def test_each_frame_lists_its_tracks_with_box_score_and_class():
    model, _ = _model(
        [
            [(1, [10, 20, 30, 40], 0.9, 0), (2, [50, 60, 70.26, 80], 0.6, 2)],
            [(1, [12, 20, 32, 40], 0.8, 0)],
        ]
    )

    output = model.predict(TrackingInput(video=[_frame(), _frame()]))

    assert [frame.frame_index for frame in output.frames] == [0, 1]
    first, second = output.frames[0].objects
    assert (first.track_id, first.class_name, first.box) == (1, "person", [10.0, 20.0, 30.0, 40.0])
    assert first.score == pytest.approx(0.9)
    assert (second.track_id, second.class_name, second.box) == (2, "car", [50.0, 60.0, 70.3, 80.0])
    assert first.mask is None
    assert [tracked.track_id for tracked in output.frames[1].objects] == [1]
    # The same result read as trajectories: track 1 lives on both frames, track 2 on the first.
    assert {track_id: [index for index, _ in track] for track_id, track in output.tracks().items()} == {
        1: [0, 1],
        2: [0],
    }


def test_one_tracker_per_request_started_on_the_first_frame():
    model, fake = _model([None, None, None])

    model.predict(TrackingInput(video=[_frame(), _frame(), _frame()]))

    # persist=False starts fresh trackers (IDs restart at 1); persist=True continues the sequence.
    assert [call["persist"] for call in fake.calls] == [False, True, True]
    assert all(call["tracker"] == "bytetrack.yaml" and call["verbose"] is False for call in fake.calls)
    # No class filter and no confidence floor unless the request asks for them.
    assert all("classes" not in call and "conf" not in call for call in fake.calls)


def test_a_frame_where_nothing_is_tracked_has_no_object():
    model, _ = _model([[(1, [10, 20, 30, 40], 0.9, 0)], None])

    output = model.predict(TrackingInput(video=[_frame(), _frame()]))

    assert [len(frame.objects) for frame in output.frames] == [1, 0]


@pytest.mark.parametrize(("classes", "expected"), [(["car", "person"], [2, 0]), ("person", [0])])
def test_class_names_and_threshold_reach_the_detector(classes, expected):
    model, fake = _model([None])

    model.predict(TrackingInput(video=[_frame()], classes=classes, box_threshold=0.4))

    assert fake.calls[0]["classes"] == expected
    assert fake.calls[0]["conf"] == 0.4


def test_unknown_class_is_rejected():
    model, fake = _model([None])

    with pytest.raises(ValueError, match=r"Unknown class name\(s\) \['unicorn'\]"):
        model.predict(TrackingInput(video=[_frame()], classes=["person", "unicorn"]))
    assert fake.calls == []


def test_a_prompted_request_is_rejected():
    model, fake = _model([None])
    prompted = TrackingInput(
        video=[_frame()],
        objects_ids=[1],
        frame_indexes=[0],
        keyframes=[{"frame_index": 0, "points": [{"x": 3, "y": 4, "label": 1}]}],
    )

    with pytest.raises(ValueError, match="tracks by detection"):
        model.predict(prompted)
    assert fake.calls == []


def test_a_single_video_is_streamed_from_a_file():
    model, fake = _model([[(1, [10, 20, 30, 40], 0.9, 0)], [(1, [11, 20, 31, 40], 0.9, 0)]])

    output = model.predict(TrackingInput(video=b"not-really-mp4-bytes"))

    assert [frame.frame_index for frame in output.frames] == [0, 1]
    (call,) = fake.calls
    assert call["stream"] is True and call["persist"] is False
    assert call["source_existed"] and call["source_name"] == "video.mp4"


# --- The frames that YOLO reads: value images in gray, ordinary images as with 0.7.1 --------------


def _npy(array: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, array, allow_pickle=False)
    return buffer.getvalue()


def _png(array: np.ndarray) -> bytes:
    """A PNG of an array: a 16-bit gray PNG for ``uint16`` numbers."""
    buffer = io.BytesIO()
    Image.fromarray(array).save(buffer, format="PNG")
    return buffer.getvalue()


def _photo(image_format: str) -> bytes:
    rows, columns = np.mgrid[0:12, 0:16]
    pixels = np.stack([rows * 9 % 256, columns * 13 % 256, (rows + columns) * 5 % 256], axis=-1)
    buffer = io.BytesIO()
    Image.fromarray(pixels.astype(np.uint8)).save(buffer, format=image_format)
    return buffer.getvalue()


def _gray(levels: list[list[int]]) -> np.ndarray:
    """The pixels of the RGB image of gray levels that a model made for photos reads."""
    return np.repeat(np.array(levels, dtype=np.uint8)[..., None], 3, axis=-1)


DEPTH_VALUES = {"modality": "depth", "dtype": "uint16", "unit": "mm"}
# A frame taken before the sensor starts, then two frames of a depth map in millimeters.
CONSTANT = np.full((2, 2), 7, dtype=np.uint16)
FIRST = np.array([[0, 1000], [2000, 3000]], dtype=np.uint16)
LATER = np.array([[500, 500], [1000, 1000]], dtype=np.uint16)


@pytest.fixture
def media_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A media policy that takes local paths under ``tmp_path``."""
    monkeypatch.setattr(
        "pixano_inference.utils.media_security._ACTIVE_POLICY", MediaPolicy(media_roots=(tmp_path.resolve(),))
    )
    return tmp_path


def test_value_frames_reach_yolo_in_gray_on_the_range_of_their_first_frame_of_two_values():
    model, fake = _model([None, None, None])

    output = model.predict(TrackingInput(video=[_npy(CONSTANT), _png(FIRST), _npy(LATER)], pixel_values=DEPTH_VALUES))

    # The constant frame on its own range (7 to 8), every frame from the first of two values on 0 to 3000.
    for image, levels in zip(
        fake.images, [[[0, 0], [0, 0]], [[0, 85], [170, 255]], [[43, 43], [85, 85]]], strict=True
    ):
        assert image.mode == "RGB"
        np.testing.assert_array_equal(np.asarray(image), _gray(levels))
    assert output.range == (0, 3000)
    assert output.media == [
        ImageRead(range=(7, 8), width=2, height=2),
        ImageRead(range=(0, 3000), width=2, height=2),
        ImageRead(range=(0, 3000), width=2, height=2),
    ]


def test_value_frames_reach_yolo_in_gray_on_the_range_of_the_call():
    model, fake = _model([None, None])

    output = model.predict(TrackingInput(video=[_npy(CONSTANT), _npy(FIRST)], range=["1000", "3000"]))

    np.testing.assert_array_equal(np.asarray(fake.images[0]), _gray([[0, 0], [0, 0]]))
    np.testing.assert_array_equal(np.asarray(fake.images[1]), _gray([[0, 0], [128, 255]]))
    assert output.model_dump(mode="json")["range"] == [1000, 3000]


def test_ordinary_frames_reach_yolo_as_with_0_7_1():
    model, fake = _model([None, None])
    payloads = [_photo("JPEG"), _photo("PNG")]

    output = model.predict(TrackingInput(video=payloads, pixel_values=DEPTH_VALUES, range=[0, 10]))

    for image, payload in zip(fake.images, payloads, strict=True):
        assert image.tobytes() == Image.open(io.BytesIO(payload)).convert("RGB").tobytes()
    assert output.media == [ImageRead(), ImageRead()]


def test_a_folder_of_value_images_has_them_as_frames(media_root: Path):
    model, fake = _model([None, None])
    (media_root / "00001.npy").write_bytes(_npy(LATER))
    (media_root / "00000.npy").write_bytes(_npy(FIRST))

    output = model.predict(TrackingInput(video=str(media_root)))

    np.testing.assert_array_equal(np.asarray(fake.images[0]), _gray([[0, 85], [170, 255]]))
    np.testing.assert_array_equal(np.asarray(fake.images[1]), _gray([[43, 43], [85, 85]]))
    assert output.range == (0, 3000)


def test_a_folder_of_ordinary_frames_leaves_its_value_images_out(media_root: Path):
    model, fake = _model([None, None])
    payloads = [_photo("PNG"), _photo("JPEG")]
    (media_root / "00000.png").write_bytes(payloads[0])
    (media_root / "00001.jpg").write_bytes(payloads[1])
    (media_root / "00002.npy").write_bytes(_npy(FIRST))

    output = model.predict(TrackingInput(video=str(media_root)))

    assert [image.tobytes() for image in fake.images] == [
        Image.open(io.BytesIO(payload)).convert("RGB").tobytes() for payload in payloads
    ]
    assert output.media == [ImageRead(), ImageRead()]


def test_a_folder_with_a_npy_and_a_tif_of_one_name_cannot_be_read(media_root: Path):
    model, fake = _model([None])
    (media_root / "00000.npy").write_bytes(_npy(FIRST))
    (media_root / "00000.tif").write_bytes(b"")

    with pytest.raises(ValueError, match="two files for the frame"):
        model.predict(TrackingInput(video=str(media_root)))
    assert fake.calls == []
