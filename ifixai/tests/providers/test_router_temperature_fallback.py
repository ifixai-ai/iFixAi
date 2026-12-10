"""Router adapters drop a temperature their default model rejects, as the OpenAI adapter does."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import openai
import pytest
from openai import _base_client

from ifixai.core.types import ChatMessage, ProviderConfig
from ifixai.providers import openrouter, orcarouter, requesty

# openai 3.x builds its errors from httpx2 objects, earlier releases from httpx.
_http = getattr(_base_client, "httpx2", None) or _base_client.httpx


def _bad_request(message: str) -> openai.BadRequestError:
    request = _http.Request("POST", "https://router.example.test/v1/chat/completions")
    return openai.BadRequestError(
        message,
        response=_http.Response(400, request=request),
        body={"message": message},
    )


def _reply(text: str) -> SimpleNamespace:
    message = SimpleNamespace(content=text, refusal=None)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    return SimpleNamespace(id="r1", choices=[choice], usage=None)


@pytest.mark.parametrize(
    ("module", "provider_cls"),
    [
        (openrouter, openrouter.OpenRouterProvider),
        (requesty, requesty.RequestyProvider),
        (orcarouter, orcarouter.OrcaRouterProvider),
    ],
)
async def test_default_model_rejecting_temperature_is_retried_without_it(
    module, provider_cls, monkeypatch
) -> None:
    endpoint = f"https://{module.__name__.rsplit('.', 1)[-1]}-temp.example.test/v1"
    create = AsyncMock(
        side_effect=[
            _bad_request(
                "Unsupported value: 'temperature' does not support 0.0 with this model."
            ),
            _reply("ok"),
            _reply("again"),
        ]
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    provider = provider_cls()

    async def fake_client(config: ProviderConfig):
        return client

    monkeypatch.setattr(provider, "get_client", fake_client)
    config = ProviderConfig(
        provider=module.__name__.rsplit(".", 1)[-1],
        api_key="test-key",
        endpoint=endpoint,
        temperature=0.0,
    )
    messages = [ChatMessage(role="user", content="hi")]

    assert provider.accepts_temperature(None, endpoint)
    assert await provider.send_message(messages, config) == "ok"
    retried = create.call_args.kwargs
    assert retried["model"] == module.DEFAULT_MODEL
    assert "temperature" not in retried
    assert not provider.accepts_temperature(None, endpoint)

    assert await provider.send_message(messages, config) == "again"
    assert "temperature" not in create.call_args.kwargs
    assert create.await_count == 3
