"""What a run that did not finish is offered: a resume only where one can start.
PRD 12.4, 12.5 "Run".

Two dead ends are closed here. A run that stopped or failed before its first
checkpoint was offered "Review a resume", which the CLI always refuses with
nothing to resume; it is offered as itself again instead. And a run whose
story a later run has since written to — a resume that went on to finish it
— kept offering a resume, quoted and confirmable as the whole story again;
it offers nothing, and says which run has taken over. Every child is the
stub, and nothing can spend.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_runs import (
    BASE,
    HANG_LINES,
    POLL,
    STUB_USD,
    _reap,
    finished,
    running_with,
    start,
)

from mnp_web import jobs
from mnp_web.app import create_app
from mnp_web.jobs import Job, JobIndex, utc_now
from mnp_web.launch import AGAIN, RESUME, superseded_by
from mnp_web.settings import load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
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


def checkpoint(stories: Path, folder: str = "x") -> Path:
    state = stories / folder / ".work" / "story_state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"costs": {"total_usd": 1.2, "calls": 5}}), encoding="utf-8")
    return state


def stopped(client, monkeypatch, *, output: str = "x") -> dict:
    """A run of the ordinary scenario the environment names, stopped."""
    monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:hang")
    job = running_with(client, start(client, premise="a courier", output=output)["run_id"], 5)
    client.post(f"/api/runs/{job['run_id']}/stop")
    return client.get(f"/api/runs/{job['run_id']}").json()


class TestNothingToResume:
    def test_a_run_that_stopped_before_its_first_checkpoint_is_offered_again(
        self, client, monkeypatch, workspace
    ):
        job = stopped(client, monkeypatch)
        assert (job["status"], job["resume_offer"]) == (jobs.STOPPED, AGAIN)
        page = words(client.get(f"/runs/{job['run_id']}"))
        assert "Review a resume" not in page
        assert "before it wrote its first checkpoint, so there is nothing to resume" in page
        assert "Review starting it again" in page

        review = client.post(f"/runs/{job['run_id']}/resume", follow_redirects=False)
        assert review.status_code == 303, words(review)
        text = words(client.get(review.headers["location"]))
        assert "again from the beginning" in text
        assert "--resume" not in text

        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:ok")
        started = client.post(
            review.headers["location"],
            data={"max_cost": "5.00", "confirm": "yes"},
            follow_redirects=False,
        )
        assert started.status_code == 303, words(started)
        again = client.get(f"/api/runs/{started.headers['location'].rsplit('/', 1)[1]}").json()
        assert "--resume" not in again["argv"]
        assert again["resumes_run_id"] == job["run_id"]
        assert finished(client, again["run_id"])["status"] == jobs.SUCCEEDED

    def test_the_api_starts_it_again_rather_than_a_resume_the_cli_refuses(
        self, client, monkeypatch
    ):
        job = stopped(client, monkeypatch)
        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:ok")
        # Asked for by name (money-5): unnamed, it is refused, not bought.
        again = client.post(
            f"/api/runs/{job['run_id']}/resume",
            json={"confirm": True, "confirm_usd": STUB_USD, "again": True},
        )
        assert again.status_code == 202, again.text
        assert "--resume" not in again.json()["argv"]


class TestSuperseded:
    def test_a_resume_that_finished_the_story_ends_the_offer(
        self, client, monkeypatch, stories
    ):
        x = stopped(client, monkeypatch)
        checkpoint(stories)
        assert client.get(f"/api/runs/{x['run_id']}").json()["resume_offer"] == RESUME

        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:ok")
        y = client.post(
            f"/api/runs/{x['run_id']}/resume",
            json={"confirm": True, "confirm_usd": STUB_USD},
        ).json()
        assert "--resume" in y["argv"]
        assert finished(client, y["run_id"])["status"] == jobs.SUCCEEDED

        now = client.get(f"/api/runs/{x['run_id']}").json()
        assert now["resumable"] is False and now["resume_offer"] is None
        assert now["superseded_by"] == y["run_id"]
        listed = {r["run_id"]: r for r in client.get("/api/runs").json()}
        assert listed[x["run_id"]]["resumable"] is False

        page = words(client.get(f"/runs/{x['run_id']}"))
        assert "Review a resume" not in page
        assert f"Run {y['run_id']} has run on this story since and finished" in page

        refused = client.post(f"/api/runs/{x['run_id']}/resume", json={"confirm": True})
        assert refused.status_code == 409
        assert refused.json()["superseded_by"] == y["run_id"]
        assert client.post(f"/runs/{x['run_id']}/resume").status_code == 409

    def test_a_run_going_on_the_story_ends_it_too_and_the_latest_offers_it(
        self, client, monkeypatch, stories
    ):
        x = stopped(client, monkeypatch)
        checkpoint(stories)
        y = client.post(
            f"/api/runs/{x['run_id']}/resume",
            json={"confirm": True, "confirm_usd": STUB_USD},
        ).json()
        running_with(client, y["run_id"], HANG_LINES)
        assert client.get(f"/api/runs/{x['run_id']}").json()["resume_offer"] is None
        client.post(f"/api/runs/{y['run_id']}/stop")
        # Stopped, the resume is the latest run on the story: it offers the
        # resume, and the run it continued still does not.
        assert client.get(f"/api/runs/{y['run_id']}").json()["resume_offer"] == RESUME
        assert client.get(f"/api/runs/{x['run_id']}").json()["resume_offer"] is None

    def test_a_later_run_that_never_started_supersedes_nothing(self, stories):
        def job(run_id: str, *, started: bool, status: str) -> Job:
            return Job(
                run_id=run_id,
                command="generate",
                argv=["mnp-story"],
                cwd=".",
                bundle=str(stories / "x"),
                status=status,
                run_dir=".",
                argv_path=".",
                events_path=".",
                stdout_path=".",
                created_at=utc_now(),
                started_at=utc_now() if started else None,
            )

        x = job("r_x", started=True, status=jobs.STOPPED)
        never = job("r_never", started=False, status=jobs.STOPPED)
        other = Job(**{**never.__dict__, "run_id": "r_o", "bundle": str(stories / "y")})
        assert superseded_by(x, [never, other, x]) is None
        later = job("r_later", started=True, status=jobs.FAILED)
        assert superseded_by(x, [later, never, x]) == later
        # Older runs never supersede a newer one.
        assert superseded_by(x, [x, later]) is None

    def test_a_regeneration_or_an_audit_on_the_folder_supersedes_nothing(self, stories):
        """Both run on the story's folder and leave its checkpoint's
        continuation as it was, and offer none of their own: counted, a
        regeneration hid a stopped run's Resume and a part-at-a-time
        story's Buy part N, and the API's resume was a 409."""
        base = dict(
            argv=["mnp-story"],
            cwd=".",
            bundle=str(stories / "x"),
            run_dir=".",
            argv_path=".",
            events_path=".",
            stdout_path=".",
            created_at=utc_now(),
            started_at=utc_now(),
        )
        x = Job(run_id="r_x", command="generate", status=jobs.STOPPED, **base)
        regen = Job(run_id="r_regen", command="regen-chapter", status=jobs.SUCCEEDED, **base)
        audit = Job(run_id="r_audit", command="audit", status=jobs.FAILED, **base)
        assert superseded_by(x, [audit, regen, x]) is None
        resumed = Job(run_id="r_y", command="generate", status=jobs.RUNNING, **base)
        assert superseded_by(x, [regen, resumed, x]) == resumed


def test_the_index_order_is_what_later_means(workspace):
    """`JobIndex.list` is newest first, which `superseded_by` relies on."""
    index = JobIndex(workspace / "jobs.db")
    for n in range(3):
        index.create(
            Job(
                run_id=f"r_{n}",
                command="generate",
                argv=["x"],
                cwd=".",
                bundle=None,
                status=jobs.QUEUED,
                run_dir=".",
                argv_path=".",
                events_path=".",
                stdout_path=".",
                created_at="2026-01-01T00:00:00Z",
            )
        )
    assert [j.run_id for j in index.list()] == ["r_2", "r_1", "r_0"]
