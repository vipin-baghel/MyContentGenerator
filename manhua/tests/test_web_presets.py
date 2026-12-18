"""Config presets: the editor, the CLI's check, and confinement. PRD 3.2, 12.5.

A preset is the YAML file `mnp-story generate --config` reads. The editor is
built from `schema --json`'s `config.keys`, and a preset is saved only after
the CLI has loaded it (`generate --dry-run --json --config`) — here the stub,
which refuses any config file containing the word "refused".
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from tests.test_web_runs import BASE, POLL, _reap, finished, stub_calls

from mnp_web import forms, presets
from mnp_web.app import create_app
from mnp_web.commands import Roots
from mnp_web.jobs import JobIndex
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


def stored(workspace: Path, name: str) -> dict:
    return yaml.safe_load((workspace / "presets" / f"{name}.yaml").read_text(encoding="utf-8"))


def checks(tmp_path) -> list[list[str]]:
    return [
        e["argv"]
        for e in stub_calls(tmp_path)
        if e["argv"][0] == "generate" and any(a.startswith("--config=") for a in e["argv"])
    ]


class TestTheEditorIsTheSchema:
    def test_only_honoured_keys_are_offered(self, client, story_schema):
        """And only under one name: a key that is another name for one
        (`alias_of`, story-bundle-7) is listed, not offered, since a file
        setting both to different values is refused."""
        page = client.get("/presets/new")
        assert page.status_code == 200
        keys = story_schema["config"]["keys"]
        for key in keys:
            offered = f'name="{key["path"]}"' in page.text
            expected = bool(key["honoured"]) and not key.get("alias_of")
            assert offered == expected, key["path"]

    def test_unhonoured_keys_are_explained_not_offered(self, story_schema):
        """No key is unhonoured since story-bundle-7, so the explanation is
        checked against a schema that still has one."""
        from mnp_web import presets

        schema = json.loads(json.dumps(story_schema))
        schema["config"]["keys"][0]["honoured"] = False
        path = schema["config"]["keys"][0]["path"]
        edit = presets.editor(schema)
        assert path in [p for p, _ in edit.unhonoured]
        assert "nothing reads it" in dict(edit.unhonoured)[path]
        assert path not in [k.path for k in edit.keys]

    def test_each_key_is_typed_from_its_flag(self, client):
        page = client.get("/presets/new").text
        assert re.search(r'name="story.parts"[^>]*type="number" step="1"', page, re.S)
        assert re.search(r'name="llm.max_cost"[^>]*type="number" step="any"', page, re.S)
        effort = re.search(r'<select id="f-llm-effort".*?</select>', page, re.S).group(0)
        assert 'value="medium"' in effort
        gate = re.search(r'<select id="f-originality-name_gate".*?</select>', page, re.S).group(
            0
        )
        assert "--no-name-gate" in gate
        assert re.search(r'name="story.duration"[^>]*placeholder="3h"', page, re.S)

    def test_a_disabled_provider_is_not_offered(self, stub_refuses_a_backend, client):
        page = client.get("/presets/new").text
        provider = re.search(r'<select id="f-llm-provider".*?</select>', page, re.S).group(0)
        assert '<option value="anthropic" disabled>' in provider

    def test_both_backends_are_offered(self, client):
        page = client.get("/presets/new").text
        provider = re.search(r'<select id="f-llm-provider".*?</select>', page, re.S).group(0)
        assert '<option value="anthropic">' in provider
        assert "disabled" not in provider


class TestSaving:
    def test_a_preset_is_checked_by_the_cli_then_saved(self, client, workspace, tmp_path):
        response = client.post(
            "/presets",
            data={
                "name": "short",
                "story.duration": "1h",
                "story.parts": "2",
                "llm.effort": "medium",
                "llm.timeout_s": "",
                "originality.name_gate": "",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303, words(response)
        assert response.headers["location"] == "/presets?saved=short"
        assert stored(workspace, "short") == {
            "story": {"duration": "1h", "parts": 2},
            "llm": {"effort": "medium"},
        }
        [argv] = checks(tmp_path)
        assert "--dry-run" in argv and "--json" in argv
        assert "--no-name-gate" in argv, "without a names file the check is about the file"
        # Nothing but the preset is left behind.
        assert [p.name for p in (workspace / "presets").iterdir()] == ["short.yaml"]
        assert "checked by mnp-story and saved" in words(client.get("/presets?saved=short"))

    def test_a_refused_preset_is_not_saved(self, client, workspace):
        response = client.post("/presets", data={"name": "bad", "llm.model": "a-refused-model"})
        assert response.status_code == 422
        assert "mnp-story refused this preset" in words(response)
        assert "the stub refuses this config" in words(response)
        assert list((workspace / "presets").iterdir()) == []
        assert 'value="a-refused-model"' in response.text, "what was typed is kept"

    def test_a_value_of_the_wrong_type_never_reaches_the_cli(self, client, tmp_path):
        response = client.post("/presets", data={"name": "p", "story.parts": "two"})
        assert response.status_code == 422
        assert "story.parts: is a whole number" in words(response)
        assert checks(tmp_path) == []

    def test_a_negating_key_is_written_as_the_file_spells_it(self, client, workspace):
        client.post("/presets", data={"name": "loose", "originality.name_gate": "false"})
        assert stored(workspace, "loose") == {"originality": {"name_gate": False}}

    def test_a_names_file_is_checked_with_the_gate_on(
        self, client, stories, workspace, tmp_path
    ):
        (stories / "names.txt").write_text("title: x\n", encoding="utf-8")
        client.post(
            "/presets", data={"name": "named", "originality.protected_names_file": "names.txt"}
        )
        assert stored(workspace, "named") == {
            "originality": {"protected_names_file": str(stories / "names.txt")}
        }
        [argv] = checks(tmp_path)
        assert "--no-name-gate" not in argv

    @pytest.mark.parametrize("path", ["../outside.txt", "C:/Windows/win.ini", "/etc/passwd"])
    def test_a_path_outside_the_roots_is_refused(self, client, path, tmp_path):
        response = client.post(
            "/presets", data={"name": "p", "quality.banned_phrases_file": path}
        )
        assert response.status_code == 422
        assert "outside" in words(response)
        assert checks(tmp_path) == []

    def test_a_preset_is_never_checked_by_a_paid_run(self, client, workspace, tmp_path):
        """Against an mnp-story whose generate had no --dry-run, the check
        would be a real generate: refused, and the preset not saved."""
        from tests.test_web_new import strip_dry_run

        strip_dry_run(tmp_path, "generate")
        response = client.post("/presets", data={"name": "p", "story.duration": "1h"})
        assert response.status_code == 422
        assert "has no free --dry-run" in words(response)
        assert [e for e in stub_calls(tmp_path) if e["argv"][0] == "generate"] == []
        assert not (workspace / "presets" / "p.yaml").exists()

    def test_an_existing_name_is_edited_not_overwritten(self, client, workspace):
        client.post("/presets", data={"name": "twice", "story.duration": "1h"})
        again = client.post("/presets", data={"name": "twice", "story.duration": "2h"})
        assert again.status_code == 422
        assert "already exists" in words(again)
        assert stored(workspace, "twice") == {"story": {"duration": "1h"}}

    def test_a_name_taken_during_the_check_is_not_overwritten(self, tmp_path):
        """Two tabs create one name a second apart: both find it free before
        the CLI's check, and the second must not replace the first after it."""
        directory = tmp_path / "presets"
        final = directory / "night.yaml"

        def check(pending: Path) -> dict:
            final.write_text("story:\n  duration: 1h\n", encoding="utf-8")  # the other tab
            return {}

        with pytest.raises(presets.PresetError) as refused:
            presets.save_preset(
                directory, "night", {"story": {"duration": "2h"}}, check=check, replace=False
            )
        assert refused.value.status == 409
        assert "nothing was overwritten" in refused.value.detail
        kept = yaml.safe_load(final.read_text(encoding="utf-8"))
        assert kept == {"story": {"duration": "1h"}}
        assert [p.name for p in directory.iterdir()] == ["night.yaml"], "no pending file left"


