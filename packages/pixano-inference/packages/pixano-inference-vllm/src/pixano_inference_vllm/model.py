# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""vLLM-based VLM (Vision-Language Model)."""

from __future__ import annotations

import base64
import gc
import io
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import url2pathname

from pixano_inference.configs import ModelDeploymentConfig
from pixano_inference.models.registry import register_model
from pixano_inference.models.vlm import UsageInfo, VLMInput, VLMInterface, VLMModel, VLMOutput
from pixano_inference.schemas import ImageRead
from pixano_inference.utils.media import ReadImage, read_image
from pixano_inference.utils.media_security import (
    MediaSecurityError,
    fetch_url_bytes,
    get_media_policy,
    is_http_url,
    resolve_local_path,
)


logger = logging.getLogger(__name__)

# The keys that the content part of an image carries for the server beside its ``image_url``.
_VALUE_IMAGE_KEYS = ("pixel_values", "range")


def _png_data_uri(image: Any) -> str:
    """The PNG ``data:`` URI of an image: lossless, so vLLM decodes the same pixels."""
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _data_uri(payload: bytes) -> str:
    """The ``data:`` URI of the bytes of an ordinary image, of the type of the format that they hold.

    vLLM decodes these bytes as it decodes the bytes that it fetches from a URL, so it gets the same
    pixels as from the URL of 0.7.1.
    """
    from PIL import Image

    with Image.open(io.BytesIO(payload)) as image:
        image_format = image.format or ""
    media_type = Image.MIME.get(image_format, f"image/{image_format.lower() or 'unknown'}")
    return f"data:{media_type};base64," + base64.b64encode(payload).decode("ascii")


def _source_of(part: dict[str, Any]) -> str | Path | None:
    """What the server reads of the image of a content part, or ``None`` for a part that it leaves to vLLM.

    The URL of the part, or the path of a ``file:`` URL of this machine when the media roots admit
    it (INF-5). vLLM reads any other ``file:`` URL under its own ``allowed_local_media_path``; and a
    part of another shape than ``{"image_url": {"url": ...}}`` is vLLM's to accept or refuse. Both
    go to vLLM as with 0.7.1.
    """
    image_url = part.get("image_url")
    url = image_url.get("url") if isinstance(image_url, dict) else None
    if not isinstance(url, str):
        return None
    split = urlsplit(url)
    if split.scheme.lower() != "file":
        return url
    if split.netloc.lower() not in ("", "localhost"):  # the file of another host
        return None
    try:
        return resolve_local_path(url2pathname(split.path))
    except MediaSecurityError:
        return None


def _read_part(source: str | Path, part: dict[str, Any]) -> tuple[ReadImage, str]:
    """Read the image of a content part once, under the media policy, and the URL that vLLM gets for it.

    vLLM gets a value image as the PNG of its gray image. It gets an ordinary one as a ``data:`` URI
    of the bytes that the server read, a ``data:`` URI as it came: vLLM then fetches nothing itself,
    and decodes the bytes that the server checked.
    """
    pixel_values, value_range = part.get("pixel_values"), part.get("range")
    if isinstance(source, str) and urlsplit(source).scheme.lower() == "data":
        read = read_image(source, pixel_values=pixel_values, range=value_range)
        return read, (_png_data_uri(read.image) if read.is_value_image else source)
    policy = get_media_policy()
    if isinstance(source, str) and is_http_url(source):
        payload = fetch_url_bytes(source, max_bytes=policy.max_image_bytes, policy=policy)
    else:  # a path under the media roots
        payload = resolve_local_path(source, policy).read_bytes()
    read = read_image(payload, pixel_values=pixel_values, range=value_range)
    return read, (_png_data_uri(read.image) if read.is_value_image else _data_uri(payload))


