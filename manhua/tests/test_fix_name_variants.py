"""Three gaps in the originality gate (PRD 6.2.1, 14.1, AC20).

* Hyphens were read as a space, so "Taemun Varn" was never found in
  "Tae-mun Varn", nor "Tae-mun Talis" in "Taemun Talis" — though the
  normalisation is specified to drop them and PRD 14.1 requires hyphenation
  and spacing variants of an entry to match. Every layer that uses the one
  matcher (`gates.find_names`) is held to it here: the premise, the blueprint's
  names, a chapter plan's title and cliffhanger, and the script gate.
* The blueprint check read only the title, the power system, the cast and the
  tiers. Places and artefacts have no field of their own, so a protected place
  in `world.setting` passed.
* The premise guard refused trope premises: "recap" and "summary" without
  "of", and any "retell".

Invented names only (acceptance criterion 21).
"""

from __future__ import annotations

import pytest
from tests.conftest import make_script
from tests.test_bible import AUDIT_CLEAN, StubProvider, bible_payload, run
from tests.test_name_gate_cases import _arc, _plan

from mnp_core.infra.errors import ConfigError, StoryStructureError
from mnp_story.chapters import _outline_problems
from mnp_story.gates import GateConfig, find_names, gate_name_collision, name_key
from mnp_story.models import StoryBible
from mnp_story.originality import ProtectedNames, check_bible_names, check_premise

VARN = "Taemun Varn"
TALIS = "Tae-mun Talis"
SPIRE = "The Verdigris Spire"
NAMES = ProtectedNames(entries=(VARN, TALIS, SPIRE, "Emberfall Saga", "Ashborne"))


def _keys(*entries: str) -> frozenset[str]:
    return frozenset(name_key(e) for e in entries)


# ---------------------------------------------------------------------------
# 1. hyphenation and spacing variants
# ---------------------------------------------------------------------------


class TestHyphenationVariants:
    @pytest.mark.parametrize(
        "text",
        [
            "Taemun Varn drew his blade",
            "Tae-mun Varn drew his blade",
            "Tae mun Varn drew his blade",
            "Tae Mun Varn drew his blade",
            "Tae-Mun Varn drew his blade",
            "Taemun-Varn drew his blade",
            "Täemun Varn drew his blade",  # diacritic
            "the hall where Tae-mun Varn's banner hung",
            "tae-mun varn drew his blade",  # any case: several words
        ],
    )
    def test_every_spelling_of_an_unhyphenated_entry_matches(self, text: str) -> None:
        assert NAMES.find_in(text) == ["taemun varn"]

    @pytest.mark.parametrize(
        "text",
        [
            "Taemun Talis waited",
            "Tae-mun Talis waited",
            "Tae mun Talis waited",
            "Tae Mun Talis waited",
        ],
    )
    def test_every_spelling_of_a_hyphenated_entry_matches(self, text: str) -> None:
        assert NAMES.find_in(text) == ["taemun talis"]

    @pytest.mark.parametrize(
        "text",
        [
            "Taemun Varn drew his blade",
            "Tae-mun Varn drew his blade",
            "Tae Mun Varn drew his blade",
        ],
    )
    def test_running_text_finds_every_spelling(self, text: str) -> None:
        assert NAMES.find_in(text, proper_nouns=True) == ["taemun varn"]

    def test_a_hyphenated_compound_still_names_its_first_word(self) -> None:
        """Dropping hyphens must not swallow a name into a compound."""
        assert NAMES.find_in("the Ashborne-forged blade", proper_nouns=True) == ["ashborne"]

    def test_a_one_word_entry_matches_its_hyphenated_spelling(self) -> None:
        names = ProtectedNames(entries=("Seoran",))
        assert names.find_in("Seo-ran smiled.", proper_nouns=True) == ["seoran"]
        assert names.find_in("Seo Ran smiled.", proper_nouns=True) == ["seoran"]
        assert names.find_in("a seo-ran") == ["seoran"]  # any case outside prose

    def test_an_allowlisted_entry_is_cleared_in_every_spelling(self) -> None:
        names = ProtectedNames(entries=(VARN,), allowlist=("Tae-mun Varn",))
        for text in ("Taemun Varn", "Tae-mun Varn", "Tae Mun Varn"):
            assert names.find_in(text) == []


