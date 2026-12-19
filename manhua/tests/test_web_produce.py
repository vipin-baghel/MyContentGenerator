"""The Produce screen's list. PRD 12.5 "Produce", NFR20.

The page says whether `mnp-produce` is installed and who narrates, that the
art is placeholder art until a real image provider exists, and which bundles
under the stories root are ready to produce and which not, with why. (Its
review and start are `test_web_produce_runs.py`.) Ready is production's own check, never a copy:
held here against `mnp_core.models.bundle.load_bundle(require_validated=True)`
on every bundle, so the page and the loader cannot disagree. It starts nothing
and writes nothing, and it is served with `mnp-story` uninstalled.
"""

from __future__ import annotations

import html
import json
import os
import re
import subprocess
import sys
import textwrap
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.conftest import make_script
from tests.test_web_edit import saga, solo, stamp_bundle
from tests.test_web_runs import POLL, _reap, running_job
from tests.test_web_screens import _snapshot, in_progress, malformed, outline_only

from mnp_core.infra.errors import BundleError
from mnp_core.models.bundle import load_bundle
from mnp_web.app import create_app
from mnp_web.library import Library
from mnp_web.routes.produce import PRODUCIBLE, candidates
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
def workspace(tmp_path) -> Path:
    return (tmp_path / "ws").resolve()


class NoCLI(StoryCLI):
    """A page that promises to start nothing is held to it: any call fails."""

    def __init__(self) -> None:
        super().__init__(["never"])

    def schema(self) -> dict:
        raise AssertionError("the Produce screen asked mnp-story for its schema")

    def run(self, args, *, timeout_s=None):
        raise AssertionError(f"the Produce screen ran mnp-story {list(args)}")


@pytest.fixture
def make_client(stories, workspace, stub_program):
    def make(**settings) -> TestClient:
        app = create_app(
            load_settings(stories_root=stories, workspace=workspace, **settings),
            program=stub_program,
            poll_s=POLL,
            stop_grace_s=0.5,
        )
        app.state.story_cli = NoCLI()
        return TestClient(app, base_url=BASE)

    return make


@pytest.fixture
def client(make_client) -> TestClient:
    return make_client()


