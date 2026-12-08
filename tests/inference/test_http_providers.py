# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Unit tests for the failures of the external HTTP providers (OpenAI-compatible, LiteLLM, Ollama, Gemini).

The server is stubbed with an in-process httpx `MockTransport`, so these run with no network.
"""

import httpx
import pytest

from pixano.inference.exceptions import ProviderConnectionError
from pixano.inference.providers.gemini import GeminiProvider
from pixano.inference.providers.ollama import OllamaProvider
from pixano.inference.providers.openai import LiteLLMProvider, OpenAIProvider
from pixano.inference.types import VLMInput


def _provider(provider_class, handler):
    provider = provider_class(url="http://external.test", api_key="made-up-key")
    provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return provider


def _drop_connection(request: httpx.Request) -> httpx.Response:
    raise httpx.RemoteProtocolError("Server disconnected without sending a response.", request=request)


@pytest.mark.asyncio
@pytest.mark.parametrize("provider_class", [OpenAIProvider, LiteLLMProvider, OllamaProvider, GeminiProvider])
async def test_a_connection_dropped_before_the_answer_is_no_answer(provider_class):
    """INF-27: any transport error of the adapter is no answer, as a failure to connect is."""
    provider = _provider(provider_class, _drop_connection)

    with pytest.raises(ProviderConnectionError):
        await provider.vlm(VLMInput(model="a-vlm", prompt="Describe the image."))
    with pytest.raises(ProviderConnectionError):
        await provider.list_models()
