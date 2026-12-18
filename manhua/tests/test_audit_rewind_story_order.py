"""`mnp-story audit` of a later part rewinds by the story, not by the part.

A part's `continuity.json` holds the story from its first chapter, and chapter
ids run through every part. The rewind that decides what an audited chapter is
checked against used to take "earlier" from the part's own script, so part
two's first chapter was audited as the story's opening and everything part one
established was invisible (story-bundle-2, story-run-11). And character states
and set pieces, which carry no chapter, were shown as the story ended — chapter
two read against chapter five's injuries (story-run-12).

Offline: the audit calls go to a stub.
"""

from __future__ import annotations

import json

from tests.test_parts import make_plan, spread_deadlines
from tests.test_recheck import NO_WAIT, StubAuditor
from tests.test_runner import chapter_plans, full_provider, outline_payload, prose

from mnp_core.infra.costs import CostTracker
from mnp_story.bundle import write_story
from mnp_story.gates import GateConfig
from mnp_story.ledger import Ledger
from mnp_story.originality import ProtectedNames
from mnp_story.recheck import STATES_OMITTED, _record_before, audit_bundle
from mnp_story.runner import RunBudget, StoryRunner

CLEAN = {"contradictions": [], "continuity_warnings": []}


def _ledger(n: int, **extra) -> dict:
    return {"protagonist_tier": "", "established_facts": [f"Fact from chapter {n}"], **extra}


LEDGERS = [
    _ledger(
        1,
        character_states=[{"name": "Noh Kiyan", "injuries": ["a cut hand"]}],
        set_pieces=["the flooded stairwell"],
    ),
    _ledger(
        2,
        threads=[
            {"label": "question for part 1", "status": "closed", "resolved_by_scene_id": "0012"}
        ],
    ),
    _ledger(
        3,
        character_states=[{"name": "Noh Kiyan", "injuries": ["a broken rib"]}],
        set_pieces=["the collapsing bridge"],
    ),
    _ledger(
        4,
        character_states=[{"name": "Noh Kiyan", "injuries": ["a burned palm"]}],
        set_pieces=["the last lantern"],
    ),
]


def _story(tmp_path, *, checkpoint: bool = True):
    root = tmp_path / "saga"
    provider = full_provider(
        outline=[spread_deadlines(outline_payload(arcs=4, chapters_per_arc=1), 2)],
        chapter_outline=[chapter_plans()],
        prose=[prose()],
        ledger=list(LEDGERS),
    )
    result = StoryRunner(
        provider=provider,
        plan=make_plan(2, 4),
        costs=CostTracker(),
        retry=NO_WAIT,
        budget=RunBudget(max_gate_rounds=0),
        gate_config=GateConfig(),
        protected=ProtectedNames(entries=("Emberfall Saga",)),
        arcs_range=(4, 4),
        state_path=root / ".work" / "story_state.json" if checkpoint else None,
    ).run("premise", run_audit=False)
    write_story(root, result, make_plan(2, 4), premise="p", generator="g", models={})
    return root


def _part(root, n: int):
    from mnp_core.models.bundle import load_bundle

    path = root / f"part_{n:02d}"
    _, script = load_bundle(path, require_validated=False)
    ledger = Ledger.model_validate_json((path / "continuity.json").read_text("utf-8"))
    return path, script, ledger


def _chapter(script, chapter_id):
    return next(c for c in script.chapters if c.chapter_id == chapter_id)


class TestALaterPartSeesTheEarlierOnes:
    def test_the_first_chapter_of_part_two_is_not_the_opening(self, tmp_path) -> None:
        _, script, ledger = _part(_story(tmp_path), 2)
        first = script.chapters[0]
        record = _record_before(ledger, first, script)
        assert record, "part two's first chapter was audited against an empty record"
        assert "Fact from chapter 1" in record and "Fact from chapter 2" in record
        assert f"Through {'ch_02'}." in record
        assert "Fact from chapter 3" not in record, "its own claims are not in its record"

    def test_the_tier_is_the_previous_chapters_even_across_a_part(self, tmp_path) -> None:
        _, script, ledger = _part(_story(tmp_path), 2)
        record = _record_before(ledger, script.chapters[0], script)
        held = ledger.chapter_tiers["ch_02"]
        assert f"Protagonist tier: {held}." in record

    def test_a_question_part_one_answered_stays_answered(self, tmp_path) -> None:
        _, script, ledger = _part(_story(tmp_path), 2)
        record = _record_before(ledger, _chapter(script, "ch_04"), script)
        assert "What does part 1 finally answer?" not in record
        assert "Fact from chapter 3" in record, "the part's own earlier chapter too"

    def test_the_audit_prompt_carries_part_one(self, tmp_path) -> None:
        path, _, _ = _part(_story(tmp_path), 2)
        auditor = StubAuditor(CLEAN)
        audit_bundle(path, provider=auditor, model="m", retry=NO_WAIT, chapters=["ch_03"])
        prompt = auditor.calls[0]["user"]
        assert "this is the opening chapter" not in prompt
        assert "Fact from chapter 1" in prompt


