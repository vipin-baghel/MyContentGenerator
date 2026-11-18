"""Retry policy for every network call. PRD section 10.2.

One policy, shared by both halves, so a 429 from an image provider behaves the
same way as a 429 from an LLM. The exceptions deliberately excluded from retry
matter as much as the ones included: retrying a bad credential produces a retry
storm, and retrying an exhausted quota cannot succeed.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

from tenacity import (
    RetryCallState,
    Retrying,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential_jitter,
)
from tenacity.wait import wait_base

from mcg_core.infra.errors import RETRYABLE, ProviderRateLimit

T = TypeVar("T")
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class RetryConfig:
    """PRD 10.2's policy, and the fields of PRD 3.4's `retry` block.

    That block is `mcg-produce`'s; `mcg-content` has no retry key and always
    runs these defaults.

    **Five attempts, and no wall-clock limit.** A call that keeps failing
    stops the run after its fifth attempt — at the 900 s chapter timeout, a
    call that hangs every time gives up after about 75 minutes — and the run
    resumes from its checkpoint, which already holds every finished chapter.
    Stopping costs one `--resume`, never the chapters before it, so the count
    does not need to outwait every outage.

    It is a count and not a deadline because the only clock tenacity has is
    `time.monotonic`, and on Windows that counts time the machine spent
    asleep. A 7,200 s deadline, tried here, ended a live run on its first
    failure: the laptop slept for two hours inside one call, the call's
    deadline had "passed" by the time it returned, and a chapter that one
    retry would have written was a failed run instead.
    """

    max_attempts: int = 5
    initial_wait_s: float = 2.0
    max_wait_s: float = 60.0
    jitter_s: float = 1.0


def retry_after(exc: BaseException | None) -> float | None:
    """The wait a rate-limit error asks for, when it names a usable one.

    Only a `ProviderRateLimit` carries one. A missing, zero, negative or
    non-finite `Retry-After` (a header of "inf" parses as a float) names
    none, and the computed backoff applies.
    """
    if not isinstance(exc, ProviderRateLimit):
        return None
    wait = exc.retry_after_s
    if wait is None or not math.isfinite(wait) or wait <= 0:
        return None
    return float(wait)


class wait_retry_after_or(wait_base):  # named like tenacity's own waits
    """`Retry-After` when the failed attempt carried one, else `backoff`.

    PRD 10.2: "Retry-After overrides computed backoff" — instead of it, never
    on top of it. The server's figure was once slept inside the attempt and
    then tenacity slept the backoff as well, so a "Retry-After: 7" waited
    9-12 s; and it was slept after the last attempt too, just before the
    error was raised. A wait is only ever slept between two attempts:
    tenacity decides to stop before it sleeps.
    """

    def __init__(self, backoff: wait_base) -> None:
        self.backoff = backoff

    def __call__(self, retry_state: RetryCallState) -> float:
        outcome = retry_state.outcome
        failed = outcome.exception() if outcome is not None and outcome.failed else None
        asked = retry_after(failed)
        return asked if asked is not None else self.backoff(retry_state)


def _log_before_sleep(max_attempts: int) -> Callable[[RetryCallState], None]:
    """The hook that reports each failed attempt, out of how many.

    It says how long the attempts have run, not only the sleep before the
    next: five attempts fifteen minutes apart each logged "retrying in
    4.1s", because the seconds between attempts are the only part the
    backoff decides. The time is wall clock, so it includes a machine's
    sleep. It is `since_first_s` in the record because the heartbeat already
    uses `elapsed_s` in the same stream for the run's own time.
    """

    def hook(state: RetryCallState) -> None:
        exc = state.outcome.exception() if state.outcome else None
        error = type(exc).__name__ if exc else "unknown"
        since = state.seconds_since_start or 0.0
        asked = retry_after(exc)
        log.warning(
            "attempt %d/%d failed (%s) %.0fs after the first; retrying in %.1fs%s",
            state.attempt_number,
            max_attempts,
            error,
            since,
            state.next_action.sleep if state.next_action else 0.0,
            " per Retry-After" if asked is not None else "",
            extra={
                "attempt": state.attempt_number,
                "max_attempts": max_attempts,
                "since_first_s": round(since, 1),
                "error": error,
            },
        )

    return hook


def call_with_retry[T](fn: Callable[[], T], cfg: RetryConfig | None = None) -> T:
    """Invoke `fn`, retrying only the transient provider failures.

    A `Retry-After` on a rate-limit error overrides the computed backoff: the
    provider knows when it will serve us better than an exponential curve does.
    It is the whole wait before the next attempt (`wait_retry_after_or`), and
    nothing is slept after the last attempt.
    """
    cfg = cfg or RetryConfig()
    retryer = Retrying(
        retry=retry_if_exception_type(RETRYABLE),
        wait=wait_retry_after_or(
            wait_exponential_jitter(
                multiplier=cfg.initial_wait_s, max=cfg.max_wait_s, jitter=cfg.jitter_s
            )
        ),
        stop=stop_after_attempt(cfg.max_attempts),
        before_sleep=_log_before_sleep(cfg.max_attempts),
        reraise=True,
    )

    for attempt in retryer:
        with attempt:
            return fn()

    raise AssertionError("unreachable: Retrying always returns or raises")