def words(text: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def _split(body: str) -> tuple[str, str]:
    ready = body.split('id="ready-h"', 1)[1].split('id="not-ready-h"', 1)[0]
    not_ready = body.split('id="not-ready-h"', 1)[1].split('id="later-h"', 1)[0]
    return ready, not_ready


def sections(response) -> tuple[str, str]:
    """`(ready, not ready)`: the page's two lists, as a reader sees them."""
    ready, not_ready = _split(response.text)
    return words(ready), words(not_ready)


def rows(markup: str) -> dict[str, str]:
    """Each row of a list by the bundle path it names, as a reader sees it."""
    out = {}
    for found in re.findall(r"<tr>(.*?)</tr>", markup, re.S):
        rel = re.search(r"<code>([^<]+)</code>", found)
        if rel:
            out[html.unescape(rel.group(1))] = words(found)
    return out


# -- bundles in every state ---------------------------------------------------------------


def _never_validated(root: Path) -> Path:
    path = solo(root, "fresh")
    data = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
    data["validated_at"] = None
    data["manifest_hash"] = None
    (path / "bundle.json").write_text(json.dumps(data), encoding="utf-8")
    old = datetime.now().timestamp() - 300
    os.utime(path / "bundle.json", (old, old))
    return path


def _edited(root: Path) -> Path:
    path = solo(root, "edited")
    data = json.loads((path / "script.json").read_text(encoding="utf-8"))
    data["chapters"][0]["scenes"][2]["narration"] += " Edited by hand, never validated."
    (path / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")
    return path


def _copied(root: Path) -> Path:
    """What `cp -r` leaves: every file newer than the stamp, nothing changed."""
    path = solo(root, "copied")
    now = datetime.now(timezone.utc).timestamp()
    for name in ("script.json", "bundle.json"):
        os.utime(path / name, (now, now))
    return path


@pytest.fixture
def every_state(stories, monkeypatch) -> Path:
    solo(stories)
    stamp_bundle(stories / "warned", make_script(), verdict="pass_with_warnings")
    stamp_bundle(stories / "failed", make_script(), verdict="fail")
    _edited(stories)
    _never_validated(stories)
    _copied(stories)
    saga(stories, second="planned")
    outline_only(stories, monkeypatch)
    in_progress(stories)
    malformed(stories)
    return stories


# -- the page -------------------------------------------------------------------------------


class TestThePage:
    def test_it_says_the_art_is_placeholder_art(self, stories, client) -> None:
        solo(stories)
        page = client.get("/produce")
        assert page.status_code == 200
        text = words(page.text)
        assert "Placeholder art." in text
        assert "starts only once you confirm it" in text

    def test_whether_mnp_produce_is_installed(self, stories, client, produce_program) -> None:
        from mnp_web.producecli import ProduceCLI

        text = words(client.get("/produce").text)
        assert "mnp-produce not installed — install it beside this server" in text
        client.app.state.produce_cli = ProduceCLI(produce_program)
        text = words(client.get("/produce").text)
        assert "mnp-produce installed — narration by mnp-produce's default provider" in text

    def test_an_empty_root_says_so_once(self, client) -> None:
        """spec-4: with no story at all the page said both "No bundle is ready"
        and "Every story ... is ready"."""
        text = words(client.get("/produce").text)
        assert "There is no story under" in text
        assert "is ready." not in text.replace("There is no story under", "")
        assert "Every story under" not in text

    def test_a_review_is_offered_only_with_mnp_produce(
        self, stories, client, produce_program
    ) -> None:
        from mnp_web.producecli import ProduceCLI

        solo(stories)
        assert "/produce/review" not in client.get("/produce").text
        client.app.state.produce_cli = ProduceCLI(produce_program)
        assert 'href="/produce/review?story=solo"' in client.get("/produce").text

    def test_every_screen_links_it(self, stories, client) -> None:
        solo(stories)
        for url in ("/", "/story/solo", "/story/solo/edit"):
            page = client.get(url).text
            assert '<a href="/produce"' in page, url
            assert "(not built)" not in page, "it is built"
        assert 'aria-current="page">Produce' in client.get("/produce").text


class TestReadiness:
    def test_ready_and_not_ready_with_why(self, every_state, client) -> None:
        page = client.get("/produce")
        ready, not_ready = (rows(part) for part in _split(page.text))
        assert sorted(ready) == ["copied", "saga/part_01", "solo", "warned"]
        assert "Ready to produce (4)" in words(page.text)
        expected = {
            "failed": "Its verdict is fail",
            "edited": "script.json was edited after its last validation, so its stamp",
            "fresh": "It was never validated",
            "saga/part_02": "Part 2 has no bundle yet (planned, no prose yet)",
            "draft": "It is an outline",
            "running": "A run has checkpointed here and has not written its bundle yet",
            "broken": "It does not read",
        }
        assert sorted(not_ready) == sorted(expected)
        for rel, why in expected.items():
            assert why in not_ready[rel], (rel, not_ready[rel])

    def test_pass_with_warnings_is_ready_and_says_so(self, stories, client) -> None:
        stamp_bundle(stories / "warned", make_script(), verdict="pass_with_warnings")
        ready, _ = sections(client.get("/produce"))
        assert "Pass with warnings" in ready
        assert "mnp-produce's confirmation states that before anything is spent" in ready

    def test_a_copy_is_ready_and_an_edit_is_not_by_content(self, stories, client) -> None:
        """Staleness is decided by content (PRD 4.5): the clock is only the fast path."""
        _copied(stories)
        _edited(stories)
        ready, not_ready = sections(client.get("/produce"))
        assert "copied" in ready
        assert "edited" in not_ready and "its content is no longer what was validated" in (
            not_ready
        )

    def test_what_is_not_ready_says_the_way_on(self, stories, client) -> None:
        _edited(stories)
        page = client.get("/produce").text
        assert 'href="/story/edited/edit"' in page, "the Edit screen validates it"
        assert "mnp-story validate" in words(page)

    def test_a_run_on_the_story_holds_it(self, stories, workspace, make_client) -> None:
        path = solo(stories)
        with make_client() as client:
            running_job(workspace, "r_busy", bundle=str(path))
            ready, not_ready = sections(client.get("/produce"))
            assert "solo" not in ready
            assert "Run r_busy is running on this story" in not_ready
            assert 'href="/runs/r_busy"' in client.get("/produce").text
        _reap(workspace, stories)

    def test_the_page_decides_as_production_s_loader_does(self, every_state) -> None:
        """Every bundle: ready here exactly when `load_bundle` — production's
        loader, `require_validated=True` — accepts it and `bundle.json`
        records a verdict production takes. Nothing is recomputed."""
        found = candidates(Library(every_state).stories(), {})
        judged = [c for c in found if c.bundle is not None]
        assert len(judged) >= 8
        for item in judged:
            try:
                manifest, _ = load_bundle(item.bundle.path)
                accepted = manifest.gates.quality in PRODUCIBLE
            except BundleError:
                accepted = False
            assert item.ready is accepted, (item.rel, item.why)


class TestNothingHappens:
    def test_it_writes_nothing_and_starts_nothing(
        self, every_state, workspace, client, monkeypatch
    ) -> None:
        def refuse(*args, **kwargs):
            raise AssertionError(f"a process was started: {args[:1]}")

        monkeypatch.setattr(subprocess, "Popen", refuse)
        before = _snapshot(every_state)
        for headers in ({}, {"HX-Request": "true"}):
            assert client.get("/produce", headers=headers).status_code == 200
        assert _snapshot(every_state) == before
        assert not workspace.exists(), "a page view never creates the workspace"

    def test_it_is_a_read(self, client) -> None:
        assert client.post("/produce").status_code == 405


# -- NFR20: served with mnp-story uninstalled -------------------------------------------------

_CHILD = textwrap.dedent(
    """
    import importlib.abc, json, os, subprocess, sys
    from pathlib import Path

    class Uninstalled(importlib.abc.MetaPathFinder):
        # Neither half is importable, as on a machine with only mnp-web.
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in ("mnp_story", "mnp_produce"):
                raise ModuleNotFoundError(f"No module named {name!r}", name=name)
            return None

    sys.meta_path.insert(0, Uninstalled())

    class Refused(subprocess.Popen):
        # A subclass, not a function: asyncio subclasses Popen on import.
        def __init__(self, *args, **kwargs):
            raise AssertionError(f"a process was started: {args[:1]}")

    subprocess.Popen = Refused
    stories, workspace, empty = (Path(a) for a in sys.argv[1:4])
    # No console script beside this interpreter, and none on PATH.
    sys.executable = str(empty / "python.exe")
    os.environ["PATH"] = str(empty)

    from fastapi.testclient import TestClient
    from mnp_web.app import create_app
    from mnp_web.programs import find_program
    from mnp_web.settings import load_settings

    assert find_program("mnp-story") is None and find_program("mnp-produce") is None
    app = create_app(load_settings(stories_root=stories, workspace=workspace))
    client = TestClient(app, base_url="http://127.0.0.1:8080")
    out = {url: [client.get(url).status_code, client.get(url).text]
           for url in ("/", "/produce", "/settings", "/story/solo")}
    out["imported"] = sorted(
        m for m in sys.modules if m.split(".")[0] in ("mnp_story", "mnp_produce")
    )
    print(json.dumps(out))
    """
)


def test_library_produce_and_settings_are_served_with_mnp_story_uninstalled(
    stories, tmp_path
) -> None:
    """NFR20, in a fresh interpreter where neither half can be imported, no
    console script can be found and no process may start."""
    solo(stories)
    _edited(stories)
    empty = tmp_path / "empty"
    empty.mkdir()
    result = subprocess.run(
        [sys.executable, "-c", _CHILD, str(stories), str(tmp_path / "ws"), str(empty)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=empty,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out.pop("imported") == []
    for url, (status, _) in out.items():
        assert status == 200, url
    settings = words(out["/settings"][1])
    assert "mnp-story not installed" in settings
    produce = words(out["/produce"][1])
    assert "mnp-produce not installed" in produce
    assert "mnp-story not installed — this page does not need it" in produce
    ready, not_ready = (
        produce.split("Ready to produce", 1)[1].split("Not ready", 1)[0],
        produce.split("Not ready", 1)[1],
    )
    assert "solo" in ready and "edited" in not_ready
    assert "validating needs mnp-story, which is not installed here" in not_ready
    story = words(out["/story/solo"][1])
    assert "Gate report" in story


def test_published_outputs(make_client, stories):
    client = make_client()
    assert "No production files yet" in client.get("/outputs").text
    output = stories.parent / "projects" / "A & B" / "04_output"
    (output / "chapters").mkdir(parents=True)
    (output / "final_video.mp4").write_bytes(b"movie")
    (output / "chapters/ch_01.mp4").write_bytes(b"chapter")
    (output / "captions.srt").write_bytes(b"captions")
    (output / "private.json").write_bytes(b"private")
    page = client.get("/outputs")
    assert "final_video.mp4" in page.text and "private.json" not in page.text
    selected = client.get(
        "/outputs", params={"project": "A & B", "video": "chapters/ch_01.mp4"}
    )
    url = html.unescape(re.search(r'<video[^>]+src="([^"]+)"', selected.text)[1])
    response = client.get(url, headers={"Range": "bytes=1-3"})
    assert response.status_code == 206 and response.content == b"hap"
    assert "inline" in response.headers["content-disposition"]
    params = {"project": "A & B", "name": "captions.srt"}
    captions = client.get("/outputs/file", params=params)
    assert captions.content == b"captions"
    assert "attachment" in captions.headers["content-disposition"]
    for name in ("private.json", "../run.json", "chapters/../final_video.mp4"):
        assert client.get("/outputs/file", params={**params, "name": name}).status_code == 404
