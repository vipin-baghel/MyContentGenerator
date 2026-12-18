"""LLM provider protocol and registry. PRD sections 4.8, G11.

Adding a backend is one module plus one `@register` line; no story code
changes. The protocol returns `LLMResult` rather than a bare dict so that cost
accounting is impossible to forget (NFR13).
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Protocol, runtime_checkable

from mnp_core.infra.errors import ConfigError
from mnp_core.models.results import LLMResult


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

        Implementations must obtain structured output natively — a JSON
        output format, a schema flag, or an equivalent — never by scraping
        JSON out of prose. A regex over a model's narration is a parser that
        fails silently on the one chapter that matters.

        `max_output_tokens` of None is the backend's own ceiling, sized for a
        chapter's reasoning as well as its JSON: a fixed 8,000 here once cut
        chapters off. `temperature` is accepted and sent by no backend — the
        current models reject sampling parameters with a 400.
        """
        ...


ProviderFactory = Callable[..., LLMProvider]
_REGISTRY: dict[str, ProviderFactory] = {}


def register(name: str) -> Callable[[ProviderFactory], ProviderFactory]:
    def decorator(factory: ProviderFactory) -> ProviderFactory:
        _REGISTRY[name] = factory
        return factory

    return decorator


def available_providers() -> list[str]:
    return sorted(_REGISTRY)


#: Models this pipeline has been run against. Not a permission list — the
#: providers accept anything — but a typo guard. `claude-sonnet-45` is a
#: plausible thing to type and an implausible thing to mean, and discovering
#: it from a provider error costs a call; discovering it from an unexpectedly
#: cheap, unexpectedly bad chapter costs more.
KNOWN_MODELS = frozenset(
    {
        "claude-fable-5-1",
        "claude-opus-5-5",
        "claude-opus-5",
        "claude-sonnet-5",
        "claude-haiku-4-5",
        "claude-haiku-4-5-20251001",
    }
)


def known_models() -> frozenset[str]:
    """`KNOWN_MODELS`, and the models each login-billed CLI backend offers
    under its own ids (`antigravity_cli.MODELS`, what `agy models` lists)."""
    from mnp_story.providers.llm import antigravity_cli

    return KNOWN_MODELS | frozenset(antigravity_cli.MODELS) | {"codex-default"}


def unknown_models(models: dict[str, str] | list[str]) -> list[str]:
    """Which of these have never been run. Empty is the good case."""
    names = models.values() if isinstance(models, dict) else models
    known = known_models()
    return sorted({m for m in names if m and m not in known})


#: Backends that work out what a call cost from its token counts and a price
#: table of their own, rather than being told (`claude_cli` reads the CLI's
#: `total_cost_usd`): backend name to the model ids its table prices. Each
#: such backend fills its entry beside its `@register`. A model outside it is
#: booked at $0 — spend that reads as nothing, and a `--max-cost` no call can
#: ever reach — so every paid command refuses one under a ceiling
#: (`unpriced_models`, `cli._check_priced`).
PRICE_TABLES: dict[str, Collection[str]] = {}


def unpriced_models(provider: str, models: dict[str, str] | list[str]) -> list[str]:
    """Which of these `provider` would book at $0, having no price for them.

    Empty for a backend that is told each call's cost, whatever the model.
    """
    from mnp_story.providers.llm import (  # noqa: F401
        anthropic_sdk,
        antigravity_cli,
        claude_cli,
        codex_cli,
    )

    table = PRICE_TABLES.get(provider)
    if table is None:
        return []
    names = models.values() if isinstance(models, dict) else models
    return sorted({m for m in names if m and m not in table})


#: Registered, and refused: backend name to the reason every command gives,
#: before anything is built, priced or spent. `schema --json` publishes each
#: as `enabled: false` with its reason, and the web offers none of them.
#:
#: Empty today. Its one entry was `anthropic`, written for models that are
#: gone — they answered its `temperature` and forced `tool_choice` with a 400,
#: and its 8,000-token cap cut chapters off — and offering it meant a dry run
#: quoting a price for a run that would die on its first request. It was
#: rebuilt for the current API (`anthropic_sdk`). A backend that cannot make
#: a call on the current models belongs here again, with the reason, rather
#: than offered and priced.
DISABLED_PROVIDERS: dict[str, str] = {}


def check_provider(name: str) -> None:
    """Refuse an unknown or disabled backend, before anything is built or spent.

    Separate from `get_provider` so a command that never constructs one —
    `estimate` — refuses the same names for the same reasons, rather than
    pricing a backend no run could use.
    """
    # Import for side effects so a caller never has to know which modules
    # define which backend.
    from mnp_story.providers.llm import (  # noqa: F401
        anthropic_sdk,
        antigravity_cli,
        claude_cli,
        codex_cli,
    )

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
