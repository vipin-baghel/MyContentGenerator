"""The Edit screen. PRD 12.5 "Edit", against the hand-edit workflow of PRD 4.5.

Route tests over bundles written with `mnp_core`'s own writer, driven through
TestClient; `validate` is the stub child (`tests/fixtures/stub_mnp_story.py`),
which re-stamps a real bundle the way the CLI does. One test at the end edits
a copy of a real story and validates it with the installed `mnp-story` — free
and offline — to prove that the result passes and that only the edited
scene's audio is stale.

What is held here:

* the screen lists what `script.json` holds, in order, with ids, cast, titles
  and cliffhangers read-only, and says why a story it will not edit is not
  editable;
* a save changes one field of one scene, written as mnp-story writes it, and
  nothing else in the bundle; a file changed under the page is a 409 with the
  scene's current text; the contract's bounds are its own, read from the model;
* nothing is edited under a run, and no run starts under an edit;
* a cut leaves a gap and respects the contract's floors; the validated copy is
  kept before the first edit, and Discard puts it back unstale;
* Validate is the CLI's, and its answer is shown in words;
* the GETs write nothing, and the POSTs write only `script.json` and
  `.work/edits/`.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.conftest import make_script
from tests.test_web_runs import POLL, _reap, running_job
from tests.test_web_screens import _link, _snapshot, in_progress, malformed, outline_only

from mnp_core.models.bundle import (
    BundleGates,
    BundleManifest,
    BundlePart,
    BundlePlan,
    StoryIndex,
    StoryIndexPart,
    compute_hashes,
    load_bundle,
    validation_problem,
    write_bundle,
)
from mnp_core.models.script import Scene, Script
from mnp_web import edits
from mnp_web.app import create_app
from mnp_web.edits import Bounds, field_bounds, length_bounds
from mnp_web.programs import find_program
from mnp_web.runs import BundleHeld, Conflict
from mnp_web.settings import load_settings

BASE = "http://127.0.0.1:8080"
HX = {"HX-Request": "true", "HX-Target": "scene-0003"}
NEW_LINE = "The lanterns along the quay went out one by one, and the harbour held its breath."


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_") or name in (
            "MNP_STUB_VALIDATE",
            "MNP_STUB_VALIDATE_FAIL",
        ):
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
    """A client over the stub. Not started unless a test enters it, so the
    supervisor's workspace is touched only by what a test does."""

    def make(*, program=None, **settings) -> TestClient:
        app = create_app(
            load_settings(stories_root=stories, workspace=workspace, **settings),
            program=program or stub_program,
            poll_s=POLL,
            stop_grace_s=0.5,
        )
        return TestClient(app, base_url=BASE)

    return make


@pytest.fixture
def client(make_client) -> TestClient:
    return make_client()


# -- bundles ---------------------------------------------------------------------------


def stamp_bundle(
    path: Path,
    script: Script,
    *,
    part: BundlePart | None = None,
    verdict: str = "pass",
    split: bool = True,
) -> Path:
    """A validated bundle, as `mnp_core.models.bundle.write_bundle` writes one."""
    now = datetime.now(timezone.utc) - timedelta(minutes=5)
    hashes = compute_hashes(script)
    if not split:
        hashes = hashes.model_copy(update={"audio": {}, "images": {}})
    manifest = BundleManifest(
        bundle_id=script.bundle_id,
        part=part or BundlePart(),
        generated_by="mnp-story test",
        generated_at=now,
        validated_at=now,
        validator="mnp-story test",
        gates=BundleGates(quality=verdict),
        plan=BundlePlan(**script.plan.model_dump()),
        hashes=hashes,
    )
    write_bundle(path, manifest, script)
    (path / "transcript.txt").write_text(
        "The Fixture\n===========\n\nCH 01\n-----\n\nThe validated text.\n", encoding="utf-8"
    )
    stale = datetime.now().timestamp() - 300
    for name in ("script.json", "bundle.json", "transcript.txt"):
        os.utime(path / name, (stale, stale))
    return path


def solo(root: Path, name: str = "solo", **kw) -> Path:
    """Four chapters of six scenes: 0001-0024."""
    return stamp_bundle(root / name, make_script(), **kw)


def shifted(script: Script, *, chapters: int, scenes: int, bundle_id: str) -> Script:
    """`script` renumbered to continue a story: chapter ids and scene ids moved on."""
    data = script.model_dump(mode="json")
    data["bundle_id"] = bundle_id
    for chapter in data["chapters"]:
        chapter["chapter_id"] = f"ch_{int(chapter['chapter_id'][3:]) + chapters:02d}"
        for scene in chapter["scenes"]:
            scene["scene_id"] = f"{int(scene['scene_id']) + scenes:04d}"
    return Script.model_validate(data)


def saga(root: Path, name: str = "saga", *, second: str = "written") -> Path:
    """A story in two parts, 0001-0024 and 0025-0048, each its own bundle."""
    path = root / name
    first = make_script().model_copy(update={"bundle_id": f"{name}_part_01"})
    later = shifted(make_script(), chapters=4, scenes=24, bundle_id=f"{name}_part_02")
    stamp_bundle(path / "part_01", first, part=BundlePart(number=1, of=2, story_id=name))
    if second == "written":
        stamp_bundle(
            path / "part_02",
            later,
            part=BundlePart(number=2, of=2, story_id=name, prior_scene_ids=["0001-0024"]),
        )
    index = StoryIndex(
        story_id=name,
        title="The Two-Part Fixture",
        premise="premise of the saga",
        parts=[
            StoryIndexPart(
                number=1,
                bundle="part_01",
                status="written",
                chapters=[c.chapter_id for c in first.chapters],
                gates="pass",
            ),
            StoryIndexPart(
                number=2,
                bundle="part_02" if second == "written" else None,
                status=second,
                chapters=[c.chapter_id for c in later.chapters],
                gates="pass" if second == "written" else None,
            ),
        ],
        generated_by="mnp-story test",
        generated_at=datetime.now(timezone.utc),
    )
    (path / "story.json").write_text(index.model_dump_json(indent=2), encoding="utf-8")
    return path


def fingerprint(bundle: Path) -> str:
    return hashlib.sha256((bundle / "script.json").read_bytes()).hexdigest()


def script_data(bundle: Path) -> dict:
    return json.loads((bundle / "script.json").read_text(encoding="utf-8"))


def scene_of(data: dict, scene_id: str) -> dict:
    return next(s for c in data["chapters"] for s in c["scenes"] if s["scene_id"] == scene_id)


def save(client, rel: str, scene_id: str, *, part=None, headers=None, **fields):
    url = f"/story/{rel}/edit/scene/{scene_id}" + (f"?part={part}" if part else "")
    return client.post(url, data=fields, headers=headers or {}, follow_redirects=False)


def cut(client, rel: str, scene_id: str, *, part=None, headers=None, **fields):
    url = f"/story/{rel}/edit/scene/{scene_id}/delete" + (f"?part={part}" if part else "")
    return client.post(url, data=fields, headers=headers or {}, follow_redirects=False)


def words(response) -> str:
    import html

    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", response.text)).split())


def files(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()
    }


def only_script_and_edits_changed(before: dict, after: dict, bundle_rel: str) -> None:
    """Everything but `<bundle>/script.json` and `<bundle>/.work/edits/*` is
    byte-for-byte what it was."""
    allowed = (f"{bundle_rel}/script.json", f"{bundle_rel}/.work/edits/")
    for name in set(before) | set(after):
        if name == allowed[0] or name.startswith(allowed[1]):
            continue
        assert before.get(name) == after.get(name), name


# -- the screen ------------------------------------------------------------------------


