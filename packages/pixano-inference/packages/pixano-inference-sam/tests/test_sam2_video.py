# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

from __future__ import annotations

import io
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import numpy as np
import pixano_inference_torch
import pytest
import torch
from PIL import Image
from pixano_inference_sam.video import Sam2VideoModel

from pixano_inference.configs import ModelDeploymentConfig
from pixano_inference.models.tracking import TrackingInput
from pixano_inference.schemas import ImageRead
from pixano_inference.utils.media_security import MediaPolicy


def _mask(*rows: list[int]) -> np.ndarray:
    """A ``(1, H, W)`` boolean mask, the shape SAM2 yields for one object."""
    return np.array([rows], dtype=bool)


def test_build_output_groups_the_masks_by_frame():
    # Backward propagation: frames arrive in decreasing order, and object 5 is prompted first.
    video_segments = {
        1: {5: _mask([1, 1], [0, 0]), 2: _mask([0, 0], [0, 1])},
        0: {5: _mask([1, 0], [0, 0]), 2: _mask([0, 0], [0, 0])},
    }

    output = Sam2VideoModel._build_output(video_segments)

    assert [frame.frame_index for frame in output.frames] == [1, 0]
    assert [[tracked.track_id for tracked in frame.objects] for frame in output.frames] == [[5, 2], [5, 2]]
    first = output.frames[0].objects[0]
    assert first.box is None and first.score is None
    np.testing.assert_array_equal(first.mask.to_mask(), np.array([[1, 1], [0, 0]], dtype=np.uint8))
    # An object that is not visible in a frame keeps its place, with an empty mask.
    assert output.frames[1].objects[1].mask.to_mask().sum() == 0
    assert {track_id: [index for index, _ in track] for track_id, track in output.tracks().items()} == {
        5: [0, 1],
        2: [0, 1],
    }


def test_predict_rejects_a_prompt_free_request():
    model = Sam2VideoModel(
        ModelDeploymentConfig(name="sam2-video", capability="tracking", model_class="Sam2VideoModel")
    )

    with pytest.raises(ValueError, match="tracks prompted objects"):
        model.predict(TrackingInput(video=[b"frame"]))


# --- The frames that SAM2 reads: value images in gray, ordinary images as with 0.7.1 -------------


def _npy(array: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, array, allow_pickle=False)
    return buffer.getvalue()


def _encoded(image: Image.Image, image_format: str) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=image_format)
    return buffer.getvalue()


def _photo() -> Image.Image:
    rows, columns = np.mgrid[0:12, 0:16]
    pixels = np.stack([rows * 9 % 256, columns * 13 % 256, (rows + columns) * 5 % 256], axis=-1)
    return Image.fromarray(pixels.astype(np.uint8))


def _gray(levels: list[list[int]]) -> np.ndarray:
    """The pixels of the RGB image of gray levels that a model made for photos reads."""
    return np.repeat(np.array(levels, dtype=np.uint8)[..., None], 3, axis=-1)


DEPTH_VALUES = {"modality": "depth", "dtype": "uint16", "unit": "mm"}
# A frame taken before the sensor starts, then two frames of a depth map in millimeters.
CONSTANT = np.full((2, 2), 7, dtype=np.uint16)
FIRST = np.array([[0, 1000], [2000, 3000]], dtype=np.uint16)
LATER = np.array([[500, 500], [1000, 1000]], dtype=np.uint16)


class FakeVideoPredictor:
    """Stands in for SAM2's video predictor: it takes the prompt of each object, and masks nothing."""

    image_size = 4

    def __init__(self) -> None:
        self.device = torch.device("cpu")

    def _get_image_feature(self, inference_state: dict[str, Any], frame_idx: int, batch_size: int) -> None:
        pass

    def add_new_points_or_box(self, inference_state, frame_idx, obj_id, points=None, labels=None, box=None):
        height, width = inference_state["video_height"], inference_state["video_width"]
        return frame_idx, [obj_id], torch.zeros(1, 1, height, width)


