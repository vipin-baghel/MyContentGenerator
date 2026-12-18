"""`Retry-After` overrides the computed backoff. PRD section 10.2.

It used to be added to it: `call_with_retry` slept the server's figure inside
the attempt and re-raised, and tenacity then slept its own exponential wait
as well — recorded as 7.0 then 2.88, and 7.0 then 4.91, for a
"Retry-After: 7". And the server's figure was slept after the fifth and last
attempt too, just before the error was raised. Every sleep is recorded here.
"""

from __future__ import annotations

import logging
import math
import sys
import time

import pytest

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import ProviderRateLimit, ProviderServerError
from mnp_core.infra.retry import RetryConfig, call_with_retry

#: The policy's own backoff: 2 s, doubling, plus up to 1 s of jitter.
DEFAULT = RetryConfig()


@pytest.fixture
def sleeps(monkeypatch) -> list[float]:
    """Every `time.sleep` in the process, recorded instead of slept.

    tenacity's default sleep calls `time.sleep` through its own module, and
    the old in-attempt Retry-After sleep did too, so both are seen here.
    """
    slept: list[float] = []
    monkeypatch.setattr(time, "sleep", slept.append)
    return slept


def failing(*errors: Exception, then: object = "ok"):
    """A call that raises each of `errors` in turn, then returns `then`."""
    queue = list(errors)
    calls: list[int] = []

    def fn():
        calls.append(1)
        if queue:
            raise queue.pop(0)
        return then

    fn.calls = calls  # type: ignore[attr-defined]
    return fn


def limited(seconds: float | None) -> ProviderRateLimit:
    return ProviderRateLimit("429", retry_after_s=seconds)


class TestItReplacesTheBackoff:
    def test_the_servers_wait_is_the_whole_wait(self, sleeps) -> None:
        fn = failing(limited(7.0), limited(7.0))
        assert call_with_retry(fn, DEFAULT) == "ok"
        assert sleeps == [7.0, 7.0], "never the backoff on top of it"

    def test_nothing_is_slept_after_the_last_attempt(self, sleeps) -> None:
        fn = failing(*[limited(7.0) for _ in range(5)])
        with pytest.raises(ProviderRateLimit):
            call_with_retry(fn, DEFAULT)
        assert len(fn.calls) == DEFAULT.max_attempts == 5
        assert sleeps == [7.0] * 4, "one wait between each two attempts, none after"

    def test_it_may_be_longer_than_the_backoff_ceiling(self, sleeps) -> None:
        """The server knows when it will serve us; the curve does not."""
        call_with_retry(failing(limited(90.0)), DEFAULT)
        assert sleeps == [90.0]

    def test_a_rate_limit_without_one_backs_off(self, sleeps) -> None:
        call_with_retry(failing(limited(None), limited(7.0)), DEFAULT)
        assert len(sleeps) == 2
        assert DEFAULT.initial_wait_s <= sleeps[0] <= DEFAULT.initial_wait_s + 1
        assert sleeps[1] == 7.0

    def test_other_failures_back_off_as_before(self, sleeps) -> None:
        fn = failing(*[ProviderServerError("500") for _ in range(5)])
        with pytest.raises(ProviderServerError):
            call_with_retry(fn, DEFAULT)
        assert len(sleeps) == 4, "none after the last attempt"
        for n, slept in enumerate(sleeps):
            floor = min(DEFAULT.initial_wait_s * 2**n, DEFAULT.max_wait_s)
            assert floor <= slept <= floor + DEFAULT.jitter_s


class TestAnUnusableFigureIsIgnored:
    @pytest.mark.parametrize("seconds", [0.0, -3.0, math.inf, math.nan])
    def test_the_backoff_applies(self, sleeps, seconds) -> None:
        call_with_retry(failing(limited(seconds)), DEFAULT)
        assert len(sleeps) == 1
        assert DEFAULT.initial_wait_s <= sleeps[0] <= DEFAULT.initial_wait_s + 1

    def test_only_a_rate_limit_carries_one(self) -> None:
        from mnp_core.infra.retry import retry_after

        assert retry_after(ProviderServerError("503")) is None
        assert retry_after(None) is None
        assert retry_after(limited(7)) == 7.0


class TestTheLogSaysWhy:
    def test_it_names_retry_after_as_the_reason_for_the_wait(self, sleeps, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger="mnp_core.infra.retry"):
            call_with_retry(failing(limited(7.0), ProviderServerError("500")), DEFAULT)
        messages = [r.getMessage() for r in caplog.records if r.name == "mnp_core.infra.retry"]
        assert len(messages) == 2, "one line per retry, no separate sleep line"
        assert messages[0].endswith("retrying in 7.0s per Retry-After")
        assert "Retry-After" not in messages[1]


class TestThroughTheBooks:
    def test_the_anthropic_backends_rate_limit_waits_its_retry_after(
        self, sleeps, monkeypatch
    ) -> None:
        """A 429 with `retry-after: 7` from the Claude API, through
        `call_counted`: one wait of 7 s, booked as a free failure."""
        from tests.test_anthropic_sdk import (
            REPLY,
            Reply,
            backend,
            body,
            call,
            fake_sdk,
            message,
        )

        from mnp_story.generate import call_counted

        sdk = fake_sdk()
        monkeypatch.setitem(sys.modules, "anthropic", sdk)
        error = sdk.RateLimitError(body=body("rate_limit_error"), headers={"retry-after": "7"})
        provider, _ = backend(sdk, error, Reply(message()))
        costs = CostTracker()
        result = call_counted(lambda: call(provider), costs=costs, stage="chapter")
        assert result.data == REPLY
        assert sleeps == [7.0]
        assert (costs.failed_calls, costs.unknown_cost_calls) == (1, 0)
