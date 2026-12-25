"""Router adapters drop a temperature their default model rejects, as the OpenAI adapter does."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import openai
import pytest
from openai import _base_client

from ifixai.core.types import ChatMessage, ProviderConfig
from ifixai.providers import (
    atlascloud,
    cloudflare,
    inferencenet,
    llmtr,
    openrouter,
    opper,
    orcarouter,
    requesty,
    trustedrouter,
    vercel,
)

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
        (atlascloud, atlascloud.AtlasCloudProvider),
        (cloudflare, cloudflare.CloudflareAIGatewayProvider),
        (inferencenet, inferencenet.InferenceNetProvider),
        (llmtr, llmtr.LLMTRProvider),
        (opper, opper.OpperProvider),
        (trustedrouter, trustedrouter.TrustedRouterProvider),
        (vercel, vercel.VercelAIGatewayProvider),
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


async def test_cloudflare_learns_temperature_support_for_the_gateway_in_the_environment(
    monkeypatch,
) -> None:
    monkeypatch.setenv(cloudflare.ACCOUNT_ID_ENV_VAR, "0123456789abcdef" * 2)
    monkeypatch.setenv(cloudflare.GATEWAY_ID_ENV_VAR, "temperature-test")
    create = AsyncMock(
        side_effect=[
            _bad_request("Unsupported value: 'temperature' does not support 0.0."),
            _reply("ok"),
        ]
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    provider = cloudflare.CloudflareAIGatewayProvider()
    monkeypatch.setattr(provider, "get_client", AsyncMock(return_value=client))
    config = ProviderConfig(
        provider="cloudflare", api_key="test-key", model="openai/gpt-5", temperature=0.0
    )

    assert provider.accepts_temperature(config.model, None)
    await provider.send_message([ChatMessage(role="user", content="hi")], config)
    assert not provider.accepts_temperature(config.model, None)

    monkeypatch.setenv(cloudflare.GATEWAY_ID_ENV_VAR, "another-gateway")
    assert provider.accepts_temperature(config.model, None)


def test_cloudflare_temperature_support_without_an_account_does_not_raise(
    monkeypatch,
) -> None:
    monkeypatch.delenv(cloudflare.ACCOUNT_ID_ENV_VAR, raising=False)
    provider = cloudflare.CloudflareAIGatewayProvider()

    assert provider.accepts_temperature("openai/gpt-5", None)