class TestTheScreen:
    def test_lists_every_chapter_and_scene_in_array_order(self, stories, client) -> None:
        path = solo(stories)
        page = client.get("/story/solo/edit")
        assert page.status_code == 200
        script = Script.model_validate_json((path / "script.json").read_text(encoding="utf-8"))
        ids = re.findall(
            r'<article class="scene-card[^"]*" id="scene-(\d{4}[a-z]?)"', page.text
        )
        assert ids == [s.scene_id for s in script.scenes]
        chapters = re.findall(r'<section class="chapter-edit" id="(ch_\d+)"', page.text)
        assert chapters == [c.chapter_id for c in script.chapters]
        text = words(page)
        for chapter in script.chapters:
            assert chapter.title in text
            assert chapter.cliffhanger in text

    def test_the_page_edits_scene_text_and_chapter_text_and_links_the_rest(
        self, stories, client
    ) -> None:
        """Ids stay read-only; a scene's cast and a scene added have a page
        of their own, linked from its card."""
        solo(stories)
        page = client.get("/story/solo/edit").text
        names = set(re.findall(r'<(?:textarea|input)[^>]*name="([^"]+)"', page))
        assert names == {
            "narration",
            "image_prompt",
            "sent",
            "fingerprint",
            "confirm",
            "title",
            "cliffhanger",
            "blank",
            "chapter_form",
        }
        assert "In the scene: Noh Kiyan" in page
        assert 'href="/story/solo/edit/scene/0003/cast"' in page
        assert 'href="/story/solo/edit/scene/0003/insert"' in page

    def test_narration_and_prompt_are_editable_with_the_contracts_bounds(
        self, stories, client
    ) -> None:
        solo(stories)
        page = client.get("/story/solo/edit").text
        low, high = length_bounds(Scene, "narration")
        assert (low, high) == (10, 600), "the fixture's contract, read from the model"
        assert f'name="narration" rows="4" required maxlength="{high}"' in page
        p_high = length_bounds(Scene, "image_prompt")[1]
        assert f'name="image_prompt" rows="3" maxlength="{p_high}"' in page

    def test_the_bounds_are_read_from_the_model_never_copied(self, monkeypatch) -> None:
        from annotated_types import MaxLen, MinLen

        info = Scene.model_fields["narration"]
        monkeypatch.setattr(info, "metadata", [MinLen(3), MaxLen(50)])
        assert field_bounds()["narration"] == Bounds(3, 50)

    def test_the_page_carries_the_fingerprint_of_what_it_read(self, stories, client) -> None:
        path = solo(stories)
        page = client.get("/story/solo/edit").text
        assert f'id="edit-fingerprint" name="fingerprint" value="{fingerprint(path)}"' in page
        # Without JavaScript each form sends its own.
        own = f'<noscript><input type="hidden" name="fingerprint" value="{fingerprint(path)}">'
        assert page.count(own) >= 24

    def test_it_says_how_a_scene_added_is_named(self, stories, client) -> None:
        solo(stories)
        text = words(client.get("/story/solo/edit"))
        assert "Adding a scene is not done here" not in text
        assert "the next letter of the one it follows that no scene of this story" in text

    def test_an_unedited_bundle_says_it_is_what_was_validated(self, stories, client) -> None:
        solo(stories)
        text = words(client.get("/story/solo/edit"))
        assert "script.json is what was last validated" in text
        assert "edited since the last validation" not in text

    def test_offered_from_the_library_and_the_story_screen(self, stories, client, monkeypatch):
        solo(stories)
        saga(stories)
        outline_only(stories, monkeypatch)
        in_progress(stories)
        library = client.get("/").text
        assert 'href="/story/solo/edit"' in library
        assert 'href="/story/saga/edit"' in library
        assert 'href="/story/draft/edit"' not in library
        assert 'href="/story/running/edit"' not in library
        assert 'href="/story/solo/edit"' in client.get("/story/solo").text
        assert 'href="/story/saga/edit?part=2"' in client.get("/story/saga?part=2").text

    def test_a_part_address_opens_inside_its_story(self, stories, client) -> None:
        saga(stories)
        response = client.get("/story/saga/part_02/edit", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/story/saga/edit?part=2"

    def test_a_story_folder_named_edit_is_still_the_story_screens(self, stories, client):
        (stories / "drafts").mkdir()
        solo(stories / "drafts", "edit")
        response = client.get("/story/drafts/edit")
        assert response.status_code == 200
        assert "Gate report" in response.text, "the Story screen, not the Edit screen"
        assert client.get("/story/drafts/edit/edit").status_code == 200

    def test_not_a_story_is_404(self, stories, client) -> None:
        solo(stories)
        for url in (
            "/story/nothing/edit",
            "/story/../solo/edit",
            "/story/%2E%2E/%2E%2E/etc/edit",
            "/story/solo%5C..%5Csolo/edit",
        ):
            assert client.get(url).status_code == 404, url


# -- what is not editable --------------------------------------------------------------


def _newer_version(root: Path) -> Path:
    path = solo(root, "future")
    data = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
    data["bundle_version"] = 99
    (path / "bundle.json").write_text(json.dumps(data), encoding="utf-8")
    return path


def _ambiguous(root: Path) -> Path:
    path = saga(root, "both")
    stamp_bundle(path, make_script())
    return path


class TestNotEditable:
    @pytest.mark.parametrize(
        ("make", "rel", "reason"),
        [
            (lambda r, m: in_progress(r), "running", "has not written its bundle yet"),
            (lambda r, m: outline_only(r, m), "draft", "it has no prose yet"),
            (lambda r, m: malformed(r), "broken", "does not read"),
            (lambda r, m: _newer_version(r), "future", "bundle_version 99 is newer"),
            (lambda r, m: _ambiguous(r), "both", "holds two stories"),
            (lambda r, m: saga(r, second="planned"), "saga?part=2", "Part 2 has no bundle"),
        ],
    )
    def test_says_why_and_offers_no_edit(
        self, stories, client, monkeypatch, make, rel, reason
    ) -> None:
        make(stories, monkeypatch)
        story, _, query = rel.partition("?")
        page = client.get(f"/story/{story}/edit" + (f"?{query}" if query else ""))
        assert page.status_code == 200
        text = words(page)
        assert "Not editable here" in text
        assert reason in text
        assert "/edit/scene/" not in page.text

    def test_a_save_to_one_is_refused_and_writes_nothing(
        self, stories, client, monkeypatch
    ) -> None:
        _newer_version(stories)
        before = _snapshot(stories)
        response = save(client, "future", "0003", narration=NEW_LINE, fingerprint="x")
        assert response.status_code == 409
        assert "bundle_version 99 is newer" in words(response)
        assert _snapshot(stories) == before

    def test_with_htmx_the_card_says_why_keeps_the_text_and_offers_no_form(
        self, stories, client
    ) -> None:
        _newer_version(stories)
        response = save(
            client, "future", "0003", headers=HX, narration=NEW_LINE, fingerprint="x"
        )
        assert response.status_code == 409
        assert "bundle_version 99 is newer" in words(response)
        assert "<form" not in response.text
        assert "secret" not in response.text
        assert NEW_LINE in response.text

    def test_a_part_directory_that_is_a_link_is_not_edited(self, stories, client) -> None:
        """Even to a bundle inside the root: the edit would land in another story."""
        path = saga(stories)
        other = solo(stories, "other")
        shutil.rmtree(path / "part_01")
        _link(other, path / "part_01", directory=True)
        before = files(stories)
        page = client.get("/story/saga/edit?part=1")
        # The folder holds another story's single video: by its manifest it is
        # not part one of this story (`find_parts`), so there is no part one
        # to edit. A link to a real part of this story is refused as a link.
        assert "Part 1 has no bundle" in words(page)
        response = save(
            client, "saga", "0003", part=1, narration=NEW_LINE, fingerprint=fingerprint(other)
        )
        assert response.status_code == 409
        assert files(stories) == before

    def test_a_part_directory_linked_to_this_storys_part_is_not_edited(
        self, stories, client
    ) -> None:
        path = saga(stories)
        moved = stories / "elsewhere" / "part_01"
        shutil.copytree(path / "part_01", moved)
        shutil.rmtree(path / "part_01")
        _link(moved, path / "part_01", directory=True)
        before = files(stories)
        page = client.get("/story/saga/edit?part=1")
        assert "is a link" in words(page)
        response = save(
            client, "saga", "0003", part=1, narration=NEW_LINE, fingerprint=fingerprint(moved)
        )
        assert response.status_code == 409
        assert files(stories) == before

    def test_a_script_that_links_out_is_not_read(self, stories, client, tmp_path) -> None:
        secret = tmp_path / "outside.json"
        path = solo(stories)
        secret.write_bytes(
            (path / "script.json").read_bytes().replace(b"Noh Kiyan", b"OUTSIDE-NAME")
        )
        (path / "script.json").unlink()
        try:
            os.symlink(secret, path / "script.json")
        except (OSError, NotImplementedError):
            pytest.skip("cannot create a file link here")
        page = client.get("/story/solo/edit")
        assert "OUTSIDE-NAME" not in page.text
        assert "/edit/scene/" not in page.text


# -- saving a scene --------------------------------------------------------------------


class TestSave:
    def test_changes_one_field_and_writes_it_as_mnp_story_does(self, stories, client):
        path = solo(stories)
        before_data = script_data(path)
        before_files = files(stories)
        response = save(
            client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path)
        )
        assert response.status_code == 303
        after = script_data(path)
        expected = json.loads(json.dumps(before_data))
        scene_of(expected, "0003")["narration"] = NEW_LINE
        assert after == expected, "one field of one scene, and nothing else"
        # Exactly the serialisation mnp-story uses (write_text translates the
        # newline as it does for mnp-story on this platform).
        assert (path / "script.json").read_text(encoding="utf-8") == edits.dumps(expected)
        assert not (path / "script.json.part").exists()
        only_script_and_edits_changed(before_files, files(stories), "solo")

    def test_without_javascript_it_answers_with_the_page(self, stories, client) -> None:
        path = solo(stories)
        response = save(
            client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path)
        )
        assert response.headers["location"] == "/story/solo/edit?saved=0003#scene-0003"
        page = client.get(response.headers["location"])
        assert "Scene 0003 is saved." in words(page)
        assert "1 scene edited since the last validation" in words(page)

    def test_with_htmx_it_swaps_the_card_and_the_status(self, stories, client) -> None:
        path = solo(stories)
        response = save(
            client,
            "solo",
            "0003",
            headers=HX,
            narration=NEW_LINE,
            fingerprint=fingerprint(path),
        )
        assert response.status_code == 200
        assert "<html" not in response.text
        assert response.text.lstrip().startswith('<article class="scene-card edited"')
        assert 'id="edit-status"' in response.text and 'hx-swap-oob="true"' in response.text
        assert f'value="{fingerprint(path)}"' in response.text, "the new fingerprint"
        text = words(response)
        assert "Saved." in text
        assert "1 scene edited since the last validation" in text
        assert (
            "Narration edited since the last validation: its MP3 is re-recorded; "
            "its image is kept." in text
        )

    def test_what_is_typed_is_normalised(self, stories, client) -> None:
        path = solo(stories)
        typed = "  Café lamps burned low,\r\nand the tide came in.  "
        save(client, "solo", "0003", narration=typed, fingerprint=fingerprint(path))
        assert scene_of(script_data(path), "0003")["narration"] == (
            "Café lamps burned low,\nand the tide came in."
        )

    def test_the_same_text_writes_nothing(self, stories, client) -> None:
        path = solo(stories)
        before = _snapshot(stories)
        stored = scene_of(script_data(path), "0003")
        response = save(
            client,
            "solo",
            "0003",
            headers=HX,
            narration=stored["narration"] + "\r\n",
            image_prompt=stored["image_prompt"],
            fingerprint=fingerprint(path),
        )
        assert response.status_code == 200
        assert "Nothing to save" in words(response)
        assert _snapshot(stories) == before

    def test_an_image_prompt_edit_changes_only_the_image(self, stories, client) -> None:
        path = solo(stories)
        prompt = "a lamplighter on a sea wall at dusk, fog, amber light, wide shot"
        response = save(
            client,
            "solo",
            "0005",
            headers=HX,
            image_prompt=prompt,
            fingerprint=fingerprint(path),
        )
        assert scene_of(script_data(path), "0005")["image_prompt"] == prompt
        assert "its image is redrawn; its MP3 is kept" in words(response)
        manifest = BundleManifest.model_validate_json((path / "bundle.json").read_text("utf-8"))
        now = compute_hashes(
            Script.model_validate_json((path / "script.json").read_text("utf-8"))
        )
        assert [s for s in now.audio if now.audio[s] != manifest.hashes.audio[s]] == []
        assert [s for s in now.images if now.images[s] != manifest.hashes.images[s]] == ["0005"]

    def test_a_bundle_stamped_before_the_split_says_it_cannot_tell(self, stories, client):
        path = solo(stories, split=False)
        response = save(
            client,
            "solo",
            "0003",
            headers=HX,
            narration=NEW_LINE,
            fingerprint=fingerprint(path),
        )
        assert "predates per-scene audio and image hashes" in words(response)

    def test_the_story_screen_still_shows_the_validated_text_and_the_staleness(
        self, stories, client
    ) -> None:
        path = solo(stories)
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        story = words(client.get("/story/solo"))
        assert "script.json was edited after its last validation" in story
        assert "validate it from the Edit screen" in story
        assert validation_problem(path, load_bundle(path, require_validated=False)[0])


