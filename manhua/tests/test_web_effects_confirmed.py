"""A confirmation covers what a run does to its folder, not only its price
(money-4), and `/resume` never quietly buys a story again (money-5).

`start_run` re-ran the pre-flight at confirm time but compared only the
price. A review stays confirmable for two hours; if a shell run, or another
tab, wrote a finished story or a checkpoint of paid chapters into the folder
meanwhile, confirming started a run that deleted or replaced it though the
page had listed nothing. Now the review's effects travel with the
confirmation (`launch.effects_digest`), a changed folder opens a fresh
review saying what changed, and an API client must echo the digest of a
run that deletes files or replaces a checkpoint.

`POST /api/runs/{id}/resume` for a run that left no checkpoint started the
same request from the beginning, at full price, under the name "resume",
with a 428 that said nothing of it. It is refused unless asked for with
`again: true`, and the 428 then says so.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_new import all_jobs, browser_post, confirm, words
from tests.test_web_runs import BASE, POLL, STUB_USD, _reap, finished, run_body, stub_runs

from mnp_web.app import create_app
from mnp_web.launch import destructive, effects, effects_changed, effects_digest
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


def review_url(client, schema, **given) -> str:
    given.setdefault("premise", "stub:ok")
    response = client.post(
        "/new/review", data=browser_post(schema, "generate", **given), follow_redirects=False
    )
    assert response.status_code == 303, words(response)
    return response.headers["location"]


def finished_story_in(folder: Path) -> None:
    part = folder / "part_01"
    part.mkdir(parents=True)
    (part / "script.json").write_text("{}", encoding="utf-8")
    (part / "bundle.json").write_text("{}", encoding="utf-8")


class TestTheFacts:
    def test_what_is_compared(self) -> None:
        before = {"removes": [], "replaces": [], "checkpoint_replaced": False}
        after = {
            "removes": ["/s/x/part_01/script.json"],
            "replaces": ["/s/x/.work/story_state.json"],
            "checkpoint_replaced": True,
            "checkpoint_replaced_chapters": 6,
        }
        assert effects_digest(before) != effects_digest(after)
        assert not destructive(before) and destructive(after)
        said = " ".join(effects_changed(before, after))
        assert "deletes 1 more file" in said
        assert "6 paid chapter(s)" in said
        assert effects(None)["removes"] == []
        assert effects_digest(None) is None


class TestAReviewLeftOpen:
    def test_a_story_written_meanwhile_is_not_deleted_by_the_confirmation(
        self, client, story_schema, stories, workspace, tmp_path
    ):
        url = review_url(client, story_schema, output="y", force="on")
        page = client.get(url)
        assert "Deleted when the new story is written" not in words(page)
        finished_story_in(stories / "y")

        response = confirm(client, url)
        assert response.status_code == 303
        location = response.headers["location"]
        assert location.startswith("/review/"), "a fresh review, not a run"
        fresh = client.get(location)
        said = words(fresh)
        assert "The folder changed since this page was drawn" in said
        assert "Deleted when the new story is written" in said
        assert all_jobs(workspace) == []
        assert stub_runs(tmp_path) == []
        assert (stories / "y" / "part_01" / "script.json").is_file()

    def test_a_checkpoint_written_meanwhile_is_not_replaced_unasked(
        self, client, story_schema, stories, workspace
    ):
        url = review_url(client, story_schema, output="x")
        state = stories / "x" / ".work" / "story_state.json"
        state.parent.mkdir(parents=True)
        state.write_text("{}", encoding="utf-8")
        response = confirm(client, url)
        assert response.headers["location"].startswith("/review/")
        assert "replaces a checkpoint" in words(client.get(response.headers["location"]))
        assert all_jobs(workspace) == []

    def test_the_fresh_review_can_be_confirmed(self, client, story_schema, stories, workspace):
        url = review_url(client, story_schema, output="y", force="on")
        finished_story_in(stories / "y")
        fresh = confirm(client, url).headers["location"]
        started = confirm(client, fresh)
        assert started.headers["location"].startswith("/runs/")
        assert len(all_jobs(workspace)) == 1

    def test_an_unchanged_folder_starts_as_before(self, client, story_schema, workspace):
        url = review_url(client, story_schema, output="z")
        assert confirm(client, url).headers["location"].startswith("/runs/")
        assert len(all_jobs(workspace)) == 1


class TestTheApi:
    def test_a_destructive_run_needs_its_effects_echoed(self, client, stories, workspace):
        finished_story_in(stories / "y")
        body = run_body(output="y", force=True)
        asked = client.post("/api/runs", json=body)
        assert asked.status_code == 428
        payload = asked.json()
        assert payload["error"] == "EffectsUnconfirmed"
        assert payload["effects"]["removes"]
        assert all_jobs(workspace) == []

        wrong = client.post("/api/runs", json={**body, "confirm_effects": "0" * 16})
        assert wrong.status_code == 428 and wrong.json()["error"] == "EffectsChanged"

        started = client.post(
            "/api/runs", json={**body, "confirm_effects": payload["effects_digest"]}
        )
        assert started.status_code == 202, started.text

    def test_a_run_that_changes_nothing_needs_nothing_more(self, client):
        assert client.post("/api/runs", json=run_body(output="fresh")).status_code == 202


class TestResumeWithNothingToResume:
    def stopped_before_its_checkpoint(self, client, monkeypatch) -> dict:
        response = client.post("/api/runs", json=run_body(premise="stub:crash", output="x"))
        assert response.status_code == 202, response.text
        done = finished(client, response.json()["run_id"])
        assert done["resume_offer"] == "again"
        return done

    def test_it_is_refused_unless_asked_for_by_name(self, client, monkeypatch, workspace):
        done = self.stopped_before_its_checkpoint(client, monkeypatch)
        refused = client.post(
            f"/api/runs/{done['run_id']}/resume",
            json={"confirm": True, "confirm_usd": STUB_USD},
        )
        assert refused.status_code == 409
        body = refused.json()
        assert body["error"] == "NothingToResume" and body["offer"] == "again"
        assert "full price" in body["detail"]
        assert len(all_jobs(workspace)) == 1

    def test_asked_for_it_says_what_it_buys(self, client, monkeypatch, stories):
        done = self.stopped_before_its_checkpoint(client, monkeypatch)
        state = stories / "x" / ".work" / "story_state.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({}), encoding="utf-8")
        # An older checkpoint it would replace, as the CLI's pre-flight says.
        old = done["started_at"]
        assert old
        stamp = os.path.getmtime(state) - 3600
        os.utime(state, (stamp, stamp))
        asked = client.post(f"/api/runs/{done['run_id']}/resume", json={"again": True})
        assert asked.status_code == 428
        detail = asked.json()["detail"]
        assert "not a resume" in detail and "full price" in detail
        assert "replaces the checkpoint" in detail
