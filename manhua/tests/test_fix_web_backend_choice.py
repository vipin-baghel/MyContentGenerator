"""The backend a run bills is the one the form shows, wherever a run starts. PRD 12.3, 12.6.

Each run bills exactly one account, chosen explicitly. Three ways that went
wrong, and the two smaller records that rode along:

* Regenerate and re-audit never offered or sent `--provider`, so a story
  written on the `anthropic` backend was regenerated on `claude_cli` — the
  CLI's default by omission. Both forms now carry the same radio buttons as
  the New story form, default to the backend of the run that wrote the
  story where this server started it, and always send the one checked.
* The New story radio was pre-checked with the CLI default and always
  posted, so a preset whose `llm.provider` is `anthropic` was silently
  overridden. An untouched radio now follows the backend the preset
  resolves to, as mnp-story reads it (`estimate --json --config`), and a
  continuation pre-selects the backend of the run it continues.
* What a backend does with Claude API credentials is mnp-story's sentence
  (`providers --json`'s `credentials`); the web's fixed one is only the
  fallback for an answer without it, and nothing is said with no answer.
* A regeneration's `run.finish` carries `not_judged` and
  `story_assumed_usd`; the Run screen shows both, and leaves out a record
  that predates them.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_edit import solo
from tests.test_web_new import browser_post, dry_runs
from tests.test_web_rework import checkpointed, confirm, review_of
from tests.test_web_runs import BASE, POLL, _reap, finished, stub_calls
from tests.test_web_screens import outline_only

from mnp_core.infra.redaction import Redactor
from mnp_web import jobs
from mnp_web.app import create_app
from mnp_web.jobs import Job, utc_now
from mnp_web.outcomes import regen_result
from mnp_web.presets import pin
from mnp_web.programs import provider_status
from mnp_web.settings import load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        kept = ("MNP_STUB_SCHEMA", "MNP_STUB_LOG")
        if name.startswith("MNP_WEB_") or (name.startswith("MNP_STUB_") and name not in kept):
            monkeypatch.delenv(name)
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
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
    app_ = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    with TestClient(app_, base_url=BASE) as c:
        yield c
    _reap(workspace, stories)


def words(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def fieldset(page: str) -> str:
    return re.search(r'<fieldset class="backend".*?</fieldset>', page, re.S).group(0)


def checked(page: str) -> str | None:
    """The backend the radio checks, or None."""
    for tag in re.findall(r'<input type="radio"[^>]*name="provider"[^>]*>', fieldset(page)):
        if " checked" in tag:
            return re.search(r'value="([^"]+)"', tag).group(1)
    return None


def hidden_auto(page: str) -> str | None:
    found = re.search(r'<input type="hidden" name="provider_auto" value="([^"]*)">', page)
    return found.group(1) if found else None


def planning_job(
    client, folder: Path, options: dict, *, command: str = "generate", run_id: str = "r_1"
) -> Job:
    """A finished run this server started on `folder`, with its request."""
    workspace = Path(client.app.state.settings.workspace)
    run_dir = workspace / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "argv.json").write_text(
        json.dumps({"request": {"command": command, "options": options}}), encoding="utf-8"
    )
    (run_dir / "events.jsonl").write_text("", encoding="utf-8")
    now = utc_now()
    job = Job(
        run_id=run_id,
        command=command,
        argv=["mnp-story", command],
        cwd=str(workspace),
        bundle=str(folder),
        status=jobs.SUCCEEDED,
        run_dir=str(run_dir),
        argv_path=str(run_dir / "argv.json"),
        events_path=str(run_dir / "events.jsonl"),
        stdout_path=str(run_dir / "stdout.log"),
        created_at=now,
        started_at=now,
        ended_at=now,
        exit_code=0,
    )
    client.app.state.supervisor.index.create(job)
    return job


def api_preset(workspace: Path, name: str = "api") -> Path:
    """A preset whose `llm.provider` is the Anthropic API."""
    folder = workspace / "presets"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.yaml"
    path.write_text("llm:\n  provider: anthropic\n", encoding="utf-8")
    return path


# -- 1. regenerate and re-audit choose a backend -----------------------------------------


class TestRegenerateChoosesItsBackend:
    def test_the_form_offers_the_radio_with_the_default(self, client, stories):
        checkpointed(solo(stories))
        page = client.get("/story/solo/regenerate?chapter=ch_02").text
        assert checked(page) == "claude_cli"
        text = words(fieldset(page))
        assert "exactly one writer" in text
        assert "Bills per token" in text and "Bills your Claude Code login" in text
        assert "did not start the run that wrote this story" in text

    def test_the_story_s_own_backend_is_the_default_and_is_sent(
        self, client, stories, tmp_path
    ):
        path = checkpointed(solo(stories))
        planning_job(client, path, {"output": str(path), "provider": "anthropic"})
        page = client.get("/story/solo/regenerate?chapter=ch_02").text
        assert checked(page) == "anthropic"
        assert "run r_1 (generate), which wrote this story, used" in words(fieldset(page))
        # A browser posts the checked radio.
        url = review_of(
            client, "/story/solo/regenerate", {"chapter": "ch_02", "provider": "anthropic"}
        )
        [argv] = dry_runs(tmp_path, "regen-chapter")
        assert "--provider=anthropic" in argv
        review = words(client.get(url).text)
        assert "Backend anthropic — Anthropic API" in review
        assert "It bills per token" in review

    def test_a_form_that_posts_none_still_sends_the_story_s(self, client, stories, tmp_path):
        path = checkpointed(solo(stories))
        planning_job(client, path, {"output": str(path), "provider": "anthropic"})
        review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        [argv] = dry_runs(tmp_path, "regen-chapter")
        assert "--provider=anthropic" in argv

    def test_the_operator_s_choice_wins(self, client, stories, tmp_path):
        path = checkpointed(solo(stories))
        planning_job(client, path, {"output": str(path), "provider": "anthropic"})
        url = review_of(
            client, "/story/solo/regenerate", {"chapter": "ch_02", "provider": "claude_cli"}
        )
        [argv] = dry_runs(tmp_path, "regen-chapter")
        assert "--provider=claude_cli" in argv
        assert "Backend claude_cli — Claude Code login" in words(client.get(url).text)

    def test_with_no_run_recorded_the_default_is_sent_explicitly(
        self, client, stories, tmp_path
    ):
        checkpointed(solo(stories))
        review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        [argv] = dry_runs(tmp_path, "regen-chapter")
        assert "--provider=claude_cli" in argv

    def test_a_backend_not_offered_is_refused_before_any_preflight(
        self, client, stories, tmp_path
    ):
        checkpointed(solo(stories))
        response = client.post(
            "/story/solo/regenerate", data={"chapter": "ch_02", "provider": "elsewhere"}
        )
        assert response.status_code == 422
        assert "is not one mnp-story offers" in words(response.text)
        assert dry_runs(tmp_path, "regen-chapter") == []
        # And the form keeps the radio, with a backend checked.
        assert checked(response.text) == "claude_cli"

    def test_the_story_s_preset_names_it_when_no_provider_was_recorded(
        self, client, stories, workspace
    ):
        path = checkpointed(solo(stories))
        pinned = pin(api_preset(workspace), workspace)
        planning_job(client, path, {"output": str(path), "config": str(pinned)})
        page = client.get("/story/solo/regenerate?chapter=ch_02").text
        assert checked(page) == "anthropic"
        assert "(from its preset)" in words(fieldset(page))


class TestReAuditChoosesItsBackend:
    def test_the_form_offers_it_and_sends_the_story_s(self, client, stories, tmp_path):
        path = checkpointed(solo(stories))
        planning_job(client, path, {"output": str(path), "provider": "anthropic"})
        page = client.get("/story/solo/audit").text
        assert checked(page) == "anthropic"
        url = review_of(client, "/story/solo/audit", {"scope": "all", "provider": "anthropic"})
        [argv] = dry_runs(tmp_path, "audit")
        assert "--provider=anthropic" in argv
        assert "Backend anthropic — Anthropic API" in words(client.get(url).text)

    def test_another_choice_is_sent(self, client, stories, tmp_path):
        checkpointed(solo(stories))
        review_of(client, "/story/solo/audit", {"scope": "all", "provider": "anthropic"})
        [argv] = dry_runs(tmp_path, "audit")
        assert "--provider=anthropic" in argv

    def test_a_refusal_keeps_the_choice(self, client, stories):
        checkpointed(solo(stories))
        response = client.post(
            "/story/solo/audit", data={"scope": "chosen", "provider": "anthropic"}
        )
        assert response.status_code == 422
        assert checked(response.text) == "anthropic"


# -- 2. the New story radio follows the preset and the run continued ---------------------


class TestThePresetsBackend:
    def test_a_preset_named_in_the_link_preselects_its_backend(self, client, workspace):
        api_preset(workspace)
        page = client.get("/new?command=generate&config=api").text
        assert checked(page) == "anthropic"
        assert hidden_auto(page) == "anthropic"
        text = words(fieldset(page))
        assert "the backend the preset “api” sets, as mnp-story reads it" in text

    def test_without_a_preset_the_default_is_preselected(self, client):
        page = client.get("/new?command=generate").text
        assert checked(page) == "claude_cli"
        assert hidden_auto(page) == "claude_cli"

    def test_an_untouched_radio_follows_a_preset_chosen_since(
        self, client, story_schema, workspace, tmp_path
    ):
        """The page was drawn with the default; the preset was then chosen and
        the form submitted without a redraw (no JavaScript)."""
        api_preset(workspace)
        data = browser_post(
            story_schema,
            "generate",
            premise="stub:ok",
            output="x",
            config="api",
            provider="claude_cli",
            provider_auto="claude_cli",
        )
        response = client.post("/new/review", data=data, follow_redirects=False)
        assert response.status_code == 303, words(response.text)
        [argv] = dry_runs(tmp_path, "generate")
        assert "--provider=anthropic" in argv
        review = words(client.get(response.headers["location"]).text)
        assert "Backend anthropic — Anthropic API" in review

    def test_a_choice_made_over_the_preset_is_kept(
        self, client, story_schema, workspace, tmp_path
    ):
        api_preset(workspace)
        data = browser_post(
            story_schema,
            "generate",
            premise="stub:ok",
            output="x",
            config="api",
            provider="claude_cli",
            provider_auto="anthropic",
        )
        response = client.post("/new/review", data=data, follow_redirects=False)
        assert response.status_code == 303, words(response.text)
        [argv] = dry_runs(tmp_path, "generate")
        assert "--provider=claude_cli" in argv

    def test_the_outline_form_follows_it_too(self, client, story_schema, workspace, tmp_path):
        api_preset(workspace)
        data = browser_post(
            story_schema,
            "outline",
            premise="stub:ok",
            output="x",
            config="api",
            provider="claude_cli",
            provider_auto="claude_cli",
        )
        response = client.post("/new/review", data=data, follow_redirects=False)
        assert response.status_code == 303, words(response.text)
        [argv] = dry_runs(tmp_path, "outline")
        assert "--provider=anthropic" in argv

    def test_the_live_estimate_redraws_the_radio_while_it_follows(
        self, client, story_schema, workspace, tmp_path
    ):
        api_preset(workspace)
        data = browser_post(
            story_schema,
            "generate",
            config="api",
            provider="claude_cli",
            provider_auto="claude_cli",
        )
        response = client.post("/new/estimate", data=data, headers={"HX-Request": "true"})
        assert '<fieldset class="backend" id="backend"' in response.text
        assert 'hx-swap-oob="true"' in fieldset(response.text)
        assert checked(response.text) == "anthropic"
        # And the price is the preset's backend's.
        priced = [
            e["argv"]
            for e in stub_calls(tmp_path)
            if e["argv"][0] == "estimate" and "--provider=anthropic" in e["argv"]
        ]
        assert priced

    def test_a_choice_of_the_operator_s_is_not_redrawn(self, client, story_schema, workspace):
        api_preset(workspace)
        data = browser_post(
            story_schema,
            "generate",
            config="api",
            provider="claude_cli",
            provider_auto="",
        )
        response = client.post("/new/estimate", data=data, headers={"HX-Request": "true"})
        assert '<fieldset class="backend"' not in response.text

    def test_a_mode_switch_keeps_following_it(self, client, story_schema, workspace):
        api_preset(workspace)
        data = browser_post(
            story_schema, "generate", config="api", provider="claude_cli", provider_auto=""
        )
        data.update(action="switch", command="outline")
        deliberate = client.post("/new", data=data).text
        assert checked(deliberate) == "claude_cli" and hidden_auto(deliberate) == ""
        data.update(provider_auto="claude_cli")
        following = client.post("/new", data=data).text
        assert checked(following) == "anthropic" and hidden_auto(following) == "anthropic"


class TestAContinuationsBackend:
    def test_the_run_continued_named_it(self, client, stories, monkeypatch, tmp_path):
        path = outline_only(stories, monkeypatch)
        planning_job(
            client, path, {"output": str(path), "provider": "anthropic"}, command="outline"
        )
        page = client.get("/new?from=draft").text
        assert checked(page) == "anthropic"
        assert hidden_auto(page) == "", "a fact about the run, not a pre-selection to move"
        assert "the backend run r_1 (outline) used" in words(fieldset(page))

    def test_its_preset_named_it(self, client, stories, workspace, monkeypatch, tmp_path):
        """A run given a preset that sets the backend, and no --provider: the
        continuation bills what the run did, not the CLI default."""
        path = outline_only(stories, monkeypatch)
        pinned = pin(api_preset(workspace), workspace)
        planning_job(
            client, path, {"output": str(path), "config": str(pinned)}, command="outline"
        )
        page = client.get("/new?from=draft").text
        assert 'value="api" selected' in page
        assert checked(page) == "anthropic"
        # Posted back as the browser would, it is the backend reviewed.
        data = {
            k: v
            for k, v in re.findall(
                r'<input type="hidden" name="([^"]+)" value="([^"]*)">', page
            )
        }
        assert data["provider_auto"] == "anthropic"

    def test_nobody_knows_it_and_says_so(self, client, stories, monkeypatch):
        outline_only(stories, monkeypatch)
        page = client.get("/new?from=draft").text
        assert checked(page) == "claude_cli"
        assert "Neither its checkpoint nor this server's runs record which backend" in words(
            fieldset(page)
        )


# -- 3. the credentials sentence is mnp-story's ------------------------------------------


class TestCredentialsAreTheCLIs:
    def test_the_answer_s_sentence_is_shown(self, client):
        page = client.get("/new?command=generate").text
        options = re.findall(r'<div class="backend-option">(.*?)</div>', fieldset(page), re.S)
        [anthropic] = [o for o in options if 'value="anthropic"' in o]
        assert "never the Claude Code login" in words(anthropic)

    def test_nothing_without_an_answer(self):
        statuses = provider_status(None, None, unavailable="mnp-story is not installed")
        assert {s.name for s in statuses} == {
            "claude_cli",
            "codex_cli",
            "antigravity_cli",
            "anthropic",
        }
        assert all(s.credentials == "" for s in statuses)

    def test_an_answer_s_own_sentence_wins_over_the_fallback(self):
        answer = {"claude_cli": {"ready": True, "credentials": "Said by mnp-story."}}
        [claude] = [s for s in provider_status(None, answer) if s.name == "claude_cli"]
        assert claude.credentials == "Said by mnp-story."


# -- 4. a regeneration's not-judged rules and assumed spend ------------------------------


def _finish_job(tmp_path: Path, finish: dict) -> Job:
    run_dir = tmp_path / "runs" / "r_regen"
    run_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "event": "run.finish",
        "level": "INFO",
        "logger": "mnp_story.cli",
        "message": "run.finish",
        "command": "regen-chapter",
        **finish,
    }
    (run_dir / "events.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
    return Job(
        run_id="r_regen",
        command="regen-chapter",
        argv=["mnp-story", "regen-chapter"],
        cwd=str(tmp_path),
        bundle=str(tmp_path),
        status=jobs.SUCCEEDED,
        run_dir=str(run_dir),
        argv_path=str(run_dir / "argv.json"),
        events_path=str(run_dir / "events.jsonl"),
        stdout_path=str(run_dir / "stdout.log"),
        created_at=utc_now(),
        started_at=utc_now(),
        ended_at=utc_now(),
        exit_code=0,
    )


KEPT = {"outcome": "kept", "chapter_id": "ch_02", "verdict": "pass", "exit_code": 0}


class TestARegenerationsRecord:
    def test_both_are_read(self, tmp_path):
        job = _finish_job(
            tmp_path,
            {
                **KEPT,
                "not_judged": ["repetition: too few scenes to judge"],
                "story_spent_usd": 6.4,
                "story_assumed_usd": 1.25,
            },
        )
        result = regen_result(job, Redactor(()))
        assert result.not_judged == ["repetition: too few scenes to judge"]
        assert result.story_assumed_usd == 1.25

    def test_a_record_that_predates_them_leaves_them_out(self, tmp_path):
        result = regen_result(_finish_job(tmp_path, dict(KEPT)), Redactor(()))
        assert result.not_judged is None and result.story_assumed_usd is None

    def test_the_run_screen_shows_them(self, client, stories, monkeypatch):
        monkeypatch.setenv("MNP_STUB_NOT_JUDGED", json.dumps(["opening: too short to judge"]))
        monkeypatch.setenv("MNP_STUB_STORY_ASSUMED", "1.5")
        checkpointed(solo(stories))
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        response = confirm(client, url)
        run_id = response.headers["location"].rsplit("/", 1)[1]
        assert finished(client, run_id)["status"] == "succeeded"
        text = words(client.get(f"/runs/{run_id}").text)
        assert "Not judged: opening: too short to judge" in text
        assert "never moved the verdict" in text
        assert (
            "The whole story has now cost $6.40, this regeneration included, and about "
            "$1.50 more is assumed for its calls of unknown cost"
        ) in text

    def test_none_assumed_says_nothing_of_it(self, client, stories):
        checkpointed(solo(stories))
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        response = confirm(client, url)
        run_id = response.headers["location"].rsplit("/", 1)[1]
        assert finished(client, run_id)["status"] == "succeeded"
        text = words(client.get(f"/runs/{run_id}").text)
        assert "The whole story has now cost $6.40, this regeneration included." in text
        assert "assumed for its calls" not in text and "Not judged" not in text
