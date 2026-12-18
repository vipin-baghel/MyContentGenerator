"""Result types returned by every provider. PRD section 4.8.

These carry the accounting that budget enforcement (10.5) and NFR13 depend on.
A provider that returns a bare payload makes running cost underivable, so every
call site gets structured usage back whether it wants it or not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Usage:
    """Token and cost accounting for a single model call."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    model: str = ""
    #: The cost is a floor, not the bill: a call cut off after it began
    #: (a streamed reply that timed out or dropped) reported only what it had
    #: counted by then — its prompt, not the output it had generated.
    #: `CostTracker.add_failure` books it and still counts the call as one of
    #: unknown cost, so a total is never presented as complete.
    partial: bool = False

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cached_input_tokens=self.cached_input_tokens + other.cached_input_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            cost_usd=self.cost_usd + other.cost_usd,
            latency_ms=self.latency_ms + other.latency_ms,
            model=self.model or other.model,
            partial=self.partial or other.partial,
        )


@dataclass(frozen=True)
class LLMResult:
    """A validated structured-output response plus what it cost."""

    data: dict
    usage: Usage
    raw_text: str = ""


@dataclass(frozen=True)
class AudioResult:
    path: Path
    duration_s: float
    bytes_written: int
    chars_billed: int
    cost_usd: float = 0.0


@dataclass(frozen=True)
class ImageSpec:
    width: int
    height: int
    steps: int
    cfg_scale: float
    seed: int
    model: str


@dataclass(frozen=True)
class ReferenceImage:
    character_id: str
    variant_id: str
    path: Path
    weight: float


@dataclass(frozen=True)
class ImageResult:
    path: Path
    width: int
    height: int
    seed: int
    model: str
    refs_applied: list[str] = field(default_factory=list)
    cost_usd: float = 0.0
