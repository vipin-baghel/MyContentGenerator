"""Which backend a run bills, asked of mnp-story and chosen on purpose. PRD 12.3, 12.6.

The web used to decide a backend was usable from `ANTHROPIC_API_KEY` in its
own environment and `shutil.which("claude")` — a calculation the boundary
forbids, and a wrong one: credentials given as `ANTHROPIC_AUTH_TOKEN` or an
`ant auth login` profile read as missing, and a key with no SDK installed
read as ready. Now `mnp-story providers --json` answers, by building each
backend exactly as a run does, and says what each bills; the New story form
offers the backend as a visible single choice, each option described with
mnp-story's answer, and every review names the one account the run bills.

Also here: the Runs screen says when its list is cut, and a part's gate
report says "this part" where the repetition share was not judged — the
repetition limits apply per part.
"""

from __future__ import annotations

import html
import json
import os
import re
import sys
import types
from pathlib import Path
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient
from tests.test_web_edit import solo
from tests.test_web_jobs import make_job
from tests.test_web_new import browser_post, dry_runs
from tests.test_web_rework import checkpointed, review_of
from tests.test_web_runs import BASE, POLL, _reap
from typer.testing import CliRunner

from mnp_story.cli import COMMAND_COST, app
from mnp_web import backends, jobs, reports
from mnp_web.app import create_app
from mnp_web.commands import Roots, build_free
from mnp_web.jobs import JobIndex
from mnp_web.programs import DISABLED, MISSING, OK, UNKNOWN, provider_status
from mnp_web.settings import load_settings
from mnp_web.storycli import CLIResult, StoryCLI

runner = CliRunner()
SECRET = "sk-ant-test-NEVER-PRINTED-0001"
PROFILE_PATH = "C:/Users/someone/.config/anthropic/private-profile.json"


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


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


# -- the CLI's answer -----------------------------------------------------------------


def fake_sdk(*, raises: str | None = None) -> types.ModuleType:
    """An `anthropic` module shaped like the SDK: its client resolves the
    credentials from the environment as the real one does, and sends nothing."""
    sdk = types.ModuleType("anthropic")
    sdk.__version__ = "1.3.0"

    class AnthropicError(Exception):
        pass

    class Anthropic:
        def __init__(self, **kwargs) -> None:
            if raises:
                raise AnthropicError(raises)
            self.api_key = os.environ.get("ANTHROPIC_API_KEY")
            self.auth_token = os.environ.get("ANTHROPIC_AUTH_TOKEN")
            self.credentials = None

    sdk.AnthropicError = AnthropicError
    sdk.Anthropic = Anthropic
    return sdk


def providers(monkeypatch, *, claude: str | None = "/usr/bin/claude", sdk=None) -> dict:
    """`mnp-story providers --json`, with the claude binary and the SDK given."""
    monkeypatch.setattr(
        "mnp_story.providers.llm.claude_cli.shutil.which",
        lambda name: claude,
    )
    monkeypatch.setitem(sys.modules, "anthropic", sdk)
    result = runner.invoke(app, ["providers", "--json"])
    assert result.exit_code == 0, result.output
    assert SECRET not in result.stdout and PROFILE_PATH not in result.stdout
    return {e["name"]: e for e in json.loads(result.stdout)["providers"]}


class TestTheCLISays:
    def test_it_is_a_free_command_the_schema_publishes(self, story_schema, tmp_path):
        assert COMMAND_COST["providers"] == "free"
        spec = next(c for c in story_schema["commands"] if c["name"] == "providers")
        assert spec["cost"] == "free"
        built = build_free(
            story_schema,
            "providers",
            {},
            roots=Roots(tmp_path, tmp_path / "ws"),
            managed={"as_json": True},
        )
        assert built.args == ["providers", "--json"]

    def test_the_payload_is_the_whole_of_stdout(self, monkeypatch):
        found = providers(monkeypatch, sdk=fake_sdk())
        assert next(iter(found)) == "claude_cli", "the default first"
        assert set(found) == {"claude_cli", "antigravity_cli", "anthropic", "codex_cli"}
        assert found["codex_cli"]["billing"] == "login"
        assert found["claude_cli"]["billing"] == "login"
        assert found["antigravity_cli"]["billing"] == "login"
        assert found["anthropic"]["billing"] == "per_token"
        claude = found["claude_cli"]
        assert claude["default"] is True and claude["enabled"] is True
        assert claude["ready"] is True
        assert "Claude Code login" in claude["bills"]
        assert "per token" in found["anthropic"]["bills"]

    def test_claude_cli_is_the_binary_the_provider_resolves(self, monkeypatch):
        found = providers(monkeypatch, claude=None, sdk=fake_sdk())
        assert found["claude_cli"]["ready"] is False
        assert "claude CLI was not found" in found["claude_cli"]["detail"]

    def test_an_auth_token_is_credentials_though_no_key_is_set(self, monkeypatch):
        """The web read this as missing: it looked only for ANTHROPIC_API_KEY."""
        monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", SECRET)
        anthropic = providers(monkeypatch, sdk=fake_sdk())["anthropic"]
        assert anthropic["ready"] is True
        assert "credentials were found" in anthropic["detail"]

    def test_a_key_without_the_sdk_is_not_ready(self, monkeypatch):
        """The web read this as ready: the key was set."""
        monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
        anthropic = providers(monkeypatch, sdk=None)["anthropic"]
        assert anthropic["ready"] is False
        assert "SDK is not installed" in anthropic["detail"]

    def test_no_credentials_is_said_so(self, monkeypatch):
        anthropic = providers(monkeypatch, sdk=fake_sdk())["anthropic"]
        assert anthropic["ready"] is False
        assert "no Claude API credentials were found" in anthropic["detail"]

    def test_a_profile_that_will_not_load_never_names_its_file(self, monkeypatch):
        sdk = fake_sdk(raises=f"could not read {PROFILE_PATH}")
        anthropic = providers(monkeypatch, sdk=sdk)["anthropic"]
        assert anthropic["ready"] is False
        assert "would not load" in anthropic["detail"]

    def test_a_disabled_backend_is_reported_disabled(self, monkeypatch, refused_backend):
        anthropic = providers(monkeypatch, sdk=fake_sdk())["anthropic"]
        assert anthropic["enabled"] is False and anthropic["ready"] is False
        assert refused_backend in anthropic["detail"]

    def test_the_human_rendering_says_the_same(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
        monkeypatch.setitem(sys.modules, "anthropic", None)
        result = runner.invoke(app, ["providers"])
        assert result.exit_code == 0
        text = " ".join(result.output.split())
        assert "claude_cli" in text and "anthropic" in text and "not ready" in text
        assert SECRET not in result.output

    def test_a_bad_flag_is_refused_in_json(self):
        result = runner.invoke(app, ["providers", "--json", "--nonsense"])
        assert result.exit_code == 2
        assert "error" in json.loads(result.stdout)


# -- the web reads it -----------------------------------------------------------------


READY = {"label": "Anthropic API", "bills": "per token", "ready": True, "detail": "found"}


class TestTheWebAsks:
    def test_a_key_in_this_servers_environment_decides_nothing(self, monkeypatch):
        monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
        by_name = {
            p.name: p for p in provider_status(None, {"anthropic": {**READY, "ready": False}})
        }
        assert by_name["anthropic"].state == MISSING
        monkeypatch.delenv("ANTHROPIC_API_KEY")
        by_name = {p.name: p for p in provider_status(None, {"anthropic": READY})}
        assert by_name["anthropic"].state == OK and by_name["anthropic"].bills == "per token"

    def test_with_no_answer_nothing_is_claimed(self):
        by_name = {p.name: p for p in provider_status(None, None, unavailable="why")}
        assert {p.state for p in by_name.values()} == {UNKNOWN}
        assert by_name["claude_cli"].detail == "why"

    def test_the_schema_still_disables(self, refusing_schema):
        by_name = {p.name: p for p in provider_status(refusing_schema, {"anthropic": READY})}
        assert by_name["anthropic"].state == DISABLED and not by_name["anthropic"].offered

    def test_not_installed(self, tmp_path):
        cli = StoryCLI([str(tmp_path / "no-such-mnp-story.exe")])
        answer, why = backends.ask(cli, Roots(tmp_path, tmp_path / "ws"))
        assert answer is None and why == backends.NOT_INSTALLED

    def test_an_older_mnp_story_without_the_command(self, story_schema, tmp_path):
        schema = json.loads(json.dumps(story_schema))
        schema["commands"] = [c for c in schema["commands"] if c["name"] != "providers"]

        class Older(StoryCLI):
            installed = True

            def schema(self):
                return schema

            def run(self, args, *, timeout_s=None):
                raise AssertionError("nothing is run that the schema does not offer")

        answer, why = backends.ask(Older(["mnp-story"]), Roots(tmp_path, tmp_path / "ws"))
        assert answer is None and "upgrade it" in why

    def test_asked_again_after_a_short_while(self, monkeypatch):
        class Counting(StoryCLI):
            calls = 0

            def run(self, args, *, timeout_s=None):
                Counting.calls += 1
                return CLIResult({"providers": []}, 0)

        cli = Counting(["mnp-story"])
        clock = [1000.0]
        monkeypatch.setattr("mnp_web.storycli.time.monotonic", lambda: clock[0])
        cli.recent(["providers", "--json"], max_age_s=15)
        cli.recent(["providers", "--json"], max_age_s=15)
        assert Counting.calls == 1
        clock[0] += 16
        cli.recent(["providers", "--json"], max_age_s=15)
        assert Counting.calls == 2

    def test_settings_shows_the_cli_s_answer(self, client, monkeypatch):
        monkeypatch.setenv(
            "MNP_STUB_PROVIDERS",
            json.dumps({"anthropic": {"ready": True, "detail": "credentials were found"}}),
        )
        page = client.get("/settings")
        entry = re.search(r"<code>anthropic</code></dt>\s*<dd>(.*?)</dd>", page.text, re.S)
        assert 'class="ok"' in entry.group(1) and "credentials were found" in entry.group(1)
        assert "Bills per token" in words(page)

    def test_settings_without_mnp_story_says_why(self, stories, workspace, tmp_path):
        app_ = create_app(
            load_settings(stories_root=stories, workspace=workspace),
            program=[str(tmp_path / "no-such-mnp-story.exe")],
        )
        with TestClient(app_, base_url=BASE) as c:
            page = c.get("/settings")
        assert page.status_code == 200
        assert "nobody can say whether it can use this backend" in words(page)


# -- the choice on the form, and on every review ----------------------------------------


def backend_fieldset(page: str) -> str:
    return re.search(r'<fieldset class="backend".*?</fieldset>', page, re.S).group(0)


class TestTheBackendIsChosen:
    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_a_visible_single_choice_above_the_rest(self, client, command):
        page = client.get(f"/new?command={command}").text
        field = backend_fieldset(page)
        assert page.index('<fieldset class="backend"') < page.index('<details class="advanced"')
        radios = re.findall(r'<input type="radio"[^>]*name="provider"[^>]*>', field)
        assert len(radios) == 4
        assert any('value="codex_cli"' in radio for radio in radios)
        other = re.search(r'<details class="other-backends".*?</details>', field, re.S).group(0)
        assert re.findall(r'value="(\w+)"', other) == ["anthropic"], "per token: folded"
        [checked] = [r for r in radios if " checked" in r]
        assert 'value="claude_cli"' in checked, "the default"
        text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", field)).split())
        assert "exactly one writer" in text
        assert "Claude Code login" in text and "Anthropic API" in text
        assert "Bills your Claude Code login" in text
        assert "Bills per token" in text
        # The stub's anthropic has no credentials: marked, not hidden.
        assert "mnp-story cannot use it now : no Claude API credentials" in text
        assert '<select id="f-provider"' not in page

    def test_the_other_choice_is_sent_and_reviewed(self, client, story_schema, tmp_path):
        data = browser_post(story_schema, "generate", premise="stub:ok", output="x")
        data["provider"] = "anthropic"
        response = client.post("/new/review", data=data, follow_redirects=False)
        assert response.status_code == 303
        [argv] = dry_runs(tmp_path, "generate")
        assert "--provider=anthropic" in argv
        text = words(client.get(response.headers["location"]))
        assert "Backend anthropic — Anthropic API" in text
        assert "It bills per token, to your Anthropic API credentials" in text
        assert "mnp-story says it cannot use it now" in text

    def test_the_default_is_reviewed_with_what_it_bills(self, client, story_schema):
        data = browser_post(story_schema, "generate", premise="stub:ok", output="y")
        data["provider"] = "claude_cli"
        response = client.post("/new/review", data=data, follow_redirects=False)
        text = words(client.get(response.headers["location"]))
        assert "Backend claude_cli — Claude Code login" in text
        assert "It bills your Claude Code login" in text

    def test_a_refused_backend_is_listed_never_offered(self, stub_refuses_a_backend, client):
        field = backend_fieldset(client.get("/new?command=generate").text)
        assert re.search(r'<input type="radio" id="provider-anthropic"[^>]*disabled>', field)
        assert "is refused for this test, standing in for a backend" in field

    def test_a_regeneration_review_names_its_backend(self, client, stories):
        checkpointed(solo(stories))
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        text = words(client.get(url))
        assert "Backend claude_cli — Claude Code login" in text
        assert "It bills your Claude Code login" in text


# -- the Runs screen, and a part's repetition note ---------------------------------------


class TestTheRunsListSaysWhenItIsCut:
    def test_past_the_limit(self, stories, workspace, stub_program, monkeypatch, tmp_path):
        monkeypatch.setattr("mnp_web.routes.run_screens.RUNS_LISTED", 2)
        workspace.mkdir(parents=True, exist_ok=True)
        index = JobIndex(workspace / "jobs.db")
        for n in range(3):
            index.create(
                make_job(tmp_path, run_id=f"r_20260926_120{n}_aaaa", status=jobs.SUCCEEDED)
            )
        app_ = create_app(
            load_settings(stories_root=stories, workspace=workspace), program=stub_program
        )
        with TestClient(app_, base_url=BASE) as c:
            text = words(c.get("/runs"))
            assert "Showing the newest 2 runs" in text
            monkeypatch.setattr("mnp_web.routes.run_screens.RUNS_LISTED", 3)
            assert "Showing the newest" not in words(c.get("/runs"))


class TestRepetitionIsJudgedPerPart:
    ENTRY: ClassVar[dict] = {
        "name": "repetition",
        "passed": True,
        "severity": "soft",
        "findings": [],
        "stats": {"ratio": 0.0, "ratio_applied": False, "total_ngrams": 40},
    }

    def test_a_part_says_this_part(self):
        note = reports.translate_gate(self.ENTRY, part=True).note
        assert "this part is too short" in note and "the story" not in note

    def test_a_single_bundle_says_the_story(self):
        assert "the story is too short" in reports.translate_gate(self.ENTRY).note

    def test_the_report_carries_it(self):
        report = reports.gate_report(
            verdict="pass",
            validated_at=None,
            generated_at=None,
            quality={"gates": [self.ENTRY]},
            validation=None,
            part=True,
        )
        [gate] = [g for g in report.gates if g.name == "repetition"]
        assert "this part is too short" in gate.note
