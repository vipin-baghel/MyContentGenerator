"""One generate-validate-repair loop, shared by every pass.

Each pass used to carry its own version of this, and they drifted: the bible
and arc outline got a repair round-trip, the chapter passes did not. A single
over-long field then killed a paid call outright, with nothing retried. Every
pass now behaves the same way, and the behaviour is testable in one place.

The loop is deliberately short. One repair attempt catches the common case — a
field slightly over a bound, a missed enum — and a second failure means the
prompt or the schema is wrong, which more retries will not fix.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TypeVar

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    BAD_RESPONSE_ATTEMPTS,
    ProviderBadResponse,
    ProviderError,
    StoryGenerationError,
)
from mnp_core.infra.retry import RetryConfig, call_with_retry
from mnp_core.models.results import LLMResult
from pydantic import BaseModel, ValidationError

from mnp_story.providers.llm.base import LLMProvider
from mnp_story.schemas import json_schema_for

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)


def call_counted(
    call: Callable[[], LLMResult],
    *,
    costs: CostTracker,
    stage: str,
    retry: RetryConfig | None = None,
) -> LLMResult:
    """`call_with_retry`, with every attempt on the books — not only the last.

    Each attempt that raises is booked as it fails, at what the provider said
    it cost, or as a call of unknown cost when it could not say. Before this
    only the attempt that finally succeeded was added, so `--max-cost` and
    every reported total under-counted exactly when a run was misbehaving.

    A bad response is also cut off after its one retry. `call_with_retry`
    retries it like any transient failure, up to five times, and a shape
    that comes back wrong twice is almost always going to come back wrong
    again: at the measured $1.37 and nine minutes a chapter call, the other
    three attempts would be about $4 and half an hour buying the same
    malformed reply. The second one is re-raised as a plain, permanent
    `ProviderError`.
    """
    bad_responses = 0

    def attempt() -> LLMResult:
        nonlocal bad_responses
        try:
            return call()
        except ProviderError as exc:
            costs.add_failure(exc.usage, stage=stage)
            if isinstance(exc, ProviderBadResponse):
                bad_responses += 1
                if bad_responses >= BAD_RESPONSE_ATTEMPTS:
                    raise ProviderError(
                        f"{exc} — the same kind of malformed reply twice, so "
                        "retrying again would buy it again",
                        usage=exc.usage,
                    ) from exc
            raise

    result = call_with_retry(attempt, retry)
    costs.add(result.usage, stage=stage)
    return result


#: Cross-field checks a model cannot do alone, returning problems as text.
Validator = Callable[[T], list[str]]

#: Per-problem cap in the log. The repair prompt gets the full text; the log
#: only needs enough to name the field and the rule it broke.
_LOG_PROBLEM_CHARS = 200


def summarise_errors(exc: ValidationError, limit: int = 8) -> list[str]:
    """Validation errors as short lines a model can act on."""
    lines = [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()[:limit]]
    remaining = len(exc.errors()) - limit
    if remaining > 0:
        lines.append(f"...and {remaining} more")
    return lines


def generate_validated[Model: BaseModel](
    model_cls: type[Model],
    *,
    provider: LLMProvider,
    model: str,
    system: str,
    user: str,
    stage: str,
    costs: CostTracker | None = None,
    retry: RetryConfig | None = None,
    validate: Validator[Model] | None = None,
    finalise: Callable[[Model], Model] | None = None,
    cache_prefix: str | None = None,
    attempts: int = 2,
    what: str = "",
) -> tuple[Model, int]:
    """Call the model, parse, cross-validate, and repair once on failure.

    `finalise` runs after parsing and before `validate`, so derived fields
    (ids, slugs) exist by the time cross-field rules look at them.

    Returns the parsed object and the attempt number that produced it.
    """
    costs = costs or CostTracker()
    schema = json_schema_for(model_cls)
    label = what or model_cls.__name__
    problems: list[str] = []

    for attempt in range(1, attempts + 1):
        prompt = user if attempt == 1 else _repair_prompt(user, problems)
        stage_name = stage if attempt == 1 else f"{stage}_repair"

        result = call_counted(
            lambda p=prompt: provider.complete_json(
                system=system,
                user=p,
                schema=schema,
                model=model,
                cache_prefix=cache_prefix,
            ),
            costs=costs,
            stage=stage_name,
            retry=retry,
        )

        # Both failure kinds are logged with the problems themselves, not just
        # that there were some. A repair that succeeds is the common case, and
        # it used to leave no trace of what was wrong — so a fault that fired
        # on most arcs of a live run cost a paid call every time and was
        # undiagnosable from the log. The schema branch was the last one
        # without detail: ledger extraction failed there on most chapters of
        # two live runs without a single field being named.
        try:
            parsed = model_cls.model_validate(result.data)
        except ValidationError as exc:
            problems = summarise_errors(exc)
            log.warning(
                "%s attempt %d failed schema validation: %s",
                label,
                attempt,
                _for_log(problems),
            )
            continue

        if finalise is not None:
            parsed = finalise(parsed)

        problems = validate(parsed) if validate else []
        if not problems:
            return parsed, attempt

        log.warning("%s attempt %d rejected: %s", label, attempt, _for_log(problems))

    raise StoryGenerationError(
        f"{label} failed validation after {attempts} attempts:\n"
        + "\n".join(f"- {p}" for p in problems)
    )


def _for_log(problems: list[str]) -> str:
    """Problems on one line, each cut to `_LOG_PROBLEM_CHARS`."""
    return "; ".join(
        p if len(p) <= _LOG_PROBLEM_CHARS else p[: _LOG_PROBLEM_CHARS - 3] + "..."
        for p in problems
    )


def _repair_prompt(user: str, problems: list[str]) -> str:
    return (
        f"{user}\n\nYOUR PREVIOUS REPLY WAS REJECTED\n"
        + "\n".join(f"- {p}" for p in problems)
        + "\n\nReturn a corrected version. Fix exactly these problems and leave "
        "everything else as it was."
    )
