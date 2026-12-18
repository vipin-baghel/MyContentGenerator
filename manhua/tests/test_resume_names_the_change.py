"""A resume refused for being another run's says which setting changed (docs-3).

USAGE promised a continuation that differs from its outline "refuses before
any call, naming what changed". The fingerprint is a hash, so the refusal
could only list candidates — and listed "model set", which the fingerprint
no longer covers, while leaving out words a minute and chapter length. A
checkpoint now records what it hashes (`StoryState.identity`).
"""

from __future__ import annotations

import json

import pytest
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import PREMISE, generate, outline, state_of

from mnp_story.state import StoryState


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


def refusal(result) -> str:
    assert result.exit_code == 2, result.output
    body = json.loads(result.stdout)
    assert body["error"] == "ResumeRefused"
    return body["detail"]


def test_the_checkpoint_records_what_it_hashes(tmp_path, names, monkeypatch):
    out = tmp_path / "story"
    assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0
    recorded = state_of(out).identity
    assert recorded["premise"] == PREMISE
    assert recorded["parts"] == 2 and recorded["words_per_minute"] == 150


def test_a_different_chapter_length_is_named(tmp_path, names, monkeypatch):
    out = tmp_path / "story"
    assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0
    story = ("--duration", "20m", "--chapter-length", "5m", "--parts", "2", "--arcs", "4-4")
    detail = refusal(
        generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--resume",
            "--dry-run",
            "--json",
            story=story,
        )
    )
    assert "the chapter count (--duration, --chapter-length) (2 then, 4 now)" in detail
    assert "model set" not in detail


def test_a_different_premise_is_named(tmp_path, names, monkeypatch):
    out = tmp_path / "story"
    assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0
    detail = refusal(
        generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--resume",
            "--dry-run",
            "--json",
            premise="a ferryman who carries the drowned across a river that runs uphill",
        )
    )
    assert detail.count("the premise") == 1
    assert "has changed" in detail


def test_a_checkpoint_from_before_the_record_lists_the_candidates(tmp_path, names, monkeypatch):
    out = tmp_path / "story"
    assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0
    path = out / ".work" / "story_state.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    del raw["identity"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    StoryState.model_validate(raw)  # still a readable checkpoint
    detail = refusal(
        generate(
            monkeypatch,
            parts_provider(),
            out,
            names,
            "--resume",
            "--dry-run",
            "--json",
            premise="a ferryman who carries the drowned across a river that runs uphill",
        )
    )
    assert "words a minute" in detail and "chapter length" in detail
    assert "model set" not in detail
