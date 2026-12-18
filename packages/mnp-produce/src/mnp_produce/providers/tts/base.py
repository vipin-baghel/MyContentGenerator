"""The text-to-speech provider protocol and registry. PRD 4.8, 7.

`synthesize` writes one clip to `out_path` and reports what it billed;
`prev_text` / `next_text` are the neighbouring scenes' narration, which a
provider that takes prosodic context uses (ElevenLabs, PRD 7.1) and one that
cannot ignores. `remaining_quota_chars` is None when the provider cannot say
(PRD 7.3: the quota check is best effort).

A call that fails is not free: a provider that raises attaches what the call
was billed, when it knows, as `ProviderError.usage` (PRD 10.5).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from mnp_core.infra.errors import ConfigError
from mnp_core.models.results import AudioResult

from mnp_produce.config import ProduceConfig
from mnp_produce.media.probe import Tools


class TTSProvider(Protocol):
    name: str
    #: Whether `prev_text` / `next_text` reach the model.
    takes_context: bool
    #: How many calls may run at once: an API takes the configured pool, a
    #: local model that already uses every core takes one.
    max_workers: int

    def synthesize(
        self, text: str, out_path: Path, prev_text: str | None, next_text: str | None
    ) -> AudioResult: ...

    def remaining_quota_chars(self) -> int | None: ...


Factory = Callable[..., TTSProvider]
_REGISTRY: dict[str, Factory] = {}


def register(name: str) -> Callable[[Factory], Factory]:
    def wrap(factory: Factory) -> Factory:
        _REGISTRY[name] = factory
        return factory

    return wrap


def get_tts_provider(
    name: str, *, config: ProduceConfig, tools: Tools, voice: str | None = None
) -> TTSProvider:
    """Build the TTS provider `name` as a run uses it."""
    from mnp_produce.providers.tts import elevenlabs, kokoro  # noqa: F401  (register)

    try:
        factory = _REGISTRY[name]
    except KeyError:
        raise ConfigError(
            f"TTS provider {name!r} is not built; built: {', '.join(sorted(_REGISTRY))}"
        ) from None
    return factory(config=config, tools=tools, voice=voice)


__all__ = ["TTSProvider", "get_tts_provider", "register"]
