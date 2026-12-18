"""A request too long for a command line says so. PRD 12.6, NFR20.

A premise pasted whole past the operating system's command-line limit
(32,767 characters on Windows) failed in CreateProcess, and every OSError
there was reported as `ProgramMissing` / 503 — "mnp-story is not installed" —
for a program that was there. Nothing was ever spent; only the label and the
status were wrong. The CLI refuses a premise that long anyway (the contract
bound), so there is no longer form to suggest: it is shortened.
"""

from __future__ import annotations

import errno
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from tests.test_web_runs import BASE, POLL, _reap

from mnp_web import runs
from mnp_web.app import create_app
from mnp_web.programs import command_too_long
from mnp_web.runs import launch_failure
from mnp_web.settings import load_settings
from mnp_web.storycli import StoryCLI, StoryCLIError


def too_long() -> OSError:
    if os.name == "nt":
        return FileNotFoundError(2, "The filename or extension is too long", None, 206)
    return OSError(errno.E2BIG, "Argument list too long")


class TestTellingItApart:
    def test_the_limit_is_not_a_missing_program(self):
        assert command_too_long(too_long())
        assert not command_too_long(FileNotFoundError(errno.ENOENT, "No such file"))

    def test_a_free_command_says_the_request_is_too_long(self, monkeypatch):
        def refuse(*args, **kwargs):
            raise too_long()

        monkeypatch.setattr(subprocess, "run", refuse)
        cli = StoryCLI([sys.executable, "-c", "pass"])
        with pytest.raises(StoryCLIError) as caught:
            cli.run(["generate", "--dry-run", "--json", "--premise=" + "x" * 40_000])
        assert caught.value.error == "CommandTooLong"
        assert caught.value.status == 422
        assert "too long" in caught.value.detail and "premise" in caught.value.detail

    def test_a_missing_program_is_still_one(self, monkeypatch):
        def missing(*args, **kwargs):
            raise FileNotFoundError(errno.ENOENT, "No such file or directory")

        monkeypatch.setattr(subprocess, "run", missing)
        with pytest.raises(StoryCLIError) as caught:
            StoryCLI(["no-such-program"]).run(["schema", "--json"])
        assert (caught.value.error, caught.value.status) == ("ProgramMissing", 503)

    def test_a_run_that_cannot_start_says_why(self):
        assert "too long to pass on a command line" in launch_failure("mnp-story", too_long())
        missing = launch_failure("mnp-story", FileNotFoundError(errno.ENOENT, "No such file"))
        assert missing.startswith("could not start mnp-story: ")
        assert "too long" not in missing


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def client(tmp_path, stub_program):
    stories = (tmp_path / "stories").resolve()
    stories.mkdir()
    workspace = (tmp_path / "ws").resolve()
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
    )
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


@pytest.mark.skipif(os.name != "nt", reason="the 32,767-character limit is Windows'")
def test_a_pasted_synopsis_is_a_422_not_a_missing_program(client):
    body = {"command": "outline", "options": {"premise": "x" * 40_000, "output": "o"}}
    response = client.post("/api/dry-run", json=body)
    assert response.status_code == 422, response.text
    assert response.json()["error"] == "CommandTooLong"
    page = client.post(
        "/new/review",
        data={"command": "outline", "premise": "x" * 40_000, "output": "o", "action": "review"},
    )
    assert page.status_code == 422
    assert "too long to pass to mnp-story on a command line" in page.text
    assert "mnp-story refused" not in page.text, "it never ran, so it refused nothing"


def test_a_queued_run_that_cannot_start_is_failed_with_the_reason(client, monkeypatch):
    def refuse(argv, **kwargs):
        raise too_long()

    monkeypatch.setattr(runs, "_launch", refuse)
    response = client.post(
        "/api/runs",
        json={
            "command": "generate",
            "options": {"premise": "p", "output": "x", "max_cost": 5},
            "confirm": True,
            "confirm_usd": 2.5,
        },
    )
    assert response.status_code == 202, response.text
    job = client.get(f"/api/runs/{response.json()['run_id']}").json()
    assert job["status"] == "failed"
    assert "too long to pass on a command line" in job["error"]
