"""The Library and Story screens show what is really there. PRD 12.5.

Four ways they did not: a backend every command refuses shown green because
its key is set; a run in progress titled and shown by an outline run's
blueprint it may not be writing; a single bundle at the root of a story in
parts silently ignored; and an unfinished story in parts, started in a shell,
with no way to resume it from the screens that promise one.

Whose a checkpoint is, and what continuing it buys, is `show --what
checkpoint`'s answer: the real CLI's in process for a checkpoint it can read,
the stub's reading of a stub-sized one below.
"""

from __future__ import annotations

import html
import json
import os
import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_screens import InProcessCLI, in_progress, multi, single

from mnp_web.app import create_app
from mnp_web.library import IN_PROGRESS, MULTIPART, Library
from mnp_web.programs import DISABLED, OK, UNKNOWN, provider_status
from mnp_web.settings import load_settings
from mnp_web.storycli import StoryCLI

BASE = "http://127.0.0.1:8080"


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
def make_client(stories, tmp_path, story_schema):
    def make(cli: StoryCLI | None = None) -> TestClient:
        app = create_app(load_settings(stories_root=stories, workspace=tmp_path / "ws"))
        app.state.story_cli = cli if cli is not None else InProcessCLI(story_schema)
        return TestClient(app, base_url=BASE)

    return make


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def environment(response) -> str:
    return re.search(
        r'<section class="panel compact" aria-labelledby="env-h">.*?</section>',
        response.text,
        re.S,
    ).group(0)


class TestADisabledBackend:
    """No backend is refused today; `refusing_schema` is the CLI's schema with
    `anthropic` refused, as one would be."""

    def test_is_shown_disabled_with_its_reason_whatever_is_configured(
        self, make_client, monkeypatch, refusing_schema, refused_backend
    ):
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-NEVER-RENDERED-000000")
        panel = environment(make_client(InProcessCLI(refusing_schema)).get("/settings"))
        entry = re.search(r"<code>anthropic</code></dt>\s*<dd>(.*?)</dd>", panel, re.S).group(1)
        assert 'class="ok"' not in entry
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", entry)).split())
        assert text.startswith("disabled:") and refused_backend in text
        assert "NEVER-RENDERED" not in panel

    def test_the_rebuilt_backend_is_shown_as_mnp_story_finds_it(self, make_client, monkeypatch):
        """What the CLI's own schema says now: `anthropic` enabled, so the
        panel reports what `providers --json` says of it — built as a run
        builds it — whatever this server's environment holds."""
        from mnp_core.infra.errors import ConfigError
        from mnp_story.providers.llm import anthropic_sdk

        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-NEVER-RENDERED-000000")

        def no_sdk():
            raise ConfigError(anthropic_sdk._MISSING_SDK)

        monkeypatch.setattr(anthropic_sdk, "_load_sdk", no_sdk)
        panel = environment(make_client().get("/settings"))
        entry = re.search(r"<code>anthropic</code></dt>\s*<dd>(.*?)</dd>", panel, re.S).group(1)
        assert 'class="warn"' in entry and "SDK is not installed" in entry
        assert "disabled" not in entry and "NEVER-RENDERED" not in panel

    def test_without_an_answer_nothing_is_claimed(self, monkeypatch):
        """Before mnp-story has answered, a configured key claims nothing:
        neither green nor a warning."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-x")
        by_name = {p.name: p for p in provider_status(None)}
        assert by_name["anthropic"].state == UNKNOWN
        assert "ANTHROPIC_API_KEY" not in by_name["anthropic"].detail

    def test_the_schema_decides(self, story_schema, refusing_schema, monkeypatch):
        ready = {"anthropic": {"ready": True, "detail": "found"}}
        by_name = {p.name: p for p in provider_status(refusing_schema, ready)}
        assert by_name["anthropic"].state == DISABLED and not by_name["anthropic"].usable
        enabled = {p.name: p for p in provider_status(story_schema, ready)}
        assert enabled["anthropic"].state == OK

    def test_settings_asks_only_the_free_providers_command(
        self, make_client, stories, story_schema
    ):
        """Whether a backend can be used is asked of mnp-story (PRD 12.3),
        by the one free command that says so, and never by a run — on the
        Settings screen; the Library no longer asks at all."""
        cli = InProcessCLI(story_schema)
        client = make_client(cli)
        assert client.get("/").status_code == 200
        assert ["providers", "--json"] not in cli.calls
        assert client.get("/settings").status_code == 200
        assert ["providers", "--json"] in cli.calls


def outline_files(path: Path, title: str) -> None:
    """An outline run's files, beside whatever checkpoint `path` holds."""
    path.mkdir(parents=True, exist_ok=True)
    (path / "story_bible.json").write_text(json.dumps({"title": title}), encoding="utf-8")
    (path / "outline.json").write_text(json.dumps({"arcs": []}), encoding="utf-8")


