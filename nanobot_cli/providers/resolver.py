"""Provider resolver -- matches a model to the correct provider config (F31).

This module restores proper dependency direction: providers depend on config,
not the other way around. Config.schema no longer imports from providers.registry.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nanobot_cli.config.schema import Config, ProviderConfig


def match_provider(
    config: "Config", model: str | None = None
) -> tuple["ProviderConfig | None", str | None]:
    """Match provider config and its registry name for *model*."""
    from nanobot_cli.providers.registry import PROVIDERS, find_by_name

    forced = config.agents.defaults.provider
    if forced != "auto":
        spec = find_by_name(forced)
        if spec:
            p = getattr(config.providers, spec.name, None)
            return (p, spec.name) if p else (None, None)
        return None, None

    model_lower = (model or config.agents.defaults.model).lower()
    model_normalized = model_lower.replace("-", "_")
    model_prefix = model_lower.split("/", 1)[0] if "/" in model_lower else ""
    normalized_prefix = model_prefix.replace("-", "_")

    def _kw_matches(kw: str) -> bool:
        kw = kw.lower()
        return kw in model_lower or kw.replace("-", "_") in model_normalized

    for spec in PROVIDERS:
        p = getattr(config.providers, spec.name, None)
        if p and model_prefix and normalized_prefix == spec.name:
            if spec.is_oauth or spec.is_local or p.api_key:
                return p, spec.name

    for spec in PROVIDERS:
        p = getattr(config.providers, spec.name, None)
        if p and any(_kw_matches(kw) for kw in spec.keywords):
            if spec.is_oauth or spec.is_local or p.api_key:
                return p, spec.name

    local_fallback: tuple["ProviderConfig", str] | None = None
    for spec in PROVIDERS:
        if not spec.is_local:
            continue
        p = getattr(config.providers, spec.name, None)
        if not (p and p.api_base):
            continue
        if spec.detect_by_base_keyword and spec.detect_by_base_keyword in p.api_base:
            return p, spec.name
        if local_fallback is None:
            local_fallback = (p, spec.name)
    if local_fallback:
        return local_fallback

    for spec in PROVIDERS:
        if spec.is_oauth:
            continue
        p = getattr(config.providers, spec.name, None)
        if p and p.api_key:
            return p, spec.name
    return None, None


def get_default_api_base(provider_name: str) -> str | None:
    """Return the default API base URL for a provider, if applicable."""
    from nanobot_cli.providers.registry import find_by_name

    spec = find_by_name(provider_name)
    if spec and (spec.is_gateway or spec.is_local) and spec.default_api_base:
        return spec.default_api_base
    return None
