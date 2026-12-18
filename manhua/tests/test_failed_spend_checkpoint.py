"""A failed call's spend reaches the checkpoint, and the ceiling is checked
before every paid planning pass. PRD 10.5, 11.2.

`call_counted` books every failed attempt, but only in the process's tracker:
the checkpoint was saved when a chapter finished, so a chapter that failed
took everything it had cost out of the record. A resume's ceiling counts the
record, so a chapter failing the same way on every resume spent without
limit — four resumes, $2 of billed failures against a $1 ceiling, and a
checkpoint still reading eight cents.

And the first ceiling check was at chapter one: a ceiling below the planning
cost bought the blueprint, the outline and every arc's chapter plans before
it stopped.

Both run paths: the sequential one and arcs in parallel.
"""

from __future__ import annotations

import json

import pytest
from tests.test_parts import make_plan
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import generate, state_of
from tests.test_runner import ScriptedProvider

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import (
    BudgetExceededError,
    ProviderError,
    ProviderServerError,
)
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.results import LLMResult, Usage
from mnp_story.gates import GateConfig
from mnp_story.originality import ProtectedNames
from mnp_story.runner import RunBudget, StoryRunner

NO_WAIT = RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0)


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


class FailsOn(ScriptedProvider):
    """The scripted story, with one call that fails after being billed.

    `stage` and `nth` pick the call (1-based among that stage's calls); it
    fails `times` times, each billed `cost` — or of unknown cost with None.
    `watch`, when set, is called at each call with the stage, so a test can
    look at the checkpoint on disk at that moment.
    """

    def __init__(
        self, *, stage, nth=1, times=1_000, cost=0.5, error=ProviderError, watch=None, base=None
    ) -> None:
        base = base or parts_provider()
        super().__init__(**{k: list(v) for k, v in base.queues.items()})
        self.stage, self.nth, self.times, self.cost = stage, nth, times, cost
        self.error, self.watch = error, watch
        self.seen = 0
        self.failures = 0

    def complete_json(self, *, system, user, schema, model, **kw) -> LLMResult:
        stage = self._classify(system, schema)
        if self.watch is not None:
            self.watch(stage)
        if stage == self.stage:
            self.seen += 1
            if self.seen >= self.nth and self.failures < self.times:
                self.failures += 1
                usage = None if self.cost is None else Usage(cost_usd=self.cost, model=model)
                raise self.error(f"{stage} failed", usage=usage)
        return super().complete_json(system=system, user=user, schema=schema, model=model, **kw)


def story_runner(provider, path, *, costs=None, resume=False, workers=1, retry=NO_WAIT):
    return StoryRunner(
        provider=provider,
        plan=make_plan(),
        costs=costs or CostTracker(),
        retry=retry,
        budget=RunBudget(max_gate_rounds=0),
        gate_config=GateConfig(),
        protected=ProtectedNames(entries=("Emberfall Saga",)),
        arcs_range=(4, 4),
        chapter_workers=workers,
        state_path=path,
        resume=resume,
    )


