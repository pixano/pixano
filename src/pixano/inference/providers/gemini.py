# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Google Gemini inference provider.

Uses the Google Generative AI REST API directly via httpx.
Authentication is via API key passed as a query parameter.

A value image of the call goes as a gray picture of it on its effective range, and
one of another type than its pixel values declare is refused before anything is
sent (`gray_pictures`, INF-40, INF-41). The pictures are painted in a worker thread:
the event loop of the app goes on answering meanwhile (API-89).
"""

import asyncio
import base64
import mimetypes
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote_to_bytes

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
from .gray_pictures import provider_images


@register_provider("gemini")
class GeminiProvider(HTTPProvider):
    """Google Gemini provider using the Generative AI REST API."""

    def __init__(self, api_key: str, url: str = "https://generativelanguage.googleapis.com"):
        """Initialize the provider."""
        super().__init__(url)
        self._api_key = api_key

    @property
    def name(self) -> str:
        """Provider name."""
        return "gemini"

    async def _request(
        self,
        method: Literal["GET", "POST", "PUT", "DELETE"],
        path: str,
        timeout: int | float = 60,
        **kwargs: Any,
    ) -> httpx.Response:
        """Inject API key as query parameter."""
        separator = "&" if "?" in path else "?"
        path = f"{path}{separator}key={self._api_key}"
        return await super()._request(method, path, timeout=timeout, **kwargs)

    async def list_models(self, task: InferenceTask | None = None) -> list[ModelInfo]:
        """List available models (VLM only)."""
        if task is not None and task != InferenceTask.VLM:
            return []
        response = await self.get("/v1beta/models")
        data = response.json()
        models: list[ModelInfo] = []
        for model in data.get("models", []):
            methods = model.get("supportedGenerationMethods", [])
            if "generateContent" in methods:
                model_name = model["name"].removeprefix("models/")
                models.append(ModelInfo(name=model_name, task=InferenceTask.VLM.value))
        return models

    async def get_server_info(self) -> ServerInfo:
        """Get server information."""
        models = await self.list_models()
        return ServerInfo(
            version="unknown",
            models=[m.name for m in models],
            models_to_task={m.name: m.task for m in models},
        )

    async def vlm(self, input_data: VLMInput, timeout: float = 60.0) -> VLMResult:
        """Run VLM inference.

        A value image of ``images`` goes as a gray picture of it on its effective range, with the
        pixel values and the range of its view (`provider_images`, INF-40), painted in a worker thread
        so that the event loop of the app does not wait for it (API-89). A prompt given as messages
        goes as their text, its images included.

        Raises:
            InferenceRequestError: 422, before anything is sent, for a value image whose file holds
                another type than its pixel values declare or that cannot be decoded (INF-41), and for
                pixel values or ranges that cannot be valid (INF-30).
        """
        parts: list[dict[str, Any]] = []

        images = await asyncio.to_thread(provider_images, input_data)
        if images:
            for image in images:
                parts.append(self._format_image(image))

        prompt_text = input_data.prompt if isinstance(input_data.prompt, str) else str(input_data.prompt)
        parts.append({"text": prompt_text})

        request_body: dict[str, Any] = {
            "contents": [{"parts": parts}],
            "generationConfig": {
                "maxOutputTokens": input_data.max_new_tokens,
                "temperature": input_data.temperature,
            },
        }

        start = time.monotonic()
        response = await self.post(
            f"/v1beta/models/{input_data.model}:generateContent",
            json=request_body,
            timeout=timeout,
        )
        processing_time = time.monotonic() - start

        data = response.json()
        candidate = data["candidates"][0]
        generated_text = candidate["content"]["parts"][0]["text"]
        usage_metadata = data.get("usageMetadata", {})

        return VLMResult(
            data=VLMOutput(
                generated_text=generated_text,
                usage=UsageInfo(
                    prompt_tokens=usage_metadata.get("promptTokenCount", 0),
                    completion_tokens=usage_metadata.get("candidatesTokenCount", 0),
                    total_tokens=usage_metadata.get("totalTokenCount", 0),
                ),
            ),
            timestamp=datetime.now(tz=timezone.utc),
            processing_time=processing_time,
            metadata={"model": input_data.model, "provider": "gemini"},
        )

    @staticmethod
    def _format_image(image: str | Path) -> dict[str, Any]:
        """Format an image as a Gemini inlineData part.

        A ``data:`` URI, as the images of a dataset come, goes as its type and its data in base64.
        """
        image_str = str(image)

        if image_str.startswith("data:"):
            mime_type, data = _inline_data(image_str)
            return {"inlineData": {"mimeType": mime_type, "data": data}}

        path = Path(image_str)
        if path.is_file():
            mime_type = mimetypes.guess_type(str(path))[0] or "image/jpeg"
            data = base64.b64encode(path.read_bytes()).decode("utf-8")
            return {"inlineData": {"mimeType": mime_type, "data": data}}

        # For URLs, Gemini doesn't support direct URLs in inlineData,
        # so we assume non-URL strings are base64-encoded data
        if image_str.startswith(("http://", "https://")):
            # Gemini supports fileData for URIs but for simplicity
            # we'll use the same base64 approach
            return {"inlineData": {"mimeType": "image/jpeg", "data": image_str}}

        # Assume base64-encoded data
        return {"inlineData": {"mimeType": "image/jpeg", "data": image_str}}


def _inline_data(uri: str) -> tuple[str, str]:
    """The type and the base64 data of a ``data:`` URI (RFC 2397), as Gemini's ``inlineData`` takes them.

    The data of a URI in base64 goes as it is; percent-encoded data goes in base64. A URI that names
    no type goes as a JPEG, as an image of unknown type does here.
    """
    header, _, data = uri.partition(",")
    if not header.lower().endswith(";base64"):
        data = base64.b64encode(unquote_to_bytes(data)).decode("ascii")
    mime_type = header.removeprefix("data:").split(";")[0]
    return mime_type or "image/jpeg", data
