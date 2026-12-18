"""`mnp-story audit` — re-running the consistency audit on a finished bundle.

`validate` re-runs the deterministic gates for free. This costs a model call
per chapter, and it buys the one thing the gates cannot give you: whether the
line you just rewrote by hand contradicts something four chapters back.

Two properties carry it.

* **It never regenerates.** The runner's audit loop rewrites a chapter when it
  finds a contradiction. An operator re-checking their own edit wants to be
  told what is wrong, not to have the edit overwritten.
* **Each chapter is judged against the record as it stood *before* it.**
  Auditing a chapter against a record that already contains its own claims
  means nothing ever contradicts.
"""

from __future__ import annotations

import pytest
from tests.test_runner import full_provider, make_plan, outline_payload, runner

from mnp_core.infra.costs import CostTracker
from mnp_core.infra.errors import BundleError
from mnp_core.infra.retry import RetryConfig
from mnp_story.bundle import write_bundle
from mnp_story.recheck import audit_bundle

NO_WAIT = RetryConfig(max_attempts=1, initial_wait_s=0, max_wait_s=0, jitter_s=0)

CLEAN = {"contradictions": [], "continuity_warnings": []}
DIRTY = {
    "contradictions": [
        {
            "severity": "major",
            "scene_id": "0002",
            "claim": "A dead character speaks",
            "conflicts_with": "They died last chapter",
            "suggested_fix": "Use someone alive",
        }
    ],
    "continuity_warnings": ["a wound stops being mentioned"],
}


class StubAuditor:
    """Answers every audit call from one queued payload."""

    name = "stub"

    def __init__(self, *payloads) -> None:
        self.queue = list(payloads)
        self.calls: list[dict] = []

    def complete_json(self, *, system, user, schema, model, **kw):
        from mnp_core.models.results import LLMResult, Usage

        self.calls.append({"user": user})
        payload = self.queue.pop(0) if len(self.queue) > 1 else self.queue[0]
        return LLMResult(
            data=payload,
            usage=Usage(input_tokens=5, output_tokens=5, cost_usd=0.34, model=model),
        )


@pytest.fixture
def bundle(tmp_path):
    from tests.test_validate import CLOSES_THE_THREAD

    # Each chapter establishes a distinct fact, so the wind-back is
    # observable: chapter two must see chapter one's and not its own.
    provider = full_provider(
        outline=[outline_payload(arcs=2)],
        ledger=[
            {**CLOSES_THE_THREAD, "established_facts": ["Gates reopen larger"]},
            {"protagonist_tier": "D", "established_facts": ["The causeway floods"]},
        ],
    )
    result = runner(provider).run("premise")
    path = tmp_path / "bundle"
    write_bundle(
        path,
        result,
        make_plan(2),
        premise="p",
        generator="g",
        models={},
    )
    return path


def audit(path, *payloads, **kw):
    provider = StubAuditor(*payloads or (CLEAN,))
    outcome = audit_bundle(
        path,
        provider=provider,
        model="m",
        costs=CostTracker(),
        retry=NO_WAIT,
        **kw,
    )
    return provider, outcome


class TestWhatItChecks:
    def test_every_chapter_is_audited(self, bundle) -> None:
        provider, outcome = audit(bundle)
        assert len(outcome.reports) == len(outcome.script.chapters)
        assert len(provider.calls) == len(outcome.reports)

    def test_a_single_chapter_can_be_re_checked(self, bundle) -> None:
        """After editing one chapter, paying for ten audits is waste."""
        provider, outcome = audit(bundle, CLEAN, chapters=["ch_02"])
        assert list(outcome.reports) == ["ch_02"]
        assert len(provider.calls) == 1

    def test_an_unknown_chapter_is_refused(self, bundle) -> None:
        with pytest.raises(BundleError, match="no such chapter"):
            audit(bundle, chapters=["ch_99"])

    def test_the_world_rules_reach_the_prompt(self, bundle) -> None:
        """Half of what the audit checks is whether the prose breaks them."""
        provider, _ = audit(bundle)
        assert "WORLD RULES" in provider.calls[0]["user"]


class TestTheRecordIsWoundBack:
    """A chapter judged against a record containing its own claims is not
    judged at all."""

    def test_the_first_chapter_sees_no_prior_facts(self, bundle) -> None:
        provider, _ = audit(bundle)
        assert "opening chapter" in provider.calls[0]["user"]

    def test_a_later_chapter_sees_the_earlier_one(self, bundle) -> None:
        provider, _ = audit(bundle)
        assert "Gates reopen larger" in provider.calls[-1]["user"]

    def test_a_later_chapters_own_facts_are_not_in_its_record(self, bundle) -> None:
        """The whole point: it must not be shown what it is about to say.

        Chapter two established "the causeway floods". Auditing it against a
        record that already contains that means nothing can contradict it.
        """
        provider, outcome = audit(bundle)
        last = outcome.script.chapters[-1].chapter_id
        record = provider.calls[-1]["user"]
        assert f"Through {last}" not in record
        assert "The causeway floods" not in record


class TestDeathIsWoundBackToo:
    """A live run reported a man walking three chapters before he died.

    Death lives in two places — the `deaths` map and `alive=False` on the
    character's state — and `render()` prints "DEAD" from the second.
    Rewinding only the first audited chapter two against a death from
    chapter five, and the model dutifully reported the contradiction. A
    false contradiction is worse than a missed one.
    """

    def _record_for(self, target: str, *, happened_in: str) -> str:
        """The record shown when auditing `target`, given events in `happened_in`.

        Three chapters, because chapter one always gets an empty record —
        nothing is established yet — so it cannot distinguish "wound back"
        from "not there".
        """
        from mnp_core.models.script import Chapter, Scene
        from mnp_story.ledger import CharacterState, Ledger
        from mnp_story.models import ThreadState
        from mnp_story.recheck import _record_before

        def chapter(cid, first):
            return Chapter(
                chapter_id=cid,
                title="A Chapter",
                scenes=[
                    Scene(
                        scene_id=f"{first + i:04d}",
                        narration="x " * 20,
                        image_prompt="a figure in fog, low angle",
                    )
                    for i in range(5)
                ],
            )

        chapters = [chapter(f"ch_{n:02d}", 1 + (n - 1) * 5) for n in (1, 2, 3)]
        script = type("S", (), {"chapters": chapters})()
        ledger = Ledger(
            through_chapter="ch_03",
            deaths={"Garrick": happened_in},
            character_states={"Garrick": CharacterState(name="Garrick", alive=False)},
            threads={
                "q": ThreadState(
                    thread_id="q",
                    label="the question",
                    question="Who paid?",
                    status="closed",
                    resolved_in_chapter=happened_in,
                    resolved_by_scene_id="0006",
                )
            },
        )
        found = next(c for c in chapters if c.chapter_id == target)
        return _record_before(ledger, found, script)

    def test_a_death_still_to_come_does_not_appear(self) -> None:
        """The live failure: a man walking three chapters before he died."""
        record = self._record_for("ch_02", happened_in="ch_03")
        assert "DEAD" not in record

    def test_a_death_already_suffered_does_appear(self) -> None:
        """Winding back must not hide a death that has happened."""
        record = self._record_for("ch_03", happened_in="ch_02")
        assert "DEAD" in record

    def test_a_thread_closed_later_reads_as_open(self) -> None:
        """Showing it answered hides a question the chapter still carries."""
        record = self._record_for("ch_02", happened_in="ch_03")
        assert "Who paid?" in record

    def test_a_thread_closed_earlier_stays_closed(self) -> None:
        record = self._record_for("ch_03", happened_in="ch_02")
        assert "Who paid?" not in record

    def test_the_tier_is_the_one_held_at_the_time(self) -> None:
        """Not the story's final rung.

        Auditing chapter two against the tier reached in chapter five invites
        exactly the contradiction the prose does not contain.
        """
        from mnp_core.models.script import Chapter, Scene
        from mnp_story.ledger import Ledger
        from mnp_story.recheck import _record_before

        chapters = [
            Chapter(
                chapter_id=f"ch_{n:02d}",
                title="A Chapter",
                scenes=[
                    Scene(
                        scene_id=f"{(n - 1) * 5 + i:04d}",
                        narration="x " * 20,
                        image_prompt="a figure in fog, low angle",
                    )
                    for i in range(1, 6)
                ],
            )
            for n in (1, 2, 3)
        ]
        script = type("S", (), {"chapters": chapters})()
        ledger = Ledger(
            through_chapter="ch_03",
            protagonist_tier="Chorus Step",
            chapter_tiers={"ch_01": "Flicker", "ch_02": "Echo", "ch_03": "Chorus Step"},
        )
        record = _record_before(ledger, chapters[2], script)
        assert "Echo" in record, "the rung held after chapter two"
        assert "Chorus Step" not in record


