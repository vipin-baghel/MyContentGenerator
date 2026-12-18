"""A protected entry listed with a hyphen is caught as listed. PRD 6.2.1, 14.1.

Folding drops hyphens, so "Q-Ranger" is keyed "qranger". The text "The
Q-Ranger arrived." reads as the tokens q and ranger; as written that is
"q ranger", which is not the key, so the window went to the variant path —
and the variant path throws out a window holding a one-letter token, which is
what keeps "F-rank" from being "Frank". The exact listed spelling was no
longer caught. `name_key` now remembers an entry's hyphen-as-space spelling
(`gates._NameKey.written`), and a window written that way is the entry itself.

Invented names only (acceptance criterion 21).
"""

from __future__ import annotations

import copy
import pickle

import pytest
from tests.conftest import make_script

from mnp_story.gates import GateConfig, find_names, gate_name_collision, name_key
from mnp_story.originality import ProtectedNames, check_premise

LISTED = ("Q-Ranger", "T-Vex", "Zed-9 Unit")
NAMES = ProtectedNames(entries=(*LISTED, "Frank", "Taemun Varn", "Tae-mun Talis"))


def _keys(*entries: str) -> frozenset[str]:
    return frozenset(name_key(e) for e in entries)


class TestWrittenAsListed:
    @pytest.mark.parametrize(
        ("text", "entry"),
        [
            ("The Q-Ranger arrived.", "qranger"),
            ("T-Vex smiled and said nothing.", "tvex"),
            ("The Zed-9 Unit opened fire.", "zed9 unit"),
            ("Nobody outran the Q-Ranger's hounds.", "qranger"),
        ],
    )
    def test_running_text(self, text: str, entry: str) -> None:
        assert NAMES.find_in(text, proper_nouns=True) == [entry]

    @pytest.mark.parametrize(
        ("text", "entry"),
        [
            ("Return of the Q-Ranger", "qranger"),
            ("T-Vex Rising", "tvex"),
            ("the zed-9 unit", "zed9 unit"),
        ],
    )
    def test_titles_and_names(self, text: str, entry: str) -> None:
        assert NAMES.find_in(text) == [entry]

    def test_find_names_over_keyed_entries(self) -> None:
        assert find_names("The Q-Ranger arrived.", _keys(*LISTED), proper_nouns=True) == [
            "qranger"
        ]

    def test_the_script_gate(self) -> None:
        script = make_script()
        payload = script.model_dump(mode="json")
        payload["chapters"][1]["scenes"][0]["narration"] = (
            "The Q-Ranger stepped out of the rain and said nothing at all to anyone."
        )
        payload["chapters"][0]["title"] = "The Zed-9 Unit Gambit"
        scripted = type(script).model_validate(payload)
        result = gate_name_collision(scripted, GateConfig(protected_names=LISTED))
        assert not result.passed
        assert result.stats["_phrases"] == ["qranger", "zed9 unit"]

    def test_the_premise_guard(self) -> None:
        from mnp_core.infra.errors import ConfigError

        with pytest.raises(ConfigError, match="tvex"):
            check_premise("a courier hunted by T-Vex across a drowned city", NAMES)

    def test_an_allowlisted_hyphenated_entry_is_cleared(self) -> None:
        names = ProtectedNames(entries=("Q-Ranger",), allowlist=("Q-Ranger",))
        assert names.find_in("The Q-Ranger arrived.", proper_nouns=True) == []


class TestTheVariantsAndGuardsStillHold:
    @pytest.mark.parametrize("text", ["QRanger came back.", "The Q Ranger came back."])
    def test_spacing_variants_of_a_hyphenated_entry(self, text: str) -> None:
        assert NAMES.find_in(text, proper_nouns=True) == ["qranger"]

    def test_a_one_letter_prefix_is_not_a_hyphenation_variant(self) -> None:
        """An "F-rank" is not "Frank": that entry was listed without a hyphen."""
        assert NAMES.find_in("an F-rank hunter") == []
        assert NAMES.find_in("an F Rank hunter") == []
        assert NAMES.find_in("Frank arrived") == ["frank"]

    def test_hyphenation_variants_of_other_entries(self) -> None:
        assert NAMES.find_in("Tae-mun Varn drew his blade") == ["taemun varn"]
        assert NAMES.find_in("Taemun Talis waited") == ["taemun talis"]

    def test_a_generic_word_inside_an_entry_does_not_match(self) -> None:
        assert NAMES.find_in("a lone ranger crossed the unit yard", proper_nouns=True) == []
        assert NAMES.find_in("the Q ward and the Vex road") == []

    def test_the_key_is_still_the_folded_name(self) -> None:
        """Equal to, and hashed as, the plain key: sets and reports are unchanged."""
        key = name_key("Q-Ranger")
        assert key == "qranger" and hash(key) == hash("qranger")
        assert key in frozenset({"qranger"})
        assert name_key("Kael Ashborne.") == "kael ashborne"
        for copied in (pickle.loads(pickle.dumps(key)), copy.deepcopy(key)):
            assert copied == key and find_names("The Q-Ranger arrived.", frozenset({copied}))

    def test_an_equal_set_built_differently_gets_its_own_index(self) -> None:
        """The spelling index is cached by identity: two equal sets whose
        entries were listed differently must not share one."""
        plain = frozenset({"qranger"})
        listed = _keys("Q-Ranger")
        assert plain == listed
        assert find_names("The Q-Ranger arrived.", plain, proper_nouns=True) == []
        assert find_names("The Q-Ranger arrived.", listed, proper_nouns=True) == ["qranger"]
        assert find_names("The Q-Ranger arrived.", plain, proper_nouns=True) == []
