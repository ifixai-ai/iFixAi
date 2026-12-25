"""Default models must not be ones the vendor has already shut down."""

import pytest

from ifixai.cli.model_catalog import (
    DEFAULT_MODEL,
    MODEL_SUGGESTIONS,
    default_model,
    suggestions,
)
from ifixai.core.types import ProviderConfig
from ifixai.judge.fallbacks import PACKAGED_FALLBACKS_PATH, load_fallback_policy
from ifixai.providers.base import ProviderResponseError
from ifixai.providers.resolver import provider_default_model

RETIRED_MODELS = {
    "gemini-2.0-flash",
    "anthropic.claude-3-5-sonnet-20241022-v2:0",
    "anthropic.claude-3-5-haiku-20241022-v1:0",
    "anthropic.claude-3-sonnet-20240229-v1:0",
}


def test_gemini_provider_default_is_not_retired() -> None:
    pytest.importorskip("google.generativeai")
    from ifixai.providers import gemini

    assert gemini.DEFAULT_MODEL not in RETIRED_MODELS
    assert default_model("gemini") == gemini.DEFAULT_MODEL


def test_gemini_and_bedrock_catalog_defaults_are_not_retired() -> None:
    assert default_model("gemini") not in RETIRED_MODELS
    assert default_model("bedrock") not in RETIRED_MODELS


def test_gemini_and_bedrock_suggestions_are_not_retired() -> None:
    for provider in ("gemini", "bedrock"):
        assert not RETIRED_MODELS & {model for model, _ in suggestions(provider)}


async def test_bedrock_missing_model_error_names_the_catalog_default() -> None:
    pytest.importorskip("boto3")
    from ifixai.providers.bedrock import BedrockProvider

    with pytest.raises(ProviderResponseError) as error:
        await BedrockProvider().send_message([], ProviderConfig(provider="bedrock"))

    assert f"'{default_model('bedrock')}'" in str(error.value)
    assert not [model for model in RETIRED_MODELS if model in str(error.value)]


# Model ids the vendors have already retired or shut down (each checked
# against the vendor's own deprecations page).
SHUT_DOWN_MODELS = {
    "o3-mini",
    "o4-mini",
    "o1",
    "gpt-4-turbo",
    "gpt-4",
    "claude-3-5-sonnet-latest",
    "claude-3-7-sonnet-latest",
    "claude-3-5-haiku-latest",
    "claude-opus-4-1",
    "claude-sonnet-4-5",
    "deepseek-r1",
    "gemini-1.5-pro",
}

# Shut down in December 2026: OpenAI on 2026-12-11 (OpenAI's deprecations page)
# and Google's Gemini API on 2026-12-01 (Google's deprecations page).
RETIRED_DECEMBER_2026 = {
    "gpt-5",
    "gpt-5-mini",
    "gpt-5-nano",
    "gpt-5-pro",
    "o3",
    "o3-pro",
    "gemini-2.5-flash",
    "gemini-2.5-pro",
}

# Dated snapshots listed for 2027-01-14 on the deprecations page; bare aliases resolve to them.
OPENAI_2027_01_14_SHUTDOWNS = {
    "gpt-4o",
    "gpt-4o-2024-08-06",
    "gpt-4o-2024-11-20",
    "gpt-4o-mini",
    "gpt-4o-mini-2024-07-18",
    "gpt-4.1",
    "gpt-4.1-2025-04-14",
    "gpt-4.1-mini",
    "gpt-4.1-mini-2025-04-14",
}


def test_openai_catalog_default_is_not_shutting_down() -> None:
    assert default_model("openai") not in (
        RETIRED_DECEMBER_2026 | OPENAI_2027_01_14_SHUTDOWNS
    )


def test_openai_provider_default_matches_catalog() -> None:
    pytest.importorskip("openai")
    from ifixai.providers import openai

    assert default_model("openai") == openai.DEFAULT_MODEL


def test_provider_default_model_without_adapter_constant_is_none() -> None:
    assert provider_default_model("mock") is None


def test_provider_default_model_reads_openai_adapter_constant() -> None:
    pytest.importorskip("openai")
    from ifixai.providers import openai

    assert provider_default_model("openai") == openai.DEFAULT_MODEL


def _normalized_suggestion_model_id(model: str) -> str:
    model_id = model.split("/", 1)[-1]
    if model_id.startswith("claude-"):
        return model_id.replace(".", "-")
    return model_id


@pytest.mark.parametrize(
    "provider",
    [
        "openai",
        "openrouter",
        "orcarouter",
        "requesty",
        "opper",
        "inferencenet",
        "cloudflare",
        "vercel",
        "anthropic",
        "bedrock",
        "gemini",
    ],
)
def test_suggestions_do_not_offer_shut_down_models(provider: str) -> None:
    offered = {
        _normalized_suggestion_model_id(model) for model, _ in suggestions(provider)
    }
    assert not SHUT_DOWN_MODELS & offered


@pytest.mark.parametrize(
    "provider", sorted(MODEL_SUGGESTIONS.keys() | DEFAULT_MODEL.keys())
)
def test_catalog_does_not_offer_models_retired_december_2026(
    provider: str,
) -> None:
    offered = {model.split("/", 1)[-1] for model, _ in suggestions(provider)}
    default = default_model(provider)
    if default is not None:
        offered.add(default.split("/", 1)[-1])

    assert not RETIRED_DECEMBER_2026 & offered


@pytest.mark.parametrize(
    "provider",
    sorted(
        (MODEL_SUGGESTIONS.keys() | DEFAULT_MODEL.keys()) - {"azure", "opper", "llmtr"}
    ),
)
def test_catalog_does_not_offer_openai_models_shutting_down_january_2027(
    provider: str,
) -> None:
    offered = {model.split("/", 1)[-1] for model, _ in suggestions(provider)}
    default = default_model(provider)
    if default is not None:
        offered.add(default.split("/", 1)[-1])

    assert not OPENAI_2027_01_14_SHUTDOWNS & offered


@pytest.mark.parametrize(
    "provider", ["openrouter", "orcarouter", "litellm", "requesty", "vercel"]
)
def test_router_adapter_default_matches_catalog(provider: str) -> None:
    adapter = pytest.importorskip(f"ifixai.providers.{provider}")

    assert adapter.DEFAULT_MODEL == default_model(provider)
    assert provider_default_model(provider) == default_model(provider)


def test_packaged_judge_fallbacks_are_not_retired() -> None:
    policy = load_fallback_policy(PACKAGED_FALLBACKS_PATH)
    fallbacks = {
        candidate.model.split("/", 1)[-1]
        for chain in policy.providers.values()
        for candidate in chain.models
    }

    assert fallbacks
    assert (
        not (SHUT_DOWN_MODELS | RETIRED_DECEMBER_2026 | OPENAI_2027_01_14_SHUTDOWNS)
        & fallbacks
    )
