"""Provider registry: one adapter per way of connecting to an AI engine (see connections.py)."""
from __future__ import annotations

from ..config import ProviderConfig, RunConfig
from .base import Provider, ProviderError

REGISTRY: dict[str, str] = {
    "openrouter": "aivis.providers.openrouter_provider:OpenRouterProvider",
    "openai": "aivis.providers.openai_provider:OpenAIProvider",
    "anthropic": "aivis.providers.anthropic_provider:AnthropicProvider",
    "gemini": "aivis.providers.gemini_provider:GeminiProvider",
    "perplexity": "aivis.providers.perplexity_provider:PerplexityProvider",
    "mistral": "aivis.providers.mistral_provider:MistralProvider",
    "claude_code": "aivis.providers.cli_provider:ClaudeCodeProvider",   # the user's Claude subscription
    "codex": "aivis.providers.cli_provider:CodexProvider",              # the user's ChatGPT subscription
    "mock": "aivis.providers.mock:MockProvider",   # offline, for tests and the demo
}


def provider_class(type_name: str) -> type[Provider]:
    path = REGISTRY.get(type_name.lower())
    if not path:
        raise ProviderError(f"Unknown provider type '{type_name}'. Known: {', '.join(sorted(REGISTRY))}")
    module_name, cls_name = path.split(":")
    module = __import__(module_name, fromlist=[cls_name])
    return getattr(module, cls_name)


def build_provider(cfg: ProviderConfig, run: RunConfig) -> Provider:
    return provider_class(cfg.type)(cfg, run)


__all__ = ["Provider", "ProviderError", "REGISTRY", "build_provider", "provider_class"]
