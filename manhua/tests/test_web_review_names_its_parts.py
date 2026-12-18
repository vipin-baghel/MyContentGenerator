"""The review's "What it will write" names each part folder, and what is kept.

It showed the CLI's placeholder, "courier_of_secrets/part_NN", as written.
The pre-flight now lists the part folders the run writes (`writes`) and the
written parts a resume leaves as they are (`keeps`); the review shows both,
relative to the stories root.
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


def review_of(client, *, writes: list[str], keeps: list[str]) -> str:
    root = client.app.state.settings.stories_root
    price = {"usd": 9.0, "calls": 30, "seconds": 3600, "wall_clock": "1h", "lines": []}
    preflight = {
        "command": "generate",
        "bundle": str(root / "courier"),
        "resume": bool(keeps),
        # As the CLI joins them: a folder keeps its trailing slash.
        "writes": [f"{root}/{w}" for w in writes],
        "keeps": [f"{root}/{k}" for k in keeps],
        "estimate": {
            "scope": {"through_part": 2, "chapters_priced": 5, "remaining_only": bool(keeps)},
            "low": price,
            "high": price,
            "confirmation_uses": "high",
        },
        "plan": {
            "target_duration_s": 3600,
            "parts": 3,
            "story_duration_s": 3 * 3600,
            "chapter_count": 5,
            "story_chapter_count": 15,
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


def test_each_part_folder_is_named(client) -> None:
    text = review_of(
        client, writes=["courier/part_01/", "courier/part_02/", "courier/story.json"], keeps=[]
    )
    assert "courier/part_01/" in text and "courier/part_02/" in text
    assert "part_NN" not in text
    assert "Kept exactly as they are" not in text


def test_the_parts_a_resume_keeps_are_said(client) -> None:
    text = review_of(
        client, writes=["courier/part_02/", "courier/story.json"], keeps=["courier/part_01/"]
    )
    assert "Kept exactly as they are" in text
    kept = text.split("Kept exactly as they are", 1)[1]
    assert "courier/part_01/" in kept
