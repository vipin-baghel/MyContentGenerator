"""Two ways the one name matcher (`gates.find_names`) went wrong after the
punctuation fix.

A possessive was stripped from the text but not from the entries, so an entry
that itself holds one — "The Warden's Ember Codex", keyed `the wardens ember
codex` — could never be found: the premise guard, the blueprint gate and the
script gate all passed it written out verbatim (regressions-1).

And matching folds case, so a one-word entry that is also an ordinary word
matched the lowercase noun: the real story's part 2 went from pass to
pass_with_warnings over "slick with weed." In running text a one-word entry
now matches only where the text uses it as a name — capitalised; several
words, titles, the premise and blueprint names are matched in any case
(regressions-2, PRD 6.2.1).

Invented names only (acceptance criterion 21).
"""

from __future__ import annotations

import pytest
from tests.conftest import make_script

from mnp_core.infra.errors import ConfigError
from mnp_story.chapters import _outline_problems
from mnp_story.gates import GateConfig, find_names, gate_name_collision, name_key
from mnp_story.models import Arc, ChapterOutline
from mnp_story.originality import ProtectedNames, check_bible_names, check_premise

CODEX = "The Warden's Ember Codex"
WORD = "Tallow"  # a one-word character entry that is also an ordinary noun


def _script(*, narration=None, image_prompt=None, cliffhanger=None, chapter_title=None):
    script = make_script()
    payload = script.model_dump(mode="json")
    chapter = payload["chapters"][1]
    if chapter_title is not None:
        chapter["title"] = chapter_title
    if cliffhanger is not None:
        chapter["cliffhanger"] = cliffhanger
    if narration is not None:
        chapter["scenes"][2]["narration"] = narration
    if image_prompt is not None:
        chapter["scenes"][2]["image_prompt"] = image_prompt
    return type(script).model_validate(payload)


def _keys(*entries: str) -> frozenset[str]:
    return frozenset(name_key(e) for e in entries)


def _arc() -> Arc:
    arc = Arc(
        title="The Nested Gate",
        goal="Survive the dungeon",
        antagonist="The statues",
        escalation="A routine clear becomes a trap",
        climax="He accepts the contract",
        payoff="He walks out re-ranked",
        tier_start="E",
        tier_end="C",
        stakes_start=2,
        stakes_end=5,
        chapter_count=1,
    )
    arc.arc_id = "arc_1"
    return arc


def _plan(*, title="Chapter 1", cliffhanger="Someone says his name") -> ChapterOutline:
    return ChapterOutline.model_validate(
        {
            "chapters": [
                {
                    "title": title,
                    "summary": "Something changes and it costs him.",
                    "beats": ["a", "b", "c"],
                    "cliffhanger": cliffhanger,
                    "characters_present": ["Noh Kiyan"],
                    "tier_at_chapter": "E",
                }
            ]
        }
    )


class TestAnEntryWithAPossessive:
    def test_find_names_finds_it_as_written(self) -> None:
        assert find_names("They opened The Warden's Ember Codex at dusk", _keys(CODEX)) == [
            "the wardens ember codex"
        ]

    def test_a_possessive_after_a_name_still_names_it(self) -> None:
        assert find_names("Kael Ashborne's blade", _keys("Kael Ashborne")) == ["kael ashborne"]

    def test_the_allowlist_still_clears_both_spellings(self) -> None:
        allowed = _keys("Kael Ashborne")
        assert find_names("Kael Ashborne's blade", _keys("Kael Ashborne"), allowed) == []

    def test_the_premise_guard_refuses_it(self) -> None:
        with pytest.raises(ConfigError):
            check_premise(
                f"a monk finds {CODEX} in a well and reads it aloud",
                ProtectedNames(entries=(CODEX,)),
            )

    def test_the_blueprint_gate_catches_it(self) -> None:
        collision = check_bible_names([CODEX], ProtectedNames(entries=(CODEX,)))
        assert collision.collisions == ["the wardens ember codex"]

    def test_the_script_gate_catches_it(self) -> None:
        script = _script(narration=f"She read from {CODEX} until the lamp died.")
        result = gate_name_collision(script, GateConfig(protected_names=(CODEX,)))
        assert not result.passed
        assert "the wardens ember codex" in result.findings[0].message

    def test_the_chapter_plan_check_catches_it(self) -> None:
        problems = _outline_problems(
            _plan(title=CODEX), _arc(), is_final_arc=True, protected=_keys(CODEX)
        )
        assert any("the wardens ember codex" in p for p in problems)


class TestAOneWordEntryInRunningText:
    def gate(self, **where):
        return gate_name_collision(_script(**where), GateConfig(protected_names=(WORD,)))

    def test_the_lowercase_noun_is_not_a_hit(self) -> None:
        assert self.gate(narration="A heel found a loose stone slick with tallow.").passed
        assert self.gate(image_prompt="a tallow-slick stone, low light").passed
        assert self.gate(cliffhanger="the tallow fell").passed

    def test_the_name_mid_sentence_is(self) -> None:
        result = self.gate(narration="They followed Tallow into the dark.")
        assert not result.passed

    def test_the_name_at_a_sentence_start_is(self) -> None:
        """Deliberately: a regurgitated name mentioned once is often exactly
        that, and a rare soft false positive is the cheaper mistake."""
        assert not self.gate(narration="Tallow fell from the grate.").passed

    def test_a_possessive_name_is(self) -> None:
        assert not self.gate(image_prompt="Tallow's lantern on the pier").passed

    def test_a_cliffhanger_name_is(self) -> None:
        assert not self.gate(cliffhanger="Then Tallow opened the door").passed

    def test_titles_are_matched_in_any_case(self) -> None:
        assert not self.gate(chapter_title="the tallow road").passed

    def test_several_words_are_matched_in_any_case(self) -> None:
        result = gate_name_collision(
            _script(narration="and kael ashborne walked on"),
            GateConfig(protected_names=("Kael Ashborne",)),
        )
        assert not result.passed

    def test_the_plan_check_follows_the_same_rule(self) -> None:
        keys = _keys(WORD)
        lower = _outline_problems(_plan(cliffhanger="the tallow fell"), _arc(), protected=keys)
        named = _outline_problems(
            _plan(cliffhanger="Then Tallow opened the door"), _arc(), protected=keys
        )
        titled = _outline_problems(_plan(title="the tallow road"), _arc(), protected=keys)
        assert not any("tallow" in p for p in lower)
        assert any("tallow" in p for p in named)
        assert any("tallow" in p for p in titled)

    def test_a_lowercase_premise_is_still_refused(self) -> None:
        with pytest.raises(ConfigError):
            check_premise(
                "a lamplighter befriends tallow, a ghost of the old quay",
                ProtectedNames(entries=(WORD,)),
            )

    def test_blueprint_names_are_matched_in_any_case(self) -> None:
        assert check_bible_names(["tallow"], ProtectedNames(entries=(WORD,))).collisions == [
            "tallow"
        ]
