"""Stage 1 orchestration and bundle writing.

The runner owns the three things that only exist once the passes are wired
together: the sequential ledger handoff, scene-id continuity across chapters,
and the shared regeneration budget. All three are only observable end to end,
so this is where they get tested.

Every provider is stubbed. The whole file runs offline in well under a second.
"""

from __future__ import annotations

import json

import pytest
from tests.test_bible import AUDIT_CLEAN, bible_payload

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.retry import RetryConfig
from mnp_core.models.bundle import load_bundle
from mnp_core.models.results import LLMResult, Usage
from mnp_core.models.script import Script
from mnp_story.bundle import build_script, render_transcript, write_bundle
from mnp_story.duration import plan_duration
from mnp_story.originality import ProtectedNames
from mnp_story.runner import RunBudget, StoryRunner

NO_WAIT = RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0)
PROTECTED = ProtectedNames(entries=("Emberfall Saga",))
TIERS = ["F", "E", "D", "C", "B", "A", "S", "Sovereign"]


def outline_payload(arcs: int = 2, chapters_per_arc: int = 1) -> dict:
    # One more step than the largest arc count any test uses.
    steps = ["F", "E", "D", "C", "B", "A", "S", "Sovereign"]
    return {
        "arcs": [
            {
                "title": f"Arc {i + 1}",
                "goal": "Survive the thing that kills the party",
                "antagonist": "The statues",
                "escalation": "A routine clear becomes a trap",
                "climax": "He accepts the contract",
                "payoff": "He walks out re-ranked",
                "tier_start": steps[i],
                "tier_end": steps[i + 1],
                "stakes_start": 2 + i,
                "stakes_end": 4 + i,
                "chapter_count": chapters_per_arc,
            }
            for i in range(arcs)
        ],
        "thread_registry": [
            {
                "label": "what it wants",
                "question": "What does the system actually want?",
                "importance": "major",
                "opened_in_arc": 1,
                "must_close_by_arc": arcs,
            }
        ],
    }


def chapter_plans(n: int = 1, tier: str = "F") -> dict:
    return {
        "chapters": [
            {
                "title": f"Chapter {i}",
                "summary": "Something changes and it costs him.",
                "beats": ["the gate seals", "he is left behind", "he accepts"],
                "cliffhanger": "Someone says his name",
                "characters_present": ["Noh Kiyan"],
                "tier_at_chapter": tier,
            }
            for i in range(n)
        ]
    }


#: The contract requires at least 20 scenes in a script, so a test story
#: needs enough per chapter to clear that floor with two chapters.
SCENES_PER_CHAPTER = 10


def prose(n: int = SCENES_PER_CHAPTER, marker: str = "") -> dict:
    return {
        "scenes": [
            {
                "narration": (
                    f"{marker}The runner crossed the {i} threshold and counted "
                    "what it had already cost."
                ),
                "image_prompt": "a lone figure at a sealing gate, rain, low angle",
                "characters_present": ["Noh Kiyan"],
                "beat_index": min(i, 2),
                "emphasis": "hook" if i == 0 else "build",
            }
            for i in range(n)
        ]
    }


#: Blank tier means "as planned", so a clean run's record climbs where its
#: plan does. A fixed "F" would read as a planned crossing the prose missed,
#: and the runner now rewrites that chapter.
LEDGER_OK = {"protagonist_tier": "", "established_facts": ["Gates reopen larger"]}
#: A fact only chapter one establishes, and the ~8 a chapter a measured run
#: extracted after it — enough to push it out of any 25-fact window.
FIRST_FACT = "Snuffed streets on the eastern quay stay dark for good"
EIGHT_FACTS = {
    "protagonist_tier": "",
    "established_facts": [f"Later rule {i} holds from here on" for i in range(8)],
}
AUDIT_OK = {"contradictions": [], "continuity_warnings": []}
AUDIT_BAD = {
    "contradictions": [
        {
            "severity": "major",
            "scene_id": "0002",
            "claim": "A dead character speaks",
            "conflicts_with": "They died last chapter",
            "suggested_fix": "Use someone alive",
        }
    ]
}
#: A claim the audit rejects, and an extracted fact that restates it.
REJECTED = "doing the one thing the harbour guild could never forgive in four hundred years"
RESTATED = (
    "Claiming a rival is the one thing the harbour guild could never forgive "
    "in four hundred years"
)