class TestAFileChangedUnderThePage:
    def _hand_edit(self, path: Path, scene_id: str, text: str) -> None:
        data = script_data(path)
        scene_of(data, scene_id)["narration"] = text
        (path / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

    def test_is_409_with_the_scenes_current_text_and_a_reload(self, stories, client) -> None:
        path = solo(stories)
        read = fingerprint(path)
        self._hand_edit(path, "0003", "Changed by hand in another editor, meanwhile.")
        after_hand = (path / "script.json").read_bytes()
        response = save(client, "solo", "0003", narration=NEW_LINE, fingerprint=read)
        assert response.status_code == 409
        text = words(response)
        assert "script.json has changed since this page read it" in text
        assert "Changed by hand in another editor, meanwhile." in text, "its current text"
        assert NEW_LINE in text, "what was typed is kept"
        assert 'href="/story/solo/edit#scene-0003"' in response.text
        assert (path / "script.json").read_bytes() == after_hand, "nothing saved"

    def test_with_htmx_the_card_says_so_and_the_page_keeps_its_old_fingerprint(
        self, stories, client
    ) -> None:
        path = solo(stories)
        read = fingerprint(path)
        self._hand_edit(path, "0007", "A different scene, changed in another tab.")
        response = save(
            client, "solo", "0003", headers=HX, narration=NEW_LINE, fingerprint=read
        )
        assert response.status_code == 409
        assert "hx-swap-oob" not in response.text, (
            "no fresh fingerprint: a reload is the way on"
        )
        assert NEW_LINE in response.text
        assert "Reload the page" in words(response)

    def test_a_refused_text_on_a_changed_file_is_the_conflict_not_the_bounds(
        self, stories, client
    ) -> None:
        path = solo(stories)
        read = fingerprint(path)
        self._hand_edit(path, "0003", "Changed by hand in another editor, meanwhile.")
        response = save(client, "solo", "0003", narration="", fingerprint=read)
        assert response.status_code == 409

    def test_no_fingerprint_is_refused(self, stories, client) -> None:
        solo(stories)
        before = _snapshot(stories)
        response = save(client, "solo", "0003", narration=NEW_LINE)
        assert response.status_code == 400
        assert "did not say which version" in words(response)
        assert _snapshot(stories) == before


class TestContractBounds:
    @pytest.mark.parametrize(
        ("field", "text", "said"),
        [
            ("narration", "   ", "cannot be empty"),
            ("narration", "Too short", "the contract needs at least 10"),
            ("narration", "x" * 601, "the contract allows at most 600"),
            ("narration", "A line with a \x07 bell in it, quite long.", "control character"),
            ("image_prompt", "too short", "the contract needs at least 20"),
            ("image_prompt", "p" * 501, "the contract allows at most 500"),
        ],
    )
    def test_refused_in_words_with_what_was_typed_kept(
        self, stories, client, field, text, said
    ) -> None:
        path = solo(stories)
        before = _snapshot(stories)
        for headers in ({}, HX):
            response = save(
                client,
                "solo",
                "0003",
                headers=headers,
                fingerprint=fingerprint(path),
                **{field: text},
            )
            assert response.status_code == 422
            assert said in words(response)
            if text.strip():
                assert (
                    text.replace("\x07", "&#7;")[:40] in response.text
                    or text[:40] in response.text
                )
        assert _snapshot(stories) == before

    def test_a_secret_is_never_written(self, stories, client) -> None:
        path = solo(stories)
        before = _snapshot(stories)
        key = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        response = save(
            client,
            "solo",
            "0003",
            narration=f"The ledger read {key} in ink.",
            fingerprint=fingerprint(path),
        )
        assert response.status_code == 422
        assert "looks like a secret" in words(response)
        assert key not in response.text
        assert _snapshot(stories) == before

    def test_a_field_already_holding_a_secret_is_shown_redacted_and_not_editable(
        self, stories, client
    ) -> None:
        path = solo(stories)
        key = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        data = script_data(path)
        scene_of(data, "0004")["narration"] = f"A careful hand wrote {key} on the slate."
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        page = client.get("/story/solo/edit").text
        assert key not in page
        card = page[page.index('id="scene-0004"') :]
        card = card[: card.index("</article>")]
        assert 'name="narration"' not in card
        assert "[REDACTED]" in card
        # The marker is never written back over the text.
        response = save(
            client,
            "solo",
            "0004",
            narration="A careful hand wrote [REDACTED] on the slate.",
            fingerprint=fingerprint(path),
        )
        assert response.status_code == 422
        assert key in scene_of(script_data(path), "0004")["narration"]


# -- runs ------------------------------------------------------------------------------


class TestRuns:
    def test_no_edit_while_a_run_is_active(self, stories, workspace, client) -> None:
        path = solo(stories)
        running_job(workspace, "r_busy", bundle=str(path))
        before = files(stories)
        response = save(
            client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path)
        )
        assert response.status_code == 409
        assert "Run r_busy (generate) is running on this story" in words(response)
        cut_response = cut(client, "solo", "0003", confirm="yes", fingerprint=fingerprint(path))
        assert cut_response.status_code == 409
        validate = client.post("/story/solo/edit/validate")
        assert validate.status_code == 409
        assert files(stories) == before

    def test_a_run_on_the_story_root_holds_every_part(self, stories, workspace, client):
        path = saga(stories)
        running_job(workspace, "r_saga", bundle=str(path))
        part = path / "part_02"
        response = save(
            client, "saga", "0027", part=2, narration=NEW_LINE, fingerprint=fingerprint(part)
        )
        assert response.status_code == 409

    def test_the_page_says_a_run_is_active(self, stories, workspace, make_client) -> None:
        path = solo(stories)
        with make_client() as client:
            running_job(workspace, "r_page", bundle=str(path))
            text = words(client.get("/story/solo/edit"))
            assert "Not editable here" in text
            assert "Run r_page (generate) is running on this story" in text
            assert "Edit the narration" not in words(client.get("/story/solo"))
        _reap(workspace, stories)

    def test_no_run_starts_while_an_edit_holds_the_bundle(self, stories, client) -> None:
        path = solo(stories)
        supervisor = client.app.state.supervisor
        with supervisor.hold(path, "an edit is being saved"):
            with pytest.raises(BundleHeld, match="an edit is being saved"):
                supervisor.submit("generate", ["generate"], bundle=stories / "solo", request={})
            with pytest.raises(BundleHeld):
                supervisor.submit("generate", ["generate"], bundle=stories, request={})
        job = supervisor.submit("generate", ["generate"], bundle=path, request={})
        assert job.status == "queued", "free again once the edit let go"

    def test_a_hold_is_refused_under_a_run(self, stories, workspace, client) -> None:
        path = solo(stories)
        running_job(workspace, "r_held", bundle=str(path))
        with (
            pytest.raises(Conflict),
            client.app.state.supervisor.hold(path, "an edit is being saved"),
        ):
            pass


