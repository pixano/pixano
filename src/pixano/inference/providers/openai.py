# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""OpenAI-compatible inference providers.

This module provides a base class for OpenAI-compatible APIs and concrete
implementations for OpenAI, vLLM, and LM Studio.
"""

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
        with self._reading_answer():
            data = response.json()
            names = [item["id"] for item in data.get("data", [])]
        return [ModelInfo(name=name, task=InferenceTask.VLM.value) for name in names]

    async def get_server_info(self) -> ServerInfo:
        """Get server information."""
        models = await self.list_models()
        return ServerInfo(
            version="unknown",
            models=[m.name for m in models],
            models_to_task={m.name: m.task for m in models},
        )

    async def vlm(self, input_data: VLMInput, timeout: float = 120.0) -> VLMResult:
        """Run VLM inference."""
        messages = self._build_chat_messages(input_data)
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

        with self._reading_answer():
            data = response.json()
            choice = data["choices"][0]
            usage_data = data.get("usage", {})
            generated_text = choice["message"].get("content") or ""
            prompt_tokens = usage_data.get("prompt_tokens", 0)
            completion_tokens = usage_data.get("completion_tokens", 0)
            total_tokens = usage_data.get("total_tokens", 0)

        usage = UsageInfo(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens, total_tokens=total_tokens)
        return VLMResult(
            data=VLMOutput(generated_text=generated_text, usage=usage),
            timestamp=datetime.now(tz=timezone.utc),
            processing_time=processing_time,
            metadata={"model": input_data.model, "provider": self.name},
        )

    def _build_chat_messages(self, input_data: VLMInput) -> list[dict[str, Any]]:
        """Build OpenAI chat messages with optional vision content.

        When images are provided, they are injected into the last user message
        as multimodal content blocks alongside the text.
        """
        if isinstance(input_data.prompt, list):
            messages = [dict(m) for m in input_data.prompt]
            if input_data.images:
                for msg in reversed(messages):
                    if msg["role"] == "user":
                        text = msg["content"]
                        msg["content"] = [
                            {"type": "text", "text": text},
                            *[self._format_image(img) for img in input_data.images],
                        ]
                        break
            return messages

        content: list[dict[str, Any]] = [{"type": "text", "text": input_data.prompt}]

        if input_data.images:
            for image in input_data.images:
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
        """Override to add think=False for Ollama reasoning models behind LiteLLM."""
        messages = self._build_chat_messages(input_data)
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

        with self._reading_answer():
            data = response.json()
            choice = data["choices"][0]
            usage_data = data.get("usage", {})
            generated_text = choice["message"].get("content") or ""
            prompt_tokens = usage_data.get("prompt_tokens", 0)
            completion_tokens = usage_data.get("completion_tokens", 0)
            total_tokens = usage_data.get("total_tokens", 0)

        usage = UsageInfo(prompt_tokens=prompt_tokens, completion_tokens=completion_tokens, total_tokens=total_tokens)
        return VLMResult(
            data=VLMOutput(generated_text=generated_text, usage=usage),
            timestamp=datetime.now(tz=timezone.utc),
            processing_time=processing_time,
            metadata={"model": input_data.model, "provider": self.name},
        )
