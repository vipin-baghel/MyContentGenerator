"""The shared generate-validate-repair loop.

Most of its behaviour is exercised through the passes that use it. What is
tested here is the part no pass can see: what it leaves in the log. A repair
that succeeds is the common case and costs a paid call, so the log line is the
only record of what the first attempt got wrong. Two live runs failed ledger
extraction's schema on most chapters and never once named the field.
"""

from __future__ import annotations

import logging
from dataclasses import replace

import pytest
from pydantic import BaseModel, Field, create_model, model_validator
from tests.test_bible import StubProvider

from mnp_core.infra.errors import StoryGenerationError
from mnp_core.infra.retry import RetryConfig
from mnp_story.generate import generate_validated

NO_WAIT = RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0)


class Tiny(BaseModel):
    items: list[str] = Field(max_length=2)


class Loud(BaseModel):
    text: str = ""

    @model_validator(mode="after")
    def _always_fails(self) -> Loud:
        raise ValueError("x" * 1000)


def _run(model_cls, *payloads, what: str = "tiny"):
    provider = StubProvider(*payloads)
    return provider, generate_validated(
        model_cls,
        provider=provider,
        model="m",
        system="s",
        user="u",
        stage="t",
        retry=NO_WAIT,
        what=what,
    )


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


class TestASchemaFailureSaysWhatFailed:
    def test_the_field_and_the_rule_are_logged(self, caplog) -> None:
        with caplog.at_level(logging.WARNING, logger="mnp_story.generate"):
            _run(Tiny, {"items": ["a", "b", "c"]}, {"items": ["a"]})
        line = next(m for m in _warnings(caplog) if "failed schema validation" in m)
        assert "tiny attempt 1 failed schema validation: items:" in line
        assert "at most 2 items" in line

    def test_many_errors_are_summarised_not_listed(self, caplog) -> None:
        wide = create_model("Wide", **{f"f{i}": (str, Field(max_length=1)) for i in range(12)})
        bad = {f"f{i}": "xx" for i in range(12)}
        with (
            caplog.at_level(logging.WARNING, logger="mnp_story.generate"),
            pytest.raises(StoryGenerationError),
        ):
            _run(wide, bad, bad, what="wide")
        line = next(m for m in _warnings(caplog) if "failed schema validation" in m)
        assert "...and 4 more" in line

    def test_each_logged_problem_is_bounded(self, caplog) -> None:
        """A validator message can quote model output; the log stays short."""
        with (
            caplog.at_level(logging.WARNING, logger="mnp_story.generate"),
            pytest.raises(StoryGenerationError),
        ):
            _run(Loud, {}, {}, what="loud")
        line = next(m for m in _warnings(caplog) if "failed schema validation" in m)
        detail = line.split("failed schema validation: ", 1)[1]
        assert all(len(part) <= 200 for part in detail.split("; "))
        assert len(line) < 2000

    def test_the_repair_prompt_keeps_the_full_text(self, caplog) -> None:
        """Truncation is for the log only; the model needs the whole message."""
        provider = StubProvider({}, {})
        with pytest.raises(StoryGenerationError):
            generate_validated(
                Loud,
                provider=provider,
                model="m",
                system="s",
                user="u",
                stage="t",
                retry=NO_WAIT,
            )
        assert "x" * 1000 in provider.calls[1]["user"]


# ---------------------------------------------------------------------------
# Failed attempts are spend too.
#
# Only the attempt that finally succeeded used to reach the tracker, so an
# error envelope still carrying `total_cost_usd`, a paid reply with nothing
# usable in it, and a 900 s timeout were all invisible to `--max-cost` and to
# every reported total — which under-counted exactly when a run went wrong.
# ---------------------------------------------------------------------------


class Flaky:
    """Raises or answers from a script, one entry per call."""

    name = "flaky"

    def __init__(self, *script) -> None:
        self.script = list(script)
        self.calls = 0

    def complete_json(self, *, system, user, schema, model, **kw):
        from mnp_core.models.results import LLMResult, Usage

        self.calls += 1
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(step, Exception):
            raise step
        return LLMResult(data=step, usage=Usage(cost_usd=0.01, model=model))


def _billed(cost: float):
    from mnp_core.models.results import Usage

    return Usage(input_tokens=100, output_tokens=900, cost_usd=cost, model="m")


#: The shipped attempt count, without the waits.
SHIPPED = replace(RetryConfig(), initial_wait_s=0, max_wait_s=0, jitter_s=0)


def _counted(provider, costs, retry=SHIPPED):
    from mnp_story.generate import call_counted

    return call_counted(
        lambda: provider.complete_json(system="s", user="u", schema={}, model="m"),
        costs=costs,
        stage="chapter",
        retry=retry,
    )


