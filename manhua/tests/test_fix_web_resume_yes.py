"""`--yes` goes only where the CLI would ask (PRD 12.6, `launch.cli_asks`).

The operator's confirmation admits a run; it is not itself `--yes`. A resume
within what its run already agreed to is one the CLI does not ask about, so
the web confirms it (every screen does) and starts it without `--yes` — the
CLI's own agreement stays the bound on what it buys. The stub child refuses a
paid run without `--yes` exactly where the CLI does, so such a resume must
still run to completion.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_continue_story import (
    PART_ONE,
    prefilled_ceiling,
    review_from,
    saga_checkpoint,
)
from tests.test_web_library_truth import through_part_one
from tests.test_web_new import all_jobs, confirm
from tests.test_web_runs import BASE, POLL, _reap, finished

from mnp_web import jobs
from mnp_web.app import create_app
from mnp_web.launch import cli_asks
from mnp_web.settings import load_settings

WITHIN = {**PART_ONE, "through_part": 2}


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


def resume_body(**extra) -> dict:
    return {
        "command": "generate",
        "options": {
            "premise": "premise of the saga story",
            "output": "saga",
            "resume": True,
            "through_part": 2,
            "max_cost": 10,
        },
        **extra,
    }


class TestAConfirmedResumeWithinItsAgreement:
    def test_through_the_api_starts_without_yes_and_runs(self, client, stories):
        path = through_part_one(stories)
        saga_checkpoint(path, agreed=WITHIN)
        unconfirmed = client.post("/api/runs", json=resume_body(confirm=False))
        assert unconfirmed.status_code == 428, "the server's own threshold still asks"
        usd = unconfirmed.json()["confirmation_usd"]
        started = client.post("/api/runs", json=resume_body(confirm=True, confirm_usd=usd))
        assert started.status_code == 202, started.text
        assert "--yes" not in started.json()["argv"]
        assert "--resume" in started.json()["argv"]
        done = finished(client, started.json()["run_id"])
        assert done["status"] == jobs.SUCCEEDED

    def test_through_the_review_page_starts_without_yes_and_runs(
        self, client, stories, workspace
    ):
        path = through_part_one(stories)
        saga_checkpoint(path, agreed=WITHIN)
        url = review_from(client, "/new?from=saga&part=2")
        page = client.get(url)
        started = confirm(client, url, max_cost=prefilled_ceiling(page.text))
        assert started.status_code == 303, started.text
        assert started.headers["location"].startswith("/runs/")
        [job] = all_jobs(workspace)
        assert "--resume" in job.argv and "--through-part=2" in job.argv
        assert "--yes" not in job.argv
        assert finished(client, job.run_id)["status"] == jobs.SUCCEEDED

    def test_a_resume_beyond_it_still_gets_yes(self, client, stories, workspace):
        path = through_part_one(stories)
        saga_checkpoint(path, agreed=PART_ONE)
        url = review_from(client, "/new?from=saga&part=2")
        started = confirm(client, url, max_cost="20.00")
        assert started.status_code == 303, started.text
        [job] = all_jobs(workspace)
        assert "--yes" in job.argv
        assert finished(client, job.run_id)["status"] == jobs.SUCCEEDED


class TestTheRule:
    def test_only_the_pre_flight_decides(self):
        assert cli_asks({"confirmation": {"required": True}})
        assert not cli_asks({"resume": True, "confirmation": {"required": False}})
        assert cli_asks(None), "a command with no pre-flight is taken to ask"
