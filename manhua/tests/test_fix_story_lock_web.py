"""mnp-web and the story writer lock (`mnp_core.infra.lock`).

The web guarded only its own jobs: an Edit-screen save or Validate under a
`generate` running in a terminal, or a run started on a folder a terminal
run was writing, went ahead. Now the Edit screen takes the same lock around
its writes, Validate names a holder before it starts the child (which takes
the lock itself), and a run's pre-flight `lock` — the CLI's own probe —
refuses a run on a story another process is writing.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_fix_story_lock import content, held_elsewhere
from tests.test_web_edit import NEW_LINE, fingerprint, saga, save, solo, stub_calls, words
from tests.test_web_runs import BASE, POLL, _reap, run_body

from mnp_core.infra.lock import LOCK_FILE, probe
from mnp_web import launch
from mnp_web.app import create_app
from mnp_web.commands import RequestError
from mnp_web.settings import load_settings
from mnp_web.storycli import CLIResult, StoryCLI, StoryCLIError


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
def app(stories, workspace, stub_program):
    return create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )


@pytest.fixture
def client(app) -> TestClient:
    return TestClient(app, base_url=BASE)


@pytest.fixture
def served(app, stories, workspace):
    with TestClient(app, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


class TestTheEditScreen:
    def test_a_save_is_refused_while_a_terminal_run_holds_the_story(
        self, stories, client
    ) -> None:
        path = solo(stories)
        before = content(path)
        with held_elsewhere(path, "mnp-story generate") as (_, pid):
            response = save(
                client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path)
            )
            assert response.status_code == 409, words(response)
            said = words(response)
            assert "mnp-story generate" in said and f"pid {pid}" in said
            assert "is writing this story now" in said and "nothing was saved" in said
        assert content(path) == before, "nothing was written"

    def test_a_holder_that_arrives_after_the_look_is_refused_at_the_write(
        self, stories, client, monkeypatch
    ) -> None:
        """`exclusive` only looks; the write takes the lock itself (`_commit`)."""
        from mnp_web import edits

        path = solo(stories)
        before = content(path)
        with held_elsewhere(path) as (_, pid):
            monkeypatch.setattr(
                edits, "probe_lock", lambda folder: {"held": False, "this_process": False}
            )
            response = save(
                client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path)
            )
            assert response.status_code == 409, words(response)
            assert f"pid {pid}" in words(response)
        assert content(path) == before

    def test_a_refused_save_touches_nothing(self, stories, client) -> None:
        path = solo(stories)
        with held_elsewhere(path):
            mtime = path.stat().st_mtime_ns
            save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
            assert path.stat().st_mtime_ns == mtime

    def test_a_part_is_refused_while_its_story_is_held(self, stories, client) -> None:
        root = saga(stories)
        part = root / "part_02"
        before = content(root)
        with held_elsewhere(root) as (_, pid):
            response = save(
                client,
                "saga",
                "0027",
                part=2,
                narration=NEW_LINE,
                fingerprint=fingerprint(part),
            )
            assert response.status_code == 409, words(response)
            assert f"pid {pid}" in words(response)
        assert content(root) == before

    def test_a_save_on_a_free_story_takes_and_lets_go_of_the_lock(
        self, stories, client
    ) -> None:
        path = solo(stories)
        response = save(
            client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path)
        )
        assert response.status_code in (200, 303), words(response)
        assert NEW_LINE in (path / "script.json").read_text(encoding="utf-8")
        assert probe(path)["held"] is False
        assert not (path / LOCK_FILE).exists(), "the save leaves no lock file behind"

    def test_validate_is_refused_before_the_child_starts(
        self, stories, client, tmp_path
    ) -> None:
        path = solo(stories)
        with held_elsewhere(path, "mnp-story regen-chapter") as (_, pid):
            response = client.post("/story/solo/edit/validate")
            assert response.status_code == 409, words(response)
            said = words(response)
            assert "mnp-story regen-chapter" in said and f"pid {pid}" in said
        assert not any(call and call[0] == "validate" for call in stub_calls(tmp_path))

    def test_the_api_validate_is_refused(self, stories, client, tmp_path) -> None:
        path = solo(stories)
        with held_elsewhere(path) as (_, pid):
            response = client.post("/api/validate", json={"options": {"bundle": str(path)}})
            assert response.status_code == 409, response.text
            body = response.json()
            assert body["error"] == "StoryLocked" and f"pid {pid}" in body["detail"]
        assert not any(call and call[0] == "validate" for call in stub_calls(tmp_path))


class TestTheCLIsRefusal:
    def test_a_storylocked_answer_is_a_conflict(self, tmp_path) -> None:
        answer = (
            '{"schema_version": 2, "error": "StoryLocked", "detail": "held by pid 7", '
            '"exit_code": 2, "lock": {"held": true, "pid": 7}}'
        )
        cli = StoryCLI([sys.executable, "-c", f"print({answer!r})"], cwd=tmp_path)
        with pytest.raises(StoryCLIError) as refused:
            cli.run(["validate", "x", "--json"])
        assert refused.value.status == 409 and refused.value.error == "StoryLocked"


def _reporting_the_lock(monkeypatch, folder: Path) -> None:
    """The stub's dry runs, carrying the `lock` the real CLI's carry: the
    probe of the folder, made by the same code."""
    real = StoryCLI.run

    def run(self, args, **kw):
        result = real(self, args, **kw)
        if "--dry-run" in args:
            return CLIResult({**result.payload, "lock": probe(folder)}, result.exit_code)
        return result

    monkeypatch.setattr(StoryCLI, "run", run)


class TestARunOnAHeldStory:
    def test_is_refused_naming_the_holder(self, stories, served, monkeypatch) -> None:
        folder = stories / "x"
        _reporting_the_lock(monkeypatch, folder)
        with held_elsewhere(folder, "mnp-story generate") as (_, pid):
            response = served.post("/api/runs", json=run_body())
            assert response.status_code == 409, response.text
            body = response.json()
            assert body["error"] == "StoryLocked"
            assert f"pid {pid}" in body["detail"] and "mnp-story generate" in body["detail"]
        assert not (folder / ".work" / "story_state.json").exists()

    def test_a_free_story_starts(self, stories, served, monkeypatch) -> None:
        _reporting_the_lock(monkeypatch, stories / "x")
        response = served.post("/api/runs", json=run_body())
        assert response.status_code == 202, response.text


class _Index:
    def __init__(self, jobs) -> None:
        self._jobs = jobs

    def active(self):
        return self._jobs


class _Supervisor:
    def __init__(self, jobs=()) -> None:
        self.index = _Index(list(jobs))


class TestRefuseForeignWriter:
    def test_no_lock_reported_refuses_nothing(self) -> None:
        launch.refuse_foreign_writer({"confirmation": {}}, _Supervisor())
        launch.refuse_foreign_writer(None, _Supervisor())
        launch.refuse_foreign_writer({"lock": {"held": False}}, _Supervisor())

    def test_this_server_is_not_a_foreign_writer(self) -> None:
        mine = {"lock": {"held": True, "pid": os.getpid(), "command": "mnp-web edit"}}
        launch.refuse_foreign_writer(mine, _Supervisor())

    def test_one_of_its_own_jobs_is_that_jobs_clash(self) -> None:
        from mnp_web.jobs import Job

        job = Job(
            run_id="r1",
            command="generate",
            argv=[],
            cwd=".",
            bundle="x",
            status="running",
            run_dir=".",
            argv_path="a",
            events_path="e",
            stdout_path="s",
            created_at="t",
            pid=4242,
        )
        with pytest.raises(RequestError) as refused:
            launch.refuse_foreign_writer(
                {"lock": {"held": True, "pid": 4242}}, _Supervisor([job])
            )
        assert refused.value.error == "BundleBusy"

    def test_anyone_else_is_refused(self) -> None:
        with pytest.raises(RequestError) as refused:
            launch.refuse_foreign_writer(
                {"lock": {"held": True, "pid": 4242, "command": "mnp-story outline"}},
                _Supervisor(),
            )
        assert refused.value.error == "StoryLocked" and refused.value.status == 409
        assert "mnp-story outline (pid 4242" in refused.value.detail
