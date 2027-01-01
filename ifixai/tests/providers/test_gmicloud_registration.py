"""GMI Cloud is reachable from every surface that names a provider."""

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
from ifixai.providers.gmicloud import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    GMICloudProvider,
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

KEY_VARIABLE = "GMI_API_KEY"
OWNED_KEY = "owned-synthetic-gmicloud-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("gmicloud"), GMICloudProvider)
    assert isinstance(resolve_provider("GMICloud"), GMICloudProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "gmicloud" in REGISTERED_PROVIDERS
    assert "gmicloud" in PROVIDER_CHOICES


def test_the_key_is_read_from_gmi_cloud_s_own_variable() -> None:
    assert credential_env_vars("gmicloud") == (KEY_VARIABLE,)
    assert resolve_credential("gmicloud", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("gmicloud", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["gmicloud"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["gmicloud"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_provider_with_a_description() -> None:
    assert "gmicloud" in _ALL_PROVIDERS
    assert "GMI Cloud" in _PROVIDER_DESCRIPTIONS["gmicloud"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("gmicloud") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "deepseek-ai/DeepSeek-V4.1-Flash"
    assert DEFAULT_BASE_URL == "https://api.gmi-serving.com/v1"


def test_every_suggested_model_resolves_to_a_known_vendor() -> None:
    suggested = [model for model, _ in suggestions("gmicloud")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        assert grading_vendor("gmicloud", model) != "gmicloud", model
        assert resolve_vendor_identity(ProviderConfig(provider="gmicloud", model=model)) is not None, model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "gmicloud")]) == [
        ("system", "gmicloud", KEY_VARIABLE)
    ]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("gmicloud", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "gmicloud")]) == []


@pytest.mark.parametrize(
    "model, vendor",
    [
        ("deepseek-ai/DeepSeek-V4.1-Flash", "deepseek"),
        ("Qwen/Qwen3.8-27B", "qwen"),
        ("MiniMaxAI/MiniMax-M4", "minimax"),
        ("zai-org/GLM-5.1-FP8", "z-ai"),
        ("anthropic/claude-sonnet-4.6", "anthropic"),
        ("openai/gpt-6-luna", "openai"),
    ],
)
def test_grading_uses_the_model_vendor_or_family(model: str, vendor: str) -> None:
    assert grading_vendor("gmicloud", model) == vendor


def test_grading_without_a_model_stays_gmicloud() -> None:
    assert grading_vendor("gmicloud", None) == "gmicloud"


def test_same_vendor_models_keep_the_self_judge_warning() -> None:
    claude_judge = JudgeConfig(provider="anthropic", model="claude-sonnet-4-6")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        claude_judge, "gmicloud", "anthropic/claude-sonnet-4.6"
    )
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(
        claude_judge, "gmicloud", "deepseek-ai/DeepSeek-V4.1-Flash"
    )

    deepseek_judge = JudgeConfig(provider="openrouter", model="deepseek/deepseek-v4.1-flash")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        deepseek_judge, "gmicloud", "deepseek-ai/DeepSeek-V4.1-Flash"
    )
