"""The New story form, the live estimate, the review and the confirmation. PRD 12.5, 12.6.

Against the stub child (`tests/fixtures/stub_mnp_story.py`), which serves the
real CLI's `schema --json`: the form is built from the options mnp-story
actually has, and nothing here can spend anything.

The rules these hold the screens to:

* every option of `generate` and `outline` is on the form, or in the set the
  web manages itself and says why — "the web app should support all the
  flags";
* an input left untouched is not sent, so a preset and the CLI's defaults
  apply;
* nothing starts without a review built from the CLI's own pre-flight and an
  explicit confirmation that states the number, and one confirmation starts
  at most one run, whatever the browser does.
"""

from __future__ import annotations

import contextlib
import html
import json
import os
import re
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_runs import BASE, POLL, _reap, stub_calls, stub_runs, wait_for

from mnp_web import forms, jobs
from mnp_web.app import create_app
from mnp_web.jobs import JobIndex
from mnp_web.settings import load_settings

PREMISE = "a lamplighter who can relight dead stars, one memory at a time"
#: How the pages set a range: an en dash.
EN = chr(0x2013)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_") or name in ("MNP_STUB_HIGH_USD", "MNP_STUB_UNMEASURED"):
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
    """A started client over the stub. Every child is reaped at teardown."""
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
    """The page as a reader sees it: tags dropped, entities read."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def browser_post(schema: dict, command: str, **given) -> dict:
    """What a browser posts for the form: every input, empty unless given."""
    form = forms.build_form(schema, command)
    data = {"command": command, "action": "review"}
    for f in form.fields:
        if f.widget != "checkbox":  # an unticked checkbox is not posted at all
            data[f.name] = ""
    data.update({k: str(v) for k, v in given.items()})
    return data


def review(client, schema, command="generate", **given) -> str:
    """Submit the form; return the review page's URL."""
    given.setdefault("premise", "stub:ok")
    response = client.post(
        "/new/review", data=browser_post(schema, command, **given), follow_redirects=False
    )
    assert response.status_code == 303, words(response)
    location = response.headers["location"]
    assert location.startswith("/review/")
    return location


def confirm(client, url: str, *, max_cost="3.75", tick=True):
    data = {"max_cost": max_cost}
    if tick:
        data["confirm"] = "yes"
    return client.post(url, data=data, follow_redirects=False)


def all_jobs(workspace: Path) -> list:
    db = workspace / "jobs.db"
    return JobIndex(db).list(limit=100) if db.exists() else []


def dry_runs(tmp_path, command: str) -> list[list[str]]:
    return [
        e["argv"]
        for e in stub_calls(tmp_path)
        if e["argv"] and e["argv"][0] == command and "--dry-run" in e["argv"]
    ]


def strip_dry_run(tmp_path, command: str) -> None:
    """Serve the stub's schema as an mnp-story whose `command` has no
    `--dry-run` — `outline` before it gained one: schema 2, cost "paid".
    Before the first request, since the server fetches the schema once."""
    path = tmp_path / "stub_schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    spec = next(c for c in schema["commands"] if c["name"] == command)
    spec["params"] = [p for p in spec["params"] if p["name"] != "dry_run"]
    spec["cost"] = "paid"
    path.write_text(json.dumps(schema), encoding="utf-8")


# -- the form is the schema -------------------------------------------------------------


