"""What the Library, the continuation form, the review and the Run screen say
about a folder, where it was wrong (web-1, web-2, web-5 to web-9).

* web-1: a continuation of a folder named in a shell — spaces, an apostrophe,
  a letter outside ASCII — was offered, and its form always refused the folder.
* web-2: a folder holding only an outline's checkpoint was "a run in
  progress" with a resume that buys the whole story, and a stopped outline's
  Run screen offered nothing.
* web-5: a copy that does not keep mtimes made a finished story "stopped
  before it finished". The labels are now `show --what checkpoint`'s, never
  file times (`tests/test_web_checkpoint_labels.py` copies real stories);
  the review says when there is nothing left to buy.
* web-6: a folder holding two stories offered a resume the CLI refuses.
* web-7: a shell-started run beside an outline filled in nothing. Its
  checkpoint says how it was started (`resume_flags`), and the form is
  filled in from that.
* web-8: "10 arcs's chapter plans" counted chapters; a continuation's
  estimate talked about an outline.
* web-9: without JavaScript, a Run page drawn by a refused POST reloaded
  itself onto the POST-only URL and got 405 JSON.
"""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_new import browser_post, words
from tests.test_web_runs import BASE, POLL, _reap, finished, run_body
from tests.test_web_screens import multi, outline_only, single

from mnp_story.cli import _name_problem
from mnp_web.app import create_app
from mnp_web.commands import name_problem
from mnp_web.forms import folder_problem
from mnp_web.library import IN_PROGRESS, Library
from mnp_web.settings import load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        kept = ("MNP_STUB_SCHEMA", "MNP_STUB_LOG")
        if name.startswith("MNP_WEB_") or (name.startswith("MNP_STUB_") and name not in kept):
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
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


def age(path: Path, seconds: float) -> None:
    """Set `path`'s mtime `seconds` into the past (negative: the future)."""
    when = time.time() - seconds
    os.utime(path, (when, when))


def checkpoint(folder: Path, state: dict | None = None, *, age_s: float = 0.0) -> Path:
    path = folder / ".work" / "story_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state or {}), encoding="utf-8")
    age(path, age_s)
    return path


def form_values(page_text: str) -> dict[str, str]:
    """The form's filled-in inputs and textareas, as a browser would post
    them; not the mode switch, which `browser_post` sets."""
    import html
    import re

    out = {}
    for tag in re.findall(r"<input[^>]*>", page_text):
        name = re.search(r'name="([^"]+)"', tag)
        value = re.search(r'value="([^"]*)"', tag)
        if name and value and 'type="radio"' not in tag and 'type="checkbox"' not in tag:
            out[name.group(1)] = html.unescape(value.group(1))
    for name, body in re.findall(
        r'<textarea[^>]*name="([^"]+)"[^>]*>(.*?)</textarea>', page_text, re.S
    ):
        if body.strip():
            out[name] = html.unescape(body.strip())
    for key in ("command", "action"):
        out.pop(key, None)
    return out


# -- web-1 ---------------------------------------------------------------------------------


SHELL_NAMES = ["The Drowned Courier", "courier's saga", "café", "saga (v2)", "story#1", "a,b"]


