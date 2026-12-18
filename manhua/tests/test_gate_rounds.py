"""Gate-round rewrites. PRD 6.8, and 6.6 on what they do to the record.

A measured run spent four regenerations rewriting chapters for soft gates
after the whole story was written, and treated each rewrite as a swap of
prose and nothing else: no audit, no extraction, the record through the end
of the part in its prompt. The bundle then passed thread closure on eight
citations into scenes that no longer answered anything, and ch_06's rewrite
dropped setup that ch_07 and ch_08 still referred to.

So the properties tested here are the ones that run broke:

* **A rewrite is a chapter.** Written from the record as it stood before it,
  with the tail of the chapter before it — across a part boundary too — the
  threads its arc owes, an audit, and an extraction.
* **Its contribution replaces the draft's**, and every other chapter's stays:
  facts, closures, tiers and phrase counts describe the prose that ships.
* **It may not break what it was not sent to fix.** The chapters after it
  were written against the old draft.
* **Scene ids stay identities.** A longer rewrite never takes a neighbour's.
* **The gate phase is part of the run**: checkpointed, bounded by the
  ceiling, and a failure in it is a warning, not a lost bundle.

Every provider is stubbed. Payloads are routed by chapter, and the prose is
built so exactly one gate — a banned phrase — picks the chapter each test
means to rewrite.
"""

from __future__ import annotations

import json
import threading

import pytest
from tests.test_bible import AUDIT_CLEAN, bible_payload
from tests.test_parallel import answer_with, next_answer
from tests.test_parts import spread_deadlines
from tests.test_runner import (
    AUDIT_BAD,
    AUDIT_OK,
    PROTECTED,
    ScriptedProvider,
    chapter_plans,
    outline_payload,
)

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import ProviderServerError
from mnp_core.infra.retry import RetryConfig
from mnp_story.bundle import build_script, write_story
from mnp_story.duration import plan_duration
from mnp_story.gates import GateConfig
from mnp_story.runner import RunBudget, StoryRunner
from mnp_story.state import StoryState

NO_WAIT = RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0)
#: The one soft gate these tests fire on purpose. It names its chapter, so
#: planting it in a scene picks the chapter a round will rewrite.
BELL = "the glass bell rang"
#: Twelve, so two chapters clear the contract's floor of twenty scenes
#: even after a rewrite gives three back.
SCENES = 12


def distinct(tag: str, *, scenes: int = SCENES, bell: bool = False) -> dict:
    """Prose no other chapter repeats, so repetition never picks a target."""
    out = []
    for i in range(scenes):
        words = " ".join(f"{tag}{i}x{k}" for k in range(6 + (i % 4) * 5))
        narration = f"{tag} {BELL} and {words}." if bell and i == 0 else f"{tag} {words}."
        out.append(
            {
                "narration": narration,
                "image_prompt": "a lone figure at a sealing gate, rain, low angle",
                "characters_present": ["Noh Kiyan"],
                "beat_index": min(i, 2),
                "emphasis": "hook" if i == 0 else "build",
            }
        )
    return {"scenes": out}


def closes(label: str, scene: str, *facts: str, **extra) -> dict:
    return {
        "protagonist_tier": "",
        "established_facts": list(facts),
        "threads": [{"label": label, "status": "closed", "resolved_by_scene_id": scene}],
        **extra,
    }


def states(*facts: str, **extra) -> dict:
    return {"protagonist_tier": "", "established_facts": list(facts), **extra}


class Script(ScriptedProvider):
    """Answers prose and ledger calls by chapter, and can fail on cue.

    By chapter rather than by call order, because the order is exactly what
    these tests are about: a part is gated before the next is written, and
    parallel arcs call in whatever order their workers run. Each chapter's
    list is its first draft followed by its rewrites.
    """

    def __init__(
        self,
        *,
        prose: dict,
        ledger: dict,
        audits: dict | None = None,
        fail_prose_at: int = 0,
        error=None,
        **by_stage,
    ) -> None:
        super().__init__(**by_stage)
        self.routes = {("prose", k): list(v) for k, v in prose.items()}
        self.routes.update({("ledger", k): list(v) for k, v in ledger.items()})
        # A routed answer never touches the stage's queue (`answer_with`):
        # an unrouted chapter reads the queue the test gave, not whatever the
        # last routed chapter left there.
        self.routes.update({("audit", k): list(v) for k, v in (audits or {}).items()})
        self._lock = threading.Lock()
        self.fail_prose_at = fail_prose_at
        self.error = error or ProviderServerError("provider fell over")

    def complete_json(self, *, system, user, schema, model, **kw):
        with self._lock:
            stage = self._classify(system, schema)
            chapter = next(
                (c for s, c in self.routes if s == stage and f"CHAPTER {c}:" in user), None
            )
            call = dict(system=system, user=user, schema=schema, model=model, **kw)
            if chapter is not None:
                route = self.routes[(stage, chapter)]
                result = answer_with(self, stage, next_answer(route), **call)
            else:
                result = super().complete_json(**call)
            if stage == "prose" and self.count("prose") == self.fail_prose_at:
                raise self.error
            return result


def provider(prose: dict, ledger: dict, *, arcs=2, parts=1, audit=None, **kw) -> Script:
    outline = outline_payload(arcs=arcs)
    if parts > 1:
        outline = spread_deadlines(outline, parts)
    return Script(
        bible=[bible_payload()],
        originality=[AUDIT_CLEAN],
        outline=[outline],
        chapter_outline=[chapter_plans()],
        prose=prose,
        ledger=ledger,
        audit=audit or [AUDIT_OK],
        **kw,
    )


def plan(arcs=2, parts=1):
    return plan_duration((arcs // parts) * 600, chapter_target_s=600, parts=parts)


def build(prov, *, arcs=2, parts=1, budget=None, costs=None, **kw) -> StoryRunner:
    return StoryRunner(
        provider=prov,
        plan=plan(arcs, parts),
        costs=costs or CostTracker(),
        retry=NO_WAIT,
        budget=budget or RunBudget(max_total_regenerations=6, max_gate_rounds=1),
        # Duration off: stub chapters are a tenth of their planned length,
        # and that gate would otherwise pick every chapter at once.
        gate_config=GateConfig(banned_phrases=(BELL,), duration_tolerance=1000.0),
        protected=PROTECTED,
        arcs_range=(arcs, arcs),
        **kw,
    )


def rewrites(prov, chapter_id: str) -> list[str]:
    return [
        u for u in prov.users("prose") if "FAILED REVIEW" in u and f"CHAPTER {chapter_id}:" in u
    ]


def opens(chapter) -> str:
    return chapter.scenes[0].narration.split()[0]


class TestARewriteIsAChapter:
    def _run(self, **kw):
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("b")],
            },
            ledger={
                "ch_01": [
                    states("The first draft's lantern is blue"),
                    states("The rewrite's lantern is green"),
                ],
                "ch_02": [closes("what it wants", "0014", "Chapter two's own fact")],
            },
        )
        return prov, build(prov, **kw).run("premise")

    def test_it_is_audited_and_extracted(self) -> None:
        prov, _ = self._run()
        assert prov.count("prose") == 3
        assert prov.count("audit") == 3, "the rewrite was audited"
        assert prov.count("ledger") == 3, "and read back into the record"

    def test_it_is_written_from_the_record_before_it_not_after(self) -> None:
        """The ch_06 rewrite was prompted with the record through ch_10."""
        prov, _ = self._run()
        (prompt,) = rewrites(prov, "ch_01")
        assert "Chapter two's own fact" not in prompt
        assert "Through ch_02" not in prompt

    def test_it_is_told_what_later_chapters_were_written_against(self) -> None:
        prov, _ = self._run()
        (prompt,) = rewrites(prov, "ch_01")
        assert "keep: The first draft's lantern is blue" in prompt
        assert f"banned phrase '{BELL}'" in prompt

    def test_its_contribution_replaces_the_drafts(self) -> None:
        _, result = self._run()
        facts = [f.fact for f in result.ledger.established_facts]
        assert "The rewrite's lantern is green" in facts
        assert "The first draft's lantern is blue" not in facts
        assert "Chapter two's own fact" in facts, "later chapters keep theirs"
        assert opens(result.chapters[0]) == "r"

    def test_phrase_counts_are_recounted_from_the_prose_that_ships(self) -> None:
        _, result = self._run()
        assert not any(p.startswith("a0x0") for p in result.ledger.phrase_usage)
        assert any(p.startswith("r0x0") for p in result.ledger.phrase_usage)

    def test_the_part_record_is_the_one_rebuilt(self) -> None:
        _, result = self._run()
        (part,) = result.parts
        assert part.ledger.model_dump() == result.ledger.model_dump()

    def test_the_rewrite_and_its_spend_are_checkpointed(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        _, result = self._run(state_path=path)
        saved = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert opens(saved.chapters[0]) == "r"
        assert saved.chapter_updates["ch_01"].established_facts == [
            "The rewrite's lantern is green"
        ]
        assert saved.regenerations_used == result.regenerations == 1
        assert saved.parts_gated == {1: result.gate_verdict}

    def test_its_audit_and_warnings_replace_the_drafts(self, tmp_path) -> None:
        """The draft kept a contradiction its audit rewrite could not fix; the
        gate rewrite has none. Kept, the draft's audit set the bar round two
        judged against, and the bundle reported prose that no longer ships."""
        path = tmp_path / ".work" / "story_state.json"
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("b")],
            },
            ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014")]},
            audits={"ch_01": [AUDIT_BAD, AUDIT_BAD, AUDIT_OK], "ch_02": [AUDIT_OK]},
        )
        result = build(prov, state_path=path).run("premise")
        assert opens(result.chapters[0]) == "r"
        assert not [w for w in result.warnings if w.startswith("ch_01") and "unresolved" in w]
        saved = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert saved.audits["ch_01"].clean

    def test_it_is_told_what_its_arc_still_owes(self) -> None:
        """Given no threads, a rewrite of an arc's last chapter was never
        told which answers it was there to give."""
        prov = provider(
            prose={
                "ch_01": [distinct("a")],
                "ch_02": [distinct("b", bell=True), distinct("r")],
            },
            ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014")]},
        )
        build(prov).run("premise")
        (prompt,) = rewrites(prov, "ch_02")
        assert "OWED BY THE END OF THIS ARC" in prompt
        assert "This is the arc's last chapter" in prompt
        assert "PREVIOUS CHAPTER ENDED" in prompt


class TestAcrossAPartBoundary:
    """Two parts of two one-chapter arcs: ch_01-02, then ch_03-04."""

    def _prov(self, *, bell_in: str, rewrite: dict | None = None):
        drafts = {
            f"ch_{n:02d}": [distinct(tag, bell=f"ch_{n:02d}" == bell_in)]
            for n, tag in enumerate("abcd", start=1)
        }
        drafts[bell_in].append(rewrite or distinct("r"))
        return provider(
            prose=drafts,
            ledger={
                "ch_01": [states()],
                "ch_02": [closes("question for part 1", "0014")],
                "ch_03": [states()],
                "ch_04": [closes("question for part 2", "0038")],
            },
            arcs=4,
            parts=2,
        )

    def test_a_parts_opening_chapter_hears_how_the_last_part_ended(self) -> None:
        """Part-local, the rewrite of ch_06, part two's first chapter, was
        written with no idea how ch_05 ended."""
        prov = self._prov(bell_in="ch_03")
        build(prov, arcs=4, parts=2).run("premise")
        (prompt,) = rewrites(prov, "ch_03")
        assert "PREVIOUS CHAPTER ENDED" in prompt
        assert "b11x0" in prompt, "ch_02's closing scene"
        assert "Through ch_02" in prompt

    def test_a_part_is_gated_before_the_next_is_written(self) -> None:
        """So part two is written against part one's final prose."""
        prov = self._prov(bell_in="ch_02")
        build(prov, arcs=4, parts=2).run("premise")
        prompts = prov.users("prose")
        rewrite = next(i for i, u in enumerate(prompts) if "FAILED REVIEW" in u)
        part_two = next(i for i, u in enumerate(prompts) if "CHAPTER ch_03:" in u)
        assert rewrite < part_two
        assert "r11x0" in prompts[part_two], "ch_03 continues from the rewrite"

    def test_a_longer_rewrite_of_a_parts_last_chapter_keeps_to_its_ids(self) -> None:
        """Each part's script sees only its own chapters, so an id taken
        from the next part would have shipped twice, undetected."""
        prov = self._prov(bell_in="ch_02", rewrite=distinct("r", scenes=SCENES + 2))
        result = build(prov, arcs=4, parts=2).run("premise")
        every = [s.scene_id for c in result.chapters for s in c.scenes]
        assert len(every) == len(set(every))
        assert [s.scene_id for s in result.chapters[1].scenes][-2:] == ["0024a", "0024b"]
        assert result.chapters[2].scenes[0].scene_id == "0025"


class TestSceneIdsStayIdentities:
    def _run(self, rewrite: dict):
        prov = provider(
            prose={"ch_01": [distinct("a", bell=True), rewrite], "ch_02": [distinct("b")]},
            ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014")]},
        )
        return build(prov).run("premise")

    def test_a_longer_rewrite_takes_letter_suffixes(self) -> None:
        """Reproduced from a measured run's shape: the ch_01 rewrite numbered
        on from 0001, took ch_02's first id, and the script refused to build
        — a traceback after every chapter had been paid for."""
        result = self._run(distinct("r", scenes=SCENES + 2))
        first, second = result.chapters
        assert [s.scene_id for s in first.scenes][-3:] == ["0012", "0012a", "0012b"]
        assert second.scenes[0].scene_id == "0013"
        assert opens(first) == "r"

    def test_a_shorter_rewrite_leaves_a_gap(self) -> None:
        result = self._run(distinct("r", scenes=SCENES - 2))
        assert result.chapters[0].scenes[-1].scene_id == "0010"
        assert result.chapters[1].scenes[0].scene_id == "0013"

    def test_a_rewrite_too_long_for_its_ids_is_a_warning_not_a_crash(self) -> None:
        result = self._run(distinct("r", scenes=SCENES + 30))
        assert opens(result.chapters[0]) == "a", "the draft stands"
        assert any("ch_01: gate rewrite failed" in w for w in result.warnings)
        build_script(result.bible, plan(), result.chapters, bundle_id="it_builds")

    def test_a_closure_on_a_scene_the_rewrite_dropped_is_not_kept(self) -> None:
        """The draft closed its thread on its last scene. A rewrite three
        scenes shorter has no such scene, so it cannot hold the closure — and
        the ids it gave back must not still count as scenes that exist."""
        prov = provider(
            prose={
                "ch_01": [distinct("a")],
                "ch_02": [distinct("b", bell=True), distinct("r", scenes=SCENES - 3)],
            },
            ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0024")]},
        )
        result = build(prov).run("premise")
        assert opens(result.chapters[1]) == "b", "discarded"
        assert result.ledger.threads["what_it_wants"].resolved_by_scene_id == "0024"
        assert any("ch_02: gate rewrite discarded" in w for w in result.warnings)


class TestARewriteMayNotBreakWhatItWasNotSentToFix:
    def test_losing_a_closure_discards_it(self) -> None:
        prov = provider(
            prose={
                "ch_01": [distinct("a")],
                "ch_02": [distinct("b", bell=True), distinct("r")],
            },
            ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014"), states()]},
        )
        result = build(prov).run("premise")
        assert opens(result.chapters[1]) == "b"
        assert result.ledger.threads["what_it_wants"].resolved_by_scene_id == "0014"
        assert any(
            "ch_02: gate rewrite discarded" in w and "thread_closure" in w
            for w in result.warnings
        )
        assert result.regenerations == 1, "the call was still paid for"
        assert result.gate_verdict == "pass_with_warnings"

    def test_a_death_the_next_chapter_contradicts_discards_it(self) -> None:
        """ch_02 was written with Noh Kiyan alive; a rewrite of ch_01 that
        kills him leaves the next chapter's record refused."""
        alive = {"name": "Noh Kiyan", "location": "the gate"}
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("b")],
            },
            ledger={
                "ch_01": [states(), states(deaths=["Noh Kiyan"])],
                "ch_02": [closes("what it wants", "0014", character_states=[alive])],
            },
        )
        result = build(prov).run("premise")
        assert opens(result.chapters[0]) == "a"
        assert any("ch_01: gate rewrite discarded, ch_02" in w for w in result.warnings)
        assert not result.ledger.deaths

    def test_taking_back_a_death_discards_it(self) -> None:
        """ch_02 was written with Seo Danbi dead and never says so again, so
        no later chapter's record objects. The story's record does."""
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("b")],
            },
            ledger={
                "ch_01": [states(deaths=["Seo Danbi"]), states()],
                "ch_02": [closes("what it wants", "0014")],
            },
        )
        result = build(prov).run("premise")
        assert opens(result.chapters[0]) == "a"
        assert result.ledger.deaths == {"Seo Danbi": "ch_01"}
        assert any(
            "ch_01: gate rewrite discarded" in w and "Seo Danbi" in w for w in result.warnings
        )

    def test_reopening_an_answer_due_in_a_later_part_discards_it(self) -> None:
        """Part one's closure gate defers a question due in part two, so no
        gate of part one's saw the answer go."""
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                **{f"ch_{n:02d}": [distinct(t)] for n, t in ((2, "b"), (3, "c"), (4, "d"))},
            },
            ledger={
                "ch_01": [closes("question for part 2", "0001"), states()],
                "ch_02": [closes("question for part 1", "0014")],
                "ch_03": [states()],
                "ch_04": [states()],
            },
            arcs=4,
            parts=2,
        )
        result = build(prov, arcs=4, parts=2).run("premise")
        assert opens(result.chapters[0]) == "a"
        threads = result.ledger.threads.values()
        (answer,) = [t for t in threads if t.label == "question for part 2"]
        assert answer.status == "closed"
        assert any("ch_01: gate rewrite discarded, it reopens" in w for w in result.warnings)

    def test_a_new_contradiction_discards_it(self) -> None:
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r"), distinct("s")],
                "ch_02": [distinct("b")],
            },
            ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014")]},
            # Both drafts clean; the rewrite and its own audit rewrite are not.
            audit=[AUDIT_OK, AUDIT_OK, AUDIT_BAD, AUDIT_BAD],
        )
        result = build(prov).run("premise")
        assert opens(result.chapters[0]) == "a"
        assert any("unresolved contradiction" in w for w in result.warnings)