class TestNoFalsePositives:
    @pytest.mark.parametrize(
        "text",
        [
            "she climbed the spire alone",
            "a verdigris stain on the gate",
            "Varn is a common surname here",
            "Tae waited by the door",
            "the lantern they called Mun",
        ],
    )
    def test_a_generic_word_inside_a_protected_phrase_does_not_match(self, text: str) -> None:
        assert NAMES.find_in(text) == []
        assert NAMES.find_in(text, proper_nouns=True) == []

    def test_no_substring_matches(self) -> None:
        assert NAMES.find_in("Ashborneville and Taemunvarnish") == []

    def test_lowercase_words_in_running_text_are_not_joined_into_a_name(self) -> None:
        """ "ash borne on the wind" is two ordinary words, not "Ashborne"."""
        assert NAMES.find_in("ash borne on the wind", proper_nouns=True) == []

    def test_a_one_letter_prefix_is_not_a_hyphenation_variant(self) -> None:
        """ "F-rank" is not "Frank"; genre text is full of letter ranks."""
        names = ProtectedNames(entries=("Frank",))
        assert names.find_in("an F-rank hunter") == []
        assert names.find_in("an F Rank hunter") == []
        assert names.find_in("Frank arrived") == ["frank"]


class TestEveryLayerReadsTheVariants:
    def test_the_premise_guard(self) -> None:
        with pytest.raises(ConfigError, match="taemun varn"):
            check_premise("a young fighter meets Tae-mun Varn", NAMES)
        with pytest.raises(ConfigError, match="taemun talis"):
            check_premise("a young fighter meets Taemun Talis", NAMES)

    def test_the_bible_names(self) -> None:
        collision = check_bible_names(["Tae Mun Varn", "Noh Kiyan"], NAMES)
        assert collision.collisions == ["taemun varn"]

    def test_the_script_gate(self) -> None:
        script = make_script()
        payload = script.model_dump(mode="json")
        payload["chapters"][1]["scenes"][0]["narration"] = (
            "Tae-mun Varn stepped out of the rain and said nothing at all to anyone."
        )
        payload["chapters"][0]["title"] = "The Taemun Talis Gambit"
        scripted = type(script).model_validate(payload)
        result = gate_name_collision(scripted, GateConfig(protected_names=(VARN, TALIS)))
        assert not result.passed
        assert result.stats["_phrases"] == ["taemun talis", "taemun varn"]

    def test_the_script_gate_reads_a_cast_name_in_any_spelling(self) -> None:
        script = make_script()
        payload = script.model_dump(mode="json")
        payload["characters"][0]["name"] = "Tae Mun Varn"
        scripted = type(script).model_validate(payload)
        result = gate_name_collision(scripted, GateConfig(protected_names=(VARN,)))
        assert any("cast member" in f.message for f in result.findings)

    def test_the_chapter_plan(self) -> None:
        for title, cliffhanger, where in (
            ("Chapter 1", "Tae-mun Varn says his name", "cliffhanger"),
            ("The Tae Mun Varn Gambit", "Someone says his name", "title"),
        ):
            plans = _plan(title=title, cliffhanger=cliffhanger)
            problems = _outline_problems(plans, _arc(), protected=_keys(VARN))
            assert any("'taemun varn'" in p and where in p for p in problems), problems

    def test_find_names_returns_the_entry_not_the_text(self) -> None:
        assert find_names("Tae Mun Varn", _keys(VARN)) == ["taemun varn"]


# ---------------------------------------------------------------------------
# 2. the blueprint's prose fields
# ---------------------------------------------------------------------------


def _with(**changes) -> dict:
    payload = bible_payload()
    for path, value in changes.items():
        node = payload
        *parents, leaf = path.split("__")
        for key in parents:
            node = node[int(key)] if key.isdigit() else node[key]
        node[leaf] = value
    return payload