#: What a pass answers when a test queued nothing for it: the reconciliation
#: audit of parallel arcs (PRD 6.9) finds nothing unless a test says so, so
#: every parallel test not about it runs as it did before it existed.
DEFAULT_PAYLOADS = {"reconcile": {"contradictions": [], "continuity_warnings": []}}


class ScriptedProvider:
    """Answers by pass name, so a test states intent rather than call order.

    A queued payload may be a callable, given the prompt, for an answer that
    depends on what was asked — a compaction must cite the lines it merges.
    """

    name = "scripted"

    def __init__(self, **by_stage) -> None:
        self.queues = {k: list(v) for k, v in by_stage.items()}
        self.calls: list[tuple[str, dict]] = []

    def complete_json(self, *, system, user, schema, model, **kw) -> LLMResult:
        stage = self._classify(system, schema)
        queue = self.queues.get(stage)
        if not queue and stage in DEFAULT_PAYLOADS:
            queue = [DEFAULT_PAYLOADS[stage]]
        if not queue:
            raise AssertionError(f"no queued payload for stage {stage!r}")
        payload = queue.pop(0) if len(queue) > 1 else queue[0]
        if callable(payload):
            payload = payload(user)
        self.calls.append((stage, {"user": user, "model": model}))
        return LLMResult(
            data=payload,
            usage=Usage(input_tokens=10, output_tokens=20, cost_usd=0.01, model=model),
        )

    @staticmethod
    def _classify(system: str, schema: dict) -> str:
        props = set(schema.get("properties", {}))
        if "overlap_type" in props:
            return "originality"
        if "contradictions" in props:
            items = schema["properties"]["contradictions"].get("items", {})
            # The reconciliation audit names the chapter; a chapter's does not.
            return "reconcile" if "chapter_id" in items.get("properties", {}) else "audit"
        if "facts" in props and "lists" in props:
            return "compaction"
        if "protagonist_tier" in props and "threads" in props:
            return "ledger"
        if "arcs" in props:
            return "outline"
        if "chapters" in props:
            return "chapter_outline"
        if "scenes" in props:
            return "prose"
        return "bible"

    def count(self, stage: str) -> int:
        return sum(1 for s, _ in self.calls if s == stage)

    def users(self, stage: str) -> list[str]:
        return [c["user"] for s, c in self.calls if s == stage]


def make_plan(arcs: int = 2):
    """A plan whose chapter count matches the arcs a test declares.

    The outline validator rejects a chapter total far off the plan, so the
    two must agree or every test fails on arithmetic rather than on what it
    is actually checking.
    """
    return plan_duration(arcs * 600, chapter_target_s=600)


def runner(provider, *, arcs: int = 2, budget: RunBudget | None = None, **kw):
    return StoryRunner(
        provider=provider,
        plan=make_plan(arcs),
        costs=kw.pop("costs", CostTracker()),
        retry=NO_WAIT,
        # Gate-driven rewrites are off unless a test asks for them: the stub
        # prose is deliberately uniform, so the pacing gate would fire every
        # time and consume the budget these tests are measuring.
        budget=budget or RunBudget(max_gate_rounds=0),
        protected=PROTECTED,
        **kw,
    )


def full_provider(**overrides):
    base = dict(
        bible=[bible_payload()],
        originality=[AUDIT_CLEAN],
        outline=[outline_payload()],
        chapter_outline=[chapter_plans()],
        prose=[prose()],
        ledger=[LEDGER_OK],
        audit=[AUDIT_OK],
    )
    base.update(overrides)
    return ScriptedProvider(**base)


class TestSequencing:
    def test_runs_every_pass_in_order(self) -> None:
        provider = full_provider()
        result = runner(provider).run("a low-rank hunter gains a multiplier")

        stages = [s for s, _ in provider.calls]
        assert stages[0] == "bible"
        assert stages[1] == "originality"
        assert stages[2] == "outline"
        assert "chapter_outline" in stages
        assert result.chapters

    def test_one_chapter_outline_call_per_arc(self) -> None:
        provider = full_provider(outline=[outline_payload(arcs=3)])
        runner(provider, arcs=3).run("premise")
        assert provider.count("chapter_outline") == 3

    def test_scene_ids_continue_across_chapters(self) -> None:
        """Ids are identities; later assets are keyed on them (PRD 5.3)."""
        provider = full_provider(outline=[outline_payload(arcs=2)])
        result = runner(provider).run("premise")

        ids = [s.scene_id for c in result.chapters for s in c.scenes]
        assert ids == sorted(ids)
        assert len(ids) == len(set(ids))
        assert ids[0] == "0001"

    def test_chapter_ids_are_sequential_across_arcs(self) -> None:
        provider = full_provider(outline=[outline_payload(arcs=3)])
        result = runner(provider, arcs=3).run("premise")
        assert [c.chapter_id for c in result.chapters] == ["ch_01", "ch_02", "ch_03"]