class TestConfinement:
    @pytest.mark.parametrize(
        "name", ["../evil", "Bad Name", "a/b", "a.b", "", "x" * 41, ".hidden", "new"]
    )
    def test_a_name_is_never_a_path(self, client, name, workspace):
        response = client.post("/presets", data={"name": name, "story.duration": "1h"})
        assert response.status_code == 422
        assert (
            not (workspace / "presets").exists()
            or list((workspace / "presets").glob("*.yaml")) == []
        )

    def test_the_policy_itself(self, tmp_path):
        directory = tmp_path / "presets"
        assert forms.preset_path(directory, "ok-1") == (directory / "ok-1.yaml").resolve()
        for bad in ("../x", "..", "a/b", "a\\b", "A", "a.yaml", " a"):
            assert forms.preset_path(directory, bad) is None, bad

    @pytest.mark.parametrize(
        "url", ["/presets/..%2F..%2Fjobs", "/presets/nope", "/presets/NOPE"]
    )
    def test_a_missing_or_malformed_name_is_not_found(self, client, url):
        assert client.get(url).status_code == 404

    def test_a_pending_file_is_never_listed(self, client, workspace):
        (workspace / "presets").mkdir(parents=True)
        (workspace / "presets" / ".pending-abc.yaml.check").write_text("story: {}\n")
        (workspace / "presets" / "Not A Name.yaml").write_text("story: {}\n")
        assert forms.list_presets(workspace / "presets") == []


