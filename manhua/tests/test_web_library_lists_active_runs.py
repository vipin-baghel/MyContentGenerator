"""The Library and Story screens say what a run going now is doing. PRD 12.5.

Two things they did not know though the job index and the run's own events
did. A run into a folder that holds nothing yet — an outline's first minute
— had no Library row at all, while the Runs screen listed it. And a `generate
--resume` writing the prose of the outline in its folder was titled by the
folder's name, told the operator "a run started fresh here writes its own",
and had its spend "unknown — not known until the run writes its bundle"
though its event file carried every figure.

Whose checkpoint the folder holds — the outline's, the prose run continuing
it, or a fresh run's — is the checkpoint view's to say (`show --what
checkpoint`, answered here by the stub from the checkpoint's content), never
the files' times.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_runs import BASE, HANG_LINES, POLL, _reap, run_body, running_with, start

from mnp_web.app import create_app
from mnp_web.settings import load_settings

TITLE = "The Drowned Courier"
PREMISE = "a courier in a drowned city finds a key that opens doors onto yesterday"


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


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def row_of(page: str, rel: str) -> str:
    """The Library's table row whose folder is `rel`."""
    for row in re.findall(r"<tr class=\"kind-[^\"]*\">.*?</tr>", page, re.S):
        if f"<code>{rel}</code>" in row:
            return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", row)).split())
    raise AssertionError(f"no row for {rel}")


def outline_folder(stories: Path, name: str = "lamp") -> Path:
    """What `mnp-story outline` leaves: its files and its own checkpoint."""
    path = stories / name
    work = path / ".work"
    work.mkdir(parents=True)
    (path / "story_bible.json").write_text(json.dumps({"title": TITLE}), encoding="utf-8")
    (path / "outline.json").write_text(json.dumps({"arcs": []}), encoding="utf-8")
    (path / "plan.json").write_text(
        json.dumps({"premise": PREMISE, "target_duration_s": 3600, "parts": 1}),
        encoding="utf-8",
    )
    state = work / "story_state.json"
    state.write_text(
        json.dumps(
            {
                "premise": PREMISE,
                "bible": {"title": TITLE},
                "outline": {"arcs": []},
                "costs": {"total_usd": 0.57, "calls": 3},
                "agreed": {"scope": "outline", "through_part": None, "max_cost": 2.0},
            }
        ),
        encoding="utf-8",
    )
    return path


def saved_by_a_run(path: Path, *, title: str = TITLE) -> None:
    """The checkpoint a run saves as it opens: a prose run's. Continuing the
    outline's (`generate --resume`), it holds the outline's blueprint; started
    fresh, a blueprint of its own."""
    state = path / ".work" / "story_state.json"
    held = json.loads(state.read_text(encoding="utf-8"))
    held["bible"] = {"title": title}
    held["agreed"] = {"scope": "prose", "through_part": None, "max_cost": 9.0}
    state.write_text(json.dumps(held), encoding="utf-8")


# -- A1: a run with nothing on disk yet ---------------------------------------------------


class TestARunWithNothingWrittenYet:
    def test_it_has_a_row(self, client, stories, monkeypatch):
        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:hang")
        run_id = start(client, premise=PREMISE, output="fresh")["run_id"]
        running_with(client, run_id, HANG_LINES)
        assert not (stories / "fresh").exists()
        page = client.get("/")
        row = row_of(page.text, "fresh")
        assert "Run started, nothing written yet" in row
        assert f"Run {run_id} (generate) is running on this folder" in row
        assert "has written nothing here yet" in row
        assert "Not written yet" in row
        # Its spend, from the run's own events (the stub's fourth: $0.3412).
        assert "$0.34 so far" in row
        # No Story screen to link to: there is nothing to read.
        assert 'href="/story/fresh"' not in page.text
        assert f'href="/runs/{run_id}"' in page.text
        assert not (stories / "fresh").exists(), "a page view writes nothing"

    def test_without_a_run_there_is_no_row(self, client):
        assert "Run started, nothing written yet" not in client.get("/").text


# -- A2: the prose of an outline, being written -------------------------------------------


class TestTheProseOfAnOutlineBeingWritten:
    def test_the_library_titles_it_by_the_outline(self, client, stories, monkeypatch):
        path = outline_folder(stories)
        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:hang")
        run_id = start(client, premise=PREMISE, output="lamp", resume=True)["run_id"]
        running_with(client, run_id, HANG_LINES)
        saved_by_a_run(path)
        page = client.get("/")
        row = row_of(page.text, "lamp")
        assert row.startswith(TITLE)
        assert f"Run {run_id} is running, writing the prose of this outline" in row
        assert "one started fresh here writes its own" not in row
        assert "$0.34 so far" in row
        assert "not known until the run writes its bundle" not in row

    def test_the_story_screen_says_so_too(self, client, stories, monkeypatch):
        path = outline_folder(stories)
        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:hang")
        run_id = start(client, premise=PREMISE, output="lamp", resume=True)["run_id"]
        running_with(client, run_id, HANG_LINES)
        saved_by_a_run(path)
        page = client.get("/story/lamp")
        assert f"<h1>{TITLE}</h1>" in page.text
        text = words(page)
        assert "writing the prose of this outline" in text
        assert "are an earlier" not in text
        assert "$0.34" in text
        assert "unknown — not known until the run writes its bundle" not in text
        tab = words(client.get("/story/lamp?section=blueprint"))
        assert "whose prose run" in tab
        assert "which may not be what the run here is writing" not in tab

    def test_before_the_run_saves_it_is_still_the_outline(self, client, stories, monkeypatch):
        """Its first moment: the checkpoint is the outline's until the run
        saves its own, so the folder is shown as the outline it is, with the
        run going on it — never guessed at from the run's request."""
        outline_folder(stories)
        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:hang")
        run_id = start(client, premise=PREMISE, output="lamp", resume=True)["run_id"]
        running_with(client, run_id, HANG_LINES)
        row = row_of(client.get("/").text, "lamp")
        assert "Outline only" in row
        assert f"Run {run_id} is running on this story" in row

    def test_a_fresh_run_there_is_not_called_the_outline_s(self, client, stories, monkeypatch):
        path = outline_folder(stories)
        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:hang")
        body = run_body(premise=PREMISE, output="lamp")
        asked = client.post("/api/runs", json=body)
        assert asked.status_code == 428, asked.text  # it replaces the checkpoint
        body["confirm_effects"] = asked.json()["effects_digest"]
        response = client.post("/api/runs", json=body)
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        running_with(client, run_id, HANG_LINES)
        saved_by_a_run(path, title="A Blueprint Of Its Own")
        row = row_of(client.get("/").text, "lamp")
        assert row.startswith("A Blueprint Of Its Own"), "its checkpoint's own blueprint"
        assert "writing the prose of this outline" not in row
        assert f"“{TITLE}”" in row and "was started fresh, not from that outline" in row
        assert "$0.34" in row, "the spend is the run's either way"
