"""The Run screen shows the heartbeat. NFR18, PRD 10.6, 12.5 "Run".

mnp-story sends a `heartbeat` at least every minute while a run goes: the pass
in flight, how long its call has been going, and the projected finish
(web-screens-docs-8). The Run screen shows the latest round of them, from the
event file without JavaScript and live over the stream with it, and says a
run whose events have stopped for longer than NFR18 allows may be stalled.
"""

from __future__ import annotations

import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_runs import (
    BASE,
    HANG_LINES,
    POLL,
    STREAM,
    _reap,
    finished,
    running_with,
    sse,
    start,
)

from mnp_core.infra.redaction import Redactor
from mnp_web.app import create_app
from mnp_web.progress import HEARTBEAT_LIMIT_S, read_run, stall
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


def words(response_or_text) -> str:
    text = getattr(response_or_text, "text", response_or_text)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def beat(ts: str, **fields) -> dict:
    return {
        "ts": ts,
        "level": "INFO",
        "event": "heartbeat",
        "message": "heartbeat",
        "stage": "chapter",
        "detail": "ch_03 (3/10): The Salt Road",
        "chapter_id": "ch_03",
        "index": 3,
        "total": 10,
        "in_call": True,
        "call_s": 245,
        "stage_s": 250,
        "elapsed_s": 1900,
        "remaining_s": 4200,
        "projected_finish": "2026-09-25T15:10:00+00:00",
        "pace": 1.12,
        "spent_usd": 4.75,
        "calls": 11,
        **fields,
    }