class TestFailedAttemptsAreBooked:
    def test_a_billed_failure_reaches_the_tracker(self) -> None:
        from mnp_core.infra.costs import CostTracker
        from mnp_core.infra.errors import ProviderServerError

        costs = CostTracker()
        provider = Flaky(ProviderServerError("529", usage=_billed(0.40)), {"items": []})
        _counted(provider, costs)
        assert costs.total_usd == pytest.approx(0.41)
        assert costs.calls == 2
        assert costs.failed_calls == 1
        assert costs.by_stage["chapter_failed"] == pytest.approx(0.40)
        assert costs.by_stage["chapter"] == pytest.approx(0.01)

    def test_a_timeout_is_a_call_of_unknown_cost(self) -> None:
        """Killed mid-generation: something was spent, and nobody can say what."""
        from mnp_core.infra.costs import CostTracker
        from mnp_core.infra.errors import ProviderTimeout

        costs = CostTracker()
        _counted(Flaky(ProviderTimeout("900s"), ProviderTimeout("900s"), {"x": 1}), costs)
        assert costs.calls == 3
        assert costs.unknown_cost_calls == 2
        assert costs.summary()["unknown_cost_calls"] == 2

    def test_failed_spend_trips_the_ceiling(self) -> None:
        from mnp_core.infra.costs import CostTracker
        from mnp_core.infra.errors import BudgetExceededError, ProviderServerError

        costs = CostTracker(max_usd=1.0)
        _counted(Flaky(ProviderServerError("500", usage=_billed(1.37)), {"x": 1}), costs)
        with pytest.raises(BudgetExceededError):
            costs.checkpoint(where="ch_02")

    def test_a_bad_response_is_retried_once_not_every_attempt(self) -> None:
        """PRD 10.1 says once. RETRYABLE alone gave it every attempt — eight,
        then: about $11 and seventy minutes of one chapter's malformed reply."""
        from mnp_core.infra.costs import CostTracker
        from mnp_core.infra.errors import RETRYABLE, ProviderBadResponse, ProviderError

        costs = CostTracker()
        provider = Flaky(ProviderBadResponse("no structured_output", usage=_billed(1.37)))
        with pytest.raises(ProviderError) as caught:
            _counted(provider, costs)
        assert provider.calls == 2
        assert not isinstance(caught.value, RETRYABLE), "a third attempt must not follow"
        assert costs.total_usd == pytest.approx(2.74), "both paid attempts are booked"

    def test_one_bad_response_is_still_retried(self) -> None:
        from mnp_core.infra.costs import CostTracker
        from mnp_core.infra.errors import ProviderBadResponse

        costs = CostTracker()
        result = _counted(Flaky(ProviderBadResponse("empty"), {"x": 1}), costs)
        assert result.data == {"x": 1}

    def test_the_repair_loop_books_what_it_bought(self) -> None:
        from mnp_core.infra.costs import CostTracker
        from mnp_core.infra.errors import ProviderServerError

        costs = CostTracker()
        generate_validated(
            Tiny,
            provider=Flaky(ProviderServerError("503", usage=_billed(0.25)), {"items": []}),
            model="m",
            system="s",
            user="u",
            stage="ledger",
            costs=costs,
            retry=SHIPPED,
        )
        assert costs.by_stage["ledger_failed"] == pytest.approx(0.25)

    def test_the_bible_and_outline_passes_book_their_failures(self) -> None:
        """The two passes with their own loop, which bypassed the shared one."""
        from tests.test_bible import AUDIT_CLEAN, bible_payload
        from tests.test_outline import outline_payload

        from mnp_core.infra.costs import CostTracker
        from mnp_core.infra.errors import ProviderServerError
        from mnp_story.bible import generate_bible
        from mnp_story.duration import plan_duration
        from mnp_story.models import StoryBible
        from mnp_story.originality import ProtectedNames
        from mnp_story.outline import generate_outline

        failure = ProviderServerError("529", usage=_billed(0.30))
        costs = CostTracker()
        generate_bible(
            "a low-rank hunter gains a multiplier system",
            provider=Flaky(failure, bible_payload(), AUDIT_CLEAN),
            model="m",
            protected=ProtectedNames(entries=("Emberfall Saga",)),
            costs=costs,
            retry=SHIPPED,
        )
        assert costs.by_stage["bible_failed"] == pytest.approx(0.30)

        generate_outline(
            StoryBible.model_validate(bible_payload()).finalise(),
            plan_duration(10800),
            provider=Flaky(failure, outline_payload()),
            model="m",
            costs=costs,
            retry=SHIPPED,
            arcs_range=(4, 4),  # the fixture's four arcs
        )
        assert costs.by_stage["outline_failed"] == pytest.approx(0.30)
