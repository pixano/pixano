# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""SAM2 video tracking model."""

from __future__ import annotations

import gc
import logging
from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
from pixano_inference_torch import resolve_device, resolve_torch_dtype

from pixano_inference.configs import ModelDeploymentConfig
from pixano_inference.models.registry import register_model
from pixano_inference.models.tracking import (
    TrackedFrame,
    TrackedObject,
    TrackingInput,
    TrackingInterface,
    TrackingKeyframe,
    TrackingModel,
    TrackingOutput,
)
from pixano_inference.schemas import PixelValues
from pixano_inference.utils.media import FRAME_VALUE_SUFFIXES, VideoReader, list_frames
from pixano_inference.utils.media_security import resolve_local_path
from pixano_inference.utils.value_images import probe_value_image

from ._deps import assert_sam2_installed
from ._prompts import validate_prompts


logger = logging.getLogger(__name__)


def _frames_of(folder: Path, pixel_values: PixelValues | None = None) -> list[Path]:
    """The frames of a folder given as a video, sorted by path.

    Its ``.jpg`` files, at any depth, as SAM2 reads them and as ``**/*.jpg`` took them before value
    images. A folder that holds none has as frames its ``.png`` files, at any depth, that are value
    images: of more than 8 bits, or gray ones of 8 bits where the pixel values of the call declare
    ``uint8``. Its ordinary PNGs are no frames, as before value images, and its ``.npy``, ``.tif`` and
    ``.tiff`` files are left out beside them. A folder that holds no ordinary image has those files as
    its frames (:func:`~pixano_inference.utils.media.list_frames`).

    Args:
        folder: The folder, resolved under the media policy.
        pixel_values: The pixel values of the call, which say whether a gray 8-bit PNG is a value image.

    Returns:
        The paths of the frames.
    """
    frames = list_frames(folder, image_suffixes=(".jpg",), recursive=True)
    # ``list_frames`` compares suffixes without their case, and ``**/*.jpg`` took only ``.jpg``.
    frames = [frame for frame in frames if frame.suffix == ".jpg" or frame.suffix.lower() in FRAME_VALUE_SUFFIXES]
    if frames:
        return frames
    declared = None if pixel_values is None else pixel_values.dtype
    pngs = sorted(path for path in folder.rglob("*") if path.suffix.lower() == ".png" and path.is_file())
    return [png for png in pngs if _is_value_image(png, declared)]


def _is_value_image(path: Path, declared: str | None) -> bool:
    """Whether a file is a value image, as its header says, opened under the media policy."""
    with resolve_local_path(path).open("rb") as stream:
        return probe_value_image(stream, declared) is not None


