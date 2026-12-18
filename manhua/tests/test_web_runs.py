"""The run supervisor, its routes and its event stream. PRD 12.4, 12.6, 12.9, 14.1.

Every run here is the stub child (`tests/fixtures/stub_mnp_story.py`): it
replays a recorded `--log-json` stream, crashes, hangs or starts a grandchild
on request, and cannot spend anything. Nothing here starts mnp-story.

Covered, in PRD 14.1's words: a child that exits non-zero surfaces its stderr
rather than a blank failure; a child killed mid-run is recorded `interrupted`
and offers `--resume` rather than taking it; a server restart with a live pid
does not orphan or double-adopt the process; SSE reconnection backfills from
the event file without duplicating events; an output path escaping
`stories_root` is rejected. Plus what the brief adds: stop kills the
grandchild, the concurrency limit queues, `argv.json` reproduces the
invocation, secrets never reach a stream or a response, `--yes` only with an
explicit confirmation, `max_cost` on paid commands, and options checked
against the CLI's own schema.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import anyio
import psutil
import pytest
from fastapi.testclient import TestClient

from mnp_core.infra.errors import ConfigError
from mnp_core.infra.redaction import MARKER
from mnp_web import jobs, runs
from mnp_web.app import create_app
from mnp_web.events import stream_events
from mnp_web.jobs import Job, JobIndex, utc_now
from mnp_web.runs import Supervisor, kill_tree, live_process, process_start
from mnp_web.settings import load_settings

POLL = 0.05
#: tests/fixtures/story_events.jsonl, the recorded `--log-json` stream.
STREAM = Path(__file__).parent / "fixtures" / "story_events.jsonl"
STREAM_RECORDS = [json.loads(line) for line in STREAM.read_text(encoding="utf-8").splitlines()]
STREAM_LINES = len(STREAM_RECORDS)
HANG_LINES = 5  # what stub:hang emits before it blocks
STUB_USD = 2.5  # the stub's priced high end
#: The server answers loopback names only (`CrossSiteGuard`), and TestClient's
#: default host is `testserver`.
BASE = "http://127.0.0.1:8080"


# -- fixtures -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)
    # The children run from the server's directory; keep that out of the repo.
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
def make_app(stories, workspace, stub_program):
    def make(*, program=None, sse_ping_s: float = 15.0, **settings):
        return create_app(
            load_settings(stories_root=stories, workspace=workspace, **settings),
            program=program or stub_program,
            poll_s=POLL,
            stop_grace_s=0.5,
            sse_ping_s=sse_ping_s,
        )

    return make


@pytest.fixture
def web(make_app, stories, workspace):
    """A started client over the stub. Every child is reaped at teardown."""
    stack = contextlib.ExitStack()

    def open_client(**kw) -> TestClient:
        return stack.enter_context(TestClient(make_app(**kw), base_url=BASE))

    yield open_client
    stack.close()
    _reap(workspace, stories)


def _reap(workspace: Path, stories: Path) -> None:
    db = workspace / "jobs.db"
    if db.exists():
        for job in JobIndex(db).list(limit=1000):
            kill_tree(job.pid, job.pid_created, grace_s=0.2)
    for pidfile in stories.rglob("grandchild.pid"):
        with contextlib.suppress(psutil.Error, ValueError, OSError):
            psutil.Process(int(pidfile.read_text())).kill()


def wait_for(predicate, *, timeout: float = 20.0, interval: float = 0.02):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {predicate}")


def run_body(
    premise="stub:ok",
    output="x",
    *,
    command="generate",
    confirm=True,
    confirm_usd=STUB_USD,
    **options,
):
    return {
        "command": command,
        "options": {"premise": premise, "output": output, "max_cost": 5, **options},
        "confirm": confirm,
        "confirm_usd": confirm_usd if confirm else None,
    }


def start(client, *args, **kw) -> dict:
    response = client.post("/api/runs", json=run_body(*args, **kw))
    assert response.status_code == 202, response.text
    return response.json()


def finished(client, run_id: str) -> dict:
    def done():
        job = client.get(f"/api/runs/{run_id}").json()
        return job if job["status"] not in jobs.ACTIVE else None

    return wait_for(done)


def lines_in(path: str | Path) -> int:
    try:
        return sum(1 for line in Path(path).read_text(encoding="utf-8").splitlines() if line)
    except OSError:
        return 0


def running_with(client, run_id: str, lines: int) -> dict:
    """Wait until the run is running and has written `lines` events."""

    def ready():
        job = client.get(f"/api/runs/{run_id}").json()
        return (
            job
            if job["status"] == "running" and lines_in(job["events_path"]) >= lines
            else None
        )

    return wait_for(ready)


def running_job(workspace: Path, run_id: str, **kw) -> str:
    """A job the index says is running, which no monitor of this server
    watches — as a previous server, or a failed monitor, would leave it."""
    run_dir = workspace / "runs" / run_id
    run_dir.mkdir(parents=True)
    fields = dict(
        run_id=run_id,
        command="generate",
        argv=["mnp-story", "generate"],
        cwd=str(workspace),
        bundle=None,
        status=jobs.RUNNING,
        run_dir=str(run_dir),
        argv_path=str(run_dir / "argv.json"),
        events_path=str(run_dir / "events.jsonl"),
        stdout_path=str(run_dir / "stdout.log"),
        created_at=utc_now(),
        started_at=utc_now(),
    )
    JobIndex(workspace / "jobs.db").create(Job(**{**fields, **kw}))
    return run_id


def stub_calls(tmp_path) -> list[dict]:
    """Every invocation of the stub, in order."""
    log = tmp_path / "stub_invocations.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def stub_runs(tmp_path) -> list[dict]:
    """Every run the stub was asked to do — not the free JSON calls."""
    return [
        e
        for e in stub_calls(tmp_path)
        if e["argv"]
        and e["argv"][0] in ("generate", "outline", "audit", "regen-chapter")
        and "--dry-run" not in e["argv"]
    ]


def sse(text: str) -> list[dict]:
    """Parse an SSE body into events (comments dropped)."""
    events, current = [], {}
    for line in text.replace("\r\n", "\n").split("\n"):
        if not line:
            if current:
                events.append(current)
                current = {}
            continue
        if line.startswith(":"):
            continue
        key, _, value = line.partition(": ")
        if key == "data":
            current["data"] = json.loads(value)
        else:
            current[key] = value
    if current:
        events.append(current)
    return events


# -- starting a run -----------------------------------------------------------


class TestStartingARun:
    def test_post_returns_at_once_and_the_run_finishes(self, web, tmp_path):
        client = web()
        job = start(client)
        assert job["status"] in ("queued", "running")

        done = finished(client, job["run_id"])
        assert done["status"] == "succeeded"
        assert done["exit_code"] == 0
        assert done["verdict"] == "pass_with_warnings"
        assert done["error"] is None
        assert done["ended_at"]
        run_dir = Path(done["run_dir"])
        assert {p.name for p in run_dir.iterdir()} >= {
            "argv.json",
            "events.jsonl",
            "stdout.log",
        }
        assert lines_in(done["events_path"]) == STREAM_LINES
        assert "premise  stub:ok" in Path(done["stdout_path"]).read_text(encoding="utf-8")

    def test_argv_json_reproduces_the_invocation(self, web, tmp_path, stub_program):
        """NFR21: a web-started run is reproducible from a shell.

        The premise is built to break a line quoted for the C runtime alone:
        cmd.exe does not read `\\"`, so the embedded quotes would expose the
        `&` and `>` and run the rest as commands, writing `pwned.txt`."""
        premise = 'stub:ok, "Smith & Sons" go & echo INJECTED>pwned.txt & rem " 50% ^ (x) | y'
        client = web()
        job = start(client, premise=premise)
        done = finished(client, job["run_id"])
        record = json.loads(Path(done["argv_path"]).read_text(encoding="utf-8"))

        assert record["argv"] == done["argv"]
        assert record["argv"][: len(stub_program)] == stub_program
        assert f"--premise={premise}" in record["argv"]
        assert "--log-json" in record["argv"]
        assert record["cwd"] == str(tmp_path.resolve())
        assert record["request"]["command"] == "generate"
        assert record["stdin"] == "closed"

        env = {**os.environ, **record["env"]["set"]}
        for name in record["env"]["unset"]:
            env.pop(name, None)
        subprocess.run(
            record["argv"], cwd=record["cwd"], env=env, capture_output=True, check=True
        )
        subprocess.run(
            record["command_line"],
            cwd=record["cwd"],
            env=env,
            shell=True,
            capture_output=True,
            check=True,
        )
        runs = stub_runs(tmp_path)
        assert len(runs) == 3
        assert runs[0]["argv"] == runs[1]["argv"] == runs[2]["argv"]
        assert runs[0]["cwd"] == runs[1]["cwd"] == runs[2]["cwd"]
        assert not (tmp_path / "pwned.txt").exists()

    def test_a_run_under_the_threshold_starts_without_a_prompt(self, web):
        """Admitted under `confirm_above_usd` with no confirmation asked of
        the operator: the standing one they configured is this server's
        answer, and becomes `--yes`. Changed on purpose: with nobody at a
        terminal the CLI now refuses to spend without it (exit 2), where it
        used to proceed. On NUL a Windows child would see a console, ask
        "Continue?", read end-of-file and abort; the pipe says nobody is
        there."""
        client = web(confirm_above_usd=10)
        job = start(client, confirm=False)
        assert "--yes" in job["argv"]
        assert job["invocation"]["request"]["confirmed"] is False
        done = finished(client, job["run_id"])
        assert done["status"] == "succeeded", done["error"]
        assert "Continue?" not in Path(done["stdout_path"]).read_text(encoding="utf-8")

    def test_without_yes_the_child_refuses_to_spend(self, stub_program, tmp_path):
        """What the web's `--yes` answers: the child, with nobody at a
        terminal, refuses any paid run it would ask about (exit 2)."""
        import subprocess

        for command in (
            ["generate", "--premise=p", f"--output={tmp_path / 'x'}"],
            ["outline", "--premise=p", f"--output={tmp_path / 'y'}"],
            ["audit", str(tmp_path / "x")],
            ["regen-chapter", str(tmp_path / "x"), "--chapter=ch_01"],
        ):
            result = subprocess.run(
                [*stub_program, *command],
                stdin=subprocess.PIPE,
                capture_output=True,
                text=True,
                check=False,
            )
            assert result.returncode == 2, command
            assert "--yes" in json.loads(result.stdout[result.stdout.index("{") :])["detail"]

    def test_a_confirmation_carries_the_number(self, web, monkeypatch):
        """PRD 12.6. A confirmation for $2.50 does not start a run that now
        costs $12 — the form's options changed after the quote."""
        monkeypatch.setenv("MNP_STUB_HIGH_USD", "12")
        client = web()
        for body in (
            run_body(confirm_usd=STUB_USD),  # the old quote
            run_body(confirm_usd=None),  # a bare flag
        ):
            response = client.post("/api/runs", json=body)
            assert response.status_code == 428, body
            assert response.json()["confirmation_usd"] == 12
        assert "was for $2.50" in client.post("/api/runs", json=run_body()).json()["detail"]
        assert client.get("/api/runs").json() == []

        job = start(client, confirm_usd=12)
        assert "--yes" in job["argv"]
        assert job["invocation"]["request"]["confirmed_usd"] == 12

    def test_yes_only_with_this_servers_admission(self, web):
        """`--yes` is the web's answer for a run the CLI would ask about: an
        explicit confirmation, or the standing one under the threshold. The
        request records which (`confirmed`), and a request cannot set it."""
        client = web(confirm_above_usd=10)  # the stub prices the run at $2.50
        unconfirmed = start(client, output="a", confirm=False)
        confirmed = start(client, output="b", confirm=True)
        assert "--yes" in unconfirmed["argv"]
        assert "--yes" in confirmed["argv"]
        assert unconfirmed["invocation"]["request"]["confirmed"] is False
        assert confirmed["invocation"]["request"]["confirmed"] is True
        smuggled = client.post("/api/runs", json=run_body(output="c", yes=True))
        assert smuggled.status_code == 422

    def test_by_default_every_paid_run_needs_confirming(self, web):
        client = web()
        response = client.post("/api/runs", json=run_body(confirm=False))
        assert response.status_code == 428
        body = response.json()
        assert body["error"] == "ConfirmationRequired"
        assert body["confirmation_usd"] == 2.5
        assert body["suggested_max_cost"] == 3.75
        assert body["preflight"]["dry_run"] is True
        assert client.get("/api/runs").json() == []

    def test_the_confirmation_quotes_the_high_end(self, web, monkeypatch):
        monkeypatch.setenv("MNP_STUB_HIGH_USD", "12")
        client = web(confirm_above_usd=10)
        response = client.post("/api/runs", json=run_body(confirm=False))
        assert response.status_code == 428
        assert "$12.00" in response.json()["detail"]

    def test_a_run_nobody_can_price_always_needs_confirming(self, web):
        """A paid command with no dry run has no number to compare: here an
        older mnp-story's `audit`, from before `audit --dry-run`."""
        import os

        schema = json.loads(Path(os.environ["MNP_STUB_SCHEMA"]).read_text(encoding="utf-8"))
        spec = next(c for c in schema["commands"] if c["name"] == "audit")
        spec["params"] = [p for p in spec["params"] if p["name"] not in ("dry_run", "yes")]
        spec["cost"] = "paid"
        Path(os.environ["MNP_STUB_SCHEMA"]).write_text(json.dumps(schema), encoding="utf-8")
        client = web(confirm_above_usd=1000)
        body = {"command": "audit", "options": {"bundle": "x", "max_cost": 1}, "confirm": True}
        refused = client.post("/api/runs", json={**body, "confirm": False})
        assert refused.status_code == 428
        assert "cannot price" in refused.json()["detail"]
        job = client.post("/api/runs", json=body).json()
        assert "--log-json" in job["argv"]
        assert "--yes" not in job["argv"]  # that audit has no --yes to give

    def test_an_audit_is_priced_by_its_own_preflight(self, web, tmp_path):
        """`audit --dry-run --json` prices it, as an outline's does."""
        client = web(confirm_above_usd=1000)
        body = {"command": "audit", "options": {"bundle": "x", "max_cost": 3}, "confirm": False}
        job = client.post("/api/runs", json=body).json()
        assert job["invocation"]["request"]["confirmation_usd"] == 1.12
        assert "--yes" in job["argv"], "admitted under the threshold: the CLI asks"
        dry = [c["argv"] for c in stub_calls(tmp_path) if "--dry-run" in c["argv"]]
        assert dry and dry[-1][0] == "audit" and "--json" in dry[-1]
        done = finished(client, job["run_id"])
        assert done["status"] == "succeeded", done["error"]

    def test_a_regeneration_is_priced_by_its_own_preflight(self, web, tmp_path):
        client = web(confirm_above_usd=1)
        body = {
            "command": "regen-chapter",
            "options": {"bundle": "x", "chapter": "ch_02", "max_cost": 3},
            "confirm": False,
        }
        refused = client.post("/api/runs", json=body)
        assert refused.status_code == 428
        assert refused.json()["confirmation_usd"] == 1.97
        job = client.post(
            "/api/runs", json={**body, "confirm": True, "confirm_usd": 1.97}
        ).json()
        assert "--yes" in job["argv"] and "--chapter=ch_02" in job["argv"]
        dry = [c["argv"] for c in stub_calls(tmp_path) if "--dry-run" in c["argv"]]
        assert dry and dry[-1][0] == "regen-chapter"

    def test_a_regeneration_the_cli_refuses_is_refused_here(self, web):
        body = {
            "command": "regen-chapter",
            "options": {"bundle": "nocheckpoint", "chapter": "ch_02", "max_cost": 3},
            "confirm": True,
        }
        refused = web().post("/api/runs", json=body)
        assert refused.status_code >= 400
        assert "checkpoint" in refused.json()["detail"]

    def test_an_outline_is_priced_by_its_own_preflight(self, web, tmp_path):
        """`outline --dry-run --json` prices it, so under the threshold it
        starts without a confirmation asked of the operator — and, since the
        CLI asks, with this server's `--yes` — and above it the 428 quotes it."""
        cheap = web(confirm_above_usd=1)
        job = cheap.post("/api/runs", json=run_body(command="outline", confirm=False)).json()
        assert job["invocation"]["request"]["confirmation_usd"] == 0.57
        assert "--yes" in job["argv"]
        dry = [c["argv"] for c in stub_calls(tmp_path) if "--dry-run" in c["argv"]]
        assert dry and dry[-1][0] == "outline" and "--json" in dry[-1]

    def test_a_ceiling_is_required(self, web):
        client = web()
        missing = run_body()
        del missing["options"]["max_cost"]
        response = client.post("/api/runs", json=missing)
        assert response.status_code == 422
        assert response.json()["error"] == "MaxCostRequired"
        assert response.json()["suggested_max_cost"] == 3.75

        zero = run_body(max_cost=0)
        assert client.post("/api/runs", json=zero).json()["error"] == "MaxCostRequired"
        assert client.get("/api/runs").json() == []

    def test_the_ceiling_rule_can_be_turned_off(self, web):
        client = web(require_max_cost=False)
        body = run_body()
        del body["options"]["max_cost"]
        assert client.post("/api/runs", json=body).status_code == 202

    def test_a_preflight_refusal_is_the_clis_own(self, web, tmp_path):
        client = web()
        response = client.post("/api/runs", json=run_body(premise="stub:refuse"))
        assert response.status_code == 422
        assert response.json()["error"] == "UsageError"
        assert "already holds a finished bundle" in response.json()["detail"]
        assert client.get("/api/runs").json() == []
        assert stub_runs(tmp_path) == []

    def test_unknown_and_mistyped_options_are_refused(self, web, tmp_path):
        client = web()
        response = client.post("/api/runs", json=run_body(parts="three", bogus=1))
        assert response.status_code == 422
        body = response.json()
        assert body["error"] == "InvalidRequest"
        assert len(body["problems"]) == 2
        assert client.get("/api/runs").json() == []
        # Refused from the schema alone: not even a pre-flight was asked for.
        assert [c["argv"] for c in stub_calls(tmp_path)] == [["schema", "--json"]]

    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_a_run_must_name_its_output(self, web, command):
        """The CLI's default is relative to the server's directory, which need
        not be under the stories root."""
        body = run_body(command=command)
        del body["options"]["output"]
        response = web().post("/api/runs", json=body)
        assert response.status_code == 422
        assert response.json()["error"] == "OutputRequired"

    def test_an_output_escaping_the_stories_root_is_rejected(self, web, stories):
        client = web()
        response = client.post("/api/runs", json=run_body(output="../escaped"))
        assert response.status_code == 422
        assert "outside" in response.json()["detail"]
        assert not (stories.parent / "escaped").exists()
        assert client.get("/api/runs").json() == []

    def test_free_commands_are_not_runs(self, web):
        client = web()
        estimate = client.post("/api/runs", json={"command": "estimate", "options": {}})
        assert estimate.json()["error"] == "NotARun"
        dry = client.post("/api/runs", json=run_body(dry_run=True))
        assert dry.status_code == 422
        assert "set by mnp-web" in dry.json()["detail"]

    def test_a_disabled_provider_is_refused(self, stub_refuses_a_backend, web):
        response = web().post("/api/runs", json=run_body(provider="anthropic"))
        assert response.status_code == 422
        assert "disabled" in response.json()["detail"]
        assert "refused for this test" in response.json()["detail"]

    def test_one_run_per_bundle(self, web):
        client = web()
        first = start(client, premise="stub:hang", output="x")
        again = client.post("/api/runs", json=run_body(output="x"))
        assert again.status_code == 409
        assert again.json()["run_id"] == first["run_id"]
        nested = client.post(
            "/api/runs",
            json={
                "command": "audit",
                "options": {"bundle": "x/part_01", "max_cost": 1},
                "confirm": True,
            },
        )
        assert nested.status_code == 409
        client.post(f"/api/runs/{first['run_id']}/stop")

    def test_a_missing_program_is_a_status_not_a_crash(self, web, tmp_path):
        client = web(program=[str(tmp_path / "no-such-mnp-story.exe")])
        response = client.post("/api/runs", json=run_body())
        assert response.status_code == 503
        assert response.json()["error"] == "ProgramMissing"
        assert client.get("/api/schema").status_code == 503


