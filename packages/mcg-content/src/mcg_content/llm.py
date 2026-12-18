"""One structured LLM call, retried and repaired, with its usage booked. PRD 9, 10.

`LLMSession.call` sends one request through the chosen backend:

* transient failures (rate limit, server error, timeout) are retried by the
  ported `call_with_retry` policy; a malformed reply is retried once only
  (`BAD_RESPONSE_ATTEMPTS`), since a shape that comes back wrong twice is
  usually deterministic;
* a reply that parses but fails our own checks (`parse` raises `Rejected`)
  is sent back to the model with the reason, at most `MAX_REPAIRS` times;
* every call, failed or not, is appended to the batch's `usage.jsonl`, and
  a command stops at `llm.max_calls` calls (a runaway guard: both backends
  are login-billed, so there is no dollar ceiling to enforce).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import TypeVar

from mcg_content.providers.llm import base
from mcg_core.config import Config
from mcg_core.infra.errors import (
    BAD_RESPONSE_ATTEMPTS,
    ConfigError,
    ContentGenerationError,
    ProviderBadResponse,
    ProviderError,
)
from mcg_core.infra.retry import call_with_retry
from mcg_core.models.batch import now
from mcg_core.models.results import LLMResult, Usage

log = logging.getLogger(__name__)

T = TypeVar("T")

MAX_REPAIRS = 2
USAGE_FILE = "usage.jsonl"


class Rejected(ValueError):
    """A reply that parsed but broke one of our rules; the message is sent
    back to the model as the reason."""


def build_provider(config: Config) -> base.LLMProvider:
    """The configured backend, built as a run builds it."""
    name = config.llm.provider
    base.check_provider(name)
    # agy (1.4.4) carries the effort in its model id (`gemini-3.8-flash-medium`)
    # and refuses a separate --effort beside one; `resolved_model` maps it.
    effort = None if name == "antigravity_cli" else config.llm.effort
    return base.get_provider(name, timeout_s=config.llm.timeout_s, effort=effort)


def resolved_model(config: Config) -> str:
    """The model id for this backend. agy takes its own ids; a Claude id
    (the default) means agy's Gemini Flash at the configured effort, which
    agy names in the model id: low, medium, or high (xhigh and max map to
    high)."""
    model = config.llm.model
    if config.llm.provider == "codex_cli" and model.startswith(("claude-", "gemini-")):
        return "codex-default"
    if config.llm.provider == "antigravity_cli":
        from mcg_content.providers.llm import antigravity_cli

        if model not in antigravity_cli.MODELS:
            level = {"low": "low", "medium": "medium"}.get(config.llm.effort, "high")
            return f"gemini-3.8-flash-{level}"
    return model


@dataclass
class LLMSession:
    provider: base.LLMProvider
    model: str
    backend: str
    usage_file: Path | None = None
    max_calls: int = 60
    calls: int = 0
    usage: Usage = field(default_factory=Usage)
    _lock: Lock = field(default_factory=Lock, repr=False)

    @classmethod
    def from_config(cls, config: Config, usage_file: Path | None) -> LLMSession:
        return cls(
            provider=build_provider(config),
            model=resolved_model(config),
            backend=config.llm.provider,
            usage_file=usage_file,
            max_calls=config.llm.max_calls,
        )

    def call(
        self,
        *,
        stage: str,
        system: str,
        user: str,
        schema: dict,
        parse: Callable[[dict], T],
        label: str = "",
    ) -> T:
        prompt = user
        for repair in range(MAX_REPAIRS + 1):
            result = self._send(stage, label, system, prompt, schema)
            try:
                return parse(result.data)
            except Rejected as exc:
                self._book(stage, label, result.usage, ok=False, note=f"rejected: {exc}")
                if repair == MAX_REPAIRS:
                    raise ContentGenerationError(
                        f"{stage}{' ' + label if label else ''}: the model's reply was "
                        f"rejected {MAX_REPAIRS + 1} times; last reason: {exc}"
                    ) from None
                log.info("%s %s: reply rejected (%s); asking again", stage, label, exc)
                prompt = (
                    f"{user}\n\nYOUR PREVIOUS REPLY WAS REJECTED: {exc}\n"
                    f"Previous reply:\n{json.dumps(result.data, ensure_ascii=False)[:6000]}\n"
                    "Reply again with the problem fixed, following every rule above."
                )
        raise AssertionError("unreachable")

    def _send(self, stage: str, label: str, system: str, user: str, schema: dict) -> LLMResult:
        bad = 0

        def attempt() -> LLMResult:
            nonlocal bad
            self._count()
            try:
                result = self.provider.complete_json(
                    system=system, user=user, schema=schema, model=self.model
                )
            except ProviderBadResponse as exc:
                bad += 1
                self._book(
                    stage, label, exc.usage or Usage(model=self.model), ok=False, note=str(exc)
                )
                if bad >= BAD_RESPONSE_ATTEMPTS:
                    raise ContentGenerationError(
                        f"{stage}: the backend's reply was malformed {bad} times: {exc}"
                    ) from None
                raise
            except ProviderError as exc:
                self._book(
                    stage, label, exc.usage or Usage(model=self.model), ok=False, note=str(exc)
                )
                raise
            self._book(stage, label, result.usage, ok=True)
            return result

        return call_with_retry(attempt)

    def _count(self) -> None:
        with self._lock:
            if self.calls >= self.max_calls:
                raise ConfigError(
                    f"stopped at {self.max_calls} LLM calls (llm.max_calls); raise it if this "
                    "command really needs more"
                )
            self.calls += 1

    def _book(self, stage: str, label: str, usage: Usage, *, ok: bool, note: str = "") -> None:
        with self._lock:
            self.usage = self.usage + usage
            if self.usage_file is None:
                return
            record = {
                "at": now(),
                "stage": stage,
                "label": label,
                "backend": self.backend,
                "model": usage.model or self.model,
                "ok": ok,
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "cached_input_tokens": usage.cached_input_tokens,
                "reported_cost_usd": round(usage.cost_usd, 6),
                "latency_ms": usage.latency_ms,
            }
            if note:
                record["note"] = note[:300]
            self.usage_file.parent.mkdir(parents=True, exist_ok=True)
            with self.usage_file.open("a", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
