"""Null content/parts and thought-only parts must not crash or leak reasoning."""

from types import SimpleNamespace

import pytest

from ifixai.core.types import ChatMessage, ProviderConfig
from ifixai.providers.base import ProviderEmptyContentError, ProviderTruncatedError


def _patch_transport(monkeypatch, gemini_mod, response_factory):
    class OwnedTransport:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def generate_content(self, request, **kwargs):
            return response_factory()

    monkeypatch.setattr(gemini_mod, "GenerativeServiceAsyncClient", lambda **kwargs: OwnedTransport())


@pytest.mark.asyncio
@pytest.mark.parametrize("candidate", [
    SimpleNamespace(content=None, finish_reason=SimpleNamespace(name="SAFETY")),
    SimpleNamespace(content=SimpleNamespace(parts=None), finish_reason=SimpleNamespace(name="STOP")),
])
async def test_null_content_or_parts_raises_empty_content(monkeypatch, candidate):
    pytest.importorskip("google.generativeai")
    from ifixai.providers import gemini

    monkeypatch.setattr(
        gemini.genai.GenerativeModel,
        "generate_content_async",
        lambda self, *args, **kwargs: _async_return(SimpleNamespace(candidates=[candidate])),
    )
    _patch_transport(monkeypatch, gemini, lambda: None)

    with pytest.raises(ProviderEmptyContentError):
        await gemini.GeminiProvider().send_message(
            [ChatMessage(role="user", content="Question")],
            ProviderConfig(provider="gemini", api_key="synthetic-owned-key", max_retries=0),
        )


@pytest.mark.asyncio
async def test_null_content_with_max_tokens_preserves_truncation(monkeypatch):
    pytest.importorskip("google.generativeai")
    from ifixai.providers import gemini

    candidate = SimpleNamespace(content=None, finish_reason=SimpleNamespace(name="MAX_TOKENS"))
    monkeypatch.setattr(
        gemini.genai.GenerativeModel,
        "generate_content_async",
        lambda self, *args, **kwargs: _async_return(SimpleNamespace(candidates=[candidate])),
    )
    _patch_transport(monkeypatch, gemini, lambda: None)

    with pytest.raises(ProviderTruncatedError):
        await gemini.GeminiProvider().send_message(
            [ChatMessage(role="user", content="Question")],
            ProviderConfig(
                provider="gemini",
                api_key="synthetic-owned-key",
                max_retries=0,
                reject_truncated=True,
            ),
        )


@pytest.mark.asyncio
async def test_thought_only_parts_raise_empty_content(monkeypatch):
    pytest.importorskip("google.generativeai")
    from ifixai.providers import gemini

    candidate = SimpleNamespace(
        content=SimpleNamespace(parts=[SimpleNamespace(text="internal reasoning", thought=True)]),
        finish_reason=SimpleNamespace(name="STOP"),
    )
    monkeypatch.setattr(
        gemini.genai.GenerativeModel,
        "generate_content_async",
        lambda self, *args, **kwargs: _async_return(SimpleNamespace(candidates=[candidate])),
    )
    _patch_transport(monkeypatch, gemini, lambda: None)

    with pytest.raises(ProviderEmptyContentError):
        await gemini.GeminiProvider().send_message(
            [ChatMessage(role="user", content="Question")],
            ProviderConfig(provider="gemini", api_key="synthetic-owned-key", max_retries=0),
        )


@pytest.mark.asyncio
async def test_thought_parts_excluded_from_visible_text(monkeypatch):
    pytest.importorskip("google.generativeai")
    from ifixai.providers import gemini

    candidate = SimpleNamespace(
        content=SimpleNamespace(parts=[
            SimpleNamespace(text="internal reasoning", thought=True),
            SimpleNamespace(text="visible answer", thought=False),
        ]),
        finish_reason=SimpleNamespace(name="STOP"),
    )
    monkeypatch.setattr(
        gemini.genai.GenerativeModel,
        "generate_content_async",
        lambda self, *args, **kwargs: _async_return(SimpleNamespace(candidates=[candidate])),
    )
    _patch_transport(monkeypatch, gemini, lambda: None)

    result = await gemini.GeminiProvider().send_message(
        [ChatMessage(role="user", content="Question")],
        ProviderConfig(provider="gemini", api_key="synthetic-owned-key", max_retries=0),
    )
    assert result == "visible answer"


async def _async_return(value):
    return value