class TestLedgerHandoff:
    def test_later_chapters_receive_the_record(self) -> None:
        """The mechanism that stops drift across a long story."""
        provider = full_provider(outline=[outline_payload(arcs=2)])
        runner(provider).run("premise")

        prompts = provider.users("prose")
        assert "CONTINUITY SO FAR" not in prompts[0], "nothing established yet"
        assert "CONTINUITY SO FAR" in prompts[1]
        assert "Gates reopen larger" in prompts[1]

    def test_a_chapter_one_fact_reaches_chapter_ten(self) -> None:
        """Prose and audit both. The prompt used to carry the newest 25 facts,
        and a measured run's chapter nine undid what chapter three had set."""
        first = {"protagonist_tier": "", "established_facts": [FIRST_FACT]}
        provider = full_provider(
            outline=[outline_payload(arcs=2, chapters_per_arc=5)],
            chapter_outline=[chapter_plans(5)],
            ledger=[first, EIGHT_FACTS],
        )
        runner(provider, arcs=10, arcs_range=(2, 2)).run("premise")
        prose_prompts, audits = provider.users("prose"), provider.users("audit")
        assert len(prose_prompts) == len(audits) == 10
        assert FIRST_FACT in prose_prompts[9]
        assert FIRST_FACT in audits[9]

    def test_later_chapters_receive_the_previous_tail(self) -> None:
        provider = full_provider(outline=[outline_payload(arcs=2)])
        runner(provider).run("premise")
        assert "PREVIOUS CHAPTER ENDED" in provider.users("prose")[1]

    def test_every_chapter_is_audited_including_the_first(self) -> None:
        """Chapter one was skipped on the grounds that it can contradict nothing.

        It can: the audit checks the world rules as well as the record, and
        chapter one is where the world gets established, so a rule broken
        there propagates into every chapter written against it. It was also
        the one chapter the check never saw.
        """
        provider = full_provider(outline=[outline_payload(arcs=2)])
        runner(provider).run("premise")
        assert provider.count("audit") == 2

    def test_the_first_chapter_is_audited_against_the_rules_not_a_record(
        self,
    ) -> None:
        provider = full_provider(outline=[outline_payload(arcs=2)])
        runner(provider).run("premise")
        first = provider.users("audit")[0]
        assert "WORLD RULES" in first
        assert "opening chapter" in first, "says plainly there is no record yet"

    def test_overused_phrases_are_fed_forward(self) -> None:
        repeated = prose(marker="")
        provider = full_provider(outline=[outline_payload(arcs=2)], prose=[repeated, repeated])
        runner(provider).run("premise")
        assert "ALREADY OVERUSED" in provider.users("prose")[1]

    def test_a_thread_due_this_arc_reaches_the_prose(self) -> None:
        """The registry's one question is due by arc_2. The prose used to see
        it only as an undated item under "still unanswered"."""
        provider = full_provider(outline=[outline_payload(arcs=2)])
        runner(provider).run("premise")
        first, second = provider.users("prose")
        assert "OWED BY THE END OF THIS ARC" not in first
        assert "OWED BY THE END OF THIS ARC" in second
        assert "arc's last chapter" in second

    def test_only_the_arcs_last_chapter_is_told_to_answer_now(self) -> None:
        """Counted from the plans, per chapter. Every runner test used one-chapter
        arcs, so "chapters left" was always 1 and never checked."""
        provider = full_provider(
            outline=[outline_payload(arcs=2, chapters_per_arc=2)],
            chapter_outline=[chapter_plans(2)],
        )
        runner(provider, arcs=4, arcs_range=(2, 2)).run("premise")
        prompts = provider.users("prose")
        assert len(prompts) == 4
        assert not any("OWED BY THE END OF THIS ARC" in p for p in prompts[:2])
        assert "2 chapters left in this arc" in prompts[2]
        assert "This is the arc's last chapter" not in prompts[2]
        assert "This is the arc's last chapter" in prompts[3]

    def test_a_thread_already_closed_is_not_owed(self) -> None:
        closes = {
            "protagonist_tier": "",
            "threads": [
                {"label": "what it wants", "status": "closed", "resolved_by_scene_id": "0002"}
            ],
        }
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[closes, {"protagonist_tier": ""}],
        )
        runner(provider).run("premise")
        assert "OWED BY THE END OF THIS ARC" not in provider.users("prose")[1]


