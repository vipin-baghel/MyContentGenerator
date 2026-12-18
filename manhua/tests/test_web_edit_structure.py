"""The Edit screen's hand edits beyond a line of text. PRD 4.5 ("fix a line,
rename a character, cut a scene"), PRD 12.5 "Edit".

* **A scene added** after any scene: its id the next letter suffix of the one it
  follows that no scene of the story holds or has held — in this script, the
  stamp, a kept copy, another part, the earlier parts a manifest records, or a
  promised answer's citation — placed by array position, `plan.total_scenes`
  following it, its text and cast the operator's.
* **A chapter's title and cliffhanger**, within the contract's bounds; a blank
  cliffhanger the chapter owes is asked about first, with what validate will
  then report.
* **A scene's cast**, from the script's characters, each in a look the contract
  allows at that chapter (`Character.variants_at`), defaulting to what the scene
  names or, for someone new to it, to the look the nearest earlier scene draws
  them in — a copy.

Every one goes through the Edit screen's one safe write: the fingerprint (409),
the contract's own bounds, the whole result checked against `Script`, the
validated copy kept, Discard and Restore, and `Supervisor.hold`.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.conftest import APPEARANCE, APPEARANCE_ALT, make_script
from tests.test_web_edit import (
    BASE,
    HX,
    NEW_LINE,
    discard_post,
    files,
    fingerprint,
    only_script_and_edits_changed,
    restore_post,
    saga,
    scene_of,
    script_data,
    solo,
    stamp_bundle,
    stub_calls,
    words,
)
from tests.test_web_runs import POLL, _reap, running_job
from tests.test_web_screens import _snapshot

from mnp_core.models.bundle import (
    BundleManifest,
    BundlePart,
    compute_hashes,
    load_bundle,
    validation_problem,
)
from mnp_core.models.script import Chapter, Character, Script
from mnp_web import edits
from mnp_web.app import create_app
from mnp_web.runs import BundleHeld
from mnp_web.settings import load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        if name.startswith("MNP_WEB_") or name.startswith("MNP_STUB_VALIDATE"):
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
def client(stories, workspace, stub_program) -> TestClient:
    """A client over the stub, never started: the supervisor's workspace is
    touched only by what a test does."""
    app = create_app(
        load_settings(stories_root=stories, workspace=workspace),
        program=stub_program,
        poll_s=POLL,
        stop_grace_s=0.5,
    )
    return TestClient(app, base_url=BASE)


PROMPT = "a lamplighter on a sea wall at dusk, fog, amber light, wide shot"
SCARRED = (
    "Late-teens man, lean and wiry, messy jet-black hair over dark grey eyes, pale "
    "skin, a raw burn scar across the left jaw, worn black jacket with a frayed "
    "collar over a grey shirt and scuffed boots."
)


def looks_script(bundle_id: str = "looksbundle_0001") -> Script:
    """`make_script` with looks: Noh Kiyan v1 from ch_01 and v2 (a burn scar)
    from ch_03, every scene drawing him in the look begun by its chapter;
    Seo Danbi with v1 only, in no scene."""
    data = make_script().model_dump(mode="json")
    data["bundle_id"] = bundle_id
    data["characters"][0]["variants"] = [
        {"variant_id": "v1", "from_chapter": "ch_01", "appearance": APPEARANCE},
        {
            "variant_id": "v2",
            "from_chapter": "ch_03",
            "appearance": SCARRED,
            "appearance_delta": "a raw burn scar across the left jaw",
        },
    ]
    data["characters"][1]["variants"] = [
        {"variant_id": "v1", "from_chapter": "ch_01", "appearance": APPEARANCE_ALT}
    ]
    for chapter in data["chapters"]:
        for scene in chapter["scenes"]:
            scene["character_variants"] = {
                "noh_kiyan": "v2" if chapter["chapter_id"] >= "ch_03" else "v1"
            }
    return Script.model_validate(data)


def looks(root: Path, name: str = "looks") -> Path:
    return stamp_bundle(root / name, looks_script())


def post(client, rel: str, action: str, *, part=None, headers=None, **data):
    url = f"/story/{rel}/edit/{action}" + (f"?part={part}" if part else "")
    return client.post(url, data=data, headers=headers or {}, follow_redirects=False)


def add(client, rel: str, after: str, *, part=None, fp=None, path=None, **data):
    data.setdefault("narration", NEW_LINE)
    data.setdefault("image_prompt", PROMPT)
    if fp is None and path is not None:
        fp = fingerprint(path)
    return post(client, rel, f"scene/{after}/insert", part=part, fingerprint=fp, **data)


def ids_of(data: dict) -> list[str]:
    return [s["scene_id"] for c in data["chapters"] for s in c["scenes"]]


def chapter_ids(data: dict, chapter: int) -> list[str]:
    return [s["scene_id"] for s in data["chapters"][chapter]["scenes"]]


# -- a scene added ---------------------------------------------------------------------


class TestAddAScene:
    def test_the_form_names_the_id_it_will_get_and_its_neighbours(self, stories, client):
        looks(stories)
        page = client.get("/story/looks/edit/scene/0003/insert")
        assert page.status_code == 200
        text = words(page)
        assert "Add a scene after 0003" in text
        assert "The new scene will be 0003a" in text
        assert "It goes between this scene and 0004" in text
        assert 'name="narration"' in page.text and 'name="image_prompt"' in page.text
        # Every character is offered, none ticked: the cast is the operator's.
        assert 'name="cast" value="noh_kiyan">' in page.text
        assert 'name="cast" value="seo_danbi">' in page.text

    def test_it_is_added_after_its_scene_and_nothing_else_moves(self, stories, client):
        path = looks(stories)
        before = script_data(path)
        before_files = files(stories)
        response = add(
            client, "looks", "0003", path=path, cast=["noh_kiyan"], looks=["noh_kiyan=v1"]
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/story/looks/edit?added=0003a#scene-0003a"
        after = script_data(path)
        expected = json.loads(json.dumps(before))
        expected["chapters"][0]["scenes"].insert(
            3,
            {
                "scene_id": "0003a",
                "narration": NEW_LINE,
                "image_prompt": PROMPT,
                "characters_in_scene": ["noh_kiyan"],
                "character_variants": {"noh_kiyan": "v1"},
                "beat_index": 0,
            },
        )
        expected["plan"]["total_scenes"] += 1
        assert after == expected, "one scene added, the plan's count with it, nothing else"
        assert (path / "script.json").read_text(encoding="utf-8") == edits.dumps(expected)
        only_script_and_edits_changed(before_files, files(stories), "looks")
        page = words(client.get(response.headers["location"]))
        assert "Scene 0003a is added" in page
        assert "1 scene edited since the last validation (1 added)" in page
        assert "New since the last validation" in page

    def test_the_next_one_takes_the_next_letter_by_position(self, stories, client):
        path = solo(stories)
        add(client, "solo", "0003", path=path)
        add(client, "solo", "0003", path=path)
        add(client, "solo", "0003a", path=path)
        assert chapter_ids(script_data(path), 0)[:7] == [
            "0001",
            "0002",
            "0003",
            "0003b",
            "0003a",
            "0003c",
            "0004",
        ], "0003b right after 0003, 0003c right after 0003a: ids are identities, order position"

    def test_an_id_cut_and_validated_is_never_given_again(self, stories, client):
        """The gap stays: the copy kept before the cut still names it."""
        path = solo(stories)
        add(client, "solo", "0003", path=path)
        assert client.post("/story/solo/edit/validate").status_code == 200
        post(client, "solo", "scene/0003a/delete", confirm="yes", fingerprint=fingerprint(path))
        assert client.post("/story/solo/edit/validate").status_code == 200
        manifest = BundleManifest.model_validate_json((path / "bundle.json").read_text("utf-8"))
        assert "0003a" not in manifest.hashes.scenes, "gone from the script and the stamp"
        add(client, "solo", "0003", path=path)
        assert "0003a" not in ids_of(script_data(path))
        assert "0003b" in ids_of(script_data(path))

    def test_an_id_a_promised_answer_cites_is_not_taken(self, stories, client):
        """A closure citing a scene cut by hand: the one trace of its id."""
        path = solo(stories)
        record = {
            "threads": {
                "the_blackout": {
                    "label": "the blackout",
                    "status": "closed",
                    "resolved_by_scene_id": "0005a",
                }
            }
        }
        (path / "continuity.json").write_text(json.dumps(record), encoding="utf-8")
        page = words(client.get("/story/solo/edit/scene/0005/insert"))
        assert "The new scene will be 0005b" in page
        add(client, "solo", "0005", path=path)
        assert "0005b" in ids_of(script_data(path)) and "0005a" not in ids_of(script_data(path))

    def test_an_id_another_part_holds_is_not_taken(self, stories, client):
        """Parts share one sequence of scene ids."""
        story = saga(stories)
        later = story / "part_02"
        data = script_data(later)
        data["chapters"][0]["scenes"][0]["scene_id"] = "0024a"
        (later / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        first = story / "part_01"
        add(client, "saga", "0024", part=1, path=first)
        assert chapter_ids(script_data(first), 3)[-1] == "0024b"

    def test_an_id_an_earlier_parts_record_names_is_not_taken(self, stories, client):
        """`prior_scene_ids`: what a part copied alone knows of its siblings."""
        story = saga(stories)
        manifest = json.loads((story / "part_02" / "bundle.json").read_text("utf-8"))
        manifest["part"]["prior_scene_ids"] = ["0001-0024", "0024a"]
        (story / "part_02" / "bundle.json").write_text(json.dumps(manifest), "utf-8")
        first = story / "part_01"
        add(client, "saga", "0024", part=1, path=first)
        assert "0024b" in ids_of(script_data(first))

    def test_every_letter_taken_is_refused_in_words(self, stories, client):
        data = make_script(chapter_overrides={1: {"scenes": 30}}).model_dump(mode="json")
        scenes = data["chapters"][0]["scenes"]
        for i, letter in enumerate("abcdefghijklmnopqrstuvwxyz"):
            scenes[3 + i]["scene_id"] = f"0003{letter}"
        path = stamp_bundle(stories / "full", Script.model_validate(data))
        before = _snapshot(stories)
        response = add(client, "full", "0003", path=path)
        assert response.status_code == 422
        assert "Every letter after 0003" in words(response)
        assert "an id is never reused" in words(response)
        assert _snapshot(stories) == before
        assert "Every letter after 0003" in words(
            client.get("/story/full/edit/scene/0003/insert")
        )

    @pytest.mark.parametrize(
        ("fields", "said"),
        [
            ({"narration": "Too short"}, "the contract needs at least 10"),
            ({"narration": "   "}, "The narration cannot be empty"),
            ({"image_prompt": "short"}, "the contract needs at least 20"),
            ({"image_prompt": "p" * 501}, "the contract allows at most 500"),
            ({"cast": ["nobody_here"]}, "nobody_here is not in this script's cast"),
        ],
    )
    def test_the_contracts_bounds_refuse_with_what_was_typed_kept(
        self, stories, client, fields, said
    ):
        path = looks(stories)
        before = _snapshot(stories)
        response = add(client, "looks", "0003", path=path, **fields)
        assert response.status_code == 422
        assert said in words(response)
        typed = fields.get("narration") or fields.get("image_prompt")
        if typed and typed.strip():
            assert typed[:40] in response.text, "what was typed is kept"
        assert _snapshot(stories) == before

    def test_more_than_the_contract_lets_a_scene_name_is_refused(self, stories, client):
        cast = [
            Character(
                character_id=f"member_{n}",
                name=f"Member Number{n}",
                tier="minor",
                appearance=APPEARANCE,
                identity_cue=f"member {n} of the watch",
            )
            for n in range(6)
        ]
        data = make_script().model_dump(mode="json")
        data["characters"] = [c.model_dump(mode="json") for c in cast]
        for chapter in data["chapters"]:
            for scene in chapter["scenes"]:
                scene["characters_in_scene"] = ["member_0"]
        path = stamp_bundle(stories / "crowd", Script.model_validate(data))
        response = add(
            client, "crowd", "0003", path=path, cast=[f"member_{n}" for n in range(5)]
        )
        assert response.status_code == 422
        assert "the contract lets a scene name at most 4" in words(response)

    def test_a_look_before_its_chapter_is_refused(self, stories, client):
        path = looks(stories)
        before = _snapshot(stories)
        response = add(
            client, "looks", "0003", path=path, cast=["noh_kiyan"], looks=["noh_kiyan=v2"]
        )
        assert response.status_code == 422
        assert "look v2 begins at ch_03, after ch_01" in words(response)
        assert _snapshot(stories) == before

    def test_a_full_chapter_takes_no_more(self, stories, client):
        top = edits.most_scenes_per_chapter()
        assert top == 120, "the contract's own ceiling, read from the model"
        path = stamp_bundle(
            stories / "long", make_script(chapter_overrides={1: {"scenes": top}})
        )
        page = client.get("/story/long/edit").text
        card = page[page.index('id="scene-0003"') :]
        assert "/edit/scene/0003/insert" not in card[: card.index("</article>")]
        response = add(client, "long", "0003", path=path)
        assert response.status_code == 422
        assert f"ch_01 has {top} scenes, the most the contract allows" in words(response)

    def test_a_file_changed_under_the_form_is_409_and_stays_refused(self, stories, client):
        path = looks(stories)
        read = fingerprint(path)
        data = script_data(path)
        scene_of(data, "0009")["narration"] = "Changed in an editor while the form was open."
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        changed = (path / "script.json").read_bytes()
        response = add(client, "looks", "0003", fp=read, narration=NEW_LINE)
        assert response.status_code == 409
        text = words(response)
        assert "script.json has changed since this page read it" in text
        assert "nothing was added" in text
        assert NEW_LINE in text, "what was typed is kept"
        assert f'name="fingerprint" value="{read}"' in response.text, "the page's own, still"
        assert add(client, "looks", "0003", fp=read).status_code == 409, "and again"
        assert (path / "script.json").read_bytes() == changed

    def test_no_fingerprint_is_refused(self, stories, client):
        looks(stories)
        before = _snapshot(stories)
        response = add(client, "looks", "0003", fp="")
        assert response.status_code == 400
        assert _snapshot(stories) == before

    def test_nothing_is_added_under_a_run(self, stories, workspace, client):
        path = looks(stories)
        running_job(workspace, "r_busy", bundle=str(path))
        before = files(stories)
        response = add(client, "looks", "0003", path=path)
        assert response.status_code == 409
        assert "Run r_busy (generate) is running on this story" in words(response)
        assert files(stories) == before

    def test_the_form_says_a_run_is_active(self, stories, workspace, client):
        path = looks(stories)
        with client:
            running_job(workspace, "r_page", bundle=str(path))
            for form in ("insert", "cast"):
                page = client.get(f"/story/looks/edit/scene/0003/{form}")
                assert "Run r_page (generate) is running on this story" in words(page)
                assert 'name="cast"' not in page.text, "no form"
        _reap(workspace, stories)

    def test_it_holds_the_bundle_against_a_run_while_it_writes(
        self, stories, client, monkeypatch
    ):
        path = looks(stories)
        supervisor = client.app.state.supervisor
        seen = []
        real = edits._commit

        def during(root, bundle, current, content, *, outcome):
            with pytest.raises(BundleHeld, match="a scene is being added"):
                supervisor.submit("generate", ["generate"], bundle=path, request={})
            seen.append(outcome)
            return real(root, bundle, current, content, outcome=outcome)

        monkeypatch.setattr(edits, "_commit", during)
        assert add(client, "looks", "0003", path=path).status_code == 303
        assert seen == ["nothing was added"]

    def test_discard_takes_it_back_and_restore_brings_it_again(self, stories, client):
        path = looks(stories)
        validated = (path / "script.json").read_bytes()
        add(client, "looks", "0003", path=path)
        assert discard_post(client, "looks", path).status_code == 303
        assert (path / "script.json").read_bytes() == validated
        assert validation_problem(path, load_bundle(path)[0]) is None
        add(client, "looks", "0003", path=path)
        added = (path / "script.json").read_bytes()
        assert client.post("/story/looks/edit/validate").status_code == 200
        assert restore_post(client, "looks", path).status_code == 303
        assert "0003a" not in ids_of(script_data(path)), "back to before the add"
        assert discard_post(client, "looks", path).status_code == 303
        assert json.loads((path / "script.json").read_bytes()) == json.loads(added)

    def test_validate_says_what_production_makes_for_it(self, stories, client, tmp_path):
        path = looks(stories)
        add(client, "looks", "0003", path=path, cast=["noh_kiyan"], looks=["noh_kiyan=v1"])
        response = client.post("/story/looks/edit/validate")
        assert response.status_code == 200
        assert ["validate", str(path), "--json"] in stub_calls(tmp_path)
        assert "1 scene added (0003a): a new MP3, image and clip each" in words(response)
        assert load_bundle(path)[0].hashes.scenes.get("0003a")

    def test_a_part_is_added_to_by_its_own_part(self, stories, client):
        story = saga(stories)
        later = story / "part_02"
        response = add(client, "saga", "0030", part=2, path=later)
        assert response.status_code == 303
        assert response.headers["location"] == "/story/saga/edit?part=2&added=0030a#scene-0030a"
        assert "0030a" in ids_of(script_data(later))
        assert "0030a" not in ids_of(script_data(story / "part_01"))
        before = _snapshot(stories)
        assert add(client, "saga", "0003", part=2, path=later).status_code == 404
        assert _snapshot(stories) == before

    def test_a_part_folders_address_redirects_and_a_bad_id_is_404(self, stories, client):
        saga(stories)
        found = client.get("/story/saga/part_02/edit/scene/0030/insert", follow_redirects=False)
        assert found.status_code == 303
        assert found.headers["location"] == "/story/saga/edit/scene/0030/insert?part=2"
        for bad in ("003", "0003A", "..", "9999"):
            assert client.get(f"/story/saga/edit/scene/{bad}/insert").status_code in (404, 405)


# -- a chapter's title and cliffhanger -------------------------------------------------


def save_chapter(
    client, rel: str, chapter: str, path: Path, *, part=None, headers=None, **data
):
    """As the screen's form sends it: both fields, what is not given as the
    file holds it, and `chapter_form` saying both were sent."""
    held = next(c for c in script_data(path)["chapters"] if c["chapter_id"] == chapter)
    data.setdefault("fingerprint", fingerprint(path))
    data.setdefault("title", held["title"])
    data.setdefault("cliffhanger", held.get("cliffhanger") or "")
    data.setdefault("chapter_form", "1")
    return post(client, rel, f"chapter/{chapter}", part=part, headers=headers, **data)


class TestChapterText:
    def test_a_title_is_saved_and_nothing_else_moves(self, stories, client):
        path = solo(stories)
        before = script_data(path)
        before_files = files(stories)
        response = save_chapter(
            client,
            "solo",
            "ch_02",
            path,
            title="The Quay at Low Tide",
            cliffhanger=before["chapters"][1]["cliffhanger"],
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/story/solo/edit?chapter=ch_02#ch_02"
        expected = json.loads(json.dumps(before))
        expected["chapters"][1]["title"] = "The Quay at Low Tide"
        assert script_data(path) == expected
        only_script_and_edits_changed(before_files, files(stories), "solo")
        page = words(client.get(response.headers["location"]))
        assert "The title and cliffhanger of ch_02 are saved" in page
        assert "The title or cliffhanger of ch_02 edited since the last validation" in page
        manifest = load_bundle(path, require_validated=False)[0]
        now = compute_hashes(Script.model_validate(script_data(path)))
        assert now.scenes == manifest.hashes.scenes, "no scene's MP3 or image is stale"

    def test_with_htmx_the_heading_and_the_status_are_swapped(self, stories, client):
        path = solo(stories)
        response = save_chapter(
            client,
            "solo",
            "ch_02",
            path,
            headers={"HX-Request": "true"},
            title="The Quay at Low Tide",
            cliffhanger="The lamps go out all at once",
        )
        assert response.status_code == 200
        assert response.text.lstrip().startswith('<div class="chapter-head" id="head-ch_02"')
        assert 'hx-swap-oob="true"' in response.text
        assert f'value="{fingerprint(path)}"' in response.text, "the new fingerprint"
        assert "Saved." in words(response)

    @pytest.mark.parametrize(
        ("fields", "said"),
        [
            ({"title": "  "}, "The title cannot be empty"),
            ({"title": "Ab"}, "the contract needs at least 3"),
            ({"title": "t" * 201}, "the contract allows at most 200"),
            ({"title": "Two\nlines"}, "The title is one line"),
            ({"cliffhanger": "c" * 401}, "the contract allows at most 400"),
            ({"cliffhanger": "A hook with a \x07 bell in it"}, "control character"),
        ],
    )
    def test_the_contracts_bounds(self, stories, client, fields, said):
        path = solo(stories)
        before = _snapshot(stories)
        for headers in ({}, HX):
            response = save_chapter(client, "solo", "ch_02", path, headers=headers, **fields)
            assert response.status_code == 422
            assert said in words(response)
        assert _snapshot(stories) == before

    def test_the_bounds_are_the_contracts(self):
        assert edits.chapter_bounds()["title"] == edits.Bounds(
            *edits.length_bounds(Chapter, "title")
        )

    def test_blanking_an_owed_cliffhanger_asks_first_and_says_what_validate_reports(
        self, stories, client
    ):
        path = solo(stories)
        title = script_data(path)["chapters"][1]["title"]
        before = _snapshot(stories)
        page = client.get("/story/solo/edit").text
        assert "Left blank, ch_02 ends without a cliffhanger" in page
        refused = save_chapter(client, "solo", "ch_02", path, title=title, cliffhanger="")
        assert refused.status_code == 422
        text = words(refused)
        assert "validate reports it under Chapter endings" in text
        assert "at best pass with warnings" in text
        assert "Leave it without a cliffhanger" in text
        assert _snapshot(stories) == before
        saved = save_chapter(
            client, "solo", "ch_02", path, title=title, cliffhanger="", blank="yes"
        )
        assert saved.status_code == 303
        chapter = script_data(path)["chapters"][1]
        assert "cliffhanger" not in chapter, "removed, as mnp-story writes one it lacks"
        assert "validate reports this chapter under Chapter endings" in words(
            client.get("/story/solo/edit")
        )

    def test_the_storys_last_chapter_owes_none(self, stories, client):
        path = solo(stories)
        title = script_data(path)["chapters"][3]["title"]
        assert "ch_04 is the story's last chapter, which owes no cliffhanger" in words(
            client.get("/story/solo/edit")
        )
        saved = save_chapter(client, "solo", "ch_04", path, title=title, cliffhanger="")
        assert saved.status_code == 303, "no question to ask"
        assert "cliffhanger" not in script_data(path)["chapters"][3]

    def test_a_parts_last_chapter_owes_one_when_the_story_goes_on(self, stories, client):
        story = saga(stories)
        first = story / "part_01"
        text = words(client.get("/story/saga/edit?part=1"))
        assert "though it ends part 1: the story goes on in part 2" in text
        title = script_data(first)["chapters"][3]["title"]
        refused = save_chapter(
            client, "saga", "ch_04", first, part=1, title=title, cliffhanger=""
        )
        assert refused.status_code == 422
        last = story / "part_02"
        title = script_data(last)["chapters"][3]["title"]
        assert (
            save_chapter(client, "saga", "ch_08", last, part=2, title=title, cliffhanger="")
        ).status_code == 303

    def test_a_file_changed_under_the_page_is_409_with_the_chapter_as_it_is(
        self, stories, client
    ):
        path = solo(stories)
        read = fingerprint(path)
        data = script_data(path)
        data["chapters"][1]["title"] = "Retitled in an editor meanwhile"
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        changed = (path / "script.json").read_bytes()
        plain = save_chapter(
            client, "solo", "ch_02", path, fingerprint=read, title="Mine Instead"
        )
        assert plain.status_code == 409
        text = words(plain)
        assert "ch_02 was not changed" in text
        assert "Retitled in an editor meanwhile" in text and "Mine Instead" in text
        assert "/edit/chapter/" not in plain.text, "no form: a reload is the way on"
        swapped = save_chapter(
            client, "solo", "ch_02", path, fingerprint=read, headers=HX, title="Mine Instead"
        )
        assert swapped.status_code == 409
        assert "hx-swap-oob" not in swapped.text
        assert "Retitled in an editor meanwhile" in words(swapped)
        assert (path / "script.json").read_bytes() == changed

    def test_nothing_is_saved_under_a_run(self, stories, workspace, client):
        path = solo(stories)
        running_job(workspace, "r_busy", bundle=str(path))
        before = files(stories)
        response = save_chapter(client, "solo", "ch_02", path, title="Under a Run")
        assert response.status_code == 409
        assert "Run r_busy (generate) is running on this story" in words(response)
        assert files(stories) == before

    def test_a_secret_is_never_written_and_one_already_there_is_not_editable(
        self, stories, client
    ):
        path = solo(stories)
        key = "sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        before = _snapshot(stories)
        refused = save_chapter(client, "solo", "ch_02", path, title=f"The key {key}")
        assert refused.status_code == 422
        assert "looks like a secret" in words(refused)
        assert key not in refused.text
        assert _snapshot(stories) == before
        data = script_data(path)
        data["chapters"][2]["cliffhanger"] = f"The ledger reads {key}"
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        page = client.get("/story/solo/edit").text
        head = page[page.index('id="head-ch_03"') :]
        head = head[: head.index('<article class="scene-card')]
        assert "/edit/chapter/ch_03" not in head and key not in head

    def test_discard_puts_the_title_back_and_restore_after_a_validation(self, stories, client):
        path = solo(stories)
        validated = (path / "script.json").read_bytes()
        save_chapter(client, "solo", "ch_02", path, title="A Title to Discard")
        assert discard_post(client, "solo", path).status_code == 303
        assert (path / "script.json").read_bytes() == validated
        save_chapter(client, "solo", "ch_02", path, title="A Title Then Validated")
        assert client.post("/story/solo/edit/validate").status_code == 200
        assert restore_post(client, "solo", path).status_code == 303
        assert script_data(path)["chapters"][1]["title"] == "Chapter 2"

    def test_validate_says_no_scene_is_made_again(self, stories, client, tmp_path, monkeypatch):
        path = solo(stories)
        save_chapter(client, "solo", "ch_02", path, title="The Quay at Low Tide")
        text = words(client.post("/story/solo/edit/validate"))
        assert "Only text outside the scenes changed" in text
        assert "no MP3, image or clip is made again" in text


# -- a scene's cast, and its looks -----------------------------------------------------


def save_cast(client, rel: str, scene: str, path: Path, *, part=None, headers=None, **data):
    data.setdefault("fingerprint", fingerprint(path))
    data.setdefault("cast_sent", "1")
    return post(client, rel, f"scene/{scene}/cast", part=part, headers=headers, **data)


def selected(page: str, cid: str) -> str:
    """The option shown chosen in a character's look select."""
    block = page.split(f'id="look-{cid}"', 1)[1].split("</select>", 1)[0]
    found = re.search(r'<option value="[^"]*=([^"]*)" selected', block)
    return found.group(1) if found else ""