class TestEditAndDelete:
    def test_edit_shows_the_values_and_saves_changes(self, client, workspace):
        client.post("/presets", data={"name": "fast", "llm.effort": "low", "story.parts": "3"})
        page = client.get("/presets/fast").text
        assert re.search(r'name="story.parts" value="3"', page)
        assert '<option value="low" selected>' in page
        response = client.post(
            "/presets/fast", data={"llm.effort": "medium"}, follow_redirects=False
        )
        assert response.status_code == 303
        assert stored(workspace, "fast") == {"llm": {"effort": "medium"}}

    def test_an_edit_never_saves_over_a_change_made_since_it_was_opened(
        self, client, workspace
    ):
        client.post("/presets", data={"name": "fast", "llm.effort": "low"})
        page = client.get("/presets/fast").text
        [version] = re.findall(r'type="hidden" name="version" value="([0-9a-f]+)"', page)
        # Another tab opens the same preset and saves first.
        assert (
            client.post(
                "/presets/fast",
                data={"llm.effort": "medium", "version": version},
                follow_redirects=False,
            ).status_code
            == 303
        )
        # This tab still holds the version it opened.
        stale = client.post("/presets/fast", data={"llm.effort": "high", "version": version})
        assert stale.status_code == 422
        assert "was changed after this page was opened" in words(stale)
        assert stored(workspace, "fast") == {"llm": {"effort": "medium"}}
        # Opened again, it saves.
        [fresh] = re.findall(
            r'name="version" value="([0-9a-f]+)"', client.get("/presets/fast").text
        )
        assert fresh != version
        saved = client.post(
            "/presets/fast",
            data={"llm.effort": "high", "version": fresh},
            follow_redirects=False,
        )
        assert saved.status_code == 303
        assert stored(workspace, "fast") == {"llm": {"effort": "high"}}

    def test_a_failed_edit_leaves_the_old_file(self, client, workspace):
        client.post("/presets", data={"name": "keep", "llm.effort": "low"})
        response = client.post("/presets/keep", data={"llm.model": "refused-too"})
        assert response.status_code == 422
        assert stored(workspace, "keep") == {"llm": {"effort": "low"}}

    def test_delete(self, client, workspace):
        client.post("/presets", data={"name": "gone", "llm.effort": "low"})
        assert "gone" in client.get("/presets").text
        response = client.post("/presets/gone/delete", follow_redirects=False)
        assert response.status_code == 303
        assert not (workspace / "presets" / "gone.yaml").exists()
        assert client.post("/presets/gone/delete").status_code == 404

    def test_the_list_shows_each_preset_s_settings(self, client):
        client.post("/presets", data={"name": "shown", "story.duration": "90m"})
        text = words(client.get("/presets"))
        assert "shown" in text and "story.duration" in text and "90m" in text
        # Any mode, not only a full story: outline reads --config too
        # (story-bundle-23), so the form opens as it always does.
        assert 'href="/new?config=shown"' in client.get("/presets").text