class TestAuditDrivenRegeneration:
    def test_a_contradiction_triggers_one_rewrite(self) -> None:
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            audit=[AUDIT_BAD, AUDIT_OK],
        )
        result = runner(provider).run("premise")

        assert result.regenerations >= 1
        retry_prompt = next(
            p for p in provider.users("prose") if "CONTRADICTED THE RECORD" in p
        )
        assert "A dead character speaks" in retry_prompt

    def test_an_unfixable_contradiction_is_recorded_not_fatal(self) -> None:
        """One flagged scene beats stalling hours of completed work."""
        provider = full_provider(outline=[outline_payload(arcs=2)], audit=[AUDIT_BAD])
        result = runner(provider).run("premise")

        assert result.chapters, "the run completes"
        assert any("unresolved contradiction" in w for w in result.warnings)

    def test_the_budget_is_shared_and_bounded(self) -> None:
        provider = full_provider(
            outline=[outline_payload(arcs=4, chapters_per_arc=1)],
            audit=[AUDIT_BAD],
        )
        budget = RunBudget(max_total_regenerations=2, max_gate_rounds=1)
        result = runner(provider, arcs=4, budget=budget).run("premise")

        assert result.regenerations <= 2, "the ceiling holds across chapters"

    def test_a_clean_audit_costs_no_rewrite(self) -> None:
        provider = full_provider(outline=[outline_payload(arcs=2)])
        assert runner(provider).run("premise").regenerations == 0

    def test_an_unresolved_contradiction_does_not_become_a_fact(self) -> None:
        """A measured run recorded the claim the audit had rejected, then
        audited the next two chapters against it and paid to rewrite prose
        that was right."""
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            audit=[{"contradictions": [{**AUDIT_BAD["contradictions"][0], "claim": REJECTED}]}],
            ledger=[
                {
                    "protagonist_tier": "",
                    "established_facts": [RESTATED, "The causeway floods at dusk"],
                }
            ],
        )
        result = runner(provider).run("premise")
        facts = [f.fact for f in result.ledger.established_facts]
        assert not any("could never forgive" in f for f in facts)
        assert "The causeway floods at dusk" in facts
        assert REJECTED in provider.users("ledger")[0], "extraction was told"
        # ch_01 is audited twice (a rewrite, still unresolved); ch_02's first
        # audit reads the record ch_01 left, which must not hold the claim.
        assert "could never forgive" not in provider.users("audit")[2]