class TestDeathIsAlwaysAttributed:
    """Both representations of death must move together.

    A `CharacterState` arriving with `alive=False` and no matching entry in
    `deaths` is a death with no chapter attached, and one that cannot be
    wound back. A live audit duly reported two of them as corpses walking
    in chapter two.
    """

    def _apply(self, **state):
        from mnp_core.models.script import Chapter, Scene
        from mnp_story.ledger import Ledger
        from mnp_story.models import LedgerUpdate

        chapter = Chapter(
            chapter_id="ch_04",
            title="A Chapter",
            scenes=[
                Scene(
                    scene_id=f"{i:04d}",
                    narration="x " * 20,
                    image_prompt="a figure in fog, low angle",
                )
                for i in range(1, 6)
            ],
        )
        ledger = Ledger()
        ledger.apply(
            LedgerUpdate.model_validate({"protagonist_tier": "E", "character_states": [state]}),
            chapter,
            tier_ladder=["F", "E", "D"],
        )
        return ledger

    def test_a_state_marked_not_alive_records_the_death(self) -> None:
        ledger = self._apply(name="Meret", alive=False)
        assert ledger.deaths == {"Meret": "ch_04"}
        assert ledger.is_dead("Meret")

    def test_a_living_character_records_no_death(self) -> None:
        assert self._apply(name="Meret", alive=True).deaths == {}

    def test_the_attributed_death_can_then_be_wound_back(self) -> None:
        """The whole point: attribution is what makes the rewind possible."""
        from mnp_core.models.script import Chapter, Scene
        from mnp_story.recheck import _record_before

        ledger = self._apply(name="Meret", alive=False)
        earlier = Chapter(
            chapter_id="ch_01",
            title="A Chapter",
            scenes=[
                Scene(
                    scene_id=f"{i:04d}",
                    narration="x " * 20,
                    image_prompt="a figure in fog, low angle",
                )
                for i in range(1, 6)
            ],
        )
        later = Chapter(
            chapter_id="ch_04",
            title="A Chapter",
            scenes=[
                Scene(
                    scene_id=f"{i:04d}",
                    narration="x " * 20,
                    image_prompt="a figure in fog, low angle",
                )
                for i in range(20, 25)
            ],
        )
        script = type("S", (), {"chapters": [earlier, later]})()
        assert "DEAD" not in _record_before(ledger, earlier, script)


class TestItNeverRegenerates:
    def test_a_contradiction_is_reported_not_rewritten(self, bundle) -> None:
        provider, outcome = audit(bundle, DIRTY)
        assert not outcome.clean
        assert outcome.major_count >= 1
        # One call per chapter and no more: a rewrite would add a prose call,
        # and this provider only answers audits.
        assert len(provider.calls) == len(outcome.script.chapters)

    def test_the_script_is_left_alone(self, bundle) -> None:
        before = (bundle / "script.json").read_text(encoding="utf-8")
        audit(bundle, DIRTY)
        assert (bundle / "script.json").read_text(encoding="utf-8") == before

    def test_flagged_chapters_are_named(self, bundle) -> None:
        _, outcome = audit(bundle, DIRTY)
        assert [cid for cid, _ in outcome.flagged()] == list(outcome.reports)

    def test_warnings_are_counted_separately_from_contradictions(self, bundle) -> None:
        _, outcome = audit(bundle, DIRTY)
        assert outcome.warning_count >= 1


class TestMissingEvidence:
    def test_no_ledger_is_refused_rather_than_audited_against_nothing(self, bundle) -> None:
        (bundle / "continuity.json").unlink()
        with pytest.raises(BundleError, match="no record to audit against"):
            audit(bundle)

    def test_no_bible_is_refused(self, bundle) -> None:
        """The world rules are half the check."""
        (bundle / "story_bible.json").unlink()
        with pytest.raises(BundleError, match="world rules are"):
            audit(bundle)
