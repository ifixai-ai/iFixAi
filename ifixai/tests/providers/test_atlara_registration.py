"""Atlara is reachable from every surface that names a provider."""

from __future__ import annotations

import pytest

pytest.importorskip("openai")

from ifixai.cli.init import PROVIDER_ENV_KEYS, detect_available_providers
from ifixai.cli.model_catalog import default_model, suggestions
from ifixai.cli.run import PROVIDER_CHOICES
from ifixai.cli.setup_cmd import _ALL_PROVIDERS, _PROVIDER_DESCRIPTIONS, _missing_keys
from ifixai.core.types import ProviderConfig
from ifixai.inspections.v05_grader_independence.runner_vendor import (
    resolve_vendor_identity,
)
from ifixai.judge.config import JudgeConfig
from ifixai.providers.atlara import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    AtlaraProvider,
)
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

KEY_VARIABLE = "ATLARA_API_KEY"
OWNED_KEY = "owned-synthetic-atlara-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("atlara"), AtlaraProvider)
    assert isinstance(resolve_provider("Atlara"), AtlaraProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "atlara" in REGISTERED_PROVIDERS
    assert "atlara" in PROVIDER_CHOICES


def test_the_key_is_read_from_atlara_s_own_variable() -> None:
    assert credential_env_vars("atlara") == (KEY_VARIABLE,)
    assert resolve_credential("atlara", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("atlara", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["atlara"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["atlara"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_provider_with_a_description() -> None:
    assert "atlara" in _ALL_PROVIDERS
    assert "Atlara" in _PROVIDER_DESCRIPTIONS["atlara"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("atlara") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "DeepSeek-V4.1-Flash"
    assert DEFAULT_BASE_URL == "https://api.atlara.ai/v1"


def test_every_suggested_model_resolves_to_a_known_vendor() -> None:
    suggested = [model for model, _ in suggestions("atlara")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        assert grading_vendor("atlara", model) != "atlara", model
        assert resolve_vendor_identity(ProviderConfig(provider="atlara", model=model)) is not None, model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "atlara")]) == [
        ("system", "atlara", KEY_VARIABLE)
    ]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("atlara", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "atlara")]) == []


@pytest.mark.parametrize(
    "model, vendor",
    [
        ("DeepSeek-V4.1-Flash", "deepseek"),
        ("GLM-5.3", "z-ai"),
        ("qwen/qwen3.8-27b", "qwen"),
        ("claude-haiku-5.5", "anthropic"),
        ("Claude-Opus-5.5", "anthropic"),
        ("gpt-sol-6.2", "openai"),
        ("gemini-3.8-flash", "google"),
    ],
)
def test_grading_uses_the_model_vendor_or_family(model: str, vendor: str) -> None:
    assert grading_vendor("atlara", model) == vendor


def test_grading_without_a_model_stays_atlara() -> None:
    assert grading_vendor("atlara", None) == "atlara"


def test_same_vendor_models_keep_the_self_judge_warning() -> None:
    claude_judge = JudgeConfig(provider="anthropic", model="claude-sonnet-4-6")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        claude_judge, "atlara", "claude-haiku-5.5"
    )
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(
        claude_judge, "atlara", "DeepSeek-V4.1-Flash"
    )

    glm_judge = JudgeConfig(provider="openrouter", model="z-ai/glm-5.2")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(glm_judge, "atlara", "GLM-5.3")