class TestTheGatePhaseIsPartOfTheRun:
    def _two_bells(self, **kw) -> Script:
        return provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("b", bell=True), distinct("s")],
            },
            ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014")]},
            **kw,
        )

    def test_a_failed_rewrite_is_a_warning_and_the_run_finishes(self, tmp_path) -> None:
        """It used to propagate out of the run after every chapter was paid
        for, and no bundle was written."""
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), {"scenes": []}],
                "ch_02": [distinct("b")],
            },
            ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014")]},
        )
        result = build(prov).run("premise")
        assert any(
            "ch_01: gate rewrite failed (StoryGenerationError" in w for w in result.warnings
        )
        write_story(tmp_path / "b", result, plan(), premise="p", generator="g", models={})
        assert (tmp_path / "b" / "bundle.json").is_file()

    def test_a_provider_failure_stops_the_rounds(self) -> None:
        prov = self._two_bells(fail_prose_at=3)
        result = build(prov).run("premise")
        assert prov.count("prose") == 3, "ch_02's rewrite was not attempted"
        assert any("ProviderServerError" in w for w in result.warnings)

    def test_the_ceiling_stops_the_rounds_without_losing_the_bundle(self) -> None:
        """Planning and two chapters bill eleven stub calls, $0.11. The first
        rewrite crosses $0.12; the second must not be bought, and raising
        would lose a bundle every chapter of which is paid for."""
        prov = self._two_bells()
        result = build(prov, costs=CostTracker(max_usd=0.12)).run("premise")
        assert prov.count("prose") == 3
        assert any("gate: ch_02: the --max-cost ceiling" in s for s in result.skipped_repairs)
        assert any("ceiling was reached" in w for w in result.warnings)

    def test_a_crash_in_the_rounds_keeps_the_rewrites_already_made(self, tmp_path) -> None:
        """Held in memory until every round finished, they were lost with
        the process, and the resume paid for them again."""
        path = tmp_path / ".work" / "story_state.json"
        first = self._two_bells(fail_prose_at=4, error=ConnectionError("gone"))
        with pytest.raises(ConnectionError):
            build(first, state_path=path).run("premise")
        saved = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert opens(saved.chapters[0]) == "r"
        assert saved.regenerations_used == 2, "both rewrites were paid for"

        second = self._two_bells()
        second.routes[("prose", "ch_02")] = [distinct("s")]
        result = build(second, state_path=path, resume=True).run("premise")
        assert second.count("prose") == 1, "only ch_02 is rewritten"
        assert [opens(c) for c in result.chapters] == ["r", "s"]

    def test_an_early_part_cannot_spend_a_later_parts_share(self) -> None:
        """Parts are gated as they are written, so part one's polish came
        before part two's crossing repairs and could spend all of it."""
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                "ch_02": [distinct("b", bell=True), distinct("s")],
                "ch_03": [distinct("c")],
                "ch_04": [distinct("d")],
            },
            ledger={
                "ch_01": [states()],
                "ch_02": [closes("question for part 1", "0014")],
                "ch_03": [states()],
                "ch_04": [closes("question for part 2", "0038")],
            },
            arcs=4,
            parts=2,
        )
        result = build(
            prov,
            arcs=4,
            parts=2,
            budget=RunBudget(max_total_regenerations=2, max_gate_rounds=1),
        ).run("premise")
        assert len([u for u in prov.users("prose") if "FAILED REVIEW" in u]) == 1
        assert any("part 1's share" in s for s in result.skipped_repairs)

    def test_a_target_an_earlier_rewrite_already_fixed_is_skipped(self) -> None:
        """One round names ch_01 for a banned phrase and ch_02 for a 5-gram
        one over its limit. Rewriting ch_01 takes a copy with it, so the gate
        ch_02 was named by has passed before its turn: a second rewrite would
        be a chapter's prose, audit and extraction bought for nothing."""
        repeated = "salt wind kept its counsel"
        first, second = distinct("a", bell=True), distinct("b")
        for scene in [first["scenes"][1], *second["scenes"][:3]]:
            scene["narration"] = f"{repeated}. {scene['narration']}"
        prov = provider(
            prose={"ch_01": [first, distinct("r")], "ch_02": [second, distinct("s")]},
            ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014")]},
        )
        build(prov).run("premise")
        assert len(rewrites(prov, "ch_01")) == 1
        assert rewrites(prov, "ch_02") == []

    def test_a_rewrite_the_contract_refuses_is_a_warning_not_a_crash(self) -> None:
        """Five scenes is a chapter, but leaves the part short of the
        contract's twenty, so the candidate script refuses to build — a
        pydantic error, not an MnpError, and the class of the measured
        traceback after every chapter had been paid for."""
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r", scenes=5)],
                "ch_02": [distinct("b")],
            },
            ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014")]},
        )
        result = build(prov).run("premise")
        assert opens(result.chapters[0]) == "a", "the draft stands"
        assert any("ch_01: gate rewrite failed (ValidationError" in w for w in result.warnings)

    def test_a_resume_after_a_raise_finishes_what_the_ceiling_stopped(self, tmp_path) -> None:
        """Recorded as finished, the part was delivered, and its skipped
        rewrite was never bought however far the ceiling was raised."""
        from mnp_story.runner import CEILING_REASON

        path = tmp_path / ".work" / "story_state.json"
        first = build(self._two_bells(), costs=CostTracker(max_usd=0.12), state_path=path).run(
            "premise"
        )
        assert any(CEILING_REASON in s for s in first.skipped_this_run)
        saved = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert saved.parts_gated == {}, "not finished"

        second = self._two_bells()
        second.routes[("prose", "ch_02")] = [distinct("s")]
        result = build(second, state_path=path, resume=True).run("premise")
        assert len(rewrites(second, "ch_02")) == 1
        assert [opens(c) for c in result.chapters] == ["r", "s"]
        # Still the story's, so the report keeps it; not this call's, so the
        # run does not say the ceiling stopped it.
        assert any(CEILING_REASON in s for s in result.skipped_repairs)
        assert not any(CEILING_REASON in s for s in result.skipped_this_run)

    def test_in_parts_the_next_part_stops_and_the_resume_repairs(self, tmp_path) -> None:
        """Part one's rounds stop at the ceiling, and part two's first chapter
        then raises at it, before any bundle is written. The resume after a
        raise shipped part one with the phrase its skipped rewrite was for."""
        from mnp_core.infra.errors import BudgetExceededError

        def two_parts() -> Script:
            drafts = {
                f"ch_{n:02d}": [distinct(tag, bell=n <= 2)]
                for n, tag in enumerate("abcd", start=1)
            }
            drafts["ch_01"].append(distinct("r"))
            drafts["ch_02"].append(distinct("s"))
            return provider(
                prose=drafts,
                ledger={
                    "ch_01": [states()],
                    "ch_02": [closes("question for part 1", "0014")],
                    "ch_03": [states()],
                    "ch_04": [closes("question for part 2", "0038")],
                },
                arcs=4,
                parts=2,
            )

        path = tmp_path / ".work" / "story_state.json"
        # Planning and two chapters bill $0.13; the ch_01 rewrite crosses $0.14.
        with pytest.raises(BudgetExceededError, match="the start of ch_03"):
            build(
                two_parts(),
                arcs=4,
                parts=2,
                costs=CostTracker(max_usd=0.14),
                state_path=path,
            ).run("premise")
        saved = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert saved.parts_gated == {}

        second = two_parts()
        second.routes[("prose", "ch_02")] = [distinct("s")]
        result = build(second, arcs=4, parts=2, state_path=path, resume=True).run("premise")
        assert len(rewrites(second, "ch_02")) == 1
        assert [opens(c) for c in result.parts[0].chapters] == ["r", "s"]
        assert all(p.is_written for p in result.parts)


