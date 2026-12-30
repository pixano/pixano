# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""OpenAI-compatible inference providers.

This module provides a base class for OpenAI-compatible APIs and concrete
implementations for OpenAI, vLLM, and LM Studio.

A value image goes as a gray picture of it on its effective range, in the images of
a call and in the messages of its prompt, and one of another type than its pixel
values declare is refused before anything is sent (`gray_pictures`, INF-40, INF-41).
The pictures are painted in a worker thread: the event loop of the app goes on
answering meanwhile (API-89).
"""

import asyncio
import base64
import logging
import mimetypes
import time
from abc import abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from ..registry import register_provider
from ..types import (
    InferenceTask,
    ModelInfo,
    ServerInfo,
    UsageInfo,
    VLMInput,
    VLMOutput,
    VLMResult,
)
from .base import HTTPProvider
from .gray_pictures import provider_images, provider_messages


logger = logging.getLogger(__name__)


class OpenAICompatibleProvider(HTTPProvider):
    """Base class for providers that implement the OpenAI-compatible API.

    Supports providers like OpenAI, vLLM, and LM Studio that expose
    ``/v1/models`` and ``/v1/chat/completions`` endpoints.
    """

    def __init__(self, url: str, api_key: str | None = None):
        """Initialize the provider."""
        super().__init__(url)
        self._api_key = api_key

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create HTTP client with auth header if api_key is set."""
        if self._client is None or self._client.is_closed:
            headers = {}
            if self._api_key:
                headers["Authorization"] = f"Bearer {self._api_key}"
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(120.0), headers=headers)
        return self._client

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name."""
        ...

    async def list_models(self, task: InferenceTask | None = None) -> list[ModelInfo]:
        """List available models (VLM only)."""
        if task is not None and task != InferenceTask.VLM:
            return []
        response = await self.get("/v1/models")
        data = response.json()
        return [ModelInfo(name=item["id"], task=InferenceTask.VLM.value) for item in data.get("data", [])]

    async def get_server_info(self) -> ServerInfo:
        """Get server information."""
        models = await self.list_models()
        return ServerInfo(
            version="unknown",
            models=[m.name for m in models],
            models_to_task={m.name: m.task for m in models},
        )

    async def vlm(self, input_data: VLMInput, timeout: float = 120.0) -> VLMResult:
        """Run VLM inference.

        The messages are built in a worker thread, since painting a value image takes time that the event loop of
        the app must not wait for (API-89). A refusal of `_build_chat_messages` comes before any request.
        """
        messages = await asyncio.to_thread(self._build_chat_messages, input_data)
        request_body: dict[str, Any] = {
            "model": input_data.model,
            "messages": messages,
            "temperature": input_data.temperature,
        }
        if input_data.max_new_tokens is not None:
            request_body["max_tokens"] = input_data.max_new_tokens

        start = time.monotonic()
        response = await self.post("/v1/chat/completions", json=request_body, timeout=timeout)
        processing_time = time.monotonic() - start

        data = response.json()
        choice = data["choices"][0]
        usage_data = data.get("usage", {})
        generated_text = choice["message"].get("content") or ""

        return VLMResult(
            data=VLMOutput(
                generated_text=generated_text,
                usage=UsageInfo(
                    prompt_tokens=usage_data.get("prompt_tokens", 0),
                    completion_tokens=usage_data.get("completion_tokens", 0),
                    total_tokens=usage_data.get("total_tokens", 0),
                ),
            ),
            timestamp=datetime.now(tz=timezone.utc),
            processing_time=processing_time,
            metadata={"model": input_data.model, "provider": self.name},
        )

    def _build_chat_messages(self, input_data: VLMInput) -> list[dict[str, Any]]:
        """Build OpenAI chat messages with optional vision content.

        When images are provided, they are injected into the last user message
        as multimodal content blocks alongside the text.

        A value image goes as a gray picture of it on its effective range, an image of the call
        with the pixel values and the range of its view (`provider_images`), an image of a message
        with those of its content part, whose keys an external provider does not know and does not
        get (`provider_messages`). Any other image goes as it is given (INF-40).

        Raises:
            InferenceRequestError: 422, before anything is sent, for a value image whose file holds
                another type than its pixel values declare or that cannot be decoded (INF-41), and for
                pixel values or ranges that cannot be valid (INF-30).
        """
        images = provider_images(input_data)
        if isinstance(input_data.prompt, list):
            messages = provider_messages(input_data.prompt)
            if images:
                for msg in reversed(messages):
                    if msg["role"] == "user":
                        text = msg["content"]
                        msg["content"] = [
                            {"type": "text", "text": text},
                            *[self._format_image(img) for img in images],
                        ]
                        break
            return messages

        content: list[dict[str, Any]] = [{"type": "text", "text": input_data.prompt}]

        if images:
            for image in images:
                content.append(self._format_image(image))

        return [{"role": "user", "content": content}]

    @staticmethod
    def _format_image(image: str | Path) -> dict[str, Any]:
        """Format an image as an OpenAI vision content block."""
        image_str = str(image)

        if image_str.startswith("data:"):
            return {
                "type": "image_url",
                "image_url": {"url": image_str},
            }

        if image_str.startswith(("http://", "https://")):
            return {
                "type": "image_url",
                "image_url": {"url": image_str},
            }

        path = Path(image_str)
        if path.is_file():
            mime_type = mimetypes.guess_type(str(path))[0] or "image/jpeg"
            data = base64.b64encode(path.read_bytes()).decode("utf-8")
            return {
                "type": "image_url",
                "image_url": {"url": f"data:{mime_type};base64,{data}"},
            }

        # Assume base64-encoded data
        return {
            "type": "image_url",
            "image_url": {"url": f"data:image/jpeg;base64,{image_str}"},
        }


@register_provider("openai")
class OpenAIProvider(OpenAICompatibleProvider):
    """OpenAI API provider."""

    def __init__(self, api_key: str, url: str = "https://api.openai.com"):
        """Initialize the provider."""
        super().__init__(url=url, api_key=api_key)

    @property
    def name(self) -> str:
        """Provider name."""
        return "openai"


@register_provider("vllm")
class VLLMProvider(OpenAICompatibleProvider):
    """vLLM provider (OpenAI-compatible API)."""

    def __init__(self, url: str, api_key: str | None = None):
        """Initialize the provider."""
        super().__init__(url=url, api_key=api_key)

    @property
    def name(self) -> str:
        """Provider name."""
        return "vllm"


@register_provider("lmstudio")
class LMStudioProvider(OpenAICompatibleProvider):
    """LM Studio provider (OpenAI-compatible API)."""

    def __init__(self, url: str, api_key: str | None = None):
        """Initialize the provider."""
        super().__init__(url=url, api_key=api_key)

    @property
    def name(self) -> str:
        """Provider name."""
        return "lmstudio"


@register_provider("litellm")
class LiteLLMProvider(OpenAICompatibleProvider):
    """LiteLLM proxy provider (OpenAI-compatible API).

    Note: LiteLLM has a known bug with base64 image forwarding to Ollama
    backends (https://github.com/BerriAI/litellm/issues/18338).
    Vision works correctly when LiteLLM routes to non-Ollama backends
    (OpenAI, vLLM, etc.) or when the backend model can fetch image URLs.
    """

    def __init__(self, url: str, api_key: str | None = None):
        """Initialize the provider."""
        super().__init__(url=url, api_key=api_key)

    @property
    def name(self) -> str:
        """Provider name."""
        return "litellm"

    async def vlm(self, input_data: VLMInput, timeout: float = 120.0) -> VLMResult:
        """Override to add think=False for Ollama reasoning models behind LiteLLM.

        The messages are built in a worker thread, as the base class builds them (API-89).
        """
        messages = await asyncio.to_thread(self._build_chat_messages, input_data)
        request_body: dict[str, Any] = {
            "model": input_data.model,
            "messages": messages,
            "temperature": input_data.temperature,
            "think": False,
        }
        if input_data.max_new_tokens is not None:
            request_body["max_tokens"] = input_data.max_new_tokens

        start = time.monotonic()
        response = await self.post("/v1/chat/completions", json=request_body, timeout=timeout)
        processing_time = time.monotonic() - start

        data = response.json()
        choice = data["choices"][0]
        usage_data = data.get("usage", {})
        generated_text = choice["message"].get("content") or ""

        return VLMResult(
            data=VLMOutput(
                generated_text=generated_text,
                usage=UsageInfo(
                    prompt_tokens=usage_data.get("prompt_tokens", 0),
                    completion_tokens=usage_data.get("completion_tokens", 0),
                    total_tokens=usage_data.get("total_tokens", 0),
                ),
            ),
            timestamp=datetime.now(tz=timezone.utc),
            processing_time=processing_time,
            metadata={"model": input_data.model, "provider": self.name},
        )
