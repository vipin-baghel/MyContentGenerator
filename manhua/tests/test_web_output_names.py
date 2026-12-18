"""The paths mnp-web passes on can exist, and are never its own. PRD 3.5, 12.6.

An output folder Windows cannot create — `nul`, `con.txt`, `draft..`, a name
with `?` or a control character — passed every web check and the CLI's own
dry run, then failed after the first paid pass wrote into it. And with the
workspace inside the stories root, a run could be pointed at the server's own
tree. Both are refused here, before the pre-flight and before any spend.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_runs import BASE, POLL, _reap, stub_calls

from mnp_web.commands import RequestError, Roots, build, name_problem
from mnp_web.forms import folder_problem, suggest_folder

WINDOWS_CANNOT = [
    "nul",
    "NUL",
    "con",
    "con.txt",
    "nul.tar.gz",
    "aux",
    "prn",
    "com1",
    "LPT9",
    "com¹",
    "conin$",
    "draft.",
    "draft..",
    "trailing ",
    "a?b",
    "a*b",
    "a<b",
    "a>b",
    "a|b",
    'a"b',
    "a:b",
    "tab\there",
    "bell\x07",
]
FINE = ["courier", "the_drowned_courier", "v1.2", "console", "nullify", "com10", "aux_story"]


class TestNames:
    @pytest.mark.parametrize("name", WINDOWS_CANNOT)
    def test_a_name_windows_cannot_create_is_refused(self, name):
        assert name_problem(name) is not None

    @pytest.mark.parametrize("name", FINE)
    def test_ordinary_names_pass(self, name):
        assert name_problem(name) is None

    def test_the_form_refuses_them_too(self):
        for name in ("nul", "con.txt", "drafts/nul", "draft..", "stories/aux"):
            assert folder_problem(name) is not None, name
        assert folder_problem("drafts/courier") is None

    def test_a_suggested_folder_is_never_one(self, tmp_path):
        for premise in ("Aux", "con", "NUL"):
            suggestion = suggest_folder(premise, tmp_path)
            assert name_problem(suggestion) is None, suggestion
            assert folder_problem(suggestion) is None


@pytest.fixture
def roots(tmp_path) -> Roots:
    stories = (tmp_path / "stories").resolve()
    stories.mkdir()
    return Roots(stories, (tmp_path / "ws").resolve())


class TestTheRequest:
    @pytest.mark.parametrize("name", ["nul", "con.txt", "draft..", "a?b", "x/aux", "tab\there"])
    def test_an_output_that_cannot_be_created_is_refused(self, story_schema, roots, name):
        with pytest.raises(RequestError) as caught:
            build(story_schema, "generate", {"premise": "p", "output": name}, roots=roots)
        assert any("output" in p for p in caught.value.problems)

    def test_as_an_absolute_path_too(self, story_schema, roots):
        raw = str(roots.stories_root / "drafts" / "nul")
        with pytest.raises(RequestError):
            build(story_schema, "generate", {"premise": "p", "output": raw}, roots=roots)

    def test_a_root_with_an_odd_name_is_not_the_request_s_problem(self, story_schema, tmp_path):
        """Only what is created is checked, not the configured root above it."""
        stories = (tmp_path / "my stories, v2").resolve()
        stories.mkdir()
        roots = Roots(stories, (tmp_path / "ws").resolve())
        built = build(
            story_schema,
            "generate",
            {"premise": "p", "output": str(stories / "courier")},
            roots=roots,
        )
        assert built.bundle == stories / "courier"

    def test_an_existing_bundle_is_read_whatever_its_name(self, story_schema, roots):
        """`bundle` names what is already there; only `output` is created."""
        built = build(story_schema, "validate", {"bundle": "v1.2"}, roots=roots)
        assert built.bundle == roots.stories_root / "v1.2"


class TestTheWorkspace:
    def nested(self, tmp_path) -> Roots:
        stories = (tmp_path / "stories").resolve()
        (stories / ".mnp-web" / "presets").mkdir(parents=True)
        return Roots(stories, stories / ".mnp-web")

    @pytest.mark.parametrize("output", [".mnp-web", ".mnp-web/presets", ".mnp-web/runs/x"])
    def test_no_run_is_pointed_at_the_server_s_own_tree(self, story_schema, tmp_path, output):
        roots = self.nested(tmp_path)
        with pytest.raises(RequestError) as caught:
            build(story_schema, "generate", {"premise": "p", "output": output}, roots=roots)
        assert "workspace" in " ".join(caught.value.problems)

    def test_nor_any_bundle_command(self, story_schema, tmp_path):
        roots = self.nested(tmp_path)
        with pytest.raises(RequestError):
            build(story_schema, "audit", {"bundle": ".mnp-web"}, roots=roots)

    def test_a_config_may_still_live_there(self, story_schema, tmp_path):
        roots = self.nested(tmp_path)
        preset = roots.workspace / "presets" / "fast.yaml"
        preset.write_text("llm: {}\n", encoding="utf-8")
        built = build(
            story_schema,
            "generate",
            {"premise": "p", "output": "courier", "config": str(preset)},
            roots=roots,
        )
        assert f"--config={preset}" in built.args


# -- end to end: refused before the CLI is asked -----------------------------------


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)


def test_the_api_refuses_before_any_pre_flight(tmp_path, stub_program):
    from mnp_web.app import create_app
    from mnp_web.settings import load_settings

    stories = (tmp_path / "stories").resolve()
    stories.mkdir()
    workspace = (tmp_path / "ws").resolve()
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
    )
    with TestClient(app, base_url=BASE) as client:
        for name in ("nul", "a?b", "draft..", "x\x01"):
            body = {
                "command": "generate",
                "options": {"premise": "p", "output": name, "max_cost": 5},
            }
            for route, extra in (("/api/dry-run", {}), ("/api/runs", {"confirm": True})):
                response = client.post(route, json={**body, **extra})
                assert response.status_code == 422, (route, name, response.text)
                assert "output" in response.json()["detail"]
    _reap(workspace, stories)
    runs = [c for c in stub_calls(tmp_path) if c["argv"] and c["argv"][0] == "generate"]
    assert runs == [], "nothing reached mnp-story, not even its pre-flight"
    assert not any(Path(stories).iterdir())
