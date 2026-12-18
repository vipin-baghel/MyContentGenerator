"""The Run screen and the runs list. PRD 12.4, 12.5 "Run".

Every run is the stub child replaying the recorded `--log-json` stream
(`tests/fixtures/story_events.jsonl`), so what the page shows — progress by
pass, spend against the ceiling, the warnings — is checked against a stream
of the shape the CLI emits, fields and all.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.conftest import write_story_bundle
from tests.test_web_runs import (
    BASE,
    HANG_LINES,
    POLL,
    STREAM,
    STREAM_LINES,
    _reap,
    finished,
    lines_in,
    running_with,
    sse,
    start,
)

from mnp_core.infra.redaction import Redactor
from mnp_web import jobs
from mnp_web.app import create_app
from mnp_web.jobs import JobIndex
from mnp_web.progress import read_run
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


def words_of(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def log_lines(response) -> int:
    """Lines in the page's event log."""
    log = re.search(r'<ol id="run-log".*?</ol>', response.text, re.S).group(0)
    return len(re.findall(r"<li class=\"log-(?:info|warning|error)\"", log))


class TestAFinishedRun:
    def test_the_page_is_complete_without_javascript(self, client):
        run_id = finished(client, start(client, output="x")["run_id"])["run_id"]
        page = client.get(f"/runs/{run_id}")
        assert page.status_code == 200
        text = words(page)
        assert "mnp-story generate into x" in text
        assert "Succeeded" in text and "Pass with warnings" in text
        assert "Exit code 0" in text
        # Progress by pass, read from the events' own fields.
        assert re.search(r"done Blueprint", text)
        assert "Chapter plans arc 2 of 2" in text
        assert "Chapters chapter 2 of 2" in text
        # Spend against the ceiling the run announced.
        assert "$6.27 of a $20.00 ceiling" in text and "14 calls" in text
        # Elapsed time, one of the four things PRD 12.5 lists for the screen.
        assert re.search(r"Elapsed (\d+m )?\d+s", text), "started to ended, not a dash"
        # Warnings, streamed from the child.
        assert "Warnings and errors (2 in the event stream)" in text
        assert "the key is lost in the canal" in text
        # Every line, backfilled; and no live stream for a run that is over.
        assert log_lines(page) == STREAM_LINES
        assert "data-run-events" not in page.text
        assert "run.js" not in page.text

    def test_the_verdict_links_to_the_story(self, client, stories):
        write_story_bundle(stories / "x")
        run_id = finished(client, start(client, output="x", force=True)["run_id"])["run_id"]
        page = client.get(f"/runs/{run_id}").text
        assert 'href="/story/x"' in page
        assert "Read the story" in page

    def test_a_failure_says_why(self, client):
        run_id = finished(client, start(client, premise="stub:error")["run_id"])["run_id"]
        text = words(client.get(f"/runs/{run_id}"))
        assert "Failed" in text
        assert "ProviderError: claude CLI exited 1: overloaded" in text
        assert "stopped here" in text, "the pass it died in is marked"

    def test_the_command_line_to_reproduce_it_is_offered(self, client):
        run_id = finished(client, start(client, output="x")["run_id"])["run_id"]
        text = words(client.get(f"/runs/{run_id}"))
        assert "Run it again from a shell" in text
        assert "--max-cost=5" in text and "--log-json" in text

    def test_an_unknown_run_is_not_found(self, client):
        assert client.get("/runs/r_nope").status_code == 404
        assert client.get("/runs/r_nope/live").status_code == 404


class TestALiveRun:
    def test_the_page_backfills_then_the_stream_continues_after_it(
        self, client, monkeypatch, tmp_path
    ):
        release = tmp_path / "release"
        monkeypatch.setenv("MNP_STUB_RELEASE", str(release))
        job = running_with(client, start(client, output="x")["run_id"], 1)
        page = client.get(f"/runs/{job['run_id']}")
        rendered = log_lines(page)
        assert rendered == 1
        events = f'data-run-events="/api/runs/{job["run_id"]}/events?after=1"'
        assert events in page.text
        assert f'data-run-live="/runs/{job["run_id"]}/live"' in page.text
        assert "run.js" in page.text
        assert "Running" in words(page)
        release.write_text("go")
        streamed = sse(client.get(f"/api/runs/{job['run_id']}/events?after={rendered}").text)
        ids = [e["id"] for e in streamed if "id" in e]
        assert ids == [str(n) for n in range(2, STREAM_LINES + 1)], (
            "nothing twice, nothing lost"
        )
        assert streamed[-1]["event"] == "end"

    def test_the_live_panel_is_the_page_s_own_partial(self, client):
        job = running_with(
            client, start(client, premise="stub:hang", output="x")["run_id"], HANG_LINES
        )
        live = client.get(f"/runs/{job['run_id']}/live")
        assert live.status_code == 200
        assert "<html" not in live.text
        assert live.headers["cache-control"] == "no-store"
        text = words(live)
        assert "Running" in text
        assert "now Arc outline" in text and "to come Chapter plans" in text
        assert "$0.34 of a $20.00 ceiling" in text, "spend as of the last event"

    def test_the_script_follows_with_eventsource_and_last_event_id(self, client):
        script = client.get("/static/run.js")
        assert script.status_code == 200
        body = script.text
        assert "new EventSource(eventsUrl)" in body
        assert "lastEventId" in body
        assert "textContent" in body and "innerHTML = html" in body
        assert 'addEventListener("end"' in body
        # Redrawn on a clock too: a prose call is ten minutes with no event,
        # and Elapsed must not freeze through it.
        assert "setInterval(redraw, REFRESH_MS)" in body and "clearInterval" in body
        # One scope, so a `var` named like a function replaces it: the timer
        # once took the name of the timestamp formatter, and every event
        # after that threw before it reached the log.
        functions = set(re.findall(r"\bfunction\s+(\w+)\s*\(", body))
        variables = set(re.findall(r"\bvar\s+(\w+)\s*=", body))
        assert functions and not functions & variables, functions & variables

    def test_stop_asks_first_then_stops_the_run(self, client):
        job = running_with(
            client, start(client, premise="stub:hang", output="x")["run_id"], HANG_LINES
        )
        page = client.get(f"/runs/{job['run_id']}").text
        assert re.search(r'<details class="stop">\s*<summary[^>]*>Stop this run', page)
        response = client.post(f"/runs/{job['run_id']}/stop", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == f"/runs/{job['run_id']}"
        assert client.get(f"/api/runs/{job['run_id']}").json()["status"] == jobs.STOPPED
        assert "Stopped on request" in words(client.get(f"/runs/{job['run_id']}"))


class TestResume:
    def stopped(self, client, stories) -> dict:
        job = running_with(
            client, start(client, premise="stub:hang", output="x")["run_id"], HANG_LINES
        )
        client.post(f"/runs/{job['run_id']}/stop")
        return job

    def test_a_stopped_run_offers_a_resume_through_review(self, client, stories, workspace):
        job = self.stopped(client, stories)
        # A resume only where one can start: the run's checkpoint is there.
        # (Before it, the run is offered as itself again: tests/test_resume_offer.py.)
        state = stories / "x" / ".work" / "story_state.json"
        state.parent.mkdir(parents=True)
        state.write_text("{}", encoding="utf-8")
        page = words(client.get(f"/runs/{job['run_id']}"))
        assert "Review a resume" in page

        response = client.post(f"/runs/{job['run_id']}/resume", follow_redirects=False)
        assert response.status_code == 303
        review_url = response.headers["location"]
        assert review_url.startswith("/review/")
        assert len(JobIndex(workspace / "jobs.db").list()) == 1, "a review starts nothing"
        text = words(client.get(review_url))
        assert f"Continues run {job['run_id']}" in text
        assert "--resume" in text
        assert "Back to the run" in text

        # The ceiling the stopped run had is carried over and prefilled.
        assert 'value="5.00"' in client.get(review_url).text
        started = client.post(
            review_url, data={"max_cost": "5.00", "confirm": "yes"}, follow_redirects=False
        )
        assert started.status_code == 303
        new_id = started.headers["location"].rsplit("/", 1)[1]
        again = client.get(f"/api/runs/{new_id}").json()
        assert again["resumes_run_id"] == job["run_id"]
        assert "--resume" in again["argv"] and "--yes" in again["argv"]
        assert f"Continues {job['run_id']}" in words(client.get(f"/runs/{new_id}"))
        assert new_id in client.get(f"/runs/{job['run_id']}").text

    def test_a_resume_is_never_prefilled_with_a_ceiling_already_spent(
        self, client, stories, workspace
    ):
        """After a ceiling stop the checkpoint has spent the ceiling, which a
        resume counts: prefilled, the old figure would stop it at once."""
        job = self.stopped(client, stories)  # started with max_cost 5
        state = stories / "x" / ".work" / "story_state.json"
        state.parent.mkdir(parents=True)
        state.write_text(
            json.dumps({"costs": {"total_usd": 5.03, "calls": 30}, "chapters": [{}] * 4}),
            encoding="utf-8",
        )
        review_url = client.post(
            f"/runs/{job['run_id']}/resume", follow_redirects=False
        ).headers["location"]
        page = client.get(review_url)
        text = words(page)
        assert "Spent so far $5.03 over 30 calls, 4 chapters written" in text
        assert "already spent $5.03, which the ceiling counts, so $5.00 would stop it" in text
        # The suggestion is what the checkpoint spent plus what is left and
        # its margin ($5.03 + $2.50 x 1.5), since the ceiling counts both: the
        # price of what is left alone was under what was spent, and the
        # review prefilled nothing (web-screens-docs-2).
        assert 'value="8.78"' in re.search(r'<input id="max-cost"[^>]*>', page.text).group(0)

        refused = client.post(
            review_url, data={"max_cost": "5.00", "confirm": "yes"}, follow_redirects=False
        )
        assert "the checkpoint has already spent $5.03" in words(
            client.get(refused.headers["location"])
        )
        assert len(JobIndex(workspace / "jobs.db").list()) == 1, "nothing started"

        raised = client.post(
            refused.headers["location"],
            data={"max_cost": "9", "confirm": "yes"},
            follow_redirects=False,
        ).headers["location"]
        again = words(client.get(raised))
        assert "Start this resume with a ceiling of $9.00 for the whole story" in again
        assert "$5.03 of it already spent" in again
        started = client.post(
            raised, data={"max_cost": "9.00", "confirm": "yes"}, follow_redirects=False
        )
        assert started.headers["location"].startswith("/runs/")
        assert len(JobIndex(workspace / "jobs.db").list()) == 2

    def test_a_resume_the_cli_refuses_is_shown_on_the_run(self, client, stories, workspace):
        job = self.stopped(client, stories)  # and no checkpoint: started again
        # ...into a folder that now holds a finished bundle, which the CLI's
        # pre-flight refuses without --force.
        (stories / "x").mkdir(exist_ok=True)
        (stories / "x" / "script.json").write_text("{}", encoding="utf-8")
        response = client.post(f"/runs/{job['run_id']}/resume")
        assert response.status_code == 422
        text = words(response)
        assert "The resume was not started, and nothing was spent" in text
        assert "already holds a finished bundle" in text
        assert len(JobIndex(workspace / "jobs.db").list()) == 1

    def test_a_finished_run_offers_no_resume(self, client):
        run_id = finished(client, start(client, output="x")["run_id"])["run_id"]
        assert "Review a resume" not in client.get(f"/runs/{run_id}").text
        assert client.post(f"/runs/{run_id}/resume").status_code == 409


class TestTheRunsList:
    def test_every_run_with_its_facts(self, client, tmp_path):
        a = finished(client, start(client, output="a")["run_id"])
        b = finished(client, start(client, premise="stub:error", output="b")["run_id"])
        page = client.get("/runs")
        assert page.status_code == 200
        text = words(page)
        for job in (a, b):
            assert f'href="/runs/{job["run_id"]}"' in page.text
        assert "Succeeded" in text and "Failed" in text
        assert "Pass with warnings" in text
        assert text.index(b["run_id"]) < text.index(a["run_id"]), "newest first"
        assert "generate" in text

    def test_each_row_has_its_story_start_and_duration(self, client, stories):
        """PRD 12.5: status, command, story, start, duration and verdict."""
        write_story_bundle(stories / "a")
        done = finished(client, start(client, output="a", force=True)["run_id"])
        live = running_with(
            client, start(client, premise="stub:hang", output="b")["run_id"], HANG_LINES
        )
        page = client.get("/runs")
        row = re.search(
            rf'<tr>\s*<td><a href="/runs/{done["run_id"]}".*?</tr>', page.text, re.S
        )
        cells = words_of(row.group(0))
        assert 'href="/story/a"' in row.group(0), "a story the Story screen can read, linked"
        assert re.search(r"\d{4}-\d\d-\d\d \d\d:\d\d UTC", cells), "started"
        assert re.search(r"UTC (\d+m )?\d+s ", cells), "duration, not a dash"
        running = re.search(
            rf'<tr>\s*<td><a href="/runs/{live["run_id"]}".*?</tr>', page.text, re.S
        ).group(0)
        assert "so far" in words_of(running)
        assert "<code>b</code>" in running, "a folder with nothing to read yet, named"

    def test_filtered_by_status(self, client):
        a = finished(client, start(client, output="a")["run_id"])
        b = finished(client, start(client, premise="stub:error", output="b")["run_id"])
        page = client.get("/runs?status=failed").text
        assert b["run_id"] in page and a["run_id"] not in page

    def test_an_empty_list_says_so(self, client):
        assert "No runs yet" in words(client.get("/runs"))


class TestTheJsonRoutesMovedUnderApi:
    def test_the_screens_own_runs_now(self, client):
        assert client.get("/runs").headers["content-type"].startswith("text/html")
        assert client.post("/runs", json={"command": "generate"}).status_code == 405

    def test_the_api_answers_json(self, client):
        assert client.get("/api/runs").json() == []

    def test_the_dry_run_route_pre_flights_either_command(self, client):
        outline = client.post(
            "/api/dry-run",
            json={"command": "outline", "options": {"premise": "a courier", "output": "o"}},
        )
        assert outline.status_code == 200, outline.text
        assert outline.json()["cli"]["command"] == "outline"
        assert outline.json()["web"]["suggested_max_cost"] == round(0.57 * 1.5, 2)
        generate = client.post("/api/dry-run", json={"options": {"premise": "a courier"}})
        assert generate.json()["cli"]["command"] == "generate", "generate by default"
        refused = client.post("/api/dry-run", json={"command": "validate", "options": {}})
        assert refused.status_code == 422
        assert refused.json()["error"] == "NoDryRun"


class TestProgressIsReadFromFields:
    def view(self, tmp_path, records, command="generate", final=True):
        import json

        path = tmp_path / "events.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
        return read_run(path, command, Redactor(()), final=final)

    def test_the_recorded_stream(self, tmp_path):
        view = read_run(STREAM, "generate", Redactor(()), final=True)
        assert [s.state for s in view.steps] == ["done"] * 5
        chapters = next(s for s in view.steps if s.key == "chapter")
        assert (chapters.index, chapters.total) == (2, 2)
        assert view.spent_usd == pytest.approx(6.2687)
        assert view.calls == 14
        assert view.max_cost == 20.0
        assert len(view.problems) == 2
        assert view.last_number == STREAM_LINES

    def test_a_running_pass_is_active_and_later_ones_pending(self, tmp_path):
        view = self.view(
            tmp_path,
            [
                {"event": "progress", "stage": "bible", "detail": "d", "spent_usd": 0},
                {
                    "event": "progress",
                    "stage": "chapter",
                    "detail": "prose, not parsed",
                    "chapter_id": "ch_03",
                    "index": 3,
                    "total": 10,
                    "spent_usd": 4.5,
                    "calls": 9,
                },
            ],
            final=False,
        )
        states = {s.key: s.state for s in view.steps}
        assert states == {
            "bible": "done",
            "outline": "skipped",
            "chapter_outline": "skipped",
            "chapter": "active",
            "gates": "pending",
        }
        assert (view.current.index, view.current.total) == (3, 10)
        assert view.spent_usd == 4.5

    def test_spend_moves_call_by_call(self, tmp_path):
        view = self.view(
            tmp_path,
            [
                {"event": "run.start", "max_cost": 8.0},
                {"event": "spend", "spent_usd": 1.25, "calls": 3, "max_cost": 8.0},
            ],
        )
        assert (view.spent_usd, view.calls, view.max_cost) == (1.25, 3, 8.0)
        assert view.share_of_ceiling == pytest.approx(1.25 / 8)

    def test_a_story_in_parts_goes_back_to_its_chapters_after_each_part_s_gates(self, tmp_path):
        """The current pass is the one last reported, not the last one in the
        list reached: after part 1's gates, part 2's chapters are the run."""

        def chapter(n):
            return {
                "event": "progress",
                "stage": "chapter",
                "detail": f"ch_{n:02d}",
                "index": n,
                "total": 30,
                "done": n - 1,
                "in_scope": 30,
            }

        def gates(part):
            return {"event": "progress", "stage": "gates", "part": part, "parts": 3}

        records = [chapter(n) for n in range(1, 11)]
        records += [
            gates(1),
            {
                "event": "progress",
                "stage": "gates",
                "detail": "round 1",
                "part": 1,
                "parts": 3,
                "round": 1,
                "rounds": 3,
            },
        ]
        records += [chapter(n) for n in range(11, 14)]
        view = self.view(tmp_path, records, final=False)
        states = {s.key: s.state for s in view.steps}
        assert view.current.key == "chapter"
        assert states["chapter"] == "active" and states["gates"] == "done"
        chapters = view.current
        assert chapters.bar == (12, 30)

        # Part 2's gates, with no round yet: part 1's round is not carried.
        view = self.view(
            tmp_path,
            [*records, gates(2)],
            final=False,
        )
        gates = view.current
        assert (gates.key, gates.part, gates.round, gates.rounds) == ("gates", 2, None, None)
        assert {s.key: s.state for s in view.steps}["chapter"] == "done"

    def test_a_finished_run_has_nothing_still_to_come(self, tmp_path):
        """A pass it never reported did not run in it: a resume that restored
        the blueprint and plans, or gates an older CLI reported only for parts."""
        view = self.view(
            tmp_path,
            [
                {"event": "progress", "stage": "chapter", "index": 5, "total": 5},
                {"event": "run.finish", "exit_code": 0},
            ],
        )
        assert [(s.key, s.state) for s in view.steps] == [
            ("bible", "skipped"),
            ("outline", "skipped"),
            ("chapter_outline", "skipped"),
            ("chapter", "done"),
            ("gates", "skipped"),
        ]
        # Ended by the index without a `run.finish`: the same once it succeeded.
        from mnp_web.progress import mark_ended

        unfinished = self.view(
            tmp_path, [{"event": "progress", "stage": "chapter", "index": 5, "total": 5}]
        )
        mark_ended(unfinished, succeeded=True)
        assert unfinished.steps[-1].state == "skipped"
        failed = self.view(
            tmp_path, [{"event": "progress", "stage": "chapter", "index": 2, "total": 5}]
        )
        mark_ended(failed, succeeded=False)
        assert [s.state for s in failed.steps][-2:] == ["halted", "pending"]

    def test_spend_shown_never_falls(self, tmp_path):
        """Parallel workers can write a lower running total just after a
        higher one; spend only grows within a run."""
        view = self.view(
            tmp_path,
            [
                {"event": "spend", "spent_usd": 5.4, "calls": 11},
                {"event": "spend", "spent_usd": 5.0, "calls": 10},
            ],
        )
        assert (view.spent_usd, view.calls) == (5.4, 11)

    def test_the_bar_counts_this_run_not_the_story_position(self, tmp_path):
        """`--through-part 1` of three parts: chapter 4 of 30 is 3 of 10 done."""
        view = self.view(
            tmp_path,
            [
                {
                    "event": "progress",
                    "stage": "chapter",
                    "index": 4,
                    "total": 30,
                    "done": 3,
                    "in_scope": 10,
                }
            ],
            final=False,
        )
        assert view.current.bar == (3, 10)
        assert self.view(
            tmp_path,
            [{"event": "progress", "stage": "chapter", "index": 4, "total": 30}],
            final=False,
        ).current.bar == (4, 30), "a CLI without the count: the position, as before"

    def test_a_pass_nobody_told_this_module_about_is_still_shown(self, tmp_path):
        view = self.view(
            tmp_path, [{"event": "progress", "stage": "polish", "detail": "a new pass"}]
        )
        assert view.steps[-1].key == "polish"
        assert view.steps[-1].label == "Polish"

    def test_an_audit_counts_its_chapters(self, tmp_path):
        view = self.view(
            tmp_path,
            [{"event": "progress", "stage": "audit", "index": 1, "total": 4, "detail": "x"}],
            command="audit",
            final=False,
        )
        assert [(s.key, s.state, s.index, s.total) for s in view.steps] == [
            ("audit", "active", 1, 4)
        ]


def test_no_run_screen_writes_under_the_stories_root(client, stories):
    from tests.test_web_screens import _snapshot

    run_id = finished(client, start(client, output="x")["run_id"])["run_id"]
    before = _snapshot(stories)
    for url in ("/runs", f"/runs/{run_id}", f"/runs/{run_id}/live", "/runs?status=failed"):
        assert client.get(url).status_code == 200
    assert _snapshot(stories) == before
    assert lines_in(client.get(f"/api/runs/{run_id}").json()["events_path"]) == STREAM_LINES
