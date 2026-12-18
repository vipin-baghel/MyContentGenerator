"""LLM provider protocol and registry. PRD section 4.5, G10.

Adding a backend is one module plus one `@register` line; no content code
changes. The protocol returns `LLMResult` rather than a bare dict so usage
accounting cannot be forgotten (PRD 10).

Ported from MyManhuaGenerator's `mnp_story.providers.llm.base`, less the
per-token `anthropic` backend: both backends here are login-billed CLIs.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from mcg_core.infra.errors import ConfigError
from mcg_core.models.results import LLMResult


@runtime_checkable
class LLMProvider(Protocol):
    name: str

    def complete_json(
        self,
        *,
        system: str,
        user: str,
        schema: dict,
        model: str,
        max_output_tokens: int | None = None,
        temperature: float | None = None,
        cache_prefix: str | None = None,
    ) -> LLMResult:
        """Return a payload validated against `schema`, plus its usage.

        Implementations obtain structured output natively (a schema flag),
        never by scraping JSON out of prose.
        """
        ...


ProviderFactory = Callable[..., LLMProvider]
_REGISTRY: dict[str, ProviderFactory] = {}


def register(name: str) -> Callable[[ProviderFactory], ProviderFactory]:
    def decorator(factory: ProviderFactory) -> ProviderFactory:
        _REGISTRY[name] = factory
        return factory

    return decorator


def _load_backends() -> None:
    # Import for side effects so a caller never has to know which modules
    # define which backend.
    from mcg_content.providers.llm import antigravity_cli, claude_cli, codex_cli  # noqa: F401


def available_providers() -> list[str]:
    _load_backends()
    return sorted(_REGISTRY)


#: Models this pipeline has been run against: a typo guard, not a permission
#: list. `claude-sonnet-55` is a plausible thing to type and an implausible
#: thing to mean.
KNOWN_MODELS = frozenset(
    {
        "claude-fable-5-1",
        "claude-opus-5-5",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
        "claude-opus-5",
        "claude-sonnet-5",
        "claude-haiku-4-5",
    }
)


def known_models() -> frozenset[str]:
    """`KNOWN_MODELS`, and the models agy offers under its own ids."""
    from mcg_content.providers.llm import antigravity_cli

    return KNOWN_MODELS | frozenset(antigravity_cli.MODELS)


def unknown_models(models: list[str]) -> list[str]:
    """Which of these have never been run. Empty is the good case."""
    known = known_models()
    return sorted({m for m in models if m and m not in known})


#: Registered, and refused: backend name to the reason. Empty today.
DISABLED_PROVIDERS: dict[str, str] = {}


def check_provider(name: str) -> None:
    """Refuse an unknown or disabled backend, before anything is built."""
    _load_backends()
    reason = DISABLED_PROVIDERS.get(name)
    if reason:
        raise ConfigError(reason)
    if name not in _REGISTRY:
        raise ConfigError(
            f"unknown llm.provider {name!r}; registered providers are {available_providers()}"
        )


def get_provider(name: str, **kwargs: object) -> LLMProvider:
    """Instantiate a registered provider, or explain what is available."""
    check_provider(name)
    return _REGISTRY[name](**kwargs)
