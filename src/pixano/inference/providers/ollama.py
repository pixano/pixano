# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Ollama inference provider.

Uses the Ollama-native ``/api/tags`` for model listing and the
OpenAI-compatible ``/v1/chat/completions`` for VLM inference.
"""

from ..registry import register_provider
from ..types import InferenceTask, ModelInfo
from .openai import OpenAICompatibleProvider


@register_provider("ollama")
class OllamaProvider(OpenAICompatibleProvider):
    """Ollama provider."""

    def __init__(self, url: str = "http://localhost:11434", api_key: str | None = None):
        """Initialize the provider."""
        super().__init__(url=url, api_key=api_key)

    @property
    def name(self) -> str:
        """Provider name."""
        return "ollama"

    async def list_models(self, task: InferenceTask | None = None) -> list[ModelInfo]:
        """List available models."""
        if task is not None and task != InferenceTask.VLM:
            return []
        response = await self.get("/api/tags")
        with self._reading_answer():
            data = response.json()
            names = [model["name"] for model in data.get("models", [])]
        return [ModelInfo(name=name, task=InferenceTask.VLM.value) for name in names]