def saved(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# story-run-4
# ---------------------------------------------------------------------------


class TestAFailedChaptersSpendIsKept:
    @pytest.mark.parametrize("workers", [1, 2], ids=["sequential", "parallel"])
    def test_it_is_in_the_checkpoint_when_the_run_stops(self, tmp_path, workers) -> None:
        path = tmp_path / ".work" / "story_state.json"
        costs = CostTracker()
        with pytest.raises(ProviderError):
            story_runner(FailsOn(stage="prose", nth=2), path, costs=costs, workers=workers).run(
                "premise"
            )
        record = saved(path)["costs"]
        assert record["total_usd"] == pytest.approx(round(costs.total_usd, 4))
        assert record["failed_calls"] == costs.failed_calls >= 1
        assert record["total_usd"] >= 0.5, "the billed failure is on the record"

    def test_the_chapter_it_was_writing_is_not_recorded(self, tmp_path) -> None:
        """Spend only: the ledger is committed in memory before the chapter is
        recorded, and a whole-state save there would keep the facts of a
        chapter that does not exist."""
        path = tmp_path / ".work" / "story_state.json"
        with pytest.raises(ProviderError):
            story_runner(FailsOn(stage="audit", nth=2), path).run("premise")
        state = saved(path)
        assert [c["chapter_id"] for c in state["chapters"]] == ["ch_01"]
        assert state["ledger"]["through_chapter"] == "ch_01"

    def test_it_reaches_the_checkpoint_when_the_call_fails(self, tmp_path) -> None:
        """Not only on the way out: a run stopped from outside — the web's
        Stop kills the process tree — gets no way out to record it on. A
        retryable failure that the next attempt recovers from is on the
        record before that next attempt is made."""
        path = tmp_path / ".work" / "story_state.json"
        on_disk: list[float] = []

        def watch(stage):
            if stage == "prose" and path.is_file():
                on_disk.append(saved(path)["costs"]["total_usd"])

        provider = FailsOn(
            stage="prose", times=1, cost=0.5, error=ProviderServerError, watch=watch
        )
        story_runner(
            provider,
            path,
            retry=RetryConfig(max_attempts=2, initial_wait_s=0, max_wait_s=0, jitter_s=0),
        ).run("premise")
        # The first prose call fails billed; the retry sees it already saved.
        assert on_disk[1] == pytest.approx(on_disk[0] + 0.5)

    def test_a_first_pass_that_fails_leaves_a_checkpoint_of_its_spend(self, tmp_path) -> None:
        """No checkpoint yet: one is written holding the spend, so a resume
        still counts it against the ceiling."""
        path = tmp_path / ".work" / "story_state.json"
        with pytest.raises(ProviderError):
            story_runner(FailsOn(stage="bible", cost=0.2), path).run("premise")
        state = saved(path)
        assert state["bible"] is None
        assert state["costs"]["total_usd"] == pytest.approx(0.2)
        assert state["agreed"]["scope"] == "prose"
        resumed = story_runner(parts_provider(), path, resume=True, costs=CostTracker())
        resumed.run("premise")
        assert resumed.costs.by_stage["bible_failed"] == pytest.approx(0.2)

    def test_a_timeout_is_recorded_as_a_call_of_unknown_cost(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        with pytest.raises(ProviderError):
            story_runner(FailsOn(stage="prose", cost=None), path).run("premise")
        assert saved(path)["costs"]["unknown_cost_calls"] == 1

    def test_a_foreign_checkpoint_is_not_patched(self, tmp_path) -> None:
        """A fresh run over somebody else's checkpoint never puts its spend
        into theirs, and never replaces it before it has a checkpoint of its
        own: that one may hold paid chapters (money-1, test_foreign_checkpoint_kept)."""
        from mnp_story.state import StoryState

        path = tmp_path / ".work" / "story_state.json"
        StoryState(fingerprint="somebody else's", premise="another").save(path)
        before = path.read_bytes()
        with pytest.raises(ProviderError):
            story_runner(FailsOn(stage="bible", cost=0.2), path).run("premise")
        assert path.read_bytes() == before


class TestTheCeilingCountsIt:
    def test_resumes_of_a_failing_chapter_stop_at_the_ceiling(
        self,
        tmp_path,
        names,
        monkeypatch,
    ) -> None:
        """The reproduction, through the CLI: $0.50 billed and failed on
        ch_02's prose every time, against a $1.00 ceiling."""
        out = tmp_path / "story"
        first = FailsOn(stage="prose", nth=2)
        assert (
            generate(monkeypatch, first, out, names, "--yes", "--max-cost", "1").exit_code == 4
        )
        assert state_of(out).costs["total_usd"] == pytest.approx(0.60)

        second = FailsOn(stage="prose", nth=1)
        assert generate(monkeypatch, second, out, names, "--resume").exit_code == 4
        assert state_of(out).costs["total_usd"] == pytest.approx(1.10)

        third = FailsOn(stage="prose", nth=1)
        result = generate(monkeypatch, third, out, names, "--resume")
        assert result.exit_code == 9, result.output
        assert third.calls == [] and third.failures == 0, "nothing more is bought"

    def test_the_run_error_and_the_checkpoint_agree(
        self,
        tmp_path,
        names,
        monkeypatch,
    ) -> None:
        out = tmp_path / "story"
        result = generate(
            monkeypatch, FailsOn(stage="prose", nth=2), out, names, "--yes", "--log-json"
        )
        assert result.exit_code == 4
        [error] = [
            json.loads(line)
            for line in result.stderr.splitlines()
            if line.strip() and json.loads(line).get("event") == "run.error"
        ]
        assert error["spent_usd"] == pytest.approx(state_of(out).costs["total_usd"])


# ---------------------------------------------------------------------------
# story-run-14
# ---------------------------------------------------------------------------


class TestTheCeilingBeforePlanning:
    @pytest.mark.parametrize("workers", [1, 2], ids=["sequential", "parallel"])
    def test_it_stops_before_the_outline(self, tmp_path, workers) -> None:
        """The reproduction: $0.01 a call against $0.005 bought ten planning
        calls before stopping at `the start of ch_01`."""
        path = tmp_path / ".work" / "story_state.json"
        provider = parts_provider()
        with pytest.raises(BudgetExceededError, match="the arc outline"):
            story_runner(provider, path, costs=CostTracker(max_usd=0.005), workers=workers).run(
                "premise"
            )
        assert [s for s, _ in provider.calls] == ["bible", "originality"]
        assert saved(path)["bible"] is not None, "the blueprint it bought is kept"

    def test_a_resume_at_the_same_ceiling_buys_nothing(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        with pytest.raises(BudgetExceededError):
            story_runner(parts_provider(), path, costs=CostTracker(max_usd=0.005)).run(
                "premise"
            )
        again = parts_provider()
        with pytest.raises(BudgetExceededError, match="the arc outline"):
            story_runner(again, path, costs=CostTracker(max_usd=0.005), resume=True).run(
                "premise"
            )
        assert again.calls == []

    @pytest.mark.parametrize("workers", [1, 2], ids=["sequential", "parallel"])
    def test_it_stops_between_two_arcs_plans_and_keeps_the_first(
        self, tmp_path, workers
    ) -> None:
        path = tmp_path / ".work" / "story_state.json"
        first = parts_provider()
        # Bible, originality and outline are $0.03; arc_1's plans take it past.
        with pytest.raises(BudgetExceededError, match="the chapter plans for arc_2"):
            story_runner(first, path, costs=CostTracker(max_usd=0.035), workers=workers).run(
                "premise"
            )
        assert first.count("chapter_outline") == 1
        assert [p["chapter_id"] for p in saved(path)["plans"]] == ["ch_01"]

        second = parts_provider()
        result = story_runner(second, path, resume=True, workers=workers).run("premise")
        assert second.count("chapter_outline") == 3, "only the arcs not yet planned"
        assert [p.chapter_id for p in result.plans] == ["ch_01", "ch_02", "ch_03", "ch_04"]
        assert [p.arc_id for p in result.plans] == ["arc_1", "arc_2", "arc_3", "arc_4"]

    def test_the_cli_stops_there_too(self, tmp_path, names, monkeypatch) -> None:
        out = tmp_path / "story"
        provider = parts_provider()
        result = generate(monkeypatch, provider, out, names, "--yes", "--max-cost", "0.005")
        assert result.exit_code == 9
        assert provider.count("chapter_outline") == 0


class TestTheTrackerSaysWhenACallFails:
    def test_failures_only_and_never_fatal(self) -> None:
        told: list[str] = []
        costs = CostTracker()
        costs.on_failure = lambda tracker, stage: told.append(stage)
        costs.add(Usage(cost_usd=0.1, model="m"), stage="chapter")
        costs.add_failure(Usage(cost_usd=0.2, model="m"), stage="chapter")
        costs.add_failure(None, stage="audit")
        assert told == ["chapter", "audit"]

        def boom(tracker, stage):
            raise RuntimeError("a listener that breaks")

        costs.on_failure = boom
        costs.add_failure(None, stage="ledger")  # does not raise
        assert costs.failed_calls == 3
