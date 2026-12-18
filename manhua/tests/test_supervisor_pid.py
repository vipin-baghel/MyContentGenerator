"""A run's process is always recorded, or stopped. PRD 12.4.

A run whose pid never reached the job index can be neither stopped nor
re-adopted, and a Stop that then recorded it `stopped` freed its bundle for a
second writer while it went on spending. Every child here is the stub
(`tests/fixtures/stub_mnp_story.py`); nothing can spend.
"""

from __future__ import annotations

import contextlib
import os
import sqlite3
import threading
from pathlib import Path

import psutil
import pytest
from fastapi.testclient import TestClient
from tests.test_web_runs import (
    BASE,
    HANG_LINES,
    POLL,
    _reap,
    finished,
    running_job,
    running_with,
    start,
    stub_runs,
    wait_for,
)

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


@pytest.fixture
def client(stories, workspace, stub_program):
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace, max_concurrent_runs=1),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


class TestAPidThatCannotBeRecorded:
    def test_the_child_is_stopped_and_the_run_failed_with_the_reason(
        self, client, monkeypatch, tmp_path
    ):
        index = client.app.state.supervisor.index
        launched: list[int] = []

        def broken(run_id, *, pid, pid_created):
            launched.append(pid)
            raise sqlite3.OperationalError("database or disk is full")

        monkeypatch.setattr(index, "set_process", broken)
        response = client.post(
            "/api/runs",
            json={
                "command": "generate",
                "options": {"premise": "stub:hang", "output": "x", "max_cost": 5},
                "confirm": True,
                "confirm_usd": 2.5,
            },
        )
        # The request was accepted: the failure is the run's, and recorded.
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        done = finished(client, run_id)
        assert done["status"] == jobs.FAILED
        assert "could not record the process" in done["error"]
        assert "database or disk is full" in done["error"]
        # Tried twice, then stopped at once: nothing of it is left running —
        # neither the process started nor the stub under it (a venv's
        # python.exe is a launcher, so the stub is a generation down).
        assert len(launched) == 2 and len(set(launched)) == 1
        for pid in {launched[0], *(r["pid"] for r in stub_runs(tmp_path))}:
            wait_gone(pid)

        # The bundle is free, and the queue moves.
        monkeypatch.setattr(index, "set_process", JobIndex.set_process.__get__(index))
        again = start(client, output="x")
        assert finished(client, again["run_id"])["status"] == jobs.SUCCEEDED
        assert stub_runs(tmp_path)[-1]["argv"][1] == "--premise=stub:ok"

    def test_a_transient_failure_is_retried_and_the_run_goes_on(self, client, monkeypatch):
        index = client.app.state.supervisor.index
        real, failures = index.set_process, []

        def flaky(run_id, **kw):
            if not failures:
                failures.append(run_id)
                raise sqlite3.OperationalError("database is locked")
            return real(run_id, **kw)

        monkeypatch.setattr(index, "set_process", flaky)
        job = running_with(client, start(client, premise="stub:hang")["run_id"], HANG_LINES)
        assert job["pid"] is not None and job["status"] == jobs.RUNNING
        assert failures == [job["run_id"]]
        stopped = client.post(f"/api/runs/{job['run_id']}/stop").json()
        assert stopped["status"] == jobs.STOPPED


class TestStoppingARunWithNoRecordedProcess:
    def test_it_is_refused_not_recorded_stopped(self, client, workspace):
        """No pid and no handle: the process may still be writing the bundle,
        so "stopped" would free it for a second writer."""
        lost = running_job(workspace, "r_20260101_0000_nopid", bundle=str(workspace / "b"))
        response = client.post(f"/api/runs/{lost}/stop")
        assert response.status_code == 409
        assert response.json()["error"] == "NotStoppable"
        assert "never recorded" in response.json()["detail"]
        assert JobIndex(workspace / "jobs.db").get(lost).status == jobs.RUNNING

    def test_the_run_screen_says_so_too(self, client, workspace):
        lost = running_job(workspace, "r_20260101_0000_nopid")
        page = client.post(f"/runs/{lost}/stop")
        assert page.status_code == 409
        assert "Nothing was stopped" in page.text
        assert JobIndex(workspace / "jobs.db").get(lost).status == jobs.RUNNING

    def test_this_server_s_own_handle_still_stops_it(self, client, workspace):
        """A pid missing from the index, but a child this server started: the
        Popen handle reaches it, and the stop is real."""
        supervisor = client.app.state.supervisor
        job = running_with(client, start(client, premise="stub:hang")["run_id"], HANG_LINES)
        pid = job["pid"]
        with sqlite3.connect(workspace / "jobs.db") as db:
            db.execute("UPDATE jobs SET pid = NULL WHERE run_id = ?", (job["run_id"],))
        assert supervisor.index.get(job["run_id"]).pid is None
        stopped = client.post(f"/api/runs/{job['run_id']}/stop").json()
        assert stopped["status"] == jobs.STOPPED
        wait_gone(pid)


def test_a_restart_says_an_unrecorded_process_may_still_be_running(
    stories, workspace, stub_program
):
    """Left by a server that stopped between starting a run and recording it:
    settled `interrupted`, as before, but never as a run known to be over."""
    lost = running_job(workspace, "r_20260101_0000_crash", bundle=str(stories / "x"))
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
    )
    with TestClient(app, base_url=BASE) as client:
        job = client.get(f"/api/runs/{lost}").json()
    assert job["status"] == jobs.INTERRUPTED
    assert "never recorded" in job["error"] and "end it before resuming" in job["error"]
    assert str(stories / "x") in job["error"]


def wait_gone(pid: int) -> None:
    """Wait until `pid` has exited (a zombie counts)."""
    with contextlib.suppress(psutil.Error):
        proc = psutil.Process(pid)
        wait_for(lambda: not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE)


def race(index: JobIndex, *, threads: int = 8, each: int = 4) -> list[str]:
    """Every thread's errors, from `threads` threads starting at once on
    `index`, each creating, claiming and listing `each` jobs."""
    errors: list[str] = []
    barrier = threading.Barrier(threads)

    def work(n: int) -> None:
        try:
            barrier.wait()
            for i in range(each):
                run_id = f"r_{n}_{i}"
                index.create(
                    Job(
                        run_id=run_id,
                        command="generate",
                        argv=["mnp-story"],
                        cwd=".",
                        bundle=None,
                        status=jobs.QUEUED,
                        run_dir=".",
                        argv_path=".",
                        events_path=".",
                        stdout_path=".",
                        created_at=utc_now(),
                    )
                )
                index.claim(run_id)
                index.list()
        except Exception as exc:  # the test is that none happen
            errors.append(repr(exc))

    workers = [threading.Thread(target=work, args=(n,)) for n in range(threads)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    return errors


class TestAFreshIndexUnderConcurrentRequests:
    def test_first_connections_racing_never_fail(self, tmp_path):
        """Switching a new index to WAL needs it to itself, and SQLite refuses
        a racing connection at once rather than waiting: concurrent first
        requests on a new or recreated jobs.db failed `database is locked`."""
        for attempt in range(5):
            index = JobIndex(tmp_path / f"try_{attempt}" / "jobs.db")
            assert race(index) == []
            assert len(index.list(limit=100)) == 32

    def test_set_process_says_whether_the_job_was_there(self, tmp_path):
        index = JobIndex(tmp_path / "jobs.db")
        assert index.set_process("r_missing", pid=1, pid_created=1.0) is False