# -- how runs end ---------------------------------------------------------------


class TestOutcomes:
    def test_a_crash_surfaces_its_stderr_not_a_blank(self, web):
        client = web()
        done = finished(client, start(client, premise="stub:crash")["run_id"])
        assert done["status"] == "failed"
        assert done["exit_code"] == 3
        assert "RuntimeError: the stub fell over on purpose" in done["error"]
        assert done["resumable"] is True

    def test_a_reported_failure_is_in_the_childs_words(self, web):
        client = web()
        done = finished(client, start(client, premise="stub:error")["run_id"])
        assert done["status"] == "failed"
        assert done["exit_code"] == 4
        assert done["error"] == "ProviderError: claude CLI exited 1: overloaded"

    def test_a_structural_failure_keeps_its_verdict(self, web):
        client = web()
        done = finished(client, start(client, premise="stub:structure")["run_id"])
        assert done["status"] == "failed"
        assert done["exit_code"] == 11
        assert done["verdict"] == "fail"
        assert "StoryStructureError" in done["error"]
        # It finished its work; a resume would not change the verdict.
        assert done["resumable"] is False

    def test_a_child_killed_mid_run_is_interrupted_and_offered_resume(
        self, web, stories, tmp_path
    ):
        """PRD 12.4: offered, never taken."""
        client = web()
        job = running_with(client, start(client, premise="stub:hang")["run_id"], HANG_LINES)
        root = psutil.Process(job["pid"])
        for proc in [root, *root.children(recursive=True)]:
            proc.kill()

        done = finished(client, job["run_id"])
        assert done["status"] == "interrupted"
        assert "without reporting an outcome" in done["error"]
        assert done["resumable"] is True
        time.sleep(POLL * 4)
        assert len(client.get("/api/runs").json()) == 1
        assert len(stub_runs(tmp_path)) == 1

        # With no checkpoint there is nothing to resume, and the CLI would
        # refuse --resume: the run is offered as itself again, from the
        # beginning, priced and confirmed as a new one.
        assert done["resume_offer"] == "again"
        # ...and only when asked for by name: it is a new story, not a resume
        # (money-5).
        refused = client.post(f"/api/runs/{job['run_id']}/resume", json={"confirm": True})
        assert refused.status_code == 409
        assert refused.json()["error"] == "NothingToResume"
        no_checkpoint = client.post(
            f"/api/runs/{job['run_id']}/resume", json={"confirm": True, "again": True}
        )
        assert no_checkpoint.status_code == 428
        assert no_checkpoint.json()["preflight"]["resume"] is False
        assert "starts the story over" in no_checkpoint.json()["detail"]

        state = stories / "x" / ".work" / "story_state.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text("{}", encoding="utf-8")
        # Resuming is the operator's decision, and needs its confirmation.
        unconfirmed = client.post(f"/api/runs/{job['run_id']}/resume", json={})
        assert unconfirmed.status_code == 428
        resumed = client.post(
            f"/api/runs/{job['run_id']}/resume",
            json={"confirm": True, "confirm_usd": STUB_USD, "options": {"max_cost": 9}},
        )
        assert resumed.status_code == 202, resumed.text
        again = resumed.json()
        assert again["run_id"] != job["run_id"]
        assert again["resumes_run_id"] == job["run_id"]
        assert "--resume" in again["argv"]
        assert "--yes" in again["argv"]
        assert "--max-cost=9.0" in again["argv"]
        client.post(f"/api/runs/{again['run_id']}/stop")

    def test_a_resume_cannot_point_somewhere_else(self, web):
        client = web()
        done = finished(client, start(client, premise="stub:crash")["run_id"])
        response = client.post(
            f"/api/runs/{done['run_id']}/resume",
            json={"confirm": True, "options": {"output": "elsewhere"}},
        )
        assert response.status_code == 422
        assert "cannot change output" in response.json()["detail"]

    def test_a_finished_run_has_nothing_to_resume(self, web):
        client = web()
        done = finished(client, start(client)["run_id"])
        assert done["resumable"] is False
        response = client.post(f"/api/runs/{done['run_id']}/resume", json={"confirm": True})
        assert response.status_code == 409


# -- stopping -------------------------------------------------------------------


class TestStop:
    def test_stop_kills_the_whole_tree(self, web, stories):
        """mnp-story, and the `claude` it started: here, the stub's grandchild."""
        client = web()
        job = start(client, premise="stub:grandchild")
        pidfile = stories / "x" / "grandchild.pid"
        wait_for(pidfile.exists)
        grandchild = psutil.Process(int(pidfile.read_text()))
        running = client.get(f"/api/runs/{job['run_id']}").json()
        child = psutil.Process(running["pid"])

        stopped = client.post(f"/api/runs/{job['run_id']}/stop").json()
        assert stopped["status"] == "stopped"
        assert stopped["resumable"] is True
        wait_for(lambda: not grandchild.is_running())
        wait_for(lambda: not child.is_running())

    def test_stopping_a_queued_run_never_starts_it(self, web, tmp_path):
        client = web(max_concurrent_runs=1)
        first = start(client, premise="stub:hang", output="a")
        second = start(client, premise="stub:ok", output="b")
        assert second["status"] == "queued"
        stopped = client.post(f"/api/runs/{second['run_id']}/stop").json()
        assert stopped["status"] == "stopped"
        assert stopped["started_at"] is None and stopped["pid"] is None
        client.post(f"/api/runs/{first['run_id']}/stop")
        time.sleep(POLL * 4)
        assert [r["argv"][1] for r in stub_runs(tmp_path)] == ["--premise=stub:hang"]


