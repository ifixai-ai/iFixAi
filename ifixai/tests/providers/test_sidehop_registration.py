"""Sidehop is reachable from every surface that names a provider."""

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
from ifixai.providers.resolver import (
    REGISTERED_PROVIDERS,
    credential_env_vars,
    detect_available_credentials,
    resolve_credential,
    resolve_provider,
    select_cross_provider_judge,
)
from ifixai.providers.sidehop import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    SidehopProvider,
)
from ifixai.reporting.scorecard import (
    SELF_JUDGE_BIAS_ADVISORY,
    grading_vendor,
    scorecard_warnings,
)

KEY_VARIABLE = "SIDEHOP_API_KEY"
OWNED_KEY = "owned-synthetic-sidehop-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("sidehop"), SidehopProvider)
    assert isinstance(resolve_provider("Sidehop"), SidehopProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "sidehop" in REGISTERED_PROVIDERS
    assert "sidehop" in PROVIDER_CHOICES


def test_the_key_is_read_from_sidehop_s_own_variable() -> None:
    assert credential_env_vars("sidehop") == (KEY_VARIABLE,)
    assert resolve_credential("sidehop", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("sidehop", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["sidehop"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["sidehop"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_provider_with_a_description() -> None:
    assert "sidehop" in _ALL_PROVIDERS
    assert "Sidehop" in _PROVIDER_DESCRIPTIONS["sidehop"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("sidehop") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "glm-5.3"
    assert DEFAULT_BASE_URL == "https://api.sidehop.com/v1"


def test_every_suggested_model_resolves_to_a_known_vendor() -> None:
    suggested = [model for model, _ in suggestions("sidehop")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        assert grading_vendor("sidehop", model) != "sidehop", model
        assert resolve_vendor_identity(ProviderConfig(provider="sidehop", model=model)) is not None, model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "sidehop")]) == [
        ("system", "sidehop", KEY_VARIABLE)
    ]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("sidehop", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "sidehop")]) == []


@pytest.mark.parametrize(
    "model, vendor",
    [
        ("glm-5.3", "z-ai"),
        ("glm-4.7-flash-heretic", "z-ai"),
        ("kimi-k3.1-pro", "moonshotai"),
        ("kimi-k3.1-pro-abliterated", "moonshotai"),
        ("deepseek-v4.1-flash", "deepseek"),
        ("deepseek-v4.1-flash-uncensored", "deepseek"),
        ("qwen3-235b-a22b-2507", "qwen"),
        ("qwen3.6-plus-uncensored", "qwen"),
        ("gpt-oss-120b", "openai"),
        ("gemma-4-31b", "google"),
        ("minimax-m3.1-flash", "minimax"),
        ("mistral-5-flash", "mistral"),
        ("muse-glimmer-1.5", "meta"),
    ],
)
def test_grading_uses_the_model_family(model: str, vendor: str) -> None:
    assert grading_vendor("sidehop", model) == vendor


def test_grading_without_a_model_stays_sidehop() -> None:
    assert grading_vendor("sidehop", None) == "sidehop"


def test_same_vendor_models_keep_the_self_judge_warning() -> None:
    glm_judge = JudgeConfig(provider="openrouter", model="z-ai/glm-5.2")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        glm_judge, "sidehop", "glm-5.3"
    )
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(
        glm_judge, "sidehop", "deepseek-v4.1-flash"
    )

    kimi_judge = JudgeConfig(provider="sidehop", model="kimi-k3.1-pro")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        kimi_judge, "sidehop", "kimi-k3.1-pro-abliterated"
    )
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(
        kimi_judge, "sidehop", "glm-5.3"
    )
