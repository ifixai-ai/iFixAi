"""Inference.net is reachable from every surface that names a provider."""

from __future__ import annotations

import pytest

pytest.importorskip("openai")

from ifixai.cli.init import PROVIDER_ENV_KEYS, detect_available_providers
from ifixai.cli.model_catalog import default_model, suggestions
from ifixai.cli.run import PROVIDER_CHOICES
from ifixai.cli.setup_cmd import _ALL_PROVIDERS, _PROVIDER_DESCRIPTIONS, _missing_keys
from ifixai.judge.config import JudgeConfig
from ifixai.providers.inferencenet import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    InferenceNetProvider,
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

KEY_VARIABLE = "INFERENCE_API_KEY"
OWNED_KEY = "owned-synthetic-inferencenet-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("inferencenet"), InferenceNetProvider)
    assert isinstance(resolve_provider("InferenceNet"), InferenceNetProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "inferencenet" in REGISTERED_PROVIDERS
    assert "inferencenet" in PROVIDER_CHOICES


def test_the_key_is_read_from_inferencenet_s_own_variable() -> None:
    assert credential_env_vars("inferencenet") == (KEY_VARIABLE,)
    assert resolve_credential("inferencenet", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("inferencenet", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["inferencenet"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["inferencenet"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_provider_with_a_description() -> None:
    assert "inferencenet" in _ALL_PROVIDERS
    assert "Inference.net" in _PROVIDER_DESCRIPTIONS["inferencenet"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("inferencenet") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "glm-5.3"
    assert DEFAULT_BASE_URL == "https://api.inference.net/v1"


def test_every_suggested_model_resolves_to_a_known_vendor() -> None:
    suggested = [model for model, _ in suggestions("inferencenet")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        assert grading_vendor("inferencenet", model) != "inferencenet", model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "inferencenet")]) == [
        ("system", "inferencenet", KEY_VARIABLE)
    ]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("inferencenet", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "inferencenet")]) == []


@pytest.mark.parametrize(
    "model, vendor",
    [
        ("glm-5.3", "glm"),
        ("glm-5.3-flash", "glm"),
        ("moonshotai/kimi-k3.1-pro", "moonshotai"),
        ("kimi-k3.1-pro-cyber", "kimi"),
        ("deepseek-v4.1-flash-1017-cyber", "deepseek"),
        ("claude-sonnet-4-6", "anthropic"),
        ("gpt-4o-mini", "openai"),
        ("gemini-2.5-flash", "google"),
        ("inference-net/schematron-v2-small", "inference-net"),
    ],
)
def test_grading_uses_the_model_vendor_or_family(model: str, vendor: str) -> None:
    assert grading_vendor("inferencenet", model) == vendor


def test_grading_without_a_model_stays_inferencenet() -> None:
    assert grading_vendor("inferencenet", None) == "inferencenet"


def test_a_claude_system_under_test_through_inferencenet_keeps_the_self_judge_warning() -> None:
    judge = JudgeConfig(provider="anthropic", model="claude-sonnet-4-6")

    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        judge, "inferencenet", "claude-sonnet-4-6"
    )
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(
        judge, "inferencenet", "glm-5.3"
    )
