# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""SAM2 image segmentation model."""

from __future__ import annotations

import gc
import logging
from pathlib import Path
from typing import Any

import numpy as np
from pixano_inference_torch import resolve_device, resolve_torch_dtype

from pixano_inference.configs import ModelDeploymentConfig
from pixano_inference.models.registry import register_model
from pixano_inference.models.segmentation import (
    SegmentationInput,
    SegmentationInterface,
    SegmentationModel,
    SegmentationOutput,
)

from ._deps import assert_sam2_installed
from ._prompts import pad_points_and_labels, validate_prompts


logger = logging.getLogger(__name__)


@register_model("Sam2ImageModel")
class Sam2ImageModel(SegmentationModel):
    """Native Ray Serve model for SAM2 image mask generation.

    ``model_params`` contract:

    - ``path`` (str, required): HuggingFace model ID or local checkpoint path.
    - ``torch_dtype`` (str, default ``"bfloat16"``): Torch dtype for autocast.
    - ``compile`` (bool, default ``True``): Whether to ``torch.compile`` the model.

    Any remaining keys are forwarded to ``build_sam2`` / ``build_sam2_hf``.

    SAM2 is trained on photos: it reads a value image in gray, on the range of the call, else on
    the image's automatic range, as ``read_image`` paints it.
    """

    def __init__(self, config: ModelDeploymentConfig) -> None:
        """Initialize the model.

        Args:
            config: Model deployment configuration.
        """
        super().__init__(config)
        self._predictor: Any = None
        self._torch_dtype: Any = None

    def load_model(self) -> None:
        """Load the SAM2 image predictor."""
        assert_sam2_installed()

        import torch
        from sam2.build_sam import build_sam2, build_sam2_hf
        from sam2.sam2_image_predictor import SAM2ImagePredictor

        params = dict(self._config.model_params)
        path = params.pop("path")
        torch_dtype_str = params.pop("torch_dtype", "bfloat16")
        compile_model = params.pop("compile", True)

        device = resolve_device(self._config)
        self._torch_dtype = resolve_torch_dtype(torch_dtype_str)

        if path is not None and Path(path).exists():
            model = build_sam2(ckpt_path=path, mode="eval", device=device, **params)
        else:
            model = build_sam2_hf(model_id=path, mode="eval", device=device, **params)

        if compile_model:
            model = torch.compile(model)

        self._predictor = SAM2ImagePredictor(model)
        logger.info("Sam2ImageModel '%s' loaded on %s (dtype=%s)", self.model_name, device, torch_dtype_str)

    @property
    def metadata(self) -> dict[str, Any]:
        """Model metadata including path and dtype."""
        base = super().metadata
        params = self._config.model_params
        base["path"] = params.get("path")
        base["torch_dtype"] = params.get("torch_dtype", "bfloat16")
        if self._predictor is not None:
            base["device"] = str(self._predictor.device)
        return base

    @property
    def interface(self) -> SegmentationInterface:
        """Prompted segmentation: points, a box or a previous mask; candidate masks; reusable embeddings."""
        return SegmentationInterface(
            prompts=["points", "box", "mask"],
            multimask=True,
            embeddings=True,
            outputs=["mask", "score", "logits"],
        )

    def predict(self, input: SegmentationInput) -> SegmentationOutput:
        """Run SAM2 image mask generation.

        Args:
            input: Segmentation input with image, prompts, and options.

        Returns:
            Segmentation output with masks, scores, optionally embeddings, and what the server read
            of the image.
        """
        import torch

        from pixano_inference.schemas.nd_array import NDArrayFloat
        from pixano_inference.schemas.rle import CompressedRLE
        from pixano_inference.utils.media import read_image

        read = read_image(input.image, pixel_values=input.pixel_values, range=input.range)
        pil_image = read.image
        validate_prompts(input.points, input.labels, input.boxes)

        if input.multimask_output and input.num_multimask_outputs != 3:
            raise ValueError("The number of multimask outputs is not configurable for SAM2 and must be 3.")

        # Handle predictor reset and optional embedding restoration
        if input.reset_predictor:
            self._predictor.reset_predictor()
            if input.image_embedding is not None and input.high_resolution_features is not None:
                self._set_image_embeddings(pil_image, input.image_embedding, input.high_resolution_features)
            elif input.image_embedding is not None or input.high_resolution_features is not None:
                raise ValueError("Both image_embedding and high_resolution_features must be provided.")

        # Prepare numpy inputs
        input_points: np.ndarray | None = None
        input_labels: np.ndarray | None = None
        input_boxes: np.ndarray | None = None
        input_mask: np.ndarray | None = None

        if input.points is not None:
            input_points, input_labels = pad_points_and_labels(input.points, input.labels)
        if input.boxes is not None:
            input_boxes = np.array(input.boxes, dtype=np.int32)
        if input.mask_input is not None:
            input_mask = input.mask_input.to_numpy()

        with torch.inference_mode():
            with torch.autocast(self._predictor.device.type, dtype=self._torch_dtype):
                if not self._predictor._is_image_set:
                    self._predictor.set_image(pil_image)

                masks, scores, low_res_masks = self._predictor.predict(
                    point_coords=input_points,
                    point_labels=input_labels,
                    box=input_boxes,
                    mask_input=input_mask,
                    multimask_output=input.multimask_output,
                    # Keep full-resolution masks binary for rendering/saving.
                    # The third SAM2 output already contains the low-res logits
                    # needed for iterative refinement.
                    return_logits=False,
                )

        # Ensure 4D: [num_prompts, num_masks, H, W]
        if len(masks.shape) == 3:
            masks = np.expand_dims(masks, 0)
            scores = np.expand_dims(scores, 0)
        elif len(masks.shape) == 2:
            masks = np.expand_dims(masks, (0, 1))
            scores = np.expand_dims(scores, (0, 1))

        # Build output
        out_masks = [
            [CompressedRLE.from_mask(mask.astype(np.uint8)) for mask in prediction_masks] for prediction_masks in masks
        ]
        out_scores = NDArrayFloat.from_numpy(scores)

        out_image_embedding: NDArrayFloat | None = None
        out_high_resolution_features: list[NDArrayFloat] | None = None
        out_mask_logits: NDArrayFloat | None = None

        if input.return_image_embedding:
            embed = self._predictor._features["image_embed"]
            out_image_embedding = NDArrayFloat.from_numpy(embed[0].to(torch.float32).cpu().numpy())

            hr_feats = self._predictor._features["high_res_feats"]
            out_high_resolution_features = [
                NDArrayFloat.from_numpy(feat[0].to(torch.float32).cpu().numpy()) for feat in hr_feats
            ]

        if input.return_logits:
            if len(low_res_masks.shape) == 2:
                low_res_masks = np.expand_dims(low_res_masks, 0)
            out_mask_logits = NDArrayFloat.from_numpy(low_res_masks)

        return SegmentationOutput(
            masks=out_masks,
            scores=out_scores,
            image_embedding=out_image_embedding,
            high_resolution_features=out_high_resolution_features,
            mask_logits=out_mask_logits,
            media=[read.read],
        )

    def _set_image_embeddings(
        self,
        image: Any,
        image_embedding: Any,
        high_resolution_features: list[Any],
    ) -> None:
        """Restore pre-computed image embeddings into the predictor.

        Args:
            image: PIL Image (used for ``_orig_hw``).
            image_embedding: ``NDArrayFloat`` instance.
            high_resolution_features: List of ``NDArrayFloat`` instances.
        """
        import torch
        from pixano_inference_torch import ndarray_to_tensor

        from pixano_inference.schemas.nd_array import NDArrayFloat

        with torch.inference_mode():
            self._predictor.reset_predictor()

            w, h = image.size
            self._predictor._orig_hw = [(h, w)]

            if isinstance(image_embedding, dict):
                image_embedding = NDArrayFloat.model_validate(image_embedding)
            embed_tensor = ndarray_to_tensor(image_embedding)

            hr_tensors = []
            for feat in high_resolution_features:
                if isinstance(feat, dict):
                    feat = NDArrayFloat.model_validate(feat)
                hr_tensors.append(ndarray_to_tensor(feat))

            device = self._predictor.model.device

            self._predictor._features = {
                "image_embed": embed_tensor.unsqueeze(0).to(device=device),
                "high_res_feats": [feat.unsqueeze(0).to(device=device) for feat in hr_tensors],
            }
            self._predictor._is_image_set = True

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