def events(path: Path, records: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


START = {
    "ts": "2026-09-25T13:00:00+00:00",
    "event": "run.start",
    "command": "generate",
    "max_cost": 20.0,
    "estimate_usd": 12.5,
    "resume": False,
    "ceiling_inherited": False,
    "removed": [],
}
CHAPTER = {
    "ts": "2026-09-25T13:40:00+00:00",
    "event": "progress",
    "stage": "chapter",
    "detail": "ch_03 (3/10): The Salt Road",
    "chapter_id": "ch_03",
    "index": 3,
    "total": 10,
    "spent_usd": 4.1,
    "calls": 10,
}


class TestReadingTheHeartbeat:
    def test_the_latest_round_and_the_projection(self, tmp_path):
        path = events(tmp_path / "e.jsonl", [START, CHAPTER, beat("2026-09-25T13:44:05+00:00")])
        view = read_run(path, "generate", Redactor(()), final=False)
        assert view.beat_count == 1
        [now] = view.beats
        assert now.stage == "chapter" and now.label == "Chapters"
        assert now.in_call and now.call_s == 245 and now.chapter_id == "ch_03"
        assert view.remaining_s == 4200 and view.pace == 1.12
        assert view.projected_finish == datetime(2026, 9, 25, 15, 10, tzinfo=timezone.utc)
        # It carries the spend, as progress and spend do.
        assert view.spent_usd == 4.75 and view.calls == 11

    def test_parallel_calls_are_one_round(self, tmp_path):
        records = [
            START,
            CHAPTER,
            beat("2026-09-25T13:44:05+00:00", chapter_id="ch_03"),
            beat("2026-09-25T13:44:05.2+00:00", chapter_id="ch_07", call_s=40),
            beat("2026-09-25T13:45:05+00:00", chapter_id="ch_03", call_s=305),
            beat("2026-09-25T13:45:05.1+00:00", chapter_id="ch_07", call_s=100),
        ]
        view = read_run(
            events(tmp_path / "e.jsonl", records), "generate", Redactor(()), final=False
        )
        assert [(b.chapter_id, b.call_s) for b in view.beats] == [
            ("ch_03", 305),
            ("ch_07", 100),
        ]
        assert view.beat_count == 4

    def test_a_pass_begun_since_ends_the_round(self, tmp_path):
        """The heartbeats were about the pass before it; the projection stands."""
        later = dict(CHAPTER, ts="2026-09-25T13:50:00+00:00", chapter_id="ch_04", index=4)
        path = events(
            tmp_path / "e.jsonl", [START, CHAPTER, beat("2026-09-25T13:44:05+00:00"), later]
        )
        view = read_run(path, "generate", Redactor(()), final=False)
        assert view.beats == [] and view.remaining_s == 4200

    def test_nothing_is_in_flight_after_the_last_event(self, tmp_path):
        finish = {"ts": "2026-09-25T15:00:00+00:00", "event": "run.finish", "exit_code": 0}
        path = events(
            tmp_path / "e.jsonl", [START, CHAPTER, beat("2026-09-25T13:44:05+00:00"), finish]
        )
        assert read_run(path, "generate", Redactor(()), final=True).beats == []

    def test_the_recorded_stream_has_them(self):
        view = read_run(STREAM, "generate", Redactor(()), final=True)
        # The recording's: one during the arc outline, one in each prose call
        # (ch_01's draft, its rewrite after the audit, ch_02).
        assert view.beat_count == 4
        assert [s.state for s in view.steps] == ["done"] * 5


class TestAStall:
    def old(self, path: Path, seconds: float) -> None:
        when = time.time() - seconds
        os.utime(path, (when, when))

    def test_a_quiet_file_past_the_limit_is_a_possible_stall(self, tmp_path):
        path = events(tmp_path / "e.jsonl", [START, CHAPTER, beat("2026-09-25T13:44:05+00:00")])
        self.old(path, HEARTBEAT_LIMIT_S + 120)
        view = read_run(path, "generate", Redactor(()), final=False)
        said = stall(view)
        assert said.startswith("Nothing from the run for 7 minutes, not even a heartbeat")
        assert "may be stalled" in said

    def test_within_the_limit_it_is_not(self, tmp_path):
        path = events(tmp_path / "e.jsonl", [START, CHAPTER, beat("2026-09-25T13:44:05+00:00")])
        self.old(path, 90)
        assert stall(read_run(path, "generate", Redactor(()), final=False)) == ""

    def test_a_cli_that_sends_none_is_not_called_stalled_outright(self, tmp_path):
        path = events(tmp_path / "e.jsonl", [START, CHAPTER])
        self.old(path, HEARTBEAT_LIMIT_S + 60)
        said = stall(read_run(path, "generate", Redactor(()), final=False))
        assert "has sent no heartbeat" in said
        assert "older than the heartbeat" in said and "or the run is stalled" in said

    def test_no_events_at_all_counts_from_the_start(self, tmp_path):
        view = read_run(tmp_path / "missing.jsonl", "generate", Redactor(()), final=False)
        started = datetime.now(timezone.utc) - timedelta(seconds=HEARTBEAT_LIMIT_S + 30)
        assert "has sent no heartbeat" in stall(view, started=started)
        assert stall(view, started=datetime.now(timezone.utc)) == ""


class TestTheRunScreen:
    def test_a_running_run_shows_its_heartbeat_without_javascript(
        self, client, monkeypatch, tmp_path
    ):
        release = tmp_path / "release"
        monkeypatch.setenv("MNP_STUB_RELEASE", str(release))
        job = running_with(client, start(client, output="x")["run_id"], 1)
        with open(job["events_path"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps(CHAPTER) + "\n")
            fh.write(json.dumps(beat("2026-09-25T13:44:05+00:00")) + "\n")
        page = client.get(f"/runs/{job['run_id']}")
        text = words(page)
        assert "Heartbeat at 13:44:05" in text
        assert "ch_03 (3/10): The Salt Road: 4m 05s into its current call" in text
        assert "Projected to finish about 2026-09-25 15:10 UTC" in text
        assert "1.12\u00d7 the measured time" in text
        # No script needed to see it move: the page reloads itself — to the
        # Run screen, never to the URL of a POST that drew it (web-9).
        run_id = job["run_id"]
        refresh = f'<noscript><meta http-equiv="refresh" content="60; url=/runs/{run_id}">'
        assert refresh in page.text
        assert "Possibly stalled" not in text
        release.write_text("go")
        finished(client, job["run_id"])

    def test_a_run_gone_quiet_is_said_to_be_possibly_stalled(self, client):
        job = running_with(client, start(client, "stub:hang", output="x")["run_id"], HANG_LINES)
        with open(job["events_path"], "a", encoding="utf-8") as fh:
            fh.write(json.dumps(beat("2026-09-25T13:44:05+00:00")) + "\n")
        when = time.time() - (HEARTBEAT_LIMIT_S + 200)
        os.utime(job["events_path"], (when, when))
        text = words(client.get(f"/runs/{job['run_id']}/live"))
        assert "Possibly stalled. Nothing from the run for 8 minutes" in text
        client.post(f"/runs/{job['run_id']}/stop")

    def test_a_finished_run_shows_no_heartbeat_or_stall(self, client):
        job = finished(client, start(client, output="x")["run_id"])
        page = client.get(f"/runs/{job['run_id']}")
        text = words(page)
        assert "Heartbeat at" not in text and "Possibly stalled" not in text
        assert "noscript" not in page.text
        # The heartbeats are in the event log, as every event is.
        assert "ch_02 (2/2): Yesterday's Door — 0s into a call" in text

    def test_the_stream_names_them_heartbeat(self, client):
        job = finished(client, start(client, output="x")["run_id"])
        streamed = sse(client.get(f"/api/runs/{job['run_id']}/events").text)
        assert [e["event"] for e in streamed].count("heartbeat") == 4


def test_the_script_follows_them():
    static = Path(__file__).parents[2] / "packages" / "mnp-web" / "src" / "mnp_web" / "static"
    script = (static / "run.js").read_text(encoding="utf-8")
    assert '"heartbeat"' in script
    assert "setInterval(redraw" in script, "a quiet run is redrawn to show a stall"
