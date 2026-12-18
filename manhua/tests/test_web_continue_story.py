"""Continuing a story from the screens: the prose of an outline, the next part.

Both are `generate --resume` into the folder, reviewed and confirmed like any
paid run (story-run-18, web-screens-docs-2). `mnp-story outline` checkpoints,
so buying its prose keeps the blueprint and arc outline that were reviewed
instead of buying new ones over them; a story bought with `--through-part`
has its next part, and the rest, offered on the Library, Story and Run
screens. The review shows the price of only what is left and says why the
CLI wants its own confirmation: each buys more than the run before it was
confirmed for.

Against the stub child, whose pre-flight reads the checkpoint as the CLI's
does; an outline is written by the real CLI where its checkpoint matters.
"""

from __future__ import annotations

import html
import json
import os
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_library_truth import through_part_one
from tests.test_web_new import all_jobs, confirm, dry_runs
from tests.test_web_runs import BASE, POLL, _reap, finished, start, stub_runs, wait_for
from tests.test_web_screens import outline_only, single

from mnp_web import jobs
from mnp_web.app import create_app
from mnp_web.launch import policy
from mnp_web.library import NEXT_PART, OUTLINE_ONLY, PROSE, Library
from mnp_web.settings import load_settings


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
def make_client(stories, workspace, stub_program):
    clients: list[TestClient] = []

    def make(**settings) -> TestClient:
        app = create_app(
            load_settings(stories_root=stories, workspace=workspace, **settings),
            program=stub_program,
            poll_s=POLL,
            stop_grace_s=0.5,
        )
        client = TestClient(app, base_url=BASE)
        client.__enter__()
        clients.append(client)
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)
    _reap(workspace, stories)


@pytest.fixture
def client(make_client) -> TestClient:
    return make_client()


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def form_values(page: str) -> dict[str, str]:
    """What the prefilled form posts back: every input, textarea and select."""
    values: dict[str, str] = {}
    for tag in re.findall(r"<input\b[^>]*>", page):
        name = re.search(r'name="([^"]+)"', tag)
        if not name or 'type="radio"' in tag:
            continue
        if 'type="checkbox"' in tag:
            if " checked" in tag:
                values[name.group(1)] = "on"
            continue
        value = re.search(r'value="([^"]*)"', tag)
        values[name.group(1)] = html.unescape(value.group(1)) if value else ""
    textareas = r'<textarea[^>]*name="([^"]+)"[^>]*>(.*?)</textarea>'
    for name, text in re.findall(textareas, page, re.S):
        values[name] = html.unescape(text)
    for name, body in re.findall(r'<select[^>]*name="([^"]+)"[^>]*>(.*?)</select>', page, re.S):
        chosen = re.search(r'<option value="([^"]*)" selected', body)
        values[name] = chosen.group(1) if chosen else ""
    return values


def review_from(client, form_url: str, **changes) -> str:
    """Open the form at `form_url`, post back what it was filled in with
    (and `changes`), and return the review page's URL."""
    page = client.get(form_url)
    assert page.status_code == 200, words(page)
    data = {**form_values(page.text), **changes, "command": "generate", "action": "review"}
    response = client.post("/new/review", data=data, follow_redirects=False)
    assert response.status_code == 303, words(response)
    return response.headers["location"]


def prefilled_ceiling(page: str) -> str:
    field = re.search(r'<input id="max-cost"[^>]*>', page).group(0)
    return re.search(r'value="([^"]*)"', field).group(1)


def saga_checkpoint(path: Path, *, agreed: dict | None, age_s: float = 3600) -> None:
    """The checkpoint a finished `--through-part 1` run leaves: older than
    story.json, which a run writes last."""
    state = path / ".work" / "story_state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "premise": "premise of the saga story",
        "bible": {"title": "t"},
        "outline": {"arcs": []},
        "plans": [{}, {}],
        "chapters": [{}, {}],
        "costs": {"total_usd": 3.25, "calls": 20},
    }
    if agreed is not None:
        record["agreed"] = agreed
    state.write_text(json.dumps(record), encoding="utf-8")
    when = time.time() - age_s
    os.utime(state, (when, when))


PART_ONE = {"scope": "prose", "through_part": 1, "audit": True, "max_cost": 20.0}


def read_by_the_cli(stories: Path, path: Path):
    """The folder as the screens label it: its checkpoint read by the CLI's
    own view (`show --what checkpoint`), as a real run left it."""
    from mnp_story.checkpoint_view import describe_checkpoint
    from mnp_web.checkpoints import CheckpointView
    from mnp_web.library import labelled

    view = CheckpointView(data=describe_checkpoint(path))
    return labelled(Library(stories).story(path), view)


def read_by(client, path: Path):
    """The folder as the screens label it, through the server's own child."""
    from mnp_web import checkpoints

    state = client.app.state
    return checkpoints.label(state, state.library.story(path))


def add_planned_part(path: Path, number: int) -> None:
    index = json.loads((path / "story.json").read_text(encoding="utf-8"))
    index["parts"].append(
        {"number": number, "status": "planned", "chapters": [f"ch_{number:02d}"], "gates": None}
    )
    (path / "story.json").write_text(json.dumps(index), encoding="utf-8")


# -- buying the prose of an outline ------------------------------------------------------


class TestBuyingTheProseIsAResume:
    """story-run-18: the outline's checkpoint is continued, so the blueprint
    and arc outline reviewed are the ones the chapters are written from."""

    def test_an_outline_with_its_checkpoint_is_continued(self, stories, monkeypatch):
        path = outline_only(stories, monkeypatch)
        info = read_by_the_cli(stories, path)
        assert info.kind == OUTLINE_ONLY
        assert info.outline_checkpoint and info.continuation == PROSE

    def test_a_run_started_there_since_is_a_run_in_progress(self, stories, monkeypatch):
        """A checkpoint that says it is a prose run's is a later run's: here
        the resume that continues the outline, whose blueprint it holds."""
        path = outline_only(stories, monkeypatch)
        state = path / ".work" / "story_state.json"
        record = json.loads(state.read_text(encoding="utf-8"))
        record["agreed"]["scope"] = "prose"
        state.write_text(json.dumps(record), encoding="utf-8")
        info = read_by_the_cli(stories, path)
        assert info.kind == "in_progress" and info.continuation == "resume"
        assert info.writes_outline_prose and not info.sidecars_are_earlier
        assert info.title == info.checkpoint.title != "draft", "the blueprint's title"

    def test_the_screens_offer_it_and_say_what_is_kept(self, client, stories, monkeypatch):
        outline_only(stories, monkeypatch)
        library = client.get("/")
        assert 'href="/new?from=draft"' in library.text
        row = words(library)
        assert "continues this outline's checkpoint" in row
        assert "does not reuse" not in row
        story = words(client.get("/story/draft"))
        assert "the blueprint and arc outline you read here are the ones the chapters" in story

    def test_the_form_is_a_resume_of_the_outline_folder(self, client, stories, monkeypatch):
        outline_only(stories, monkeypatch)
        page = client.get("/new?from=draft")
        assert 'value="generate" checked' in page.text
        assert '<input type="hidden" name="resume_of" value="draft">' in page.text
        assert re.search(r'name="output" value="draft"[^>]*readonly', page.text, re.S)
        values = form_values(page.text)
        assert values["premise"] == "premise of the draft story"
        assert values["duration"] == "3h" and values["parts"] == "1"
        text = words(page)
        assert "Buying the prose of the outline" in text
        assert "the blueprint and arc outline you reviewed are kept" in text
        assert "does not reuse" not in text and "new folder" not in text

    def test_it_is_reviewed_as_the_price_of_the_prose(
        self, client, stories, monkeypatch, workspace, tmp_path
    ):
        path = outline_only(stories, monkeypatch)
        url = review_from(client, "/new?from=draft")
        [argv] = dry_runs(tmp_path, "generate")
        assert "--resume" in argv and f"--output={path}" in argv
        assert all_jobs(workspace) == []
        page = client.get(url)
        text = words(page)
        assert "Continues the outline in draft , from its checkpoint ( --resume )" in text
        assert "Kept the blueprint, the arc outline" in text
        assert "not bought again" in text
        assert "Required : the prose, after an outline confirmed for the outline only" in text
        assert "only what is left" in text
        assert "The outline's confirmation covered only the outline" in text
        # The suggestion counts what the outline spent, which the ceiling does.
        spent = json.loads((path / ".work" / "story_state.json").read_text())["costs"]
        expected = round(float(spent["total_usd"]) + 2.5 * 1.5, 2)
        assert prefilled_ceiling(page.text) == f"{expected:.2f}"

        started = confirm(client, url, max_cost=prefilled_ceiling(page.text))
        assert started.headers["location"].startswith("/runs/")
        [job] = all_jobs(workspace)
        assert "--resume" in job.argv and "--yes" in job.argv
        assert f"--output={path}" in job.argv
        finished(client, job.run_id)
        [run] = stub_runs(tmp_path)
        assert "--resume" in run["argv"]

    def test_the_live_estimate_is_the_resume_s_own_price(
        self, client, stories, monkeypatch, tmp_path
    ):
        outline_only(stories, monkeypatch)
        values = form_values(client.get("/new?from=draft").text)
        response = client.post(
            "/new/estimate",
            data={**values, "command": "generate"},
            headers={"HX-Request": "true"},
        )
        text = words(response)
        assert "From mnp-story generate --dry-run --resume --json" in text
        assert "Only what is left" in text
        assert "chapters of prose still to write" in text
        assert "needs its own confirmation on the review" in text
        assert not [e for e in stub_calls_of(tmp_path, "estimate")]

    def test_a_folder_that_holds_no_outline_is_not_continued(self, client, stories):
        response = client.post(
            "/new/review",
            data={
                "command": "generate",
                "action": "review",
                "premise": "p",
                "output": "draft",
                "resume_of": "draft",
            },
        )
        assert response.status_code == 422
        assert "holds no unfinished run to resume" in words(response)


def stub_calls_of(tmp_path, command: str) -> list[list[str]]:
    from tests.test_web_runs import stub_calls

    return [e["argv"] for e in stub_calls(tmp_path) if e["argv"] and e["argv"][0] == command]


class TestTheRunScreenOfAFinishedOutline:
    def test_offers_the_prose_filled_in_from_its_request(
        self, client, stories, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("MNP_STUB_WRITES", "1")
        job = start(
            client,
            command="outline",
            output="lamps",
            chapter_length="10m",
            wpm=140,
            arcs="3-4",
            timeout=120,
        )
        done = finished(client, job["run_id"])
        assert done["status"] == jobs.SUCCEEDED
        page = client.get(f"/runs/{job['run_id']}")
        assert 'href="/new?from=lamps"' in page.text and "Buy the prose" in words(page)

        form = client.get("/new?from=lamps")
        values = form_values(form.text)
        assert values["resume_of"] == "lamps" and values["output"] == "lamps"
        assert values["chapter_length"] == "10m"
        assert values["wpm"] == "140"
        assert values["arcs"] == "3-4"
        # The outline's ceiling and timeout were for the outline.
        assert values.get("max_cost", "") == ""
        assert values.get("timeout", "") == ""
        assert "filled in from the checkpoint itself" in words(form)
        assert f"Everything else is from run {job['run_id']} (outline)" in words(form)

    def test_once_the_prose_is_bought_it_is_offered_no_more(self, client, stories, monkeypatch):
        monkeypatch.setenv("MNP_STUB_WRITES", "1")
        outline = start(client, command="outline", output="lamps")
        finished(client, outline["run_id"])
        prose = start(client, output="lamps", resume=True)
        finished(client, prose["run_id"])
        page = client.get(f"/runs/{outline['run_id']}")
        assert "Buy the prose" not in words(page)


# -- buying the next part ----------------------------------------------------------------


class TestBuyingTheNextPart:
    """web-screens-docs-2: a story bought with --through-part is continued
    from the screens, as `generate --resume --through-part N`."""

    def test_the_folder_says_which_part_is_next(self, client, stories):
        path = through_part_one(stories)
        saga_checkpoint(path, agreed=PART_ONE)
        info = read_by(client, path)
        assert not info.unfinished_run
        assert info.continuation == NEXT_PART and info.next_part == 2

    def test_without_a_checkpoint_there_is_nothing_to_continue(self, stories):
        path = through_part_one(stories)
        assert Library(stories).story(path).continuation is None

    def test_the_library_and_story_screens_offer_it(self, client, stories):
        path = through_part_one(stories)
        add_planned_part(path, 3)
        saga_checkpoint(path, agreed=PART_ONE)
        library = client.get("/")
        assert 'href="/new?from=saga&amp;part=2"' in library.text
        assert 'href="/new?from=saga&amp;part=all"' in library.text
        assert "Buy part 2" in words(library) and "buy the rest" in words(library)
        story = client.get("/story/saga")
        assert 'href="/new?from=saga&amp;part=2"' in story.text
        assert "Buy part 2" in words(story)
        planned = client.get("/story/saga?part=3")
        assert 'href="/new?from=saga&amp;part=3"' in planned.text

    def test_the_form_buys_the_part_asked_for(self, client, stories):
        path = through_part_one(stories)
        add_planned_part(path, 3)
        saga_checkpoint(path, agreed=PART_ONE)
        page = client.get("/new?from=saga&part=2")
        values = form_values(page.text)
        assert values["resume_of"] == "saga" and values["through_part"] == "2"
        assert values["premise"] == "premise of the saga story"
        assert values["parts"] == "3"
        assert "Buying part 2" in words(page)
        rest = form_values(client.get("/new?from=saga&part=all").text)
        assert rest["through_part"] == ""
        every = words(client.get("/new?from=saga&part=all"))
        assert "Buying every part still to write" in every

    def test_it_is_reviewed_with_the_price_it_adds_and_confirmed(
        self, client, stories, workspace, tmp_path
    ):
        path = through_part_one(stories)
        saga_checkpoint(path, agreed=PART_ONE)
        url = review_from(client, "/new?from=saga&part=2")
        [argv] = dry_runs(tmp_path, "generate")
        assert "--resume" in argv and "--through-part=2" in argv
        assert f"--output={path}" in argv
        text = words(client.get(url))
        assert "This buys part 2 of the story in saga" in text
        assert "Continues the story in parts in saga" in text
        assert "Required : prose past part 1, the last part its run agreed to" in text
        assert "Spent so far $3.25 over 20 calls, 2 chapters written" in text
        assert "the story comes to up to $5.75" in text
        page = client.get(url)
        # The run's own ceiling, which it keeps when none is named, and which
        # the spend so far and the part it adds stay under.
        assert prefilled_ceiling(page.text) == "20.00"
        assert "The run before it was given a ceiling of $20.00" in words(page)
        started = confirm(client, url, max_cost="20.00")
        assert started.headers["location"].startswith("/runs/")
        [job] = all_jobs(workspace)
        assert "--yes" in job.argv and "--through-part=2" in job.argv
        assert finished(client, job.run_id)["status"] == jobs.SUCCEEDED

    def test_a_ceiling_agreed_for_part_one_is_not_prefilled(self, client, stories):
        """No ceiling named: the CLI would run it under part one's, which the
        spend so far and the part it adds overrun."""
        path = through_part_one(stories)
        saga_checkpoint(path, agreed={**PART_ONE, "max_cost": 4.0})
        url = review_from(client, "/new?from=saga&part=2")
        page = client.get(url)
        assert prefilled_ceiling(page.text) == "7.00"
        text = words(page)
        assert "The run's own ceiling, $4.00, was set for what it first bought" in text
        assert "The run before it was given a ceiling of $4.00" in text


class TestTheCLIsOwnConfirmation:
    """A resume beyond what its run agreed is refused unattended without
    --yes, so it always needs this server's confirmation, however cheap."""

    def test_is_required_under_the_threshold(self, make_client, stories):
        client = make_client(confirm_above_usd=100.0)
        path = through_part_one(stories)
        saga_checkpoint(path, agreed=PART_ONE)
        body = {
            "command": "generate",
            "options": {
                "premise": "premise of the saga story",
                "output": "saga",
                "resume": True,
                "through_part": 2,
                "max_cost": 10,
            },
            "confirm": False,
        }
        refused = client.post("/api/runs", json=body)
        assert refused.status_code == 428
        detail = refused.json()["detail"]
        assert "this resume buys more than its run was confirmed for" in detail
        assert "prose past part 1" in detail

    def test_a_resume_within_it_needs_none_under_the_threshold(self, make_client, stories):
        client = make_client(confirm_above_usd=100.0)
        path = through_part_one(stories)
        saga_checkpoint(path, agreed={**PART_ONE, "through_part": 2})
        body = {
            "command": "generate",
            "options": {
                "premise": "premise of the saga story",
                "output": "saga",
                "resume": True,
                "through_part": 2,
                "max_cost": 10,
            },
            "confirm": False,
        }
        response = client.post("/api/runs", json=body)
        assert response.status_code == 202, response.text
        done = finished(client, response.json()["run_id"])
        assert done["status"] == jobs.SUCCEEDED
        assert "--yes" not in done["argv"]

    def test_the_policy_says_so(self):
        settings = load_settings(confirm_above_usd=100.0)
        payload = {
            "resume": True,
            "checkpoint": {"spent_usd": 3.25},
            "estimate": {"high": {"usd": 2.5}, "confirmation_uses": "high"},
            "confirmation": {"required": True, "usd": 2.5, "reason": "prose past part 1"},
        }
        web = policy(settings, payload)
        assert web["confirmation_required"] is True
        assert web["beyond_agreement"] == "prose past part 1"
        assert web["suggested_max_cost"] == 7.0
        within = policy(settings, {**payload, "confirmation": {"required": False}})
        assert within["confirmation_required"] is False
        # A new run's `required` is the CLI's own prompt, not an agreement.
        fresh = policy(settings, {**payload, "resume": False, "checkpoint": None})
        assert fresh["beyond_agreement"] is None and fresh["suggested_max_cost"] == 3.75


class TestTheRunScreenOfAPartAtATime:
    def test_a_finished_run_with_parts_planned_offers_the_next(
        self, client, stories, monkeypatch
    ):
        from tests.test_web_runs import run_body

        path = through_part_one(stories)
        monkeypatch.setenv("MNP_STUB_PENDING_PARTS", "2")
        # --force over a story deletes its files, so the API wants the
        # effects confirmed too (money-4): echoed from the 428.
        body = run_body(premise="premise of the saga story", output="saga", force=True)
        asked = client.post("/api/runs", json=body)
        assert asked.status_code == 428 and asked.json()["error"] == "EffectsUnconfirmed"
        body["confirm_effects"] = asked.json()["effects_digest"]
        started = client.post("/api/runs", json=body)
        assert started.status_code == 202, started.text
        job = started.json()
        done = finished(client, job["run_id"])
        assert done["status"] == jobs.SUCCEEDED
        saga_checkpoint(path, agreed=PART_ONE)
        page = client.get(f"/runs/{job['run_id']}")
        assert 'href="/new?from=saga&amp;part=2"' in page.text
        assert "Buy part 2" in words(page)
        values = form_values(client.get("/new?from=saga&part=2").text)
        # This run's settings, but not --force, nor its ceiling.
        assert "force" not in values
        assert values["through_part"] == "2"
        assert values.get("max_cost", "") == ""


# -- what a new run into such a folder is told --------------------------------------------


class TestANewRunOverAContinuableFolder:
    def test_the_collision_refusal_offers_the_continuation(self, client, stories):
        """The CLI says "Use --resume", which the form cannot send: the page
        offers the continuation that can, instead of a dead end."""
        path = through_part_one(stories)
        saga_checkpoint(path, agreed=PART_ONE)
        response = client.post(
            "/new/review",
            data={
                "command": "generate",
                "action": "review",
                "premise": "premise of the saga story",
                "output": "saga",
            },
        )
        assert response.status_code == 422
        text = words(response)
        assert "already holds a finished bundle" in text
        assert "saga can be continued instead, with --resume : buy part 2 of the story" in text
        assert 'href="/new?from=saga"' in response.text

    def test_over_a_story_with_a_part_to_buy(self, client, stories, tmp_path):
        path = through_part_one(stories)
        saga_checkpoint(path, agreed=PART_ONE)
        response = client.post(
            "/new/review",
            data={
                "command": "generate",
                "action": "review",
                "premise": "premise of the saga story",
                "output": "saga",
                "force": "on",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303, words(response)
        page = client.get(response.headers["location"])
        text = words(page)
        assert "the checkpoint of a story in parts with part 2 still to buy" in text
        assert 'href="/new?from=saga"' in page.text
        assert "unfinished run" not in text
        # --force deletes what the new story does not write over, once that
        # story is written (money-2).
        assert "Deleted when the new story is written" in text
        assert "saga/part_01/script.json" in text

    def test_over_a_finished_story_offers_nothing_to_continue(self, client, stories):
        path = single(stories)
        saga_checkpoint(path, agreed=None)
        response = client.post(
            "/new/review",
            data={
                "command": "generate",
                "action": "review",
                "premise": "premise of the solo story",
                "output": "solo",
                "force": "on",
            },
            follow_redirects=False,
        )
        page = client.get(response.headers["location"])
        text = words(page)
        assert "the one the story here was written from" in text
        assert "review a resume" not in text and "/new?resume=solo" not in page.text

    def test_over_an_outline_offers_its_prose(self, client, stories, monkeypatch):
        outline_only(stories, monkeypatch)
        response = client.post(
            "/new/review",
            data={
                "command": "generate",
                "action": "review",
                "premise": "premise of the draft story",
                "output": "draft",
            },
            follow_redirects=False,
        )
        page = client.get(response.headers["location"])
        text = words(page)
        assert "This folder holds an outline's checkpoint" in text
        assert 'href="/new?from=draft"' in page.text


# -- refusals, in words ----------------------------------------------------------------------


class TestRefusalsAreSentences:
    def test_a_preset_the_cli_refuses_is_named_not_its_pinned_path(
        self, client, stories, workspace
    ):
        (workspace / "presets").mkdir(parents=True)
        (workspace / "presets" / "shaky.yaml").write_text("# badvalues\nstory: {}\n")
        response = client.post(
            "/new/review",
            data={
                "command": "generate",
                "action": "review",
                "premise": "p",
                "output": "x",
                "config": "shaky",
            },
        )
        assert response.status_code == 422
        text = words(response)
        assert (
            "mnp-story refused: the preset “shaky”, story.parts: Input should be a valid "
            "integer (got '3')" in text
        )
        assert "the preset “shaky”, llm.max_cost: Input should be a valid number" in text
        assert "pins" not in text and str(workspace) not in text

    def test_a_resume_the_checkpoint_refuses_says_what_to_change(self, client, stories):
        path = through_part_one(stories)
        saga_checkpoint(path, agreed=PART_ONE)
        values = form_values(client.get("/new?from=saga&part=2").text)
        values.update(premise="a different premise", command="generate", action="review")
        response = client.post("/new/review", data=values)
        assert response.status_code == 422
        text = words(response)
        assert "belongs to a different run" in text
        assert "give the premise, running time, parts, chapter length" in text
        assert "Nothing was spent" in text


def test_nothing_is_started_by_opening_any_of_it(client, stories, monkeypatch, workspace):
    outline_only(stories, monkeypatch)
    path = through_part_one(stories)
    saga_checkpoint(path, agreed=PART_ONE)
    for url in ("/", "/story/draft", "/story/saga", "/new?from=draft", "/new?from=saga&part=2"):
        assert client.get(url).status_code == 200, url
    wait_for(lambda: True)
    assert all_jobs(workspace) == []
