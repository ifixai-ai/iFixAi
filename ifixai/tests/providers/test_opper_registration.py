"""Opper is reachable from every surface that names a provider."""

from __future__ import annotations

import pytest

pytest.importorskip("openai")

from ifixai.cli.init import PROVIDER_ENV_KEYS, detect_available_providers
from ifixai.cli.model_catalog import default_model, suggestions
from ifixai.cli.run import PROVIDER_CHOICES
from ifixai.cli.setup_cmd import _ALL_PROVIDERS, _PROVIDER_DESCRIPTIONS, _missing_keys
from ifixai.judge.config import JudgeConfig
from ifixai.providers.opper import DEFAULT_MODEL, OpperProvider
from ifixai.providers.resolver import (
    REGISTERED_PROVIDERS,
    credential_env_vars,
    detect_available_credentials,
    resolve_credential,
    resolve_provider,
    select_cross_provider_judge,
)
from ifixai.reporting.scorecard import (
    SELF_JUDGE_BIAS_ADVISORY,
    grading_vendor,
    scorecard_warnings,
)

KEY_VARIABLE = "OPPER_API_KEY"
OWNED_KEY = "owned-synthetic-opper-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("opper"), OpperProvider)
    assert isinstance(resolve_provider("Opper"), OpperProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "opper" in REGISTERED_PROVIDERS
    assert "opper" in PROVIDER_CHOICES


def test_the_key_is_read_from_opper_s_own_variable() -> None:
    assert credential_env_vars("opper") == (KEY_VARIABLE,)
    assert resolve_credential("opper", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("opper", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["opper"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["opper"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_gateway_with_a_description() -> None:
    assert "opper" in _ALL_PROVIDERS
    assert "Opper" in _PROVIDER_DESCRIPTIONS["opper"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("opper") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "gpt-6-luna"


def test_every_suggested_model_is_a_pool_name_with_a_known_vendor() -> None:
    suggested = [model for model, _ in suggestions("opper")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        assert "/" not in model, model
        assert grading_vendor("opper", model) != "opper", model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "opper")]) == [("system", "opper", KEY_VARIABLE)]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("opper", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "opper")]) == []


@pytest.mark.parametrize("model, vendor", [
    ("claude-sonnet-4-6", "anthropic"),
    ("gpt-4o-mini", "openai"),
    ("gpt-6-luna", "openai"),
    ("gemini-3.6-flash", "google"),
    ("deepseek-v4-pro", "deepseek"),
    ("qwen3.8-27b", "qwen"),
    ("aws/claude-sonnet-4-6-eu", "anthropic"),
    ("azure/gpt-5.5", "openai"),
    ("nebius/Qwen/Qwen3.8-27B", "qwen"),
])
def test_grading_uses_the_model_family_not_the_route(model: str, vendor: str) -> None:
    assert grading_vendor("opper", model) == vendor


def test_grading_without_a_model_stays_opper() -> None:
    assert grading_vendor("opper", None) == "opper"


def test_a_claude_system_under_test_through_opper_keeps_the_self_judge_warning() -> None:
    judge = JudgeConfig(provider="anthropic", model="claude-sonnet-4-6")

    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(judge, "opper", "claude-sonnet-4-6")
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(judge, "opper", "gpt-6-luna")
