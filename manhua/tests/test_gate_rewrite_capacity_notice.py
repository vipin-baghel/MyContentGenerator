"""A gate rewrite is not discarded over the record's capacity notice.

Found on a live run: round 1 rewrote ch_09 to fix the story's one soft
failure (a repeated phrase), and the rewrite was thrown away because ch_10's
refold now reported "knows passed the 40 the record holds; dropped the oldest
[...]" with a different list of dropped items. That notice is not a
correction — nothing ch_10 said was refused — and its text quotes what was
dropped, so it changes whenever an earlier chapter's facts do. The paid
rewrite was lost and the story shipped `pass_with_warnings`.
"""

from __future__ import annotations

from mnp_story.gates import GateReport
from mnp_story.ledger import Ledger, is_capacity_notice, merge_state
from mnp_story.models import MAX_RECORD_ITEMS, CharacterState, CharacterUpdate
from mnp_story.runner import _rejection


def _capacity_notice(oldest: str) -> str:
    """The notice a full record gives when one more item arrives: it quotes the
    oldest item, which is what an earlier chapter's rewrite changes. Full is
    the record's own bound now; the prompt's forty is compaction's (PRD 6.6)."""
    known = [oldest] + [f"fact {i}" for i in range(1, MAX_RECORD_ITEMS)]
    prior = CharacterState(name="Teodor Hask", knows=known)
    change = CharacterState(name="Teodor Hask", knows=["one more fact"])
    _, problems = merge_state(prior, change)
    (notice,) = problems
    return notice


def _reject(before: dict[str, list[str]], after: dict[str, list[str]]) -> str:
    report = GateReport(results=[])
    return _rejection(
        "ch_09",
        audit_before=None,
        audit_after=None,
        problems_before=before,
        problems_after=after,
        report_before=report,
        report_after=report,
        story_before=Ledger(),
        story_after=Ledger(),
    )


def test_merge_states_capacity_notice_is_recognised() -> None:
    notice = _capacity_notice("the tower door is nine seals deep")
    assert is_capacity_notice(notice)
    assert "dropped the oldest" in notice and "nine seals deep" in notice


def test_other_fold_problems_are_not_capacity_notices() -> None:
    _, problems = merge_state(
        CharacterState(name="Isaure", knows=["the seal"]),
        CharacterUpdate(name="Isaure", no_longer=["a thing never recorded"]),
    )
    assert problems and not any(is_capacity_notice(p) for p in problems)
    unrelated = "thread 'the_seal' cites scene '0999', which is not in ch_10; left open"
    assert not is_capacity_notice(unrelated)


def test_a_changed_capacity_notice_in_a_later_chapter_does_not_discard_the_rewrite() -> None:
    before = {"ch_10": [_capacity_notice("the tower door is nine seals deep")]}
    after = {"ch_10": [_capacity_notice("the watch is climbing the tower")]}
    assert before != after
    assert _reject(before, after) == ""


def test_a_new_capacity_notice_where_there_was_none_does_not_discard_it() -> None:
    assert _reject({"ch_10": []}, {"ch_10": [_capacity_notice("a new oldest fact")]}) == ""


def test_a_real_new_correction_still_discards_it() -> None:
    new = "thread 'the_seal' cites scene '0431', which is not in ch_10; left open"
    before = {"ch_10": [_capacity_notice("a")]}
    after = {"ch_10": [_capacity_notice("b"), new]}
    assert "no longer fits" in _reject(before, after)
    assert new in _reject(before, after)