class TestOnTheNewStoryForm:
    def test_a_preset_is_offered_and_sent_as_config(self, client, workspace, tmp_path):
        client.post("/presets", data={"name": "short", "story.duration": "1h"})
        page = client.get("/new?command=generate").text
        select = re.search(r'<select id="f-config".*?</select>', page, re.S).group(0)
        assert '<option value="short">' in select
        response = client.post(
            "/new/review",
            data={
                "command": "generate",
                "premise": "stub:ok",
                "output": "x",
                "config": "short",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        [argv] = [
            e["argv"]
            for e in stub_calls(tmp_path)
            if e["argv"][0] == "generate" and "--premise=stub:ok" in e["argv"]
        ]
        # A pinned copy of it, not the file the Presets page edits.
        [config] = [Path(a.split("=", 1)[1]) for a in argv if a.startswith("--config=")]
        assert config.parent == workspace / "configs"
        assert config.name.startswith("short-")
        preset = workspace / "presets" / "short.yaml"
        assert config.read_text(encoding="utf-8") == preset.read_text(encoding="utf-8")

    def test_the_run_is_given_the_preset_as_it_was_reviewed(self, client, workspace, stories):
        """Edited after the review — while the run waits for a slot — or deleted
        after it stopped, a preset changes nothing a run was confirmed with,
        and argv.json still names a file that reproduces it."""
        client.post("/presets", data={"name": "fast", "story.duration": "1h"})
        original = (workspace / "presets" / "fast.yaml").read_text(encoding="utf-8")
        url = client.post(
            "/new/review",
            data={
                "command": "generate",
                "premise": "stub:error",
                "output": "x",
                "config": "fast",
            },
            follow_redirects=False,
        ).headers["location"]
        assert "fast as it is now: the run is given a copy of it" in words(client.get(url))
        edited = client.post(
            "/presets/fast", data={"story.duration": "2h", "llm.effort": "low"}
        )
        assert edited.status_code == 200 and "fast" in edited.text
        run_url = client.post(
            url, data={"max_cost": "3.75", "confirm": "yes"}, follow_redirects=False
        ).headers["location"]
        run_id = run_url.rsplit("/", 1)[1]
        finished(client, run_id)
        [job] = JobIndex(workspace / "jobs.db").list()
        [config] = [a.split("=", 1)[1] for a in job.argv if a.startswith("--config=")]
        assert Path(config).read_text(encoding="utf-8") == original
        record = json.loads(Path(job.argv_path).read_text(encoding="utf-8"))
        assert record["request"]["options"]["config"] == config

        # Deleted: the failed run is still resumable, from the same copy.
        client.post("/presets/fast/delete")
        state = stories / "x" / ".work" / "story_state.json"
        state.parent.mkdir(parents=True)
        state.write_text("{}", encoding="utf-8")
        resumed = client.post(f"/runs/{run_id}/resume", follow_redirects=False)
        assert resumed.status_code == 303, words(resumed)
        assert resumed.headers["location"].startswith("/review/")
        assert f"--config={config}" in words(client.get(resumed.headers["location"]))

    def test_a_preset_s_ceiling_is_the_one_prefilled(self, client):
        """The run is always given --max-cost, which overrides the file: the
        preset's figure is prefilled, not silently replaced by the suggestion."""
        client.post(
            "/presets", data={"name": "cap", "llm.max_cost": "1", "story.duration": "1h"}
        )
        url = client.post(
            "/new/review",
            data={"command": "generate", "premise": "stub:ok", "output": "x", "config": "cap"},
            follow_redirects=False,
        ).headers["location"]
        page = client.get(url)
        assert 'value="1.00"' in re.search(r'<input id="max-cost"[^>]*>', page.text).group(0)
        text = words(page)
        assert "Suggested: $3.75" in text
        # The stub compares spend plus the high end with the ceiling, as the
        # CLI does ($2.50 against $1.00); it used to say "under" for any
        # ceiling a checkpoint had not already spent.
        assert "The high estimate is over the ceiling of $1.00" in text, "the CLI's verdict"
        assert "Start this run with a ceiling of $1.00" in text

    def test_a_preset_link_prefills_the_form(self, client):
        client.post("/presets", data={"name": "short", "story.duration": "1h"})
        page = client.get("/new?command=generate&config=short").text
        assert '<option value="short" selected>' in page

    def test_a_preset_name_that_is_not_one_is_refused(self, client):
        response = client.post(
            "/new/review",
            data={"command": "generate", "premise": "stub:ok", "output": "x", "config": "../x"},
        )
        assert response.status_code == 422
        assert "there is no preset named '../x'" in words(response)


def test_read_preset_form_types_from_the_flag(story_schema, tmp_path):
    roots = Roots(tmp_path.resolve(), (tmp_path / "ws").resolve())
    posted = presets.read_preset_form(
        story_schema,
        {
            "story.words_per_minute": "140",
            "llm.max_cost": "12.5",
            "quality.on_gate_failure": "warn",
        },
        roots,
    )
    assert posted.problems == []
    assert posted.document == {
        "story": {"words_per_minute": 140},
        "llm": {"max_cost": 12.5},
        "quality": {"on_gate_failure": "warn"},
    }
    bad = presets.read_preset_form(story_schema, {"quality.on_gate_failure": "maybe"}, roots)
    assert bad.problems and "must be one of" in bad.problems[0]