class TestTheFormIsTheSchema:
    @pytest.mark.parametrize("command", ["generate", "outline"])
    def test_every_option_is_on_the_form_or_managed(self, client, story_schema, command):
        """A parameter the CLI has and the form lacks fails here — unless the web
        sets it itself, in `forms.MANAGED`, with the reason."""
        page = client.get(f"/new?command={command}").text
        params = forms.command_params(story_schema, command)
        assert params
        missing = [
            p["name"]
            for p in params
            if p["name"] not in forms.MANAGED and f'name="{p["name"]}"' not in page
        ]
        assert missing == []
        for name in forms.MANAGED:
            assert f'name="{name}"' not in page, f"{name} is the web's, never a field"

    def test_the_managed_set_is_real_and_explained(self, client, story_schema):
        known = {
            p["name"]
            for c in ("generate", "outline")
            for p in forms.command_params(story_schema, c)
        }
        assert set(forms.MANAGED) <= known
        text = words(client.get("/new?command=generate"))
        assert "Set by this server, never on this form" in text
        for name, why in forms.MANAGED.items():
            if name in {p["name"] for p in forms.command_params(story_schema, "generate")}:
                assert why in text

    def test_there_is_no_web_equivalent_of_yes(self, client):
        for command in ("generate", "outline"):
            page = client.get(f"/new?command={command}").text
            assert 'name="yes"' not in page
            assert not re.search(r"<(input|option|button)[^>]*--yes", page)

    def test_a_new_cli_option_reaches_the_form(self, story_schema):
        """Nothing is hand-copied: an option the CLI gains is offered."""
        schema = json.loads(json.dumps(story_schema))
        generate = next(c for c in schema["commands"] if c["name"] == "generate")
        generate["params"].append(
            {
                "name": "brand_new",
                "kind": "option",
                "flags": ["--brand-new"],
                "type": "integer",
                "default": 4,
                "help": "Something the CLI just learned.",
                "required": False,
                "multiple": False,
                "choices": None,
            }
        )
        form = forms.build_form(schema, "generate")
        [other] = [g for g in form.groups if g.key == "other"]
        [field] = other.fields
        assert (field.name, field.widget, field.placeholder) == ("brand_new", "integer", "4")

    def test_inputs_are_typed_from_the_schema(self, client):
        page = client.get("/new?command=generate").text
        assert re.search(r'name="parts"[^>]*type="number" step="1"', page, re.S)
        assert re.search(r'name="max_cost"[^>]*type="number" step="any"', page, re.S)
        assert re.search(r'type="checkbox" id="f-no_audit" name="no_audit"', page)
        gate = re.search(r'<select id="f-gate_failure".*?</select>', page, re.S).group(0)
        assert all(f'value="{v}"' in gate for v in ("regenerate", "warn", "fail"))
        assert re.search(r'<textarea id="f-premise"', page)

    def test_a_disabled_provider_is_shown_with_its_reason_not_offered(
        self, stub_refuses_a_backend, client
    ):
        page = client.get("/new?command=generate").text
        provider = re.search(r'<fieldset class="backend".*?</fieldset>', page, re.S).group(0)
        assert re.search(r'<input type="radio" id="provider-claude_cli"[^>]*checked>', provider)
        assert re.search(r'<input type="radio" id="provider-anthropic"[^>]*disabled>', provider)
        assert "is refused for this test, standing in for a backend" in words(
            client.get("/new?command=generate")
        )

    def test_both_backends_are_offered(self, client):
        """As radio buttons: one backend a run, chosen on purpose."""
        page = client.get("/new?command=generate").text
        provider = re.search(r'<fieldset class="backend".*?</fieldset>', page, re.S).group(0)
        radios = re.findall(r'<input type="radio"[^>]*name="provider"[^>]*>', provider)
        assert [re.search(r'value="([^"]+)"', r).group(1) for r in radios] == [
            "claude_cli",
            "antigravity_cli",
            "anthropic",
        ]
        assert not any("disabled" in r for r in radios)

    def test_defaults_are_placeholders_per_command(self, client):
        """`timeout` defaults to 900 for a story and 300 for an outline."""
        generate = client.get("/new?command=generate").text
        outline = client.get("/new?command=outline").text
        assert re.search(r'name="timeout"[^>]*placeholder="900"', generate, re.S)
        assert re.search(r'name="timeout"[^>]*placeholder="300"', outline, re.S)
        assert re.search(r'name="duration"[^>]*placeholder="3h"', generate, re.S)

    def test_help_from_the_schema_is_beside_each_input(self, client, story_schema):
        text = words(client.get("/new?command=generate"))
        for p in forms.command_params(story_schema, "generate"):
            if p["name"] not in forms.MANAGED and p.get("help"):
                assert " ".join(p["help"].split()) in text, p["name"]

    def test_four_inputs_up_front_and_the_rest_under_advanced(self, client):
        page = client.get("/new?command=generate").text
        advanced = page.index('<details class="advanced"')
        for name in forms.UP_FRONT:
            assert page.index(f'name="{name}"') < advanced, name
        for name in ("timeout", "effort", "chapter_workers", "config"):
            assert page.index(f'name="{name}"') > advanced, name
        assert '<details class="advanced">' in page, "collapsed by default"

    def test_outline_is_the_default_and_takes_a_preset(self, client):
        """`outline` reads --config now (story-bundle-23), so its form offers
        the preset a full story does, and says nothing of a limit."""
        page = client.get("/new").text
        assert 'value="outline" checked' in page
        assert 'name="config"' in page
        assert "reads no --config" not in words(client.get("/new"))

    def test_switching_mode_keeps_what_was_typed(self, client, story_schema):
        data = browser_post(story_schema, "outline", premise=PREMISE, duration="2h")
        data.update(command="generate", action="switch")
        page = client.post("/new", data=data)
        assert page.status_code == 200
        assert 'value="generate" checked' in page.text
        assert PREMISE in page.text
        assert re.search(r'name="duration" value="2h"', page.text)
        assert 'name="config"' in page.text

    def test_the_mode_switch_keeps_the_keyboard_focus(self, client, story_schema):
        """The switch swaps the whole form, focused radio included; htmx puts
        focus back only on an element with the same id, and without one a
        keyboard user was sent back to the top of the page."""
        data = browser_post(story_schema, "outline", premise=PREMISE)
        data.update(command="generate", action="switch")
        page = client.post("/new", data=data, headers={"HX-Request": "true"}).text
        for mode in forms.MODES:
            [radio] = re.findall(rf'<input type="radio" id="mode-{mode}"[^>]*>', page)
            assert f'value="{mode}"' in radio

    def test_a_mode_switch_starts_nothing(self, client, story_schema, tmp_path):
        client.post("/new", data={**browser_post(story_schema, "generate"), "action": "switch"})
        # Free answers only: the schema, and which backends can be used.
        assert stub_calls(tmp_path) == [] or all(
            e["argv"][0] in ("schema", "providers") for e in stub_calls(tmp_path)
        )


