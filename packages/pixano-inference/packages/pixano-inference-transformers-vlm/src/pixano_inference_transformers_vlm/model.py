# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Transformers-based VLM (Vision-Language Model)."""

from __future__ import annotations

import gc
import logging
from typing import TYPE_CHECKING, Any

from pixano_inference_torch import resolve_device, should_compile

from pixano_inference.configs import ModelDeploymentConfig
from pixano_inference.models.registry import register_model
from pixano_inference.models.vlm import UsageInfo, VLMInput, VLMInterface, VLMModel, VLMOutput


if TYPE_CHECKING:
    from pixano_inference.utils.media import ReadImage


logger = logging.getLogger(__name__)


def _per_image(values: list[Any] | None, count: int) -> list[Any]:
    """The value of a per-image field for each image of ``images``: the list, or ``None`` for each."""
    return [None] * count if values is None else values


@register_model("TransformersVLMModel")
class TransformersVLMModel(VLMModel):
    """Native Ray Serve model for Transformers-based VLMs.

    ``model_params`` contract:

    - ``path`` (str, required): HuggingFace model ID or local checkpoint path.
    - ``processor_config`` (dict, optional): Kwargs for ``AutoProcessor.from_pretrained``.
    - ``config`` (dict, optional): Kwargs for model ``from_pretrained``.
    - ``model_type`` (str, optional): Model type hint (e.g. "llava", "llava-next").
      If not provided, falls back to ``AutoModelForImageTextToText``.
    - ``compile`` (bool, optional): ``torch.compile`` the model. Default auto (GPU only).

    A VLM is trained on photos: it reads a value image in gray, on the range of the call, else on the
    image's automatic range, as ``read_image`` paints it. An image of ``images`` takes the pixel values
    and the range of the same place in ``pixel_values`` and ``range``; an image of a message takes
    those of its content part.
    """

    def __init__(self, config: ModelDeploymentConfig) -> None:
        """Initialize the model.

        Args:
            config: Model deployment configuration.
        """
        super().__init__(config)
        self._model: Any = None
        self._processor: Any = None

    def load_model(self) -> None:
        """Load the Transformers VLM model and processor."""
        import torch
        from transformers import AutoProcessor

        params = dict(self._config.model_params)
        path = params.pop("path")
        processor_config = params.pop("processor_config", {})
        model_config = params.pop("config", {})
        model_type = params.pop("model_type", None)
        compile_model = params.pop("compile", None)

        device = resolve_device(self._config)

        self._processor = AutoProcessor.from_pretrained(path, **processor_config)
        self._model = self._load_vlm_model(path, model_type, device, model_config)
        self._model = self._model.eval()
        if should_compile(device, compile_model):
            self._model = torch.compile(self._model)

        logger.info("TransformersVLMModel '%s' loaded on %s", self.model_name, device)

    @staticmethod
    def _load_vlm_model(path: str, model_type: str | None, device: Any, model_config: dict) -> Any:
        """Load the appropriate VLM model based on model_type.

        Args:
            path: HuggingFace model ID or local path.
            model_type: Model type hint.
            device: Torch device.
            model_config: Additional model kwargs.

        Returns:
            Loaded model.
        """
        name = (model_type or path).lower()
        if "llava" in name:
            if "next" in name:
                if "video" in name:
                    from transformers import LlavaNextVideoForConditionalGeneration

                    return LlavaNextVideoForConditionalGeneration.from_pretrained(
                        path, device_map=device, **model_config
                    )
                else:
                    from transformers import LlavaNextForConditionalGeneration

                    return LlavaNextForConditionalGeneration.from_pretrained(path, device_map=device, **model_config)
            else:
                from transformers import LlavaForConditionalGeneration

                return LlavaForConditionalGeneration.from_pretrained(path, device_map=device, **model_config)

        # Fallback to the generic image-text-to-text auto class
        from transformers import AutoModelForImageTextToText

        return AutoModelForImageTextToText.from_pretrained(path, device_map=device, **model_config)

    @property
    def metadata(self) -> dict[str, Any]:
        """Model metadata."""
        base = super().metadata
        params = self._config.model_params
        base["path"] = params.get("path")
        return base

    @property
    def interface(self) -> VLMInterface:
        """A text prompt with images, or chat messages that may embed them; any number of images."""
        return VLMInterface(prompt=["text", "messages"])

    def predict(self, input: VLMInput) -> VLMOutput:
        """Run VLM generation.

        Args:
            input: VLM input with prompt, images, and generation parameters.

        Returns:
            VLM output with generated text, usage info, generation config, and what the server read
            of each image.
        """
        import torch
        from transformers import GenerationConfig

        from pixano_inference.utils.media import read_image

        prompt = input.prompt
        images = input.images

        # Parse images from prompt if not provided separately
        pil_images: list[Any] | None
        reads: list[ReadImage] = []
        if images is None:
            if isinstance(prompt, str):
                raise ValueError("Images must be provided if the prompt is a string.")
            pil_images = []
            for message in prompt:
                new_content = []
                for content in message["content"]:
                    if content["type"] == "image_url":
                        read = read_image(
                            content["image_url"]["url"],
                            pixel_values=content.get("pixel_values"),
                            range=content.get("range"),
                        )
                        reads.append(read)
                        pil_images.append(read.image)
                        new_content.append({"type": "image"})
                    else:
                        new_content.append(content)
                message["content"] = new_content
        else:
            reads = [
                read_image(image, pixel_values=values, range=bounds)
                for image, values, bounds in zip(
                    images,
                    _per_image(input.pixel_values, len(images)),
                    _per_image(input.range, len(images)),
                    strict=True,
                )
            ]
            pil_images = [read.image for read in reads] if len(images) > 0 else None

        with torch.inference_mode():
            generation_config = GenerationConfig(max_new_tokens=input.max_new_tokens, temperature=input.temperature)

            if isinstance(prompt, list):
                prompt = self._processor.apply_chat_template(prompt, add_generation_prompt=True)

            inputs = self._processor(text=prompt, images=pil_images, return_tensors="pt").to(self._model.device)
            generate_ids = self._model.generate(**inputs, generation_config=generation_config)

            total_tokens: int = generate_ids.shape[1]
            prompt_tokens: int = inputs["input_ids"].shape[1]
            completion_tokens: int = total_tokens - prompt_tokens

            output = self._processor.decode(
                generate_ids[0, prompt_tokens:], skip_special_tokens=True, clean_up_tokenization_spaces=False
            )

            return VLMOutput(
                generated_text=output,
                usage=UsageInfo(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                ),
                generation_config=generation_config.to_diff_dict(),
                media=[read.read for read in reads],
            )

    def unload(self) -> None:
        """Free resources."""
        if self._model is not None:
            del self._model
            self._model = None
        if self._processor is not None:
            del self._processor
            self._processor = None
        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass
