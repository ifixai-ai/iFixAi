"""Morse is reachable from every surface that names a provider."""

from __future__ import annotations

import pytest

pytest.importorskip("openai")

from ifixai.cli.init import PROVIDER_ENV_KEYS, detect_available_providers
from ifixai.cli.model_catalog import default_model, suggestions
from ifixai.cli.run import PROVIDER_CHOICES
from ifixai.cli.setup_cmd import _ALL_PROVIDERS, _PROVIDER_DESCRIPTIONS, _missing_keys
from ifixai.providers.morse import DEFAULT_MODEL, MorseProvider
from ifixai.providers.resolver import (
    REGISTERED_PROVIDERS,
    credential_env_vars,
    detect_available_credentials,
    resolve_credential,
    resolve_provider,
    select_cross_provider_judge,
)
from ifixai.reporting.scorecard import grading_vendor

KEY_VARIABLE = "MORSE_API_KEY"
OWNED_KEY = "owned-synthetic-morse-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("morse"), MorseProvider)
    assert isinstance(resolve_provider("Morse"), MorseProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "morse" in REGISTERED_PROVIDERS
    assert "morse" in PROVIDER_CHOICES


def test_the_key_is_read_from_morse_s_own_variable() -> None:
    assert credential_env_vars("morse") == (KEY_VARIABLE,)
    assert resolve_credential("morse", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("morse", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["morse"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["morse"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_gateway_with_a_description() -> None:
    assert "morse" in _ALL_PROVIDERS
    assert "Morse" in _PROVIDER_DESCRIPTIONS["morse"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("morse") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "z-ai/glm-5.3-flash-uncensored"


def test_every_suggested_model_is_a_creator_prefixed_slug() -> None:
    suggested = [model for model, _ in suggestions("morse")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        creator, separator, name = model.partition("/")
        assert creator and separator and name, model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "morse")]) == [("system", "morse", KEY_VARIABLE)]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("morse", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "morse")]) == []


def test_grading_uses_the_model_slug_prefix() -> None:
    assert grading_vendor("morse", "z-ai/glm-5.3-flash-uncensored") == "z-ai"
    assert grading_vendor("morse", "deepseek-ai/deepseek-v4.1-flash-uncensored") == "deepseek"
    assert grading_vendor("morse", None) == "morse"