# -- untouched means not sent -------------------------------------------------------------


class TestUntouchedInputsAreNotSent:
    def test_the_pre_flight_is_given_only_what_was_typed(self, client, story_schema, tmp_path):
        review(client, story_schema, premise="stub:ok", output="courier")
        [argv] = dry_runs(tmp_path, "generate")
        flags = sorted(a.split("=", 1)[0] for a in argv[1:])
        assert flags == ["--dry-run", "--json", "--output", "--premise"]

    def test_a_ticked_box_is_sent_and_an_unticked_one_is_not(
        self, client, story_schema, tmp_path
    ):
        review(client, story_schema, no_audit="on", output="a")
        [argv] = dry_runs(tmp_path, "generate")
        assert "--no-audit" in argv
        assert "--force" not in argv and "--no-name-gate" not in argv

    def test_an_empty_output_gets_a_folder_from_the_premise(
        self, client, story_schema, stories, tmp_path
    ):
        (stories / "a_courier_crosses_the_city").mkdir()
        url = review(client, story_schema, premise="A courier crosses the city!")
        [argv] = dry_runs(tmp_path, "generate")
        assert f"--output={stories / 'a_courier_crosses_the_city_2'}" in argv
        assert "a_courier_crosses_the_city_2" in words(client.get(url))

    def test_yes_posted_by_hand_is_never_passed_on(self, client, story_schema, tmp_path):
        url = review(client, story_schema, output="x", yes="on", dry_run="on")
        [argv] = dry_runs(tmp_path, "generate")
        assert "--yes" not in argv
        assert client.get(url).status_code == 200
        assert all_jobs(Path(client.app.state.settings.workspace)) == []


# -- the live estimate --------------------------------------------------------------------