class TestAFolderNamedInAShell:
    @pytest.mark.parametrize("name", SHELL_NAMES)
    def test_the_continuation_form_takes_what_the_cli_takes(self, name) -> None:
        assert _name_problem(name) == "" or _name_problem(name) is None
        assert name_problem(name) is None
        assert folder_problem(name, existing=True) is None
        assert folder_problem(name) is not None, "a folder this form creates stays plain"

    def test_only_what_the_library_can_list(self) -> None:
        assert folder_problem(".drafts", existing=True)
        assert folder_problem("a/b/c/d", existing=True)
        assert folder_problem("../out", existing=True)
        assert folder_problem("con", existing=True)

    def test_its_prose_can_be_reviewed(self, client, story_schema, stories, monkeypatch):
        outline_only(stories, monkeypatch, name="The Drowned Courier")
        assert 'href="/new?from=The%20Drowned%20Courier"' in client.get("/").text
        page = client.get("/new?from=The%20Drowned%20Courier")
        assert page.status_code == 200
        values = form_values(page.text)
        assert values["output"] == values["resume_of"] == "The Drowned Courier"
        response = client.post(
            "/new/review",
            data=browser_post(story_schema, "generate", **values),
            follow_redirects=False,
        )
        assert response.status_code == 303, words(response)
        assert response.headers["location"].startswith("/review/")

    def test_its_output_must_still_be_that_folder(
        self, client, story_schema, stories, monkeypatch
    ):
        outline_only(stories, monkeypatch, name="The Drowned Courier")
        values = form_values(client.get("/new?from=The%20Drowned%20Courier").text)
        values["output"] = "Another Folder"
        response = client.post(
            "/new/review", data=browser_post(story_schema, "generate", **values)
        )
        assert response.status_code == 422


# -- web-2 ---------------------------------------------------------------------------------


class TestACheckpointAndNothingElse:
    def test_it_is_named_by_whose_it_is(self, client, stories):
        """No file at all, so only the checkpoint can say whose it is: an
        outline's, stopped before it wrote its files, is continued into the
        prose — the arc outline and every chapter, not the rest of an outline."""
        checkpoint(stories / "lamp", {"agreed": {"scope": "outline"}})
        info = Library(stories).story(stories / "lamp")
        assert info.kind == IN_PROGRESS and info.checkpoint_only
        library = client.get("/")
        assert 'href="/new?from=lamp"' in library.text
        assert "continues this outline's checkpoint" in words(library)
        story = words(client.get("/story/lamp"))
        assert "an outline's checkpoint" in story
        assert "the arc outline and every chapter, not only what is left of an outline" in story

    def test_a_prose_runs_is_a_resume(self, client, stories):
        checkpoint(
            stories / "lamp",
            {"agreed": {"scope": "prose"}, "bible": {"title": "t"}, "plans": [{}, {}]},
        )
        library = client.get("/")
        assert 'href="/new?resume=lamp"' in library.text
        assert "Only a checkpoint, and no file yet: a prose run's checkpoint" in words(library)

    def test_the_review_says_an_outlines_checkpoint_buys_the_story(
        self, client, story_schema, stories
    ):
        checkpoint(
            stories / "lamp",
            {
                "bible": {"title": "x"},
                "agreed": {"scope": "outline"},
                "costs": {"total_usd": 0.3},
            },
        )
        values = form_values(client.get("/new?resume=lamp").text)
        values["premise"] = "stub:ok"
        response = client.post(
            "/new/review",
            data=browser_post(story_schema, "generate", **values),
            follow_redirects=False,
        )
        assert response.status_code == 303, words(response)
        text = words(client.get(response.headers["location"]))
        assert "From an outline" in text
        assert "the arc outline, the chapter plans and every chapter's prose" in text

    def test_a_stopped_outline_is_offered_again(self, client, workspace):
        response = client.post(
            "/api/runs", json=run_body(premise="stub:crash", output="lamp", command="outline")
        )
        assert response.status_code == 202, response.text
        done = finished(client, response.json()["run_id"])
        assert done["resume_offer"] == "again"
        page = words(client.get(f"/runs/{done['run_id']}"))
        assert "Review starting it again" in page
        review = client.post(f"/runs/{done['run_id']}/resume", follow_redirects=False)
        assert review.status_code == 303
        notice = words(client.get(review.headers["location"]))
        assert "an outline cannot be resumed" in notice


# -- web-5 ---------------------------------------------------------------------------------


def copy_without_mtimes(src: Path, dst: Path) -> Path:
    """What `cp -r` does: every file new, written in one go."""
    shutil.copytree(src, dst, copy_function=shutil.copyfile)
    now = time.time()
    for path in dst.rglob("*"):
        os.utime(path, (now, now))
    return dst


