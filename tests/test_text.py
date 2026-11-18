from __future__ import annotations

import pytest

from mcg_core import text


def test_clean_collapses_whitespace_and_normalises():
    assert text.clean("  Do   it\n now.  ") == "Do it now."
    assert text.clean("café") == "café"


def test_same_text_treats_curly_and_straight_quotes_alike():
    assert text.same_text("Don't quit.", "Don’t quit.")
    assert text.same_text('"Go"', "“Go”")
    assert not text.same_text("Don't quit.", "Dont quit.")
    assert not text.same_text("Do it now.", "Do it now!")


def test_lock_hash_is_stable_across_quote_marks_and_spacing():
    assert text.lock_hash("Don't  quit.") == text.lock_hash("Don’t quit.")
    assert text.lock_hash("a") != text.lock_hash("b")


@pytest.mark.parametrize(
    "quote",
    [
        "Motivation waits for the weather to clear. Discipline walks into the rain "
        "without checking the sky.",
        "The pain of discipline weighs ounces; the pain of regret weighs tons",
        "Discipline — not motivation — is what carries you on the days nobody is watching "
        "and nothing seems to move",
        "one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty",
        "Short.",
    ],
)
@pytest.mark.parametrize("max_words", [4, 7, 10, 14])
def test_split_clauses_never_changes_a_word(quote, max_words):
    parts = text.split_clauses(quote, max_words)
    assert " ".join(parts) == text.clean(quote)
    assert all(p.strip() == p and p for p in parts)


def test_split_prefers_sentence_then_clause_boundaries():
    quote = "Motivation waits for the weather to clear. Discipline walks into the rain."
    assert text.split_clauses(quote, 9) == [
        "Motivation waits for the weather to clear.",
        "Discipline walks into the rain.",
    ]
    assert text.split_clauses("Pain weighs ounces; regret weighs tons", 3) == [
        "Pain weighs ounces;",
        "regret weighs tons",
    ]


def test_split_keeps_short_text_whole():
    assert text.split_clauses("Begin anyway.", 14) == ["Begin anyway."]


def test_similarity_is_order_aware_and_punctuation_blind():
    assert text.similarity("Do it now.", "do it NOW") == 1.0
    assert text.similarity("Do it now", "now it do") < 0.7
    assert text.similarity("", "x") == 0.0


def test_strip_attribution_removes_trailing_dash_name_only():
    assert text.strip_attribution("Keep going. — Marcus Aurelius") == ("Keep going.", True)
    assert text.strip_attribution("Keep going - Seneca") == ("Keep going", True)
    body, found = text.strip_attribution("As Seneca said, keep going.")
    assert found and body == "As Seneca said, keep going."
    assert text.strip_attribution("Keep going — no matter what") == (
        "Keep going — no matter what",
        False,
    )


def test_slug():
    assert text.slug("Discipline is choosing what you want") == "discipline-is-choosing-what"
    assert text.slug("¡Olé! Café") == "ole-cafe"
    assert text.slug("!!!") == "quote"
