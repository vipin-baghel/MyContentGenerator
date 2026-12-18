"""The labels a checkpoint puts on a story are mnp-story's reading of it. PRD 12.5, 12.7.

Whose checkpoint a folder holds, whether a run there stopped before it
finished, what continuing it buys and with which settings: the Library, Story,
New story and Run screens used to guess all of it from file times, and a copy
that does not keep them (`cp -r`, a zip, some sync tools) made every guess
wrong at once — a finished story offered a resume, an outline shown as a run
in progress. They now ask `mnp-story show --what checkpoint --json`.

These stories are written by the real CLI over the scripted provider (no
network, nothing spent) and read by the real CLI in this interpreter
(`InProcessCLI`), so the view the screens read is the CLI's own; the copies
below have every file time reset, the checkpoint newest — the shape the
heuristics mislabelled.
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
from tests.test_parts import provider as parts_provider
from tests.test_resume_scope import PREMISE, generate, outline
from tests.test_web_screens import InProcessCLI, MissingCLI, single

from mnp_core.infra.logs import enable_events
from mnp_web.app import create_app
from mnp_web.checkpoints import CheckpointView, for_folder
from mnp_web.jobs import Job
from mnp_web.launch import has_checkpoint
from mnp_web.library import IN_PROGRESS, OUTLINE_ONLY, Library, labelled
from mnp_web.settings import load_settings

BASE = "http://127.0.0.1:8080"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    yield
    enable_events(False)


@pytest.fixture
def names(tmp_path) -> str:
    path = tmp_path / "names.txt"
    path.write_text("title: Some Published Series\n", encoding="utf-8")
    return str(path)


@pytest.fixture
def stories(tmp_path) -> Path:
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return root


@pytest.fixture
def make_client(stories, tmp_path, story_schema):
    """Never started: the supervisor keeps out of its workspace."""

    def make(cli=None) -> TestClient:
        app = create_app(load_settings(stories_root=stories, workspace=tmp_path / "ws"))
        app.state.story_cli = cli if cli is not None else InProcessCLI(story_schema)
        return TestClient(app, base_url=BASE)

    return make


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def copied_without_times(src: Path, dst: Path) -> Path:
    """Every file stamped at one moment, the checkpoint an hour later: by file
    times, a run that checkpointed after writing everything else."""
    shutil.copytree(src, dst)
    stamp = 2_000_000_000
    for path in sorted(dst.rglob("*")):
        os.utime(path, (stamp, stamp))
    os.utime(dst / ".work" / "story_state.json", (stamp + 3600, stamp + 3600))
    return dst


def finished(monkeypatch, out: Path, names: str, *flags) -> Path:
    result = generate(monkeypatch, parts_provider(), out, names, "--yes", *flags)
    assert result.exit_code in (0, 11), result.output
    return out


class TestAFinishedStoryCopiedWithoutItsTimes:
    def test_is_not_offered_a_resume(self, make_client, stories, tmp_path, monkeypatch, names):
        original = finished(monkeypatch, tmp_path / "elsewhere" / "tale", names)
        copied_without_times(original, stories / "tale")
        client = make_client()
        library = client.get("/")
        assert library.status_code == 200
        assert "/new?resume=tale" not in library.text
        story = client.get("/story/tale")
        assert "/new?resume=tale" not in story.text
        assert "stopped before it finished" not in words(story)
        info = client.app.state.library.story(stories / "tale")
        assert info.has_checkpoint and info.checkpoint is None, "read_story asks nothing"

    def test_an_outline_copied_so_is_still_the_outline(
        self, make_client, stories, tmp_path, monkeypatch, names
    ):
        original = tmp_path / "elsewhere" / "plan"
        assert outline(monkeypatch, parts_provider(), original, names).exit_code == 0
        copied_without_times(original, stories / "plan")
        client = make_client()
        row = words(client.get("/"))
        assert "Outline only" in row and "Run in progress" not in row
        assert 'href="/new?from=plan"' in client.get("/").text
        story = words(client.get("/story/plan"))
        assert "Buy the prose when it reads well" in story


class TestARunThatStopped:
    def test_is_offered_its_resume_filled_in_from_its_checkpoint(
        self, make_client, stories, monkeypatch, names
    ):
        out = stories / "halfway"
        result = generate(
            monkeypatch, parts_provider(), out, names, "--yes", "--max-cost", "0.085"
        )
        assert result.exit_code == 9, result.output
        client = make_client()
        row = words(client.get("/"))
        assert "Run in progress or interrupted" in row
        assert "a prose run's checkpoint, holding the blueprint, the arc outline" in row
        assert "1 of 4 chapters written" in row
        assert "(3 chapters)" in row, "what is left, as the CLI counts it"
        assert 'href="/new?resume=halfway"' in client.get("/").text
        form = client.get("/new?resume=halfway").text
        values = dict(re.findall(r'name="([a-z_]+)"[^>]*value="([^"]*)"', form))
        assert values["duration"] == "20m" and values["parts"] == "2"
        assert values["chapter_length"] == "10m" and values["arcs"] == "4-4"
        assert values["wpm"] == "150"
        assert html.escape(PREMISE, quote=False) in form
        assert "filled in from the checkpoint itself" in words(
            client.get("/new?resume=halfway")
        )

    def test_a_story_bought_a_part_at_a_time_offers_the_next_part(
        self, make_client, stories, monkeypatch, names
    ):
        finished(monkeypatch, stories / "serial", names, "--through-part", "1")
        client = make_client()
        page = client.get("/")
        assert 'href="/new?from=serial&amp;part=2"' in page.text
        assert "/new?resume=serial" not in page.text
        form = client.get("/new?from=serial&part=2").text
        assert re.search(r'name="through_part"[^>]*value="2"', form)


class TestWithoutMnpStory:
    """NFR20: the Library renders with mnp-story uninstalled, and says the
    checkpoint could not be read rather than guess from the files."""

    def test_the_library_says_it_could_not_read_the_checkpoints(
        self, make_client, stories, tmp_path, monkeypatch, names
    ):
        finished(monkeypatch, stories / "tale", names)
        assert outline(monkeypatch, parts_provider(), stories / "plan", names).exit_code == 0
        client = make_client(MissingCLI())
        page = client.get("/")
        assert page.status_code == 200
        text = words(page)
        assert "Its checkpoint could not be read — mnp-story is not installed" in text
        assert "/new?resume=" not in page.text
        assert 'href="/new?from=plan"' not in page.text, "no continuation from a guess"
        story = words(client.get("/story/plan"))
        assert "its checkpoint could not be read" in story

    def test_nothing_is_started_and_nothing_guessed(self, stories, tmp_path):
        single(stories)
        work = stories / "solo" / ".work"
        work.mkdir(exist_ok=True)
        (work / "story_state.json").write_text("{}", encoding="utf-8")
        story = labelled(
            Library(stories).story(stories / "solo"),
            CheckpointView(unavailable="mnp-story is not installed beside this server"),
        )
        assert story.continuation is None and not story.unfinished_run
        assert story.checkpoint_unread.startswith("mnp-story is not installed")


class TestTheLibraryStaysQuick:
    def test_each_checkpoint_is_asked_once_and_then_cached(
        self, make_client, stories, monkeypatch, names, story_schema
    ):
        finished(monkeypatch, stories / "tale", names)
        cli = InProcessCLI(story_schema)
        client = make_client(cli)
        client.get("/")
        asked = [c for c in cli.calls if "--what=checkpoint" in c]
        assert len(asked) == 1
        client.get("/")
        client.get("/story/tale")
        assert len([c for c in cli.calls if "--what=checkpoint" in c]) == 1

    def test_a_story_with_no_checkpoint_asks_nothing(self, make_client, stories, story_schema):
        single(stories)
        cli = InProcessCLI(story_schema)
        make_client(cli).get("/")
        assert [c for c in cli.calls if "--what=checkpoint" in c] == []


class TestKinds:
    def test_an_outlines_checkpoint_keeps_it_an_outline_and_a_runs_makes_it_one(self, stories):
        from tests.test_web_library_truth import outline_files

        path = stories / "tide"
        outline_files(path, "The Outline Reviewed Last Week")
        (path / ".work").mkdir()
        (path / ".work" / "story_state.json").write_text("{}", encoding="utf-8")
        info = Library(stories).story(path)
        assert info.kind == OUTLINE_ONLY
        outline_view = CheckpointView(
            data={
                "exists": True,
                "readable": True,
                "kind": "outline",
                "continuation": "prose",
                "holds": {"blueprint": True, "title": "The Outline Reviewed Last Week"},
                "folder": {"outline_files": {"story_bible.json": "matches"}},
            }
        )
        assert labelled(info, outline_view).kind == OUTLINE_ONLY
        assert labelled(info, outline_view).continuation == "prose"
        fresh = CheckpointView(
            data={
                "exists": True,
                "readable": True,
                "kind": "prose",
                "continuation": "resume",
                "holds": {"blueprint": True, "title": "A Blueprint Of Its Own"},
                "folder": {"outline_files": {"story_bible.json": "differs"}},
                "spend": {"spent_usd": 1.25, "calls": 9},
            }
        )
        run = labelled(info, fresh)
        assert run.kind == IN_PROGRESS and run.title == "A Blueprint Of Its Own"
        assert run.earlier_outline_title == "The Outline Reviewed Last Week"
        assert run.sidecars_are_earlier and run.continuation == "resume"
        assert run.spend is not None and run.spend.total_usd == 1.25
        assert info.kind == OUTLINE_ONLY, "a copy: the Library's summary is unchanged"


def _job(tmp_path: Path, *, started_at: str, resume: bool = False) -> Job:
    run_dir = tmp_path / "runs" / "r_1"
    run_dir.mkdir(parents=True, exist_ok=True)
    options = {"output": str(tmp_path / "x"), **({"resume": True} if resume else {})}
    (run_dir / "argv.json").write_text(
        json.dumps({"request": {"options": options}}), encoding="utf-8"
    )
    return Job(
        run_id="r_1",
        command="generate",
        argv=["mnp-story", "generate"],
        cwd=str(tmp_path),
        bundle=str(tmp_path / "x"),
        status="stopped",
        run_dir=str(run_dir),
        argv_path=str(run_dir / "argv.json"),
        events_path=str(run_dir / "events.jsonl"),
        stdout_path=str(run_dir / "stdout.log"),
        created_at=started_at,
        started_at=started_at,
    )


def _saved(when: str) -> CheckpointView:
    return CheckpointView(data={"exists": True, "readable": True, "updated_at": when})


class TestWhoseCheckpointARunLeft:
    """`launch.has_checkpoint`, by when the checkpoint says it was saved."""

    def test_one_saved_after_the_run_started_is_its_own(self, tmp_path):
        job = _job(tmp_path, started_at="2026-09-28T10:00:00Z")
        assert has_checkpoint(job, _saved("2026-09-28T10:07:00+00:00"))

    def test_one_saved_before_a_new_run_started_is_not(self, tmp_path):
        job = _job(tmp_path, started_at="2026-09-28T10:00:00Z")
        assert not has_checkpoint(job, _saved("2026-09-28T09:00:00+00:00"))

    def test_a_resume_continues_the_one_it_was_given(self, tmp_path):
        job = _job(tmp_path, started_at="2026-09-28T10:00:00Z", resume=True)
        assert has_checkpoint(job, _saved("2026-09-28T09:00:00+00:00"))

    def test_none_is_none(self, tmp_path):
        job = _job(tmp_path, started_at="2026-09-28T10:00:00Z")
        assert not has_checkpoint(job, CheckpointView(data={"exists": False}))

    def test_unasked_a_checkpoint_there_is_offered_as_a_resume_never_a_restart(self, tmp_path):
        job = _job(tmp_path, started_at="2026-09-28T10:00:00Z")
        assert not has_checkpoint(job, CheckpointView(unavailable="not installed"))
        (tmp_path / "x" / ".work").mkdir(parents=True)
        (tmp_path / "x" / ".work" / "story_state.json").write_text("{}", encoding="utf-8")
        assert has_checkpoint(job, CheckpointView(unavailable="not installed"))


class TestASecondOutlineStoppedBeforeItsFiles:
    """`outline` saves its checkpoint (blueprint B) as soon as the blueprint
    exists, and writes its files only when it finishes. A second outline
    into a folder, stopped during its arc-outline pass — the web's Stop on
    Windows kills it before any handler runs — leaves the first outline's
    files (A) beside B's checkpoint. The screens showed A and offered Buy
    the prose as keeping "the blueprint" — and the prose would be B's."""

    OTHER = "A Different Blueprint Entirely, Never Read Here"

    def _outline(self, monkeypatch, stories, names, *, bible_written: bool) -> Path:
        from mnp_story.state import StoryState

        out = stories / "plan"
        assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0
        path = out / ".work" / "story_state.json"
        state = StoryState.model_validate_json(path.read_text(encoding="utf-8"))
        state.bible = state.bible.model_copy(update={"title": self.OTHER})
        state.outline = None
        state.save(path)
        if bible_written:
            # The outline's own handler ran (the ceiling, a provider error, a
            # POSIX stop): B's blueprint is written, A's arc outline stays.
            (out / "story_bible.json").write_text(
                state.bible.model_dump_json(indent=2), encoding="utf-8"
            )
        return out

    def test_the_run_in_progress_is_named_by_the_blueprint_it_holds(
        self, make_client, stories, monkeypatch, names
    ):
        out = self._outline(monkeypatch, stories, names, bible_written=False)
        client = make_client()
        info = labelled(
            client.app.state.library.story(out),
            for_folder(client.app.state, out),
        )
        assert info.kind == IN_PROGRESS
        assert info.title == self.OTHER
        assert info.earlier_outline_title and info.earlier_outline_title != self.OTHER
        row = words(client.get("/"))
        assert self.OTHER in row
        assert "the blueprint it holds, not the one in this folder, is kept" in row
        assert "the checkpoint here is another outline run's" in row
        story = words(client.get("/story/plan"))
        assert "you read here" not in story and "reviewed here" not in story
        assert "continuing it writes the story from that blueprint, not the one shown" in story
        new = words(client.get("/new?from=plan"))
        assert f"the blueprint its checkpoint holds, “{self.OTHER}”, is kept" in new
        assert "not the one shown in the folder" in new

    def test_with_its_blueprint_written_the_old_arc_outline_is_named_as_old(
        self, make_client, stories, monkeypatch, names
    ):
        out = self._outline(monkeypatch, stories, names, bible_written=True)
        client = make_client()
        info = labelled(
            client.app.state.library.story(out),
            for_folder(client.app.state, out),
        )
        assert info.kind == OUTLINE_ONLY and info.earlier_arc_outline
        story = words(client.get("/story/plan"))
        assert "and the chapter count and spend it came with, are an earlier" in story
        assert "a new arc outline is written first — not the one shown here" in story
        row = words(client.get("/"))
        assert "the one in this folder is an earlier outline run's" in row

    def test_an_outline_whose_files_are_its_own_is_unchanged(
        self, make_client, stories, monkeypatch, names
    ):
        out = stories / "plan"
        assert outline(monkeypatch, parts_provider(), out, names).exit_code == 0
        client = make_client()
        row = words(client.get("/"))
        assert "the ones reviewed here, are kept" in row
        story = words(client.get("/story/plan"))
        assert "the blueprint and arc outline you read here are the ones" in story
        assert "earlier" not in story.split("Buy the prose", 1)[1][:300]
