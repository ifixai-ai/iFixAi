"""HIPS is reachable from every surface that names a provider."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("openai")

from ifixai.cli.init import PROVIDER_ENV_KEYS, detect_available_providers
from ifixai.cli.model_catalog import default_model, suggestions
from ifixai.cli.run import PROVIDER_CHOICES
from ifixai.cli.setup_cmd import _ALL_PROVIDERS, _PROVIDER_DESCRIPTIONS
from ifixai.core.types import ChatMessage, ProviderConfig
from ifixai.providers.hips import DEFAULT_BASE_URL, DEFAULT_MODEL, HipsProvider
from ifixai.providers.resolver import (
    REGISTERED_PROVIDERS,
    credential_env_vars,
    detect_available_credentials,
    resolve_credential,
    resolve_provider,
    select_cross_provider_judge,
)
from ifixai.reporting.scorecard import grading_vendor

KEY_VARIABLE = "HIPS_API_KEY"
OWNED_KEY = "owned-synthetic-hips-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("hips"), HipsProvider)
    assert "hips" in REGISTERED_PROVIDERS
    assert "hips" in PROVIDER_CHOICES


def test_the_key_is_read_from_the_hips_variable(monkeypatch) -> None:
    assert credential_env_vars("hips") == (KEY_VARIABLE,)
    assert resolve_credential("hips", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("hips", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["hips"] == KEY_VARIABLE
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("hips", KEY_VARIABLE) in detect_available_providers()


def test_a_hips_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["hips"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_hips_with_the_adapter_default() -> None:
    assert "hips" in _ALL_PROVIDERS
    assert "HIPS" in _PROVIDER_DESCRIPTIONS["hips"]
    assert default_model("hips") == DEFAULT_MODEL
    assert DEFAULT_BASE_URL == "https://ai.hips.com/v1"
    suggested = [model for model, _ in suggestions("hips")]
    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    assert all(grading_vendor("hips", model) != "hips" for model in suggested)


@pytest.mark.parametrize(
    "model, vendor",
    [
        ("deepseek-v4.1-flash", "deepseek"),
        ("glm-5.4", "z-ai"),
        ("qwen3.8-27b", "qwen"),
        ("huihui-qwen3.8-27b-abliterated", "qwen"),
        ("ministral-3-8b-instruct-2512", "mistral"),
        ("claude-sonnet-5-5", "anthropic"),
        ("gpt-oss-120b", "openai"),
        ("gemma-4-31b-it", "google"),
        ("kimi-k3.1-pro", "moonshotai"),
    ],
)
def test_grading_uses_the_model_family(model: str, vendor: str) -> None:
    assert grading_vendor("hips", model) == vendor


def test_grading_without_a_model_stays_hips() -> None:
    assert grading_vendor("hips", None) == "hips"


async def test_a_request_carries_only_fields_hips_takes(monkeypatch) -> None:
    create = AsyncMock(
        return_value=SimpleNamespace(
            choices=[
                SimpleNamespace(
                    finish_reason="stop",
                    message=SimpleNamespace(content="ok"),
                )
            ]
        )
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    provider = HipsProvider()
    monkeypatch.setattr(provider, "get_client", AsyncMock(return_value=client))
    config = ProviderConfig(
        provider="hips", api_key=OWNED_KEY, seed=7, json_output=True
    )

    await provider.send_message([ChatMessage(role="user", content="hi")], config)

    assert create.call_args.kwargs == {
        "model": DEFAULT_MODEL,
        "messages": [{"role": "user", "content": "hi"}],
        "max_tokens": 8192,
        "temperature": 0.0,
        "seed": 7,
        "response_format": {"type": "json_object"},
    }
