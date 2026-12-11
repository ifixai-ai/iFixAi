"""AtmoRouter is reachable from every surface that names a provider."""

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
from ifixai.providers.atmorouter import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    AtmoRouterProvider,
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

KEY_VARIABLE = "ATMOROUTER_API_KEY"
OWNED_KEY = "owned-synthetic-atmorouter-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("atmorouter"), AtmoRouterProvider)
    assert isinstance(resolve_provider("AtmoRouter"), AtmoRouterProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "atmorouter" in REGISTERED_PROVIDERS
    assert "atmorouter" in PROVIDER_CHOICES


def test_the_key_is_read_from_atmorouter_s_own_variable() -> None:
    assert credential_env_vars("atmorouter") == (KEY_VARIABLE,)
    assert resolve_credential("atmorouter", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("atmorouter", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["atmorouter"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["atmorouter"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_provider_with_a_description() -> None:
    assert "atmorouter" in _ALL_PROVIDERS
    assert "AtmoRouter" in _PROVIDER_DESCRIPTIONS["atmorouter"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("atmorouter") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "zai/glm-5.4"
    assert DEFAULT_BASE_URL == "https://atmorouter.dev/v1"


def test_every_suggested_model_resolves_to_a_known_vendor() -> None:
    suggested = [model for model, _ in suggestions("atmorouter")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        assert grading_vendor("atmorouter", model) != "atmorouter", model
        assert resolve_vendor_identity(ProviderConfig(provider="atmorouter", model=model)) is not None, model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "atmorouter")]) == [
        ("system", "atmorouter", KEY_VARIABLE)
    ]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("atmorouter", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "atmorouter")]) == []


@pytest.mark.parametrize(
    "model, vendor",
    [
        ("zai/glm-5.4", "z-ai"),
        ("zai/glm-5.3-flash", "z-ai"),
        ("ds/deepseek-v4-pro", "deepseek"),
        ("ds/deepseek-flash", "deepseek"),
        ("grok/grok-4.7", "xai"),
    ],
)
def test_grading_uses_the_model_family_not_the_route(model: str, vendor: str) -> None:
    assert grading_vendor("atmorouter", model) == vendor


def test_grading_without_a_model_stays_atmorouter() -> None:
    assert grading_vendor("atmorouter", None) == "atmorouter"


def test_same_vendor_models_on_different_routes_keep_the_self_judge_warning() -> None:
    glm_judge = JudgeConfig(provider="openrouter", model="z-ai/glm-5.2")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        glm_judge, "atmorouter", "zai/glm-5.4"
    )
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(
        glm_judge, "atmorouter", "ds/deepseek-v4-pro"
    )

    grok_judge = JudgeConfig(provider="atmorouter", model="grok/grok-4.7")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        grok_judge, "openrouter", "x-ai/grok-4.6"
    )
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(
        grok_judge, "atmorouter", "zai/glm-5.4"
    )