@pytest.fixture
def video_model(monkeypatch: pytest.MonkeyPatch) -> tuple[Sam2VideoModel, list[Image.Image]]:
    """The video model on a fake predictor, and the images of the frames that it turns into tensors."""
    model = Sam2VideoModel(
        ModelDeploymentConfig(name="sam2-video", capability="tracking", model_class="Sam2VideoModel")
    )
    model._predictor = FakeVideoPredictor()
    model._torch_dtype = torch.float32
    monkeypatch.setattr(torch, "inference_mode", lambda: nullcontext())
    monkeypatch.setattr(torch, "autocast", lambda *args, **kwargs: nullcontext())

    frames: list[Image.Image] = []
    to_tensor = pixano_inference_torch.convert_image_pil_to_tensor

    def recording(image, device, size=None):
        frames.append(image)
        return to_tensor(image=image, device=device, size=size)

    monkeypatch.setattr(pixano_inference_torch, "convert_image_pil_to_tensor", recording)
    return model, frames


@pytest.fixture
def media_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A media policy that takes local paths under ``tmp_path``."""
    monkeypatch.setattr(
        "pixano_inference.utils.media_security._ACTIVE_POLICY", MediaPolicy(media_roots=(tmp_path.resolve(),))
    )
    return tmp_path


def _prompted(video, **fields) -> TrackingInput:
    return TrackingInput(
        video=video, objects_ids=[1], frame_indexes=[0], points=[[[0, 0]]], labels=[[1]], propagate=False, **fields
    )


def test_value_frames_reach_sam2_in_gray_on_the_range_of_their_first_frame_of_two_values(video_model):
    model, frames = video_model

    output = model.predict(_prompted([_npy(CONSTANT), _npy(FIRST), _npy(LATER)], pixel_values=DEPTH_VALUES))

    # The constant frame on its own range (7 to 8), every frame from the first of two values on 0 to 3000.
    for frame, levels in zip(frames, [[[0, 0], [0, 0]], [[0, 85], [170, 255]], [[43, 43], [85, 85]]], strict=True):
        assert frame.mode == "RGB"
        np.testing.assert_array_equal(np.asarray(frame), _gray(levels))
    assert output.range == (0, 3000)
    assert output.media == [
        ImageRead(range=(7, 8), width=2, height=2),
        ImageRead(range=(0, 3000), width=2, height=2),
        ImageRead(range=(0, 3000), width=2, height=2),
    ]


def test_value_frames_reach_sam2_in_gray_on_the_range_of_the_call(video_model):
    model, frames = video_model

    output = model.predict(_prompted([_npy(CONSTANT), _npy(FIRST)], pixel_values=DEPTH_VALUES, range=[1000, 3000]))

    np.testing.assert_array_equal(np.asarray(frames[0]), _gray([[0, 0], [0, 0]]))
    np.testing.assert_array_equal(np.asarray(frames[1]), _gray([[0, 0], [128, 255]]))
    assert output.model_dump(mode="json")["range"] == [1000, 3000]


def test_ordinary_frames_reach_sam2_as_with_0_7_1(video_model):
    model, frames = video_model
    payloads = [_encoded(_photo(), "JPEG"), _encoded(_photo(), "PNG")]

    output = model.predict(_prompted(payloads, pixel_values=DEPTH_VALUES))

    for frame, payload in zip(frames, payloads, strict=True):
        assert frame.tobytes() == Image.open(io.BytesIO(payload)).convert("RGB").tobytes()
    assert output.range is None
    assert output.media == [ImageRead(), ImageRead()]


def test_a_folder_of_value_images_has_them_as_frames(video_model, media_root: Path):
    model, frames = video_model
    (media_root / "00001.npy").write_bytes(_npy(LATER))
    (media_root / "00000.npy").write_bytes(_npy(FIRST))

    output = model.predict(_prompted(str(media_root)))

    np.testing.assert_array_equal(np.asarray(frames[0]), _gray([[0, 85], [170, 255]]))
    np.testing.assert_array_equal(np.asarray(frames[1]), _gray([[43, 43], [85, 85]]))
    assert output.range == (0, 3000)


def test_a_folder_of_jpeg_frames_leaves_its_value_images_out(video_model, media_root: Path):
    model, frames = video_model
    photo = _encoded(_photo(), "JPEG")
    (media_root / "00000.jpg").write_bytes(photo)
    (media_root / "00000.npy").write_bytes(_npy(FIRST))

    output = model.predict(_prompted(str(media_root)))

    (frame,) = frames
    assert frame.tobytes() == Image.open(io.BytesIO(photo)).convert("RGB").tobytes()
    assert output.media == [ImageRead()]


def test_the_frames_of_a_folder_are_its_jpg_files_at_any_depth_as_before_value_images(video_model, media_root: Path):
    model, frames = video_model
    colors = {"b/00001.jpg": (200, 0, 0), "00000.jpg": (0, 200, 0), "00002.JPG": (0, 0, 200), "00003.png": (9, 9, 9)}
    for name, color in colors.items():
        (media_root / name).parent.mkdir(exist_ok=True)
        (media_root / name).write_bytes(_encoded(Image.new("RGB", (4, 4), color), "PNG"))

    model.predict(_prompted(str(media_root)))

    # What ``**/*.jpg`` took: neither the .JPG nor the .png file.
    assert [frame.getpixel((0, 0)) for frame in frames] == [(0, 200, 0), (200, 0, 0)]


def test_a_folder_with_a_npy_and_a_tif_of_one_name_cannot_be_read(video_model, media_root: Path):
    model, _ = video_model
    (media_root / "00000.npy").write_bytes(_npy(FIRST))
    (media_root / "00000.tif").write_bytes(b"")

    with pytest.raises(ValueError, match="two files for the frame"):
        model.predict(_prompted(str(media_root)))


def _png(array: np.ndarray) -> bytes:
    """A gray PNG of an array: of 16 bits for ``uint16``, of 8 bits for ``uint8``."""
    return _encoded(Image.fromarray(array), "PNG")


def test_a_folder_of_16_bit_pngs_has_them_as_frames_at_any_depth(video_model, media_root: Path):
    model, frames = video_model
    (media_root / "b").mkdir()
    (media_root / "b" / "00001.png").write_bytes(_png(LATER))
    (media_root / "00000.png").write_bytes(_png(FIRST))

    output = model.predict(_prompted(str(media_root), pixel_values=DEPTH_VALUES))

    np.testing.assert_array_equal(np.asarray(frames[0]), _gray([[0, 85], [170, 255]]))
    np.testing.assert_array_equal(np.asarray(frames[1]), _gray([[43, 43], [85, 85]]))
    assert output.range == (0, 3000)
    assert output.media == [ImageRead(range=(0, 3000), width=2, height=2)] * 2


def test_a_png_and_a_npy_of_one_name_have_the_png_as_their_frame(video_model, media_root: Path):
    """The .npy is left out because the folder holds PNGs, and the PNG, a value image, is the frame."""
    model, frames = video_model
    (media_root / "00000.png").write_bytes(_png(FIRST))
    (media_root / "00000.npy").write_bytes(_npy(LATER))

    output = model.predict(_prompted(str(media_root)))

    (frame,) = frames
    np.testing.assert_array_equal(np.asarray(frame), _gray([[0, 85], [170, 255]]))
    assert output.media == [ImageRead(range=(0, 3000), width=2, height=2)]


def test_a_gray_8_bit_png_is_a_frame_only_where_the_call_declares_uint8(video_model, media_root: Path):
    model, frames = video_model
    (media_root / "00000.png").write_bytes(_png(np.array([[10, 20], [30, 40]], dtype=np.uint8)))

    for undeclared in [None, DEPTH_VALUES]:
        with pytest.raises(RuntimeError, match="No video frames provided"):
            model.predict(_prompted(str(media_root), pixel_values=undeclared))
    output = model.predict(_prompted(str(media_root), pixel_values={"modality": "mask", "dtype": "uint8"}))

    (frame,) = frames
    np.testing.assert_array_equal(np.asarray(frame), _gray([[0, 85], [170, 255]]))
    assert output.range == (10, 40)


def test_a_folder_of_ordinary_pngs_gives_no_frame_as_with_0_7_1(video_model, media_root: Path):
    model, frames = video_model
    (media_root / "00000.png").write_bytes(_encoded(_photo(), "PNG"))
    (media_root / "00001.png").write_bytes(_png(np.full((2, 2), 9, dtype=np.uint8)))
    (media_root / "00000.npy").write_bytes(_npy(FIRST))  # left out beside the PNGs

    with pytest.raises(RuntimeError, match="No video frames provided"):
        model.predict(_prompted(str(media_root), pixel_values=DEPTH_VALUES))
    assert frames == []
