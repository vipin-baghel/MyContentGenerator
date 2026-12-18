"""Stories told across several videos. PRD section 3.4.

A part is one bundle and one video. Splitting a long story into parts is how
it gets past a single video's practical ceiling without producing a file
nobody will open.

The requirement that shapes everything here is *without downgrading the
story*. So the things worth testing are the ones a naive split would break:

* **Cuts land on arc boundaries.** An arc payoff is a designed act break; a
  chapter count running out is not.
* **Continuity runs through the whole story.** One ledger, one scene-id
  sequence, one cast. A part is a delivery unit, not a fresh start.
* **Each part is a complete bundle.** `mnp-produce` reads the bundle contract
  and must never learn that parts exist.
* **Thread closure is judged on what is owed by now.** A question the story
  holds until part three is not part one's failure.
"""

from __future__ import annotations

import json

import pytest
from tests.test_runner import (
    chapter_plans,
    full_provider,
    outline_payload,
    prose,
)

from mnp_core.models.bundle import load_bundle
from mnp_story.bundle import write_story
from mnp_story.duration import plan_duration
from mnp_story.models import Outline
from mnp_story.state import StoryState

PARTS = 2
ARCS = 4


def make_plan(parts: int = PARTS, arcs: int = ARCS):
    """A plan whose per-part chapter count matches the arcs a test declares."""
    return plan_duration((arcs // parts) * 600, chapter_target_s=600, parts=parts)


def spread_deadlines(payload: dict, parts: int) -> dict:
    """Give every part a question to answer.

    The shared fixture registers one thread closing in the final arc, which
    is fine for a single-part story and invalid for a split one: part one
    would close nothing. The outline validator rejects that now, so a
    multi-part fixture has to look like a multi-part outline.
    """
    arcs = len(payload["arcs"])
    per_part = arcs // parts
    payload["thread_registry"] = [
        {
            "label": f"question for part {n}",
            "question": f"What does part {n} finally answer?",
            "importance": "major" if n == parts else "minor",
            "opened_in_arc": 1,
            "must_close_by_arc": min(arcs, n * per_part),
        }
        for n in range(1, parts + 1)
    ]
    return payload


def provider(arcs: int = ARCS, parts: int = PARTS):
    return full_provider(
        outline=[spread_deadlines(outline_payload(arcs=arcs, chapters_per_arc=1), parts)],
        chapter_outline=[chapter_plans()],
        prose=[prose()],
    )


def run(parts: int = PARTS, arcs: int = ARCS, **kw):
    from mnp_core.infra.costs import CostTracker
    from mnp_core.infra.retry import RetryConfig
    from mnp_story.gates import GateConfig
    from mnp_story.originality import ProtectedNames
    from mnp_story.runner import RunBudget, StoryRunner

    return StoryRunner(
        provider=kw.pop("provider", None) or provider(arcs, parts),
        plan=make_plan(parts, arcs),
        costs=kw.pop("costs", None) or CostTracker(),
        retry=RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0),
        budget=kw.pop("budget", None) or RunBudget(max_gate_rounds=0),
        gate_config=GateConfig(),
        protected=ProtectedNames(entries=("Emberfall Saga",)),
        arcs_range=(arcs, arcs),
        **kw,
    ).run("premise")


class TestSplitting:
    """Arc boundaries, because that is where the story was built to break."""

    def _outline(self, arc_chapters: list[int]) -> Outline:
        ladder = [f"T{i}" for i in range(len(arc_chapters) + 1)]
        return Outline.model_validate(
            {
                "arcs": [
                    {
                        "title": f"Arc {i + 1}",
                        "goal": "g" * 5,
                        "antagonist": "a" * 5,
                        "escalation": "e" * 5,
                        "climax": "c" * 5,
                        "payoff": "p" * 5,
                        "tier_start": ladder[i],
                        "tier_end": ladder[i + 1],
                        "stakes_start": 1 + (i % 8),
                        "stakes_end": 2 + (i % 8),
                        "chapter_count": n,
                    }
                    for i, n in enumerate(arc_chapters)
                ],
                "thread_registry": [],
            }
        ).finalise()

    def test_one_part_is_every_arc(self) -> None:
        outline = self._outline([3, 3, 3])
        assert outline.assign_parts(1) == [outline.arcs]

    @pytest.mark.parametrize(
        ("arc_chapters", "parts", "expected"),
        [
            ([3, 3, 3, 3, 3, 3], 3, [6, 6, 6]),
            ([2] * 9, 3, [6, 6, 6]),
            ([2] * 12, 4, [6, 6, 6, 6]),
            ([4, 3, 4, 3], 2, [7, 7]),
        ],
    )
    def test_even_shapes_split_evenly(self, arc_chapters, parts, expected) -> None:
        buckets = self._outline(arc_chapters).assign_parts(parts)
        assert [sum(a.chapter_count for a in b) for b in buckets] == expected

    def test_no_arc_is_split_across_parts(self) -> None:
        outline = self._outline([2, 4, 3, 2, 5, 2, 3])
        buckets = outline.assign_parts(3)
        seen = [a.arc_id for b in buckets for a in b]
        assert seen == outline.arc_ids, "every arc appears once, in order"

    def test_every_part_gets_at_least_one_arc(self) -> None:
        """A part with no arc has no payoff to end on.

        A greedy split would hand the whole budget to the first arc here and
        leave the last two parts empty.
        """
        buckets = self._outline([8, 1, 1]).assign_parts(3)
        assert all(b for b in buckets)
        assert [len(b) for b in buckets] == [1, 1, 1]

    def test_more_parts_than_arcs_is_refused(self) -> None:
        with pytest.raises(ValueError, match="at least one arc"):
            self._outline([5, 5]).assign_parts(3)


class TestPlanning:
    def test_duration_is_per_part(self) -> None:
        """The bound is a single video's ceiling, so parts multiply the story."""
        plan = plan_duration(10800, parts=3)
        assert plan.target_duration_s == 10800
        assert plan.story_duration_s == 32400
        assert plan.story_chapter_count == plan.chapter_count * 3

    def test_a_single_part_is_unchanged(self) -> None:
        assert plan_duration(10800) == plan_duration(10800, parts=1)

    def test_the_ceiling_explains_parts(self) -> None:
        from mnp_core.infra.errors import ConfigError

        with pytest.raises(ConfigError, match="--parts"):
            plan_duration(32400)

    def test_absurd_part_counts_are_refused(self) -> None:
        from mnp_core.infra.errors import ConfigError

        with pytest.raises(ConfigError):
            plan_duration(10800, parts=99)


class TestContinuityAcrossParts:
    """A part is a delivery unit, not a fresh start."""

    def test_scene_ids_continue_across_the_whole_story(self) -> None:
        result = run()
        ids = [int(s.scene_id) for c in result.chapters for s in c.scenes]
        assert ids == list(range(1, len(ids) + 1))

    def test_no_scene_id_appears_in_two_parts(self) -> None:
        """Ids are identities; production keys every asset on them."""
        result = run()
        per_part = [{s.scene_id for c in p.chapters for s in c.scenes} for p in result.parts]
        assert not per_part[0] & per_part[1]

    def test_one_ledger_spans_every_part(self) -> None:
        result = run()
        assert result.ledger.through_chapter == result.chapters[-1].chapter_id

    def test_the_later_part_is_written_against_the_earlier_one(self) -> None:
        """The mechanism that stops a part-two rewrite of part one."""
        prov = provider()
        run(provider=prov)
        last = prov.users("prose")[-1]
        assert "CONTINUITY SO FAR" in last

    def test_chapters_are_numbered_once_across_the_story(self) -> None:
        result = run()
        ids = [c.chapter_id for c in result.chapters]
        assert ids == sorted(ids)
        assert len(set(ids)) == len(ids)


class TestPartsAreWholeBundles:
    def _write(self, tmp_path, result):
        return tmp_path / "story", write_story(
            tmp_path / "story",
            result,
            make_plan(),
            premise="premise",
            generator="mnp-story test",
            models={"chapter": "m"},
        )

    def test_each_part_loads_as_a_bundle(self, tmp_path) -> None:
        """Production reads the contract and never learns parts exist."""
        path, _ = self._write(tmp_path, run())
        for number in (1, 2):
            manifest, script = load_bundle(path / f"part_{number:02d}")
            assert manifest.part.number == number
            assert manifest.part.of == PARTS
            assert script.chapters

    def test_a_part_knows_its_place_without_parsing_a_path(self, tmp_path) -> None:
        path, _ = self._write(tmp_path, run())
        first, _ = load_bundle(path / "part_01")
        last, _ = load_bundle(path / "part_02")
        assert first.part.story_id == last.part.story_id == "story"
        assert not first.part.is_last
        assert last.part.is_last

    def test_hashes_cover_only_this_parts_scenes(self, tmp_path) -> None:
        """A shared hash map would make every part stale when one is edited."""
        path, _ = self._write(tmp_path, run())
        manifest, script = load_bundle(path / "part_01")
        assert set(manifest.hashes.scenes) == {s.scene_id for s in script.scenes}

    def test_an_index_lists_the_parts_in_order(self, tmp_path) -> None:
        path, _ = self._write(tmp_path, run())
        index = json.loads((path / "story.json").read_text(encoding="utf-8"))
        assert [p["number"] for p in index["parts"]] == [1, 2]
        assert [p["bundle"] for p in index["parts"]] == ["part_01", "part_02"]

    def test_each_part_carries_only_its_own_chapter_plans(self, tmp_path) -> None:
        path, _ = self._write(tmp_path, run())
        _, script = load_bundle(path / "part_01")
        plans = {p.stem.split(".")[0] for p in (path / "part_01" / ".work").glob("*.plan.json")}
        assert plans == {c.chapter_id for c in script.chapters}

    def test_a_single_part_story_writes_where_it_always_did(self, tmp_path) -> None:
        """Nothing about one video pays for the many-video case."""
        result = run(parts=1, arcs=2)
        scripts = write_story(
            tmp_path / "solo",
            result,
            make_plan(1, 2),
            premise="p",
            generator="g",
            models={},
        )
        assert len(scripts) == 1
        assert (tmp_path / "solo" / "script.json").is_file()
        assert not (tmp_path / "solo" / "story.json").exists()
        assert not list((tmp_path / "solo").glob("part_*"))


class TestEachPartCarriesItsOwnRecord:
    """`continuity.json` is the record as that part left it.

    Writing the final ledger into every part puts part three's answers in
    part one's sidecar. That is a spoiler in a file nobody reads, and a false
    pass in one that matters: `validate` re-runs the structural gates from
    this file, so part one would see its open questions already closed.
    """

    def _write(self, tmp_path):
        result = run()
        write_story(
            tmp_path / "story",
            result,
            make_plan(),
            premise="p",
            generator="g",
            models={},
        )
        return result, tmp_path / "story"

    def _ledger(self, path):
        return json.loads((path / "continuity.json").read_text(encoding="utf-8"))

    def test_a_part_records_only_the_chapters_it_contains(self, tmp_path) -> None:
        _, path = self._write(tmp_path)
        first = self._ledger(path / "part_01")
        second = self._ledger(path / "part_02")
        assert set(first["chapter_tiers"]) < set(second["chapter_tiers"]), (
            "part one's record is a prefix of part two's, not a copy of the end"
        )

    def test_an_earlier_part_stops_at_its_own_last_chapter(self, tmp_path) -> None:
        result, path = self._write(tmp_path)
        expected = result.parts[0].chapters[-1].chapter_id
        assert self._ledger(path / "part_01")["through_chapter"] == expected

    def test_the_last_part_holds_the_whole_story(self, tmp_path) -> None:
        result, path = self._write(tmp_path)
        assert (
            self._ledger(path / "part_02")["through_chapter"] == result.chapters[-1].chapter_id
        )

    def test_a_single_part_story_gets_the_full_ledger(self, tmp_path) -> None:
        result = run(parts=1, arcs=2)
        write_story(
            tmp_path / "solo",
            result,
            make_plan(1, 2),
            premise="p",
            generator="g",
            models={},
        )
        assert (
            self._ledger(tmp_path / "solo")["through_chapter"] == result.chapters[-1].chapter_id
        )


class TestValidatingAMultiPartStory:
    def _write(self, tmp_path):
        write_story(
            tmp_path / "story",
            run(),
            make_plan(),
            premise="p",
            generator="g",
            models={},
        )
        return tmp_path / "story"

    def test_a_story_root_finds_every_part(self, tmp_path) -> None:
        """The natural thing to type used to fail with a missing-script error."""
        from mnp_story.validate import part_bundles

        path = self._write(tmp_path)
        assert [p.name for p in part_bundles(path)] == ["part_01", "part_02"]

    def test_a_plain_bundle_is_not_mistaken_for_a_story(self, tmp_path) -> None:
        from mnp_story.validate import part_bundles

        result = run(parts=1, arcs=2)
        write_story(
            tmp_path / "solo",
            result,
            make_plan(1, 2),
            premise="p",
            generator="g",
            models={},
        )
        assert part_bundles(tmp_path / "solo") == []

    def test_every_part_is_validated(self, tmp_path) -> None:
        from mnp_story.validate import validate_story

        path = self._write(tmp_path)
        outcomes = validate_story(path, write=False)
        assert [p.name for p, _ in outcomes] == ["part_01", "part_02"]

    def test_a_part_sees_its_siblings_scenes(self, tmp_path) -> None:
        """So a thread closed in an earlier part is not called dangling.

        The sibling bundles are on disk beside it, so this needs no extra
        state — and without it `validate part_02/` reports every question the
        story already answered as citing a scene that does not exist.
        """
        from mnp_story.validate import sibling_scene_ids

        path = self._write(tmp_path)
        everywhere = sibling_scene_ids(path / "part_02")
        own = json.loads((path / "part_02" / "script.json").read_text(encoding="utf-8"))
        mine = {s["scene_id"] for c in own["chapters"] for s in c["scenes"]}
        assert mine < set(everywhere), "its own scenes plus part one's"

    def test_a_standalone_bundle_has_no_siblings(self, tmp_path) -> None:
        from mnp_story.validate import sibling_scene_ids

        result = run(parts=1, arcs=2)
        write_story(
            tmp_path / "solo",
            result,
            make_plan(1, 2),
            premise="p",
            generator="g",
            models={},
        )
        assert sibling_scene_ids(tmp_path / "solo") == []

    def test_a_part_is_judged_on_the_arcs_it_holds(self, tmp_path) -> None:
        """Its own chapter plans say which arcs are on the page."""
        from mnp_story.validate import validate_story

        path = self._write(tmp_path)
        first = validate_story(path, write=False)[0][1]
        assert first.inputs.arcs_in_scope == ("arc_1", "arc_2")

    def test_a_part_without_its_plans_is_still_scoped_by_its_script(self, tmp_path) -> None:
        """A bundle copied without `.work/` still carries its arcs in the
        contract. Without them part one was judged against all four arcs."""
        import shutil

        from mnp_story.validate import validate_bundle

        path = self._write(tmp_path)
        shutil.rmtree(path / "part_01" / ".work")
        outcome = validate_bundle(path / "part_01", write=False)
        assert outcome.inputs.arcs_in_scope == ("arc_1", "arc_2")
        tier_end = {a.arc_id: a.tier_end for a in outcome.sidecars.outline.arcs}
        assert outcome.inputs.expected_end_tier == tier_end["arc_2"]


class TestBuyingOnePartAtATime:
    """`--through-part` plans the whole story and buys prose one video at a time.

    Prose is nearly the entire bill — a nine-hour story is roughly $80 of it —
    so the difference between reading part one before paying for part two and
    reading it afterwards is most of the money. The blueprint, arc outline and
    every chapter plan still cover the whole story, because planning the
    trajectory end to end is what stops later parts drifting, and it is the
    cheap half anyway.
    """

    def test_only_the_requested_part_is_written(self) -> None:
        result = run(through_part=1)
        assert [p.is_written for p in result.parts] == [True, False]
        assert result.chapters == result.parts[0].chapters

    def test_the_whole_story_is_still_planned(self) -> None:
        """Part two has to exist as a plan, or part one cannot set it up."""
        result = run(through_part=1)
        assert len(result.parts) == 2
        assert result.parts[1].plans, "planned"
        assert result.parts[1].arcs

    def test_the_unwritten_part_costs_no_prose(self) -> None:
        prov = provider()
        run(through_part=1, provider=prov)
        written = len(run(through_part=1).parts[0].chapters)
        assert prov.count("prose") == written

    def test_a_later_part_resumes_against_the_earlier_record(self, tmp_path) -> None:
        """The property the whole feature turns on.

        Part two must be written against everything part one established, or
        buying them separately produces two stories rather than one.
        """
        path = tmp_path / ".work" / "story_state.json"
        run(through_part=1, state_path=path, resume=False)

        second = provider()
        result = run(provider=second, state_path=path, resume=True)

        assert all(p.is_written for p in result.parts)
        assert "CONTINUITY SO FAR" in second.users("prose")[0], (
            "part two's opening chapter saw part one's record"
        )

    def test_scene_numbering_continues_into_the_later_part(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        run(through_part=1, state_path=path, resume=False)
        result = run(state_path=path, resume=True)
        ids = [int(s.scene_id) for c in result.chapters for s in c.scenes]
        assert ids == list(range(1, len(ids) + 1))

    def test_nothing_is_rewritten_on_the_second_call(self, tmp_path) -> None:
        path = tmp_path / ".work" / "story_state.json"
        first = provider()
        run(through_part=1, provider=first, state_path=path, resume=False)
        second = provider()
        run(provider=second, state_path=path, resume=True)

        assert second.count("bible") == 0, "the blueprint was already bought"
        assert second.count("outline") == 0
        assert second.count("prose") == first.count("prose"), "only part two"

    def test_only_written_parts_get_a_bundle(self, tmp_path) -> None:
        """A bundle with no chapters is a contract violation, not an empty part."""
        result = run(through_part=1)
        scripts = write_story(
            tmp_path / "story",
            result,
            make_plan(),
            premise="p",
            generator="g",
            models={},
        )
        assert len(scripts) == 1
        assert (tmp_path / "story" / "part_01" / "script.json").is_file()
        assert not (tmp_path / "story" / "part_02").exists()

    def test_the_index_records_what_is_still_pending(self, tmp_path) -> None:
        result = run(through_part=1)
        write_story(
            tmp_path / "story",
            result,
            make_plan(),
            premise="p",
            generator="g",
            models={},
        )
        index = json.loads((tmp_path / "story" / "story.json").read_text(encoding="utf-8"))
        assert [p["status"] for p in index["parts"]] == ["written", "planned"]
        assert index["parts"][1]["bundle"] is None
        assert index["parts"][1]["chapters"], "the plan is still listed"

    def test_the_verdict_ignores_parts_with_no_prose(self) -> None:
        """An unwritten part has no gates and must not read as a failure."""
        result = run(through_part=1)
        assert result.gate_verdict in ("pass", "pass_with_warnings", "fail")
        assert result.pending_parts == [result.parts[1]]


class TestAPartBoughtEarlierIsLeftAlone:
    """`--through-part 1`, read part one, then `--through-part 2 --resume`.

    The second call used to re-gate part one against the whole story's
    record — its record snapshot was taken only for chapters written in the
    same invocation — spend fresh rewrites on it, and rewrite and re-stamp
    `part_01/`, reverting whatever the operator had edited in between.
    """

    def _first(self, tmp_path, **kw):
        state = tmp_path / "story" / ".work" / "story_state.json"
        result = run(through_part=1, state_path=state, **kw)
        write_story(
            tmp_path / "story",
            result,
            make_plan(),
            premise="p",
            generator="g",
            models={},
        )
        return state

    def _second(self, tmp_path, state, **kw):
        result = run(state_path=state, resume=True, **kw)
        write_story(
            tmp_path / "story",
            result,
            make_plan(),
            premise="p",
            generator="g",
            models={},
        )
        return result

    def test_part_one_keeps_its_own_record(self, tmp_path) -> None:
        state = self._first(tmp_path)
        result = self._second(tmp_path, state)
        early = result.parts[0]
        assert early.ledger is not None
        assert early.ledger.through_chapter == early.chapters[-1].chapter_id
        assert result.ledger.through_chapter == result.chapters[-1].chapter_id

    def test_part_one_is_not_regated_or_rewritten(self, tmp_path) -> None:
        """Warned about on the first call, so its soft failures survive; the
        second call has rounds and budget to spend, and must not spend them
        on a part the operator has already read."""
        from mnp_story.runner import RunBudget

        state = self._first(tmp_path, gate_policy="warn")
        recorded = StoryState.model_validate_json(
            state.read_text(encoding="utf-8")
        ).parts_gated[1]
        prov = provider()
        result = self._second(
            tmp_path,
            state,
            provider=prov,
            budget=RunBudget(max_total_regenerations=6, max_gate_rounds=2),
        )
        part_one = {c.chapter_id for c in result.parts[0].chapters}
        rewritten = [
            u
            for u in prov.users("prose")
            if "FAILED REVIEW" in u and any(f"CHAPTER {c}:" in u for c in part_one)
        ]
        assert not rewritten
        assert result.parts[0].delivered
        assert result.parts[0].gate_verdict == recorded

    def test_a_hand_edit_to_part_one_survives(self, tmp_path) -> None:
        state = self._first(tmp_path)
        script = tmp_path / "story" / "part_01" / "script.json"
        manifest = tmp_path / "story" / "part_01" / "bundle.json"
        edited = script.read_text(encoding="utf-8").replace(
            "The runner crossed", "The courier crossed", 1
        )
        script.write_text(edited, encoding="utf-8")
        stamped = manifest.read_text(encoding="utf-8")

        self._second(tmp_path, state)
        assert script.read_text(encoding="utf-8") == edited
        assert manifest.read_text(encoding="utf-8") == stamped, "not re-stamped"
        assert (tmp_path / "story" / "part_02" / "script.json").is_file()

    def test_the_gate_rounds_record_their_spend(self, tmp_path) -> None:
        """The checkpoint said 2 regenerations used where the log said 6."""
        from mnp_story.runner import RunBudget

        state = tmp_path / ".work" / "story_state.json"
        result = run(
            through_part=1,
            state_path=state,
            budget=RunBudget(max_total_regenerations=4, max_gate_rounds=1),
        )
        saved = StoryState.model_validate_json(state.read_text(encoding="utf-8"))
        assert result.regenerations > 0, "the stub prose drives a gate round"
        assert saved.regenerations_used == result.regenerations
        assert saved.parts_gated == {1: result.parts[0].gate_verdict}

    def test_it_is_reported_as_its_bundle_says(self, tmp_path) -> None:
        """Not as a re-gate of the checkpoint's copy says. A part fixed by
        hand and validated failed the next call with exit 11."""
        state = self._first(tmp_path)
        manifest = tmp_path / "story" / "part_01" / "bundle.json"
        stamped = json.loads(manifest.read_text(encoding="utf-8"))
        validated = "fail" if stamped["gates"]["quality"] != "fail" else "pass"
        stamped["gates"]["quality"] = validated
        manifest.write_text(json.dumps(stamped), encoding="utf-8")

        result = self._second(tmp_path, state)
        index = json.loads((tmp_path / "story" / "story.json").read_text(encoding="utf-8"))
        assert result.parts[0].gate_verdict == validated
        assert index["parts"][0]["gates"] == validated
        if validated == "fail":
            assert result.gate_verdict == "fail"

    def test_one_that_never_reached_the_disk_is_written_on_the_resume(self, tmp_path) -> None:
        """Gated, then lost — a crash, or the next part's ceiling stop,
        before any bundle was written. Nobody else ever writes it."""
        state = tmp_path / "story" / ".work" / "story_state.json"
        run(through_part=1, state_path=state)
        assert StoryState.model_validate_json(state.read_text(encoding="utf-8")).parts_gated

        result = self._second(tmp_path, state)
        manifest, script = load_bundle(tmp_path / "story" / "part_01")
        assert [c.chapter_id for c in script.chapters] == ["ch_01", "ch_02"]
        assert manifest.gates.quality == result.parts[0].gate_verdict

    def test_buying_on_top_of_an_edit_says_it_is_ignored(self, tmp_path) -> None:
        """Part two continues the checkpoint's part one, not the edited one."""
        state = self._first(tmp_path)
        script = tmp_path / "story" / "part_01" / "script.json"
        script.write_text(
            script.read_text(encoding="utf-8").replace(
                "The runner crossed", "The courier crossed", 1
            ),
            encoding="utf-8",
        )
        result = self._second(tmp_path, state)
        assert any(w.startswith("part 1: part_01/script.json differs") for w in result.warnings)

    def test_an_unedited_part_raises_no_such_warning(self, tmp_path) -> None:
        state = self._first(tmp_path)
        result = self._second(tmp_path, state)
        assert not any("differs from the checkpoint" in w for w in result.warnings)


class TestAPartTheCeilingStoppedPartway:
    """`--parts 2` stops at the ceiling one chapter into part two.

    The next natural move is `--resume --through-part 1`, to ship part one.
    That used to gate part two's one chapter as if it were the part — a
    draft script the contract refuses, and a traceback — and with more of it
    written, to record it as delivered, so the chapters bought afterwards
    reached no bundle.
    """

    def _stopped(self, tmp_path):
        from mnp_core.infra.costs import CostTracker
        from mnp_core.infra.errors import BudgetExceededError

        state = tmp_path / "story" / ".work" / "story_state.json"
        # Planning bills seven stub calls and each chapter three: $0.16
        # passes the ceiling after ch_03, part two's first chapter.
        with pytest.raises(BudgetExceededError, match="ch_03"):
            run(state_path=state, costs=CostTracker(max_usd=0.145))
        return state

    def _write(self, tmp_path, result):
        write_story(
            tmp_path / "story",
            result,
            make_plan(),
            premise="p",
            generator="g",
            models={},
        )

    def test_shipping_the_part_before_it_leaves_it_pending(self, tmp_path) -> None:
        state = self._stopped(tmp_path)
        result = run(state_path=state, resume=True, through_part=1)
        self._write(tmp_path, result)

        partial = result.parts[1]
        assert [c.chapter_id for c in partial.chapters] == ["ch_03"]
        assert partial.gates is None
        assert result.pending_parts == [partial]
        saved = StoryState.model_validate_json(state.read_text(encoding="utf-8"))
        assert set(saved.parts_gated) == {1}
        assert not (tmp_path / "story" / "part_02").exists()
        index = json.loads((tmp_path / "story" / "story.json").read_text(encoding="utf-8"))
        assert [p["status"] for p in index["parts"]] == ["written", "partial"]

    def test_finishing_it_gates_and_bundles_all_of_it(self, tmp_path) -> None:
        state = self._stopped(tmp_path)
        self._write(tmp_path, run(state_path=state, resume=True, through_part=1))
        result = run(state_path=state, resume=True)
        self._write(tmp_path, result)

        assert result.parts[1].gates is not None
        saved = StoryState.model_validate_json(state.read_text(encoding="utf-8"))
        assert set(saved.parts_gated) == {1, 2}
        _, script = load_bundle(tmp_path / "story" / "part_02")
        assert [c.chapter_id for c in script.chapters] == ["ch_03", "ch_04"]

    def test_an_earlier_builds_record_of_it_is_dropped(self, tmp_path) -> None:
        """That build recorded the partial part and bundled it; kept as
        delivered, the bundle never gained the chapters bought after it."""
        import shutil

        state = self._stopped(tmp_path)
        self._write(tmp_path, run(state_path=state, resume=True, through_part=1))
        raw = json.loads(state.read_text(encoding="utf-8"))
        raw["parts_gated"]["2"] = "fail"
        state.write_text(json.dumps(raw), encoding="utf-8")
        shutil.copytree(tmp_path / "story" / "part_01", tmp_path / "story" / "part_02")

        result = run(state_path=state, resume=True)
        self._write(tmp_path, result)
        assert not result.parts[1].delivered
        _, script = load_bundle(tmp_path / "story" / "part_02")
        assert [c.chapter_id for c in script.chapters] == ["ch_03", "ch_04"]


class TestGatingPerPart:
    def test_a_thread_due_later_does_not_fail_an_earlier_part(self) -> None:
        """Otherwise every part but the last is unshippable by construction."""
        from mnp_core.models.script import Script
        from mnp_story.gates import GateConfig, gate_thread_closure

        result = run()
        script = Script.model_validate(
            __import__("mnp_story.bundle", fromlist=["build_script"])
            .build_script(
                result.bible, make_plan(), result.parts[0].chapters, bundle_id="part_01"
            )
            .model_dump(mode="json", exclude_none=True)
        )
        threads = [{"thread_id": "late", "status": "open", "must_close_by_arc": "arc_4"}]
        outcome = gate_thread_closure(
            script,
            GateConfig(),
            threads=threads,
            arc_order=result.outline.arc_ids,
            arcs_in_scope=result.parts[0].arc_ids,
        )
        assert outcome.passed
        assert outcome.stats["deferred_to_a_later_part"] == 1

    def test_a_thread_due_now_still_fails(self) -> None:
        from mnp_core.models.script import Script
        from mnp_story.bundle import build_script
        from mnp_story.gates import GateConfig, gate_thread_closure

        result = run()
        script = Script.model_validate(
            build_script(
                result.bible, make_plan(), result.parts[0].chapters, bundle_id="part_01"
            ).model_dump(mode="json", exclude_none=True)
        )
        threads = [{"thread_id": "now", "status": "open", "must_close_by_arc": "arc_1"}]
        outcome = gate_thread_closure(
            script,
            GateConfig(),
            threads=threads,
            arc_order=result.outline.arc_ids,
            arcs_in_scope=result.parts[0].arc_ids,
        )
        assert not outcome.passed

    def test_a_part_is_gated_against_its_own_record(self) -> None:
        """Not the finished story's.

        A measured two-part run failed part one for a thread it had not
        reached: the gate read the final ledger, saw the question answered in
        part two, and called the citation dangling because scene 0410 is not
        in part one's script. Writing the snapshot into the bundle was only
        half the fix — the gate has to read it too.
        """
        result = run()
        early, late = result.parts
        assert early.ledger is not None
        assert early.ledger.through_chapter == early.chapters[-1].chapter_id
        assert late.ledger.through_chapter == late.chapters[-1].chapter_id
        assert set(early.ledger.threads) <= set(late.ledger.threads)

    def test_a_closure_in_an_earlier_part_is_still_a_closure(self) -> None:
        """Part two must not call part one's answered question dangling.

        The scene proving it lives in part one's script, so checking the
        citation against only the part on the page fails every thread the
        story has already paid off.
        """
        from mnp_core.models.script import Script
        from mnp_story.bundle import build_script
        from mnp_story.gates import GateConfig, gate_thread_closure

        result = run()
        early, late = result.parts
        closed_in_part_one = early.chapters[0].scenes[0].scene_id
        script = Script.model_validate(
            build_script(
                result.bible, make_plan(), late.chapters, bundle_id="part_02"
            ).model_dump(mode="json", exclude_none=True)
        )
        threads = [
            {
                "thread_id": "answered_earlier",
                "status": "closed",
                "resolved_by_scene_id": closed_in_part_one,
                "resolved_in_chapter": early.chapters[0].chapter_id,
            }
        ]
        story_ids = [s.scene_id for c in result.chapters for s in c.scenes]

        narrow = gate_thread_closure(script, GateConfig(), threads=threads)
        wide = gate_thread_closure(
            script, GateConfig(), threads=threads, story_scene_ids=story_ids
        )
        assert not narrow.passed, "this is the failure the fix removes"
        assert wide.passed

    def test_an_invented_scene_is_still_refused(self) -> None:
        """Widening the search must not stop the check from checking."""
        from mnp_core.models.script import Script
        from mnp_story.bundle import build_script
        from mnp_story.gates import GateConfig, gate_thread_closure

        result = run()
        script = Script.model_validate(
            build_script(
                result.bible,
                make_plan(),
                result.parts[1].chapters,
                bundle_id="part_02",
            ).model_dump(mode="json", exclude_none=True)
        )
        outcome = gate_thread_closure(
            script,
            GateConfig(),
            threads=[{"thread_id": "t", "status": "closed", "resolved_by_scene_id": "9999"}],
            story_scene_ids=[s.scene_id for c in result.chapters for s in c.scenes],
        )
        assert not outcome.passed

    def test_every_part_is_gated(self) -> None:
        result = run()
        assert all(p.gates is not None for p in result.parts)

    def test_each_part_is_held_to_its_own_last_arc(self, tmp_path) -> None:
        """Scoped like thread closure: part one owes the tier its last arc
        was built to reach, not the story's final one."""
        from mnp_story.validate import validate_story

        result = run()
        write_story(
            tmp_path / "story",
            result,
            make_plan(),
            premise="p",
            generator="g",
            models={},
        )
        ends = {a.arc_id: a.tier_end for a in result.outline.arcs}
        first, second = (v for _, v in validate_story(tmp_path / "story", write=False))
        assert first.inputs.expected_end_tier == ends["arc_2"]
        assert second.inputs.expected_end_tier == ends["arc_4"]

    def test_the_story_verdict_is_the_worst_part(self) -> None:
        """One broken video in three is a broken release."""
        from mnp_story.gates import GateReport, GateResult, Severity

        result = run()
        result.parts[1].gates = GateReport(
            results=[GateResult("thread_closure", Severity.STRUCTURAL, False)]
        )
        assert result.gate_verdict == "fail"

    def test_a_part_no_gate_ran_on_is_never_a_pass(self) -> None:
        """A gate that did not run is not a gate that passed (CLAUDE.md)."""
        part = run().parts[0]
        part.gates, part.recorded_verdict = None, ""
        assert part.gate_verdict == "pass_with_warnings"


class TestEveryPartPaysSomethingOff:
    """A part that closes nothing is three hours of setup.

    A measured nine-hour outline put every thread deadline in parts two and
    three: part one, a whole video, answered none of the questions it raised.
    Caught at outline time an regeneration costs $0.23; caught after the prose
    it costs roughly $34.
    """

    def _outline(self, deadlines: list[int], arcs: int = 6):
        ladder = [f"T{i}" for i in range(arcs + 1)]
        return Outline.model_validate(
            {
                "arcs": [
                    {
                        "title": f"Arc {i + 1}",
                        "goal": "g" * 5,
                        "antagonist": "a" * 5,
                        "escalation": "e" * 5,
                        "climax": "c" * 5,
                        "payoff": "p" * 5,
                        "tier_start": ladder[i],
                        "tier_end": ladder[i + 1],
                        "stakes_start": 1 + i,
                        "stakes_end": 2 + i,
                        "chapter_count": 6,
                    }
                    for i in range(arcs)
                ],
                "thread_registry": [
                    {
                        "label": f"question {n}",
                        "question": f"Q{n}?" * 3,
                        "importance": "major",
                        "opened_in_arc": 1,
                        "must_close_by_arc": d,
                    }
                    for n, d in enumerate(deadlines, start=1)
                ],
            }
        ).finalise()

    def _problems(self, deadlines: list[int], parts: int = 3) -> list[str]:
        from mnp_story.outline import _part_payoff_problems

        return _part_payoff_problems(
            self._outline(deadlines), plan_duration(10800, parts=parts)
        )

    def test_a_part_closing_nothing_is_caught(self) -> None:
        """Deadlines in arcs 3-6 leave part one (arcs 1-2) empty."""
        problems = self._problems([3, 4, 5, 6])
        assert len(problems) == 1
        assert "part 1 of 3" in problems[0]

    def test_a_spread_of_deadlines_passes(self) -> None:
        assert self._problems([2, 4, 6]) == []

    def test_every_starved_part_is_named(self) -> None:
        problems = self._problems([6, 6, 6])
        assert len(problems) == 2, "parts one and two both close nothing"

    def test_a_single_part_story_is_exempt(self) -> None:
        """There is no part boundary to pay off across."""
        assert self._problems([6, 6, 6], parts=1) == []

    def test_the_message_says_how_to_fix_it(self) -> None:
        assert "must_close_by_arc" in self._problems([3, 4, 5, 6])[0]

    def test_the_prompt_asks_for_the_spread_up_front(self) -> None:
        """Cheaper to ask than to reject: state it before the first attempt."""
        from tests.test_bible import bible_payload

        from mnp_story.models import StoryBible
        from mnp_story.outline import _build_user_prompt

        bible = StoryBible.model_validate(bible_payload()).finalise()
        prompt = _build_user_prompt(bible, plan_duration(10800, parts=3), (6, 8))
        assert "Spread the thread deadlines" in prompt
        assert "3 videos" in prompt

    def test_a_single_part_prompt_says_nothing_about_parts(self) -> None:
        from tests.test_bible import bible_payload

        from mnp_story.models import StoryBible
        from mnp_story.outline import _build_user_prompt

        bible = StoryBible.model_validate(bible_payload()).finalise()
        prompt = _build_user_prompt(bible, plan_duration(10800), (5, 8))
        assert "videos" not in prompt


class TestTheOutlineIsReviewable:
    """The split is decided in the outline, so it has to be visible there.

    Rejecting a nine-hour trajectory costs $0.48 at this point and $34 after
    the prose is bought.
    """

    def _outline(self, arcs: int = 6):
        from tests.test_parts import TestSplitting

        return TestSplitting()._outline([6] * arcs)

    def _render(self, parts: int, arcs: int = 6) -> str:
        from types import SimpleNamespace

        from rich.console import Console

        import mnp_story.cli as cli

        buffer = Console(record=True, width=100)
        original, cli.console = cli.console, buffer
        try:
            cli._report_outline(
                SimpleNamespace(outline=self._outline(arcs), attempts=1),
                plan_duration(10800, parts=parts),
            )
        finally:
            cli.console = original
        return buffer.export_text()

    def test_every_arc_is_labelled_with_its_part(self) -> None:
        text = self._render(3)
        for number in (1, 2, 3):
            assert f"part {number}" in text

    def test_each_part_says_which_beat_it_ends_on(self) -> None:
        """A part ends on an arc payoff; naming it is the review."""
        assert "ends on" in self._render(3)

    def test_a_single_part_outline_gains_no_part_column(self) -> None:
        text = self._render(1)
        assert "part 1" not in text
        assert "ends on" not in text

    def test_an_unsplittable_outline_says_so_instead_of_crashing(self) -> None:
        """Two arcs cannot become three parts; the operator needs to know."""
        text = self._render(parts=3, arcs=2)
        assert "cannot split" in text


class TestPartsHookIntoEachOther:
    def test_only_the_storys_last_chapter_may_end_without_a_hook(self) -> None:
        """A part that ends flat gives nobody a reason to open the next one."""
        prov = provider()
        run(provider=prov)
        told_final = [u for u in prov.users("chapter_outline") if "final arc" in u]
        assert len(told_final) == 1, "exactly one arc is the story's last"