class TestAnEditedPartIsNeverRewrittenByAResume:
    """A part whose gate rounds the ceiling cut short is not recorded as
    gated, so a resume runs its rounds again — but its bundle was written,
    and the operator may have edited it (the web module's Edit screen offers
    exactly that). The resume rewrote `script.json` from the checkpoint and
    re-stamped it, every edit silently reverted."""

    EDIT = "An edit made by hand after the run, which no resume may take back."

    def _edit(self, script) -> bytes:
        data = json.loads(script.read_text(encoding="utf-8"))
        data["chapters"][0]["scenes"][0]["narration"] = self.EDIT
        script.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return script.read_bytes()

    def test_a_single_bundle_edited_since_is_kept_and_its_rounds_not_bought(
        self, tmp_path
    ) -> None:
        path = tmp_path / ".work" / "story_state.json"
        story = TestTheGatePhaseIsPartOfTheRun()
        first = build(story._two_bells(), costs=CostTracker(max_usd=0.12), state_path=path).run(
            "premise"
        )
        write_story(tmp_path, first, plan(), premise="p", generator="g", models={})
        saved = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert saved.parts_gated == {}, "cut short, so not recorded"
        edited = self._edit(tmp_path / "script.json")

        second = story._two_bells()
        second.routes[("prose", "ch_02")] = [distinct("s")]
        result = build(second, state_path=path, resume=True).run("premise")
        assert rewrites(second, "ch_02") == [], "what it would rewrite no longer ships"
        assert any("was edited after an earlier run wrote it" in w for w in result.warnings)
        write_story(tmp_path, result, plan(), premise="p", generator="g", models={})
        assert (tmp_path / "script.json").read_bytes() == edited

    def test_an_edit_outside_the_chapters_is_kept_too(self, tmp_path) -> None:
        """A character's look edited by hand — PRD 8.3 expects it — is as
        much an edit as a line of narration: the resume rewrote it from the
        checkpoint just the same."""
        path = tmp_path / ".work" / "story_state.json"
        story = TestTheGatePhaseIsPartOfTheRun()
        first = build(story._two_bells(), costs=CostTracker(max_usd=0.12), state_path=path).run(
            "premise"
        )
        write_story(tmp_path, first, plan(), premise="p", generator="g", models={})
        script = tmp_path / "script.json"
        data = json.loads(script.read_text(encoding="utf-8"))
        noh = next(c for c in data["characters"] if c["character_id"] == "noh_kiyan")
        noh["appearance"] = noh["variants"][0]["appearance"] = "Edited: " + noh["appearance"]
        script.write_text(json.dumps(data, indent=2), encoding="utf-8")
        edited = script.read_bytes()

        second = story._two_bells()
        second.routes[("prose", "ch_02")] = [distinct("s")]
        result = build(second, state_path=path, resume=True).run("premise")
        assert rewrites(second, "ch_02") == []
        assert any("was edited after an earlier run wrote it" in w for w in result.warnings)
        write_story(tmp_path, result, plan(), premise="p", generator="g", models={})
        assert script.read_bytes() == edited

    def test_an_unedited_one_is_still_finished_by_the_resume(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        story = TestTheGatePhaseIsPartOfTheRun()
        first = build(story._two_bells(), costs=CostTracker(max_usd=0.12), state_path=path).run(
            "premise"
        )
        write_story(tmp_path, first, plan(), premise="p", generator="g", models={})

        second = story._two_bells()
        second.routes[("prose", "ch_02")] = [distinct("s")]
        result = build(second, state_path=path, resume=True).run("premise")
        assert len(rewrites(second, "ch_02")) == 1
        assert not any("was edited after" in w for w in result.warnings)
        write_story(tmp_path, result, plan(), premise="p", generator="g", models={})
        data = json.loads((tmp_path / "script.json").read_text(encoding="utf-8"))
        assert data["chapters"][1]["scenes"][0]["narration"].startswith("s ")

    def test_buying_part_two_keeps_a_part_one_edited_on_the_web(self, tmp_path) -> None:
        """The measured case: `--through-part 1 --max-cost` stops in part
        one's rounds, the bundle is edited, then Buy part 2."""

        def two_parts() -> Script:
            drafts = {
                f"ch_{n:02d}": [distinct(tag, bell=n <= 2)]
                for n, tag in enumerate("abcd", start=1)
            }
            drafts["ch_01"].append(distinct("r"))
            drafts["ch_02"].append(distinct("s"))
            return provider(
                prose=drafts,
                ledger={
                    "ch_01": [states()],
                    "ch_02": [closes("question for part 1", "0014")],
                    "ch_03": [states()],
                    "ch_04": [closes("question for part 2", "0038")],
                },
                arcs=4,
                parts=2,
            )

        path = tmp_path / ".work" / "story_state.json"
        first = build(
            two_parts(),
            arcs=4,
            parts=2,
            costs=CostTracker(max_usd=0.14),
            state_path=path,
            through_part=1,
        ).run("premise")
        write_story(tmp_path, first, plan(4, 2), premise="p", generator="g", models={})
        saved = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        assert saved.parts_gated == {}
        edited = self._edit(tmp_path / "part_01" / "script.json")

        second = two_parts()
        result = build(
            second, arcs=4, parts=2, state_path=path, resume=True, through_part=2
        ).run("premise")
        assert rewrites(second, "ch_02") == []
        assert all(p.is_written for p in result.parts)
        write_story(tmp_path, result, plan(4, 2), premise="p", generator="g", models={})
        assert (tmp_path / "part_01" / "script.json").read_bytes() == edited
        assert (tmp_path / "part_02" / "script.json").is_file()


class TestAParallelRewriteGetsTheSameTreatment:
    def test_part_ones_share_is_not_spent_by_part_twos_writing(self) -> None:
        """Every arc is written before any part is gated, so part two's audit
        rewrite was counted against part one's share, and part one's gate
        rewrite refused "for the parts after it" — parts with nothing left
        to write. The same story written sequentially got it."""
        prov = provider(
            prose={
                "ch_01": [distinct("a", bell=True), distinct("r")],
                **{f"ch_{n:02d}": [distinct(t)] for n, t in ((2, "b"), (3, "c"), (4, "d"))},
            },
            ledger={f"ch_{n:02d}": [states()] for n in range(1, 5)},
            audits={
                "ch_01": [AUDIT_OK],
                "ch_02": [AUDIT_OK],
                "ch_03": [AUDIT_BAD, AUDIT_OK],
                "ch_04": [AUDIT_OK],
            },
            arcs=4,
            parts=2,
        )
        result = build(
            prov,
            arcs=4,
            parts=2,
            chapter_workers=2,
            budget=RunBudget(max_total_regenerations=2, max_gate_rounds=1),
        ).run("premise")
        assert result.regenerations == 2, "the audit rewrite, then the gate one"
        assert len(rewrites(prov, "ch_01")) == 1
        assert not any("share" in s for s in result.skipped_repairs)

    def test_it_is_written_from_the_story_so_far_and_spliced_into_its_arc(self) -> None:
        # Each arc's block of ids starts two chapters' worth of scenes on.
        second = f"{1 + 2 * plan().scenes_per_chapter:04d}"
        prov = provider(
            prose={
                "ch_01": [distinct("a")],
                "ch_02": [distinct("b", bell=True), distinct("r")],
            },
            ledger={
                "ch_01": [states("Arc one's fact")],
                "ch_02": [
                    closes("what it wants", second, "Arc two's draft fact"),
                    closes("what it wants", second, "Arc two's rewrite fact"),
                ],
            },
        )
        result = build(prov, chapter_workers=2).run("premise")
        (prompt,) = rewrites(prov, "ch_02")
        assert "Arc one's fact" in prompt, "the earlier arc its draft never saw"
        assert "Through ch_01" in prompt and "Through ch_02" not in prompt
        assert "a11x0" in prompt, "and how that arc ended"
        facts = [f.fact for f in result.ledger.established_facts]
        assert "Arc two's rewrite fact" in facts
        assert "Arc two's draft fact" not in facts


def test_the_quality_report_says_what_the_budget_refused(tmp_path) -> None:
    prov = provider(
        prose={
            "ch_01": [distinct("a", bell=True), distinct("r")],
            "ch_02": [distinct("b", bell=True)],
        },
        ledger={"ch_01": [states()], "ch_02": [closes("what it wants", "0014")]},
    )
    result = build(prov, budget=RunBudget(max_total_regenerations=1, max_gate_rounds=1)).run(
        "premise"
    )
    write_story(tmp_path / "b", result, plan(), premise="p", generator="g", models={})
    report = json.loads((tmp_path / "b" / "quality_report.json").read_text(encoding="utf-8"))
    assert report["regeneration_budget"] == {
        "used": 1,
        "max": 1,
        "exhausted": True,
        "skipped": ["gate: ch_02: regeneration budget exhausted (1 used)"],
    }