def labelled_story(client, path: Path):
    """The story as the screens label it: its checkpoint read by the client's CLI."""
    from mnp_web import checkpoints

    state = client.app.state
    return checkpoints.label(state, state.library.story(path))


class TestARunInProgressBesideAnOutline:
    def test_it_is_not_titled_by_the_outline(self, stories, make_client):
        """A checkpoint that is not the outline's (the real CLI reads this one
        as a run's that recorded no agreement) beside an outline's files."""
        path = in_progress(stories, "tide")
        outline_files(path, "The Outline Reviewed Last Week")
        client = make_client()
        info = labelled_story(client, path)
        assert info.kind == IN_PROGRESS
        assert info.title == "tide", "its checkpoint holds no blueprint to name it"
        assert info.earlier_outline_title == "The Outline Reviewed Last Week"
        assert info.sidecars_are_earlier

        row = words(client.get("/"))
        assert "tide Run in progress or interrupted" in row
        assert "An outline run's blueprint is in this folder too" in row
        story = client.get("/story/tide")
        assert "<h1>tide</h1>" in story.text
        assert "are an earlier mnp-story outline run's" in words(story)

    def test_its_blueprint_tab_says_whose_it_is(self, stories, make_client):
        path = in_progress(stories, "tide")
        outline_files(path, "The Outline Reviewed Last Week")
        text = words(make_client().get("/story/tide?section=blueprint"))
        assert "From an earlier mnp-story outline run in this folder" in text
        assert "not the run whose checkpoint is here" in text

    def test_a_finished_bundle_s_blueprint_is_its_own(self, stories, make_client):
        single(stories)
        text = words(make_client().get("/story/solo?section=blueprint"))
        assert "may not be what the run here is writing" not in text


def mixed(stories: Path) -> Path:
    """What a single-part `--force` rerun of a multi-part folder leaves."""
    path = multi(stories, "mixed")
    solo = single(stories, "solo_src")
    for name in ("bundle.json", "script.json"):
        shutil.copy2(solo / name, path / name)
    shutil.rmtree(solo)
    return path


class TestARootBundleBesideParts:
    def test_it_is_read_and_reported_not_ignored(self, stories):
        info = Library(stories).story(mixed(stories))
        assert info.kind == MULTIPART and info.ambiguous
        assert info.root_bundle is not None and info.root_bundle.loaded
        assert info.verdict is None, "two stories have no one verdict"
        problem = " ".join(info.problems)
        assert "this folder holds two stories" in problem
        assert "mnp-produce pointed at the folder reads the root bundle" in problem

    def test_both_screens_say_so(self, stories, make_client):
        mixed(stories)
        client = make_client()
        row = words(client.get("/"))
        assert "Two stories" in row and "this folder holds two stories" in row
        story = words(client.get("/story/mixed"))
        assert "This folder holds two stories" in story
        assert "Part 1" in story, "the parts are still shown"

    def test_a_story_in_parts_alone_is_not_ambiguous(self, stories):
        info = Library(stories).story(multi(stories))
        assert not info.ambiguous and info.root_bundle is None


def through_part_one(stories: Path) -> Path:
    """A story in parts with its later part planned: `--through-part 1`."""
    path = multi(stories)
    index = json.loads((path / "story.json").read_text(encoding="utf-8"))
    index["parts"][-1]["status"] = "planned"
    index["parts"][-1]["bundle"] = None
    index["parts"][-1]["gates"] = None
    (path / "story.json").write_text(json.dumps(index), encoding="utf-8")
    last = index["parts"][-1]["number"]
    shutil.rmtree(path / f"part_{last:02d}")
    return path


def checkpoint(path: Path, state: dict) -> None:
    """A stub-sized checkpoint: what it holds is what it says."""
    file = path / ".work" / "story_state.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(state), encoding="utf-8")