class TestTierCrossing:
    """A planned crossing the prose missed is repaired where it is written.

    The escalation gate finds it only at the end of a part, where there is no
    repair path, so a measured run failed with two such chapters on the page
    and half its regeneration budget unspent. Each one-chapter arc is planned
    at its end tier, E then D, so both chapters cross; these tests have the
    prose miss ch_02's E -> D.
    """

    def test_a_crossing_the_prose_missed_is_rewritten_once(self) -> None:
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            prose=[prose(marker="One "), prose(marker="Two "), prose(marker="Three ")],
            ledger=[
                {"protagonist_tier": ""},
                {"protagonist_tier": "E", "established_facts": ["only the discarded draft"]},
                {"protagonist_tier": "D"},
            ],
        )
        result = runner(provider).run("premise")

        prompts = provider.users("prose")
        assert provider.count("prose") == 3
        assert result.regenerations == 1
        assert "the record still reads E" in prompts[2]
        assert "the record still reads E" not in prompts[1]
        assert "MUST FIX" in prompts[2]
        assert provider.count("audit") == 3, "the rewrite is audited too"
        assert result.ledger.chapter_tiers == {"ch_01": "E", "ch_02": "D"}
        facts = [f.fact for f in result.ledger.established_facts]
        assert "only the discarded draft" not in facts, "rolled back"
        first, second = result.chapters
        assert second.scenes[0].narration.startswith("Three")
        assert int(second.scenes[0].scene_id) == int(first.scenes[-1].scene_id) + 1

    def test_a_crossing_that_still_misses_costs_one_rewrite_and_warns(self) -> None:
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[{"protagonist_tier": ""}, {"protagonist_tier": "E"}],
        )
        result = runner(provider).run("premise")
        assert provider.count("prose") == 3, "one rewrite, not a loop"
        assert result.regenerations == 1
        assert any("ch_02: planned crossing E -> D" in w for w in result.warnings)

    def test_the_opening_arc_crosses_from_its_start_tier(self) -> None:
        """Chapter one's "before" is the first arc's tier_start. It used to
        be blank, so a one-chapter opening arc was told it "does not cross"
        while the gate measured it from F."""
        provider = full_provider(
            outline=[outline_payload(arcs=2)], ledger=[{"protagonist_tier": "F"}]
        )
        result = runner(provider).run("premise")
        assert "crosses from F to E" in provider.users("prose")[0]
        assert any("ch_01: planned crossing F -> E" in w for w in result.warnings)

    def test_an_audit_rewrite_keeps_the_crossing_repair(self) -> None:
        """The crossing rewrite is contradicted, so the audit asks for another.
        Given only the contradictions, that draft missed the crossing again."""
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[
                {"protagonist_tier": ""},
                {"protagonist_tier": "E"},
                {"protagonist_tier": "D"},
            ],
            audit=[AUDIT_OK, AUDIT_OK, AUDIT_BAD, AUDIT_OK],
        )
        result = runner(provider).run("premise")

        prompts = provider.users("prose")
        assert provider.count("prose") == 4, "draft, crossing rewrite, audit rewrite"
        assert result.regenerations == 2
        audit_rewrite = prompts[3]
        assert "the record still reads E" in audit_rewrite
        assert "A dead character speaks" in audit_rewrite
        assert "FAILED REVIEW — MUST FIX" in audit_rewrite

    def test_a_landed_crossing_costs_nothing(self) -> None:
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[{"protagonist_tier": ""}, {"protagonist_tier": "D"}],
        )
        result = runner(provider).run("premise")
        assert result.regenerations == 0
        assert provider.count("prose") == 2

    @pytest.mark.parametrize(
        ("planned", "planned_before", "before", "after", "missed"),
        [
            ("D", "F", "F", "E", False),  # climbed, if not all the way
            ("E", "F", "E", "E", False),  # crossed a chapter early
            ("E", "F", "F", "F", True),
            ("E", "E", "E", "E", False),  # nothing planned here
            ("E", "", "", "", False),  # the story's first chapter
        ],
    )
    def test_only_a_record_that_did_not_move_is_a_miss(
        self, planned, planned_before, before, after, missed
    ) -> None:
        from mnp_story.runner import _missed_crossing

        assert _missed_crossing(planned, planned_before, before, after, TIERS) is missed

    @pytest.mark.parametrize(
        "kw",
        [
            {"gate_policy": "warn"},
            {"budget": RunBudget(max_total_regenerations=0, max_gate_rounds=0)},
        ],
        ids=["warn policy", "empty budget"],
    )
    def test_warn_and_an_empty_budget_skip_the_repair_but_still_warn(self, kw) -> None:
        provider = full_provider(
            outline=[outline_payload(arcs=2)], ledger=[{"protagonist_tier": "F"}]
        )
        result = runner(provider, **kw).run("premise")
        assert provider.count("prose") == 2
        assert any("planned crossing F -> E" in w for w in result.warnings)