class TestUnattributedStateIsRewoundOrLeftOut:
    def test_with_the_checkpoint_states_are_as_they_stood(self, tmp_path) -> None:
        path, _, _ = _part(_story(tmp_path), 2)
        auditor = StubAuditor(CLEAN)
        audit_bundle(path, provider=auditor, model="m", retry=NO_WAIT, chapters=["ch_04"])
        prompt = auditor.calls[0]["user"]
        assert "a cut hand" in prompt, "part one's injury stands"
        assert "a broken rib" in prompt, "and the previous chapter's"
        assert "the flooded stairwell" in prompt and "the collapsing bridge" in prompt
        assert "a burned palm" not in prompt, "its own injury is not yet"
        assert "the last lantern" not in prompt

    def test_an_earlier_chapter_does_not_see_a_later_one(self, tmp_path) -> None:
        path, _, _ = _part(_story(tmp_path), 2)
        auditor = StubAuditor(CLEAN)
        audit_bundle(path, provider=auditor, model="m", retry=NO_WAIT, chapters=["ch_03"])
        prompt = auditor.calls[0]["user"]
        assert "a cut hand" in prompt
        assert "a broken rib" not in prompt and "a burned palm" not in prompt

    def test_the_stored_record_would_have_leaked_the_later_injury(self, tmp_path) -> None:
        """The defect: part two's stored record holds the story's end."""
        _, _, ledger = _part(_story(tmp_path), 2)
        assert "a burned palm" in ledger.render()

    def test_without_the_checkpoint_they_are_omitted_and_it_says_so(self, tmp_path) -> None:
        root = _story(tmp_path, checkpoint=False)
        path, _, _ = _part(root, 2)
        auditor = StubAuditor(CLEAN)
        audit_bundle(path, provider=auditor, model="m", retry=NO_WAIT, chapters=["ch_04"])
        prompt = auditor.calls[0]["user"]
        assert "a burned palm" not in prompt
        assert "the last lantern" not in prompt
        assert STATES_OMITTED in prompt

    def test_an_unreadable_checkpoint_falls_back_to_omitting(self, tmp_path) -> None:
        root = _story(tmp_path)
        (root / ".work" / "story_state.json").write_text("{ nope", encoding="utf-8")
        path, _, _ = _part(root, 2)
        auditor = StubAuditor(CLEAN)
        audit_bundle(path, provider=auditor, model="m", retry=NO_WAIT, chapters=["ch_03"])
        assert STATES_OMITTED in auditor.calls[0]["user"]


class TestTheAuditAlsoRunsTheGates:
    """PRD 11.2: "the consistency audit and quality gates"; report only."""

    def test_the_gates_are_reported(self, tmp_path) -> None:
        path, _, _ = _part(_story(tmp_path), 1)
        outcome = audit_bundle(
            path, provider=StubAuditor(CLEAN), model="m", retry=NO_WAIT, chapters=["ch_01"]
        )
        assert outcome.gates is not None
        assert {g.name for g in outcome.gates.gates.results} >= {"repetition", "duration"}

    def test_nothing_is_re_stamped(self, tmp_path) -> None:
        path, _, _ = _part(_story(tmp_path), 1)
        before = {p.name: p.read_bytes() for p in path.iterdir() if p.is_file()}
        audit_bundle(
            path, provider=StubAuditor(CLEAN), model="m", retry=NO_WAIT, chapters=["ch_01"]
        )
        after = {p.name: p.read_bytes() for p in path.iterdir() if p.is_file()}
        assert before == after

    def test_the_json_payload_carries_them(self, tmp_path, monkeypatch) -> None:
        from typer.testing import CliRunner

        from mnp_story import cli

        path, _, _ = _part(_story(tmp_path), 1)
        monkeypatch.setattr(cli, "_backend", lambda *a, **k: StubAuditor(CLEAN))
        result = CliRunner().invoke(
            cli.app, ["audit", str(path), "--chapters", "ch_01", "--json", "--yes"]
        )
        payload = json.loads(result.stdout)
        assert payload["verdict"] == "clean"
        assert payload["gates"]["verdict"] in ("pass", "pass_with_warnings", "fail")
        assert "not_checked" in payload["gates"]
