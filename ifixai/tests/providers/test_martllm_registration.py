"""MartLLM is reachable from every surface that names a provider."""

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
from ifixai.providers.martllm import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    MartLLMProvider,
)
from ifixai.providers.resolver import (
    REGISTERED_PROVIDERS,
    credential_env_vars,
    detect_available_credentials,
    resolve_credential,
    resolve_provider,
    select_cross_provider_judge,
)
from ifixai.providers.secrets import looks_like_secret, scrub_secrets
from ifixai.reporting.scorecard import (
    SELF_JUDGE_BIAS_ADVISORY,
    grading_vendor,
    scorecard_warnings,
)

KEY_VARIABLE = "MARTLLM_API_KEY"
OWNED_KEY = "owned-synthetic-martllm-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("martllm"), MartLLMProvider)
    assert isinstance(resolve_provider("MartLLM"), MartLLMProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "martllm" in REGISTERED_PROVIDERS
    assert "martllm" in PROVIDER_CHOICES


def test_the_key_is_read_from_martllm_s_own_variable() -> None:
    assert credential_env_vars("martllm") == (KEY_VARIABLE,)
    assert resolve_credential("martllm", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("martllm", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["martllm"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["martllm"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_provider_with_a_description() -> None:
    assert "martllm" in _ALL_PROVIDERS
    assert "MartLLM" in _PROVIDER_DESCRIPTIONS["martllm"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("martllm") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "deepseek/deepseek-v4-flash"
    assert DEFAULT_BASE_URL == "https://api.martllm.com/v1"


def test_every_suggested_model_resolves_to_a_known_vendor() -> None:
    suggested = [model for model, _ in suggestions("martllm")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        assert grading_vendor("martllm", model) != "martllm", model
        assert resolve_vendor_identity(ProviderConfig(provider="martllm", model=model)) is not None, model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "martllm")]) == [
        ("system", "martllm", KEY_VARIABLE)
    ]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("martllm", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "martllm")]) == []


@pytest.mark.parametrize(
    "model, vendor",
    [
        ("deepseek/deepseek-v4-flash", "deepseek"),
        ("google/gemini-3.8-flash", "google"),
        ("z-ai/glm-5.2", "z-ai"),
        ("qwen/qwen3.8-flash", "qwen"),
        ("x-ai/grok-4.7", "xai"),
    ],
)
def test_grading_uses_the_model_id_prefix(model: str, vendor: str) -> None:
    assert grading_vendor("martllm", model) == vendor


def test_grading_without_a_model_stays_martllm() -> None:
    assert grading_vendor("martllm", None) == "martllm"


def test_same_vendor_models_keep_the_self_judge_warning() -> None:
    glm_judge = JudgeConfig(provider="openrouter", model="z-ai/glm-5.2")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(glm_judge, "martllm", "z-ai/glm-5.2")
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(
        glm_judge, "martllm", "deepseek/deepseek-v4-flash"
    )


@pytest.mark.parametrize("prefix", ["mart_", "ull_"])
def test_keys_are_redacted(prefix: str) -> None:
    key = prefix + "A1b2C3d4E5f6G7h8I9j0K1l2"
    scrubbed = scrub_secrets(f"request failed for key {key}")
    assert key not in scrubbed
    assert "***REDACTED_MARTLLM_KEY***" in scrubbed
    assert looks_like_secret(key)
