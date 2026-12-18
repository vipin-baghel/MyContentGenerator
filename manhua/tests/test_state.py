"""Checkpointing and `--resume`. PRD section 11.2.

A fifteen-chapter run is two and a quarter hours and about eleven dollars,
written strictly in sequence. The failure this exists for is a dropped
connection at chapter twelve, so the tests here simulate exactly that: run
until a pass raises, then run again against the same state and check that the
second run continues rather than restarts.

Two properties carry the feature.

* **Nothing already paid for is bought twice.** Measured by counting calls to
  the stubbed provider across the two runs.
* **The resumed story is the same story.** The ledger is the pipeline's
  memory; a resume that restarts it empty would produce chapters written
  blind to everything before them, which no gate would catch.
"""

from __future__ import annotations

import json

import pytest
from tests.test_bible import AUDIT_CLEAN, bible_payload
from tests.test_runner import (
    AUDIT_OK,
    LEDGER_OK,
    ScriptedProvider,
    chapter_plans,
    full_provider,
    make_plan,
    outline_payload,
    prose,
    runner,
)

from mnp_core.infra.costs import CostTracker
from mnp_core.models.results import LLMResult, Usage
from mnp_story.duration import plan_duration
from mnp_story.state import (
    STATE_VERSION,
    ResumeRefused,
    StoryState,
    fingerprint,
    load_state,
)

CHAPTERS = 2


class Crashes(ScriptedProvider):
    """A provider that stops answering after a given number of calls.

    Stands in for the thing that actually goes wrong on a two-hour run: a
    dropped connection, a rate limit, a laptop lid.
    """

    def __init__(self, *, after: int, **by_stage) -> None:
        super().__init__(**by_stage)
        self.after = after

    def complete_json(self, **kw) -> LLMResult:
        if len(self.calls) >= self.after:
            raise ConnectionError("the network went away")
        return super().complete_json(**kw)


def crashing_provider(*, after: int, **overrides) -> Crashes:
    base = dict(
        bible=[bible_payload()],
        originality=[AUDIT_CLEAN],
        outline=[outline_payload(arcs=CHAPTERS)],
        chapter_outline=[chapter_plans()],
        prose=[prose()],
        ledger=[LEDGER_OK],
        audit=[AUDIT_OK],
    )
    base.update(overrides)
    return Crashes(after=after, **base)


def state_file(tmp_path):
    return tmp_path / ".work" / "story_state.json"


def resumable(provider, path, *, resume: bool, costs: CostTracker | None = None):
    return runner(
        provider,
        arcs=CHAPTERS,
        costs=costs or CostTracker(),
        state_path=path,
        resume=resume,
    )


class TestFingerprint:
    """A resume must be the same run, or it must refuse."""

    def _fp(self, **kw):
        base = dict(
            premise="a courier who trades memories for speed",
            plan=make_plan(2),
            models={"chapter": "claude-sonnet-5"},
            arcs_range=(2, 2),
        )
        base.update(kw)
        return fingerprint(**base)

    def test_identical_inputs_agree(self) -> None:
        assert self._fp() == self._fp()

    def test_whitespace_in_the_premise_is_not_a_different_run(self) -> None:
        assert self._fp(premise="  a courier who trades memories for speed ") == (self._fp())

    @pytest.mark.parametrize(
        "change",
        [
            {"premise": "a different story entirely"},
            {"plan": make_plan(3)},
            {"models": {"chapter": "claude-haiku-4-5-20251001"}},
            {"arcs_range": (2, 4)},
            # Every per-part figure the same: only the split differs, and
            # the split is what `parts_gated` is keyed by.
            {"plan": plan_duration(1200, chapter_target_s=600, parts=2)},
        ],
    )
    def test_anything_that_changes_the_story_changes_the_fingerprint(self, change) -> None:
        assert self._fp(**change) != self._fp()

    def test_a_checkpoint_from_before_the_part_count_still_resumes(self, tmp_path) -> None:
        """Refused, every half-bought story would be stranded by an upgrade."""
        path = state_file(tmp_path)
        StoryState(fingerprint=self._fp(legacy=True)).save(path)
        state = load_state(path, expect=self._fp(), legacy=self._fp(legacy=True))
        assert state.fingerprint == self._fp(), "pinned to the part count from here on"
        with pytest.raises(ResumeRefused, match="part count"):
            load_state(path, expect=self._fp(plan=make_plan(3)))


class TestLoading:
    def test_no_file_is_a_fresh_start_not_an_error(self, tmp_path) -> None:
        state = load_state(tmp_path / "absent.json", expect="abc")
        assert state.chapters == []
        assert state.fingerprint == "abc"

    def test_a_foreign_state_file_is_refused(self, tmp_path) -> None:
        path = state_file(tmp_path)
        StoryState(fingerprint="one").save(path)
        with pytest.raises(ResumeRefused, match="different run"):
            load_state(path, expect="two")

    def test_an_unreadable_state_file_is_refused_not_discarded(self, tmp_path) -> None:
        """Silently starting over is a surprise measured in hours."""
        path = state_file(tmp_path)
        path.parent.mkdir(parents=True)
        path.write_text("{ not json", encoding="utf-8")
        with pytest.raises(ResumeRefused, match="could not be read"):
            load_state(path, expect="one")

    def test_a_future_state_version_is_refused(self, tmp_path) -> None:
        path = state_file(tmp_path)
        state = StoryState(fingerprint="one")
        state.state_version = STATE_VERSION + 1
        state.save(path)
        with pytest.raises(ResumeRefused, match="state version"):
            load_state(path, expect="one")


class TestCheckpointing:
    def test_state_is_written_without_being_asked_to_resume(self, tmp_path) -> None:
        """A run never checkpointed cannot be resumed after the fact."""
        path = state_file(tmp_path)
        resumable(
            full_provider(outline=[outline_payload(arcs=CHAPTERS)]), path, resume=False
        ).run("premise")
        assert path.is_file()

    def test_nothing_is_written_without_a_path(self, tmp_path) -> None:
        runner(full_provider(outline=[outline_payload(arcs=CHAPTERS)]), arcs=CHAPTERS).run(
            "premise"
        )
        assert not list(tmp_path.rglob("story_state.json"))

    def test_every_finished_chapter_is_recorded(self, tmp_path) -> None:
        path = state_file(tmp_path)
        resumable(
            full_provider(outline=[outline_payload(arcs=CHAPTERS)]), path, resume=False
        ).run("premise")
        state = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert len(state.chapters) == CHAPTERS
        assert state.ledger.through_chapter == state.chapters[-1].chapter_id


class TestResumingAfterACrash:
    def _crash_then_resume(self, tmp_path, *, after: int):
        path = state_file(tmp_path)
        first = crashing_provider(after=after)
        with pytest.raises(ConnectionError):
            resumable(first, path, resume=True).run("premise")

        second = full_provider(outline=[outline_payload(arcs=CHAPTERS)])
        result = resumable(second, path, resume=True).run("premise")
        return first, second, result

    def test_the_run_completes_on_the_second_attempt(self, tmp_path) -> None:
        _, _, result = self._crash_then_resume(tmp_path, after=6)
        assert len(result.chapters) == CHAPTERS

    def test_the_blueprint_is_not_bought_twice(self, tmp_path) -> None:
        """The crash happens after the bible; the resume must not redo it."""
        first, second, _ = self._crash_then_resume(tmp_path, after=6)
        assert first.count("bible") == 1
        assert second.count("bible") == 0

    #: bible, originality, outline, one chapter outline per arc, then prose,
    #: audit and ledger for chapter one — eight calls, after which chapter one
    #: is checkpointed and chapter two has not started.
    AFTER_ONE_CHAPTER = 8

    def test_a_finished_chapter_is_not_rewritten(self, tmp_path) -> None:
        first, second, result = self._crash_then_resume(tmp_path, after=self.AFTER_ONE_CHAPTER)
        assert first.count("prose") == 1
        assert second.count("prose") == 1, "only the unwritten chapter"
        assert len(result.chapters) == CHAPTERS

    def test_scene_numbering_continues_rather_than_restarts(self, tmp_path) -> None:
        """Scene ids are identities; a reused number collides downstream."""
        _, _, result = self._crash_then_resume(tmp_path, after=self.AFTER_ONE_CHAPTER)
        ids = [int(s.scene_id) for c in result.chapters for s in c.scenes]
        assert ids == list(range(1, len(ids) + 1))

    def test_the_ledger_survives_the_crash(self, tmp_path) -> None:
        """Restarting it empty would make later chapters blind to earlier ones."""
        _, _, result = self._crash_then_resume(tmp_path, after=self.AFTER_ONE_CHAPTER)
        assert result.ledger.through_chapter == result.chapters[-1].chapter_id
        assert result.ledger.established_facts

    def test_the_second_chapter_is_written_against_the_restored_ledger(self, tmp_path) -> None:
        """The property the whole feature turns on.

        Chapter two is composed against the record chapter one produced. If a
        resume restarts the ledger empty, chapter two is written blind and no
        gate downstream would catch it.
        """
        _, second, _ = self._crash_then_resume(tmp_path, after=self.AFTER_ONE_CHAPTER)
        prompt = second.users("prose")[0]
        assert "Gates reopen larger" in prompt, "chapter one's established fact"

    def test_prior_spend_is_carried_forward(self, tmp_path) -> None:
        path = state_file(tmp_path)
        with pytest.raises(ConnectionError):
            resumable(crashing_provider(after=6), path, resume=True).run("premise")

        costs = CostTracker()
        resumable(
            full_provider(outline=[outline_payload(arcs=CHAPTERS)]),
            path,
            resume=True,
            costs=costs,
        ).run("premise")
        assert costs.calls > CHAPTERS, "the first run's calls are counted too"
        assert costs.by_stage["bible"] > 0, "a stage this run never called"


class TestTheCostCeiling:
    """`--max-cost` bounds a `generate` run, not just an `outline` one.

    The flag was accepted by both commands and checked by neither on the
    generate path: `costs.checkpoint()` was only ever called from `outline`.
    A ceiling that silently does nothing is worse than no ceiling, because an
    operator leaves an unattended run trusting it.
    """

    def _run(self, tmp_path, ceiling: float):
        from mnp_core.infra.errors import BudgetExceededError

        costs = CostTracker(max_usd=ceiling)
        with pytest.raises(BudgetExceededError) as caught:
            resumable(
                full_provider(outline=[outline_payload(arcs=CHAPTERS)]),
                state_file(tmp_path),
                resume=False,
                costs=costs,
            ).run("premise")
        return costs, caught.value

    def test_the_run_stops_when_the_ceiling_is_passed(self, tmp_path) -> None:
        # The stub bills $0.01 a call and a clean run makes ~17, so a ceiling
        # of five cents is passed partway through the chapter loop.
        _, error = self._run(tmp_path, 0.05)
        assert "ceiling" in str(error)

    def test_it_stops_at_a_chapter_boundary(self, tmp_path) -> None:
        """A run halted mid-chapter leaves a half-narrated chapter."""
        _, error = self._run(tmp_path, 0.05)
        assert "ch_" in str(error), "names the chapter it stopped after"

    def test_the_finished_work_is_checkpointed_before_stopping(self, tmp_path) -> None:
        """The error says to raise the ceiling and resume, so it must be there."""
        self._run(tmp_path, 0.05)
        state = StoryState.model_validate_json(state_file(tmp_path).read_text(encoding="utf-8"))
        assert state.chapters, "stopped without saving what was paid for"

    def test_raising_the_ceiling_and_resuming_continues(self, tmp_path) -> None:
        self._run(tmp_path, 0.05)
        costs = CostTracker(max_usd=100.0)
        result = resumable(
            full_provider(outline=[outline_payload(arcs=CHAPTERS)]),
            state_file(tmp_path),
            resume=True,
            costs=costs,
        ).run("premise")
        assert len(result.chapters) == CHAPTERS

    def test_resuming_at_the_same_ceiling_buys_nothing(self, tmp_path) -> None:
        """Checked only after a chapter, a resume that forgot to raise the
        ceiling bought one more chapter and then stopped again."""
        from mnp_core.infra.errors import BudgetExceededError

        self._run(tmp_path, 0.05)
        again = full_provider(outline=[outline_payload(arcs=CHAPTERS)])
        with pytest.raises(BudgetExceededError, match="the start of ch_02"):
            resumable(
                again,
                state_file(tmp_path),
                resume=True,
                costs=CostTracker(max_usd=0.05),
            ).run("premise")
        assert again.count("prose") == 0

    def test_no_ceiling_means_no_stop(self, tmp_path) -> None:
        costs = CostTracker(max_usd=0.0)
        result = resumable(
            full_provider(outline=[outline_payload(arcs=CHAPTERS)]),
            state_file(tmp_path),
            resume=False,
            costs=costs,
        ).run("premise")
        assert len(result.chapters) == CHAPTERS


class TestWithoutResume:
    def test_existing_state_is_ignored(self, tmp_path) -> None:
        """Without the flag, a second run is a second run."""
        path = state_file(tmp_path)
        with pytest.raises(ConnectionError):
            resumable(crashing_provider(after=6), path, resume=True).run("premise")

        second = full_provider(outline=[outline_payload(arcs=CHAPTERS)])
        resumable(second, path, resume=False).run("premise")
        assert second.count("bible") == 1, "everything regenerated"

    def test_a_foreign_state_file_does_not_block_a_fresh_run(self, tmp_path) -> None:
        path = state_file(tmp_path)
        StoryState(fingerprint="somebody else's run").save(path)
        result = resumable(
            full_provider(outline=[outline_payload(arcs=CHAPTERS)]),
            path,
            resume=False,
        ).run("premise")
        assert len(result.chapters) == CHAPTERS