class TestBibleProseIsChecked:
    @pytest.mark.parametrize(
        ("field", "value"),
        [
            ("world__setting", "A drowned city ruled from The Verdigris Spire"),
            ("world__rules", ["No one climbs The Verdigris Spire and returns"]),
            ("logline", "A courier carries a key to The Verdigris Spire and back."),
            ("hook", "The Verdigris Spire rang once at midnight. Nobody had touched it."),
            ("central_conflict", "Whoever holds The Verdigris Spire holds the tides."),
            ("power_system__cost_of_power", "Each rank is paid for at The Verdigris Spire"),
            ("characters__0__want", "To reach The Verdigris Spire before winter"),
        ],
    )
    def test_a_protected_place_in_any_prose_field_collides(self, field, value) -> None:
        bible = StoryBible.model_validate(_with(**{field: value})).finalise()
        assert check_bible_names(bible.proper_nouns(), NAMES).clean  # names alone miss it
        collision = check_bible_names(
            bible.proper_nouns(), NAMES, running_text=bible.running_text()
        )
        assert collision.collisions == ["the verdigris spire"]

    def test_prose_is_held_to_proper_nouns(self) -> None:
        """A one-word entry in prose matches only where it is written as a name."""
        names = ProtectedNames(entries=("Tallow",))
        bible = StoryBible.model_validate(
            _with(world__setting="A city lit by tallow candles and gaslight")
        ).finalise()
        assert check_bible_names(bible.proper_nouns(), names, bible.running_text()).clean
        bible = StoryBible.model_validate(
            _with(world__setting="A city ruled from the towers of Tallow")
        ).finalise()
        assert not check_bible_names(bible.proper_nouns(), names, bible.running_text()).clean

    def test_style_strings_are_not_checked(self) -> None:
        """PRD 6.2.1: the name gate is deliberately not applied to style."""
        bible = StoryBible.model_validate(
            _with(world__visual_identity="verdigris light, The Verdigris Spire palette")
        ).finalise()
        assert check_bible_names(bible.proper_nouns(), NAMES, bible.running_text()).clean

    def test_the_trope_bible_is_clean(self) -> None:
        bible = StoryBible.model_validate(bible_payload()).finalise()
        assert check_bible_names(bible.proper_nouns(), NAMES, bible.running_text()).clean

    def test_a_hit_in_the_setting_rerolls_the_bible_with_a_ban_list(self) -> None:
        colliding = _with(world__setting="A drowned city ruled from The Verdigris Spire")
        provider = StubProvider(colliding, bible_payload(), AUDIT_CLEAN)
        result = run(provider, protected=NAMES)
        assert result.attempts == 2
        assert "FORBIDDEN NAMES" in provider.calls[1]["user"]
        assert "the verdigris spire" in provider.calls[1]["user"]

    def test_a_persistent_hit_in_the_setting_fails_the_run(self) -> None:
        colliding = _with(hook="The Verdigris Spire rang once at midnight.")
        provider = StubProvider(colliding, dict(colliding), dict(colliding))
        with pytest.raises(StoryStructureError, match="the verdigris spire"):
            run(provider, protected=NAMES, max_regenerations=2)


# ---------------------------------------------------------------------------
# 3. the premise guard's intent patterns
# ---------------------------------------------------------------------------

EMPTY = ProtectedNames()


class TestPremiseGuardPatterns:
    @pytest.mark.parametrize(
        "premise",
        [
            "a bard who can retell any story into reality",
            "a spy who must recap every mission to a ghost",
            "a scribe whose summary decides who lives",
            "a soldier who survives a summary execution and returns for the officers",
            "a ghost who recaps the day's events to the living each night",
            "a chronicler who summarises battles before they happen",
            "a storyteller whose retellings change the past",
        ],
    )
    def test_trope_premises_using_the_words_pass(self, premise: str) -> None:
        check_premise(premise, EMPTY)  # must not raise

    @pytest.mark.parametrize(
        "premise",
        [
            "recap of Starfall Chronicle",
            "a recap of the whole series",
            "summary of season 2 of Starfall Chronicle",
            "a summary of the novel",
            "Starfall Chronicle explained",
            "the full story of Starfall Chronicle",
            "season 3 of Starfall Chronicle",
            "chapter 12 of Starfall Chronicle",
            "a retelling of Starfall Chronicle",
            "a re-telling of Starfall Chronicle",
            "retell the story of Starfall Chronicle",
            "retell the plot of Starfall Chronicle as a revenge tale",
        ],
    )
    def test_adaptation_requests_are_still_refused(self, premise: str) -> None:
        with pytest.raises(ConfigError, match="adapt an existing work"):
            check_premise(premise, EMPTY)
