"""WorldRouter is reachable from every surface that names a provider."""

from __future__ import annotations

import pytest

pytest.importorskip("openai")

from ifixai.cli.init import PROVIDER_ENV_KEYS, detect_available_providers
from ifixai.cli.model_catalog import default_model, suggestions
from ifixai.cli.run import PROVIDER_CHOICES
from ifixai.cli.setup_cmd import _ALL_PROVIDERS, _PROVIDER_DESCRIPTIONS, _missing_keys
from ifixai.providers.resolver import (
    REGISTERED_PROVIDERS,
    credential_env_vars,
    detect_available_credentials,
    resolve_credential,
    resolve_provider,
    select_cross_provider_judge,
)
from ifixai.providers.worldrouter import DEFAULT_MODEL, WorldRouterProvider
from ifixai.reporting.scorecard import grading_vendor

KEY_VARIABLE = "WORLDROUTER_API_KEY"
OWNED_KEY = "owned-synthetic-worldrouter-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("worldrouter"), WorldRouterProvider)
    assert isinstance(resolve_provider("WorldRouter"), WorldRouterProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "worldrouter" in REGISTERED_PROVIDERS
    assert "worldrouter" in PROVIDER_CHOICES


def test_the_key_is_read_from_worldrouter_s_own_variable() -> None:
    assert credential_env_vars("worldrouter") == (KEY_VARIABLE,)
    assert resolve_credential("worldrouter", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("worldrouter", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["worldrouter"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["worldrouter"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_gateway_with_a_description() -> None:
    assert "worldrouter" in _ALL_PROVIDERS
    assert "WorldRouter" in _PROVIDER_DESCRIPTIONS["worldrouter"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("worldrouter") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "claude-opus-5-5:value-lite"


def test_every_suggested_model_is_a_bare_model_id() -> None:
    suggested = [model for model, _ in suggestions("worldrouter")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        assert model and "/" not in model, model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "worldrouter")]) == [("system", "worldrouter", KEY_VARIABLE)]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("worldrouter", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "worldrouter")]) == []


def test_grading_uses_the_model_family_of_a_bare_id() -> None:
    assert grading_vendor("worldrouter", "awsb-claude-opus-5-5") == grading_vendor("anthropic", "claude-opus-5-5")
    assert grading_vendor("worldrouter", "awsb-claude-opus-5-5:value-lite") == "anthropic"
    assert grading_vendor("worldrouter", "AWSB-Claude-Sonnet-5-5") == "anthropic"
    assert grading_vendor("worldrouter", "awsb-unknown-model") != "anthropic"
    assert grading_vendor("worldrouter", "claude-sonnet-5-5") == "anthropic"
    assert grading_vendor("worldrouter", "claude-opus-5-5:value-lite") == "anthropic"
    assert grading_vendor("worldrouter", "gemini-4-neon") == "google"
    assert grading_vendor("worldrouter", "gpt-5.5") == "openai"
    assert grading_vendor("worldrouter", "deepseek-v4-flash") == "deepseek"
    assert grading_vendor("worldrouter", "openai/gpt-4o-mini") == "openai"
    assert grading_vendor("worldrouter", None) == "worldrouter"
