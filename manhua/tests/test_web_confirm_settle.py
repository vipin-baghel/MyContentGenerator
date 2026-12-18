"""A second press of Confirm never says "no run" while the first is starting one. PRD 12.6.

The second press waits for the first, but only so long, and the first re-runs
the pre-flight inside `start_run`, which may take longer (a cold disk, a slow
`claude` lookup). When the wait ran out the page said "it did not start a
run", and seconds later the first press started it: an operator told that
might review and confirm again. Scaled down here: a short wait, a slow start.
"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_new import review, words
from tests.test_web_runs import BASE, POLL, _reap, wait_for

from mnp_web.app import create_app
from mnp_web.jobs import JobIndex
from mnp_web.routes import new
from mnp_web.settings import load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def workspace(tmp_path) -> Path:
    return (tmp_path / "ws").resolve()


@pytest.fixture
def client(tmp_path, workspace, stub_program):
    stories = (tmp_path / "stories").resolve()
    stories.mkdir()
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


def test_a_second_press_while_the_first_is_starting(
    client, story_schema, workspace, monkeypatch
):
    url = review(client, story_schema)
    token = url.rsplit("/", 1)[1]
    slow_start, real_start = threading.Event(), new.start_run

    def slow(**kwargs):
        slow_start.set()
        time.sleep(1.5)
        return real_start(**kwargs)

    monkeypatch.setattr(new, "start_run", slow)
    monkeypatch.setattr(new, "_SETTLE_WAIT_S", 0.2)

    first: dict = {}

    def press() -> None:
        first["response"] = client.post(
            url, data={"max_cost": "3.75", "confirm": "yes"}, follow_redirects=False
        )

    presser = threading.Thread(target=press)
    presser.start()
    slow_start.wait(10)

    second = client.post(
        url, data={"max_cost": "3.75", "confirm": "yes"}, follow_redirects=False
    )
    text = words(second)
    assert second.status_code == 409
    assert "did not start a run" not in text
    assert "still being acted on" in text and "will not start a second run" in text
    assert f'content="3;url=/review/{token}"' in second.text, "it follows the first press"

    # The review page itself says the same while the first is going.
    during = client.get(url, follow_redirects=False)
    assert "did not start a run" not in words(during)

    presser.join(20)
    assert first["response"].status_code == 303
    run_url = first["response"].headers["location"]
    assert run_url.startswith("/runs/")
    # One run, and the review now goes to it.
    wait_for(lambda: len(JobIndex(workspace / "jobs.db").list()) == 1)
    assert client.get(url, follow_redirects=False).headers["location"] == run_url


def test_a_press_that_settled_with_no_run_still_says_so(client, story_schema, workspace):
    """A refusal is settled: then "it did not start a run" is true."""
    url = review(client, story_schema)
    unticked = client.post(url, data={"max_cost": "3.75"}, follow_redirects=False)
    assert unticked.status_code == 303  # a fresh review, nothing started
    again = client.post(
        url, data={"max_cost": "3.75", "confirm": "yes"}, follow_redirects=False
    )
    assert again.status_code == 409
    assert "did not start a run" in words(again)
    assert JobIndex(workspace / "jobs.db").list() == []