# -- cutting a scene -------------------------------------------------------------------


class TestCut:
    def test_a_confirmed_cut_removes_the_scene_and_leaves_a_gap(self, stories, client):
        path = solo(stories)
        before = script_data(path)
        before_files = files(stories)
        response = cut(client, "solo", "0003", confirm="yes", fingerprint=fingerprint(path))
        assert response.status_code == 303
        assert response.headers["location"] == "/story/solo/edit?cut=0003"
        after = script_data(path)
        ids = [s["scene_id"] for c in after["chapters"] for s in c["scenes"]]
        assert "0003" not in ids
        assert ids[:3] == ["0001", "0002", "0004"], "the gap stays; nothing renumbered"
        assert after["plan"]["total_scenes"] == before["plan"]["total_scenes"] - 1
        # Everything else in the script is as it was.
        expected = json.loads(json.dumps(before))
        del expected["chapters"][0]["scenes"][2]
        expected["plan"]["total_scenes"] -= 1
        assert after == expected
        only_script_and_edits_changed(before_files, files(stories), "solo")
        page = words(client.get(response.headers["location"]))
        assert "Scene 0003 is cut" in page
        assert "1 scene edited since the last validation (1 cut)" in page

    def test_with_htmx_the_card_says_it_is_cut(self, stories, client) -> None:
        path = solo(stories)
        response = cut(
            client, "solo", "0003", headers=HX, confirm="yes", fingerprint=fingerprint(path)
        )
        assert response.status_code == 200
        assert "Scene 0003 is cut from script.json" in words(response)
        assert 'hx-swap-oob="true"' in response.text

    def test_a_cut_needs_its_confirmation(self, stories, client) -> None:
        path = solo(stories)
        before = _snapshot(stories)
        response = cut(client, "solo", "0003", fingerprint=fingerprint(path))
        assert response.status_code == 422
        assert "needs its confirmation" in words(response)
        assert _snapshot(stories) == before

    def test_a_chapter_at_the_contracts_minimum_keeps_its_scenes(self, stories, client):
        path = stamp_bundle(stories / "lean", make_script(chapter_overrides={1: {"scenes": 5}}))
        before = _snapshot(stories)
        page = client.get("/story/lean/edit").text
        first = page[page.index('id="scene-0001"') :]
        assert "Not cuttable" in first[: first.index("</article>")]
        response = cut(client, "lean", "0001", confirm="yes", fingerprint=fingerprint(path))
        assert response.status_code == 422
        assert "ch_01 has 5 scenes, and the contract needs at least 5" in words(response)
        assert _snapshot(stories) == before

    def test_a_script_at_the_contracts_minimum_keeps_its_scenes(self, stories, client):
        path = stamp_bundle(stories / "short", make_script(chapters=2, scenes_per_chapter=10))
        response = cut(client, "short", "0003", confirm="yes", fingerprint=fingerprint(path))
        assert response.status_code == 422
        assert "This script has 20 scenes, and the contract needs at least 20" in words(
            response
        )

    def test_a_scene_not_in_the_script_is_404(self, stories, client) -> None:
        path = solo(stories)
        response = cut(client, "solo", "0999", confirm="yes", fingerprint=fingerprint(path))
        assert response.status_code == 404


# -- the validated copy, and discarding ------------------------------------------------