def offered(page: str, cid: str) -> list[str]:
    block = page.split(f'id="look-{cid}"', 1)[1].split("</select>", 1)[0]
    return re.findall(rf'<option value="{cid}=([^"]*)"', block)


class TestSceneCast:
    def test_the_form_offers_the_looks_the_contract_allows_at_that_chapter(
        self, stories, client
    ):
        looks(stories)
        early = client.get("/story/looks/edit/scene/0003/cast").text
        assert offered(early, "noh_kiyan") == ["v1"]
        assert "v2, which begins at ch_03" in words_of(early)
        late = client.get("/story/looks/edit/scene/0015/cast").text
        assert offered(late, "noh_kiyan") == ["v1", "v2"]
        assert selected(late, "noh_kiyan") == "v2"
        assert "as the scene has it" in words_of(late)
        assert 'name="cast" value="noh_kiyan" checked' in late
        assert 'name="cast" value="seo_danbi">' in late

    def test_the_rule_is_mnp_cores(self):
        character = looks_script().character("noh_kiyan")
        assert [v.variant_id for v in character.variants_at("ch_02")] == ["v1"]
        assert [v.variant_id for v in character.variants_at("ch_03")] == ["v1", "v2"]
        assert character.variant_for("ch_04").variant_id == "v2"

    def test_someone_new_to_the_scene_defaults_to_the_nearest_earlier_look(
        self, stories, client
    ):
        path = looks(stories)
        # Nobody has drawn her yet: the latest look begun by her chapter.
        first = client.get("/story/looks/edit/scene/0015/cast").text
        assert selected(first, "seo_danbi") == "v1"
        assert "no earlier scene names a look for them" in words_of(first)
        save_cast(
            client,
            "looks",
            "0014",
            path,
            cast=["noh_kiyan", "seo_danbi"],
            looks=["noh_kiyan=v2", "seo_danbi=v1"],
        )
        later = client.get("/story/looks/edit/scene/0020/cast").text
        assert selected(later, "seo_danbi") == "v1"
        assert "as scene 0014 draws them" in words_of(later)

    def test_the_nearest_earlier_look_is_copied_even_when_it_is_an_older_one(
        self, stories, client
    ):
        """A copy of what the scene before says, not a look worked out here:
        0017 draws Noh Kiyan in v1 on purpose, and 0018 copies that."""
        path = looks(stories)
        data = script_data(path)
        for sid in ("0017", "0018"):
            scene_of(data, sid)["characters_in_scene"] = []
            scene_of(data, sid)["character_variants"] = {}
        scene_of(data, "0017")["characters_in_scene"] = ["noh_kiyan"]
        scene_of(data, "0017")["character_variants"] = {"noh_kiyan": "v1"}
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        page = client.get("/story/looks/edit/scene/0018/cast").text
        assert selected(page, "noh_kiyan") == "v1"
        assert "as scene 0017 draws them" in words_of(page)

    def test_a_newer_look_begun_since_in_an_earlier_chapter_is_the_default(
        self, stories, client
    ):
        """He last appears in ch_02, in v1; v2 (the burn scar) begins at
        ch_03, where no scene shows him. A scene of ch_04 that puts him in
        defaulted to v1, copied from ch_02 — drawn without the scar, and
        then noted by validate as a probable slip, about a choice the web
        made. The story side draws the latest look begun by a scene."""
        path = looks(stories)
        data = script_data(path)
        for chapter in data["chapters"][2:]:
            for scene in chapter["scenes"]:
                scene["characters_in_scene"] = []
                scene["character_variants"] = {}
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        for url in (
            "/story/looks/edit/scene/0020/cast",
            "/story/looks/edit/scene/0019/insert",
        ):
            page = client.get(url).text
            assert selected(page, "noh_kiyan") == "v2", url
            assert (
                "the latest look begun by ch_04: scene 0012 draws them as v1, but v2 has "
                "applied since ch_03"
            ) in words_of(page)

    def test_a_look_is_copied_from_an_earlier_part(self, stories, client):
        story = saga(stories, "partlooks")
        data = looks_script("partlooks_part_01").model_dump(mode="json")
        scene_of(data, "0024")["characters_in_scene"] = ["noh_kiyan", "seo_danbi"]
        scene_of(data, "0024")["character_variants"] = {"noh_kiyan": "v2", "seo_danbi": "v1"}
        second = json.loads(json.dumps(data))
        second["bundle_id"] = "partlooks_part_02"
        for chapter in second["chapters"]:
            chapter["chapter_id"] = f"ch_{int(chapter['chapter_id'][3:]) + 4:02d}"
            for scene in chapter["scenes"]:
                scene["scene_id"] = f"{int(scene['scene_id']) + 24:04d}"
                scene["characters_in_scene"] = ["noh_kiyan"]
                scene["character_variants"] = {"noh_kiyan": "v2"}
        stamp_bundle(
            story / "part_01",
            Script.model_validate(data),
            part=BundlePart(number=1, of=2, story_id="partlooks"),
        )
        stamp_bundle(
            story / "part_02",
            Script.model_validate(second),
            part=BundlePart(
                number=2, of=2, story_id="partlooks", prior_scene_ids=["0001-0024"]
            ),
        )
        page = client.get("/story/partlooks/edit/scene/0025/cast?part=2").text
        assert selected(page, "seo_danbi") == "v1"
        assert "as scene 0024 draws them" in words_of(page)

    def test_a_cast_saved_changes_that_scene_alone_and_its_image_not_its_mp3(
        self, stories, client
    ):
        path = looks(stories)
        before = script_data(path)
        before_files = files(stories)
        response = save_cast(
            client,
            "looks",
            "0015",
            path,
            cast=["noh_kiyan", "seo_danbi"],
            looks=["noh_kiyan=v2", "seo_danbi=v1"],
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/story/looks/edit?cast=0015#scene-0015"
        expected = json.loads(json.dumps(before))
        scene_of(expected, "0015")["characters_in_scene"] = ["noh_kiyan", "seo_danbi"]
        scene_of(expected, "0015")["character_variants"] = {
            "noh_kiyan": "v2",
            "seo_danbi": "v1",
        }
        assert script_data(path) == expected
        only_script_and_edits_changed(before_files, files(stories), "looks")
        manifest = load_bundle(path, require_validated=False)[0]
        now = compute_hashes(Script.model_validate(script_data(path)))
        assert [s for s in now.images if now.images[s] != manifest.hashes.images[s]] == ["0015"]
        assert [s for s in now.audio if now.audio[s] != manifest.hashes.audio[s]] == []
        page = words(client.get(response.headers["location"]))
        assert "Who is in scene 0015 is saved" in page
        assert "In the scene: Noh Kiyan (v2), Seo Danbi" in page
        assert "Image prompt or cast edited since the last validation" in page

    def test_the_order_of_who_stays_is_kept(self, stories, client):
        path = looks(stories)
        data = script_data(path)
        scene_of(data, "0015")["characters_in_scene"] = ["seo_danbi", "noh_kiyan"]
        scene_of(data, "0015")["character_variants"] = {"seo_danbi": "v1", "noh_kiyan": "v2"}
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        save_cast(
            client,
            "looks",
            "0015",
            path,
            cast=["noh_kiyan", "seo_danbi"],
            looks=["noh_kiyan=v1", "seo_danbi=v1"],
        )
        scene = scene_of(script_data(path), "0015")
        assert scene["characters_in_scene"] == ["seo_danbi", "noh_kiyan"]
        assert scene["character_variants"] == {"seo_danbi": "v1", "noh_kiyan": "v1"}

    def test_everyone_can_be_taken_out(self, stories, client):
        path = looks(stories)
        response = save_cast(client, "looks", "0003", path)
        assert response.status_code == 303
        scene = scene_of(script_data(path), "0003")
        assert scene["characters_in_scene"] == [] and scene["character_variants"] == {}

    def test_a_form_that_does_not_say_it_sent_the_cast_is_refused(self, stories, client):
        path = looks(stories)
        before = _snapshot(stories)
        response = save_cast(client, "looks", "0003", path, cast_sent="")
        assert response.status_code == 400
        assert _snapshot(stories) == before

    def test_an_unchanged_form_writes_nothing(self, stories, client):
        path = looks(stories)
        before = _snapshot(stories)
        response = save_cast(
            client, "looks", "0015", path, cast=["noh_kiyan"], looks=["noh_kiyan=v2"]
        )
        assert response.status_code == 303
        assert "unchanged=1" in response.headers["location"]
        assert _snapshot(stories) == before
        assert "Nothing to save" in words(client.get(response.headers["location"]))

    def test_a_scene_that_names_no_look_keeps_none_unless_one_is_chosen(self, stories, client):
        path = looks(stories)
        data = script_data(path)
        scene_of(data, "0015")["character_variants"] = {}
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        page = client.get("/story/looks/edit/scene/0015/cast").text
        assert selected(page, "noh_kiyan") == ""
        assert "none named" in words_of(page)
        assert "Noh Kiyan (no look named)" in words(client.get("/story/looks/edit"))
        before = _snapshot(stories)
        response = save_cast(
            client, "looks", "0015", path, cast=["noh_kiyan"], looks=["noh_kiyan="]
        )
        assert "unchanged=1" in response.headers["location"]
        assert _snapshot(stories) == before

    def test_a_look_before_its_chapter_is_refused(self, stories, client):
        path = looks(stories)
        before = _snapshot(stories)
        response = save_cast(
            client, "looks", "0003", path, cast=["noh_kiyan"], looks=["noh_kiyan=v2"]
        )
        assert response.status_code == 422
        assert "look v2 begins at ch_03, after ch_01" in words(response)
        assert selected(response.text, "noh_kiyan") == "", "the refused look is not shown kept"
        assert _snapshot(stories) == before

    def test_a_file_changed_under_the_form_is_409(self, stories, client):
        path = looks(stories)
        read = fingerprint(path)
        data = script_data(path)
        scene_of(data, "0009")["narration"] = "Changed in an editor while the form was open."
        (path / "script.json").write_text(edits.dumps(data), encoding="utf-8")
        response = save_cast(
            client, "looks", "0015", path, fingerprint=read, cast=["noh_kiyan", "seo_danbi"]
        )
        assert response.status_code == 409
        assert "script.json has changed since this page read it" in words(response)
        assert 'name="cast" value="seo_danbi" checked' in response.text, "the choice is kept"
        assert f'name="fingerprint" value="{read}"' in response.text

    def test_nothing_is_saved_under_a_run(self, stories, workspace, client):
        path = looks(stories)
        running_job(workspace, "r_busy", bundle=str(path))
        before = files(stories)
        response = save_cast(client, "looks", "0015", path, cast=[])
        assert response.status_code == 409
        assert files(stories) == before

    def test_discard_and_restore_after_a_cast_edit(self, stories, client):
        path = looks(stories)
        validated = (path / "script.json").read_bytes()
        save_cast(client, "looks", "0015", path, cast=[])
        assert discard_post(client, "looks", path).status_code == 303
        assert (path / "script.json").read_bytes() == validated
        save_cast(client, "looks", "0015", path, cast=[])
        client.post("/story/looks/edit/validate")
        assert restore_post(client, "looks", path).status_code == 303
        assert scene_of(script_data(path), "0015")["characters_in_scene"] == ["noh_kiyan"]

    def test_validate_reports_the_look_notes_and_the_screens_show_them(self, stories, client):
        """Drawn in v1 in ch_04, though v2 applies from ch_03: legal — a
        flashback — and noted by validate (the story side's own function)."""
        path = looks(stories)
        save_cast(client, "looks", "0020", path, cast=["noh_kiyan"], looks=["noh_kiyan=v1"])
        response = client.post("/story/looks/edit/validate")
        assert response.status_code == 200
        text = words(response)
        assert "Looks to check" in text
        assert (
            "Scene 0020 (ch_04) draws Noh Kiyan as v1, though v2 has applied since ch_03"
            in text
        )
        assert 'href="/story/looks/edit/scene/0020/cast"' in response.text
        assert text.count("draws Noh Kiyan as v1") == 1, "said once on the page"
        card = client.get("/story/looks/edit").text.split('id="scene-0020"', 1)[1]
        card = card.split("</article>", 1)[0]
        assert "At the last validation: Scene 0020 (ch_04) draws Noh Kiyan as v1" in words_of(
            card
        )
        report = words(client.get("/story/looks?section=report"))
        assert "Looks to check" in report
        assert "draws Noh Kiyan as v1, though v2 has applied since ch_03" in report


def words_of(markup: str) -> str:
    import html

    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


class TestAnEmptiedBoxIsNotSkipped:
    """FastAPI reads an empty form field as one not sent, so an emptied image
    prompt — a box with no `required`, folded under a <details> — was taken
    for "unchanged": the save answered "Nothing to save", or saved the
    narration beside it alone. The card names the boxes it drew (`sent`), and
    an emptied one is refused as empty."""

    def test_an_emptied_image_prompt_is_refused(self, stories, client) -> None:
        path = solo(stories)
        before = _snapshot(stories)
        response = post(
            client,
            "solo",
            "scene/0003",
            narration=NEW_LINE,
            image_prompt="",
            sent=["narration", "image_prompt"],
            fingerprint=fingerprint(path),
        )
        assert response.status_code == 422
        assert "The image prompt cannot be empty" in words(response)
        assert _snapshot(stories) == before

    def test_the_card_names_the_boxes_it_drew(self, stories, client) -> None:
        solo(stories)
        page = client.get("/story/solo/edit").text
        card = page.split('id="scene-0003"', 1)[1].split("</article>", 1)[0]
        assert re.findall(r'name="sent" value="(\w+)"', card) == ["narration", "image_prompt"]

    def test_an_emptied_title_is_refused_not_skipped(self, stories, client) -> None:
        path = solo(stories)
        response = save_chapter(client, "solo", "ch_02", path, title="")
        assert response.status_code == 422
        assert "The title cannot be empty" in words(response)


@pytest.mark.parametrize(
    ("action", "data", "why"),
    [
        (
            "scene/0003/insert",
            {"narration": NEW_LINE, "image_prompt": PROMPT},
            "a scene is being added",
        ),
        ("scene/0015/cast", {"cast": ["seo_danbi"], "cast_sent": "1"}, "a scene's cast"),
        (
            "chapter/ch_02",
            {"title": "Held Against a Run", "cliffhanger": "x" * 12, "chapter_form": "1"},
            "a chapter is being saved",
        ),
    ],
)
def test_every_new_write_holds_the_bundle_against_a_run(
    stories, client, monkeypatch, action, data, why
) -> None:
    """`Supervisor.hold` for the length of each write: no run starts on the
    bundle while it is being written."""
    path = looks(stories)
    supervisor = client.app.state.supervisor
    seen = []
    real = edits._commit

    def during(root, bundle, current, content, *, outcome):
        with pytest.raises(BundleHeld, match=why):
            supervisor.submit("generate", ["generate"], bundle=path, request={})
        seen.append(outcome)
        return real(root, bundle, current, content, outcome=outcome)

    monkeypatch.setattr(edits, "_commit", during)
    response = post(client, "looks", action, fingerprint=fingerprint(path), **data)
    assert response.status_code == 303, words(response)
    assert len(seen) == 1


# -- what the pages never do -----------------------------------------------------------


class TestTheFormPagesOnlyRead:
    def test_no_get_writes(self, stories, client):
        looks(stories)
        saga(stories)
        before = _snapshot(stories)
        for url in (
            "/story/looks/edit/scene/0003/insert",
            "/story/looks/edit/scene/0015/cast",
            "/story/saga/edit/scene/0030/insert?part=2",
            "/story/saga/edit/scene/0030/cast?part=2",
            "/story/saga/part_02/edit/scene/0030/cast",
            "/story/looks/edit?added=0003a&cast=0003&unchanged=1&chapter=ch_02",
        ):
            assert client.get(url).status_code in (200, 303), url
        assert _snapshot(stories) == before

    def test_another_site_cannot_add_retitle_or_recast(self, stories, client):
        path = looks(stories)
        before = _snapshot(stories)
        for headers in ({"Sec-Fetch-Site": "cross-site"}, {"Origin": "http://evil.example"}):
            assert add(client, "looks", "0003", path=path, headers=headers).status_code == 403
            assert (
                save_chapter(
                    client, "looks", "ch_02", path, headers=headers, title="Stolen"
                ).status_code
                == 403
            )
            assert (
                save_cast(client, "looks", "0003", path, headers=headers, cast=[]).status_code
                == 403
            )
        assert _snapshot(stories) == before

    def test_the_how_to_says_what_can_be_done(self, stories, client):
        looks(stories)
        text = words(client.get("/story/looks/edit"))
        assert "Change who is in it" in text
        assert "Add a scene after 0003" in text
        assert "Edit the title and cliffhanger" in text


def test_a_scene_added_and_recast_validates_with_the_real_cli(tmp_path, monkeypatch, workspace):
    """Free and offline, against the installed mnp-story: a scene added with a
    cast, a look chosen, a chapter retitled — and the real `validate` passes
    the result, reports the one scene added and the one image redrawn."""
    from fastapi.testclient import TestClient

    from mnp_web.app import create_app
    from mnp_web.programs import find_program
    from mnp_web.settings import load_settings

    real = Path(__file__).resolve().parents[1] / "stories" / "lamplighter_opus_high"
    if find_program("mnp-story") is None or not real.is_dir():
        pytest.skip("needs the installed mnp-story and the real story in this checkout")
    import shutil

    root = (tmp_path / "stories").resolve()
    root.mkdir()
    shutil.copytree(real, root / "lamplighter")
    part = root / "lamplighter" / "part_01"
    names = tmp_path / "names.txt"
    names.write_text("Emberfall Saga\n", encoding="utf-8")
    monkeypatch.setenv("MNP_PROTECTED_NAMES", str(names))
    client = TestClient(
        create_app(load_settings(stories_root=root, workspace=workspace)),
        base_url="http://127.0.0.1:8080",
    )
    base = "/story/lamplighter/edit"
    assert client.post(f"{base}/validate?part=1").status_code == 200
    stamped = load_bundle(part)[0]
    script = Script.model_validate(script_data(part))
    first = script.chapters[0].scenes[2]
    cast = [c.character_id for c in script.characters][:1]
    added = client.post(
        f"{base}/scene/{first.scene_id}/insert?part=1",
        data={
            "narration": "The lamplighter counted the dark windows twice, and got a different "
            "number each time.",
            "image_prompt": "a lamplighter counting dark windows along a foggy quay, night, "
            "wide shot",
            "cast": cast,
            "fingerprint": fingerprint(part),
        },
        follow_redirects=False,
    )
    assert added.status_code == 303, words(added)
    new_id = added.headers["location"].split("added=", 1)[1].split("#", 1)[0]
    assert re.fullmatch(rf"{first.scene_id[:4]}[a-z]", new_id)
    response = client.post(f"{base}/validate?part=1")
    assert response.status_code == 200, words(response)
    text = words(response)
    assert "exited 11" not in text
    assert f"1 scene added ({new_id})" in text
    after = load_bundle(part)[0]
    assert after.gates.quality == stamped.gates.quality
    assert new_id in after.hashes.scenes
    assert {
        s for s in after.hashes.images if after.hashes.images[s] != stamped.hashes.images.get(s)
    } == {new_id}