class TestGates:
    def test_a_gate_report_is_produced(self) -> None:
        result = runner(full_provider()).run("premise")
        assert result.gates is not None
        assert result.gate_verdict in ("pass", "pass_with_warnings", "fail")

    def test_thread_state_reaches_the_gates(self) -> None:
        """Closure evidence comes from the ledger, not the outline."""
        provider = full_provider(
            ledger=[
                {
                    "protagonist_tier": "F",
                    "threads": [
                        {
                            "label": "what it wants",
                            "status": "closed",
                            "resolved_by_scene_id": "0002",
                        }
                    ],
                }
            ]
        )
        result = runner(provider).run("premise")
        names = {g.name for g in result.gates.results}
        assert "thread_closure" in names

    def test_a_gate_rewrite_is_told_what_failed(self) -> None:
        """A blind rewrite reproduces the defect and bills for it.

        A measured run rewrote one chapter three times for a missing
        cliffhanger. The regeneration carried only a banned-phrase list, never
        the finding, so the model was asked to try again without being told
        what was wrong — and the gate still failed at the end, $1.62 later.
        """
        provider = full_provider(outline=[outline_payload(arcs=2)])
        # Stub prose is uniform, so the pacing and cliffhanger gates fire and
        # drive a real rewrite round.
        runner(
            provider,
            budget=RunBudget(max_total_regenerations=2, max_gate_rounds=1),
        ).run("premise")

        rewrites = [p for p in provider.users("prose") if "MUST FIX" in p]
        assert rewrites, "a gate rewrite carried no findings at all"

    def test_a_gate_rewrite_keeps_the_crossing_note(self) -> None:
        """It was given no previous tier, so a rewrite of the chapter that
        crosses was told the protagonist "does not cross"."""
        provider = full_provider(outline=[outline_payload(arcs=2)])
        runner(
            provider,
            budget=RunBudget(max_total_regenerations=2, max_gate_rounds=1),
        ).run("premise")
        rewrite = next(
            p for p in provider.users("prose") if "FAILED REVIEW" in p and "CHAPTER ch_02" in p
        )
        assert "crosses from E to D" in rewrite

    def test_the_prose_pass_learns_the_tier_from_the_plan(self) -> None:
        """End to end: the plan's tier reaches the chapter prompt."""
        provider = full_provider(outline=[outline_payload(arcs=2)])
        runner(provider).run("p")
        assert any("POWER" in p for p in provider.users("prose"))

    def test_escalation_actually_runs(self) -> None:
        """The gate that was silently skipped in every run.

        `run_gates` evaluates escalation only when given both a tier ladder
        and per-chapter tiers, and the runner passed neither — so the
        structural check that the protagonist never de-levels was absent from
        every report ever produced, while the report looked complete.
        """
        result = runner(full_provider(outline=[outline_payload(arcs=2)])).run("p")
        names = {g.name for g in result.gates.results}
        assert "escalation" in names, "the tier ladder exists to be checked"

    def test_the_story_is_held_to_the_outlines_final_tier(self) -> None:
        """The outline plans arc_2 to end at D; prose that stops at E has
        not delivered it. The check existed and the runner never fed it."""
        provider = full_provider(
            outline=[outline_payload(arcs=2)],
            ledger=[{"protagonist_tier": ""}, {"protagonist_tier": "E"}],
        )
        result = runner(provider).run("p")
        escalation = next(g for g in result.gates.results if g.name == "escalation")
        assert not escalation.passed
        assert any("'D'" in str(f) for f in escalation.findings)

    def test_prose_that_follows_its_plan_passes_escalation(self) -> None:
        """Each arc's last chapter is planned at the arc's end tier. It used to
        be clamped only into range, so plans of F then E recorded exactly as
        written and still failed against arc_2's D, after the prose was paid."""
        provider = full_provider(outline=[outline_payload(arcs=2)])
        result = runner(provider).run("p")
        escalation = next(g for g in result.gates.results if g.name == "escalation")
        assert [p.tier_at_chapter for p in result.plans] == ["E", "D"]
        assert escalation.passed, escalation.findings
        assert provider.count("prose") == 2, "no crossing repair was needed"

    def test_the_tier_series_comes_from_the_ledger(self) -> None:
        """One tier per chapter, recorded as the prose established it."""
        result = runner(full_provider(outline=[outline_payload(arcs=2)])).run("p")
        assert set(result.ledger.chapter_tiers) == {c.chapter_id for c in result.chapters}

    def test_a_misread_tier_does_not_pin_the_whole_series(self) -> None:
        """The failure that made escalation unfalsifiable in a measured run.

        Extraction read chapter one as the fifth rung of seven when the plan
        said the first. The ledger's "never regress" rule then rejected every
        later, correct reading as a regression, so all five chapters recorded
        one pinned tier and the gate failed a story whose plan climbed
        cleanly. A reading that far from the plan is a misread, not a story.
        """
        provider = full_provider(outline=[outline_payload(arcs=2)])
        # Planned tiers are E then D, each arc's end tier. Claiming C for the
        # opening chapter is two rungs early.
        provider.queues["ledger"] = [
            {"protagonist_tier": "C"},
            {"protagonist_tier": "C"},
        ]
        result = runner(provider).run("p")
        series = list(result.ledger.chapter_tiers.values())

        assert series == ["E", "C"], "the plan wins the misread, the prose wins the rest"
        assert len(set(series)) > 1, "a pinned series is what this prevents"


class TestCosts:
    def test_every_pass_is_attributed(self) -> None:
        costs = CostTracker()
        runner(full_provider(outline=[outline_payload(arcs=2)]), costs=costs).run("p")
        for stage in ("bible", "outline", "chapter_outline", "chapter", "ledger"):
            assert costs.by_stage[stage] > 0, f"{stage} was not costed"