class TestACopiedFolder:
    def test_an_outline_folder_whose_checkpoint_holds_chapters_is_a_run(
        self, client, story_schema, stories, monkeypatch
    ):
        """A later run's checkpoint beside an outline's files, however the
        files' times read: the checkpoint says it holds chapters, and the
        review continues that run."""
        path = outline_only(stories, monkeypatch, name="draft")
        checkpoint(
            path,
            {
                "bible": {},
                "outline": {},
                "plans": [{}] * 4,
                "chapters": [{}] * 2,
                "agreed": {"scope": "prose"},
                "premise": "stub:ok",
            },
        )
        now = time.time()
        for f in path.rglob("*"):
            os.utime(f, (now, now))
        library = client.get("/")
        assert 'href="/new?resume=draft"' in library.text
        assert "Run in progress or interrupted" in words(library)
        values = form_values(client.get("/new?resume=draft").text)
        response = client.post(
            "/new/review",
            data=browser_post(story_schema, "generate", **values),
            follow_redirects=False,
        )
        text = words(client.get(response.headers["location"]))
        assert "Continues the unfinished run in draft" in text

    def test_nothing_left_to_buy_is_said(self, client, stories):
        """The real pre-flight of a finished story's checkpoint: $0, 0 calls."""
        nothing = {"usd": 0.0, "calls": 0, "seconds": 0, "wall_clock": "0s", "lines": []}
        preflight = {
            "command": "generate",
            "bundle": str(stories / "done"),
            "resume": True,
            "checkpoint": {
                "chapters_written": 10,
                "spent_usd": 19.5255,
                "calls": 49,
                "blueprint": True,
                "outline": True,
                "chapter_plans": 10,
                "agreed": {"scope": "prose"},
            },
            "estimate": {
                "scope": {"remaining_only": True, "chapters_priced": 0},
                "low": nothing,
                "high": nothing,
                "confirmation_uses": "high",
            },
            "confirmation": {"required": False, "usd": 0.0, "calls": 0, "reason": None},
            "plan": {
                "target_duration_s": 3600,
                "estimated_final_s": 3600.0,
                "parts": 1,
                "chapter_count": 5,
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
            usd=0.0,
            policy={"suggested_max_cost": 19.53, "max_cost_margin": 0.5, "spent_usd": 19.5255},
            ceiling=19.53,
        )
        assert "Nothing is left to buy" in words(client.get(f"/review/{review.token}"))

    def test_gate_rounds_it_runs_again_are_never_called_no_paid_call(self, client, stories):
        """A part whose rounds the ceiling cut short: no chapter left, so $0,
        but the resume re-runs its rounds, which buy rewrites. The review said
        "confirming makes no paid call"."""
        nothing = {"usd": 0.0, "calls": 0, "seconds": 0, "wall_clock": "0s", "lines": []}
        preflight = {
            "command": "generate",
            "bundle": str(stories / "cut"),
            "resume": True,
            "checkpoint": {"chapters_written": 10, "spent_usd": 19.0, "calls": 47},
            "estimate": {
                "scope": {"remaining_only": True, "chapters_priced": 0},
                "low": nothing,
                "high": nothing,
                "confirmation_uses": "high",
            },
            "confirmation": {"required": False, "usd": 0.0, "calls": 0, "reason": None},
            "pending_gates": {"parts": [2], "rewrites_left": 4, "up_to_usd": 7.88},
            "stale_reconciliation": ["arc_4"],
            "plan": {
                "target_duration_s": 3600,
                "estimated_final_s": 3600.0,
                "parts": 1,
                "chapter_count": 5,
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
            usd=0.0,
            policy={"suggested_max_cost": 19.5, "max_cost_margin": 0.5, "spent_usd": 19.0},
            ceiling=19.5,
        )
        text = words(client.get(f"/review/{review.token}"))
        assert "Nothing is left to buy" not in text and "no paid call" not in text
        assert "No chapter is left to write, but confirming may still spend" in text
        assert "Part 2 was written in full, but its gate rounds were cut short" in text
        assert "up to 4 rewrites — up to $7.88, which the price does not include" in text
        assert "It checks arc_4 against the arcs before it again" in text


# -- web-6 ---------------------------------------------------------------------------------


def test_a_folder_with_two_stories_offers_no_resume(stories):
    path = multi(stories)
    solo = single(stories, "solo")
    for name in ("bundle.json", "script.json"):
        shutil.copy(solo / name, path / name)
    age(path / "story.json", 120)
    checkpoint(path, {}, age_s=0)
    info = Library(stories).story(path)
    assert info.ambiguous
    assert not info.unfinished_run
    assert info.continuation is None
    assert any("no resume is offered" in p for p in info.problems)


# -- web-7 ---------------------------------------------------------------------------------


def test_a_shell_run_beside_an_outline_is_filled_in_from_its_checkpoint(
    client, stories, monkeypatch
):
    """Started in a shell, fresh, over an outline: its own premise and
    settings are the ones its checkpoint records, not the outline's."""
    path = outline_only(stories, monkeypatch, name="draft")
    checkpoint(
        path,
        {
            "chapters": [{}],
            "plans": [{}] * 3,
            "bible": {"title": "A Blueprint Of Its Own"},
            "agreed": {"scope": "prose"},
            "premise": "the premise the shell run was given",
        },
    )
    page = client.get("/new?resume=draft")
    values = form_values(page.text)
    assert values["premise"] == "the premise the shell run was given"
    assert values["duration"] == "1h" and values["wpm"] == "150"
    assert "filled in from the checkpoint itself" in words(page)
    row = words(client.get("/"))
    assert "A Blueprint Of Its Own" in row
    assert "An outline run's blueprint is in this folder too" in row


# -- web-8 ---------------------------------------------------------------------------------


class TestTheWords:
    def test_chapter_plans_are_counted_as_chapter_plans(self, client, story_schema, stories):
        checkpoint(
            stories / "halfway",
            {
                "bible": {},
                "outline": {},
                "plans": [{}] * 10,
                "chapters": [{}] * 3,
                "agreed": {"scope": "prose"},
            },
        )
        values = form_values(client.get("/new?resume=halfway").text)
        values["premise"] = "stub:ok"
        response = client.post(
            "/new/review",
            data=browser_post(story_schema, "generate", **values),
            follow_redirects=False,
        )
        text = words(client.get(response.headers["location"]))
        assert "10 chapter plans" in text
        assert "arcs's" not in text

    def test_a_continuations_estimate_is_not_an_outlines(self, client, story_schema, stories):
        checkpoint(stories / "halfway", {"chapters": [{}]})
        values = form_values(client.get("/new?resume=halfway").text)
        values.pop("premise", None)
        response = client.post(
            "/new/estimate",
            data=browser_post(story_schema, "generate", **values),
            headers={"HX-Request": "true"},
        )
        text = words(response)
        assert "A continuation is priced by its own free pre-flight" in text
        assert "An outline is priced" not in text


# -- web-9 ---------------------------------------------------------------------------------


def test_a_refused_post_does_not_reload_onto_its_own_url(client, monkeypatch):
    from tests.test_web_runs import HANG_LINES, running_with

    job = running_with(
        client,
        client.post("/api/runs", json=run_body(premise="stub:hang")).json()["run_id"],
        HANG_LINES,
    )
    refused = client.post(f"/runs/{job['run_id']}/resume")
    assert refused.status_code == 409
    assert f'content="60; url=/runs/{job["run_id"]}"' in refused.text
    assert 'content="60">' not in refused.text
    client.post(f"/api/runs/{job['run_id']}/stop")