@register_model("Sam2VideoModel")
class Sam2VideoModel(TrackingModel):
    """Native Ray Serve model for SAM2 video mask generation.

    ``model_params`` contract:

    - ``path`` (str, required): HuggingFace model ID or local checkpoint path.
    - ``torch_dtype`` (str, default ``"bfloat16"``): Torch dtype for autocast.
    - ``compile`` (bool, default ``True``): Whether to ``torch.compile`` the model.
    - ``vos_optimized`` (bool, default ``True``): Use VOS-optimised predictor.
    - ``propagate`` (bool, default ``True``): Whether to propagate masks across
      the full video after adding prompts.

    Any remaining keys are forwarded to the SAM2 predictor builder.

    SAM2 is trained on photos: it reads frames of value images in gray, on the range of the call,
    else from the first frame of two different values on that frame's automatic range, as a
    ``VideoReader`` paints them. A folder given as a video has its ``.jpg`` files as frames; if it
    holds none, its PNGs that are value images; and its ``.npy``, ``.tif`` and ``.tiff`` files when
    it holds no ordinary image (``_frames_of``).
    """

    def __init__(self, config: ModelDeploymentConfig) -> None:
        """Initialize the model.

        Args:
            config: Model deployment configuration.
        """
        super().__init__(config)
        self._predictor: Any = None
        self._torch_dtype: Any = None
        self._propagate: bool = True

    def load_model(self) -> None:
        """Load the SAM2 video predictor."""
        assert_sam2_installed()

        import torch
        from sam2.build_sam import build_sam2_video_predictor, build_sam2_video_predictor_hf

        params = dict(self._config.model_params)
        path = params.pop("path")
        torch_dtype_str = params.pop("torch_dtype", "bfloat16")
        compile_model = params.pop("compile", True)
        vos_optimized = params.pop("vos_optimized", True)
        self._propagate = params.pop("propagate", True)

        device = resolve_device(self._config)
        self._torch_dtype = resolve_torch_dtype(torch_dtype_str)

        if path is not None and Path(path).exists():
            predictor = build_sam2_video_predictor(
                ckpt_path=path, mode="eval", device=device, vos_optimized=vos_optimized, **params
            )
        else:
            predictor = build_sam2_video_predictor_hf(
                model_id=path, mode="eval", device=device, vos_optimized=vos_optimized, **params
            )

        if compile_model:
            predictor = torch.compile(predictor)

        self._predictor = predictor
        logger.info("Sam2VideoModel '%s' loaded on %s (dtype=%s)", self.model_name, device, torch_dtype_str)

    @property
    def metadata(self) -> dict[str, Any]:
        """Model metadata including path and dtype."""
        base = super().metadata
        params = self._config.model_params
        base["path"] = params.get("path")
        base["torch_dtype"] = params.get("torch_dtype", "bfloat16")
        base["propagate"] = self._propagate
        if self._predictor is not None:
            base["device"] = str(self._predictor.device)
        return base

    @property
    def interface(self) -> TrackingInterface:
        """Prompted tracking: every object is named by a keyframe, and comes back as a mask per frame."""
        return TrackingInterface(
            prompts=["points", "box", "mask"],
            prompt_free=False,
            classes="none",
            interval=True,
            outputs=["mask"],
        )

    def predict(self, input: TrackingInput) -> TrackingOutput:
        """Run SAM2 video mask generation.

        Args:
            input: Tracking input with video, prompts, and object IDs.

        Returns:
            Tracking output: for each frame, the mask of each prompted object; and, for a video
            given as frames, the range of the video and what the server read of each frame.

        Raises:
            ValueError: If the request names no object. SAM2 tracks prompted objects; it does not
                detect them.
        """
        import torch

        objects_ids = input.objects_ids
        request_propagate = self._propagate if input.propagate is None else input.propagate
        frame_indexes = input.frame_indexes

        if not objects_ids:
            raise ValueError(
                "Sam2VideoModel tracks prompted objects: provide objects_ids with one keyframe "
                "(or point/box prompt) per object."
            )
        if len(objects_ids) != len(frame_indexes):
            raise ValueError("objects_ids and frame_indexes must have the same length.")

        validate_prompts(input.points, input.labels, input.boxes)

        num_objects = len(objects_ids)
        if input.points is not None:
            input_points = [np.array(p, dtype=np.int32) for p in input.points]
        else:
            input_points = [None] * num_objects  # type: ignore[list-item]
        if input.labels is not None:
            input_labels = [np.array(lbl, dtype=np.int32) for lbl in input.labels]
        else:
            input_labels = [None] * num_objects  # type: ignore[list-item]
        if input.boxes is not None:
            input_boxes = [np.array(b, dtype=np.int32) for b in input.boxes]
        else:
            input_boxes = [None] * num_objects  # type: ignore[list-item]

        video_segments: dict[int, dict[int, np.ndarray]] = {}
        reader = VideoReader(pixel_values=input.pixel_values, range=input.range)

        with torch.inference_mode():
            torch.compiler.cudagraph_mark_step_begin()
            with torch.autocast(self._predictor.device.type, dtype=self._torch_dtype):
                inference_state = self._init_video_state(input.video, reader, input.pixel_values)

                if input.keyframes is not None:
                    for obj_id, keyframe in zip(objects_ids, input.keyframes, strict=False):
                        out_frame_idx, out_obj_ids, out_mask_logits = self._apply_keyframe_prompt(
                            inference_state,
                            obj_id,
                            keyframe,
                        )
                        if not request_propagate:
                            self._merge_video_segments(video_segments, out_frame_idx, out_obj_ids, out_mask_logits)
                else:
                    for obj_id, frame_idx, obj_points, obj_labels, obj_box in zip(
                        objects_ids,
                        frame_indexes,
                        input_points,
                        input_labels,
                        input_boxes,
                        strict=False,
                    ):
                        _, out_obj_ids, out_mask_logits = self._apply_legacy_prompt(
                            inference_state,
                            obj_id,
                            frame_idx,
                            obj_points,
                            obj_labels,
                            obj_box,
                        )
                        if not request_propagate:
                            self._merge_video_segments(video_segments, frame_idx, out_obj_ids, out_mask_logits)

                if request_propagate:
                    video_segments = {}
                    propagation_kwargs = self._build_propagation_kwargs(input)
                    for out_frame_idx, out_obj_ids, out_mask_logits in self._predictor.propagate_in_video(
                        inference_state,
                        **propagation_kwargs,
                    ):
                        self._merge_video_segments(video_segments, out_frame_idx, out_obj_ids, out_mask_logits)

        return self._build_output(video_segments, reader)

    @staticmethod
    def _build_output(
        video_segments: dict[int, dict[int, np.ndarray]], reader: VideoReader | None = None
    ) -> TrackingOutput:
        """Turn the masks of each frame into a tracking output.

        Args:
            video_segments: For each frame index, the ``(1, H, W)`` binary mask of each object ID.
            reader: The reader of the frames, for the range of the video and what the server read of
                each frame. A video file, which SAM2 decodes itself, reads none.

        Returns:
            One tracked frame per frame index, in the order the frames were processed.
        """
        from pixano_inference.schemas.rle import CompressedRLE

        frames = [
            TrackedFrame(
                frame_index=int(frame_index),
                objects=[
                    TrackedObject(
                        track_id=int(object_id),
                        mask=CompressedRLE.from_mask(mask[0].astype(np.uint8)),
                    )
                    for object_id, mask in object_masks.items()
                ],
            )
            for frame_index, object_masks in video_segments.items()
        ]
        if reader is None or not reader.media:
            return TrackingOutput(frames=frames)
        return TrackingOutput(frames=frames, range=reader.range, media=list(reader.media))

    def _apply_legacy_prompt(
        self,
        inference_state: dict[str, Any],
        obj_id: int,
        frame_idx: int,
        obj_points: np.ndarray | None,
        obj_labels: np.ndarray | None,
        obj_box: np.ndarray | None,
    ) -> tuple[int, list[int], Any]:
        return self._predictor.add_new_points_or_box(
            inference_state=inference_state,
            frame_idx=frame_idx,
            obj_id=obj_id,
            points=obj_points,
            labels=obj_labels,
            box=obj_box,
        )

    def _apply_keyframe_prompt(
        self,
        inference_state: dict[str, Any],
        obj_id: int,
        keyframe: TrackingKeyframe,
    ) -> tuple[int, list[int], Any]:
        if keyframe.mask is not None:
            return self._predictor.add_new_mask(
                inference_state=inference_state,
                frame_idx=keyframe.frame_index,
                obj_id=obj_id,
                mask=keyframe.mask.to_mask().astype(bool),
            )

        points = None
        labels = None
        if keyframe.points:
            points = np.array([[point.x, point.y] for point in keyframe.points], dtype=np.int32)
            labels = np.array([point.label for point in keyframe.points], dtype=np.int32)

        box = None
        if keyframe.box is not None:
            box = np.array(
                [
                    keyframe.box.x,
                    keyframe.box.y,
                    keyframe.box.x + keyframe.box.width,
                    keyframe.box.y + keyframe.box.height,
                ],
                dtype=np.int32,
            )

        return self._predictor.add_new_points_or_box(
            inference_state=inference_state,
            frame_idx=keyframe.frame_index,
            obj_id=obj_id,
            points=points,
            labels=labels,
            box=box,
        )

    @staticmethod
    def _merge_video_segments(
        video_segments: dict[int, dict[int, np.ndarray]],
        frame_idx: int,
        out_obj_ids: list[int],
        out_mask_logits: Any,
    ) -> None:
        video_segments.setdefault(frame_idx, {}).update(
            {out_obj_id: (out_mask_logits[index] > 0.0).cpu().numpy() for index, out_obj_id in enumerate(out_obj_ids)}
        )

    @staticmethod
    def _build_propagation_kwargs(input: TrackingInput) -> dict[str, Any]:
        if input.interval is None:
            return {}
        return {
            "start_frame_idx": input.interval.start_frame,
            "max_frame_num_to_track": abs(input.interval.end_frame - input.interval.start_frame),
            "reverse": input.interval.direction == "backward",
        }

    def _init_video_state(
        self, video: Any, reader: VideoReader | None = None, pixel_values: PixelValues | None = None
    ) -> dict[str, Any]:
        """Initialize a SAM2 video inference state.

        Args:
            video: A list of frame path strings or a single video/directory path string.
            reader: The reader of the frames, with the pixel values and the range of the call. A new
                one by default.
            pixel_values: The pixel values of the call, for the frames of a folder (``_frames_of``).

        Returns:
            The SAM2 inference state dict.
        """
        compute_device = self._predictor.device

        if isinstance(video, (str, Path)):
            # Enforce media-root containment before touching the filesystem (a client-supplied
            # path could otherwise read or glob arbitrary directories on the host).
            path = resolve_local_path(video)
            if path.is_file():
                from sam2.sam2_video_predictor import load_video_frames

                images, video_height, video_width = load_video_frames(
                    video_path=path,
                    image_size=self._predictor.image_size,
                    offload_video_to_cpu=False,
                    async_loading_frames=False,
                    compute_device=compute_device,
                )
            elif path.is_dir():
                images, video_height, video_width = self._load_video_frames_from_images(
                    frames=_frames_of(path, pixel_values),
                    image_size=self._predictor.image_size,
                    compute_device=compute_device,
                    reader=reader,
                )
            else:
                raise ValueError(f"Path '{video}' is neither a file nor a directory.")
        elif isinstance(video, list):
            images, video_height, video_width = self._load_video_frames_from_images(
                frames=video,
                image_size=self._predictor.image_size,
                compute_device=compute_device,
                reader=reader,
            )
        else:
            raise ValueError(f"Unsupported video type: {type(video)}")

        inference_state: dict[str, Any] = {
            "images": images,
            "num_frames": len(images),
            "offload_video_to_cpu": False,
            "offload_state_to_cpu": False,
            "video_height": video_height,
            "video_width": video_width,
            "device": compute_device,
            "storage_device": compute_device,
            "point_inputs_per_obj": {},
            "mask_inputs_per_obj": {},
            "cached_features": {},
            "constants": {},
            "obj_id_to_idx": OrderedDict(),
            "obj_idx_to_id": OrderedDict(),
            "obj_ids": [],
            "output_dict_per_obj": {},
            "temp_output_dict_per_obj": {},
            "frames_tracked_per_obj": {},
        }
        # Warm up visual backbone on frame 0
        self._predictor._get_image_feature(inference_state, frame_idx=0, batch_size=1)
        return inference_state

    def _load_video_frames_from_images(
        self,
        frames: Sequence[str | Path | bytes],
        image_size: int,
        compute_device: Any,
        images_mean: tuple[float, float, float] = (0.485, 0.456, 0.406),
        images_std: tuple[float, float, float] = (0.229, 0.224, 0.225),
        reader: VideoReader | None = None,
    ) -> tuple[Any, int, int]:
        """Load and preprocess video frames from image paths.

        Args:
            frames: List of image paths, base64 strings or bytes, in the order of the video.
            image_size: Target image size for the model.
            compute_device: Torch device for the tensors.
            images_mean: Normalisation mean per channel.
            images_std: Normalisation std per channel.
            reader: The reader of the frames, which reads each one in turn: a value image in gray. A
                new one by default.

        Returns:
            Tuple of ``(tensor, video_height, video_width)``.

        Raises:
            RuntimeError: If no frames are provided.
        """
        import torch
        from pixano_inference_torch import convert_image_pil_to_tensor

        num_frames = len(frames)
        if num_frames == 0:
            raise RuntimeError("No video frames provided.")
        if reader is None:
            reader = VideoReader()

        mean = torch.tensor(images_mean, dtype=torch.float32, device=compute_device)[:, None, None]
        std = torch.tensor(images_std, dtype=torch.float32, device=compute_device)[:, None, None]

        torch_images = torch.zeros(num_frames, 3, image_size, image_size, dtype=torch.float32, device=compute_device)
        video_height = 0
        video_width = 0
        for n, frame in enumerate(frames):
            pil_image = reader.read(frame).image
            assert pil_image is not None  # read for a model made for photos, never as numbers
            video_height = pil_image.height
            video_width = pil_image.width
            torch_images[n] = convert_image_pil_to_tensor(image=pil_image, size=image_size, device=compute_device)

        torch_images -= mean
        torch_images /= std
        return torch_images, video_height, video_width

    def unload(self) -> None:
        """Free resources."""
        if self._predictor is not None:
            del self._predictor
            self._predictor = None
        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass
