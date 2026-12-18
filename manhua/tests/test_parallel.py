"""Arc-parallel generation. PRD 6.9, `--chapter-workers`.

This is the one feature in the module that makes the output *worse* on
purpose. Sequentially, chapter N is written against the record chapter N-1
produced, and that is the entire mechanism preventing drift across 36,000
words. In parallel, arc 3 starts before arc 2 exists.

So the tests here are mostly about bounding the damage:

* chapters **within** an arc stay sequential, because that is where
  continuity matters most and costs least to keep;
* scene ids stay unique, because every downstream asset is keyed on them;
* the merged record loses nothing a sequential run would have kept;
* and a run that dies partway can be resumed without re-buying prose.
"""

from __future__ import annotations

import pytest
from tests.test_runner import (
    AUDIT_OK,
    LEDGER_OK,
    ScriptedProvider,
    chapter_plans,
    full_provider,
    make_plan,
    outline_payload,
    prose,
)

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import BudgetExceededError, ProviderServerError
from mnp_core.infra.retry import RetryConfig
from mnp_story.gates import GateConfig
from mnp_story.ledger import Ledger
from mnp_story.models import ThreadState
from mnp_story.originality import ProtectedNames
from mnp_story.runner import RunBudget, StoryRunner, _merge_ledgers
from mnp_story.state import StoryState

NO_WAIT = RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0)


def _prose_naming(name: str) -> dict:
    payload = prose()
    for scene in payload["scenes"]:
        scene["characters_present"] = [name]
    return payload


class LockedProvider(ScriptedProvider):
    """Thread-safe enough to be called from several arcs at once."""

    def __init__(self, **by_stage) -> None:
        super().__init__(**by_stage)
        import threading

        self._lock = threading.Lock()

    def complete_json(self, **kw):
        with self._lock:
            return super().complete_json(**kw)


def next_answer(route: list):
    """A route's next payload: each in turn, the last one for good."""
    return route.pop(0) if len(route) > 1 else route[0]


def answer_with(provider: ScriptedProvider, stage: str, payload, **kw):
    """Answer one call with `payload`, leaving every queue as it was.

    A stub routed by chapter used to answer by replacing the stage's shared
    queue, so whichever chapter was not routed next read what the last routed
    one left there: with arcs in parallel, ch_01's extraction got ch_02's
    payload whenever ch_02's call happened to run first. The caller holds the
    provider's lock, so nothing sees the queue swapped for this one call.
    """
    absent = object()
    saved = provider.queues.get(stage, absent)
    provider.queues[stage] = [payload]
    try:
        return ScriptedProvider.complete_json(provider, **kw)
    finally:
        if saved is absent:
            del provider.queues[stage]
        else:
            provider.queues[stage] = saved


def provider(arcs: int = 4):
    return LockedProvider(
        bible=[__import__("tests.test_bible", fromlist=["bible_payload"]).bible_payload()],
        originality=[__import__("tests.test_bible", fromlist=["AUDIT_CLEAN"]).AUDIT_CLEAN],
        outline=[outline_payload(arcs=arcs)],
        chapter_outline=[chapter_plans()],
        prose=[prose()],
        ledger=[LEDGER_OK],
        audit=[AUDIT_OK],
    )


def run(workers: int, *, arcs: int = 4, prov=None, **kw):
    prov = prov or provider(arcs)
    result = StoryRunner(
        provider=prov,
        plan=make_plan(arcs),
        costs=kw.pop("costs", CostTracker()),
        retry=NO_WAIT,
        budget=RunBudget(max_gate_rounds=0),
        gate_config=GateConfig(),
        protected=ProtectedNames(entries=("Emberfall Saga",)),
        arcs_range=(arcs, arcs),
        chapter_workers=workers,
        **kw,
    ).run("premise")
    return prov, result


class TestItStillProducesAStory:
    def test_every_chapter_is_written(self) -> None:
        _, serial = run(1)
        _, parallel = run(3)
        assert len(parallel.chapters) == len(serial.chapters)

    def test_chapters_come_back_in_outline_order(self) -> None:
        """Written in whatever order finishes first, read in planned order."""
        _, result = run(3)
        ids = [c.chapter_id for c in result.chapters]
        assert ids == sorted(ids)

    def test_the_same_passes_are_paid_for(self) -> None:
        serial, _ = run(1)
        parallel, _ = run(3)
        for stage in ("prose", "ledger", "chapter_outline"):
            assert parallel.count(stage) == serial.count(stage)


class TestSceneIdsSurvive:
    """Ids are identities; a collision corrupts every downstream asset."""

    def test_they_are_unique_across_arcs(self) -> None:
        _, result = run(3)
        ids = [s.scene_id for c in result.chapters for s in c.scenes]
        assert len(set(ids)) == len(ids)

    def test_they_ascend_through_the_story(self) -> None:
        _, result = run(3)
        ids = [int(s.scene_id) for c in result.chapters for s in c.scenes]
        assert ids == sorted(ids)

    def test_gaps_between_arcs_are_allowed(self) -> None:
        """The contract checks uniqueness, deliberately not contiguity.

        Each arc gets a block wide enough that it cannot run into the next,
        which is what makes concurrent allocation safe without a lock.
        """
        _, result = run(3)
        ids = [int(s.scene_id) for c in result.chapters for s in c.scenes]
        assert ids[-1] >= len(ids), "blocks leave room, so ids outrun the count"


class TestWithinAnArcNothingChanges:
    """The continuity that is deliberately kept.

    Needs arcs holding more than one chapter — with one chapter each there
    is no "later chapter in the same arc" for the record to reach.
    """

    def _run(self):
        from tests.test_bible import AUDIT_CLEAN, bible_payload

        from mnp_story.duration import plan_duration

        prov = LockedProvider(
            bible=[bible_payload()],
            originality=[AUDIT_CLEAN],
            outline=[outline_payload(arcs=2, chapters_per_arc=2)],
            chapter_outline=[chapter_plans(n=2)],
            prose=[prose()],
            ledger=[LEDGER_OK],
            audit=[AUDIT_OK],
        )
        StoryRunner(
            provider=prov,
            plan=plan_duration(4 * 600, chapter_target_s=600),
            costs=CostTracker(),
            retry=NO_WAIT,
            budget=RunBudget(max_gate_rounds=0),
            gate_config=GateConfig(),
            protected=ProtectedNames(entries=("Emberfall Saga",)),
            arcs_range=(2, 2),
            chapter_workers=2,
        ).run("premise")
        return prov

    def test_a_later_chapter_sees_its_arcs_earlier_one(self) -> None:
        prov = self._run()
        assert any("CONTINUITY SO FAR" in p for p in prov.users("prose"))

    def test_the_first_chapter_of_an_arc_starts_clean(self) -> None:
        """Each arc begins from the blueprint, not from another arc's record."""
        prov = self._run()
        fresh = [p for p in prov.users("prose") if "CONTINUITY SO FAR" not in p]
        assert len(fresh) == 2, "one clean opening per arc"


class TestTheSameRulesApplyInParallel:
    """Every per-chapter rule, stated once in `_compose_chapter`.

    The parallel path was a second copy of the chapter loop and drifted: it
    never warned about an unresolved contradiction, and it told every arc's
    opening chapter that the protagonist "does not cross", because the tier
    before it came from the arc's own empty record rather than the plans.
    """

    def _prov(self, **overrides) -> LockedProvider:
        from tests.test_bible import AUDIT_CLEAN, bible_payload

        base = {
            "bible": [bible_payload()],
            "originality": [AUDIT_CLEAN],
            "outline": [outline_payload(arcs=2)],
            "chapter_outline": [chapter_plans()],
            "prose": [prose()],
            "ledger": [LEDGER_OK],
            "audit": [AUDIT_OK],
        }
        base.update(overrides)
        return LockedProvider(**base)

    def _arc_2_prompt(self, prov) -> str:
        return next(p for p in prov.users("prose") if "ARC arc_2" in p)

    def test_an_arc_opening_crossing_is_announced(self) -> None:
        prov, _ = run(2, arcs=2)
        prompt = self._arc_2_prompt(prov)
        assert "crosses from E to D" in prompt
        assert "does not cross" not in prompt

    def test_a_missed_crossing_is_repaired(self) -> None:
        prov, result = run(2, arcs=2, prov=self._prov(ledger=[{"protagonist_tier": "F"}]))
        assert prov.count("prose") == 3
        assert result.regenerations == 1

    def test_the_owed_threads_reach_the_prose(self) -> None:
        prov, _ = run(2, arcs=2)
        assert "OWED BY THE END OF THIS ARC" in self._arc_2_prompt(prov)

    def test_unresolved_contradictions_stay_out_of_the_record(self) -> None:
        from tests.test_runner import AUDIT_BAD, REJECTED, RESTATED

        finding = {**AUDIT_BAD["contradictions"][0], "claim": REJECTED}
        prov = self._prov(
            audit=[{"contradictions": [finding]}],
            ledger=[
                {
                    "protagonist_tier": "",
                    "established_facts": [RESTATED, "The causeway floods at dusk"],
                }
            ],
        )
        _, result = run(2, arcs=2, prov=prov)
        facts = [f.fact for f in result.ledger.established_facts]
        assert not any("could never forgive" in f for f in facts)
        assert "The causeway floods at dusk" in facts
        assert any("unresolved contradiction" in w for w in result.warnings), (
            "the warning the sequential path always gave"
        )


class TestMergingTheRecords:
    def _ledger(self, **kw) -> Ledger:
        return Ledger(**kw)

    def test_facts_from_every_arc_survive(self) -> None:
        from mnp_story.ledger import Fact

        merged = _merge_ledgers(
            [
                self._ledger(established_facts=[Fact(fact="a", chapter="ch_01")]),
                self._ledger(established_facts=[Fact(fact="b", chapter="ch_02")]),
            ]
        )
        assert [f.fact for f in merged.established_facts] == ["a", "b"]

    def test_a_thread_closed_anywhere_stays_closed(self) -> None:
        """A question answered on the page is answered, whichever arc did it."""
        merged = _merge_ledgers(
            [
                self._ledger(
                    threads={
                        "t": ThreadState(
                            label="t", status="closed", resolved_by_scene_id="0004"
                        )
                    }
                ),
                self._ledger(threads={"t": ThreadState(label="t", status="open")}),
            ]
        )
        assert merged.threads["t"].status == "closed"

    def test_later_arcs_win_on_character_state(self) -> None:
        """What the sequential path would have produced."""
        from mnp_story.ledger import CharacterState

        merged = _merge_ledgers(
            [
                self._ledger(
                    character_states={"A": CharacterState(name="A", location="north")}
                ),
                self._ledger(
                    character_states={"A": CharacterState(name="A", location="south")}
                ),
            ]
        )
        assert merged.character_states["A"].location == "south"

    def test_a_later_arc_adds_to_a_characters_record(self) -> None:
        """Arc 2 never saw arc 1's injuries; its silence is not a healing.
        Replaced, the merged record kept only the last arc's."""
        from mnp_story.ledger import CharacterState

        merged = _merge_ledgers(
            [
                self._ledger(character_states={"A": CharacterState(name="A", injuries=["x"])}),
                self._ledger(character_states={"A": CharacterState(name="A", injuries=["y"])}),
            ]
        )
        assert merged.character_states["A"].injuries == ["x", "y"]

    def test_deaths_accumulate(self) -> None:
        merged = _merge_ledgers(
            [
                self._ledger(deaths={"A": "ch_01"}),
                self._ledger(deaths={"B": "ch_04"}),
            ]
        )
        assert merged.deaths == {"A": "ch_01", "B": "ch_04"}

    def test_phrase_counts_add_up(self) -> None:
        """They drive the ban list; losing half of them weakens it."""
        merged = _merge_ledgers(
            [
                self._ledger(phrase_usage={"the old road": 2}),
                self._ledger(phrase_usage={"the old road": 3}),
            ]
        )
        assert merged.phrase_usage["the old road"] == 5

    def test_merging_nothing_is_an_empty_record(self) -> None:
        assert _merge_ledgers([]).through_chapter == ""


class TestTheWholeRecordReachesAnArcsLastChapter:
    """The fact window was `render`'s, so both paths had it; both lose it."""

    def test_an_arcs_first_fact_reaches_its_sixth_chapter(self) -> None:
        import re

        from tests.test_bible import AUDIT_CLEAN, bible_payload

        from mnp_story.duration import plan_duration

        class ChapterFacts(LockedProvider):
            """Eight facts a chapter, each naming the chapter that set it."""

            def complete_json(self, **kw):
                with self._lock:
                    if self._classify(kw["system"], kw["schema"]) == "ledger":
                        cid = re.search(r"CHAPTER (ch_\d+):", kw["user"]).group(1)
                        payload = {
                            "protagonist_tier": "",
                            "established_facts": [f"{cid} rule {i} holds" for i in range(8)],
                        }
                        return answer_with(self, "ledger", payload, **kw)
                    return ScriptedProvider.complete_json(self, **kw)

        prov = ChapterFacts(
            bible=[bible_payload()],
            originality=[AUDIT_CLEAN],
            outline=[outline_payload(arcs=2, chapters_per_arc=6)],
            chapter_outline=[chapter_plans(n=6)],
            prose=[prose()],
            ledger=[LEDGER_OK],
            audit=[AUDIT_OK],
        )
        StoryRunner(
            provider=prov,
            plan=plan_duration(12 * 600, chapter_target_s=600),
            costs=CostTracker(),
            retry=NO_WAIT,
            budget=RunBudget(max_gate_rounds=0),
            gate_config=GateConfig(),
            protected=ProtectedNames(entries=("Emberfall Saga",)),
            arcs_range=(2, 2),
            chapter_workers=2,
        ).run("premise")

        def prompt(stage: str, cid: str) -> str:
            return next(p for p in prov.users(stage) if f"CHAPTER {cid}:" in p)

        # 33 facts by the sixth chapter; the old window held 25.
        for first, last in (("ch_01", "ch_06"), ("ch_07", "ch_12")):
            assert f"{first} rule 0 holds" in prompt("prose", last)
            assert f"{first} rule 0 holds" in prompt("audit", last)


class FailingProvider(LockedProvider):
    """Writes `stop_after` chapters, then behaves like a provider outage.

    Stands in for what actually happened: a run four arcs deep hit a string
    of `api_error` responses and died, and the mode most likely to be used
    for a long story was the one that kept nothing.
    """

    def __init__(self, *, stop_after: int, **by_stage) -> None:
        super().__init__(**by_stage)
        self.stop_after = stop_after

    def complete_json(self, **kw):
        result = super().complete_json(**kw)
        # Only prose fails, so the arcs that got their chapter written can
        # still finish extracting and saving it — which is the situation
        # worth testing. Failing every stage would just crash the run
        # before anything reached the state file.
        if self.calls[-1][0] == "prose" and self.count("prose") > self.stop_after:
            raise ProviderServerError("provider fell over")
        return result


class TestResumingAfterAnOutage:
    """Per-chapter checkpointing. Arcs finish out of order, so each saves
    itself as it lands rather than waiting for the run to complete."""

    def _state(self, tmp_path):
        return tmp_path / ".work" / "story_state.json"

    def _crash(self, tmp_path, *, stop_after: int = 1, arcs: int = 2):
        from tests.test_bible import AUDIT_CLEAN, bible_payload

        prov = FailingProvider(
            stop_after=stop_after,
            bible=[bible_payload()],
            originality=[AUDIT_CLEAN],
            outline=[outline_payload(arcs=arcs)],
            chapter_outline=[chapter_plans()],
            prose=[prose()],
            ledger=[LEDGER_OK],
            audit=[AUDIT_OK],
        )
        with pytest.raises(ProviderServerError):
            run(2, arcs=arcs, prov=prov, state_path=self._state(tmp_path), resume=False)
        return prov

    def test_a_crash_leaves_the_finished_chapters_behind(self, tmp_path) -> None:
        self._crash(tmp_path)
        state = StoryState.model_validate_json(
            self._state(tmp_path).read_text(encoding="utf-8")
        )
        assert state.chapters, "an arc that landed before the outage was kept"
        assert state.arc_ledgers, "and so was the record it produced"

    def test_resume_does_not_rebuy_written_prose(self, tmp_path) -> None:
        self._crash(tmp_path)
        before = len(
            StoryState.model_validate_json(
                self._state(tmp_path).read_text(encoding="utf-8")
            ).chapters
        )
        prov, result = run(2, arcs=2, state_path=self._state(tmp_path), resume=True)
        assert prov.count("prose") == 2 - before
        assert len(result.chapters) == 2

    def test_the_resumed_story_is_whole(self, tmp_path) -> None:
        """Every planned chapter present, once, in outline order."""
        self._crash(tmp_path)
        _, result = run(2, arcs=2, state_path=self._state(tmp_path), resume=True)
        ids = [c.chapter_id for c in result.chapters]
        assert ids == sorted(set(ids)) == ids

    def test_scene_ids_are_not_reissued(self, tmp_path) -> None:
        """The second attempt must not spend ids the first one already did.

        A resumed arc continues its own block; a collision here would point
        two chapters' images and audio at the same files.
        """
        self._crash(tmp_path)
        _, result = run(2, arcs=2, state_path=self._state(tmp_path), resume=True)
        ids = [s.scene_id for c in result.chapters for s in c.scenes]
        assert len(set(ids)) == len(ids)

    def test_saving_twice_does_not_duplicate_a_chapter(self, tmp_path) -> None:
        """Each chapter re-saves its whole arc, so the write has to replace."""
        self._multi_chapter_run(tmp_path)
        state = StoryState.model_validate_json(
            self._state(tmp_path).read_text(encoding="utf-8")
        )
        ids = [c.chapter_id for c in state.chapters]
        assert len(set(ids)) == len(ids)

    def test_saving_twice_does_not_duplicate_a_warning(self, tmp_path) -> None:
        """Same replace, and it has to key on the chapter id.

        Warnings are prefixed with the chapter that produced them, not the
        arc, so a filter written against the arc id matches nothing and the
        report grows a fresh copy of every warning per chapter written.
        """
        self._multi_chapter_run(tmp_path)
        state = StoryState.model_validate_json(
            self._state(tmp_path).read_text(encoding="utf-8")
        )
        assert len(set(state.chapter_warnings)) == len(state.chapter_warnings)

    def _multi_chapter_run(self, tmp_path):
        """Two chapters per arc, so an arc saves more than once."""
        from tests.test_bible import AUDIT_CLEAN, bible_payload

        from mnp_story.duration import plan_duration

        prov = LockedProvider(
            bible=[bible_payload()],
            originality=[AUDIT_CLEAN],
            outline=[outline_payload(arcs=2, chapters_per_arc=2)],
            chapter_outline=[chapter_plans(n=2)],
            # An unknown name in every scene, so each chapter emits a warning
            # whose text is identical across chapters but for the prefix.
            prose=[_prose_naming("Nobody At All")],
            ledger=[LEDGER_OK],
            audit=[AUDIT_OK],
        )
        return StoryRunner(
            provider=prov,
            plan=plan_duration(4 * 600, chapter_target_s=600),
            costs=CostTracker(),
            retry=NO_WAIT,
            budget=RunBudget(max_gate_rounds=0),
            gate_config=GateConfig(),
            protected=ProtectedNames(entries=("Emberfall Saga",)),
            arcs_range=(2, 2),
            chapter_workers=2,
            state_path=self._state(tmp_path),
        ).run("premise")


class TestSwitchingModesOnAResume:
    """The two modes keep different records, and neither continues the other.

    Part one written sequentially and the rest sped up with
    `--chapter-workers 2 --resume` found no per-arc record, treated every
    arc as unwritten, and dropped part one's paid chapters from the
    checkpoint: `['ch_01', 'ch_02']` became `['ch_03', 'ch_04']`.
    """

    def _sequential_part_one(self, tmp_path):
        from tests.test_parts import run as run_parts

        path = tmp_path / ".work" / "story_state.json"
        run_parts(through_part=1, state_path=path)
        return path

    def test_a_sequential_checkpoint_is_not_resumed_in_parallel(self, tmp_path) -> None:
        from tests.test_parts import run as run_parts

        from mnp_story.state import ResumeRefused

        path = self._sequential_part_one(tmp_path)
        before = path.read_text(encoding="utf-8")
        with pytest.raises(ResumeRefused, match="--chapter-workers 1"):
            run_parts(state_path=path, resume=True, chapter_workers=2)
        assert path.read_text(encoding="utf-8") == before, "nothing was dropped"

    def test_a_parallel_checkpoint_is_not_resumed_sequentially(self, tmp_path) -> None:
        """Its story-wide record is only merged at the end, so a sequential
        resume after a crash started from nothing."""
        from mnp_story.state import ResumeRefused

        TestResumingAfterAnOutage()._crash(tmp_path)
        path = tmp_path / ".work" / "story_state.json"
        with pytest.raises(ResumeRefused, match="--chapter-workers it was started with"):
            run(1, arcs=2, state_path=path, resume=True)

    def test_the_same_mode_still_resumes(self, tmp_path) -> None:
        from tests.test_parts import run as run_parts

        path = self._sequential_part_one(tmp_path)
        result = run_parts(state_path=path, resume=True, chapter_workers=1)
        assert [c.chapter_id for c in result.chapters] == ["ch_01", "ch_02", "ch_03", "ch_04"]


class TestTheSpendControlsStillApply:
    """Both of these were honoured sequentially and ignored in parallel,
    which put them backwards: the fast path is the expensive one."""

    def test_through_part_does_not_buy_the_whole_story(self) -> None:
        from tests.test_bible import AUDIT_CLEAN, bible_payload
        from tests.test_parts import spread_deadlines

        from mnp_story.duration import plan_duration

        prov = LockedProvider(
            bible=[bible_payload()],
            originality=[AUDIT_CLEAN],
            outline=[spread_deadlines(outline_payload(arcs=4), parts=2)],
            chapter_outline=[chapter_plans()],
            prose=[prose()],
            ledger=[LEDGER_OK],
            audit=[AUDIT_OK],
        )
        result = StoryRunner(
            provider=prov,
            plan=plan_duration(2 * 600, chapter_target_s=600, parts=2),
            costs=CostTracker(),
            retry=NO_WAIT,
            budget=RunBudget(max_gate_rounds=0),
            gate_config=GateConfig(),
            protected=ProtectedNames(entries=("Emberfall Saga",)),
            arcs_range=(4, 4),
            chapter_workers=2,
            through_part=1,
        ).run("premise")
        assert prov.count("prose") == 2, "part one only"
        assert [p.number for p in result.pending_parts] == [2]

    def test_a_ceiling_stops_the_run(self) -> None:
        costs = CostTracker(max_usd=0.005)
        with pytest.raises(BudgetExceededError):
            run(2, arcs=2, costs=costs)

    def test_a_ceiling_keeps_what_was_paid_for(self, tmp_path) -> None:
        """The stop must not discard the chapter that crossed the line.

        Planning bills five stub calls, $0.05, so a $0.06 ceiling is crossed
        by the chapters in flight rather than before any is started.
        """
        state = tmp_path / ".work" / "story_state.json"
        with pytest.raises(BudgetExceededError):
            run(2, arcs=2, costs=CostTracker(max_usd=0.06), state_path=state)
        saved = StoryState.model_validate_json(state.read_text(encoding="utf-8"))
        assert saved.chapters

    def test_an_arc_started_after_the_ceiling_buys_nothing(self) -> None:
        """Every arc is queued up front. One that started after the ceiling
        tripped bought a whole chapter before its first check: two workers
        and eight arcs bought seven chapters against a ceiling of one."""
        prov = provider(arcs=4)
        with pytest.raises(BudgetExceededError):
            run(2, arcs=4, prov=prov, costs=CostTracker(max_usd=0.005))
        assert prov.count("prose") == 0, "planning alone passed the ceiling"


class TestTheRunningTotalIsAccurate:
    def test_concurrent_calls_do_not_lose_spend(self) -> None:
        """`total += cost` is a read-modify-write the GIL does not protect.

        Under-counting is not a reporting nit — `--max-cost` is enforced
        against this number, so a lost update spends past a limit the
        operator set.
        """
        import threading

        from mnp_core.models.results import Usage

        costs = CostTracker()
        usage = Usage(input_tokens=1, output_tokens=1, cost_usd=0.01, model="m")

        def spend() -> None:
            for _ in range(500):
                costs.add(usage, stage="prose")

        threads = [threading.Thread(target=spend) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert costs.calls == 4000
        assert costs.total_usd == pytest.approx(40.0)


class TestItRefusesWhatItCannotDo:
    def test_zero_or_negative_workers_mean_sequential(self) -> None:
        """A nonsense value must not disable generation."""
        _, result = run(0, arcs=2)
        assert result.chapters


class TestTheDefaultIsSafe:
    def test_one_worker_is_the_default(self) -> None:
        runner = StoryRunner(
            provider=full_provider(),
            plan=make_plan(2),
            protected=ProtectedNames(entries=("x",)),
        )
        assert runner.chapter_workers == 1

    def test_one_worker_takes_the_sequential_path(self) -> None:
        """Which is resumable, and keeps full cross-arc continuity."""
        state_free, _ = run(1, arcs=2)
        assert state_free.count("prose") > 0
