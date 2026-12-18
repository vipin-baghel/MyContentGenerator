"""Why a stamp is stale reads the same on the verdict and on the transcript tab. PRD 12.5.

The Library and the Story screen's banner already gave `library.stale_reason`
(a `cp -r` copy is "bundle.json is newer than its last validation"), but the
Story screen's verdict sentence said "It has changed since" and the
transcript tab "script.json was edited after the last validation" for every
stale bundle — a copy whose script nobody touched included.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_screens import InProcessCLI, _edit_by_hand, single, words

from mnp_web import reports
from mnp_web.app import create_app
from mnp_web.library import Library, stale_reason
from mnp_web.settings import load_settings

BASE = "http://127.0.0.1:8080"


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_"):
            monkeypatch.delenv(name)


@pytest.fixture
def stories(tmp_path) -> Path:
    root = (tmp_path / "stories").resolve()
    root.mkdir()
    return root


@pytest.fixture
def client(stories, tmp_path, story_schema) -> TestClient:
    app = create_app(load_settings(stories_root=stories, workspace=tmp_path / "ws"))
    app.state.story_cli = InProcessCLI(story_schema)
    return TestClient(app, base_url=BASE)


def _newer(path: Path) -> None:
    later = time.time() + 30
    os.utime(path, (later, later))


def copied_before_the_seal(path: Path) -> None:
    """A stamp from before bundle.json sealed itself, copied with `cp -r`."""
    manifest = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
    manifest["manifest_hash"] = None
    (path / "bundle.json").write_text(json.dumps(manifest), encoding="utf-8")
    _newer(path / "bundle.json")


def manifest_changed(path: Path) -> None:
    """A sealed bundle.json changed since, its script untouched."""
    manifest = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
    manifest["validator"] = "someone else"
    (path / "bundle.json").write_text(json.dumps(manifest), encoding="utf-8")
    _newer(path / "bundle.json")


def kind(stories: Path, path: Path) -> str:
    why = stale_reason(Library(stories).story(path).bundles[0])
    assert why is not None
    return why.kind


class TestACopyThatResetItsTimes:
    def test_the_verdict_does_not_say_it_changed(self, stories, client):
        path = single(stories)
        copied_before_the_seal(path)
        assert kind(stories, path) == "unsealed"
        story = words(client.get("/story/solo"))
        assert "It has changed since" not in story
        assert "Its bundle.json is newer than that validation" in story
        assert "cannot be produced until it is validated again" in story

    def test_the_transcript_tab_does_not_blame_the_script(self, stories, client):
        path = single(stories)
        copied_before_the_seal(path)
        tab = words(client.get("/story/solo?section=transcript"))
        assert "script.json was edited" not in tab
        assert "bundle.json is newer than its last validation" in tab
        assert "cannot be produced until it is validated again" in tab

    def test_the_gate_report_says_the_same(self, stories, client):
        path = single(stories)
        copied_before_the_seal(path)
        report = words(client.get("/story/solo?section=report"))
        assert "It has changed since" not in report
        assert "Its bundle.json is newer than that validation" in report


class TestAChangedManifest:
    def test_every_account_names_bundle_json(self, stories, client):
        path = single(stories)
        manifest_changed(path)
        assert kind(stories, path) == "manifest"
        story = words(client.get("/story/solo"))
        assert "Its bundle.json has changed since" in story
        assert "It has changed since" not in story
        tab = words(client.get("/story/solo?section=transcript"))
        assert "bundle.json was changed after its last validation" in tab
        assert "script.json was edited" not in tab


class TestAnEditedScript:
    def test_is_still_said_to_be_edited(self, stories, client):
        path = single(stories)
        _edit_by_hand(path)
        _newer(path / "script.json")
        assert kind(stories, path) == "script"
        story = words(client.get("/story/solo"))
        assert "It has changed since, so it cannot be produced until it is validated again" in (
            story
        )
        tab = words(client.get("/story/solo?section=transcript"))
        assert "script.json was edited after its last validation" in tab
        assert "may not match the script until it is re-checked" in tab


@pytest.mark.parametrize("why", [None, "script", "manifest", "unsealed", "never", "missing"])
@pytest.mark.parametrize("verdict", ["pass", "pass_with_warnings", "fail"])
def test_no_stale_sentence_promises_production(verdict, why):
    sentence = reports.verdict_sentence(verdict, stale=True, why=why)
    assert "can be produced" not in sentence
    assert "ready to read, and to produce" not in sentence
    assert ("validated again" in sentence) == (why != "never")
