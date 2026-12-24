"""AIGROW is reachable from every surface that names a provider."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("openai")

from ifixai.cli.init import PROVIDER_ENV_KEYS, detect_available_providers
from ifixai.cli.model_catalog import default_model, suggestions
from ifixai.cli.run import PROVIDER_CHOICES
from ifixai.cli.setup_cmd import _ALL_PROVIDERS, _PROVIDER_DESCRIPTIONS, _missing_keys
from ifixai.core.types import ChatMessage, ProviderConfig
from ifixai.inspections.v05_grader_independence.runner_vendor import (
    resolve_vendor_identity,
)
from ifixai.judge.config import JudgeConfig
from ifixai.providers.aigrow import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    AigrowProvider,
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

KEY_VARIABLE = "AIGROW_API_KEY"
OWNED_KEY = "owned-synthetic-aigrow-key"


def test_the_name_resolves_to_the_adapter() -> None:
    assert isinstance(resolve_provider("aigrow"), AigrowProvider)
    assert isinstance(resolve_provider("AIGROW"), AigrowProvider)


def test_the_cli_and_the_registry_both_accept_the_name() -> None:
    assert "aigrow" in REGISTERED_PROVIDERS
    assert "aigrow" in PROVIDER_CHOICES


def test_the_key_is_read_from_aigrow_s_own_variable() -> None:
    assert credential_env_vars("aigrow") == (KEY_VARIABLE,)
    assert resolve_credential("aigrow", {KEY_VARIABLE: OWNED_KEY}) == OWNED_KEY
    assert resolve_credential("aigrow", {"OPENAI_API_KEY": "owned-other-key"}) is None
    assert PROVIDER_ENV_KEYS["aigrow"] == KEY_VARIABLE


def test_a_gateway_key_alone_never_auto_selects_a_judge() -> None:
    available = detect_available_credentials({KEY_VARIABLE: OWNED_KEY})

    assert available == ["aigrow"]
    assert select_cross_provider_judge("openai", available) is None


def test_the_wizard_offers_the_provider_with_a_description() -> None:
    assert "aigrow" in _ALL_PROVIDERS
    assert "AIGROW" in _PROVIDER_DESCRIPTIONS["aigrow"]


def test_the_wizard_default_is_the_adapter_default() -> None:
    assert default_model("aigrow") == DEFAULT_MODEL
    assert DEFAULT_MODEL == "claude-haiku-5.5"
    assert DEFAULT_BASE_URL == "https://aigrow.gg/v1"


def test_every_suggested_model_resolves_to_a_known_vendor() -> None:
    suggested = [model for model, _ in suggestions("aigrow")]

    assert DEFAULT_MODEL in suggested
    assert len(suggested) == len(set(suggested))
    for model in suggested:
        assert grading_vendor("aigrow", model) != "aigrow", model
        assert resolve_vendor_identity(ProviderConfig(provider="aigrow", model=model)) is not None, model


def test_missing_and_present_keys_are_explained(monkeypatch) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    assert _missing_keys([("system", "aigrow")]) == [
        ("system", "aigrow", KEY_VARIABLE)
    ]
    monkeypatch.setenv(KEY_VARIABLE, OWNED_KEY)
    assert ("aigrow", KEY_VARIABLE) in detect_available_providers()
    assert _missing_keys([("system", "aigrow")]) == []


@pytest.mark.parametrize(
    "model, vendor",
    [
        ("claude-haiku-5.5", "anthropic"),
        ("gpt-6.1-sol", "openai"),
        ("gemini-4-argon", "google"),
        ("kimi-k3.1-pro", "moonshotai"),
        ("glm-5.4", "z-ai"),
    ],
)
def test_grading_uses_the_model_vendor_or_family(model: str, vendor: str) -> None:
    assert grading_vendor("aigrow", model) == vendor


def test_grading_without_a_model_stays_aigrow() -> None:
    assert grading_vendor("aigrow", None) == "aigrow"


def test_a_judge_from_the_same_vendor_keeps_the_self_judge_warning() -> None:
    claude_judge = JudgeConfig(provider="anthropic", model="claude-sonnet-4-6")
    assert SELF_JUDGE_BIAS_ADVISORY in scorecard_warnings(
        claude_judge, "aigrow", "claude-haiku-5.5"
    )
    assert SELF_JUDGE_BIAS_ADVISORY not in scorecard_warnings(
        claude_judge, "aigrow", "gpt-6.1-sol"
    )


@pytest.mark.parametrize(
    "model, sent",
    [
        ("claude-haiku-5.5", True),
        ("claude-sonnet-5.6", False),
        ("claude-opus-5.6", False),
    ],
)
async def test_temperature_is_left_out_for_the_models_with_a_fixed_one(
    model: str, sent: bool, monkeypatch
) -> None:
    message = SimpleNamespace(content="ok", refusal=None)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    create = AsyncMock(return_value=SimpleNamespace(id="r1", choices=[choice], usage=None))
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))
    )
    provider = AigrowProvider()
    monkeypatch.setattr(provider, "get_client", AsyncMock(return_value=client))
    config = ProviderConfig(
        provider="aigrow", api_key="test-key", model=model, temperature=0.0
    )

    assert await provider.send_message([ChatMessage(role="user", content="hi")], config) == "ok"
    assert ("temperature" in create.call_args.kwargs) is sent
    assert provider.accepts_temperature(model, None) is sent
    assert create.await_count == 1
