"""A single video whose later run stopped is offered its resume. PRD 12.5.

A stopped `generate --force` rerun leaves the earlier run's finished bundle
beside its own `.work/story_state.json`, and `generate --resume` there
continues it — but the screens offered a resume only for a story in parts,
and a new story into the folder was refused with no way to continue it
instead. Whether the checkpoint holds a run with work left is its view's to
say (`show --what checkpoint`), never the files' times: a copy resets those.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_new import browser_post, dry_runs
from tests.test_web_runs import BASE, POLL, _reap
from tests.test_web_screens import single

from mnp_web import checkpoints
from mnp_web.app import create_app
from mnp_web.library import BUNDLE, RESUME
from mnp_web.settings import load_settings

PREMISE = "premise of the solo story"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_") or name in ("MNP_STUB_HIGH_USD", "MNP_STUB_UNMEASURED"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def stories(tmp_path) -> Path:
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return root


@pytest.fixture
def workspace(tmp_path) -> Path:
    return (tmp_path / "ws").resolve()


@pytest.fixture
def client(stories, workspace, stub_program):
    """Started, over the stub, whose pre-flight reads the checkpoint."""
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def checkpoint(path: Path, *, written: int = 2, premise: str = PREMISE) -> None:
    """A stub-sized checkpoint of five planned chapters, `written` of them
    written: what it holds is what it says, whatever its file's time."""
    state = path / ".work" / "story_state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(
        json.dumps(
            {
                "premise": premise,
                "bible": {"title": "t"},
                "plans": [{}] * 5,
                "chapters": [{}] * written,
                "costs": {"total_usd": 4.2, "calls": 21},
            }
        ),
        encoding="utf-8",
    )


def stopped_rerun(stories: Path) -> Path:
    """A finished single video, then a later run's checkpoint that holds work
    still to do: a stopped rerun."""
    path = single(stories)
    checkpoint(path)
    return path


def read_by(client, path: Path):
    state = client.app.state
    return checkpoints.label(state, state.library.story(path))


class TestTheLibraryTellsThem:
    def test_a_checkpoint_with_work_left_is_a_run_that_stopped(self, client, stories):
        info = read_by(client, stopped_rerun(stories))
        assert info.kind == BUNDLE
        assert info.unfinished_run and info.continuation == RESUME

    def test_a_finished_run_s_own_checkpoint_is_not(self, client, stories):
        path = single(stories)
        checkpoint(path, written=5)
        info = read_by(client, path)
        assert not info.unfinished_run and info.continuation is None


class TestTheScreensOfferIt:
    def test_library_and_story_link_the_resume(self, client, stories):
        stopped_rerun(stories)
        library = client.get("/")
        assert 'href="/new?resume=solo"' in library.text
        assert "so the bundle shown is an earlier run's" in words(library)
        story = client.get("/story/solo")
        assert 'href="/new?resume=solo"' in story.text
        said = "The checkpoint here is a later run's, which stopped before it finished"
        assert said in words(story)

    def test_the_form_is_a_resume_of_that_folder(self, client, stories):
        stopped_rerun(stories)
        page = client.get("/new?resume=solo")
        assert page.status_code == 200
        assert '<input type="hidden" name="resume_of" value="solo">' in page.text
        assert PREMISE in page.text
        assert "filled in from the checkpoint itself" in words(page)

    def test_its_review_is_the_resume(self, client, stories, story_schema, tmp_path):
        path = stopped_rerun(stories)
        data = browser_post(
            story_schema, "generate", premise=PREMISE, output="solo", resume_of="solo"
        )
        response = client.post("/new/review", data=data, follow_redirects=False)
        assert response.status_code == 303, words(response)
        review = words(client.get(response.headers["location"]))
        assert "This continues the unfinished run in solo" in review
        assert "The finished bundle in the folder is an earlier run's" in review
        assert "Spent so far $4.20 over 21 calls" in review
        argv = dry_runs(tmp_path, "generate")[-1]
        assert "--resume" in argv and f"--output={path}" in argv

    def test_a_new_story_into_it_is_pointed_at_the_resume(self, client, stories, story_schema):
        stopped_rerun(stories)
        data = browser_post(story_schema, "generate", premise="stub:ok", output="solo")
        response = client.post("/new/review", data=data)
        assert response.status_code == 422
        assert "already holds a finished bundle" in words(response)
        assert 'href="/new?resume=solo"' in response.text
        assert "review a resume of the run that stopped there" in words(response)