class TestAVersionOneCheckpoint:
    """Written before per-chapter updates and gated parts were recorded.

    Refusing it would strand a half-bought story. It is adopted instead:
    what it gated is left alone, and what it cannot rebuild the record
    around is not rewritten.
    """

    def _legacy(self, tmp_path):
        from tests.test_parts import run as run_parts

        path = state_file(tmp_path)
        run_parts(through_part=1, state_path=path)
        raw = json.loads(path.read_text(encoding="utf-8"))
        for key in ("chapter_updates", "parts_gated", "regenerations_skipped"):
            raw.pop(key)
        raw.update(state_version=1, stage="gates")
        path.write_text(json.dumps(raw), encoding="utf-8")
        return path

    def test_it_loads(self, tmp_path) -> None:
        path = self._legacy(tmp_path)
        state = load_state(
            path,
            expect=StoryState.model_validate_json(path.read_text(encoding="utf-8")).fingerprint,
        )
        assert state.state_version == 1
        assert state.chapters

    def test_what_it_gated_is_left_alone(self, tmp_path) -> None:
        from tests.test_parts import provider as parts_provider
        from tests.test_parts import run as run_parts

        from mnp_story.runner import RunBudget

        path = self._legacy(tmp_path)
        prov = parts_provider()
        result = run_parts(
            provider=prov,
            state_path=path,
            resume=True,
            budget=RunBudget(max_total_regenerations=6, max_gate_rounds=1),
        )
        assert result.parts[0].delivered
        assert all(
            "CHAPTER ch_01:" not in u and "CHAPTER ch_02:" not in u for u in prov.users("prose")
        ), "part one is not rewritten"
        assert result.parts[1].is_written
        saved = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert saved.state_version == STATE_VERSION
        assert set(saved.chapter_updates) == {"ch_03", "ch_04"}
        assert any("each chapter's update" in s for s in result.skipped_repairs), (
            "part two's rewrites need a record part one cannot rebuild"
        )

    def test_a_part_with_no_bundle_on_disk_is_gated_before_it_is_written(
        self, tmp_path
    ) -> None:
        """Version 1 set its stage before writing, so a part it gated may have
        no bundle. Adopted with no verdict and no record to rebuild, it was
        written `pass`, stamped validated, with no gates at all."""
        from tests.test_parts import make_plan as parts_plan
        from tests.test_parts import run as run_parts

        from mnp_story.bundle import write_story

        path = self._legacy(tmp_path)
        result = run_parts(state_path=path, resume=True)
        assert result.parts[0].delivered
        write_story(
            tmp_path / "story",
            result,
            parts_plan(),
            premise="p",
            generator="g",
            models={},
        )
        part = tmp_path / "story" / "part_01"
        manifest = json.loads((part / "bundle.json").read_text(encoding="utf-8"))
        report = json.loads((part / "quality_report.json").read_text(encoding="utf-8"))
        assert report["gates"], "gated, not waved through"
        assert manifest["gates"]["quality"] == report["verdict"]
        assert manifest["gates"]["quality"] != "pass", "the stub story fails its gates"


class TestRoundTrip:
    def test_the_state_file_is_valid_json_the_model_reads_back(self, tmp_path) -> None:
        path = state_file(tmp_path)
        result = resumable(
            full_provider(outline=[outline_payload(arcs=CHAPTERS)]),
            path,
            resume=False,
        ).run("premise")
        state = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert state.bible.title == result.bible.title
        assert [c.chapter_id for c in state.chapters] == [c.chapter_id for c in result.chapters]
        assert state.bible_result().originality is not None


def test_usage_is_not_double_counted_on_restore() -> None:
    """`restore_costs` adds prior spend; it must not also re-add its own."""
    costs = CostTracker()
    costs.add(Usage(input_tokens=1, output_tokens=1, cost_usd=0.10, model="m"), stage="s")
    state = StoryState(costs=costs.summary())

    fresh = CostTracker()
    state.restore_costs(fresh)
    assert fresh.total_usd == pytest.approx(0.10)
    assert fresh.calls == 1


def test_failed_calls_survive_a_resume() -> None:
    """A resumed run's total must still say how much of it was guesswork."""
    costs = CostTracker()
    costs.add_failure(Usage(cost_usd=0.40, model="m"), stage="chapter")
    costs.add_failure(None, stage="chapter")
    state = StoryState(costs=costs.summary())

    fresh = CostTracker()
    state.restore_costs(fresh)
    assert fresh.failed_calls == 2
    assert fresh.unknown_cost_calls == 1
    assert fresh.total_usd == pytest.approx(0.40)
    assert fresh.by_stage["chapter_failed"] == pytest.approx(0.40)