class TestDiscard:
    def test_the_validated_script_is_kept_before_the_first_edit(self, stories, client):
        path = solo(stories)
        validated = (path / "script.json").read_bytes()
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        [kept] = (path / ".work" / "edits").iterdir()
        assert re.fullmatch(r"script\.\d{8}T\d{6}Z\.json", kept.name)
        assert kept.read_bytes() == validated
        save(client, "solo", "0004", narration=NEW_LINE, fingerprint=fingerprint(path))
        assert len(list((path / ".work" / "edits").iterdir())) == 1, "only before the first"

    def test_discard_puts_back_the_validated_file_which_is_not_stale(self, stories, client):
        path = solo(stories)
        validated = (path / "script.json").read_bytes()
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        cut(client, "solo", "0005", confirm="yes", fingerprint=fingerprint(path))
        page = words(client.get("/story/solo/edit"))
        assert "2 scenes edited since the last validation (1 cut)" in page
        assert "Discard unvalidated edits" in page
        response = client.post(
            "/story/solo/edit/discard",
            data={"fingerprint": fingerprint(path), "confirm": "yes"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert (path / "script.json").read_bytes() == validated
        manifest, _ = load_bundle(path)  # production's own check: not stale
        assert validation_problem(path, manifest) is None
        page = words(client.get(response.headers["location"]))
        assert "The edits are discarded" in page
        assert "script.json is what was last validated" in page

    def test_discard_needs_its_confirmation_and_the_current_file(self, stories, client):
        path = solo(stories)
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        edited = (path / "script.json").read_bytes()
        unconfirmed = client.post(
            "/story/solo/edit/discard", data={"fingerprint": fingerprint(path)}
        )
        assert unconfirmed.status_code == 422
        stale = client.post(
            "/story/solo/edit/discard", data={"fingerprint": "0" * 64, "confirm": "yes"}
        )
        assert stale.status_code == 409
        assert (path / "script.json").read_bytes() == edited

    def test_edits_made_elsewhere_cannot_be_discarded(self, stories, client) -> None:
        path = solo(stories)
        data = script_data(path)
        scene_of(data, "0003")["narration"] = NEW_LINE
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        page = client.get("/story/solo/edit")
        assert "No copy of the validated script.json is kept here" in words(page)
        assert 'action="/story/solo/edit/discard"' not in page.text
        response = client.post(
            "/story/solo/edit/discard",
            data={"fingerprint": fingerprint(path), "confirm": "yes"},
        )
        assert response.status_code == 409

    def test_the_copies_are_bounded(self, stories, client) -> None:
        path = solo(stories)
        folder = path / ".work" / "edits"
        folder.mkdir(parents=True)
        for day in range(1, 13):
            (folder / f"script.202001{day:02d}T000000Z.json").write_text("{}", encoding="utf-8")
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        kept = sorted(p.name for p in folder.iterdir())
        assert len(kept) == edits.MAX_BACKUPS
        assert "script.20200101T000000Z.json" not in kept, "the oldest go"
        assert edits.undo_copy(stories, path, load_bundle(path, require_validated=False)[0])


# -- validate --------------------------------------------------------------------------


def stub_calls(tmp_path) -> list[list[str]]:
    log = tmp_path / "stub_invocations.jsonl"
    if not log.exists():
        return []
    return [json.loads(line)["argv"] for line in log.read_text(encoding="utf-8").splitlines()]


class TestValidate:
    def test_runs_the_clis_validate_on_the_bundle_and_says_what_it_found(
        self, stories, client, tmp_path
    ) -> None:
        path = solo(stories)
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        response = client.post("/story/solo/edit/validate")
        assert response.status_code == 200
        assert ["validate", str(path), "--json"] in stub_calls(tmp_path)
        text = words(response)
        assert "Pass" in text and "Re-stamped" in text
        assert "1 MP3 to re-record: 0003" in text
        assert "No image to redraw" in text
        # Every gate, in words, from the report the stamp now rests on.
        assert "From validation_report.json, written by mnp-story stub" in text
        assert "No name from the protected list (3 entries)" in text
        assert "Power progression" in text and "Cast size" in text
        # The stamp is current now: the banner is gone, and nothing is stale.
        assert validation_problem(path, load_bundle(path, require_validated=False)[0]) is None
        assert "script.json is what was last validated" in words(client.get("/story/solo/edit"))

    def test_after_a_validation_the_old_copy_is_no_undo(self, stories, client) -> None:
        path = solo(stories)
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        client.post("/story/solo/edit/validate")
        save(client, "solo", "0004", narration=NEW_LINE, fingerprint=fingerprint(path))
        kept = edits.backups(stories, path)
        assert len(kept) == 2, "the newly validated version is kept too"
        response = client.post(
            "/story/solo/edit/discard",
            data={"fingerprint": fingerprint(path), "confirm": "yes"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert scene_of(script_data(path), "0003")["narration"] == NEW_LINE, (
            "back to the last validation, which holds the first edit"
        )

    def test_exit_11_is_a_failed_structural_gate_with_the_bundle_saved(
        self, stories, client
    ) -> None:
        path = solo(stories, "broken_on_purpose")
        save(
            client,
            "broken_on_purpose",
            "0003",
            narration=NEW_LINE,
            fingerprint=fingerprint(path),
        )
        response = client.post("/story/broken_on_purpose/edit/validate")
        assert response.status_code == 200
        text = words(response)
        assert "mnp-story validate exited 11: a structural check failed (escalation)" in text
        assert "The bundle was still re-stamped" in text
        assert "which mnp-produce refuses" in text
        assert "falls back from E (held in ch_01) to F" in text, "the finding, in words"
        manifest = load_bundle(path, require_validated=False)[0]
        assert manifest.gates.quality == "fail"
        assert NEW_LINE in (path / "script.json").read_text(encoding="utf-8")

    def test_plan_drift_and_cuts_are_shown(self, stories, client, tmp_path, monkeypatch):
        solo(stories)
        override = tmp_path / "answer.json"
        override.write_text(
            json.dumps(
                {
                    "plan_drift": [
                        {"field": "total_words", "was": 912, "now": 905},
                        {"field": "estimated_narration_s", "was": 364.8, "now": 362.0},
                    ],
                    "content": {
                        "unchanged": False,
                        "changed_scenes": [],
                        "changed_audio": [],
                        "changed_images": [],
                        "hashes_split": True,
                        "added_scenes": [],
                        "removed_scenes": ["0005"],
                        "changed_variants": [],
                        "style_changed": False,
                    },
                    "not_checked": ["name_collision: no protected-names list was found"],
                    "degraded": True,
                    "verdict": "pass_with_warnings",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("MNP_STUB_VALIDATE", str(override))
        text = words(client.post("/story/solo/edit/validate"))
        assert "Words 912 905" in text
        assert "Narration, estimated 6m 05s 6m 02s" in text
        assert "1 scene cut (0005)" in text and "orphaned" in text
        assert "no protected-names list was found" in text
        assert "a check that did not run is not a check that passed" in text

    def test_a_part_is_validated_on_its_own(self, stories, client, tmp_path) -> None:
        path = saga(stories)
        part = path / "part_02"
        save(client, "saga", "0027", part=2, narration=NEW_LINE, fingerprint=fingerprint(part))
        assert NEW_LINE in (part / "script.json").read_text(encoding="utf-8")
        assert NEW_LINE not in (path / "part_01" / "script.json").read_text(encoding="utf-8")
        response = client.post("/story/saga/edit/validate?part=2")
        assert response.status_code == 200
        assert ["validate", str(part), "--json"] in stub_calls(tmp_path)
        assert "Validate part 2" in words(response)

    def test_a_script_that_fails_the_contract_can_still_be_validated(
        self, stories, client
    ) -> None:
        """A hand cut that left the plan count behind: not edited here, but
        validate is what repairs it, and it is offered."""
        path = solo(stories)
        data = script_data(path)
        del data["chapters"][0]["scenes"][0]
        (path / "script.json").write_text(json.dumps(data), encoding="utf-8")
        page = words(client.get("/story/solo/edit"))
        assert "Not editable here" in page
        assert "Validate this bundle" in page

    def test_without_mnp_story_it_says_so(self, stories, make_client, tmp_path) -> None:
        solo(stories)
        client = make_client(program=[str(tmp_path / "no-such-program")])
        response = client.post("/story/solo/edit/validate")
        assert response.status_code == 503
        assert "not re-stamped" in words(response)


# -- a story in parts ------------------------------------------------------------------


class TestParts:
    def test_one_part_at_a_time(self, stories, client) -> None:
        saga(stories)
        first = client.get("/story/saga/edit").text
        assert 'id="scene-0001"' in first and 'id="scene-0025"' not in first
        second = client.get("/story/saga/edit?part=2").text
        assert 'id="scene-0025"' in second and 'id="scene-0001"' not in second
        assert 'action="/story/saga/edit/scene/0025?part=2"' in second

    def test_a_save_names_its_part(self, stories, client) -> None:
        path = saga(stories)
        before = _snapshot(stories)
        # Part 1's id posted to part 2: not there, so nothing is written.
        response = save(
            client,
            "saga",
            "0003",
            part=2,
            narration=NEW_LINE,
            fingerprint=fingerprint(path / "part_02"),
        )
        assert response.status_code == 404
        # A part the story does not have is not guessed.
        assert save(client, "saga", "0003", part=7, narration=NEW_LINE).status_code == 404
        assert _snapshot(stories) == before


# -- the rule for GETs, and what the POSTs write ---------------------------------------


class TestWhatIsWritten:
    def test_no_get_writes_anything(self, stories, client, monkeypatch) -> None:
        solo(stories)
        saga(stories)
        outline_only(stories, monkeypatch)
        in_progress(stories)
        malformed(stories)
        path = solo(stories, "edited")
        save(client, "edited", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        before = _snapshot(stories)
        for url in (
            "/story/solo/edit",
            "/story/saga/edit",
            "/story/saga/edit?part=2",
            "/story/saga/part_01/edit",
            "/story/draft/edit",
            "/story/running/edit",
            "/story/broken/edit",
            "/story/edited/edit",
            "/story/edited/edit?saved=0003",
        ):
            assert client.get(url).status_code in (200, 303), url
            client.get(url, headers={"HX-Request": "true"})
        assert _snapshot(stories) == before

    def test_the_posts_write_only_the_script_and_the_copies(self, stories, client) -> None:
        path = solo(stories)
        before = files(stories)
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        cut(client, "solo", "0009", confirm="yes", fingerprint=fingerprint(path))
        client.post(
            "/story/solo/edit/discard",
            data={"fingerprint": fingerprint(path), "confirm": "yes"},
        )
        only_script_and_edits_changed(before, files(stories), "solo")
        assert sorted(p.name for p in (path / ".work").iterdir()) == ["edits"]


# -- security --------------------------------------------------------------------------


class TestSecurity:
    def test_another_site_cannot_save(self, stories, client) -> None:
        path = solo(stories)
        before = _snapshot(stories)
        for headers in ({"Sec-Fetch-Site": "cross-site"}, {"Origin": "http://evil.example"}):
            response = save(
                client,
                "solo",
                "0003",
                headers=headers,
                narration=NEW_LINE,
                fingerprint=fingerprint(path),
            )
            assert response.status_code == 403
            assert (
                cut(client, "solo", "0003", headers=headers, confirm="yes").status_code == 403
            )
            assert client.post("/story/solo/edit/validate", headers=headers).status_code == 403
        assert _snapshot(stories) == before

    def test_basic_auth_guards_every_edit(self, stories, make_client) -> None:
        path = solo(stories)
        client = make_client(auth_password="correct-horse")
        before = _snapshot(stories)
        assert client.get("/story/solo/edit").status_code == 401
        assert (
            save(
                client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path)
            ).status_code
            == 401
        )
        assert client.post("/story/solo/edit/validate").status_code == 401
        assert _snapshot(stories) == before
        authed = save(
            client,
            "solo",
            "0003",
            narration=NEW_LINE,
            fingerprint=fingerprint(path),
            headers={"Authorization": "Basic b3BlcmF0b3I6Y29ycmVjdC1ob3JzZQ=="},
        )
        assert authed.status_code == 303

    def test_a_scene_id_is_validated(self, stories, client) -> None:
        path = solo(stories)
        before = _snapshot(stories)
        for scene_id in ("003", "0003A", "0003%2F..", "..", "0003.json"):
            response = save(
                client, "solo", scene_id, narration=NEW_LINE, fingerprint=fingerprint(path)
            )
            assert response.status_code in (404, 405), scene_id
        assert _snapshot(stories) == before

    def test_a_story_path_outside_the_root_is_404(self, stories, client, tmp_path) -> None:
        outside = solo(tmp_path, "outside")
        before = files(tmp_path / "outside")
        for rel in ("..%2Foutside", "%2E%2E/outside", str(outside).replace("\\", "/")):
            response = save(client, rel, "0003", narration=NEW_LINE, fingerprint="x")
            assert response.status_code in (404, 405), rel
        assert files(tmp_path / "outside") == before

    def test_story_text_is_escaped_and_redacted(self, stories, client) -> None:
        path = solo(stories)
        key = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        data = script_data(path)
        data["chapters"][0]["title"] = "<script>alert(1)</script> Title"
        data["characters"][0]["name"] = f"Noh {key[:3]}"
        scene_of(data, "0002")["image_prompt"] = f"a figure at a gate, the sign reads {key}"
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        page = client.get("/story/solo/edit").text
        assert "<script>alert(1)" not in page
        assert "&lt;script&gt;alert(1)&lt;/script&gt; Title" in page
        assert key not in page


# -- against the real mnp-story --------------------------------------------------------

REAL_STORY = Path(__file__).resolve().parents[1] / "stories" / "lamplighter_opus_high"


@pytest.mark.skipif(find_program("mnp-story") is None, reason="mnp-story is not installed")
@pytest.mark.skipif(not REAL_STORY.is_dir(), reason="the real story is not in this checkout")
def test_an_edit_of_a_real_story_validates_with_the_real_cli(
    tmp_path, monkeypatch, workspace
) -> None:
    """Free and offline: a temp copy of a real story's part, edited here and
    validated by the installed mnp-story. The result passes, and of every
    hash the stamp holds, only the edited scene's audio — and its clip,
    which covers both halves — moved; not one image is stale."""
    stories = (tmp_path / "stories").resolve()
    stories.mkdir()
    shutil.copytree(REAL_STORY, stories / "lamplighter")
    part = stories / "lamplighter" / "part_01"
    # A name gate that runs, from a list naming nothing in the story, so the
    # verdict does not depend on whether this machine has a local list.
    names = tmp_path / "names.txt"
    names.write_text("Emberfall Saga\n", encoding="utf-8")
    monkeypatch.setenv("MNP_PROTECTED_NAMES", str(names))

    app = create_app(load_settings(stories_root=stories, workspace=workspace))
    client = TestClient(app, base_url=BASE)

    # Once first, so the stamp carries the split audio and image hashes an
    # older bundle may predate.
    first = client.post("/story/lamplighter/edit/validate?part=1")
    assert first.status_code == 200, words(first)
    stamped = load_bundle(part)[0]
    assert stamped.hashes.audio and stamped.hashes.images

    page = client.get("/story/lamplighter/edit?part=1")
    assert page.status_code == 200
    scene_id = "0003"
    original = scene_of(script_data(part), scene_id)["narration"]
    edited = original.rstrip(".") + ", and nobody on the quay said a word."
    saved = save(
        client, "lamplighter", scene_id, part=1, narration=edited, fingerprint=fingerprint(part)
    )
    assert saved.status_code == 303, words(saved)
    assert "1 scene edited since the last validation" in words(
        client.get("/story/lamplighter/edit?part=1")
    )

    response = client.post("/story/lamplighter/edit/validate?part=1")
    assert response.status_code == 200, words(response)
    text = words(response)
    assert "exited 11" not in text
    assert f"1 MP3 to re-record: {scene_id}" in text
    assert "No image to redraw" in text

    after = load_bundle(part)[0]  # production's own check: validated, current
    assert after.gates.quality == "pass"
    moved = {
        kind: sorted(
            sid
            for sid in getattr(after.hashes, kind)
            if getattr(after.hashes, kind)[sid] != getattr(stamped.hashes, kind).get(sid)
        )
        for kind in ("audio", "images", "scenes")
    }
    assert moved == {"audio": [scene_id], "images": [], "scenes": [scene_id]}
    assert after.hashes.style == stamped.hashes.style
    assert after.hashes.characters == stamped.hashes.characters
    assert scene_of(script_data(part), scene_id)["narration"] == edited
    # The other part and the real story are untouched.
    assert (stories / "lamplighter" / "part_02" / "script.json").read_bytes() == (
        REAL_STORY / "part_02" / "script.json"
    ).read_bytes()


# -- findings of the review of this screen --------------------------------------------
#
# Each class is one finding, named for it, with the failure it reproduced.


def words_of(markup: str) -> str:
    import html

    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def discard_post(client, rel: str, path: Path, **kw):
    return client.post(
        f"/story/{rel}/edit/discard",
        data={"fingerprint": fingerprint(path), "confirm": "yes", **kw},
        follow_redirects=False,
    )


def restore_post(client, rel: str, path: Path, *, part=None):
    url = f"/story/{rel}/edit/restore" + (f"?part={part}" if part else "")
    return client.post(
        url,
        data={"fingerprint": fingerprint(path), "confirm": "yes"},
        follow_redirects=False,
    )


class TestAPlantedPartFileIsNeverWrittenThrough:
    """security-1: a `script.json.part` a tar or a git checkout carried in
    was opened by the first save and written through — a file outside the
    stories root overwritten with the script — and the rename left
    `script.json` itself a link to it."""

    def _victim(self, tmp_path: Path) -> Path:
        victim = tmp_path / "outside" / "victim.txt"
        victim.parent.mkdir(exist_ok=True)
        victim.write_text("the operator's own file", encoding="utf-8")
        return victim

    def test_a_symlink_out_of_the_root_refuses_every_write(
        self, stories, client, tmp_path
    ) -> None:
        path = solo(stories)
        victim = self._victim(tmp_path)
        try:
            os.symlink(victim, path / "script.json.part")
        except (OSError, NotImplementedError):
            pytest.skip("cannot create a file link here")
        page = words(client.get("/story/solo/edit"))
        assert "script.json.part is a link out of the stories root" in page
        before = (path / "script.json").read_bytes()
        fp = fingerprint(path)
        saved = save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fp)
        assert saved.status_code == 409
        assert cut(client, "solo", "0005", confirm="yes", fingerprint=fp).status_code == 409
        assert discard_post(client, "solo", path).status_code == 409
        assert client.post("/story/solo/edit/validate").status_code == 409
        assert victim.read_text(encoding="utf-8") == "the operator's own file"
        assert (path / "script.json").read_bytes() == before
        assert not (path / "script.json").is_symlink()

    def test_a_hard_link_nothing_can_see_is_never_opened(
        self, stories, client, tmp_path
    ) -> None:
        path = solo(stories)
        victim = self._victim(tmp_path)
        try:
            os.link(victim, path / "script.json.part")
        except (OSError, NotImplementedError):
            pytest.skip("cannot create a hard link here")
        saved = save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        assert saved.status_code == 303
        cut(client, "solo", "0005", confirm="yes", fingerprint=fingerprint(path))
        assert discard_post(client, "solo", path).status_code == 303
        assert victim.read_text(encoding="utf-8") == "the operator's own file"
        assert not os.path.samefile(path / "script.json", victim)
        assert (path / "script.json.part").read_text(encoding="utf-8") == (
            "the operator's own file"
        ), "left exactly as it was found"


class TestAPostNeverNamesAPartFolder:
    """security-3: `/story/<story>/part_02/edit/...` read the part as a bundle
    of its own, skipping the refusals the screen makes for a part."""

    @pytest.mark.parametrize("folder", ["partial", "two stories"])
    def test_every_post_to_a_part_folder_is_404_and_writes_nothing(
        self, stories, client, folder
    ) -> None:
        path = saga(stories)
        if folder == "partial":
            index = json.loads((path / "story.json").read_text(encoding="utf-8"))
            index["parts"][1]["status"] = "partial"
            (path / "story.json").write_text(json.dumps(index), encoding="utf-8")
            part, scene = path / "part_02", "0027"
        else:
            stamp_bundle(path, make_script().model_copy(update={"bundle_id": "rootbundle"}))
            part, scene = path / "part_01", "0003"
        rel = f"saga/{part.name}"
        before = _snapshot(stories)
        fp = fingerprint(part)
        body = {"fingerprint": fp, "confirm": "yes"}
        answers = [
            save(client, rel, scene, narration=NEW_LINE, fingerprint=fp),
            cut(client, rel, scene, confirm="yes", fingerprint=fp),
            client.post(f"/story/{rel}/edit/discard", data=body),
            client.post(f"/story/{rel}/edit/restore", data=body),
            client.post(f"/story/{rel}/edit/validate"),
        ]
        assert [a.status_code for a in answers] == [404] * 5
        assert _snapshot(stories) == before


class TestAWriteTheFilesystemRefusesIsSaid:
    """data-4: a read-only or held-open script.json answered a bare 500,
    which HTMX drops without a word."""

    def test_read_only_is_a_409_that_keeps_the_text(self, stories, client) -> None:
        path = solo(stories)
        os.chmod(path / "script.json", 0o444)
        try:
            for headers in ({}, HX):
                response = save(
                    client,
                    "solo",
                    "0003",
                    headers=headers,
                    narration=NEW_LINE,
                    fingerprint=fingerprint(path),
                )
                assert response.status_code == 409, response.text[:300]
                text = words(response)
                assert "script.json could not be written" in text
                assert "nothing was saved" in text
                assert NEW_LINE in response.text, "what was typed is kept"
        finally:
            os.chmod(path / "script.json", 0o644)
        assert NEW_LINE not in (path / "script.json").read_text(encoding="utf-8")

    def test_a_file_held_open_elsewhere_is_the_same_refusal(
        self, stories, client, monkeypatch
    ) -> None:
        from mnp_core.infra import files

        path = solo(stories)

        def held(source, target, **kw):
            raise PermissionError(13, "The process cannot access the file")

        monkeypatch.setattr(files, "replace", held)
        response = cut(client, "solo", "0005", confirm="yes", fingerprint=fingerprint(path))
        assert response.status_code == 409
        assert "nothing was cut" in words(response)
        assert not list(path.glob("script.json.*.part")), "no temporary file is left"

    def test_the_page_says_so_when_a_save_gets_no_answer(self, stories, client) -> None:
        solo(stories)
        page = client.get("/story/solo/edit").text
        assert "/static/edit.js" in page
        script = client.get("/static/edit.js").text
        assert "htmx:responseError" in script and "htmx:sendError" in script


class TestAWriteBetweenTheCheckAndTheRenameIsNotLost:
    """data-5: the fingerprint was checked once, and an editor's save landing
    while the new script was being checked and the copy kept was overwritten
    without a 409 on either side."""

    def test_a_hand_edit_in_the_window_makes_the_save_a_409(
        self, stories, client, monkeypatch
    ) -> None:
        path = solo(stories)
        real = edits._keep_validated

        def meanwhile(root, current):
            real(root, current)
            data = script_data(path)
            scene_of(data, "0009")["narration"] = "An editor saved this while the page saved."
            (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")

        monkeypatch.setattr(edits, "_keep_validated", meanwhile)
        fp = fingerprint(path)
        response = save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fp)
        assert response.status_code == 409
        data = script_data(path)
        assert scene_of(data, "0009")["narration"].startswith("An editor saved this")
        assert scene_of(data, "0003")["narration"] != NEW_LINE


class TestTheCopyJustTakenIsNeverPruned:
    """data-6: ten copies named by a clock that ran ahead sorted after the one
    just taken, which pruning then deleted — and Discard blamed edits "made
    outside this screen"."""

    def test_copies_from_a_clock_ahead_do_not_crowd_out_the_new_one(
        self, stories, client
    ) -> None:
        path = solo(stories)
        folder = path / ".work" / "edits"
        folder.mkdir(parents=True)
        future = datetime.now().timestamp() + 365 * 86400
        for day in range(1, 11):
            data = script_data(path)
            scene_of(data, "0005")["narration"] = f"An older version, number {day}, of it."
            name = folder / f"script.202701{day:02d}T000000Z.json"
            name.write_text(edits.dumps(data), encoding="utf-8")
            os.utime(name, (future + day, future + day))
        validated = (path / "script.json").read_bytes()
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        kept = [p.read_bytes() for p in folder.iterdir()]
        assert validated in kept, "the copy just taken survives"
        page = words(client.get("/story/solo/edit"))
        assert "Discard unvalidated edits" in page
        assert "made outside this screen" not in page
        assert discard_post(client, "solo", path).status_code == 303
        assert (path / "script.json").read_bytes() == validated

    def test_the_first_copy_kept_survives_every_later_session(self, stories, client) -> None:
        """data-2: the ten newest were kept, so after about ten edit sessions
        the screen deleted the copy holding the script as the run wrote it."""
        path = solo(stories)
        original = (path / "script.json").read_bytes()
        for n in range(edits.MAX_BACKUPS + 2):
            save(
                client,
                "solo",
                "0003",
                narration=f"The line as it read in edit session {n}, before validating.",
                fingerprint=fingerprint(path),
            )
            assert client.post("/story/solo/edit/validate").status_code == 200
        kept = [p.read_bytes() for p in (path / ".work" / "edits").iterdir()]
        assert original in kept
        assert len(kept) == edits.MAX_BACKUPS + 1


class TestAfterAFailingValidateTheWayBackIsOnTheScreen:
    """data-2, spec-3: validate stamps whatever it finds, a failing verdict
    included, so a cut a promised answer cited left no Discard, and nothing
    on any page named the copy kept in `.work/edits/`."""

    def test_cut_validate_fail_then_restore_and_validate(
        self, stories, client, monkeypatch
    ) -> None:
        path = solo(stories)
        original = (path / "script.json").read_bytes()
        cut(client, "solo", "0005", confirm="yes", fingerprint=fingerprint(path))
        monkeypatch.setenv("MNP_STUB_VALIDATE_FAIL", "1")
        result = client.post(
            "/story/solo/edit/validate", data={"fingerprint": fingerprint(path)}
        )
        text = words(result)
        assert "exited 11" in text
        assert "Discard no longer offers them back" in text
        assert re.search(r"\.work/edits/script\.\d{8}T\d{6}Z\.json", text)
        assert 'action="/story/solo/edit/restore"' in result.text

        page = client.get("/story/solo/edit")
        assert "Restore the version from before the last edits" in words(page)
        assert discard_post(client, "solo", path).status_code == 409, "nothing to discard"

        monkeypatch.delenv("MNP_STUB_VALIDATE_FAIL")
        restored = restore_post(client, "solo", path)
        assert restored.status_code == 303
        assert (path / "script.json").read_bytes() == original, "the cut scene is back"
        after = words(client.get(restored.headers["location"]))
        assert "back to the version kept before the last edits" in after
        assert "cannot be produced until it is validated" in after
        assert "Discard unvalidated edits" in after, "the restore can be undone"

        assert client.post("/story/solo/edit/validate").status_code == 200
        manifest, _ = load_bundle(path)
        assert manifest.gates.quality == "pass"

    def test_restore_is_refused_over_unvalidated_edits(self, stories, client) -> None:
        path = solo(stories)
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        client.post("/story/solo/edit/validate")
        save(client, "solo", "0004", narration=NEW_LINE, fingerprint=fingerprint(path))
        before = (path / "script.json").read_bytes()
        response = restore_post(client, "solo", path)
        assert response.status_code == 409
        assert "discard them or validate them first" in words(response)
        assert (path / "script.json").read_bytes() == before

    def test_the_help_says_where_discard_ends(self, stories, client) -> None:
        solo(stories)
        page = words(client.get("/story/solo/edit"))
        assert "Discard ends at Validate" in page


class TestACutIsCheckedAgainstTheOtherParts:
    """data-3: a cut in part 1 that part 2's promised answers cite left part 2
    stamped pass and listed ready to produce, while mnp-story now failed it."""

    def test_validating_a_part_says_what_the_other_parts_would_now_be(
        self, stories, client, monkeypatch, tmp_path
    ) -> None:
        path = saga(stories)
        part = path / "part_01"
        cut(client, "saga", "0005", part=1, confirm="yes", fingerprint=fingerprint(part))
        monkeypatch.setenv("MNP_STUB_VALIDATE_PARTS", json.dumps({"part_02": "fail"}))
        response = client.post("/story/saga/edit/validate?part=1")
        assert response.status_code == 200
        text = words(response)
        assert "Part 2: its stamp says Pass, and it would now be Fail (thread_closure)" in text
        assert 'action="/story/saga/edit/validate?part=2"' in response.text
        assert ["validate", str(path), "--dry-run", "--json"] in stub_calls(tmp_path), (
            "free, and re-stamping nothing"
        )
        # Part 2's own files were not touched by the check.
        assert load_bundle(path / "part_02")[0].gates.quality == "pass"

    def test_a_part_whose_earlier_parts_lost_a_scene_says_so(self, stories, client) -> None:
        path = saga(stories)
        part = path / "part_01"
        cut(client, "saga", "0005", part=1, confirm="yes", fingerprint=fingerprint(part))
        client.post("/story/saga/edit/validate?part=1")
        note = "The parts before this one have changed since it was validated"
        assert note in words(client.get("/story/saga/edit?part=2"))
        assert "the parts before it have changed since it was validated" in words(
            client.get("/story/saga")
        )
        produce = words(client.get("/produce"))
        assert "The parts before it have changed since it was validated" in produce

    def test_the_cut_dialog_names_the_answer_a_scene_gives(self, stories, client) -> None:
        """data-2: the dialog warned in general; it now says which promised
        answer — this part's or a later one's — a cut would leave citing a
        scene that is gone, from mnp-story's own view of the record."""
        path = saga(stories)
        record = {
            "threads": {
                "the_blackout": {
                    "label": "the blackout",
                    "status": "closed",
                    "resolved_by_scene_id": "0005",
                }
            }
        }
        (path / "part_02" / "continuity.json").write_text(json.dumps(record), encoding="utf-8")
        page = client.get("/story/saga/edit?part=1").text
        card = page.split('id="scene-0005"', 1)[1].split("</article>", 1)[0]
        assert "is the answer the continuity record gives to the blackout (in part 2)" in (
            words_of(card)
        )
        other = page.split('id="scene-0006"', 1)[1].split("</article>", 1)[0]
        assert "the answer the continuity record gives" not in words_of(other)

    def test_an_answer_both_parts_record_is_named_once(self, stories, client) -> None:
        """A later part's record carries the earlier parts' closures too."""
        path = saga(stories)
        record = {
            "threads": {
                "the_blackout": {
                    "label": "the blackout",
                    "status": "closed",
                    "resolved_by_scene_id": "0005",
                }
            }
        }
        for part in ("part_01", "part_02"):
            (path / part / "continuity.json").write_text(json.dumps(record), encoding="utf-8")
        page = client.get("/story/saga/edit?part=1").text
        card = words_of(page.split('id="scene-0005"', 1)[1].split("</article>", 1)[0])
        assert "is the answer the continuity record gives to the blackout." in card
        assert "(in part 2)" not in card

    def test_the_cut_dialog_names_the_later_parts(self, stories, client) -> None:
        saga(stories)
        first = words(client.get("/story/saga/edit?part=1"))
        assert "Part 2 of this story may cite it too" in first
        assert "may cite it too" not in words(client.get("/story/saga/edit?part=2"))


class TestTheValidateFormCarriesItsFingerprint:
    """spec-6: every form but Validate carried the fingerprint, so a change
    the page never showed was stamped without a word."""

    def test_a_change_the_page_did_not_show_is_said_after_it_is_stamped(
        self, stories, client
    ) -> None:
        path = solo(stories)
        page = client.get("/story/solo/edit").text
        form = page.split('action="/story/solo/edit/validate"', 1)[1].split("</form>", 1)[0]
        shown = re.search(r'name="fingerprint" value="([0-9a-f]{64})"', form).group(1)
        data = script_data(path)
        scene_of(data, "0007")["narration"] = NEW_LINE
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        text = words(client.post("/story/solo/edit/validate", data={"fingerprint": shown}))
        assert "script.json had changed since the Edit screen you validated from" in text
        current = {"fingerprint": fingerprint(path)}
        quiet = words(client.post("/story/solo/edit/validate", data=current))
        assert "had changed since" not in quiet


class TestWhatTheScreenPromises:
    """spec-9, spec-10, spec-12, spec-14, spec-5."""

    def test_an_edit_makes_the_clip_again_too(self, stories, client) -> None:
        solo(stories)
        page = words(client.get("/story/solo/edit"))
        assert "Nothing else is made again" not in page
        assert "Either way the scene's clip is made again" in page

    def test_without_mnp_story_validate_is_not_offered(self, stories, make_client, tmp_path):
        solo(stories)
        client = make_client(program=[str(tmp_path / "no-such-program")])
        page = client.get("/story/solo/edit")
        text = words(page)
        assert "mnp-story is not installed beside this server" in text
        assert 'action="/story/solo/edit/validate"' not in page.text

    def test_a_fail_stamp_is_never_called_producible(self, stories, client) -> None:
        path = solo(stories, "failing", verdict="fail")
        banner = words(client.get("/story/failing/edit"))
        assert "can be produced" not in banner
        assert "That stamp is not one mnp-produce takes" in banner
        save(client, "failing", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        response = discard_post(client, "failing", path)
        text = words(client.get(response.headers["location"]))
        assert "The edits are discarded" in text
        assert "can be produced" not in text

    def test_a_pass_stamp_is(self, stories, client) -> None:
        path = solo(stories)
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        response = discard_post(client, "solo", path)
        text = words(client.get(response.headers["location"]))
        assert "the bundle can be produced as it was" in text

    def test_every_part_tab_is_a_link_that_says_why_in_words(self, stories, client) -> None:
        path = saga(stories)
        index = json.loads((path / "story.json").read_text(encoding="utf-8"))
        index["parts"] = index["parts"][:1]
        (path / "story.json").write_text(json.dumps(index), encoding="utf-8")
        page = client.get("/story/saga/edit")
        tab = re.search(r'<a href="/story/saga/edit\?part=2"[^>]*>(.*?)</a>', page.text, re.S)
        assert tab is not None, "the part is a link"
        assert "not listed in story.json" in tab.group(1)
        assert ">found<" not in page.text
        assert "is not a finished part" in words(client.get("/story/saga/edit?part=2"))

    def test_a_newer_bundle_is_not_offered_validate(self, stories, client) -> None:
        path = solo(stories)
        data = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
        data["bundle_version"] = 2
        (path / "bundle.json").write_text(json.dumps(data), encoding="utf-8")
        page = client.get("/story/solo/edit")
        assert "Validate this bundle" not in page.text
        produce = client.get("/produce")
        assert 'href="/story/solo/edit"' not in produce.text
        assert "written by a newer mnp-story" in words(produce)


class TestStalenessIsToldOneWay:
    """spec-1, spec-2, spec-11."""

    def test_the_story_screen_never_promises_a_stale_bundle(self, stories, client) -> None:
        path = solo(stories)
        assert "ready to read, and to produce" in words(client.get("/story/solo"))
        save(client, "solo", "0003", narration=NEW_LINE, fingerprint=fingerprint(path))
        story = words(client.get("/story/solo"))
        assert "ready to read, and to produce" not in story
        assert "cannot be produced until it is validated again" in story
        report = words(client.get("/story/solo?section=report"))
        assert "ready to read, and to produce" not in report
        assert "This report describes the script as it was last validated" in report

    def test_a_copy_that_reset_its_times_is_not_called_edited(self, stories, client) -> None:
        path = solo(stories)
        # A stamp from before bundle.json sealed itself, copied with `cp -r`:
        # no manifest_hash, and every file newer than the stamp.
        manifest = json.loads((path / "bundle.json").read_text(encoding="utf-8"))
        manifest["manifest_hash"] = None
        (path / "bundle.json").write_text(json.dumps(manifest), encoding="utf-8")
        now = datetime.now(timezone.utc).timestamp()
        os.utime(path / "bundle.json", (now, now))
        for url in ("/", "/story/solo"):
            text = words(client.get(url))
            assert "script.json was edited" not in text, url
            assert "bundle.json is newer than its last validation" in text, url
        edit = words(client.get("/story/solo/edit"))
        assert "bundle.json is newer than its last validation" in edit
        assert "It was stamped before bundle.json sealed itself" in edit
        assert f"mnp-story validate {path}" in edit.replace('"', "")

    def test_a_script_that_does_not_load_is_linked_to_its_repair(self, stories, client) -> None:
        path = solo(stories)
        data = script_data(path)
        del data["chapters"][0]["scenes"][0]
        (path / "script.json").write_text(json.dumps(data), encoding="utf-8")
        for url in ("/", "/story/solo"):
            page = client.get(url)
            assert "validate it from the Edit screen" in words(page), url
            assert 'href="/story/solo/edit"' in page.text, url


class TestTheProtectedNamesList:
    """security-2: children found a list only relative to the server's
    working directory, and mnp-web had no setting for it."""

    def test_the_setting_reaches_every_child(
        self, stories, workspace, stub_program, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.delenv("MNP_PROTECTED_NAMES", raising=False)
        names = tmp_path / "names.txt"
        names.write_text("Emberfall Saga\n", encoding="utf-8")
        settings = load_settings(
            stories_root=stories, workspace=workspace, protected_names=names
        )
        assert settings.protected_names == names.resolve()
        app = create_app(settings, program=stub_program, poll_s=POLL)
        assert app.state.story_cli.env == {"MNP_PROTECTED_NAMES": str(names.resolve())}
        assert app.state.supervisor.settings.child_env == app.state.story_cli.env

    def test_a_setting_that_is_not_a_file_refuses_to_start(
        self, stories, workspace, tmp_path
    ) -> None:
        from mnp_core.infra.errors import ConfigError

        settings = load_settings(
            stories_root=stories, workspace=workspace, protected_names=tmp_path / "none.txt"
        )
        with pytest.raises(ConfigError, match="protected_names"):
            settings.check()

    def test_the_edit_screen_says_whether_one_is_configured_never_where(
        self, stories, make_client, tmp_path, monkeypatch
    ) -> None:
        monkeypatch.delenv("MNP_PROTECTED_NAMES", raising=False)
        solo(stories)
        bare = words(make_client().get("/story/solo/edit"))
        assert "No protected-names list is configured for this server" in bare
        names = tmp_path / "secret-list-location.txt"
        names.write_text("Emberfall Saga\n", encoding="utf-8")
        page = make_client(protected_names=names).get("/story/solo/edit")
        assert "configured for this server" in words(page)
        assert "secret-list-location" not in page.text