class TestTheLiveEstimate:
    def post(self, client, data, *, htmx=True):
        headers = {"HX-Request": "true"} if htmx else {}
        return client.post("/new/estimate", data=data, headers=headers)

    def test_a_story_is_priced_by_estimate_with_the_price_options(
        self, client, story_schema, tmp_path
    ):
        data = browser_post(
            story_schema, "generate", premise=PREMISE, duration="1h", parts="2", timeout="1200"
        )
        response = self.post(client, data)
        assert response.status_code == 200
        text = words(response)
        assert f"$1.25 {EN} $2.50" in text
        assert f"20{EN}23 calls" in text
        assert "quote the high end, $2.50" in text
        assert "Suggested ceiling: $3.75" in text
        assert "Measured on a real run" in text
        [argv] = [e["argv"] for e in stub_calls(tmp_path) if e["argv"][0] == "estimate"]
        assert "--duration=1h" in argv and "--parts=2" in argv
        # Not a price option, and not one `estimate` takes.
        assert not any(a.startswith(("--premise", "--timeout", "--output")) for a in argv)
        assert "<html" not in response.text, "a partial, not a page"

    def test_an_unmeasured_configuration_says_so(self, client, story_schema, monkeypatch):
        monkeypatch.setenv("MNP_STUB_UNMEASURED", "1")
        text = words(self.post(client, browser_post(story_schema, "generate")))
        assert "Not measured on this configuration" in text
        assert "rough guide" in text

    def test_an_outline_is_priced_by_its_own_pre_flight(self, client, story_schema, tmp_path):
        need = words(self.post(client, browser_post(story_schema, "outline")))
        assert "needs the premise" in need
        text = words(self.post(client, browser_post(story_schema, "outline", premise=PREMISE)))
        assert "$0.57" in text
        assert "outline --dry-run --json" in text
        assert dry_runs(tmp_path, "outline")

    def test_an_outline_without_a_dry_run_is_never_run_to_price_it(
        self, client, story_schema, tmp_path
    ):
        """The estimate fires on page load and on every pause in typing, with
        no ceiling and no confirmation: against an mnp-story whose outline has
        no --dry-run, the request it would build is the paid outline itself."""
        strip_dry_run(tmp_path, "outline")
        data = browser_post(story_schema, "outline", premise="stub:ok a courier")
        text = words(self.post(client, data))
        assert "cannot be priced or checked without running it" in text
        client.post("/new", data={**data, "action": "estimate"})  # without JavaScript
        assert [e["argv"] for e in stub_calls(tmp_path) if e["argv"][0] == "outline"] == []

    def test_a_refusal_is_shown_in_the_cli_s_words(self, client, story_schema):
        text = words(self.post(client, browser_post(story_schema, "generate", duration="abc")))
        assert "No price yet" in text
        assert "cannot parse duration 'abc'" in text

    def test_without_javascript_the_estimate_button_redraws_the_page(
        self, client, story_schema
    ):
        data = browser_post(story_schema, "generate", premise=PREMISE)
        data["action"] = "estimate"
        response = client.post("/new", data=data)
        assert response.status_code == 200
        assert "<html" in response.text
        assert f"$1.25 {EN} $2.50" in words(response)
        assert PREMISE in response.text, "the form keeps what was typed"

    def test_the_output_hint_follows_the_premise(self, client, story_schema):
        response = self.post(client, browser_post(story_schema, "generate", premise=PREMISE))
        assert 'id="output-hint" hx-swap-oob="true"' in response.text
        assert "a_lamplighter_who_can_relight_dead" in response.text

    def test_a_chosen_preset_is_given_to_estimate(
        self, client, story_schema, workspace, tmp_path
    ):
        """`estimate` reads --config now (story-bundle-23): the live estimate
        is the preset's price, and says nothing of ignoring it."""
        (workspace / "presets").mkdir(parents=True)
        (workspace / "presets" / "short.yaml").write_text("story:\n  duration: 1h\n")
        text = words(self.post(client, browser_post(story_schema, "generate", config="short")))
        assert "reads no --config" not in text
        [argv] = [e["argv"] for e in stub_calls(tmp_path) if e["argv"][0] == "estimate"]
        assert f"--config={workspace / 'presets' / 'short.yaml'}" in argv


# -- the review ---------------------------------------------------------------------------


class TestTheReview:
    def test_submitting_reviews_and_starts_nothing(self, client, story_schema, tmp_path):
        url = review(client, story_schema, output="x")
        assert stub_runs(tmp_path) == []
        assert all_jobs(Path(client.app.state.settings.workspace)) == []
        assert client.get(url).status_code == 200

    def test_the_page_is_the_pre_flight(self, client, story_schema):
        text = words(client.get(review(client, story_schema, output="x", duration="1h")))
        for fact in (
            "mnp-story generate",
            "x under the stories root",
            f"$1.25 {EN} $2.50",
            "The confirmation quotes the high end, $2.50",
            "Measured on a real run",
            "Passed: premise output directory config",
            "Not checked by this pre-flight: checkpoint",
            "Up to 6 chapter rewrites",
            "the price includes 3",
            "--duration=1h",
            "What it will write x/ Repairs",
        ):
            assert fact in text, fact

    def test_a_price_with_unmeasured_passes_is_never_called_measured_whole(
        self, client, story_schema, monkeypatch
    ):
        """`estimate.measured` is true for the measured configuration however
        its lines are based; compaction is derived and the reconciliation
        audit approximated. The live estimate named them; the review, where
        the money is confirmed, called the whole figure measured."""
        monkeypatch.setenv("MNP_STUB_UNMEASURED_LINES", "1")
        page = client.get(review(client, story_schema, output="x"))
        text = words(page)
        assert "Measured on a real run" in text and "except the passes named below" in text
        assert (
            "Includes passes no measured run has made: compaction (2 calls, derived from "
            "token arithmetic); reconcile (7 calls, approximated by the measured audit call)"
        ) in text
        assert '<th scope="col">Basis</th>' in page.text
        monkeypatch.delenv("MNP_STUB_UNMEASURED_LINES")
        plain = words(client.get(review(client, story_schema, output="y")))
        assert "except the passes named below" not in plain
        assert "Includes passes no measured run has made" not in plain

    def test_max_cost_is_prefilled_with_the_suggestion_and_required(self, client, story_schema):
        page = client.get(review(client, story_schema, output="x")).text
        field = re.search(r'<input id="max-cost"[^>]*>', page).group(0)
        assert 'value="3.75"' in field
        assert "required" in field
        assert "Start this run with a ceiling of $3.75" in words(
            client.get(review(client, story_schema, output="y"))
        )

    def test_the_ceiling_is_described_as_the_cli_enforces_it(self, client, story_schema):
        """Checked between chapters, not call by call: the confirmation must not
        promise a harder cap than the CLI holds to (PRD 10.5)."""
        story = words(client.get(review(client, story_schema, output="x")))
        assert "Checked before and after every chapter" in story
        assert "one per parallel worker, can finish past this figure" in story
        assert "checked between chapters, so the chapter in progress can finish past" in story
        assert "call boundary" not in story and "spend up to" not in story
        outline = words(client.get(review(client, story_schema, "outline", output="o")))
        assert "Checked once, after the blueprint" in outline
        assert re.search(
            r"Start this run with a ceiling of \$0\.8\d ?, checked after the blueprint", outline
        )

    def test_zero_is_not_unlimited_on_this_server(self, client, story_schema, tmp_path):
        """The CLI's help says "0 = unlimited"; a browser-started run must have
        a ceiling, so the form says so and refuses 0 rather than quietly
        replacing it on the review."""
        page = client.get("/new?command=generate")
        field = re.search(r'<input id="f-max_cost".*?>', page.text, re.S).group(0)
        assert 'placeholder="left empty: suggested on the review"' in field
        assert "0 does not mean unlimited here" in words(page)
        response = client.post(
            "/new/review", data=browser_post(story_schema, "generate", output="x", max_cost="0")
        )
        assert response.status_code == 422
        assert "requires a ceiling above 0 on every run" in words(response)
        assert dry_runs(tmp_path, "generate") == []

    def test_a_ceiling_typed_on_the_form_is_the_one_prefilled(self, client, story_schema):
        page = client.get(review(client, story_schema, output="x", max_cost="9")).text
        assert 'value="9.00"' in re.search(r'<input id="max-cost"[^>]*>', page).group(0)

    def test_an_outline_review_says_there_is_nothing_to_repair(
        self, client, story_schema, stories
    ):
        (stories / "o").mkdir()
        (stories / "o" / "outline.json").write_text("{}", encoding="utf-8")
        text = words(client.get(review(client, story_schema, "outline", output="o")))
        assert "$0.57" in text
        assert "an outline writes no prose, so there is nothing to repair" in text
        assert "Already there, and replaced by this run: o/outline.json" in text

    def test_a_cli_refusal_goes_back_to_the_form(self, client, story_schema):
        response = client.post(
            "/new/review",
            data=browser_post(story_schema, "generate", premise="stub:refuse", output="x"),
        )
        assert response.status_code == 422
        text = words(response)
        assert "Not started" in text
        assert "already holds a finished bundle" in text
        assert "stub:refuse" in response.text, "what was typed is kept"

    @pytest.mark.parametrize("output", ["../escape", "a/../../b", "C:/Windows", "/etc"])
    def test_the_output_is_a_folder_under_the_root_never_a_path(
        self, client, story_schema, output, tmp_path
    ):
        response = client.post(
            "/new/review", data=browser_post(story_schema, "generate", output=output)
        )
        assert response.status_code == 422
        assert "folder" in words(response)
        assert dry_runs(tmp_path, "generate") == []

    def test_an_option_of_the_other_mode_is_not_dropped_silently(self, client, story_schema):
        data = browser_post(story_schema, "outline", premise=PREMISE, output="x")
        data["through_part"] = "1"
        response = client.post("/new/review", data=data)
        assert response.status_code == 422
        assert "'through_part' does not apply to an outline" in words(response)

    def test_back_to_the_form_keeps_the_values(self, client, story_schema):
        url = review(client, story_schema, output="kept", duration="2h")
        token = url.rsplit("/", 1)[1]
        page = client.get(f"/new?review={token}").text
        assert re.search(r'name="duration" value="2h"', page)
        assert re.search(r'name="output" value="kept"', page)


# -- confirming -----------------------------------------------------------------------------


class TestConfirming:
    def test_one_confirmation_starts_one_run_and_redirects_to_it(
        self, client, story_schema, workspace, tmp_path
    ):
        url = review(client, story_schema, output="x")
        response = confirm(client, url)
        assert response.status_code == 303
        run_id = response.headers["location"].rsplit("/", 1)[1]
        assert response.headers["location"] == f"/runs/{run_id}"
        [job] = all_jobs(workspace)
        assert job.run_id == run_id
        [run] = wait_for(lambda: stub_runs(tmp_path))
        assert "--yes" in run["argv"]
        assert "--max-cost=3.75" in run["argv"]
        assert "--log-json" in run["argv"]
        record = json.loads(Path(job.argv_path).read_text(encoding="utf-8"))
        assert record["request"]["confirmed"] is True
        assert record["request"]["confirmed_usd"] == 2.5

    def test_reload_back_and_double_submit_start_no_second_run(
        self, client, story_schema, workspace
    ):
        url = review(client, story_schema, output="x")
        first = confirm(client, url)
        again = confirm(client, url)  # the confirmation resubmitted
        assert again.status_code == 303
        assert again.headers["location"] == first.headers["location"]
        # The review page itself, reloaded or reached with Back.
        shown = client.get(url, follow_redirects=False)
        assert shown.status_code == 303
        assert shown.headers["location"] == first.headers["location"]
        assert len(all_jobs(workspace)) == 1

    def test_a_double_click_starts_one_run(self, client, story_schema, workspace):
        url = review(client, story_schema, output="x")
        answers: list = []
        gate = threading.Barrier(3)

        def click():
            gate.wait()
            answers.append(confirm(client, url))

        threads = [threading.Thread(target=click) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        assert len(answers) == 3
        assert {a.status_code for a in answers} == {303}
        assert len({a.headers["location"] for a in answers}) == 1
        assert len(all_jobs(workspace)) == 1

    def test_nothing_starts_without_the_confirmation(self, client, story_schema, workspace):
        url = review(client, story_schema, output="x")
        response = confirm(client, url, tick=False)
        assert response.status_code == 303
        fresh = response.headers["location"]
        assert fresh.startswith("/review/") and fresh != url
        assert "tick the confirmation" in words(client.get(fresh))
        assert all_jobs(workspace) == []

    def test_the_ceiling_is_required(self, client, story_schema, workspace):
        url = review(client, story_schema, output="x")
        response = confirm(client, url, max_cost="")
        assert "requires a ceiling" in words(client.get(response.headers["location"]))
        response = confirm(client, url.replace(url, response.headers["location"]), max_cost="0")
        assert "not a dollar amount above 0" in words(client.get(response.headers["location"]))
        assert all_jobs(workspace) == []

    def test_a_changed_ceiling_is_confirmed_again(self, client, story_schema, workspace):
        url = review(client, story_schema, output="x")
        response = confirm(client, url, max_cost="9")
        fresh = response.headers["location"]
        text = words(client.get(fresh))
        assert "The ceiling is now $9.00" in text
        assert "Start this run with a ceiling of $9.00" in text
        assert all_jobs(workspace) == []
        started = confirm(client, fresh, max_cost="9.00")
        assert started.headers["location"].startswith("/runs/")
        [job] = all_jobs(workspace)
        assert "--max-cost=9.0" in job.argv

    def test_a_price_that_moved_is_confirmed_again(
        self, client, story_schema, workspace, monkeypatch
    ):
        url = review(client, story_schema, output="x")
        monkeypatch.setenv("MNP_STUB_HIGH_USD", "12")
        response = confirm(client, url)
        assert response.status_code == 303
        fresh = response.headers["location"]
        assert fresh.startswith("/review/")
        text = words(client.get(fresh))
        assert "The price moved" in text and "$12.00" in text and "$2.50" in text
        assert all_jobs(workspace) == []
        # The suggested ceiling followed the price: $12 plus half.
        page = client.get(fresh).text
        assert 'value="18.00"' in re.search(r'<input id="max-cost"[^>]*>', page).group(0)
        assert confirm(client, fresh, max_cost="18.00").headers["location"].startswith("/runs/")
        assert len(all_jobs(workspace)) == 1

    def test_a_refusal_at_confirmation_is_shown_on_the_form(
        self, client, story_schema, workspace, stories
    ):
        url = review(client, story_schema, output="x")
        # Between the review and the confirmation, the folder was finished.
        (stories / "x").mkdir()
        (stories / "x" / "script.json").write_text("{}", encoding="utf-8")
        response = confirm(client, url)
        assert response.status_code == 422
        text = words(response)
        assert "Nothing was started or spent" in text
        assert "already holds a finished bundle" in text
        assert all_jobs(workspace) == []
        # And the spent token cannot be used to try again.
        assert confirm(client, url).status_code == 409

    def test_an_unknown_review_is_gone(self, client):
        assert client.get("/review/nope").status_code == 410
        assert confirm(client, "/review/nope").status_code == 410

    def test_the_run_page_follows(self, client, story_schema):
        url = review(client, story_schema, output="x")
        run_url = confirm(client, url).headers["location"]
        run_id = run_url.rsplit("/", 1)[1]
        wait_for(lambda: client.get(f"/api/runs/{run_id}").json()["status"] not in jobs.ACTIVE)
        page = client.get(run_url)
        assert page.status_code == 200
        assert "Succeeded" in words(page)


# -- buying the prose -----------------------------------------------------------------------


class TestBuyTheProse:
    @pytest.fixture
    def outline(self, stories) -> Path:
        path = stories / "draft"
        path.mkdir()
        (path / "story_bible.json").write_text('{"title": "Lamps"}', encoding="utf-8")
        (path / "outline.json").write_text('{"arcs": []}', encoding="utf-8")
        (path / "plan.json").write_text(
            json.dumps(
                {"premise": PREMISE, "target_duration_s": 7200, "parts": 2, "chapter_count": 10}
            ),
            encoding="utf-8",
        )
        return path

    def test_the_library_offers_it_on_an_outline(self, client, outline):
        assert 'href="/new?from=draft"' in client.get("/").text

    def test_the_story_screen_offers_it_too(self, client, outline):
        assert 'href="/new?from=draft"' in client.get("/story/draft").text

    def test_the_form_is_filled_from_the_outline(self, client, outline):
        page = client.get("/new?from=draft")
        text = page.text
        assert 'value="generate" checked' in text
        assert PREMISE in text
        assert re.search(r'name="duration" value="2h"', text)
        assert re.search(r'name="parts" value="2"', text)
        assert "does not reuse the one you reviewed" in words(page)

    def test_the_prose_goes_to_a_new_folder_not_over_the_outline(
        self, client, outline, story_schema, stories, tmp_path
    ):
        """`generate` writes its own blueprint and outline: in the outline's
        folder it would write them over the ones just reviewed."""
        page = client.get("/new?from=draft")
        assert not re.search(r'name="output" value="[^"]+"', page.text)
        assert "into a new folder, so the outline you read stays as it is" in words(page)
        url = review(client, story_schema, premise=PREMISE, from_story="draft")
        [argv] = dry_runs(tmp_path, "generate")
        assert f"--output={stories / 'draft'}" not in argv
        assert "a_lamplighter_who_can_relight_dead" in words(client.get(url))
        # Typed in by hand, the review says what it replaces.
        typed = words(client.get(review(client, story_schema, premise=PREMISE, output="draft")))
        replaced = "draft/story_bible.json , draft/outline.json"
        assert f"Already there, and replaced by this run: {replaced}" in typed

    def test_a_path_that_is_not_an_outline_fills_nothing(self, client, stories):
        page = client.get("/new?from=../../etc")
        assert page.status_code == 200
        assert "Buying the prose" not in words(page)


# -- resuming a run started elsewhere ---------------------------------------------------------


class TestResumingAnUnfinishedRun:
    """A checkpoint left by a run this server has no job for — one started in
    a shell — is resumed through the same review and confirmation. Pointed at
    it without --resume, a new run would start over on top of it."""

    @pytest.fixture
    def unfinished(self, stories) -> Path:
        path = stories / "halfway"
        state = path / ".work" / "story_state.json"
        state.parent.mkdir(parents=True)
        state.write_text(
            json.dumps({"costs": {"total_usd": 4.2, "calls": 21}, "chapters": [{}] * 3}),
            encoding="utf-8",
        )
        return path

    def test_the_library_and_the_story_screen_offer_it(self, client, unfinished):
        assert 'href="/new?resume=halfway"' in client.get("/").text
        assert 'href="/new?resume=halfway"' in client.get("/story/halfway").text

    def test_the_form_is_a_resume_of_that_folder(self, client, unfinished):
        page = client.get("/new?resume=halfway")
        assert 'value="generate" checked' in page.text
        assert re.search(r'name="output" value="halfway"[^>]*readonly', page.text, re.S)
        assert '<input type="hidden" name="resume_of" value="halfway">' in page.text
        # A checkpoint and no file: whose it is, its view says (web-2).
        text = words(page)
        assert "Resuming the unfinished run in halfway" in text
        assert "a run's checkpoint, holding 3 chapters written" in text

    def test_it_is_reviewed_and_started_with_resume(
        self, client, story_schema, unfinished, workspace, tmp_path
    ):
        url = review(
            client, story_schema, premise=PREMISE, output="halfway", resume_of="halfway"
        )
        [argv] = dry_runs(tmp_path, "generate")
        assert "--resume" in argv
        assert all_jobs(workspace) == []
        text = words(client.get(url))
        continues = "Continues the unfinished run in halfway , from its checkpoint ( --resume )"
        assert continues in text
        assert "Spent so far $4.20 over 21 calls, 3 chapters written" in text
        assert "refuses it before its first call if the premise" in text
        # The suggestion ($3.75) is under what the checkpoint spent: a higher
        # ceiling has to be given, and is confirmed again.
        fresh = confirm(client, url, max_cost="10").headers["location"]
        started = confirm(client, fresh, max_cost="10.00")
        assert started.headers["location"].startswith("/runs/")
        [job] = all_jobs(workspace)
        assert "--resume" in job.argv and "--yes" in job.argv
        assert f"--output={unfinished}" in job.argv

    def test_its_folder_cannot_change(self, client, story_schema, unfinished, tmp_path):
        response = client.post(
            "/new/review",
            data=browser_post(
                story_schema, "generate", premise=PREMISE, output="other", resume_of="halfway"
            ),
        )
        assert response.status_code == 422
        assert "output must stay 'halfway'" in words(response)
        assert dry_runs(tmp_path, "generate") == []

    def test_only_an_unfinished_run_is_resumed(self, client, story_schema, stories, tmp_path):
        assert "resume_of" not in client.get("/new?resume=nowhere").text
        response = client.post(
            "/new/review",
            data=browser_post(
                story_schema, "generate", premise=PREMISE, output="nowhere", resume_of="nowhere"
            ),
        )
        assert response.status_code == 422
        assert "'nowhere' holds no unfinished run to resume" in words(response)
        assert dry_runs(tmp_path, "generate") == []

    def test_a_new_run_into_it_says_it_would_start_over(self, client, story_schema, unfinished):
        """The CLI reports it (`checkpoint_replaced`); the review says it."""
        page = client.get(review(client, story_schema, premise=PREMISE, output="halfway"))
        assert "This folder holds an unfinished run's checkpoint" in words(page)
        assert "halfway/.work/story_state.json" in words(page)
        assert 'href="/new?resume=halfway"' in page.text


def test_nothing_on_these_pages_writes_under_the_stories_root(client, story_schema, stories):
    from tests.test_web_screens import _snapshot

    before = _snapshot(stories)
    for url in ("/new", "/new?command=generate", "/runs", "/presets", "/presets/new"):
        assert client.get(url).status_code == 200, url
    client.post("/new/estimate", data=browser_post(story_schema, "generate"))
    with contextlib.suppress(AssertionError):
        review(client, story_schema, output="x")
    assert _snapshot(stories) == before


def test_the_managed_set_covers_what_a_run_request_may_not_set():
    """`forms.MANAGED` is what the form leaves out; `launch.RUN_RESERVED` is what
    a run request is refused for setting. The form must not offer those."""
    from mnp_web.launch import RUN_RESERVED

    assert set(RUN_RESERVED) <= set(forms.MANAGED)


def test_without_mnp_story_the_new_screens_say_so(client):
    """NFR20: the web module is served with mnp-story uninstalled."""
    from mnp_web.storycli import StoryCLI, StoryCLIError

    class Missing(StoryCLI):
        def schema(self) -> dict:
            raise StoryCLIError("ProgramMissing", "mnp-story is not installed", status=503)

        def run(self, args, *, timeout_s=None):
            raise AssertionError("nothing should run")

    client.app.state.story_cli = Missing(["missing"])
    for url in ("/new", "/presets/new"):
        response = client.get(url)
        assert response.status_code == 503, url
        assert "mnp-story is not available" in words(response)
    assert client.post("/new/review", data={"premise": "x"}).status_code == 503
    for url in ("/", "/runs", "/presets"):
        assert client.get(url).status_code == 200, url
