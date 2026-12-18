"""Retry policy. PRD section 10.2.

Five attempts, counted, with no wall-clock limit. A 7,200 s deadline was
tried and ended a live run on its first failure: the laptop slept for two
hours inside one call, `time.monotonic` — which on Windows counts sleep — had
passed the deadline when the call came back, and tenacity stopped without the
one retry that would have written the chapter. So the tests here drive
tenacity's clock the way that sleep did, and require the count alone to decide.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from mnp_core.infra import errors
from mnp_core.infra.errors import ProviderServerError, ProviderTimeout
from mnp_core.infra.retry import RetryConfig, call_with_retry

NO_WAIT = dict(initial_wait_s=0, max_wait_s=0, jitter_s=0)
PRD = Path(__file__).resolve().parents[1] / "prd.md"


class FakeClock:
    """A clock the test advances, so hours pass instantly."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch):
    """tenacity's own clock, and nothing else in the process.

    tenacity reads `time.monotonic()` through its module's `time` name, so
    replacing that name moves only tenacity's idea of elapsed time.
    """
    fake = FakeClock()
    monkeypatch.setattr("tenacity.time", SimpleNamespace(monotonic=fake, sleep=lambda s: None))
    return fake


def times_out(clock, seconds: float, *, calls: list):
    """A call that spends `seconds` of the clock and then times out."""

    def fn():
        calls.append(clock.now)
        clock.now += seconds
        raise ProviderTimeout("no response")

    return fn


class TestFiveAttempts:
    def test_the_default_is_five(self) -> None:
        assert RetryConfig().max_attempts == 5

    def test_the_prd_says_the_same(self) -> None:
        """PRD 10.2's policy and PRD 3.4's `retry` block, against the code.
        The code once said eight while the PRD said five."""
        text = PRD.read_text(encoding="utf-8")
        attempts = RetryConfig().max_attempts
        assert re.findall(r"stop_after_attempt\((\d+)\)", text) == [str(attempts)]
        assert re.findall(r"max_attempts:\s*(\d+)", text) == [str(attempts)]

    def test_a_call_that_keeps_failing_stops_at_the_fifth(self, clock) -> None:
        calls: list = []
        with pytest.raises(ProviderTimeout):
            call_with_retry(times_out(clock, 900, calls=calls), RetryConfig(**NO_WAIT))
        assert len(calls) == 5

    def test_fast_failures_stop_at_the_count_too(self, clock) -> None:
        """Instant failures would be thousands of requests under a clock."""
        calls: list = []

        def fn():
            calls.append(1)
            raise ProviderServerError("500")

        with pytest.raises(ProviderServerError):
            call_with_retry(fn, RetryConfig(**NO_WAIT))
        assert len(calls) == 5

    def test_a_recovery_on_the_last_attempt_succeeds(self, clock) -> None:
        state = {"n": 0}

        def fn():
            state["n"] += 1
            if state["n"] < 5:
                clock.now += 900
                raise ProviderTimeout("wedged")
            return "ch_05"

        assert call_with_retry(fn, RetryConfig(**NO_WAIT)) == "ch_05"
        assert state["n"] == 5


class TestTheClockDecidesNothing:
    """The iron_shadow run, 2026-09-28: one audit call, the laptop asleep
    for most of 8,671 s, and no retry."""

    def test_a_call_that_spans_a_sleep_is_retried(self, clock) -> None:
        state = {"n": 0}

        def fn():
            state["n"] += 1
            if state["n"] == 1:
                clock.now += 8_671
                raise ProviderTimeout("claude CLI exceeded 900s")
            return "audit ok"

        assert call_with_retry(fn, RetryConfig(**NO_WAIT)) == "audit ok"
        assert state["n"] == 2

    def test_a_day_between_attempts_still_gets_every_attempt(self, clock) -> None:
        calls: list = []
        with pytest.raises(ProviderTimeout):
            call_with_retry(times_out(clock, 86_400, calls=calls), RetryConfig(**NO_WAIT))
        assert len(calls) == 5

    def test_there_is_no_deadline_to_set(self) -> None:
        """Not a default to tune: a field would invite the same failure back."""
        assert not hasattr(RetryConfig(), "max_elapsed_s")


class TestWhatIsNotRetried:
    """Retrying these produces a storm or cannot succeed. PRD 10.2."""

    @pytest.mark.parametrize(
        "cls",
        [
            pytest.param(errors.ProviderAuthError, id="bad credential"),
            pytest.param(errors.BudgetExceededError, id="exhausted budget"),
            pytest.param(errors.ProviderQuotaExceeded, id="exhausted quota"),
            pytest.param(errors.ConfigError, id="bad config"),
        ],
    )
    def test_it_is_raised_on_the_first_attempt(self, cls) -> None:
        calls: list = []

        def fn():
            calls.append(1)
            raise cls("no")

        with pytest.raises(cls):
            call_with_retry(fn, RetryConfig(**NO_WAIT))
        assert len(calls) == 1


class TestTheLogSaysWhatIsHappening:
    def _records(self, clock, caplog, seconds: float) -> list[logging.LogRecord]:
        calls: list = []
        with (
            caplog.at_level(logging.WARNING, logger="mnp_core.infra.retry"),
            pytest.raises(ProviderTimeout),
        ):
            call_with_retry(
                times_out(clock, seconds, calls=calls),
                RetryConfig(max_attempts=3, **NO_WAIT),
            )
        return [r for r in caplog.records if r.name == "mnp_core.infra.retry"]

    def test_each_failure_says_which_attempt_of_how_many(self, clock, caplog) -> None:
        records = self._records(clock, caplog, 900)
        assert [r.getMessage().split(" failed")[0] for r in records] == [
            "attempt 1/3",
            "attempt 2/3",
        ], "the last failure is raised, not announced as a retry"
        assert all(r.max_attempts == 3 and r.error == "ProviderTimeout" for r in records)

    def test_it_reports_the_time_since_the_first_not_only_the_sleep(
        self, clock, caplog
    ) -> None:
        """The sleep alone is what made a two-hour stall look like seconds."""
        records = self._records(clock, caplog, 900)
        assert [r.since_first_s for r in records] == [900, 1800]
        assert "900s after the first" in records[0].getMessage()

    def test_it_does_not_reuse_the_heartbeats_field(self, clock, caplog) -> None:
        """`elapsed_s` is the heartbeat's run time in the same event stream."""
        records = self._records(clock, caplog, 10)
        assert not any(hasattr(r, "elapsed_s") for r in records)
