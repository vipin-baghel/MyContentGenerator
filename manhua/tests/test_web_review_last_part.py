"""Buying the last part does not promise parts after it. PRD 12.5 "New story".

The review said "... through part 2 — the parts after it are left for a later
run" for the last part of a two-part story. It says so only when parts are
left.
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from tests.test_web_screens import InProcessCLI, words

from mnp_web.app import create_app
from mnp_web.settings import load_settings

BASE = "http://127.0.0.1:8080"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)


@pytest.fixture
def client(tmp_path, story_schema) -> TestClient:
    stories = (tmp_path / "stories").resolve()
    stories.mkdir()
    app = create_app(load_settings(stories_root=stories, workspace=tmp_path / "ws"))
    app.state.story_cli = InProcessCLI(story_schema)
    return TestClient(app, base_url=BASE)


def review_of(client, *, parts: int, through: int, remaining_only: bool) -> str:
    price = {"usd": 9.0, "calls": 30, "seconds": 3600, "wall_clock": "1h", "lines": []}
    preflight = {
        "command": "generate",
        "bundle": str(client.app.state.settings.stories_root / "saga"),
        "resume": remaining_only,
        "estimate": {
            "scope": {
                "through_part": through,
                "chapters_priced": 5,
                "remaining_only": remaining_only,
            },
            "low": price,
            "high": price,
            "confirmation_uses": "high",
        },
        "plan": {
            "target_duration_s": 3600,
            "parts": parts,
            "story_duration_s": 3600 * parts,
            "chapter_count": 5,
            "story_chapter_count": 5 * parts,
            "total_words": 8900,
            "words_per_minute": 150,
        },
        "checks": [],
        "not_checked": [],
    }
    review = client.app.state.reviews.add(
        command="generate",
        options={},
        preflight=preflight,
        usd=9.0,
        policy={"suggested_max_cost": 13.5, "max_cost_margin": 0.5},
        ceiling=13.5,
    )
    return words(client.get(f"/review/{review.token}"))


@pytest.mark.parametrize("remaining_only", [True, False])
def test_the_last_part_leaves_nothing_for_a_later_run(client, remaining_only):
    text = review_of(client, parts=2, through=2, remaining_only=remaining_only)
    assert "through part 2, the last part" in text
    assert "left for a later run" not in text
    assert "written by a later run" not in text


def test_an_earlier_part_still_says_what_is_left(client):
    text = review_of(client, parts=3, through=2, remaining_only=True)
    assert "through part 2 — the parts after it are left for a later run" in text


def test_a_first_run_through_part_one_says_the_rest_come_later(client):
    text = review_of(client, parts=2, through=1, remaining_only=False)
    assert "the rest are planned now and written by a later run" in text