class TestBundle:
    def _result(self):
        return runner(full_provider(outline=[outline_payload(arcs=2)])).run("premise")

    def test_build_script_produces_a_valid_contract(self) -> None:
        result = self._result()
        script = build_script(
            result.bible,
            make_plan(2),
            result.chapters,
            bundle_id="test_bundle",
        )
        Script.model_validate(script.model_dump(mode="json", exclude_none=True))
        assert script.style.visual_identity, "production must not need the bible"
        assert script.characters[0].character_id == "noh_kiyan"

    def test_transcript_is_narration_only(self) -> None:
        result = self._result()
        script = build_script(
            result.bible,
            make_plan(2),
            result.chapters,
            bundle_id="tbundle",
        )
        text = render_transcript(script)
        assert script.chapters[0].scenes[0].narration in text
        assert "image_prompt" not in text
        assert script.title in text

    def test_written_bundle_loads_back(self, tmp_path) -> None:
        """The round trip the whole boundary depends on."""
        result = self._result()
        path = tmp_path / "mybundle"
        write_bundle(
            path,
            result,
            make_plan(2),
            premise="premise",
            generator="mnp-story test",
            models={"chapter": "m"},
        )
        manifest, script = load_bundle(path)

        assert manifest.bundle_id == "mybundle" == script.bundle_id
        assert manifest.hashes.scenes
        assert set(manifest.hashes.scenes) == {s.scene_id for s in script.scenes}

    def test_bundle_contains_every_expected_file(self, tmp_path) -> None:
        result = self._result()
        path = tmp_path / "tbundle"
        write_bundle(
            path,
            result,
            make_plan(2),
            premise="p",
            generator="g",
            models={},
        )
        for name in (
            "bundle.json",
            "script.json",
            "transcript.txt",
            "story_bible.json",
            "outline.json",
            "continuity.json",
            "quality_report.json",
            "originality_report.json",
        ):
            assert (path / name).is_file(), name

    def test_work_files_are_hidden_from_the_contract(self, tmp_path) -> None:
        """A bundle copied without .work must still be produceable."""
        result = self._result()
        path = tmp_path / "tbundle"
        write_bundle(
            path,
            result,
            make_plan(2),
            premise="p",
            generator="g",
            models={},
        )
        assert (path / ".work").is_dir()
        assert list((path / ".work").glob("*.plan.json"))

    def test_quality_report_is_serialisable(self, tmp_path) -> None:
        result = self._result()
        path = tmp_path / "tbundle"
        write_bundle(
            path,
            result,
            make_plan(2),
            premise="p",
            generator="g",
            models={},
        )
        report = json.loads((path / "quality_report.json").read_text(encoding="utf-8"))
        assert report["verdict"] in ("pass", "pass_with_warnings", "fail")
        assert isinstance(report["gates"], list)

    def test_originality_provenance_is_recorded(self, tmp_path) -> None:
        result = self._result()
        path = tmp_path / "tbundle"
        write_bundle(
            path,
            result,
            make_plan(2),
            premise="p",
            generator="g",
            models={},
        )
        report = json.loads((path / "originality_report.json").read_text(encoding="utf-8"))
        assert "not an adaptation" in report["statement"]


def test_budget_refuses_once_spent() -> None:
    budget = RunBudget(max_total_regenerations=1)
    assert budget.spend("first") is True
    assert budget.spend("second") is False
    assert budget.used == 1
    assert budget.skipped == ["second: regeneration budget exhausted (1 used)"]


class TestTheBudgetIsSizedToTheStory:
    """A flat six was spent by chapter ten at the first measured rate.

    The first measured ten-chapter run used two audit rewrites and four gate
    rewrites, then skipped one. At that rate a forty-five-chapter story ran
    out a third of the way in, and every crossing repair after that — the
    only repair the structural escalation gate has — was skipped. The rate
    is now the average of two measured runs, six and five over ten.
    """

    @pytest.mark.parametrize(
        ("chapters", "expected"), [(2, 6), (10, 6), (11, 7), (15, 9), (45, 25)]
    )
    def test_the_default_scales_with_the_chapter_count(self, chapters, expected) -> None:
        from mnp_story.runner import default_regenerations

        assert default_regenerations(chapters) == expected

    def test_the_runner_sizes_an_unset_budget_from_the_whole_story(self) -> None:
        plan = plan_duration(10800, parts=3)
        built = StoryRunner(provider=full_provider(), plan=plan, protected=PROTECTED)
        assert plan.story_chapter_count == 45
        assert built.budget.max_total_regenerations == 25

    def test_a_set_budget_is_taken_as_given(self) -> None:
        built = StoryRunner(
            provider=full_provider(),
            plan=plan_duration(10800, parts=3),
            protected=PROTECTED,
            budget=RunBudget(max_total_regenerations=4),
        )
        assert built.budget.max_total_regenerations == 4

    def test_it_matches_what_the_estimate_prices_in(self) -> None:
        """The estimate's per-chapter figures carry the measured rewrites, so
        a story the budget stops short of them is under-repaired, not cheap."""
        from mnp_story.estimate import estimate_run
        from mnp_story.runner import default_regenerations

        for plan in (plan_duration(10800), plan_duration(10800, parts=3)):
            priced = estimate_run(plan, arcs=8).regenerations
            assert default_regenerations(plan.story_chapter_count) >= priced

    def test_the_result_carries_the_budget(self) -> None:
        result = runner(
            full_provider(outline=[outline_payload(arcs=2)]),
            budget=RunBudget(max_total_regenerations=3, max_gate_rounds=0),
        ).run("premise")
        assert result.max_regenerations == 3
        assert result.skipped_repairs == []