def _messages_for_vllm(prompt: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[ImageRead]]:
    """The messages as vLLM gets them, and what the server read of each of their images, in order.

    vLLM reads the images of the messages itself, as ordinary images. So the server reads each one
    first, once, under its media policy, as it reads the images of the other capabilities: an http(s)
    URL, a ``data:`` URI, a path, a ``file:`` URL under the media roots. vLLM gets the image as a
    ``data:`` URI (``_read_part``). The pixel values and the range of a content part, which vLLM does
    not know, are taken off it. The prompt itself is left as it is.

    Args:
        prompt: The messages of the call.

    Returns:
        The messages to hand to vLLM, and one ``ImageRead`` per image, empty for an ordinary image
        and for one that the server leaves to vLLM (``_source_of``).
    """
    messages: list[dict[str, Any]] = []
    media: list[ImageRead] = []
    for message in prompt:
        content = message.get("content")
        if not isinstance(content, list):
            messages.append(message)
            continue
        parts: list[Any] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") == "image_url":
                source = _source_of(part)
                read: ReadImage | None = None
                url: str | None = None
                if source is not None:
                    read, url = _read_part(source, part)
                media.append(ImageRead() if read is None else read.read)
                part = {key: value for key, value in part.items() if key not in _VALUE_IMAGE_KEYS}
                if url is not None:
                    part["image_url"] = {**part["image_url"], "url": url}
            parts.append(part)
        messages.append({**message, "content": parts})
    return messages, media


@register_model("VLLMVLMModel")
class VLLMVLMModel(VLMModel):
    """Native Ray Serve model for vLLM-based VLMs.

    ``model_params`` contract:

    - ``path`` (str, required): HuggingFace model ID.
    - ``config`` (dict, optional): Kwargs for ``vllm.LLM``.
    - ``processor_config`` (dict, optional): Kwargs for ``vllm.LLM`` processor options.

    A VLM is trained on photos: vLLM gets a value image of the messages in gray, on the range of its
    content part, else on the image's automatic range, as ``read_image`` paints it.
    """

    def __init__(self, config: ModelDeploymentConfig) -> None:
        """Initialize the model.

        Args:
            config: Model deployment configuration.
        """
        super().__init__(config)
        self._llm: Any = None

    def load_model(self) -> None:
        """Load the vLLM model."""
        from vllm import LLM

        params = dict(self._config.model_params)
        path = params.pop("path")
        model_config = params.pop("config", {})
        processor_config = params.pop("processor_config", {})

        self._llm = LLM(model=path, **model_config, **processor_config, tensor_parallel_size=1)

        logger.info("VLLMVLMModel '%s' loaded", self.model_name)

    @property
    def metadata(self) -> dict[str, Any]:
        """Model metadata."""
        base = super().metadata
        params = self._config.model_params
        base["path"] = params.get("path")
        return base

    @property
    def interface(self) -> VLMInterface:
        """Chat messages only, with the images embedded in them; any number of images."""
        return VLMInterface(prompt=["messages"])

    def predict(self, input: VLMInput) -> VLMOutput:
        """Run VLM generation via vLLM.

        Args:
            input: VLM input with prompt and generation parameters.
                Images must be embedded in the prompt for vLLM (``input.images`` must be None).

        Returns:
            VLM output with generated text, usage info, generation config, and what the server read
            of each image of the messages.
        """
        import msgspec
        import torch
        from vllm import SamplingParams

        if input.images is not None:
            raise ValueError("images should be passed in the prompt for vLLM.")
        if isinstance(input.prompt, str):
            raise ValueError("Pixano-inference only supports a chat template for vLLM.")

        messages, media = _messages_for_vllm(input.prompt)
        sampling_params = SamplingParams(temperature=input.temperature, max_tokens=input.max_new_tokens)

        with torch.inference_mode():
            request_output = self._llm.chat(messages=messages, use_tqdm=False, sampling_params=sampling_params)[0]
            output = request_output.outputs[0]

            prompt_tokens = len(request_output.prompt_token_ids)
            completion_tokens = len(output.token_ids)
            total_tokens = prompt_tokens + completion_tokens

            return VLMOutput(
                generated_text=output.text,
                usage=UsageInfo(
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                ),
                generation_config=msgspec.to_builtins(sampling_params),
                media=media,
            )

    def unload(self) -> None:
        """Free resources."""
        if self._llm is not None:
            del self._llm
            self._llm = None
        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass
