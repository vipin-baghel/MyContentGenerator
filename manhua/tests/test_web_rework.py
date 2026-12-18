"""Regenerate a chapter and re-run the consistency audit from the web. PRD 11.2, 12.5, 12.6.

Both spend money, so both go the way `generate` does: a form, the command's
own free pre-flight (`regen-chapter --dry-run --json`, `audit --dry-run
--json`) on a review behind a one-time token that states the price, what the
run rewrites and the mandatory ceiling, then one confirmation — the only
thing that becomes `--yes` — and the run on the Run screen. Every child is the
stub (`tests/fixtures/stub_mnp_story.py`), which answers both pre-flights and
both runs in the CLI's shapes and cannot call anything.

What is held here:

* the Story screen offers "Regenerate this chapter…" in the transcript, the
  outline and the header, the Edit screen in each chapter's heading, and
  "Re-run the consistency audit…" in the header and on the Continuity tab;
* the review says what the pre-flight says — the price, the chapter, the
  notes as received, and plainly that hand edits to the chapter are replaced;
* a refusal mnp-story gives is shown in its words, and nothing starts;
* the confirmation starts the run with `--yes`, the ceiling and `--log-json`
  (and `--json` for an audit, whose report is kept only there); what the run
  does to the folder is checked again at the confirmation;
* the Run screen says what the run reported — kept or discarded and why; the
  audit's verdict, counts and findings — and the Story screen then shows the
  new chapter and its re-stamped verdict, and the latest audit;
* no run starts under an Edit hold, and nothing is edited under the run.
"""

from __future__ import annotations

import html
import json
import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_web_edit import saga, script_data, solo
from tests.test_web_runs import (
    BASE,
    HANG_LINES,
    POLL,
    _reap,
    finished,
    running_with,
    stub_calls,
)

from mnp_web.app import create_app
from mnp_web.runs import BundleHeld
from mnp_web.settings import load_settings

NOTES = "Make the ferryman lie about the toll, and let the reader see it."


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch, tmp_path):
    for name in list(os.environ):
        kept = ("MNP_STUB_SCHEMA", "MNP_STUB_LOG")
        if name.startswith("MNP_WEB_") or (name.startswith("MNP_STUB_") and name not in kept):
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


def checkpointed(path: Path) -> Path:
    """The story's checkpoint, which a regeneration is written against — and,
    for each bundle, the transcript as mnp-story renders it."""
    from mnp_core.models.script import Script
    from mnp_story.bundle import render_transcript

    for bundle in [path, *sorted(path.glob("part_*"))]:
        if (bundle / "script.json").is_file():
            script = Script.model_validate_json((bundle / "script.json").read_text("utf-8"))
            (bundle / "transcript.txt").write_text(render_transcript(script), "utf-8")
    work = path / ".work"
    work.mkdir(parents=True, exist_ok=True)
    (work / "story_state.json").write_text(
        json.dumps(
            {
                "agreed": {"scope": "prose", "through_part": None, "audit": True},
                "bible": {"title": "The Hundredfold Test Fixture"},
                "chapters": [{"chapter_id": f"ch_{n:02d}"} for n in range(1, 5)],
                "costs": {"total_usd": 6.4, "calls": 21},
                "view": {"continuation": None},
            }
        ),
        encoding="utf-8",
    )
    return path


def edit_by_hand(bundle: Path, scene_id: str, text: str = "A line changed by hand.") -> None:
    data = script_data(bundle)
    for chapter in data["chapters"]:
        for scene in chapter["scenes"]:
            if scene["scene_id"] == scene_id:
                scene["narration"] = text
    (bundle / "script.json").write_text(json.dumps(data, indent=2), encoding="utf-8")


def dry_runs(tmp_path, command: str) -> list[list[str]]:
    return [
        c["argv"]
        for c in stub_calls(tmp_path)
        if c["argv"] and c["argv"][0] == command and "--dry-run" in c["argv"]
    ]


def paid_runs(tmp_path, command: str) -> list[list[str]]:
    return [
        c["argv"]
        for c in stub_calls(tmp_path)
        if c["argv"] and c["argv"][0] == command and "--dry-run" not in c["argv"]
    ]


def review_of(client, url: str, data: dict) -> str:
    """POST a form that opens a review; the review's URL."""
    response = client.post(url, data=data, follow_redirects=False)
    assert response.status_code == 303, words(response)
    location = response.headers["location"]
    assert location.startswith("/review/")
    return location


def stated_ceiling(client, review_url: str) -> str:
    page = client.get(review_url).text
    return re.search(r'name="max_cost"[^>]*value="([^"]*)"', page).group(1)


def confirm(client, review_url: str, max_cost: str | None = None, **data) -> object:
    """Tick the confirmation. A ceiling other than the one the page stated is
    a new figure, which the server shows again before starting anything
    (`routes.new._start`); it is confirmed on that page."""
    ceiling = max_cost if max_cost is not None else stated_ceiling(client, review_url)
    body = {"confirm": "yes", "max_cost": ceiling, **data}
    response = client.post(review_url, data=body, follow_redirects=False)
    location = response.headers.get("location", "")
    if response.status_code == 303 and location.startswith("/review/"):
        response = client.post(location, data=body, follow_redirects=False)
    return response


# -- regenerate a chapter ------------------------------------------------------------------


class TestWhereItIsOffered:
    def test_the_story_screen_offers_each_chapter(self, client, stories):
        checkpointed(solo(stories))
        page = client.get("/story/solo?section=transcript")
        assert 'href="/story/solo/regenerate?chapter=ch_01"' in page.text
        assert "Regenerate this chapter…" in page.text
        head = client.get("/story/solo")
        assert 'href="/story/solo/regenerate"' in head.text
        assert "Regenerate a chapter…" in head.text

    def test_the_outline_lists_each_arcs_chapters_with_it(self, client, stories, tmp_path):
        path = checkpointed(solo(stories))
        (path / "outline.json").write_text("{}", encoding="utf-8")
        from mnp_web.routes.story import _arc_chapters

        info = client.app.state.library.story(path)
        assert _arc_chapters(info) == {
            "arc_1": [("ch_01", "Chapter 1", None), ("ch_02", "Chapter 2", None)],
            "arc_2": [("ch_03", "Chapter 3", None), ("ch_04", "Chapter 4", None)],
        }

    def test_the_edit_screen_offers_it_in_each_chapter(self, client, stories):
        checkpointed(solo(stories))
        page = client.get("/story/solo/edit")
        for n in range(1, 5):
            assert f'href="/story/solo/regenerate?chapter=ch_0{n}"' in page.text

    def test_not_without_the_checkpoint_it_is_written_against(self, client, stories):
        solo(stories)
        assert "/regenerate" not in client.get("/story/solo?section=transcript").text
        assert "/regenerate" not in client.get("/story/solo/edit").text
        page = words(client.get("/story/solo/regenerate?chapter=ch_02"))
        assert "No chapter here can be regenerated" in page
        assert ".work/story_state.json" in page

    def test_not_while_a_run_is_going(self, client, stories, monkeypatch):
        checkpointed(solo(stories))
        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:hang")
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        response = confirm(client, url, max_cost="5")
        run_id = response.headers["location"].rsplit("/", 1)[1]
        running_with(client, run_id, 3)
        try:
            assert "/regenerate" not in client.get("/story/solo?section=transcript").text
            page = words(client.get("/story/solo/regenerate?chapter=ch_02"))
            assert f"Run {run_id} (regen-chapter) is running on this story" in page
            refused = client.post(
                "/story/solo/regenerate", data={"chapter": "ch_02"}, follow_redirects=False
            )
            assert refused.status_code == 409
        finally:
            client.post(f"/api/runs/{run_id}/stop")


class TestTheForm:
    def test_it_names_the_chapter_and_bounds_the_notes_as_the_cli_does(self, client, stories):
        checkpointed(solo(stories))
        page = client.get("/story/solo/regenerate?chapter=ch_02")
        assert page.status_code == 200
        text = words(page)
        assert "Regenerate ch_02 Chapter 2" in text
        # The bound is read from regen-chapter's own help in `schema --json`.
        assert 'maxlength="2000"' in page.text
        assert "At most 2000 characters reach the prompt" in text
        assert "The chapter as it stands is replaced" in text

    def test_without_a_chapter_it_asks_which(self, client, stories):
        checkpointed(solo(stories))
        page = client.get("/story/solo/regenerate")
        assert page.status_code == 200
        for n in range(1, 5):
            assert f'href="/story/solo/regenerate?chapter=ch_0{n}"' in page.text
        assert "is not a written chapter" in words(
            client.get("/story/solo/regenerate?chapter=ch_09")
        )

    def test_notes_past_the_bound_are_refused_before_anything_runs(
        self, client, stories, tmp_path
    ):
        checkpointed(solo(stories))
        long = "The toll. " * 201
        response = client.post(
            "/story/solo/regenerate", data={"chapter": "ch_02", "notes": long}
        )
        assert response.status_code == 422
        text = words(response)
        assert "mnp-story gives the prompt at most 2,000" in text
        assert long.strip() in html.unescape(response.text), "kept, so it is not lost"
        assert dry_runs(tmp_path, "regen-chapter") == []
        far = "x" * 9000
        response = client.post(
            "/story/solo/regenerate", data={"chapter": "ch_02", "notes": far}
        )
        assert far not in response.text and "9,000 characters" in words(response)

    def test_a_part_folder_is_reached_through_its_story(self, client, stories):
        checkpointed(saga(stories))
        page = client.get(
            "/story/saga/part_02/regenerate?chapter=ch_06", follow_redirects=False
        )
        assert page.status_code == 303
        assert page.headers["location"] == "/story/saga/regenerate?chapter=ch_06"
        audit = client.get("/story/saga/part_02/audit", follow_redirects=False)
        assert audit.headers["location"] == "/story/saga/audit?part=2"
        posted = client.post(
            "/story/saga/part_02/regenerate", data={"chapter": "ch_06"}, follow_redirects=False
        )
        assert posted.status_code == 404


class TestTheReview:
    def test_it_states_the_price_the_chapter_the_notes_and_the_ceiling(
        self, client, stories, tmp_path
    ):
        path = checkpointed(solo(stories))
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02", "notes": NOTES})
        page = client.get(url)
        text = words(page)
        assert "Review before spending: regenerate ch_02" in text
        assert "$1.97" in text
        assert "ch_02 Chapter 2" in text and "6 scenes (0007\u20130012)" in text
        assert NOTES in text and "first in the prompt, as received" in text
        assert "Up to 2 rewrites inside the chapter" in text
        assert "The new chapter is discarded" in text
        assert "Your hand edits" not in text, "none were made"
        assert 'name="max_cost"' in page.text and "required" in page.text
        assert "Start the regeneration" in text
        # Suggested from its own price, never the story's spend ($6.40).
        assert 'value="2.' in page.text or 'value="3.' in page.text
        [argv] = dry_runs(tmp_path, "regen-chapter")
        assert argv[:2] == ["regen-chapter", str(path)]
        assert "--chapter=ch_02" in argv and f"--notes={NOTES}" in argv
        assert "--json" in argv
        assert paid_runs(tmp_path, "regen-chapter") == [], "nothing started"

    def test_hand_edits_to_the_chapter_are_said_plainly_to_be_replaced(self, client, stories):
        path = checkpointed(solo(stories))
        edit_by_hand(path, "0008")
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        text = words(client.get(url))
        assert "Your hand edits to ch_02 are replaced." in text
        assert "what you changed is gone" in text
        assert "Regenerate ch_02, replacing the hand edits to it" in text

    def test_hand_edits_to_other_chapters_are_refused_in_the_clis_words(
        self, client, stories, tmp_path
    ):
        path = checkpointed(solo(stories))
        edit_by_hand(path, "0002")
        response = client.post("/story/solo/regenerate", data={"chapter": "ch_02"})
        assert response.status_code == 422
        text = words(response)
        assert "Nothing was started or spent" in text
        assert "holds edits the checkpoint does not — ch_01" in text
        assert "solo/script.json" in text.replace("\\", "/")
        assert str(stories) not in text, "paths under the root, not absolute"

    def test_a_story_without_a_readable_checkpoint_is_refused_in_the_clis_words(
        self, client, stories
    ):
        checkpointed(solo(stories, "nocheckpoint_story"))
        response = client.post(
            "/story/nocheckpoint_story/regenerate", data={"chapter": "ch_01"}
        )
        assert response.status_code == 422
        assert "regen-chapter needs the checkpoint its story's run left" in words(response)

    def test_a_story_in_parts_is_regenerated_through_its_story(self, client, stories, tmp_path):
        path = checkpointed(saga(stories))
        url = review_of(client, "/story/saga/regenerate", {"chapter": "ch_06"})
        text = words(client.get(url))
        assert "in part 2 of 2" in text
        assert "saga/part_01/" in text, "the other part is left exactly as it is"
        [argv] = dry_runs(tmp_path, "regen-chapter")
        assert argv[1] == str(path), "the story's folder: a run on it holds every part"


class TestConfirming:
    def test_it_starts_the_run_and_the_story_shows_the_new_chapter(
        self, client, stories, tmp_path
    ):
        path = checkpointed(solo(stories))
        before = (path / "bundle.json").read_bytes()
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02", "notes": NOTES})
        ceiling = stated_ceiling(client, url)
        response = confirm(client, url)
        assert response.status_code == 303
        run_id = response.headers["location"].rsplit("/", 1)[1]
        done = finished(client, run_id)
        assert done["status"] == "succeeded", done["error"]
        [argv] = paid_runs(tmp_path, "regen-chapter")
        assert "--yes" in argv and "--log-json" in argv
        assert f"--max-cost={float(ceiling)!r}" in argv
        assert "--chapter=ch_02" in argv and f"--notes={NOTES}" in argv
        run = words(client.get(f"/runs/{run_id}"))
        assert "Kept. ch_02 is the new chapter" in run
        assert "re-gated, written again and re-stamped" in run
        assert (
            'href="/story/solo?section=transcript#ch_02"' in client.get(f"/runs/{run_id}").text
        )
        # The story shows the new chapter, and its bundle's re-stamped verdict.
        assert (path / "bundle.json").read_bytes() != before
        transcript = words(client.get("/story/solo?section=transcript"))
        assert "Written again:" in transcript
        report = words(client.get("/story/solo?section=report"))
        assert "ch_02 was written again with mnp-story regen-chapter" in report
        assert NOTES in report
        # The token is spent: a second press goes to the same run.
        again = client.post(
            url, data={"confirm": "yes", "max_cost": ceiling}, follow_redirects=False
        )
        assert again.headers["location"] == f"/runs/{run_id}"
        assert len(paid_runs(tmp_path, "regen-chapter")) == 1

    def test_a_discarded_replacement_is_said_plainly_and_nothing_is_written(
        self, client, stories, tmp_path, monkeypatch
    ):
        path = checkpointed(solo(stories))
        script = (path / "script.json").read_bytes()
        monkeypatch.setenv(
            "MNP_STUB_REGEN_DISCARD", "it reopens 'the toll', which ch_03 answered"
        )
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        run_id = confirm(client, url, max_cost="5").headers["location"].rsplit("/", 1)[1]
        done = finished(client, run_id)
        assert done["status"] == "failed" and done["exit_code"] == 5
        run = words(client.get(f"/runs/{run_id}"))
        assert "Discarded. The new ch_02 it reopens 'the toll', which ch_03 answered" in run
        assert "its bundle was not touched (exit 5)" in run
        assert (path / "script.json").read_bytes() == script

    def test_the_ceiling_is_mandatory(self, client, stories, tmp_path):
        checkpointed(solo(stories))
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        response = client.post(url, data={"confirm": "yes", "max_cost": ""})
        assert response.status_code == 200
        assert "requires a ceiling" in words(response)
        assert paid_runs(tmp_path, "regen-chapter") == []

    def test_a_hand_edit_made_while_the_review_sat_open_is_reviewed_again(
        self, client, stories, tmp_path
    ):
        path = checkpointed(solo(stories))
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        edit_by_hand(path, "0009")
        response = client.post(
            url, data={"confirm": "yes", "max_cost": stated_ceiling(client, url)}
        )
        text = words(response)
        assert "The folder changed since this page was drawn" in text
        assert "ch_02 has been edited by hand since" in text
        assert "Your hand edits to ch_02 are replaced." in text
        assert paid_runs(tmp_path, "regen-chapter") == []

    def test_no_run_starts_while_the_edit_screen_holds_the_bundle(
        self, client, stories, tmp_path
    ):
        path = checkpointed(solo(stories))
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        supervisor = client.app.state.supervisor
        ceiling = stated_ceiling(client, url)
        with supervisor.hold(path, "a scene is being saved"):
            response = client.post(url, data={"confirm": "yes", "max_cost": ceiling})
        assert response.status_code == 409
        text = words(response)
        assert "mnp-story regen-chapter was not started" in text
        assert "a scene is being saved" in text
        assert paid_runs(tmp_path, "regen-chapter") == []
        with pytest.raises(BundleHeld), supervisor.hold(path / "x", "held"):
            supervisor.submit("audit", ["audit", str(path)], bundle=path, request={})

    def test_nothing_is_edited_while_it_runs(self, client, stories, monkeypatch):
        from tests.test_web_edit import fingerprint

        path = checkpointed(solo(stories))
        monkeypatch.setenv("MNP_STUB_SCENARIO", "stub:hang")
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        run_id = confirm(client, url, max_cost="5").headers["location"].rsplit("/", 1)[1]
        running_with(client, run_id, HANG_LINES)
        try:
            saved = client.post(
                "/story/solo/edit/scene/0003",
                data={
                    "narration": "A new line for the scene.",
                    "fingerprint": fingerprint(path),
                },
            )
            assert saved.status_code == 409
            assert f"Run {run_id} (regen-chapter) is running" in words(saved)
        finally:
            client.post(f"/api/runs/{run_id}/stop")


class TestWhatTheReviewPromises:
    """What a regeneration's review says it does must be what mnp-story does:
    hand edits are counted against the checkpoint, not the last validation;
    the ceiling is held to the price, not the spend; and a second review of
    the same regeneration is of a chapter the first one replaced."""

    def test_a_second_open_review_is_reviewed_again_once_the_chapter_changed(
        self, client, stories, tmp_path
    ):
        path = checkpointed(solo(stories))
        first = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        second = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        before = (path / "script.json").read_bytes()
        run_id = confirm(client, first).headers["location"].rsplit("/", 1)[1]
        assert finished(client, run_id)["status"] == "succeeded"
        assert (path / "script.json").read_bytes() != before, "ch_02 was replaced"
        response = client.post(
            second, data={"confirm": "yes", "max_cost": stated_ceiling(client, second)}
        )
        text = words(response)
        assert "The folder changed since this page was drawn" in text
        assert "the chapter it would write again has changed since it was shown" in text
        assert len(paid_runs(tmp_path, "regen-chapter")) == 1, "never a second paid run"

    def test_hand_edits_count_whether_or_not_they_were_validated(self, client, stories):
        path = checkpointed(solo(stories))
        edit_by_hand(path, "0008")
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        text = words(client.get(url))
        assert "differs from the copy mnp-story wrote and keeps in its checkpoint" in text
        assert "validated or not" in text and "validating them does not change this" in text
        assert "validate them instead" not in text and "since its part was last" not in text
        form = words(client.get("/story/solo/regenerate?chapter=ch_02"))
        assert "any hand edits to it, validated or not" in form
        edit = words(client.get("/story/solo/edit"))
        assert "since the last validation are replaced" not in edit
        assert "not with the last validation" in edit

    def test_a_chapter_whose_part_holds_edits_elsewhere_is_not_offered(self, client, stories):
        path = checkpointed(solo(stories))
        state = json.loads((path / ".work" / "story_state.json").read_text("utf-8"))
        state["view"] = {
            "continuation": None,
            "parts": [{"number": 1, "chapters": ["ch_01", "ch_02", "ch_03", "ch_04"]}],
            "folder": {
                "bundles": [
                    {
                        "part": 1,
                        "bundle": str(path),
                        "present": True,
                        "matches_checkpoint": False,
                        "edited_chapters": ["ch_01"],
                        "edited_fields": [],
                        "problem": None,
                    }
                ],
                "consistent": False,
                "outline_files": {},
            },
        }
        (path / ".work" / "story_state.json").write_text(json.dumps(state), "utf-8")
        page = client.get("/story/solo?section=transcript")
        assert 'href="/story/solo/regenerate?chapter=ch_01"' in page.text, (
            "the edited chapter itself: its regeneration replaces the edits, and says so"
        )
        assert 'href="/story/solo/regenerate?chapter=ch_02"' not in page.text
        assert (
            "Not regenerable as it stands: the bundle holds hand edits the checkpoint does "
            "not (ch_01)" in words(page)
        )

    def test_the_most_it_can_spend_and_what_the_ceiling_bounds(
        self, client, stories, monkeypatch
    ):
        checkpointed(solo(stories))
        monkeypatch.setenv("MNP_STUB_REKEYS", "146")
        monkeypatch.setenv("MNP_STUB_UNMEASURED_LINES", "1")
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        text = words(client.get(url))
        assert "except the passes named below" in text
        assert "Includes passes no measured run has made: compaction" in text
        assert "it comes to up to $5.67" in text
        assert "its repairs can spend past it" in text
        assert "Bounds this regeneration's own spend" not in text
        assert "estimated at up to" not in text and "priced at $1.97" in text
        assert "changes the image hash of 146 scenes" in text

    def test_a_part_whose_looks_were_chosen_is_said_before_and_after(
        self, client, stories, monkeypatch
    ):
        """A regeneration can change which looks such a part carries, and so
        what its other chapters draw: the review warns, and the Run screen
        counts what moved, as the CLI's pre-flight and run.finish say."""
        checkpointed(solo(stories))
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        assert "carries only some of the looks" not in words(client.get(url))
        monkeypatch.setenv("MNP_STUB_LOOKS_SELECTED", "noh_kiyan")
        monkeypatch.setenv("MNP_STUB_REDRAWN", "4")
        url = review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        text = words(client.get(url))
        assert "This part carries only some of the looks of noh_kiyan" in text
        assert "may change which, and so what the part's other chapters draw" in text
        run_id = confirm(client, url).headers["location"].rsplit("/", 1)[1]
        assert finished(client, run_id)["status"] == "succeeded"
        run = words(client.get(f"/runs/{run_id}"))
        assert "4 scenes in the part's other chapters now draw another look" in run
        assert "written before looks existed" not in run


class TestWhatAFormMayNotCarry:
    SECRET = "sk-ant-api03-" + "Q" * 40

    def test_notes_shaped_like_a_secret_are_refused_before_any_preflight(
        self, client, stories, tmp_path
    ):
        """The notes reach the prompt, `quality_report.json` and the
        checkpoint, while every page showed them redacted."""
        checkpointed(solo(stories))
        response = client.post(
            "/story/solo/regenerate",
            data={"chapter": "ch_02", "notes": f"Use the key {self.SECRET} for it."},
        )
        assert response.status_code == 422
        text = words(response)
        assert "the notes holds what looks like a secret" in text
        assert self.SECRET not in response.text
        assert dry_runs(tmp_path, "regen-chapter") == [], "nothing priced"

    def test_a_premise_shaped_like_a_secret_is_refused_too(self, client, tmp_path):
        response = client.post(
            "/new/review",
            data={"command": "outline", "premise": f"a key {self.SECRET}", "output": "k"},
            follow_redirects=False,
        )
        assert response.status_code != 303, "no review opened"
        assert "the premise holds what looks like a secret" in words(response)
        assert dry_runs(tmp_path, "outline") == []
        api = client.post(
            "/api/runs",
            json={
                "command": "generate",
                "options": {"premise": f"a key {self.SECRET}", "output": "k", "max_cost": 5},
                "confirm": True,
            },
        )
        assert api.status_code == 422 and "LooksLikeASecret" in api.text
        assert self.SECRET not in api.text

    @pytest.mark.parametrize("part", ["²", "१", "0", "100", "x"])
    def test_a_part_that_is_not_an_ascii_number_is_refused_never_a_500(
        self, client, stories, tmp_path, part
    ):
        checkpointed(saga(stories))
        response = client.post("/story/saga/audit", data={"part": part, "scope": "all"})
        assert response.status_code == 422, response.text
        assert "The part must be a number from 1 to 99" in words(response)
        assert dry_runs(tmp_path, "audit") == []


# -- re-run the audit ------------------------------------------------------------------------


FINDING = "The lamp is dark here, though ch_01 left it burning."


class TestTheAudit:
    def test_the_story_screen_offers_it(self, client, stories):
        solo(stories)
        head = client.get("/story/solo")
        assert 'href="/story/solo/audit"' in head.text
        tab = words(client.get("/story/solo?section=continuity"))
        assert "No audit of this bundle has been run from this server" in tab
        assert "Re-run the consistency audit…" in tab

    def test_the_form_lists_the_chapters(self, client, stories):
        solo(stories)
        page = client.get("/story/solo/audit")
        assert page.status_code == 200
        for n in range(1, 5):
            assert f'name="chapters" value="ch_0{n}"' in page.text
        assert "It never regenerates and writes nothing" in words(page)

    def test_the_review_for_chosen_chapters(self, client, stories, tmp_path):
        path = solo(stories)
        url = review_of(
            client,
            "/story/solo/audit",
            {"scope": "chosen", "chapters": ["ch_03", "ch_02"]},
        )
        text = words(client.get(url))
        assert "Review before spending: re-run the consistency audit" in text
        assert "Reads 2 chapters: ch_02 , ch_03" in text
        assert "$1.12" in text
        assert "Writes Nothing." in text
        assert "reported, not stamped: Pass" in text
        assert "Start the audit" in text
        [argv] = dry_runs(tmp_path, "audit")
        assert argv[:2] == ["audit", str(path)] and "--chapters=ch_02,ch_03" in argv

    def test_choosing_none_is_refused(self, client, stories, tmp_path):
        solo(stories)
        response = client.post("/story/solo/audit", data={"scope": "chosen"})
        assert response.status_code == 422
        assert "Tick the chapters to audit" in words(response)
        assert dry_runs(tmp_path, "audit") == []

    def test_confirming_runs_it_and_its_findings_are_shown(
        self, client, stories, tmp_path, monkeypatch
    ):
        solo(stories)
        monkeypatch.setenv("MNP_STUB_AUDIT_FINDINGS", json.dumps({"ch_02": [FINDING]}))
        monkeypatch.setenv(
            "MNP_STUB_AUDIT_WARNINGS", json.dumps({"ch_03": ["The ferry's name drifts."]})
        )
        url = review_of(client, "/story/solo/audit", {"scope": "all"})
        run_id = confirm(client, url, max_cost="3").headers["location"].rsplit("/", 1)[1]
        done = finished(client, run_id)
        assert done["verdict"] == "contradictions" and done["exit_code"] == 11
        [argv] = paid_runs(tmp_path, "audit")
        assert "--json" in argv and "--yes" in argv and "--max-cost=3.0" in argv
        run = words(client.get(f"/runs/{run_id}"))
        assert "Contradictions 1 contradiction against the continuity record" in run
        assert "and 1 continuity note (4 chapters read)" in run
        # The audit's ordinary answer, not a crash: said from its run.finish
        # when no error line says it (the stub's, like an older mnp-story).
        assert "without saying why" not in run
        found = "the audit found 1 contradiction(s) against the continuity record"
        assert done["error"] == found
        assert FINDING in run and "The ferry's name drifts." in run
        # The Continuity tab shows the latest audit, as the audit reported it.
        tab = words(client.get("/story/solo?section=continuity"))
        assert f"run {run_id}" in tab
        assert FINDING in tab

        monkeypatch.delenv("MNP_STUB_AUDIT_FINDINGS")
        monkeypatch.delenv("MNP_STUB_AUDIT_WARNINGS")
        url = review_of(client, "/story/solo/audit", {"scope": "chosen", "chapters": "ch_02"})
        later = confirm(client, url, max_cost="3").headers["location"].rsplit("/", 1)[1]
        assert finished(client, later)["verdict"] == "clean"
        tab = words(client.get("/story/solo?section=continuity"))
        assert f"run {later}" in tab and FINDING not in tab
        assert "Clean: no contradiction against the continuity record (1 chapter read)" in tab

    def test_a_story_in_parts_is_audited_a_part_at_a_time(self, client, stories, tmp_path):
        path = saga(stories)
        page = client.get("/story/saga/audit?part=2")
        assert 'value="ch_05"' in page.text and 'value="ch_01"' not in page.text
        url = review_of(client, "/story/saga/audit", {"part": "2", "scope": "all"})
        assert "saga/part_02" in words(client.get(url))
        [argv] = dry_runs(tmp_path, "audit")
        assert argv[1] == str(path / "part_02")
        tab = client.get("/story/saga?part=2&section=continuity")
        assert 'href="/story/saga/audit?part=2"' in tab.text


class TestTheAPI:
    def test_a_regeneration_that_replaces_hand_edits_must_say_so(self, client, stories):
        """As for a run that deletes files: a client that saw no review must
        echo what the run does to the folder before it starts."""
        path = checkpointed(solo(stories))
        edit_by_hand(path, "0008")
        body = {
            "command": "regen-chapter",
            "options": {"bundle": "solo", "chapter": "ch_02", "max_cost": 5},
            "confirm": True,
            "confirm_usd": 1.97,
        }
        asked = client.post("/api/runs", json=body)
        assert asked.status_code == 428, asked.text
        answer = asked.json()
        assert answer["error"] == "EffectsUnconfirmed"
        assert answer["effects"]["replaces_edits"] == ["ch_02"]
        assert "replaces the hand edits to ch_02" in answer["detail"]
        body["confirm_effects"] = answer["effects_digest"]
        started = client.post("/api/runs", json=body)
        assert started.status_code == 202, started.text
        assert "--yes" in started.json()["argv"]
        finished(client, started.json()["run_id"])


class TestLinksOutOfTheRoot:
    def test_a_run_is_not_started_through_one(self, client, stories, tmp_path):
        """A regeneration writes every part's files and the checkpoint: a part
        folder that is a link out of the stories root would be written
        through. Refused before mnp-story is asked anything."""
        from tests.test_web_screens import _link

        path = checkpointed(saga(stories))
        outside = saga(tmp_path / "elsewhere", "far")
        import shutil

        shutil.rmtree(path / "part_01")
        _link(outside / "part_01", path / "part_01", directory=True)
        response = client.post("/story/saga/regenerate", data={"chapter": "ch_06"})
        assert response.status_code == 409
        assert "is a link out of the stories root" in words(response)
        assert dry_runs(tmp_path, "regen-chapter") == []


class TestThePreflightsAreFree:
    def test_forms_and_reviews_start_nothing_that_spends(self, client, stories, tmp_path):
        checkpointed(solo(stories))
        client.get("/story/solo/regenerate?chapter=ch_02")
        client.get("/story/solo/audit")
        review_of(client, "/story/solo/regenerate", {"chapter": "ch_02"})
        review_of(client, "/story/solo/audit", {"scope": "all"})
        assert paid_runs(tmp_path, "regen-chapter") == []
        assert paid_runs(tmp_path, "audit") == []
        assert client.get("/api/runs").json() == []
