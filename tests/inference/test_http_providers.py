# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Unit tests for the failures of the external HTTP providers (OpenAI-compatible, LiteLLM, Ollama, Gemini).

The server is stubbed with an in-process httpx `MockTransport`, so these run with no network.
"""

import logging

import httpx
import pytest

from pixano.inference.exceptions import InferenceRequestError, ProviderConnectionError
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


def _answer(body: bytes):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=body, headers={"content-type": "application/json"})

    return handler


NOT_JSON = b"<html>maintenance</html>"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_class", "body"),
    [
        (OpenAIProvider, NOT_JSON),
        (OpenAIProvider, b'{"choices": []}'),
        (OpenAIProvider, b'{"choices": [{}]}'),
        (OpenAIProvider, b'{"choices": [{"message": {"content": "a cat"}}], "usage": []}'),
        (LiteLLMProvider, NOT_JSON),
        (LiteLLMProvider, b'{"choices": []}'),
        (OllamaProvider, b'{"id": "no choices"}'),
        (GeminiProvider, NOT_JSON),
        (GeminiProvider, b'{"candidates": []}'),
        (GeminiProvider, b'{"candidates": [{"content": {"parts": []}}]}'),
    ],
)
async def test_a_vlm_answer_that_lacks_what_the_adapter_reads_is_invalid(provider_class, body):
    """INF-35: a successful answer the adapter cannot read is the provider's fault, a bad gateway."""
    provider = _provider(provider_class, _answer(body))

    with pytest.raises(InferenceRequestError) as raised:
        await provider.vlm(VLMInput(model="a-vlm", prompt="Describe the image."))

    assert (raised.value.status_code, raised.value.code) == (502, "invalid_response")


@pytest.mark.asyncio
async def test_an_answer_pixano_cannot_read_leaves_its_cause_in_the_server_log(caplog):
    """The 502 names the provider and the error's type and message; the traceback goes to the server log."""
    provider = _provider(OpenAIProvider, _answer(b'{"choices": []}'))

    with caplog.at_level(logging.WARNING, logger="pixano.inference.providers.base"):
        with pytest.raises(InferenceRequestError):
            await provider.vlm(VLMInput(model="a-vlm", prompt="Describe the image."))

    [record] = caplog.records
    assert record.getMessage() == "The openai provider gave an answer Pixano cannot read"
    assert record.exc_info is not None and record.exc_info[0] is IndexError


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_class", "body"),
    [
        (OpenAIProvider, NOT_JSON),
        (OpenAIProvider, b'{"data": [{"name": "no id"}]}'),
        (OllamaProvider, b'{"models": [{"id": "no name"}]}'),
        (OllamaProvider, b"[]"),
        (GeminiProvider, b'{"models": [{"supportedGenerationMethods": ["generateContent"]}]}'),
    ],
)
async def test_a_model_list_that_lacks_what_the_adapter_reads_is_invalid(provider_class, body):
    """INF-35: the model list an external provider answers, which server-info reads, is checked the same way."""
    provider = _provider(provider_class, _answer(body))

    with pytest.raises(InferenceRequestError) as raised:
        await provider.get_server_info()

    assert (raised.value.status_code, raised.value.code) == (502, "invalid_response")


@pytest.mark.asyncio
async def test_a_readable_vlm_answer_is_read():
    body = b'{"choices": [{"message": {"content": "a cat"}}], "usage": {"prompt_tokens": 3, "total_tokens": 5}}'
    provider = _provider(OpenAIProvider, _answer(body))

    result = await provider.vlm(VLMInput(model="a-vlm", prompt="Describe the image."))

    assert result.data.generated_text == "a cat"
    assert (result.data.usage.prompt_tokens, result.data.usage.total_tokens) == (3, 5)