SLEEPER = [sys.executable, "-c", "import time; time.sleep(30)"]


@contextlib.contextmanager
def processes(*delays: float):
    """Sleepers started in order, `delay` seconds apart; all killed after."""
    started = []
    try:
        for delay in delays:
            time.sleep(delay)
            started.append(subprocess.Popen(SLEEPER))
        yield started
    finally:
        for proc in started:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait()


class TestProcessTree:
    def test_a_stop_leaves_the_exit_code_to_the_servers_own_wait(self):
        """psutil's wait reaps a child of this process on POSIX, after which
        the monitor's `Popen.wait` reads 0 and a stopped run is recorded as a
        clean exit. The kill's code has to reach the Popen, on any platform."""
        proc = runs._launch(SLEEPER, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            kill_tree(proc.pid, process_start(psutil.Process(proc.pid)), grace_s=0.5)
            assert proc.wait(timeout=10) != 0
        finally:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait()

    def test_an_orphan_on_a_reused_parent_pid_is_not_the_runs(self, monkeypatch):
        """Windows never reparents an orphan, so an unrelated program keeps
        its dead launcher's pid as its ppid. When one of the run's processes
        is given that pid, the orphan looks like its child. It is older than
        that 'parent', which only a check on each edge notices."""
        with processes(0, 0.1, 0.1) as (root, orphan, child):
            real = psutil._ppid_map

            def ppids():
                found = real()
                found[child.pid] = root.pid  # the run's process
                found[orphan.pid] = child.pid  # a stale ppid, now reused
                return found

            monkeypatch.setattr(psutil, "_ppid_map", ppids)
            run = psutil.Process(root.pid)
            # psutil checks every descendant against the root alone:
            assert orphan.pid in {p.pid for p in run.children(recursive=True)}
            found = {p.pid for p in runs._descendants(run)}
            assert child.pid in found
            # Neither the orphan nor anything it started (a venv's python.exe
            # is a launcher, so each sleeper has an interpreter under it).
            theirs = {orphan.pid, *(p.pid for p in psutil.Process(orphan.pid).children())}
            assert not found & theirs

    def test_a_clock_step_does_not_make_a_live_run_a_stranger(self, monkeypatch):
        """Linux: psutil's `create_time()` is the start tick plus the boot
        time read now, and the boot time moves when the clock is stepped. A
        live run then failed the pid check — never stopped, never re-adopted,
        and recorded `interrupted` while it kept spending."""
        step = {"s": 0.0}
        real = psutil.Process.create_time
        monkeypatch.setattr(psutil.Process, "create_time", lambda p: real(p) + step["s"])
        monkeypatch.setattr(psutil, "boot_time", lambda: 1_790_000_000.0 + step["s"])
        me = psutil.Process()

        monkeypatch.setattr(runs, "_BOOT_RELATIVE", True)
        started = process_start(me)
        step["s"] = 1.5
        assert live_process(me.pid, started) is not None

        # The epoch figure the check used to compare does not survive it.
        monkeypatch.setattr(runs, "_BOOT_RELATIVE", False)
        step["s"] = 0.0
        wall = process_start(me)
        step["s"] = 1.5
        assert live_process(me.pid, wall) is None


# -- concurrency ------------------------------------------------------------------


class TestConcurrency:
    def test_the_limit_queues_and_a_freed_slot_starts_the_next(self, web, tmp_path):
        client = web(max_concurrent_runs=1)
        a = start(client, premise="stub:hang", output="a")
        b = start(client, output="b")
        c = start(client, output="c")
        assert (b["status"], c["status"]) == ("queued", "queued")

        client.post(f"/api/runs/{a['run_id']}/stop")
        done_b, done_c = finished(client, b["run_id"]), finished(client, c["run_id"])
        assert done_b["status"] == done_c["status"] == "succeeded"
        # FIFO: b ran before c.
        order = [r["argv"][2] for r in stub_runs(tmp_path)]
        assert [o.rsplit(os.sep, 1)[-1] for o in order] == ["a", "b", "c"]

    def test_two_slots_run_two(self, web):
        client = web(max_concurrent_runs=2)
        a = start(client, premise="stub:hang", output="a")
        b = start(client, premise="stub:hang", output="b")
        c = start(client, premise="stub:hang", output="c")
        assert a["status"] == b["status"] == "running"
        assert c["status"] == "queued"
        for run in (a, b, c):
            client.post(f"/api/runs/{run['run_id']}/stop")

    def test_a_run_that_cannot_start_does_not_strand_the_queue(self, web):
        """It is failed, not running, so its slot is still free. Counted as
        used, the runs behind it waited for a pump nothing would call."""
        client = web(max_concurrent_runs=1)
        a = start(client, premise="stub:hang", output="a")
        b = start(client, output="b")
        c = start(client, output="c")
        shutil.rmtree(b["run_dir"])  # b can no longer open its stream files
        client.post(f"/api/runs/{a['run_id']}/stop")

        done_b, done_c = finished(client, b["run_id"]), finished(client, c["run_id"])
        assert done_b["status"] == "failed"
        assert "could not start" in done_b["error"]
        assert done_c["status"] == "succeeded"

    def test_an_outcome_that_cannot_be_recorded_is_retried(self, web, monkeypatch, tmp_path):
        """A full disk or a locked index as a run ends used to leave it
        `running` for good — its slot held, its stream never ending, and
        every run behind it queued until a restart."""
        release = tmp_path / "release"
        monkeypatch.setenv("MNP_STUB_RELEASE", str(release))
        client = web(max_concurrent_runs=1)
        index = client.app.state.supervisor.index
        real_finish, failed = index.finish, []

        def flaky(run_id, **kw):
            if len(failed) < 2:
                failed.append(run_id)
                raise sqlite3.OperationalError("database or disk is full")
            return real_finish(run_id, **kw)

        monkeypatch.setattr(index, "finish", flaky)
        a = running_with(client, start(client, output="a")["run_id"], 1)
        b = start(client, output="b")
        assert b["status"] == "queued"
        release.touch()

        assert finished(client, a["run_id"])["status"] == "succeeded"
        assert finished(client, b["run_id"])["status"] == "succeeded"
        assert failed == [a["run_id"]] * 2

    def test_stopping_a_run_nobody_watches_starts_the_next(self, web, workspace):
        """A stop that settles the job itself frees its slot, and must say so:
        no monitor is there to start the queue."""
        client = web(max_concurrent_runs=1)
        # Its process is recorded, and gone. (One never recorded is refused:
        # tests/test_supervisor_pid.py.)
        with processes(0) as (gone,):
            pass
        lost = running_job(
            workspace,
            "r_20260101_0000_lost",
            pid=gone.pid,
            pid_created=time.time() - 3600,
        )
        queued = start(client, output="b")
        assert queued["status"] == "queued"

        assert client.post(f"/api/runs/{lost}/stop").json()["status"] == "stopped"
        assert finished(client, queued["run_id"])["status"] == "succeeded"


# -- restarts -------------------------------------------------------------------


class TestRestart:
    def test_a_live_run_is_readopted_exactly_once_and_never_stopped(self, make_app, web):
        """NFR21 and PRD 12.4: closing the server leaves the run going, and
        the next server takes it back without a second monitor."""
        with TestClient(make_app(), base_url=BASE) as first:
            job = running_with(first, start(first, premise="stub:hang")["run_id"], HANG_LINES)
        process = live_process(job["pid"], job["pid_created"])
        assert process is not None and process.is_running()

        second = web()
        supervisor: Supervisor = second.app.state.supervisor
        again = second.get(f"/api/runs/{job['run_id']}").json()
        assert again["status"] == "running"
        assert list(supervisor._monitors) == [job["run_id"]]
        monitor = supervisor._monitors[job["run_id"]]
        supervisor.reconcile()
        assert supervisor._monitors[job["run_id"]] is monitor

        stopped = second.post(f"/api/runs/{job['run_id']}/stop").json()
        assert stopped["status"] == "stopped"
        wait_for(lambda: not process.is_running())

    def test_a_run_that_finished_while_the_server_was_down(
        self, make_app, web, monkeypatch, workspace, tmp_path
    ):
        # The stub holds after its first event until released, so it is
        # still going when the first server lets go — however slow the
        # machine — and no server sees it end.
        release = tmp_path / "release"
        monkeypatch.setenv("MNP_STUB_RELEASE", str(release))
        with TestClient(make_app(), base_url=BASE) as first:
            job = running_with(first, start(first)["run_id"], 1)
        index = JobIndex(workspace / "jobs.db")
        assert index.get(job["run_id"]).status == "running"
        assert lines_in(job["events_path"]) < STREAM_LINES
        release.touch()
        psutil.Process(job["pid"]).wait(timeout=20)
        assert index.get(job["run_id"]).status == "running"

        done = web().get(f"/api/runs/{job['run_id']}").json()
        assert done["status"] == "succeeded"
        assert done["exit_code"] == 0  # from run.finish: not this server's child
        assert done["verdict"] == "pass_with_warnings"

    def test_a_run_that_died_while_the_server_was_down_is_interrupted(
        self, make_app, web, tmp_path
    ):
        with TestClient(make_app(), base_url=BASE) as first:
            job = running_with(first, start(first, premise="stub:hang")["run_id"], HANG_LINES)
        kill_tree(job["pid"], job["pid_created"], grace_s=0.2)

        second = web()
        done = second.get(f"/api/runs/{job['run_id']}").json()
        assert done["status"] == "interrupted"
        assert done["resumable"] is True
        time.sleep(POLL * 4)
        assert len(second.get("/api/runs").json()) == 1
        assert len(stub_runs(tmp_path)) == 1

    def test_a_reused_pid_is_never_adopted_or_killed(self, web, workspace):
        """The pid is alive — it is this test process — but not the run's."""
        me = psutil.Process()
        running_job(
            workspace,
            "r_20260101_0000_dead",
            pid=me.pid,
            pid_created=process_start(me) - 1000,
        )
        assert kill_tree(me.pid, process_start(me) - 1000) == []
        done = web().get("/api/runs/r_20260101_0000_dead").json()
        assert done["status"] == "interrupted"
        assert me.is_running()

    def test_a_queued_run_is_not_started_by_a_restart(self, make_app, web, tmp_path):
        with TestClient(make_app(max_concurrent_runs=1), base_url=BASE) as first:
            a = running_with(first, start(first, premise="stub:hang", output="a")["run_id"], 1)
            b = start(first, output="b")
            assert b["status"] == "queued"
        kill_tree(a["pid"], a["pid_created"], grace_s=0.2)

        second = web(max_concurrent_runs=1)
        never = second.get(f"/api/runs/{b['run_id']}").json()
        assert never["status"] == "interrupted"
        assert "never started" in never["error"]
        assert never["started_at"] is None
        time.sleep(POLL * 4)
        assert [r["argv"][1] for r in stub_runs(tmp_path)] == ["--premise=stub:hang"]

        # Offered as a fresh start, not a --resume: nothing ran to resume.
        assert never["resumable"] is True
        again = second.post(
            f"/api/runs/{b['run_id']}/resume",
            json={"confirm": True, "confirm_usd": STUB_USD, "again": True},
        ).json()
        assert "--resume" not in again["argv"]
        assert finished(second, again["run_id"])["status"] == "succeeded"

    def test_a_second_server_on_one_workspace_is_refused(
        self, web, make_app, stories, workspace
    ):
        web()
        other = Supervisor(load_settings(stories_root=stories, workspace=workspace))
        with pytest.raises(ConfigError, match="already serving"):
            other.start()


# -- the event stream -------------------------------------------------------------


class TestEventStream:
    def test_a_finished_run_replays_in_full_then_ends(self, web):
        client = web()
        run_id = finished(client, start(client)["run_id"])["run_id"]
        response = client.get(f"/api/runs/{run_id}/events")
        assert response.headers["content-type"].startswith("text/event-stream")
        events = sse(response.text)
        assert [e["id"] for e in events[:-1]] == [str(n) for n in range(1, STREAM_LINES + 1)]
        assert [e["event"] for e in events[:-1]] == [
            r.get("event") or "log" for r in STREAM_RECORDS
        ]
        assert {e["event"] for e in events} >= {"run.start", "progress", "spend", "log"}
        end = events[-1]
        assert end["event"] == "end" and "id" not in end
        assert end["data"]["status"] == "succeeded"

    def test_reconnecting_backfills_without_duplicating(self, web):
        client = web()
        run_id = finished(client, start(client)["run_id"])["run_id"]
        events = f"/api/runs/{run_id}/events"
        resumed = sse(client.get(events, headers={"Last-Event-ID": "5"}).text)
        assert [e.get("id") for e in resumed] == [
            str(n) for n in range(6, STREAM_LINES + 1)
        ] + [None]
        after = sse(client.get(f"/api/runs/{run_id}/events?after={STREAM_LINES - 2}").text)
        assert [e.get("id") for e in after] == [str(STREAM_LINES - 1), str(STREAM_LINES), None]
        beyond = sse(client.get(events, headers={"Last-Event-ID": "99"}).text)
        assert [e["event"] for e in beyond] == ["end"]

    def test_a_live_run_is_followed_to_its_end(self, web, monkeypatch):
        monkeypatch.setenv("MNP_STUB_DELAY", "0.03")
        client = web()
        job = start(client)
        events = sse(client.get(f"/api/runs/{job['run_id']}/events").text)
        ids = [e["id"] for e in events if "id" in e]
        assert ids == [str(n) for n in range(1, STREAM_LINES + 1)]
        assert events[-1]["data"]["status"] == "succeeded"

    def test_a_reconnect_mid_run_never_repeats_a_line(self, web):
        client = web()
        job = running_with(client, start(client, premise="stub:hang")["run_id"], HANG_LINES)
        supervisor: Supervisor = client.app.state.supervisor
        redactor = client.app.state.redactor

        def stream(after: int):
            def state():
                current = supervisor.index.get(job["run_id"])
                return current.is_terminal, current.as_dict()

            return stream_events(
                Path(job["events_path"]),
                after=after,
                job_state=state,
                redactor=redactor,
                poll_s=0.02,
            )

        async def scenario():
            first = stream(0)
            seen = [await first.__anext__() for _ in range(3)]
            await first.aclose()  # the browser drops the connection
            second = stream(int(seen[-1].id))
            seen += [await second.__anext__() for _ in range(HANG_LINES - 3)]
            await anyio.to_thread.run_sync(supervisor.stop, job["run_id"])
            rest = [event async for event in second]
            return seen, rest

        seen, rest = anyio.run(scenario)
        assert [e.id for e in seen] == [str(n) for n in range(1, HANG_LINES + 1)]
        # Whatever the stop made the child say — nothing on Windows, a
        # KeyboardInterrupt traceback after POSIX's SIGINT — comes after what
        # was seen, never again.
        assert all(int(e.id) > HANG_LINES for e in rest[:-1])
        assert rest[-1].event == "end"
        assert json.loads(rest[-1].data)["status"] == "stopped"

    def test_what_is_not_json_is_wrapped_not_dropped(self, web):
        client = web()
        run_id = finished(client, start(client, premise="stub:crash")["run_id"])["run_id"]
        events = sse(client.get(f"/api/runs/{run_id}/events").text)
        assert events[0]["event"] == "run.start"
        output = [e["data"]["message"] for e in events if e["event"] == "output"]
        assert output[-1] == "RuntimeError: the stub fell over on purpose"
        assert output[0].startswith("Traceback")
        assert events[-1]["data"]["status"] == "failed"

    def test_heartbeats_keep_the_connection_alive(self, web, monkeypatch):
        monkeypatch.setenv("MNP_STUB_DELAY", "0.03")
        client = web(sse_ping_s=0.03)
        job = start(client)
        body = client.get(f"/api/runs/{job['run_id']}/events").text
        assert ": ping" in body

    def test_an_unknown_run_is_404(self, web):
        client = web()
        assert client.get("/api/runs/r_nope").status_code == 404
        assert client.get("/api/runs/r_nope/events").status_code == 404
        assert client.post("/api/runs/r_nope/stop").status_code == 404


# -- secrets --------------------------------------------------------------------


SECRET = "tok-7f3a9c1e5b2d4f60a8e1"


class TestSecrets:
    """PRD 12.6: the redaction of 10.6 applies to everything sent to a browser."""

    @pytest.fixture
    def secret_env(self, monkeypatch):
        monkeypatch.setenv("MNP_TEST_API_KEY", SECRET)
        monkeypatch.setenv("MNP_STUB_SECRET_NAME", "MNP_TEST_API_KEY")

    def test_never_in_a_stream_or_a_response(self, secret_env, web, monkeypatch):
        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:secret")
        client = web()
        # Not in the premise, which is refused when it holds one (`launch.
        # SECRET_CHECKED`): in the model, which the command line still carries.
        job = start(client, premise="a story that mentions the key", model=SECRET)
        done = finished(client, job["run_id"])
        # The child really did write it: redaction is what keeps it out.
        assert SECRET in Path(done["events_path"]).read_text(encoding="utf-8")

        stream = client.get(f"/api/runs/{job['run_id']}/events").text
        assert SECRET not in stream and MARKER in stream
        for text in (
            json.dumps(job),
            client.get(f"/api/runs/{job['run_id']}").text,
            client.get("/api/runs").text,
        ):
            assert SECRET not in text

    def test_never_in_a_free_commands_answer(self, secret_env, web, monkeypatch):
        monkeypatch.setenv("MNP_STUB_ECHO_SECRET", "MNP_TEST_API_KEY")
        response = web().post("/api/estimate", json={"options": {}})
        assert response.status_code == 200
        assert SECRET not in response.text and MARKER in response.text

    def test_never_in_an_error(self, secret_env, web):
        response = web().post("/api/runs", json=run_body(parts=SECRET))
        assert response.status_code == 422
        assert SECRET not in response.text


# -- the free commands ------------------------------------------------------------


class TestFreeCommands:
    def test_the_schema_is_the_clis(self, web, story_schema):
        assert web().get("/api/schema").json() == story_schema

    def test_estimate(self, web, tmp_path):
        response = web().post("/api/estimate", json={"options": {"duration": "1h"}})
        assert response.status_code == 200
        body = response.json()
        assert body["cli"]["estimate"]["high"]["usd"] == 2.5
        assert body["web"]["suggested_max_cost"] == 3.75
        assert body["web"]["confirmation_required"] is True
        log = (tmp_path / "stub_invocations.jsonl").read_text(encoding="utf-8").splitlines()
        assert json.loads(log[-1])["argv"] == ["estimate", "--duration=1h", "--json"]

    def test_the_clis_refusal_comes_back_as_its_own(self, web):
        response = web().post("/api/estimate", json={"options": {"duration": "abc"}})
        assert response.status_code == 422
        assert response.json()["error"] == "ConfigError"
        assert response.json()["exit_code"] == 2

    def test_a_mistyped_option_never_reaches_the_cli(self, web, tmp_path):
        response = web().post("/api/estimate", json={"options": {"parts": "x"}})
        assert response.status_code == 422
        assert [c["argv"] for c in stub_calls(tmp_path)] == [["schema", "--json"]]

    def test_dry_run(self, web):
        client = web()
        response = client.post(
            "/api/dry-run", json={"options": {"premise": "p", "output": "x"}}
        )
        assert response.status_code == 200
        assert response.json()["cli"]["dry_run"] is True
        refused = client.post(
            "/api/dry-run", json={"options": {"premise": "p", "output": "x", "yes": True}}
        )
        assert refused.status_code == 422

    def test_validate_reports_a_failing_verdict_rather_than_erroring(self, web):
        client = web()
        ok = client.post("/api/validate", json={"options": {"bundle": "x"}}).json()
        assert (ok["exit_code"], ok["cli"]["verdict"]) == (0, "pass")
        bad = client.post("/api/validate", json={"options": {"bundle": "broken"}})
        assert bad.status_code == 200
        assert (bad.json()["exit_code"], bad.json()["cli"]["verdict"]) == (11, "fail")

    def test_validate_waits_for_a_run_on_the_same_bundle(self, web):
        client = web()
        job = start(client, premise="stub:hang", output="x")
        response = client.post("/api/validate", json={"options": {"bundle": "x"}})
        assert response.status_code == 409
        client.post(f"/api/runs/{job['run_id']}/stop")

    def test_show(self, web):
        client = web()
        body = client.get("/api/show", params={"bundle": "x", "what": "cast"}).json()
        assert "cast" in body["cli"]
        assert (
            client.get("/api/show", params={"bundle": "x", "what": "nope"}).status_code == 422
        )


# -- the child's environment ---------------------------------------------------------


class TestChildEnvironment:
    def test_session_variables_are_stripped_and_configuration_kept(
        self, web, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("CLAUDECODE", "1")
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "session-xyz")
        monkeypatch.setenv("CLAUDE_EFFORT", "max")
        monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "oauth-token-value-123")
        monkeypatch.setenv("CLAUDE_BINARY", "C:/tools/claude.exe")
        client = web()
        done = finished(client, start(client)["run_id"])
        env = stub_runs(tmp_path)[0]["env"]
        assert env["NO_COLOR"] == "1"
        assert env["PYTHONIOENCODING"] == "utf-8"
        assert env["PYTHONUTF8"] == "1"
        assert env["CLAUDECODE"] is None
        assert env["CLAUDE_CODE_SESSION_ID"] is None
        assert env["CLAUDE_EFFORT"] is None
        assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "oauth-token-value-123"
        assert env["CLAUDE_BINARY"] == "C:/tools/claude.exe"

        record = Path(done["argv_path"]).read_text(encoding="utf-8")
        unset = json.loads(record)["env"]["unset"]
        assert {"CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_EFFORT"} <= set(unset)
        assert "CLAUDE_CODE_OAUTH_TOKEN" not in unset
        assert "session-xyz" not in record


# -- auth -------------------------------------------------------------------------


class TestAuth:
    def test_every_run_route_is_guarded(self, web, monkeypatch):
        import base64

        monkeypatch.setenv("MNP_WEB_AUTH_PASSWORD", "s3cret-pass")
        client = web()
        for method, path in (
            ("get", "/api/runs"),
            ("post", "/api/runs"),
            ("get", "/api/runs/r_x/events"),
            ("get", "/api/schema"),
            ("post", "/api/estimate"),
        ):
            assert getattr(client, method)(path).status_code == 401, path
        token = base64.b64encode(b"operator:s3cret-pass").decode()
        authorised = {"Authorization": f"Basic {token}"}
        assert client.get("/api/runs", headers=authorised).status_code == 200


# -- other sites ------------------------------------------------------------------


EVIL = "https://evil.example"


class TestCrossSite:
    """PRD 12.6: a page the operator has open elsewhere cannot start, resume
    or stop a run through the operator's browser. It cannot read the
    answers, but it can send the request — with a confirmation and a
    ceiling of its own choosing."""

    @pytest.mark.parametrize(
        "headers",
        [
            {"Origin": EVIL},
            {"Origin": "null"},
            {"Sec-Fetch-Site": "cross-site"},
            {"Sec-Fetch-Site": "same-site", "Origin": "http://localhost:3000"},
        ],
    )
    def test_another_page_cannot_start_a_run(self, web, tmp_path, headers):
        client = web()
        response = client.post("/api/runs", json=run_body(), headers=headers)
        assert response.status_code == 403
        assert response.json()["error"] == "CrossSiteRefused"
        assert stub_calls(tmp_path) == []  # not even a pre-flight
        assert client.get("/api/runs").json() == []

    def test_nor_stop_one(self, web):
        """Stop has no body, so no content type protects it."""
        client = web()
        job = start(client, premise="stub:hang")
        refused = client.post(f"/api/runs/{job['run_id']}/stop", headers={"Origin": EVIL})
        assert refused.status_code == 403
        assert client.get(f"/api/runs/{job['run_id']}").json()["status"] == "running"
        assert client.post(f"/api/runs/{job['run_id']}/stop").json()["status"] == "stopped"

    def test_this_servers_own_pages_can(self, web):
        headers = {"Origin": BASE, "Sec-Fetch-Site": "same-origin"}
        assert web().post("/api/runs", json=run_body(), headers=headers).status_code == 202

    @pytest.mark.parametrize("headers", [{}, {"Content-Type": "text/plain"}])
    def test_a_body_that_is_not_declared_json_is_not_read_as_json(self, web, headers):
        """No Content-Type is what a `no-cors` fetch of a Blob sends, and it
        needs no CORS preflight. FastAPI before 0.132 parsed it as JSON."""
        client = web()
        body = json.dumps(run_body()).encode()
        assert client.post("/api/runs", content=body, headers=headers).status_code == 422
        assert client.get("/api/runs").json() == []

    def test_a_rebound_hostname_is_not_answered(self, web):
        """DNS rebinding: a page on its own hostname, resolved to 127.0.0.1,
        is same-origin to the browser. Only the Host header gives it away."""
        client = web()
        rebound = "evil.example:8080"
        for path in ("/", "/api/runs", "/api/schema"):
            assert client.get(path, headers={"Host": rebound}).status_code == 403, path
        post = client.post(
            "/api/runs",
            json=run_body(),
            headers={"Host": rebound, "Origin": f"http://{rebound}"},
        )
        assert post.status_code == 403
        for host in ("localhost:8080", "[::1]:8080", "127.0.0.1"):
            assert client.get("/healthz", headers={"Host": host}).status_code == 200, host

    def test_an_exposed_server_leaves_the_host_to_its_password(self, web, monkeypatch):
        """Bound beyond loopback its names are not knowable here; auth is
        mandatory there, and a rebound page carries none of its credentials."""
        import base64

        monkeypatch.setenv("MNP_WEB_AUTH_PASSWORD", "s3cret-pass")
        client = web(host="0.0.0.0")
        token = base64.b64encode(b"operator:s3cret-pass").decode()
        headers = {"Host": "192.168.1.20:8080", "Authorization": f"Basic {token}"}
        assert client.get("/healthz", headers=headers).status_code == 200
        assert client.get("/healthz", headers={"Host": "192.168.1.20:8080"}).status_code == 401


# -- the real CLI, for what is free ---------------------------------------------------


class TestAgainstTheRealCLI:
    """The contract the stub imitates, checked once against mnp-story itself.
    Only `schema` and `estimate`: free, offline, and no provider is built."""

    @pytest.fixture
    def real_cli(self, monkeypatch):
        from mnp_web.storycli import StoryCLI

        repo = Path(__file__).resolve().parents[2]
        paths = [str(repo / "packages" / p / "src") for p in ("mnp-core", "mnp-story")]
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
        return StoryCLI([sys.executable, "-m", "mnp_story.cli"], cwd=repo)

    def test_schema_and_estimate(self, real_cli, story_schema):
        assert real_cli.schema() == story_schema
        payload = real_cli.run(["estimate", "--json", "--duration=1h"]).payload
        assert payload["estimate"]["high"]["usd"] > 0
        assert payload["estimate"]["confirmation_uses"] == "high"

    def test_a_refusal_is_a_json_error(self, real_cli):
        from mnp_web.storycli import StoryCLIError

        with pytest.raises(StoryCLIError) as caught:
            real_cli.run(["estimate", "--json", "--parts=x"])
        assert caught.value.error == "UsageError"
        assert caught.value.exit_code == 2
        assert caught.value.status == 422
