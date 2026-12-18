"""Originality enforcement. PRD section 6.2.1.

The false-positive direction is tested as hard as the true-positive one. A gate
that flags ordinary genre language gets switched off by its operator, which
leaves no gate at all — so "a pure-trope premise passes cleanly" is a
requirement, not a nicety.

Protected entries here are invented placeholders. No name from a real published
work appears in this repository outside `protected_names.txt` itself.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mnp_core.infra.errors import ConfigError, StoryStructureError
from mnp_story.originality import (
    NameCollision,
    ProtectedNames,
    check_bible_names,
    check_premise,
    raise_for_collisions,
)

PROTECTED = ProtectedNames(
    entries=(
        "Emberfall Saga",
        "Kael Ashborne",
        "The Verdigris Spire",
        "Order of the Pale Hand",
    )
)


@pytest.fixture
def listfile(tmp_path: Path) -> Path:
    p = tmp_path / "protected_names.txt"
    p.write_text(
        "# a comment\n"
        "\n"
        "title: Emberfall Saga\n"
        "character: Kael Ashborne\n"
        "place: The Verdigris Spire\n"
        "Plain Entry Without Prefix\n",
        encoding="utf-8",
    )
    return p


class TestListLoading:
    def test_parses_comments_blanks_and_prefixes(self, listfile: Path) -> None:
        names = ProtectedNames.load(listfile, listfile.parent / "none.txt")
        assert "Emberfall Saga" in names.entries
        assert "Kael Ashborne" in names.entries
        assert "Plain Entry Without Prefix" in names.entries
        assert not any(e.startswith("#") for e in names.entries)
        assert len(names.entries) == 4

    def test_empty_list_is_a_config_error_not_a_silent_pass(self, tmp_path: Path) -> None:
        """An empty list reads as protection while providing none."""
        empty = tmp_path / "empty.txt"
        empty.write_text("# only comments\n", encoding="utf-8")
        with pytest.raises(ConfigError, match="pass everything"):
            ProtectedNames.load(empty, tmp_path / "none.txt")

    def test_missing_file_is_a_config_error(self, tmp_path: Path) -> None:
        with pytest.raises(ConfigError, match="not found"):
            ProtectedNames.load(tmp_path / "nope.txt", tmp_path / "none.txt")

    def test_optional_load_still_refuses_a_path_that_was_asked_for(
        self, tmp_path: Path
    ) -> None:
        """`required=False` forgives finding nothing by discovery, not a typo.

        Changed on purpose: it used to return an empty list here, which is how
        `validate --protected-names typo.txt` checked against nothing and
        stamped `pass` (story-bundle-9).
        """
        with pytest.raises(ConfigError, match="not found"):
            ProtectedNames.load(tmp_path / "nope.txt", tmp_path / "none.txt", required=False)


class TestMatching:
    @pytest.mark.parametrize(
        "text",
        [
            "Kael Ashborne walked away",
            "kael ashborne walked away",
            "KAEL ASHBORNE walked away",
            "Kael-Ashborne walked away",
            "Kaél Ashborne walked away",
            "the tale of  Kael   Ashborne ",
        ],
    )
    def test_normalisation_variants_all_match(self, text: str) -> None:
        assert PROTECTED.find_in(text) == ["kael ashborne"]

    @pytest.mark.parametrize(
        "text",
        [
            "a series of gates opened",
            "the order was given at dawn",
            "she climbed the spire alone",
            "an ember fell from the roof",
            "Kael stood alone",
            "Ashborne Industries filed a report",
        ],
    )
    def test_partial_and_generic_matches_do_not_fire(self, text: str) -> None:
        """Substring matching would flag every one of these.

        "order", "spire", "ember", and a bare first name are ordinary genre
        vocabulary. Whole-token-sequence matching is what keeps the gate usable.
        """
        assert PROTECTED.find_in(text) == []

    def test_multi_token_entries_match_in_full(self) -> None:
        assert PROTECTED.find_in("they entered The Verdigris Spire at noon") == [
            "the verdigris spire"
        ]

    def test_allowlist_takes_precedence(self) -> None:
        names = ProtectedNames(
            entries=("Order of the Pale Hand",), allowlist=("Order of the Pale Hand",)
        )
        assert names.find_in("the Order of the Pale Hand rode out") == []

    def test_empty_list_matches_nothing(self) -> None:
        assert ProtectedNames().find_in("anything at all") == []


class TestPremiseGuard:
    @pytest.mark.parametrize(
        "premise",
        [
            "recap of Emberfall Saga",
            "Emberfall Saga explained",
            "the full story of Emberfall Saga",
            "summarize Emberfall Saga",
            "season 2 of Emberfall Saga",
            "retelling of Kael Ashborne's journey",
            "chapters 1-50 of Emberfall Saga",
            "based on the manhwa Emberfall Saga",
        ],
    )
    def test_adaptation_requests_are_blocked(self, premise: str) -> None:
        with pytest.raises(ConfigError):
            check_premise(premise, PROTECTED)

    def test_blocked_premise_suggests_what_to_do_instead(self) -> None:
        with pytest.raises(ConfigError) as caught:
            check_premise("recap of Emberfall Saga", PROTECTED)
        assert "invents stories" in str(caught.value)

    def test_naming_a_protected_work_is_blocked_without_intent_words(self) -> None:
        with pytest.raises(ConfigError, match="protected work"):
            check_premise("a young fighter meets Kael Ashborne", PROTECTED)

    @pytest.mark.parametrize(
        "premise",
        [
            "F-rank hunter gets a 100x multiplier system",
            "a weak healer who can only cure others by taking their wounds",
            "a disgraced knight awakens in a dungeon with no memory",
            "the last summoner in a world where summons have gone extinct",
            "a guild clerk who can read the true rank of any monster",
        ],
    )
    def test_pure_trope_premises_pass_cleanly(self, premise: str) -> None:
        """The gate must not block the genre it exists to serve."""
        check_premise(premise, PROTECTED)  # must not raise

    def test_empty_premise_is_rejected(self) -> None:
        with pytest.raises(ConfigError, match="empty"):
            check_premise("   ", PROTECTED)

    def test_a_premise_the_contract_cannot_carry_is_refused_up_front(self) -> None:
        """`Script.premise` holds 500. Longer, it passed every pass and died at
        bundle write, and shortening it changes the fingerprint `--resume`
        checks — the whole run lost for a length checkable for free."""
        from mnp_story.originality import MAX_PREMISE_CHARS

        assert MAX_PREMISE_CHARS == 500
        check_premise("a" * MAX_PREMISE_CHARS, PROTECTED)  # the contract accepts it
        with pytest.raises(ConfigError, match="at most 500"):
            check_premise("a" * (MAX_PREMISE_CHARS + 1), PROTECTED)


class TestBibleNameGate:
    def test_clean_cast_passes(self) -> None:
        result = check_bible_names(["Noh Kiyan", "Seo Danbi", "Gate Authority"], PROTECTED)
        assert result.clean

    def test_collision_is_reported(self) -> None:
        result = check_bible_names(["Noh Kiyan", "Kael Ashborne"], PROTECTED)
        assert not result.clean
        assert result.collisions == ["kael ashborne"]

    def test_raise_for_collisions_is_quiet_when_clean(self) -> None:
        raise_for_collisions(NameCollision([]), attempts=1)

    def test_raise_for_collisions_names_the_offenders(self) -> None:
        with pytest.raises(StoryStructureError) as caught:
            raise_for_collisions(NameCollision(["kael ashborne"]), attempts=3)
        assert "kael ashborne" in str(caught.value)
        assert "3 attempts" in str(caught.value)


class TestShippedList:
    def test_shipped_list_is_a_template_and_fails_closed(self) -> None:
        """The repo ships no real franchise names, so the gate must refuse.

        Shipping a populated list would put exactly the names acceptance
        criterion 21 forbids into the repository. Failing closed forces the
        operator to populate it before a real run.

        The autouse `_no_local_protected_names` fixture hides any list the
        developer running this has configured; without it this passes or
        fails depending on whose machine it is.
        """
        with pytest.raises(ConfigError, match="no protected names found"):
            ProtectedNames.load()

    def test_the_refusal_says_where_it_looked(self) -> None:
        """Otherwise "populate it" does not say what to populate."""
        with pytest.raises(ConfigError) as caught:
            ProtectedNames.load()
        assert "protected_names.txt" in str(caught.value)
        assert "MNP_PROTECTED_NAMES" in str(caught.value)


class TestFindingTheListWithoutBeingTold:
    """The packaged list must stay empty — the repo may contain no franchise
    names — so "populate it" and "do not commit it" were the same
    instruction, and the documented one-line command failed on a correctly
    configured machine until `--protected-names` was passed by hand."""

    def _local(self, tmp_path, monkeypatch, name="protected_names.local.txt"):
        from mnp_story import originality

        path = tmp_path / name
        path.write_text("title: Emberfall Saga\n", encoding="utf-8")
        monkeypatch.setattr(originality, "LOCAL_NAMES", (path,))
        return path

    def test_a_local_list_is_found_without_a_flag(self, tmp_path, monkeypatch) -> None:
        self._local(tmp_path, monkeypatch)
        assert ProtectedNames.load().find_in("The Emberfall Saga ends")

    def test_the_environment_wins_over_a_local_file(self, tmp_path, monkeypatch) -> None:
        from mnp_story import originality

        self._local(tmp_path, monkeypatch)
        env = tmp_path / "from_env.txt"
        env.write_text("title: Tidewrack Hollow\n", encoding="utf-8")
        monkeypatch.setenv(originality.NAMES_ENV, str(env))
        names = ProtectedNames.load()
        assert names.find_in("Tidewrack Hollow")
        assert not names.find_in("Emberfall Saga")

    def test_an_empty_local_file_does_not_shadow_a_populated_one(
        self, tmp_path, monkeypatch
    ) -> None:
        """Discovery looks for a list with entries in it, not merely a file.

        An empty file left behind by a half-finished setup would otherwise
        silently disable the gate while looking configured.
        """
        from mnp_story import originality

        blank = tmp_path / "blank.txt"
        blank.write_text("# nothing yet\n", encoding="utf-8")
        real = tmp_path / "real.txt"
        real.write_text("title: Emberfall Saga\n", encoding="utf-8")
        monkeypatch.setattr(originality, "LOCAL_NAMES", (blank, real))
        assert ProtectedNames.load().find_in("Emberfall Saga")

    def test_an_explicit_path_is_never_second_guessed(self, tmp_path, monkeypatch) -> None:
        """Falling back is how an operator comes to believe a gate ran."""
        self._local(tmp_path, monkeypatch)
        missing = tmp_path / "nope.txt"
        with pytest.raises(ConfigError, match="not found"):
            ProtectedNames.load(missing)