#: A `--resume --through-part 2` started in a shell and interrupted: part 1
#: written, part 2 one chapter short.
PART_TWO_STOPPED = {
    "premise": "premise of the saga story",
    "bible": {"title": "t"},
    "plans": [{}] * 4,
    "chapters": [{}] * 3,
    "agreed": {"scope": "prose", "through_part": 2, "audit": True},
}


@pytest.fixture
def stub_client(stories, tmp_path, stub_program):
    """Over the stub child, not started: its `show --what checkpoint` reads a
    stub-sized checkpoint for what it says."""
    app = create_app(
        load_settings(stories_root=stories, workspace=tmp_path / "ws"), program=stub_program
    )
    return TestClient(app, base_url=BASE)


class TestAnUnfinishedStoryInParts:
    def test_a_run_interrupted_in_a_later_part_is_offered_a_resume(self, stories, stub_client):
        path = through_part_one(stories)
        checkpoint(path, PART_TWO_STOPPED)
        client = stub_client
        info = labelled_story(client, path)
        assert info.unfinished_run
        assert info.resume_through_part == 2

        assert '/new?resume=saga"' in client.get("/").text
        assert '/new?resume=saga"' in client.get("/story/saga").text
        form = client.get("/new?resume=saga")
        text = words(form)
        assert "Resuming the unfinished run in saga" in text
        assert 'name="resume_of" value="saga"' in form.text
        assert re.search(r'name="through_part"[^>]*value="2"', form.text)
        assert re.search(r'name="parts"[^>]*value="2"', form.text)
        assert "premise of the saga story" in form.text

    def test_its_review_is_a_resume_of_that_part(self, stories, tmp_path, stub_program):
        from tests.test_web_runs import POLL, _reap, stub_calls

        path = through_part_one(stories)
        checkpoint(path, PART_TWO_STOPPED)
        workspace = (tmp_path / "ws").resolve()
        app = create_app(
            load_settings(stories_root=stories, workspace=workspace),
            program=stub_program,
            poll_s=POLL,
        )
        with TestClient(app, base_url=BASE) as client:
            form = client.get("/new?resume=saga").text
            # What the prefilled form posts back.
            values = dict(re.findall(r'name="([a-z_]+)"[^>]*value="([^"]*)"', form))
            data = {
                "command": "generate",
                "action": "review",
                "resume_of": "saga",
                "premise": "premise of the saga story",
                **{k: values[k] for k in ("output", "parts", "through_part", "duration")},
            }
            review = client.post("/new/review", data=data, follow_redirects=False)
            assert review.status_code == 303, words(review)
            page = words(client.get(review.headers["location"]))
            assert "continues the unfinished run in saga" in page
        _reap(workspace, stories)
        dry = [c["argv"] for c in stub_calls(tmp_path) if "--dry-run" in c["argv"]][-1]
        assert "--resume" in dry and "--through-part=2" in dry
        assert f"--output={path}" in dry

    def test_a_part_a_ceiling_cut_short_is_too(self, stories, stub_client):
        path = through_part_one(stories)
        index = json.loads((path / "story.json").read_text(encoding="utf-8"))
        index["parts"][-1]["status"] = "partial"
        (path / "story.json").write_text(json.dumps(index), encoding="utf-8")
        checkpoint(path, {**PART_TWO_STOPPED, "plans": [{}] * 3, "agreed": {"scope": "prose"}})
        assert labelled_story(stub_client, path).unfinished_run

    def test_a_finished_through_part_run_is_not_an_unfinished_one(self, stories, stub_client):
        """Buying the next part is not resuming an interrupted run."""
        path = through_part_one(stories)
        checkpoint(
            path,
            {
                **PART_TWO_STOPPED,
                "plans": [{}] * 2,
                "chapters": [{}] * 2,
                "agreed": {"scope": "prose", "through_part": 1},
            },
        )
        info = labelled_story(stub_client, path)
        assert not info.unfinished_run and info.next_part == 2
        page = stub_client.get("/").text
        assert "/new?resume=saga" not in page and "/new?from=saga&amp;part=2" in page

    def test_a_story_with_every_part_written_is_not(self, stories, stub_client):
        path = multi(stories)
        checkpoint(path, {**PART_TWO_STOPPED, "plans": [{}] * 3, "agreed": {"scope": "prose"}})
        assert not labelled_story(stub_client, path).unfinished_run
