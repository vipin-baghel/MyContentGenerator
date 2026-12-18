"""The Run screen tells the run's warning lines from the story's warnings. PRD 12.5 "Run".

"Warnings and errors (1)" counted the warning lines in the event stream,
while `run.finish` reported `warnings: 13` — the story's own warnings, its
continuity notes, which the bundle keeps. One number read as the other. Both
are shown, each labelled.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_runs import BASE, POLL, _reap
from tests.test_web_screens import single

from mnp_web import jobs
from mnp_web.app import create_app
from mnp_web.jobs import Job, JobIndex, utc_now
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


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def record(event: str | None, message: str, level: str = "INFO", **fields) -> str:
    body = {"ts": "2026-09-25T13:22:07+00:00", "level": level, "message": message, **fields}
    if event:
        body["event"] = event
    return json.dumps(body)


def finished_job(workspace: Path, bundle: Path, *, story_warnings: int | None) -> str:
    run_id = "r_20260925_1322_abcd"
    run_dir = workspace / "runs" / run_id
    run_dir.mkdir(parents=True)
    finish = {"verdict": "pass_with_warnings", "spent_usd": 3.8, "calls": 12, "exit_code": 0}
    if story_warnings is not None:
        finish["warnings"] = story_warnings
    lines = [
        record("run.start", "generate", command="generate", bundle=str(bundle)),
        record(None, "ch_02: the key is lost in the canal", level="WARNING"),
        record("run.finish", "pass_with_warnings", command="generate", **finish),
    ]
    (run_dir / "events.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    JobIndex(workspace / "jobs.db").create(
        Job(
            run_id=run_id,
            command="generate",
            argv=["mnp-story", "generate", f"--output={bundle}"],
            cwd=str(workspace),
            bundle=str(bundle),
            status=jobs.SUCCEEDED,
            run_dir=str(run_dir),
            argv_path=str(run_dir / "argv.json"),
            events_path=str(run_dir / "events.jsonl"),
            stdout_path=str(run_dir / "stdout.log"),
            created_at=utc_now(),
            started_at=utc_now(),
            ended_at=utc_now(),
            exit_code=0,
            verdict="pass_with_warnings",
        )
    )
    return run_id


@pytest.fixture
def page(stories, workspace, stub_program):
    def get(*, story_warnings: int | None) -> str:
        bundle = single(stories, "x")
        run_id = finished_job(workspace, bundle, story_warnings=story_warnings)
        app = create_app(
            load_settings(stories_root=stories, workspace=workspace),
            program=stub_program,
            poll_s=POLL,
        )
        with TestClient(app, base_url=BASE) as client:
            response = client.get(f"/runs/{run_id}")
            assert response.status_code == 200
            return response

    yield get
    _reap(workspace, stories)


def test_both_counts_are_shown_and_named(page):
    response = page(story_warnings=13)
    text = words(response)
    assert "Warnings and errors (1 in the event stream)" in text
    assert "The story itself carries 13 warnings, as the run reported when it finished" in text
    assert "the key is lost in the canal" in text
    assert 'href="/story/x?section=continuity"' in response.text


def test_no_story_count_is_invented(page):
    text = words(page(story_warnings=None))
    assert "Warnings and errors (1 in the event stream)" in text
    assert "The story itself carries" not in text
