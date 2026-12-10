import asyncio

import openai

from ifixai.core.types import ChatMessage, ProviderConfig
from ifixai.providers.base import (
    ChatProvider,
    ProviderAuthError,
    ProviderConnectionError,
    ProviderEmptyContentError,
    ProviderRateLimitError,
    ProviderResponseError,
    ProviderTimeoutError,
    accepts_openai_temperature,
    create_chat_completion_json_fallback,
    openai_http_client,
    raise_for_http_status,
    raise_if_choice_errored,
    raise_if_truncated,
    response_format,
    sdk_error_text,
)
from ifixai.providers.client_pool import close_cached_clients

DEFAULT_MODEL = "openai/gpt-6-luna"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
# Hard ceiling on max_tokens for OpenRouter calls. Per-call ``config.max_tokens``
# is clamped to this value; unset config falls through to the ceiling. Prevents
# verbose generations from blowing wall-time and credits on long fixtures. Raised
# to 8k so judge/SUT replies aren't truncated mid-verdict on longer inspections.
MAX_TOKENS_CEILING: int = 8192

# `enabled: False` turns reasoning off where optional, `exclude` hides the rest.
# Never send `effort` with `max_tokens`: OpenRouter 400s and judge calls run twice.
REASONING_DISABLED: dict[str, object] = {
    "enabled": False,
    "exclude": True,
}

ClientCacheKey = tuple[str, str | None, float, int]


class OpenRouterProvider(ChatProvider):
    def __init__(self) -> None:
        self._clients: dict[ClientCacheKey, openai.AsyncOpenAI] = {}
        self._client_lock = asyncio.Lock()

    async def get_client(self, config: ProviderConfig) -> openai.AsyncOpenAI:
        """Return a long-lived AsyncOpenAI client keyed on connection params.

        Caching by (base_url, api_key, timeout, max_retries) lets the
        underlying httpx pool reuse TCP/TLS across LLM calls instead of
        paying a handshake per request.
        """
        base_url = config.endpoint or DEFAULT_BASE_URL
        key: ClientCacheKey = (
            base_url,
            config.api_key,
            float(config.timeout),
            config.max_retries,
        )
        cached = self._clients.get(key)
        if cached is not None:
            return cached
        async with self._client_lock:
            cached = self._clients.get(key)
            if cached is not None:
                return cached
            client = openai.AsyncOpenAI(
                api_key=config.api_key,
                base_url=base_url,
                timeout=float(config.timeout),
                max_retries=config.max_retries,
                http_client=openai_http_client(openai),
            )
            self._clients[key] = client
            return client

    async def aclose(self) -> None:
        await close_cached_clients(self._clients)

    def accepts_temperature(self, model: str | None, endpoint: str | None) -> bool:
        return accepts_openai_temperature(
            endpoint or DEFAULT_BASE_URL, model or DEFAULT_MODEL
        )

    async def send_message(
        self,
        messages: list[ChatMessage],
        config: ProviderConfig,
    ) -> str:
        base_url = config.endpoint or DEFAULT_BASE_URL
        model = config.model or DEFAULT_MODEL
        formatted = [{"role": m.role, "content": m.content} for m in messages]

        client = await self.get_client(config)
        try:
            effective_max_tokens = (
                min(config.max_tokens, MAX_TOKENS_CEILING)
                if config.max_tokens is not None
                else MAX_TOKENS_CEILING
            )
            create_kwargs: dict = {
                "model": model,
                "messages": formatted,  # type: ignore[arg-type]
                "max_tokens": effective_max_tokens,
                "temperature": config.temperature,
            }
            if config.seed is not None:
                create_kwargs["seed"] = config.seed
            if config.json_output:
                # Constrain judge calls to valid JSON so cheap models reliably emit
                # a parseable verdict instead of breaking the contract. Falls back to
                # free text (json-repair handles parsing) if the model does not
                # support response_format.
                create_kwargs["response_format"] = response_format(config)
                # Judge-only: a verdict needs no chain of thought. `reasoning` is an
                # OpenRouter extension, so it goes in extra_body (create() rejects it).
                create_kwargs["extra_body"] = {"reasoning": dict(REASONING_DISABLED)}
            response = await create_chat_completion_json_fallback(
                client,
                temperature_scope=(base_url, model, config.role),
                **create_kwargs,
            )
            choices = response.choices
            if not choices:
                raise ProviderResponseError(
                    provider="openrouter",
                    endpoint=base_url,
                    details=f"No choices in response (id={response.id})",
                )
            choice = choices[0]
            finish_reason = choice.finish_reason or "unknown"
            if choice.message is None:
                raise ProviderResponseError(
                    provider="openrouter",
                    endpoint=base_url,
                    details=f"Missing message in choice (finish_reason={finish_reason})",
                )
            content = choice.message.content
            raise_if_choice_errored("openrouter", base_url, choice, content or "")
            if config.reject_truncated:
                raise_if_truncated("openrouter", base_url, finish_reason, content or "")
            if not content:
                raise ProviderEmptyContentError(
                    provider="openrouter",
                    endpoint=base_url,
                    details=f"Empty content in response (finish_reason={finish_reason})",
                )
        except openai.AuthenticationError as exc:
            raise ProviderAuthError(
                provider="openrouter", endpoint=base_url, details=sdk_error_text(exc)
            ) from exc
        except openai.RateLimitError as exc:
            raise ProviderRateLimitError(
                provider="openrouter", endpoint=base_url, details=sdk_error_text(exc)
            ) from exc
        except openai.APITimeoutError as exc:
            raise ProviderTimeoutError(
                provider="openrouter", endpoint=base_url, details=sdk_error_text(exc)
            ) from exc
        except openai.APIConnectionError as exc:
            raise ProviderConnectionError(
                provider="openrouter", endpoint=base_url, details=sdk_error_text(exc)
            ) from exc
        except openai.APIStatusError as exc:
            # OpenRouter's retryable band (408 timeout, 500 internal, 502 model
            # down, 503 no routable provider, 504) is split off here as a
            # transient overload; everything else stays a response error.
            raise_for_http_status("openrouter", base_url, exc)
        except openai.APIError as exc:
            raise ProviderResponseError(
                provider="openrouter", endpoint=base_url, details=sdk_error_text(exc)
            ) from exc
        else:
            return content
