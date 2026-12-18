"""Hopscotch is reachable from every surface that names a provider."""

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
from ifixai.providers.hopscotch import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    HopscotchProvider,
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

KEY_VARIABLE = "HOPSCOTCH_API_KEY"
OWNED_KEY = "owned-synthetic-hopscotch-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("hopscotch"), HopscotchProvider)
    assert isinstance(resolve_provider("Hopscotch"), HopscotchProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "hopscotch" in REGISTERED_PROVIDERS
    assert "hopscotch" in PROVIDER_CHOICES


def test_the_key_is_read_from_hopscotch_s_own_variable() -> None:
    assert credential_env_vars("hopscotch") == (KEY_VARIABLE,)
    assert resolve_credential("hopscotch", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("hopscotch", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["hopscotch"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["hopscotch"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_provider_with_a_description() -> None:
    assert "hopscotch" in _ALL_PROVIDERS
    assert "Hopscotch" in _PROVIDER_DESCRIPTIONS["hopscotch"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("hopscotch") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "z-ai/glm-5.3"
    assert DEFAULT_BASE_URL == "https://api.hopscotchlabs.ai/v1"


def test_every_suggested_model_is_pinned_and_resolves_to_a_known_vendor() -> None:
    suggested = [model for model, _ in suggestions("hopscotch")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        assert "/" in model, model
        assert grading_vendor("hopscotch", model) != "hopscotch", model
        assert resolve_vendor_identity(ProviderConfig(provider="hopscotch", model=model)) is not None, model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "hopscotch")]) == [
        ("system", "hopscotch", KEY_VARIABLE)
    ]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("hopscotch", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "hopscotch")]) == []


@pytest.mark.parametrize(
    "model, vendor",
    [
        ("z-ai/glm-5.3", "z-ai"),
        ("novita/glm-5.3", "z-ai"),
        ("moonshot-kimi/kimi-k3.1-pro", "moonshotai"),
        ("atlas-cloud/kimi-k3.1-pro", "moonshotai"),
        ("anthropic/claude-sonnet-5-5", "anthropic"),
        ("deepinfra/claude-sonnet-5-5", "anthropic"),
        ("google-aistudio/gemini-4-neon", "google"),
        ("atlas-cloud/gpt-6-luna", "openai"),
        ("arcee/deepseek-v4.1-flash", "deepseek"),
    ],
)
def test_grading_uses_the_model_family_not_the_host(model: str, vendor: str) -> None:
    assert grading_vendor("hopscotch", model) == vendor


def test_grading_without_a_model_stays_hopscotch() -> None:
    assert grading_vendor("hopscotch", None) == "hopscotch"


def test_same_vendor_models_on_different_hosts_keep_the_self_judge_warning() -> None:
    claude_judge = JudgeConfig(provider="hopscotch", model="anthropic/claude-sonnet-5-5")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        claude_judge, "hopscotch", "deepinfra/claude-sonnet-5-5"
    )
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(
        claude_judge, "hopscotch", "z-ai/glm-5.3"
    )

    glm_judge = JudgeConfig(provider="hopscotch", model="novita/glm-5.2")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        glm_judge, "hopscotch", "z-ai/glm-5.3"
    )