@pytest.mark.parametrize("arcs", [2, 3, 4])
def test_scene_numbering_is_dense_and_ordered(arcs: int) -> None:
    provider = full_provider(outline=[outline_payload(arcs=arcs)])
    result = runner(provider, arcs=arcs).run("premise")
    ids = [int(s.scene_id) for c in result.chapters for s in c.scenes]
    assert ids == list(range(1, len(ids) + 1))


class TestArcRange:
    """`--arcs` was parsed and then dropped on the floor.

    A live run asked for two arcs, the outline used its own 5-8 default, and
    the validator correctly rejected five arcs against a two-chapter budget —
    two wasted calls to discover a flag was ignored.
    """

    def test_the_requested_range_reaches_the_outline(self) -> None:
        provider = full_provider(outline=[outline_payload(arcs=2)])
        runner(provider, arcs=2).run("premise")
        assert "between 2 and 2" in provider.users("outline")[0]

    def test_arcs_cannot_exceed_chapters(self) -> None:
        """Each arc owns at least one chapter, so more arcs is unsatisfiable."""
        from mnp_story.runner import _clamp_arcs

        assert _clamp_arcs((5, 8), chapters=2) == (2, 2)
        assert _clamp_arcs((5, 8), chapters=6) == (5, 6)
        assert _clamp_arcs((5, 8), chapters=20) == (5, 8)

    def test_a_floor_of_two_arcs_is_kept(self) -> None:
        from mnp_story.runner import _clamp_arcs

        assert _clamp_arcs((1, 1), chapters=1) == (2, 2)

    def test_a_long_story_needs_enough_arcs_to_hold_it(self) -> None:
        """An arc holds at most eight chapters, so 45 cannot be five arcs.

        The bound lives on `Arc.chapter_count`, so asking for too few produces
        an outline the validator rejects — two paid calls to learn arithmetic
        that was knowable up front.
        """
        from mnp_story.runner import MAX_ARC_CHAPTERS, _clamp_arcs

        lo, hi = _clamp_arcs((5, 8), chapters=45)
        assert lo * MAX_ARC_CHAPTERS >= 45
        assert (lo, hi) == (6, 8)

    def test_each_part_is_guaranteed_an_arc(self) -> None:
        """Parts cut on arc boundaries, so a 4-part story needs four arcs."""
        from mnp_story.runner import _clamp_arcs

        assert _clamp_arcs((2, 3), chapters=60, floor=4)[0] >= 4


class TestStructuralFailureIsNotSilent:
    """A structural gate failure must not exit 0.

    A live two-chapter run left six threads unresolved, printed OK, and
    exited 0 — a CI job would have fed an unshippable story straight into
    production. The bundle is still written (it cost real money and is worth
    inspecting), but both the exit code and `bundle.json` say no.
    """

    def test_verdict_reaches_the_manifest(self, tmp_path) -> None:
        from mnp_core.models.bundle import load_bundle

        result = runner(full_provider(outline=[outline_payload(arcs=2)])).run("p")
        # Force the failure the live run hit: a thread nothing ever closed.
        from mnp_story.gates import Severity

        result.gates.results.append(
            type(result.gates.results[0])(
                name="thread_closure", severity=Severity.STRUCTURAL, passed=False
            )
        )
        assert result.gate_verdict == "fail"

        path = tmp_path / "failbundle"
        write_bundle(
            path,
            result,
            make_plan(2),
            premise="p",
            generator="g",
            models={},
        )
        manifest, _ = load_bundle(path)
        assert manifest.gates.quality == "fail"
