"""A preset shapes an outline and its estimate, not only a full story.

`outline` and `estimate` read `--config` now (story-bundle-23), so the New
story form offers the preset for an outline, gives it to the live estimate,
and pins it for the outline's pre-flight and run exactly as for a full story.
The preset editor says which commands read each key, and lists a key that is
another name for one (`alias_of`) rather than offering it twice.
"""

from __future__ import annotations

import html
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_new import all_jobs, browser_post, confirm, review
from tests.test_web_runs import BASE, POLL, _reap, stub_calls

from mnp_web import presets
from mnp_web.app import create_app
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


@pytest.fixture
def preset(workspace) -> Path:
    (workspace / "presets").mkdir(parents=True)
    path = workspace / "presets" / "short.yaml"
    path.write_text("story:\n  duration: 1h\n", encoding="utf-8")
    return path


def words(response) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def configs(tmp_path, command: str, *, dry: bool) -> list[str]:
    out = []
    for e in stub_calls(tmp_path):
        argv = e["argv"]
        if argv and argv[0] == command and ("--dry-run" in argv) == dry:
            out += [a.split("=", 1)[1] for a in argv if a.startswith("--config=")]
    return out


class TestAnOutlineTakesAPreset:
    def test_the_outline_form_offers_it(self, client, preset):
        page = client.get("/new?config=short")
        assert 'value="outline" checked' in page.text
        select = re.search(r'<select id="f-config".*?</select>', page.text, re.S).group(0)
        assert '<option value="short" selected>' in select

    def test_its_estimate_is_the_preset_s(self, client, preset, story_schema, tmp_path):
        data = browser_post(story_schema, "outline", premise="a lamp", config="short")
        client.post("/new/estimate", data=data, headers={"HX-Request": "true"})
        assert configs(tmp_path, "outline", dry=True) == [str(preset)]

    def test_its_run_is_given_the_pinned_copy(
        self, client, preset, story_schema, workspace, tmp_path
    ):
        url = review(client, story_schema, "outline", output="o", config="short")
        [pinned] = configs(tmp_path, "outline", dry=True)
        assert Path(pinned).parent == presets.pins_dir(workspace)
        assert Path(pinned).read_text(encoding="utf-8") == preset.read_text(encoding="utf-8")
        page = client.get(url)
        assert "short as it is now: the run is given a copy of it" in words(page)
        field = re.search(r'<input id="max-cost"[^>]*>', page.text).group(0)
        ceiling = re.search(r'value="([^"]*)"', field).group(1)
        started = confirm(client, url, max_cost=ceiling)
        assert started.headers["location"].startswith("/runs/")
        [job] = all_jobs(workspace)
        assert f"--config={pinned}" in job.argv

    def test_the_full_story_estimate_gets_it_too(self, client, preset, story_schema, tmp_path):
        data = browser_post(story_schema, "generate", config="short")
        text = words(client.post("/new/estimate", data=data, headers={"HX-Request": "true"}))
        assert "reads no" not in text
        assert configs(tmp_path, "estimate", dry=False) == [str(preset)]


class TestTheEditorSaysWhoReadsWhat:
    def test_a_key_only_generate_reads_says_so(self, client):
        text = words(client.get("/presets/new"))
        assert "estimate, outline, generate read the file" in text
        page = client.get("/presets/new").text
        after = r"</div>\s*(<p[^>]*>.*?</p>)"
        gate = re.search(r'name="quality.on_gate_failure".*?' + after, page, re.S)
        assert gate and "Read by generate only." in gate.group(1)
        duration = re.search(r'name="story.duration".*?</div>\s*(<p[^>]*>)?', page, re.S)
        assert "Read by" not in (duration.group(1) or ""), "every reader reads the duration"

    def test_another_name_for_a_key_is_listed_not_offered(self, client, story_schema):
        aliases = [k for k in story_schema["config"]["keys"] if k.get("alias_of")]
        assert aliases, "the CLI publishes at least one"
        page = client.get("/presets/new")
        text = words(page)
        for key in aliases:
            assert f'name="{key["path"]}"' not in page.text
            assert f"{key['path']} — another name for {key['alias_of']}" in text

    def test_the_editor_model(self, story_schema):
        edit = presets.editor(story_schema)
        assert ("story.target_duration_s", "story.duration") in edit.aliases
        [gate] = [k for k in edit.keys if k.path == "quality.on_gate_failure"]
        assert edit.read_by_note(gate) == "Read by generate only."
        [duration] = [k for k in edit.keys if k.path == "story.duration"]
        assert edit.read_by_note(duration) == ""


class TestAPinnedPresetIsRecognised:
    def test_the_same_content_is_the_same_preset(self, workspace, preset):
        pinned = presets.pin(preset, workspace)
        assert presets.pinned_preset(workspace, str(pinned)) == ("short", True)

    def test_an_edited_preset_is_not(self, workspace, preset):
        pinned = presets.pin(preset, workspace)
        preset.write_text("story:\n  duration: 2h\n", encoding="utf-8")
        assert presets.pinned_preset(workspace, str(pinned)) == ("short", False)

    def test_a_file_that_was_never_a_preset(self, workspace, tmp_path):
        other = tmp_path / "elsewhere.yaml"
        other.write_text("{}", encoding="utf-8")
        assert presets.pinned_preset(workspace, str(other)) == (None, False)
