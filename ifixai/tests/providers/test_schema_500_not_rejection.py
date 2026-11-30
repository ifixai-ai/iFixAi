"""A generic HTTP 500 is not a refusal of the strict judge schema."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import openai
import pytest
from openai import _base_client

from ifixai.providers.base import (
    ProviderSchemaRejectedError,
    create_chat_completion_json_fallback,
)

_SCHEMA = {"type": "json_schema", "json_schema": {"name": "verdict"}}


# openai 3.x uses httpx2, while earlier releases use httpx.
_http = getattr(_base_client, "httpx2", None) or _base_client.httpx


def server_error(message: str) -> openai.InternalServerError:
    request = _http.Request("POST", "https://api.example.test/v1/chat/completions")
    return openai.InternalServerError(
        message,
        response=_http.Response(500, request=request),
        body={"error": {"message": message}},
    )


def _client(create: AsyncMock) -> SimpleNamespace:
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


@pytest.mark.parametrize("message", ["Internal Server Error", "upstream provider unavailable"])
async def test_transient_500_is_not_a_schema_rejection(message: str) -> None:
    error = server_error(message)
    create = AsyncMock(side_effect=error)
    with pytest.raises(openai.InternalServerError) as caught:
        await create_chat_completion_json_fallback(_client(create), response_format=_SCHEMA)
    assert caught.value is error
    assert create.await_count == 1


async def test_500_naming_the_schema_is_still_a_rejection() -> None:
    create = AsyncMock(side_effect=server_error("json_schema response_format is not supported"))
    with pytest.raises(ProviderSchemaRejectedError):
        await create_chat_completion_json_fallback(_client(create), response_format=_SCHEMA)


async def test_four_consecutive_500s_keep_the_strict_schema() -> None:
    response_formats = []

    def respond(request):
        response_formats.append(json.loads(request.content)["response_format"])
        return _http.Response(
            500,
            headers={"retry-after-ms": "1"},
            json={"error": {"message": "upstream provider unavailable"}},
        )

    async with openai.AsyncOpenAI(
        api_key="test",
        base_url="https://api.example.test/v1",
        max_retries=3,
        http_client=_http.AsyncClient(transport=_http.MockTransport(respond)),
    ) as client:
        with pytest.raises(openai.InternalServerError):
            await create_chat_completion_json_fallback(
                client, model="test-model", messages=[], response_format=_SCHEMA,
            )

    assert response_formats == [_SCHEMA] * 4
