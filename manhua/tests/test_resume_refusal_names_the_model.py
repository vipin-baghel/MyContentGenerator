"""A resume refused over a model names the model, and the flag that fixes it.

Two refusals pointed the operator away from the cause. A checkpoint from
before per-pass model records fingerprinted every model, so a changed
`--model` or `--audit-model` was refused as "the premise, running time, part
count, chapter length, words a minute or arc range has changed" — every
setting but the one that had. And a consistency audit held at another model
advised `--model <audit's model>`, which would only have moved the mismatch
onto every other pass: `--audit-model` is the flag that puts it back.
"""

from __future__ import annotations

import pytest
from tests.test_bible import bible_payload
from tests.test_runner import make_plan

from mnp_story.audit import AuditReport
from mnp_story.models import StoryBible
from mnp_story.runner import DEFAULT_MODEL, DEFAULT_MODELS
from mnp_story.state import ResumeRefused, StoryState, fingerprint, open_checkpoint

PREMISE = "a lamplighter who relights dead stars, one memory at a time"
ARCS = (2, 2)
OTHER = "claude-sonnet-5"


def _save(tmp_path, state: StoryState):
    path = tmp_path / ".work" / "story_state.json"
    state.save(path)
    return path


def _held(*, models: dict[str, str], fingerprint_models=None, audits: bool = True):
    plan = make_plan(2)
    return StoryState(
        fingerprint=fingerprint(PREMISE, plan, fingerprint_models, ARCS),
        premise=PREMISE,
        bible=StoryBible.model_validate(bible_payload()),
        audits={"ch_01": AuditReport()} if audits else {},
        models=models,
    )


def _refusal(path, models) -> str:
    with pytest.raises(ResumeRefused) as caught:
        open_checkpoint(
            path, premise=PREMISE, plan=make_plan(2), models=models, arcs_range=ARCS
        )
    return str(caught.value)


def test_an_audit_model_change_advises_audit_model(tmp_path) -> None:
    path = _save(tmp_path, _held(models={"bible": DEFAULT_MODEL, "audit": OTHER}))
    detail = _refusal(path, dict(DEFAULT_MODELS))
    assert "consistency audit" in detail
    assert f"--audit-model {OTHER}" in detail
    assert f"--model {OTHER}" not in detail


def test_a_model_change_advises_model_and_keeps_the_audit(tmp_path) -> None:
    """`--model` alone would move the audit too, so its own flag is named."""
    path = _save(tmp_path, _held(models={"bible": OTHER, "audit": DEFAULT_MODEL}))
    detail = _refusal(path, dict(DEFAULT_MODELS))
    assert f"--model {OTHER}" in detail
    assert f"--audit-model {DEFAULT_MODEL}" in detail


def test_only_the_chapter_passes_changed_advises_model_alone(tmp_path) -> None:
    """The audit already matches, and `--model` puts it where it was."""
    path = _save(tmp_path, _held(models={"bible": OTHER, "audit": OTHER}))
    detail = _refusal(path, {**DEFAULT_MODELS, "audit": OTHER})
    assert f"--model {OTHER}" in detail
    assert "--audit-model" not in detail


def test_every_pass_changed_names_both_flags_at_the_one_model(tmp_path) -> None:
    """The run may carry an `--audit-model` of its own, which `--model` would
    not override, so the audit's flag is named too."""
    path = _save(tmp_path, _held(models={"bible": OTHER, "audit": OTHER}))
    detail = _refusal(path, dict(DEFAULT_MODELS))
    assert f"--model {OTHER}" in detail and f"--audit-model {OTHER}" in detail


def test_a_checkpoint_from_before_per_pass_records_lists_the_model(tmp_path) -> None:
    written_with = dict.fromkeys(DEFAULT_MODELS, OTHER)
    path = _save(tmp_path, _held(models={}, fingerprint_models=written_with, audits=False))
    detail = _refusal(path, dict(DEFAULT_MODELS))
    assert "--model" in detail and "--audit-model" in detail
    assert "belongs to a different run" in detail


def test_the_same_models_still_resume(tmp_path) -> None:
    written_with = dict.fromkeys(DEFAULT_MODELS, OTHER)
    path = _save(tmp_path, _held(models={}, fingerprint_models=written_with, audits=False))
    state = open_checkpoint(
        path, premise=PREMISE, plan=make_plan(2), models=written_with, arcs_range=ARCS
    )
    assert state.bible is not None
