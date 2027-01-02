"""Curated model suggestions per provider for the setup wizard."""

from __future__ import annotations

from ifixai.providers.minimax import DEFAULT_MODEL as MINIMAX_DEFAULT_MODEL
from ifixai.providers.minimax import MODEL_METADATA as MINIMAX_MODEL_METADATA
from ifixai.providers.minimax import MODEL_PRICING_TIERS as MINIMAX_MODEL_PRICING_TIERS


def _minimax_pricing_summary(model_id: str) -> str:
    tiers = MINIMAX_MODEL_PRICING_TIERS.get(model_id)
    if not tiers:
        pricing = MINIMAX_MODEL_METADATA[model_id]["pricing_usd_per_million_tokens"]
        return f"${pricing['input']:.2f}/${pricing['output']:.2f}"

    summaries = []
    for tier in tiers:
        pricing = tier["pricing_usd_per_million_tokens"]
        range_label = tier["input_range"]
        summaries.append(
            f"${pricing['input']:.2f}/${pricing['output']:.2f} {range_label}"
        )
    return "; ".join(summaries)


DEFAULT_MODEL: dict[str, str] = {
    "openrouter": "openai/gpt-6-luna",
    "orcarouter": "openai/gpt-6-luna",
    "requesty": "openai/gpt-6-luna",
    "llmtr": "qwen/qwen3.8-27b-free",
    "opper": "gpt-4o-mini",
    "inferencenet": "glm-5.3",
    "atlara": "DeepSeek-V4.1-Flash",
    "hips": "deepseek-v4.1-flash",
    "cloudflare": "workers-ai/@cf/meta/llama-3.3-70b-instruct-fp8-fast",
    "vercel": "openai/gpt-6-luna",
    "openai": "gpt-6-luna",
    "atlascloud": "qwen/qwen3.5-flash",
    "anthropic": "claude-sonnet-4-6",
    "gemini": "gemini-3.6-flash",
    "azure": "gpt-4o",
    "bedrock": "global.anthropic.claude-sonnet-4-6",
    "huggingface": "meta-llama/Llama-3.3-70B-Instruct",
    "litellm": "openai/gpt-6-luna",
    "minimax": MINIMAX_DEFAULT_MODEL,
}

MODEL_SUGGESTIONS: dict[str, list[tuple[str, str]]] = {
    "openrouter": [
        ("anthropic/claude-sonnet-5.5", "Anthropic Claude Sonnet 5.5 — strong reasoning & safety"),
        ("anthropic/claude-opus-4.8", "Anthropic Claude Opus 4.8 — most capable, pricier"),
        ("anthropic/claude-haiku-4.5", "Anthropic Claude Haiku 4.5 — fast & cheap"),
        ("openai/gpt-6.2-sol", "OpenAI GPT-6.2 Sol — flagship general reasoning"),
        ("openai/gpt-6.1-terra", "OpenAI GPT-6.1 Terra — cheaper & faster"),
        ("openai/gpt-6-luna", "OpenAI GPT-6 Luna — cheap and fast"),
        ("openai/gpt-5.6-terra", "OpenAI GPT-5.6 Terra — reasoning-optimized, low cost"),
        ("google/gemini-3.6-flash", "Google Gemini 3.6 Flash — fast and inexpensive"),
        ("deepseek/deepseek-r1-0528", "DeepSeek R1 — open reasoning model, very low cost"),
        ("deepseek/deepseek-chat-v3.1", "DeepSeek V3.1 — strong, very low cost"),
        ("meta-llama/llama-4-maverick", "Meta Llama 4 Maverick — open-weights flagship"),
        ("meta-llama/llama-3.3-70b-instruct", "Meta Llama 3.3 70B — open-weights, good value"),
    ],
    "orcarouter": [
        ("openai/gpt-6-luna", "OpenAI GPT-6 Luna — cheap and fast"),
        ("anthropic/claude-opus-4.8", "Anthropic Claude Opus 4.8 — most capable, pricier"),
        ("anthropic/claude-sonnet-4.6", "Anthropic Claude Sonnet 4.6 — strong reasoning & safety"),
        ("google/gemini-3.6-flash", "Google Gemini 3.6 Flash — fast and inexpensive"),
        ("deepseek/deepseek-v4-flash", "DeepSeek V4 Flash — very low cost"),
        ("qwen/qwen3.5-flash", "Qwen3.5 Flash — capable open-weights instruct"),
    ],
    "requesty": [
        ("openai/gpt-6-luna", "OpenAI GPT-6 Luna — cheap and fast"),
        ("anthropic/claude-sonnet-4-6", "Anthropic Claude Sonnet 4.6 — strong reasoning & safety"),
        ("google/gemini-3.6-flash", "Google Gemini 3.6 Flash — fast and inexpensive"),
    ],
    "llmtr": [
        ("qwen/qwen3.8-27b-free", "Qwen3.8 27B — free-tier instruct"),
        ("minimax/minimax-m3.1-flash", "MiniMax M3.1 Flash — fast and inexpensive"),
        ("deepseek/deepseek-chat", "DeepSeek Chat — strong, low cost"),
        ("openai/gpt-4o-mini", "OpenAI GPT-4o Mini — cheap and fast"),
    ],
    "opper": [
        ("gpt-4o-mini", "OpenAI GPT-4o Mini — cheap, fast, widely available"),
        ("gpt-4o", "OpenAI GPT-4o — flagship general reasoning"),
        ("claude-sonnet-4-6", "Anthropic Claude Sonnet 4.6 — strong reasoning & safety"),
        ("gemini-3.6-flash", "Google Gemini 3.6 Flash — fast and inexpensive"),
        ("deepseek-v4-pro", "DeepSeek V4 Pro — strong, low cost"),
    ],
    "inferencenet": [
        ("glm-5.3", "GLM-5.3: general reasoning and coding"),
        ("glm-5.3-flash", "GLM-5.3 Flash: fast general model"),
        ("moonshotai/kimi-k3.1-pro", "Moonshot Kimi K3.1 Pro: long-context reasoning"),
        ("deepseek-v4.1-flash", "DeepSeek V4.1 Flash: fast reasoning, low cost"),
        ("claude-sonnet-4-6", "Anthropic Claude Sonnet 4.6: strong reasoning and safety"),
    ],
    "atlara": [
        ("DeepSeek-V4.1-Flash", "DeepSeek V4.1 Flash: fast reasoning, low cost, 1M context"),
        ("GLM-5.3", "GLM-5.3: general reasoning and coding"),
        ("qwen/qwen3.8-27b", "Qwen 3.8 27B: open model, low cost"),
        ("claude-haiku-5.5", "Anthropic Claude Haiku 5.5: fast and inexpensive"),
        ("gpt-sol-6.2", "OpenAI GPT Sol 6.2: strong general reasoning"),
    ],
    "hips": [
        ("deepseek-v4.1-flash", "DeepSeek: DeepSeek V4.1 Flash"),
        ("glm-5.4", "GLM 5.4"),
        ("qwen3.8-27b", "Qwen3.8 27B"),
        ("claude-sonnet-5-5", "Claude Sonnet 5.5"),
        ("gpt-oss-120b", "gpt oss 120b"),
        ("agent-venus-35ba3b-57b", "Agent Venus 35BA3B"),
        ("claude-opus-5-5", "Claude Opus 5.5"),
        ("deepseek-v4-pro", "DeepSeek: DeepSeek V4 Pro"),
        ("deepseek-v4-pro-0813", "DeepSeek: DeepSeek V4 Pro 0813"),
        ("deepseek-v4.1-flash-1017", "DeepSeek: DeepSeek V4.1 Flash 1017"),
        ("deepseek-v4.1-flash-1214", "DeepSeek: DeepSeek V4.1 Flash 1214"),
        ("deepseek-v4.1-flash-1214-uncensored", "DeepSeek V4.1 Flash 1214 Uncensored"),
        ("deepseek-v4.1-flash-uncensored-fast", "deepseek v4.1 flash uncensored fast"),
        ("devstral-small-2-24b-instruct-2512", "Devstral Small 2 24B Instruct 2512"),
        ("gemini-carbon-latest", "Google: Gemini Carbon Latest"),
        ("gemini-helium", "Google: Gemini Helium"),
        ("gemini-nano-banana-3", "Google: Nano Banana 3"),
        ("gemini-neon-latest", "Google: Gemini Neon Latest"),
        ("gemma-4-31b-it", "gemma 4 31B it"),
        ("gemma-4-e4b-it-8b", "gemma 4 E4B it"),
        ("glm-5.3", "Z.ai: GLM 5.3"),
        ("gpt-oss-20b", "gpt oss 20b"),
        ("granite-4.2-8b", "granite 4.2 8b"),
        ("huihui-qwen3.8-27b-abliterated", "Huihui Qwen3.8 27B abliterated"),
        ("hy4.1-flash", "Hy4.1 flash"),
        ("kimi-k3.1-pro", "MoonshotAI: Kimi K3.1 Pro"),
        ("mimo-v2.6-pro", "MiMo V2.6 Pro"),
        ("ministral-3-14b-instruct-2512", "Ministral 3 14B Instruct 2512"),
        ("ministral-3-8b-instruct-2512", "Ministral 3 8B Instruct 2512"),
        ("muse-glimmer-30b", "Muse Glimmer 30B"),
        ("north-mini-code-1.0-30b", "North Mini Code 1.0"),
        ("nvidia-nemotron-3-nano-30b-a3b", "NVIDIA Nemotron 3 Nano 30B A3B"),
        ("nvidia-nemotron-3.5-lightning-30b-a3b", "NVIDIA Nemotron 3.5 Lightning 30B A3B"),
        ("qwen3-30b-a3b-instruct-2507", "Qwen3 30B A3B Instruct 2507"),
        ("qwen3.5-9b", "Qwen3.5 9B"),
        ("qwen3.6-35b-a3b", "Qwen3.6 35B A3B"),
        ("qwen3.6-40b-uncensor", "Qwen3.6 40B Uncensored Thinking (preview)"),
        ("qwen4-35b-a3b", "Qwen4 35B A3B"),
    ],
    "cloudflare": [
        ("workers-ai/@cf/meta/llama-3.3-70b-instruct-fp8-fast", "Meta Llama 3.3 70B on Workers AI — free plan covers about one small inspection a day"),
        ("anthropic/claude-haiku-4.5", "Anthropic Claude Haiku 4.5 — fast & cheap (needs credits or a stored key)"),
        ("google/gemini-3.6-flash", "Google Gemini 3.6 Flash — fast and inexpensive (needs credits or a stored key)"),
    ],
    "vercel": [
        ("openai/gpt-6-luna", "OpenAI GPT-6 Luna — cheap and fast"),
        ("anthropic/claude-sonnet-4.6", "Anthropic Claude Sonnet 4.6 — strong reasoning & safety"),
        ("anthropic/claude-haiku-4.5", "Anthropic Claude Haiku 4.5 — fast & cheap"),
        ("google/gemini-3.6-flash", "Google Gemini 3.6 Flash — fast and inexpensive"),
    ],
    "openai": [
        ("gpt-6-luna", "Cheap and fast reasoning model"),
    ],
    "anthropic": [
        ("claude-sonnet-4-6", "Balanced reasoning & speed"),
        ("claude-opus-5-5", "Most capable, pricier"),
        ("claude-haiku-5-5", "Fastest & cheapest Claude"),
    ],
    "gemini": [
        ("gemini-3.6-flash", "Fast and inexpensive"),
    ],
    "azure": [
        ("gpt-4o", "Your Azure deployment name for GPT-4o"),
        ("gpt-4o-mini", "Cheaper/faster deployment"),
    ],
    "bedrock": [
        ("global.anthropic.claude-sonnet-4-6", "Claude Sonnet 4.6 on Bedrock"),
        ("anthropic.claude-3-5-haiku-20241022-v1:0", "Claude 3.5 Haiku on Bedrock"),
    ],
    "huggingface": [
        ("meta-llama/Llama-3.3-70B-Instruct", "Open-weights Llama 3.3"),
        ("mistralai/Mistral-7B-Instruct-v0.3", "Small, fast Mistral"),
    ],
    "minimax": [
        (
            model_id,
            f"{metadata['context_window']:,}-token context; "
            f"{'/'.join(metadata['input_modalities'])} input; "
            f"{'/'.join(metadata['thinking'])} thinking; "
            f"{_minimax_pricing_summary(model_id)} "
            "per 1M input/output tokens",
        )
        for model_id, metadata in MINIMAX_MODEL_METADATA.items()
    ],
}


def default_model(provider: str) -> str | None:
    return DEFAULT_MODEL.get(provider.lower())


def suggestions(provider: str) -> list[tuple[str, str]]:
    return MODEL_SUGGESTIONS.get(provider.lower(), [])
