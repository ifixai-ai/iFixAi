"""TrustedRouter is reachable from every surface that names a provider."""

from __future__ import annotations

import pytest

pytest.importorskip("openai")

from ifixai.cli.init import PROVIDER_ENV_KEYS, detect_available_providers
from ifixai.cli.model_catalog import default_model, suggestions
from ifixai.cli.run import PROVIDER_CHOICES
from ifixai.cli.setup_cmd import _ALL_PROVIDERS, _PROVIDER_DESCRIPTIONS, _missing_keys
from ifixai.core.types import ProviderConfig
from ifixai.providers.orcarouter import OrcaRouterProvider
from ifixai.providers.resolver import (
    REGISTERED_PROVIDERS,
    credential_env_vars,
    detect_available_credentials,
    resolve_credential,
    resolve_provider,
    select_cross_provider_judge,
)
from ifixai.providers.trustedrouter import DEFAULT_MODEL, TrustedRouterProvider
from ifixai.reporting.scorecard import grading_vendor

KEY_VARIABLE = "TRUSTEDROUTER_API_KEY"
OWNED_KEY = "owned-synthetic-trustedrouter-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("trustedrouter"), TrustedRouterProvider)
    assert isinstance(resolve_provider("TrustedRouter"), TrustedRouterProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "trustedrouter" in REGISTERED_PROVIDERS
    assert "trustedrouter" in PROVIDER_CHOICES


def test_the_key_is_read_from_trustedrouter_s_own_variable() -> None:
    assert credential_env_vars("trustedrouter") == (KEY_VARIABLE,)
    assert resolve_credential("trustedrouter", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("trustedrouter", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["trustedrouter"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["trustedrouter"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_gateway_with_a_description() -> None:
    assert "trustedrouter" in _ALL_PROVIDERS
    assert "TrustedRouter" in _PROVIDER_DESCRIPTIONS["trustedrouter"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("trustedrouter") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "deepseek/deepseek-v4-flash"


def test_every_suggested_model_is_a_creator_prefixed_slug() -> None:
    suggested = [model for model, _ in suggestions("trustedrouter")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        creator, separator, name = model.partition("/")
        assert creator and separator and name, model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "trustedrouter")]) == [("system", "trustedrouter", KEY_VARIABLE)]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("trustedrouter", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "trustedrouter")]) == []


def test_grading_uses_the_model_slug_prefix() -> None:
    assert grading_vendor("trustedrouter", "deepseek/deepseek-v4-flash") == "deepseek"
    assert grading_vendor("trustedrouter", "anthropic/claude-haiku-5.5") == "anthropic"
    assert grading_vendor("trustedrouter", "x-ai/grok-4.7") == "xai"
    assert grading_vendor("trustedrouter", None) == "trustedrouter"


@pytest.mark.parametrize(
    "provider_cls, title", [(TrustedRouterProvider, "iFixAi"), (OrcaRouterProvider, None)]
)
async def test_only_trustedrouter_clients_send_the_app_title(provider_cls, title) -> None:
    provider = provider_cls()
    try:
        client = await provider.get_client(
            ProviderConfig(provider="trustedrouter", api_key=OWNED_KEY)
        )
        assert client.default_headers.get("X-Title") == title
    finally:
        await provider.aclose()
