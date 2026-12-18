"""An outline folder with no blueprint says so, and offers nothing it cannot fill in. PRD 12.5.

An `outline.json` with no `story_bible.json` beside it put
"story_bible.json could not be read: [Errno 2] No such file or directory:
'C:\\Users\\...'" on the row — the OS's error, and the stories root's
absolute path — next to a "Buy the prose" link whose form had no premise.
The absent blueprint is not opened; what is missing is said in words; and
buying the prose is offered only with a premise to fill in.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_screens import InProcessCLI, outline_only

from mnp_web.app import create_app
from mnp_web.library import OUTLINE_ONLY, Library
from mnp_web.settings import load_settings

BASE = "http://127.0.0.1:8080"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)


@pytest.fixture
def stories(tmp_path) -> Path:
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return root


@pytest.fixture
def client(stories, tmp_path, story_schema) -> TestClient:
    app = create_app(load_settings(stories_root=stories, workspace=tmp_path / "ws"))
    app.state.story_cli = InProcessCLI(story_schema)
    return TestClient(app, base_url=BASE)


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def no_os_error(text: str, stories: Path) -> None:
    assert "Errno" not in text
    assert "No such file or directory" not in text
    assert str(stories) not in text.replace(f"<code>{stories}</code>", "")


def without_blueprint(stories: Path, monkeypatch, *, premise: bool) -> Path:
    path = outline_only(stories, monkeypatch)
    (path / "story_bible.json").unlink()
    if not premise:
        plan = json.loads((path / "plan.json").read_text(encoding="utf-8"))
        plan.pop("premise", None)
        (path / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    return path


def test_the_absent_blueprint_is_named_not_opened(stories, monkeypatch):
    path = without_blueprint(stories, monkeypatch, premise=True)
    info = Library(stories).story(path)
    assert info.kind == OUTLINE_ONLY
    assert info.title == "draft", "titled by its folder, with no blueprint to name it"
    problems = " ".join(info.problems)
    assert "story_bible.json is missing" in problems
    no_os_error(problems, stories)


def test_the_screens_show_no_os_error_or_path(stories, monkeypatch, client):
    without_blueprint(stories, monkeypatch, premise=True)
    for url in ("/", "/story/draft"):
        page = client.get(url)
        assert page.status_code == 200, url
        assert "story_bible.json is missing" in words(page), url
        no_os_error(html.unescape(page.text), stories)


def test_with_no_premise_and_no_checkpoint_the_prose_is_not_offered(
    stories, monkeypatch, client
):
    """An outline from before `outline` checkpointed is bought as a new story
    from its premise: with none in plan.json, there is nothing to start from."""
    path = without_blueprint(stories, monkeypatch, premise=False)
    (path / ".work" / "story_state.json").unlink()
    assert Library(stories).story(path).premise == ""
    library = client.get("/")
    assert "/new?from=draft" not in library.text
    assert "there is no premise here to start a story from" in words(library)
    story = client.get("/story/draft")
    assert "/new?from=draft" not in story.text
    assert "Buying its prose is not offered here" in words(story)


def test_with_its_checkpoint_the_premise_is_the_checkpoints(stories, monkeypatch, client):
    """Its checkpoint records the premise it was run with, so buying the prose
    is offered, and filled in from it, whatever plan.json says."""
    without_blueprint(stories, monkeypatch, premise=False)
    assert 'href="/new?from=draft"' in client.get("/").text
    form = client.get("/new?from=draft").text
    assert "premise of the draft story" in form


def test_with_a_premise_it_still_is(stories, monkeypatch, client):
    without_blueprint(stories, monkeypatch, premise=True)
    assert 'href="/new?from=draft"' in client.get("/").text
    assert 'href="/new?from=draft"' in client.get("/story/draft").text


def test_an_unreadable_plan_is_said_without_its_path(stories, monkeypatch, client):
    path = outline_only(stories, monkeypatch)
    (path / "plan.json").write_text("{not json", encoding="utf-8")
    info = Library(stories).story(path)
    problem = next(p for p in info.problems if p.startswith("plan.json"))
    assert problem.startswith("plan.json could not be read:")
    no_os_error(problem, stories)
