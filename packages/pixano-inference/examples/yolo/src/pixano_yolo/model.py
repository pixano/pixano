# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""YOLO custom-model plugin.

Wraps a third-party model (ultralytics YOLO) as a pixano-inference
:class:`DetectionModel` and registers it for deployment with Ray Serve. This module is the
target of the ``pixano_inference.models`` entry point declared in this package's
``pyproject.toml``, so installing the package makes ``YOLOModel`` available by name.

Install (note: ultralytics is AGPL-3.0)::

    uv sync --project examples/yolo
"""

from __future__ import annotations

import gc
import logging
from typing import Any

from pixano_inference.configs import ModelDeploymentConfig
from pixano_inference.models.detection import DetectionInput, DetectionInterface, DetectionModel, DetectionOutput
from pixano_inference.models.registry import register_model


logger = logging.getLogger(__name__)


def class_names_of(model: Any) -> list[str] | None:
    """The class set of a loaded ultralytics model, in class-index order (``None`` before loading)."""
    if model is None:
        return None
    names = model.names
    return [names[index] for index in sorted(names)]


@register_model("YOLOModel")
class YOLOModel(DetectionModel):
    """YOLO Detection model.

    YOLO is trained on photos: it reads a value image in gray, on the range of the call, else on the
    image's automatic range, as ``read_image`` paints it.
    """

    def __init__(self, config: ModelDeploymentConfig) -> None:
        """Initialize the model.

        Args:
            config: Model deployment configuration.
        """
        super().__init__(config)
        self._model: Any = None

    def load_model(self) -> None:
        """Load the YOLO model from ultralytics."""
        try:
            from ultralytics import YOLO
        except ImportError as exc:
            raise ImportError("ultralytics is required for YOLOModel. Install with: pip install ultralytics") from exc

        params = dict(self._config.model_params)
        path = params.pop("path")

        device = "cpu"
        if self._config.resources.num_gpus > 0:
            try:
                import torch

                if torch.cuda.is_available():
                    device = "cuda"
            except ImportError:
                pass

        self._model = YOLO(path)
        self._model.to(device)

        logger.info("YOLOModel '%s' loaded on %s", self.model_name, device)

    @property
    def metadata(self) -> dict[str, Any]:
        """Model metadata."""
        base = super().metadata
        base["path"] = self._config.model_params.get("path")
        return base

    @property
    def interface(self) -> DetectionInterface:
        """A closed-vocabulary detector: its class set comes from the weights, once loaded."""
        return DetectionInterface(
            classes="closed",
            class_names=class_names_of(self._model),
            thresholds=["box"],
            outputs=["box", "score", "class"],
        )

    def predict(self, input: DetectionInput) -> DetectionOutput:
        """Run detection / instance segmentation.

        Args:
            input: Detection input with image and optional classes.

        Returns:
            Detection output with boxes, scores, classes, and what the server read of the image.
        """
        from pixano_inference.utils.media import read_image

        read = read_image(input.image, pixel_values=input.pixel_values, range=input.range)

        results = self._model.predict(read.image, conf=input.box_threshold)
        result = results[0]

        # --- boxes, scores, class names ---
        boxes: list[list[int]] = []
        scores: list[float] = []
        class_names: list[str] = []

        if result.boxes is not None and len(result.boxes):
            for box, conf, cls_id in zip(
                result.boxes.xyxy.cpu().numpy(),
                result.boxes.conf.cpu().numpy(),
                result.boxes.cls.cpu().numpy(),
            ):
                boxes.append([int(round(c)) for c in box.tolist()])
                scores.append(float(conf))
                class_names.append(result.names[int(cls_id)])

        return DetectionOutput(
            boxes=boxes,
            scores=scores,
            classes=class_names,
            media=[read.read],
        )

    def unload(self) -> None:
        """Free resources."""
        if self._model is not None:
            del self._model
            self._model = None
        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass
