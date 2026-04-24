"""Provider factory -- creates the appropriate LLM provider from config (F22)."""

from __future__ import annotations

from wtbot.config.schema import Config
from wtbot.errors import ProviderConfigError
from wtbot.providers.base import GenerationSettings, LLMProvider


def create_provider(config: Config) -> LLMProvider:
    """Create the appropriate LLM provider from config.

    Raises:
        ProviderConfigError: If required configuration is missing.
    """
    from wtbot.providers.registry import find_by_name

    model = config.agents.defaults.model
    provider_name = config.get_provider_name(model)
    p = config.get_provider(model)
    spec = find_by_name(provider_name) if provider_name else None
    backend = spec.backend if spec else "openai_compat"

    if backend == "azure_openai":
        if not p or not p.api_key or not p.api_base:
            raise ProviderConfigError(
                "Azure OpenAI requires api_key and api_base. "
                "Set them in ~/.wtbot/config.json under providers.azure_openai section."
            )
    elif backend == "openai_compat" and not model.startswith("bedrock/"):
        needs_key = not (p and p.api_key)
        exempt = spec and (spec.is_oauth or spec.is_local or spec.is_direct)
        if needs_key and not exempt:
            raise ProviderConfigError(
                "No API key configured. "
                "Set one in ~/.wtbot/config.json under providers section."
            )

    if backend == "openai_codex":
        from wtbot.providers.openai_codex_provider import OpenAICodexProvider
        provider = OpenAICodexProvider(default_model=model)
    elif backend == "azure_openai":
        from wtbot.providers.azure_openai_provider import AzureOpenAIProvider
        provider = AzureOpenAIProvider(
            api_key=p.api_key,
            api_base=p.api_base,
            default_model=model,
        )
    elif backend == "anthropic":
        from wtbot.providers.anthropic_provider import AnthropicProvider
        provider = AnthropicProvider(
            api_key=p.api_key if p else None,
            api_base=config.get_api_base(model),
            default_model=model,
            extra_headers=p.extra_headers if p else None,
        )
    else:
        from wtbot.providers.openai_compat_provider import OpenAICompatProvider
        provider = OpenAICompatProvider(
            api_key=p.api_key if p else None,
            api_base=config.get_api_base(model),
            default_model=model,
            extra_headers=p.extra_headers if p else None,
            spec=spec,
        )

    defaults = config.agents.defaults
    provider.generation = GenerationSettings(
        temperature=defaults.temperature,
        max_tokens=defaults.max_tokens,
        reasoning_effort=defaults.reasoning_effort,
    )
    return provider
